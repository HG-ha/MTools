"""Shared inventory and transactional installation of external command-line tools."""

from dataclasses import dataclass
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import threading
from queue import Queue, Empty

from services.ffmpeg_service import FFmpegService
from services.image_service import ImageService
from services.model_store import DownloadJob, ACTIVE_DOWNLOAD_STATES


@dataclass(frozen=True)
class ExtensionSpec:
    key: str
    name: str
    purpose: str
    windows_only: bool = False


EXTENSIONS = {
    spec.key: spec for spec in (
        ExtensionSpec('ffmpeg', 'FFmpeg / FFprobe', '音视频转换、压缩、增强、插帧、字幕与深度视频'),
        ExtensionSpec('pngquant', 'pngquant', 'PNG 标准与极限压缩'),
        ExtensionSpec('mozjpeg', 'MozJPEG', 'JPEG 标准与极限压缩', windows_only=True),
    )
}


@dataclass(frozen=True)
class ExtensionInfo:
    state: str
    path: str = ''
    version: str = ''
    message: str = ''
    managed: bool = False


class _InstallConfig:
    def __init__(self, directory):
        self.directory = Path(directory)

    def get_data_dir(self):
        return self.directory

    def get_temp_dir(self):
        path = self.directory / 'temp'
        path.mkdir(parents=True, exist_ok=True)
        return path


class _StagedFFmpeg(FFmpegService):
    @property
    def ffmpeg_dir(self):
        # Never let the legacy-directory fallback replace an installation in use.
        return self.config_service.get_data_dir() / 'tools' / 'ffmpeg'


class ExtensionStore:
    def __init__(self, config):
        self.config = config
        self.root = Path(config.get_data_dir()) / 'tools'
        self.jobs = {}
        self._lock = threading.RLock()
        self._queue = Queue()
        self._worker = None

    @staticmethod
    def supported(key):
        return not EXTENSIONS[key].windows_only or platform.system() == 'Windows'

    def binaries(self, key, directory=None):
        root = Path(directory) if directory is not None else self.root / key
        windows = platform.system() == 'Windows'
        if key == 'ffmpeg':
            return [root / 'bin' / (name + ('.exe' if windows else '')) for name in ('ffmpeg', 'ffprobe')]
        if key == 'mozjpeg':
            return [root / 'shared' / 'Release' / 'cjpeg.exe']
        return [root / 'pngquant' / 'pngquant.exe' if windows else root / 'pngquant']

    @staticmethod
    def _version(path, key):
        result = subprocess.run([str(path), '-version' if key != 'pngquant' else '--version'],
                                capture_output=True, text=True, errors='replace', timeout=4,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        text = (result.stdout or result.stderr).strip()
        if result.returncode != 0 or not text:
            raise RuntimeError(f'无法运行 {Path(path).name}（退出码 {result.returncode}）')
        return text.splitlines()[0][:180]

    def inspect(self, key):
        if not self.supported(key):
            return ExtensionInfo('unsupported', message='此平台使用内置 Pillow 处理 JPEG，无需安装')
        directory = self.root / key
        paths = self.binaries(key)
        managed = directory.is_dir() and not directory.is_symlink() and all(
            p.resolve().is_relative_to(directory.resolve()) for p in paths)
        if not any(p.exists() for p in paths) and not directory.exists():
            if key == 'ffmpeg':
                ff = FFmpegService(self.config)
                paths = [ff.get_ffmpeg_path(), ff.get_ffprobe_path()]
                paths = [Path(shutil.which(str(p)) or str(p)) if p else None for p in paths]
            else:
                image = ImageService(self.config)
                paths = [image.pngquant_path if key == 'pngquant' else image.mozjpeg_path]
            managed = False
        if not any(p and p.is_file() for p in paths):
            return ExtensionInfo('missing', message='尚未安装')
        try:
            if not all(p and p.is_file() for p in paths):
                raise RuntimeError('文件不完整，请安装或修复')
            versions = [self._version(p, key) for p in paths]
            return ExtensionInfo('installed' if managed else 'external', str(paths[0]), versions[0],
                                 '数据目录中的扩展' if managed else '使用系统或旧目录中的工具', managed)
        except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
            return ExtensionInfo('broken', str(paths[0] or ''), message=str(exc), managed=managed)

    def scan(self):
        return {key: self.inspect(key) for key in EXTENSIONS}

    def _ensure_idle(self, key):
        from services.model_store import get_model_store
        store = get_model_store(self.config)
        if any(getattr(ref(), '_model_task_active', False) for ref in store._runtimes):
            raise RuntimeError('请等待当前模型处理任务结束后再更改扩展')
        import psutil
        directory = (self.root / key).resolve()
        for process in psutil.Process().children(recursive=True):
            try:
                if Path(process.exe()).resolve().is_relative_to(directory):
                    raise RuntimeError('扩展正在被处理任务使用，请结束任务后重试')
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue

    def start(self, key):
        if not self.supported(key):
            raise ValueError('此平台无需安装该扩展')
        with self._lock:
            if key in self.jobs and self.jobs[key].state in ACTIVE_DOWNLOAD_STATES:
                return self.jobs[key]
            self._ensure_idle(key)
            job = DownloadJob(message='排队等待安装…')
            self.jobs[key] = job
            self._queue.put((key, job))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, daemon=True, name='ExtensionInstaller')
                self._worker.start()
            return job

    def cancel(self, key):
        with self._lock:
            job = self.jobs.get(key)
            if job and job.state in ACTIVE_DOWNLOAD_STATES:
                job.cancel.set()

    def _install(self, key, staging, progress):
        config = _InstallConfig(staging)
        if key == 'ffmpeg':
            return _StagedFFmpeg(config).download_ffmpeg(progress)
        image = ImageService(config)
        return (image._download_pngquant if key == 'pngquant' else image._download_mozjpeg)(progress)

    def _run(self):
        while True:
            try:
                key, job = self._queue.get(timeout=1)
            except Empty:
                with self._lock:
                    if self._queue.empty():
                        self._worker = None
                        return
                continue
            try:
                if job.cancel.is_set():
                    raise InterruptedError('已取消')
                job.state = 'downloading'
                self.root.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='.install-', dir=self.root) as tmp:
                    def progress(value, message):
                        if job.cancel.is_set():
                            raise InterruptedError('已取消')
                        job.progress, job.message = max(0, min(1, value)), message
                    ok, message = self._install(key, Path(tmp), progress)
                    if job.cancel.is_set():
                        raise InterruptedError('已取消')
                    if not ok:
                        raise RuntimeError(message)
                    candidate = Path(tmp) / 'tools' / key
                    for binary in self.binaries(key, candidate):
                        self._version(binary, key)
                    with self._lock:
                        if job.cancel.is_set():
                            raise InterruptedError('已取消')
                        self._ensure_idle(key)
                        destination = self.root / key
                        if destination.is_symlink():
                            raise RuntimeError('安装目录是外部目录的链接，请先更改存储位置')
                        backup = Path(tmp) / 'previous'
                        if destination.exists():
                            destination.replace(backup)
                        try:
                            candidate.replace(destination)
                        except Exception:
                            if backup.exists():
                                backup.replace(destination)
                            raise
                        job.state, job.progress, job.message = 'complete', 1, '安装完成'
            except InterruptedError:
                job.state, job.message = 'cancelled', '已取消，原有扩展保留'
            except Exception as exc:
                job.state, job.message = 'error', str(exc)
            finally:
                self._queue.task_done()

    def delete(self, key):
        if key not in EXTENSIONS:
            raise ValueError("未知扩展")
        with self._lock:
            if key in self.jobs and self.jobs[key].state in ACTIVE_DOWNLOAD_STATES:
                raise RuntimeError('请先取消安装并等待安装任务退出')
            self._ensure_idle(key)
            path = self.root / key
            if path.is_symlink():
                raise RuntimeError('外部扩展目录不能在此卸载')
            if path.exists():
                shutil.rmtree(path)
            self.jobs.pop(key, None)


_stores = {}
_lock = threading.Lock()


def get_extension_store(config):
    key = Path(config.get_data_dir()).resolve()
    with _lock:
        if key not in _stores:
            _stores[key] = ExtensionStore(config)
        return _stores[key]
