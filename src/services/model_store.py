"""Shared model catalog, local inventory and cancellable background downloads.

The store owns files; tools continue to own their inference sessions. A downloaded
model is deliberately distinct from a model loaded by a tool.
"""
from dataclasses import dataclass, field, fields
from pathlib import Path
import shutil
import tarfile
import tempfile
import threading
import weakref
from queue import Queue, Empty

import httpx

from constants import model_config as models


FAMILIES = {
    "background": ("背景移除", "BACKGROUND_REMOVAL_MODELS", "图片去背景 · 证件照"),
    "enhance": ("画质增强", "IMAGE_ENHANCE_MODELS", "图片增强 · 视频增强"),
    "depth": ("深度估计", "DEPTH_MODELS", "深度图"),
    "interpolation": ("视频插帧", "FRAME_INTERPOLATION_MODELS", "视频插帧"),
    "ocr": ("文字识别", "OCR_MODELS", "图片文字识别"),
    "face": ("人脸检测", "FACE_DETECTION_MODELS", "证件照 · 人脸打码"),
    "faceswap": ("AI 换脸", "FACE_SWAP_MODELS", "图片换脸 · 视频换脸 · 摄像头实时换脸"),
    "vocal": ("人声分离", "VOCAL_SEPARATION_MODELS", "音频 / 视频人声分离 · 语音降噪"),
    "whisper": ("语音识别 · Whisper", "WHISPER_MODELS", "音频转文字 · 视频字幕"),
    "sensevoice": ("语音识别 · SenseVoice", "SENSEVOICE_MODELS", "音频转文字 · 视频字幕"),
    "inpaint": ("画面修复", "SUBTITLE_REMOVE_MODELS", "图片去水印 · 视频去字幕 / 水印"),
    "vad": ("语音分段", "VAD_MODELS", "音频转文字 · 视频字幕"),
    "punctuation": ("标点恢复", "PUNCTUATION_MODELS", "音频转文字"),
    "tts": ("文字转语音", "TTS_MODELS", "文字转语音"),
}
ACTIVE_DOWNLOAD_STATES = {"queued", "downloading"}


@dataclass(frozen=True)
class Resource:
    path: Path
    url: str
    aliases: tuple[Path, ...] = ()
    archive: bool = False
    fallback_urls: tuple[str, ...] = ()

    def existing(self):
        for path in (self.path, *self.aliases):
            if self.archive:
                if path.is_dir() and any(p.is_file() and p.stat().st_size for p in path.rglob("*")):
                    return path
            elif path.is_file() and path.stat().st_size > 0:
                return path
        return None


@dataclass(frozen=True)
class ModelSpec:
    id: str
    key: str
    family: str
    name: str
    size_mb: int
    description: str
    resources: tuple[Resource, ...]


@dataclass
class DownloadJob:
    state: str = "queued"
    progress: float = 0
    message: str = "排队等待下载…"
    cancel: threading.Event = field(default_factory=threading.Event)


def build_catalog(data_dir: Path) -> dict[str, ModelSpec]:
    root = Path(data_dir) / "models"
    result = {}
    for family, (_, constant, _) in FAMILIES.items():
        for key, info in getattr(models, constant).items():
            version = getattr(info, "version", "")
            directory = {
                "background": root / "background_removal" / version,
                "enhance": root / "image_enhance" / version,
                "depth": root / "depth_anything" / version,
                "interpolation": root / "rife",
                "ocr": root / "PPOCR-v5" / version,
                "face": root / "face_detection" / version,
                "faceswap": root / "face_swap",
                "vocal": root / "vocal_separation",
                "whisper": root / "whisper" / key,
                "sensevoice": root / "whisper" / key,
                "inpaint": root / "subtitle_remove",
                "vad": root / "vad" / key,
                "punctuation": root / "punctuation" / info.name,
                "tts": root / "tts" / key,
            }[family]
            resources = []
            for item in fields(info):
                if not item.name.endswith("filename"):
                    continue
                prefix = item.name.removesuffix("filename")
                filenames = getattr(info, item.name)
                urls = getattr(info, prefix + "url", "")
                if not filenames or not urls:
                    continue
                if prefix == "cls_" and not info.use_angle_cls:
                    continue
                names, links = filenames.split(","), urls.split(",")
                if len(names) != len(links):
                    raise ValueError(f"模型资源配置不匹配: {key}/{item.name}")
                fallback_raw = getattr(info, prefix + "fallback_url", "") or ""
                fallback_groups = fallback_raw.split(",") if fallback_raw else []
                for idx, (name, url) in enumerate(zip(names, links)):
                    name, url = name.strip(), url.strip()
                    aliases = (root / "vocal" / name,) if family == "vocal" else ()
                    fb_group = fallback_groups[idx] if idx < len(fallback_groups) else ""
                    fb_urls = tuple(u.strip() for u in fb_group.split("|") if u.strip())
                    resources.append(Resource(directory / name, url, aliases, fallback_urls=fb_urls))
            for prefix in ("data_dir", "dict_dir"):
                name, url = getattr(info, prefix + "_name", ""), getattr(info, prefix + "_url", "")
                if name and url:
                    fb_raw = getattr(info, prefix + "_fallback_url", "") or ""
                    fb_urls = tuple(u.strip() for u in fb_raw.split("|") if u.strip())
                    resources.append(Resource(directory / name, url, archive=True, fallback_urls=fb_urls))
            model_id = f"{family}:{key}"
            result[model_id] = ModelSpec(model_id, key, family, info.display_name, info.size_mb,
                                        f"{info.quality} · {info.performance}", tuple(resources))
    return result


class ModelStore:
    def __init__(self, data_dir, client_factory=None):
        self.data_dir = Path(data_dir)
        self.catalog = build_catalog(self.data_dir)
        self.jobs: dict[str, DownloadJob] = {}
        self._lock = threading.RLock()
        self._clients = client_factory or (lambda: httpx.Client(follow_redirects=True, timeout=60))
        self._users = []
        self._runtimes = []
        self._queue = Queue()
        self._workers = []

    def register_runtime(self, view):
        self._runtimes = [ref for ref in self._runtimes if ref() is not None]
        self._runtimes.append(weakref.ref(view))

    def register_tool(self, view, model_id, loaded, busy, refresh):
        # Store only weak references: a closed tool must not keep its ONNX session alive.
        self._users.append((weakref.ref(view), model_id, loaded, busy, refresh))

    def in_use(self, spec):
        paths = {r.path for r in spec.resources}
        for ref in self._runtimes:
            view = ref()
            if view is not None:
                for key in view._resident_ids | view._task_ids:
                    if any(r.path in paths for r in self.catalog[key].resources):
                        return True
        for ref, identify, loaded, busy, _ in self._users:
            view = ref()
            if view is None or getattr(view, "is_destroyed", False):
                continue
            current = self.catalog.get(identify(view))
            if current and paths.intersection(r.path for r in current.resources) and (loaded(view) or busy(view)):
                return True
        return False

    def notify_tools(self):
        self._users = [user for user in self._users if user[0]() is not None]
        for ref, _, _, busy, refresh in self._users:
            view = ref()
            if view is not None and not busy(view) and not getattr(view, "is_destroyed", False):
                try:
                    refresh(view)
                except Exception:
                    pass

    def _refresh_after_download(self):
        pages = {}
        for ref, *_ in self._users:
            view = ref()
            if view is not None and not getattr(view, "is_destroyed", False):
                page = getattr(view, "_page", None)
                if page is not None:
                    pages[id(page)] = page
        for page in pages.values():
            async def update_page(target=page):
                self.notify_tools()
                try:
                    target.update()
                except Exception:
                    pass
            try:
                page.run_task(update_page)
            except RuntimeError:
                pass  # The window can close while a download finishes.

    def inventory(self, spec):
        paths = [resource.existing() for resource in spec.resources]
        complete = bool(paths) and all(paths)
        state = "downloaded" if complete else "partial" if any(paths) else "missing"
        return state, self._disk_bytes(p for p in paths if p is not None)

    @staticmethod
    def _disk_bytes(paths):
        seen, total = set(), 0
        for path in paths:
            for file in path.rglob("*") if path.is_dir() else [path]:
                if file.is_file():
                    stat = file.stat()
                    identity = (stat.st_dev, stat.st_ino)
                    if identity not in seen:
                        seen.add(identity)
                        total += stat.st_size
        return total

    def disk_usage(self):
        root = self.data_dir / "models"
        return self._disk_bytes([root]) if root.exists() else 0

    def start(self, model_id):
        with self._lock:
            previous = self.jobs.get(model_id)
            if previous and previous.state in ACTIVE_DOWNLOAD_STATES:
                return previous
            spec = self.catalog[model_id]
            active_paths = {r.path for key, job in self.jobs.items() if job.state in ACTIVE_DOWNLOAD_STATES
                            for r in self.catalog[key].resources}
            if active_paths.intersection(r.path for r in spec.resources):
                raise RuntimeError("共享文件正在下载，请等待当前任务完成")
            job = DownloadJob()
            self.jobs[model_id] = job
            self._queue.put((spec, job))
            self._workers = [worker for worker in self._workers if worker.is_alive()]
            while len(self._workers) < 2:
                worker = threading.Thread(target=self._download_worker, daemon=True)
                self._workers.append(worker)
                worker.start()
            return job

    def cancel(self, model_id):
        with self._lock:
            job = self.jobs.get(model_id)
            if job is None or job.state not in ACTIVE_DOWNLOAD_STATES:
                return
            job.cancel.set()
            if job.state == "queued":
                job.state, job.message = "cancelled", "已取消，已完成的文件会保留"
            else:
                job.message = "正在取消…"

    def _download_worker(self):
        while True:
            try:
                spec, job = self._queue.get(timeout=30)
            except Empty:
                with self._lock:
                    # Recheck under the same lock used by start(), so a new
                    # queued job cannot be abandoned while this worker exits.
                    if self._queue.empty():
                        self._workers.remove(threading.current_thread())
                        return
                continue
            try:
                self._download(spec, job)
            finally:
                self._queue.task_done()

    def _download(self, spec, job):
        try:
            if job.cancel.is_set():
                raise InterruptedError()
            job.state, job.message = "downloading", "准备下载…"
            with self._clients() as client:
                for index, resource in enumerate(spec.resources):
                    if job.cancel.is_set():
                        raise InterruptedError()
                    if resource.existing():
                        continue
                    resource.path.parent.mkdir(parents=True, exist_ok=True)
                    # Each transfer gets its own temporary file, never mistaken for a model.
                    with tempfile.TemporaryDirectory(prefix=".download-", dir=resource.path.parent) as scratch:
                        temporary = Path(scratch) / "payload"
                        candidate_urls = [u for u in (resource.url, *resource.fallback_urls) if u]
                        last_err: Exception | None = None
                        for attempt_idx, target_url in enumerate(candidate_urls):
                            if job.cancel.is_set():
                                raise InterruptedError()
                            if temporary.exists():
                                temporary.unlink()
                            prefix_label = f"{index + 1}/{len(spec.resources)} · {resource.path.name}"
                            if attempt_idx > 0:
                                job.message = f"{prefix_label}（备用源 {attempt_idx}）"
                            else:
                                job.message = prefix_label
                            try:
                                with client.stream("GET", target_url) as response:
                                    response.raise_for_status()
                                    ctype = (response.headers.get("content-type") or "").lower()
                                    if resource.path.suffix.lower() in {".onnx", ".bin", ".gz"} and ctype.startswith("text/html"):
                                        raise RuntimeError("返回了无效的网页响应而非模型文件")
                                    # iter_bytes() decodes HTTP compression. Content-Length
                                    # describes the wire payload in that case.
                                    expected = (0 if response.headers.get("content-encoding") else
                                                int(response.headers.get("content-length", 0)))
                                    received = 0
                                    with temporary.open("wb") as output:
                                        for chunk in response.iter_bytes(65536):
                                            if job.cancel.is_set():
                                                raise InterruptedError()
                                            output.write(chunk)
                                            received += len(chunk)
                                            job.progress = (index + (min(received / expected, 1) if expected else 0)) / len(spec.resources)
                                            job.message = f"{index + 1}/{len(spec.resources)} · {received / 1048576:.1f} MB" + (f" / {expected / 1048576:.1f} MB" if expected else "")
                                    if received == 0 or (expected and received != expected):
                                        raise RuntimeError("文件下载不完整，请重试")
                                last_err = None
                                break
                            except InterruptedError:
                                raise
                            except Exception as err:
                                last_err = err
                                if attempt_idx + 1 >= len(candidate_urls):
                                    raise
                        if last_err is not None:
                            raise last_err
                        if job.cancel.is_set():
                            raise InterruptedError()
                        if resource.archive:
                            extracted = Path(scratch) / "extracted"
                            extracted.mkdir()
                            with tarfile.open(temporary) as archive:
                                archive.extractall(extracted, filter="data")
                            candidates = [p for p in extracted.rglob(resource.path.name) if p.is_dir()]
                            source = extracted / resource.path.name
                            if not source.is_dir() and len(candidates) == 1:
                                source = candidates[0]
                            if not source.is_dir() or not any(source.iterdir()):
                                raise RuntimeError(f"压缩包缺少 {resource.path.name}")
                            if job.cancel.is_set():
                                raise InterruptedError()
                            source.replace(resource.path)
                        else:
                            temporary.replace(resource.path)
            if job.cancel.is_set():
                raise InterruptedError()
            job.state, job.progress, job.message = "complete", 1, "下载完成"
        except InterruptedError:
            job.state, job.message = "cancelled", "已取消，已完成的文件会保留"
        except Exception as error:
            job.state, job.message = "error", str(error)
        finally:
            self._refresh_after_download()

    def busy(self, spec):
        paths = {r.path for r in spec.resources}
        return self.in_use(spec) or any(
            job.state in ACTIVE_DOWNLOAD_STATES and paths.intersection(r.path for r in self.catalog[key].resources)
            for key, job in self.jobs.copy().items())

    def delete(self, model_id):
        return self.delete_many([model_id])

    def delete_many(self, model_ids):
        with self._lock:
            selected = set(model_ids)
            specs = [self.catalog[key] for key in selected]
            for spec in specs:
                if self.busy(spec):
                    raise RuntimeError(f"{spec.name} 正在使用或下载，请先释放或取消")
            # Shared resources stay while another installed model still requires them.
            protected = {r.path for other in self.catalog.values() if other.id not in selected
                         and self.inventory(other)[0] == "downloaded" for r in other.resources}
            removed = 0
            for spec in specs:
                for resource in spec.resources:
                    if resource.path in protected:
                        continue
                    for path in (resource.path, *resource.aliases):
                        if path.exists():
                            if path.is_dir():
                                shutil.rmtree(path)
                            else:
                                path.unlink()
                            removed += 1
                self.jobs.pop(spec.id, None)
            return removed


_stores = {}
_stores_lock = threading.Lock()


def get_model_store(config_service):
    directory = Path(config_service.get_data_dir())
    # Canonicalize only the cache key. Keep the configured path for inventory
    # and presentation, just as the data-storage settings do.
    cache_key = directory.resolve()
    with _stores_lock:
        if cache_key not in _stores:
            _stores[cache_key] = ModelStore(directory)
        return _stores[cache_key]


def vocal_model_path(config_service, filename):
    root = Path(config_service.get_data_dir()) / "models"
    canonical = root / "vocal_separation" / filename
    legacy = root / "vocal" / filename
    return canonical if canonical.exists() or not legacy.exists() else legacy
