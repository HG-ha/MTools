"""Shared inventory, update checking, and transactional installation of external command-line tools."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Any, Callable
import zipfile

import httpx

from services.ffmpeg_service import FFmpegService
from services.image_service import ImageService
from services.model_store import ACTIVE_DOWNLOAD_STATES, DownloadJob


@dataclass(frozen=True)
class ExtensionSpec:
    key: str
    name: str
    purpose: str
    windows_only: bool = False
    supports_backend_choice: bool = False
    github_repo: str = ''


AI_ENGINE_KEYS = ('llama_cpp', 'sd_cpp')

EXTENSIONS = {
    spec.key: spec
    for spec in (
        ExtensionSpec(
            'llama_cpp',
            'AI 对话与识图引擎 (llama.cpp)',
            '驱动本地智能对话、深度思考、图片问答与文档表格识别',
            supports_backend_choice=True,
            github_repo='ggml-org/llama.cpp',
        ),
        ExtensionSpec(
            'sd_cpp',
            'AI 绘画引擎 (stable-diffusion.cpp)',
            '驱动本地文字生图与参考图创作',
            supports_backend_choice=True,
            github_repo='leejet/stable-diffusion.cpp',
        ),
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
    backend: str = ''
    installed_tag: str = ''
    latest_tag: str = ''
    update_available: bool = False
    can_rollback: bool = False
    rollback_tag: str = ''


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


def _move_dir_resilient(src: Path, dst: Path, *, attempts: int = 8) -> None:
    """跨平台稳健的目录移动。

    Windows 上刚解压/刚运行过 --version 的目录常被杀毒软件、索引服务或残留句柄短暂占用，
    直接 rename 会抛出 [WinError 5] 拒绝访问。先退避重试 rename；仍失败则复制后再清理源目录
    （复制只需读权限，不受句柄占用影响）。
    """
    last_exc: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            src.replace(dst)
            return
        except OSError as exc:
            last_exc = exc
            if not src.exists():
                raise
            time.sleep(min(2.0, 0.15 * (2 ** i)))
    try:
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, symlinks=True)
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        if last_exc is not None:
            raise last_exc
        raise
    shutil.rmtree(src, ignore_errors=True)


def _cfg_get(config: Any, key: str, default: Any = None) -> Any:
    getter = getattr(config, 'get_config_value', None)
    if callable(getter):
        try:
            return getter(key, default)
        except Exception:
            return default
    return default


def _cfg_set(config: Any, key: str, value: Any) -> None:
    setter = getattr(config, 'set_config_value', None)
    if callable(setter):
        try:
            setter(key, value)
        except Exception:
            pass


def _resolve_default_backend(sys_name: str, machine: str) -> str:
    m = (machine or '').lower()
    if sys_name == 'Darwin':
        return 'metal' if ('arm' in m or 'aarch64' in m) else 'cpu'
    if sys_name in ('Windows', 'Linux'):
        return 'vulkan'
    return 'cpu'


def select_ai_engine_asset(
    key: str,
    assets: list[dict[str, Any]],
    *,
    sys_name: str | None = None,
    machine: str | None = None,
    backend: str = 'auto',
) -> tuple[dict[str, Any] | None, str]:
    """Select the best prebuilt archive asset from a llama.cpp or stable-diffusion.cpp GitHub release."""
    sname = sys_name or platform.system()
    mach = (machine or platform.machine() or '').lower()
    is_arm = ('arm' in mach) or ('aarch64' in mach)
    eff_backend = _resolve_default_backend(sname, mach) if backend in ('', 'auto') else backend.lower()

    valid_assets = [
        a for a in assets
        if isinstance(a, dict)
        and str(a.get('name', '')).lower().endswith(('.zip', '.tar.gz', '.tgz'))
        and not str(a.get('name', '')).lower().startswith('cudart-')
        and 'xcframework' not in str(a.get('name', '')).lower()
        and 'android' not in str(a.get('name', '')).lower()
        and '-ui.' not in str(a.get('name', '')).lower()
    ]
    if not valid_assets:
        return None, eff_backend

    def _is_arm_name(n: str) -> bool:
        return ('arm64' in n) or ('aarch64' in n)

    def _is_x64_name(n: str) -> bool:
        return ('x86_64' in n) or ('amd64' in n) or ('x64' in n)

    def _arch_match(n: str) -> bool:
        if is_arm:
            return _is_arm_name(n) and not _is_x64_name(n)
        return _is_x64_name(n) and not _is_arm_name(n)

    def _pick(pred: Callable[[str], bool]) -> dict[str, Any] | None:
        for item in valid_assets:
            if pred(str(item.get('name', '')).lower()):
                return item
        return None

    if key == 'llama_cpp':
        if sname == 'Darwin':
            hit = _pick(lambda n: ('macos' in n or 'darwin' in n) and _arch_match(n))
            return hit, ('metal' if is_arm else 'cpu')

        if sname == 'Windows':
            order = [eff_backend, 'vulkan', 'cpu']
            for bk in dict.fromkeys(order):
                if bk == 'vulkan':
                    hit = _pick(lambda n: 'win-vulkan' in n and _arch_match(n))
                elif bk == 'cuda':
                    hit = _pick(lambda n: 'win-cuda-' in n and _arch_match(n))
                elif bk == 'rocm':
                    hit = _pick(lambda n: ('win-rocm' in n or 'win-hip' in n) and _arch_match(n))
                else:
                    hit = _pick(lambda n: 'win-cpu' in n and _arch_match(n))
                if hit:
                    return hit, bk

        if sname == 'Linux':
            order = [eff_backend, 'vulkan', 'cpu']
            for bk in dict.fromkeys(order):
                if bk == 'vulkan':
                    hit = _pick(lambda n: 'ubuntu-vulkan' in n and _arch_match(n))
                elif bk == 'cuda':
                    hit = _pick(lambda n: 'ubuntu-cuda-' in n and _arch_match(n))
                elif bk == 'rocm':
                    hit = _pick(lambda n: 'ubuntu-rocm-' in n and _arch_match(n))
                else:
                    hit = _pick(
                        lambda n: 'ubuntu-' in n and _arch_match(n)
                        and all(x not in n for x in ('vulkan', 'cuda', 'rocm', 'sycl', 'openvino'))
                    )
                if hit:
                    return hit, bk

    elif key == 'sd_cpp':
        if sname == 'Darwin':
            hit = _pick(lambda n: ('darwin' in n or 'macos' in n) and _arch_match(n))
            return hit, ('metal' if is_arm else 'cpu')

        if sname == 'Windows':
            order = [eff_backend, 'vulkan', 'cpu']
            for bk in dict.fromkeys(order):
                if bk == 'vulkan':
                    hit = _pick(lambda n: 'win-vulkan' in n and _arch_match(n))
                elif bk == 'cuda':
                    hit = _pick(lambda n: 'win-cuda' in n and _arch_match(n))
                elif bk == 'rocm':
                    hit = _pick(lambda n: ('win-rocm' in n or 'win-hip' in n) and _arch_match(n))
                else:
                    hit = _pick(lambda n: ('win-cpu' in n or 'win-avx2' in n) and _arch_match(n))
                if hit:
                    return hit, bk

        if sname == 'Linux':
            order = [eff_backend, 'vulkan', 'cpu']
            for bk in dict.fromkeys(order):
                if bk == 'vulkan':
                    hit = _pick(lambda n: ('linux' in n or 'ubuntu' in n) and 'vulkan' in n and _arch_match(n))
                elif bk == 'rocm':
                    hit = _pick(lambda n: ('linux' in n or 'ubuntu' in n) and 'rocm' in n and _arch_match(n))
                elif bk == 'cuda':
                    hit = _pick(lambda n: ('linux' in n or 'ubuntu' in n) and 'cuda' in n and _arch_match(n))
                else:
                    hit = _pick(
                        lambda n: ('linux' in n or 'ubuntu' in n) and _arch_match(n)
                        and all(x not in n for x in ('vulkan', 'rocm', 'cuda'))
                    )
                if hit:
                    return hit, bk

    return None, eff_backend


class ExtensionStore:
    _pre_modify_hooks: dict[str, list[Callable[[], None]]] = {}

    def __init__(self, config):
        self.config = config
        self.root = Path(config.get_data_dir()) / 'tools'
        self.jobs = {}
        self._lock = threading.RLock()
        self._queue = Queue()
        self._worker = None
        self._latest_tags: dict[str, str] = {}
        self._target_tags: dict[str, str] = {}
        self._last_update_check_ts: float = 0.0

    @classmethod
    def register_pre_modify_hook(cls, key: str, hook: Callable[[], None]) -> None:
        bucket = cls._pre_modify_hooks.setdefault(key, [])
        if hook not in bucket:
            bucket.append(hook)

    @staticmethod
    def supported(key):
        return not EXTENSIONS[key].windows_only or platform.system() == 'Windows'

    @staticmethod
    def backend_options(key: str) -> list[tuple[str, str]]:
        if key not in AI_ENGINE_KEYS:
            return []
        if platform.system() == 'Darwin':
            is_arm = 'arm' in (platform.machine() or '').lower()
            return [('metal', 'Metal GPU (Apple 原生)')] if is_arm else [('cpu', 'CPU')]
        return [
            ('auto', '自动推荐 (Vulkan 通用显卡)'),
            ('vulkan', 'Vulkan (AMD / NVIDIA / 核显)'),
            ('cuda', 'CUDA (NVIDIA 独显专版)'),
            ('rocm', 'ROCm (AMD 独显专版)'),
            ('cpu', 'CPU 纯处理器'),
        ]

    def get_backend_preference(self, key: str) -> str:
        if platform.system() == 'Darwin':
            return _resolve_default_backend('Darwin', platform.machine())
        return str(_cfg_get(self.config, f'ext_{key}_backend', 'auto') or 'auto')

    def set_backend_preference(self, key: str, backend: str) -> None:
        _cfg_set(self.config, f'ext_{key}_backend', backend or 'auto')

    def binaries(self, key, directory=None):
        root = Path(directory) if directory is not None else self.root / key
        windows = platform.system() == 'Windows'
        if key == 'ffmpeg':
            return [root / 'bin' / (name + ('.exe' if windows else '')) for name in ('ffmpeg', 'ffprobe')]
        if key == 'llama_cpp':
            return [root / 'bin' / ('llama-server.exe' if windows else 'llama-server')]
        if key == 'sd_cpp':
            return [root / 'bin' / ('sd-cli.exe' if windows else 'sd-cli')]
        if key == 'mozjpeg':
            return [root / 'shared' / 'Release' / 'cjpeg.exe']
        return [root / 'pngquant' / 'pngquant.exe' if windows else root / 'pngquant']

    def _read_manifest(self, key: str, directory: Path | None = None) -> dict[str, Any]:
        base = Path(directory) if directory is not None else (self.root / key)
        mf = base / 'manifest.json'
        if mf.is_file():
            try:
                return json.loads(mf.read_text(encoding='utf-8'))
            except Exception:
                return {}
        return {}

    def rollback_dir(self, key: str) -> Path:
        return self.root / '.rollback' / key

    def _inspect_rollback(self, key: str) -> tuple[bool, str]:
        rb_dir = self.rollback_dir(key)
        if not rb_dir.is_dir() or rb_dir.is_symlink():
            return False, ''
        bins = self.binaries(key, rb_dir)
        if not bins or not all(p.is_file() for p in bins):
            return False, ''
        mf = self._read_manifest(key, rb_dir)
        tag = str(mf.get('tag') or '').strip()
        return True, (tag or '上一可用版')

    @staticmethod
    def _version(path, key):
        env = os.environ.copy()
        bin_dir = str(Path(path).parent)
        if platform.system() == 'Darwin':
            env['DYLD_LIBRARY_PATH'] = f"{bin_dir}:{env.get('DYLD_LIBRARY_PATH', '')}".rstrip(':')
        elif platform.system() == 'Linux':
            env['LD_LIBRARY_PATH'] = f"{bin_dir}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(':')
        else:
            env['PATH'] = f"{bin_dir};{env.get('PATH', '')}".rstrip(';')

        # 各工具的版本探测参数不同：cjpeg 只认单横线 -version（传 --version 会被当作未知参数，打印用法并以退出码 1 结束）
        if key == 'sd_cpp':
            flags_to_try = ['--version', '--help']
        elif key in ('ffmpeg', 'mozjpeg'):
            flags_to_try = ['-version']
        else:
            flags_to_try = ['--version']
        last_err = ''
        for flag in flags_to_try:
            result = subprocess.run(
                [str(path), flag],
                capture_output=True,
                text=True,
                errors='replace',
                timeout=6,
                env=env,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            text = (result.stdout or result.stderr).strip()
            if result.returncode == 0 and text:
                return text.splitlines()[0][:180]
            last_err = f'退出码 {result.returncode}'
        raise RuntimeError(f'无法运行 {Path(path).name}（{last_err}）')

    def inspect(self, key):
        if not self.supported(key):
            return ExtensionInfo('unsupported', message='此平台使用内置 Pillow 处理 JPEG，无需安装')
        directory = self.root / key
        paths = self.binaries(key)
        managed = directory.is_dir() and not directory.is_symlink() and all(
            p.resolve().is_relative_to(directory.resolve()) for p in paths if p.exists()
        ) and all(p.exists() for p in paths)

        if not any(p.exists() for p in paths) and not directory.exists():
            if key == 'ffmpeg':
                ff = FFmpegService(self.config)
                paths = [ff.get_ffmpeg_path(), ff.get_ffprobe_path()]
                paths = [Path(shutil.which(str(p)) or str(p)) if p else None for p in paths]
            elif key in AI_ENGINE_KEYS:
                exe_name = 'llama-server' if key == 'llama_cpp' else 'sd-cli'
                found = shutil.which(exe_name)
                paths = [Path(found) if found else None]
            else:
                image = ImageService(self.config)
                paths = [image.pngquant_path if key == 'pngquant' else image.mozjpeg_path]
            managed = False

        latest_tag = self._latest_tags.get(key, '')
        can_rb, rb_tag = self._inspect_rollback(key)
        if not any(p and p.is_file() for p in paths):
            return ExtensionInfo(
                'missing',
                message=f'尚未安装（最新官方版 {latest_tag}）' if latest_tag else '尚未安装',
                latest_tag=latest_tag,
                can_rollback=can_rb,
                rollback_tag=rb_tag,
            )
        try:
            if not all(p and p.is_file() for p in paths):
                raise RuntimeError('文件不完整，请安装或修复')
            versions = [self._version(p, key) for p in paths]
            mf = self._read_manifest(key) if managed else {}
            inst_tag = str(mf.get('tag') or '')
            inst_backend = str(mf.get('backend') or '')
            upd_avail = bool(managed and latest_tag and inst_tag and latest_tag != inst_tag)
            ver_line = versions[0]
            if inst_tag or inst_backend:
                tag_part = f'[{inst_tag} · {inst_backend.upper()}] ' if inst_backend else f'[{inst_tag}] '
                ver_line = tag_part + ver_line
            return ExtensionInfo(
                'installed' if managed else 'external',
                str(paths[0]),
                ver_line[:180],
                '数据目录中的扩展' if managed else '使用系统环境变量中的工具',
                managed,
                backend=inst_backend,
                installed_tag=inst_tag,
                latest_tag=latest_tag,
                update_available=upd_avail,
                can_rollback=can_rb,
                rollback_tag=rb_tag,
            )
        except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
            return ExtensionInfo(
                'broken',
                str(paths[0] or ''),
                message=str(exc),
                managed=managed,
                latest_tag=latest_tag,
                can_rollback=can_rb,
                rollback_tag=rb_tag,
            )

    def scan(self):
        return {key: self.inspect(key) for key in EXTENSIONS}

    # ── 官方 GitHub Release 版本自动检测与加速下载 ──

    @staticmethod
    def _build_github_candidates(
        raw_url: str,
        *,
        for_api: bool = False,
    ) -> list[tuple[str, str, str | None]]:
        """构建按网络环境智能排序的 (候选名称, 请求URL, 本地代理地址或None) 列表。

        优先级规则：
        1. 若用户已开启软件内置「GitHub 加速」本地隧道（LocalGithubAccelProxy），最优先走本机免证书净网隧道；
        2. 中国大陆网络环境（check_needs_proxy() == True）：优先走高可用加速镜像（避免直连 github.com 卡在几 KB/s 不超时），最后官方直连兜底；
        3. 海外直连畅通环境：优先官方直连，镜像兜底。
        """
        is_github = any(h in (raw_url or '').lower() for h in ('github.com', 'githubusercontent.com'))
        if not is_github:
            return [('官方直连', raw_url, None)]

        candidates: list[tuple[str, str, str | None]] = []

        local_proxy: str | None = None
        try:
            from services.github_accel_service import LocalGithubAccelProxy
            lp = LocalGithubAccelProxy.instance().proxy_url
            if lp:
                local_proxy = lp
        except Exception:
            pass

        if local_proxy:
            candidates.append(('本机GitHub加速', raw_url, local_proxy))

        mirror_entries: list[tuple[str, str, str | None]] = []
        try:
            from services.github_accel_service import DEFAULT_MIRRORS
            for m in DEFAULT_MIRRORS:
                if for_api and not m.get('supports_api', True):
                    continue
                base = str(m.get('base') or '').rstrip('/')
                if base:
                    mirror_entries.append((str(m.get('name') or '加速镜像'), f'{base}/{raw_url}', None))
        except Exception:
            pass

        prefer_mirror = False
        try:
            from utils.network_utils import check_needs_proxy
            prefer_mirror = bool(check_needs_proxy())
        except Exception:
            prefer_mirror = False

        direct_entry = ('官方直连', raw_url, None)
        if prefer_mirror:
            candidates.extend(mirror_entries)
            candidates.append(direct_entry)
        else:
            candidates.append(direct_entry)
            candidates.extend(mirror_entries)

        return candidates

    @staticmethod
    def _verify_archive_magic(path: Path) -> bool:
        """校验下载的压缩包头部魔数，防止镜像节点返回 HTTP 200 的 HTML 报错页被误判为成功。"""
        if not path.is_file() or path.stat().st_size < 16:
            return False
        name_lower = path.name.lower()
        try:
            with path.open('rb') as fh:
                head = fh.read(6)
        except OSError:
            return False
        if name_lower.endswith('.zip'):
            return head[:2] == b'PK'
        if name_lower.endswith(('.tar.gz', '.tgz')):
            return head[:2] == b'\x1f\x8b'
        if name_lower.endswith('.tar.xz'):
            return head[:6] == b'\xfd7zXZ\x00'
        return True

    def _fetch_github_releases(self, repo: str, *, per_page: int = 12, timeout: float = 7.0) -> list[dict[str, Any]]:
        api_url = f'https://api.github.com/repos/{repo}/releases?per_page={max(1, int(per_page))}'
        headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'MTools-Desktop'}
        candidates = self._build_github_candidates(api_url, for_api=True)

        for _src_name, cand_url, proxy_url in candidates:
            try:
                client_kwargs: dict[str, Any] = {
                    'follow_redirects': True,
                    'timeout': timeout,
                    'headers': headers,
                }
                if proxy_url:
                    client_kwargs['proxy'] = proxy_url
                with httpx.Client(**client_kwargs) as client:
                    resp = client.get(cand_url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list) and data:
                            return data
            except Exception:
                continue

        raise RuntimeError(f'无法连接 GitHub 获取 {repo} 最新版本，请检查网络或开启 GitHub 加速')

    def list_available_ai_releases(self, key: str, *, backend: str | None = None, limit: int = 12) -> list[dict[str, Any]]:
        spec = EXTENSIONS[key]
        pref = backend or self.get_backend_preference(key)
        releases = self._fetch_github_releases(spec.github_repo, per_page=max(6, limit))
        matched: list[dict[str, Any]] = []
        for rel in releases:
            if rel.get('draft'):
                continue
            asset, eff_bk = select_ai_engine_asset(key, rel.get('assets') or [], backend=pref)
            if asset is None:
                continue
            tag = str(rel.get('tag_name') or '').strip()
            if not tag:
                continue
            dl_url = str(asset.get('browser_download_url') or '').strip()
            raw_digest = str(asset.get('digest') or '').strip()
            sha256_hex = ''
            if raw_digest.lower().startswith('sha256:'):
                cand_hex = raw_digest.split(':', 1)[1].strip().lower()
                if len(cand_hex) == 64 and all(c in '0123456789abcdef' for c in cand_hex):
                    sha256_hex = cand_hex
            pub_raw = str(rel.get('published_at') or '')[:10]
            matched.append({
                'tag': tag,
                'published_at': pub_raw,
                'backend': eff_bk,
                'asset_name': str(asset['name']),
                'download_url': dl_url,
                'size_bytes': int(asset.get('size') or 0),
                'sha256': sha256_hex,
            })
        if matched and matched[0]['tag']:
            self._latest_tags[key] = matched[0]['tag']
        return matched

    def resolve_latest_ai_release(
        self,
        key: str,
        *,
        backend: str | None = None,
        target_tag: str = '',
    ) -> dict[str, Any]:
        spec = EXTENSIONS[key]
        avail = self.list_available_ai_releases(key, backend=backend, limit=15)
        want = (target_tag or '').strip()
        if want:
            hit = next((r for r in avail if r['tag'].lower() == want.lower()), None)
            if hit is not None:
                return hit
            raise RuntimeError(f'未在近期官方版本中找到 {want} 的适配预编译包')
        if avail:
            return avail[0]
        raise RuntimeError(f'未在 {spec.github_repo} 官方 Release 中找到适配当前系统架构的预编译包')

    def check_updates(self, *, force: bool = False) -> dict[str, ExtensionInfo]:
        now = time.monotonic()
        if not force and self._last_update_check_ts > 0 and (now - self._last_update_check_ts) < 21600:
            return self.scan()
        any_ok = False
        for key in AI_ENGINE_KEYS:
            try:
                self.resolve_latest_ai_release(key)
                any_ok = True
            except Exception:
                continue
        if any_ok:
            self._last_update_check_ts = now
        return self.scan()

    def _run_pre_modify_hooks(self, key: str) -> None:
        for hook in list(self._pre_modify_hooks.get(key, ())):
            try:
                hook()
            except RuntimeError:
                raise
            except Exception:
                pass

    def _ensure_no_active_tasks(self, key):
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

    def _ensure_idle(self, key):
        from services.model_store import get_model_store
        store = get_model_store(self.config)
        if any(getattr(ref(), '_model_task_active', False) for ref in store._runtimes):
            raise RuntimeError('请等待当前模型处理任务结束后再更改扩展')
        self._run_pre_modify_hooks(key)
        import psutil
        directory = (self.root / key).resolve()
        for process in psutil.Process().children(recursive=True):
            try:
                if Path(process.exe()).resolve().is_relative_to(directory):
                    raise RuntimeError('扩展正在被处理任务使用，请结束任务后重试')
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue

    def start(self, key, *, target_tag: str = ''):
        if not self.supported(key):
            raise ValueError('此平台无需安装该扩展')
        with self._lock:
            if key in self.jobs and self.jobs[key].state in ACTIVE_DOWNLOAD_STATES:
                return self.jobs[key]
            # 提前拦截运行中的处理任务，但延后破坏性 pre-modify hook（卸载空闲 llama-server）至 _run() 替换阶段
            self._ensure_no_active_tasks(key)
            if target_tag:
                self._target_tags[key] = str(target_tag).strip()
            else:
                self._target_tags.pop(key, None)
            job = DownloadJob(message=f'准备切换至 {target_tag}…' if target_tag else '排队等待安装…')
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

    def _download_with_fallback(
        self,
        url: str,
        dest: Path,
        progress: Callable[[float, str], None],
        label: str,
        *,
        expected_sha256: str = '',
    ) -> None:
        import hashlib as _hashlib

        candidates = self._build_github_candidates(url, for_api=False)
        req_timeout = httpx.Timeout(connect=8.0, read=25.0, write=15.0, pool=8.0)
        want_sha = (expected_sha256 or '').strip().lower()

        last_exc: Exception | None = None
        skipped_unverified_mirror = False
        for src_tag, cand, proxy_url in candidates:
            # 缺少官方 SHA-256 摘要时，拒绝信任第三方镜像，仅允许官方直连或 TLS 校验的本机加速隧道
            is_third_party_mirror = src_tag not in ('官方直连', '本机GitHub加速') and cand != url
            if is_third_party_mirror and not want_sha:
                skipped_unverified_mirror = True
                continue
            try:
                dest.unlink(missing_ok=True)
                headers = {'User-Agent': 'MTools-Desktop'}
                client_kwargs: dict[str, Any] = {
                    'follow_redirects': True,
                    'timeout': req_timeout,
                    'headers': headers,
                }
                if proxy_url:
                    client_kwargs['proxy'] = proxy_url
                with httpx.Client(**client_kwargs) as client:
                    with client.stream('GET', cand) as resp:
                        resp.raise_for_status()
                        total = 0 if resp.headers.get('content-encoding') else int(resp.headers.get('content-length') or 0)
                        received = 0
                        hasher = _hashlib.sha256() if want_sha else None
                        t_last = time.monotonic()
                        b_last = 0
                        ema_bps = 0.0
                        with dest.open('wb') as fh:
                            for chunk in resp.iter_bytes(65536):
                                fh.write(chunk)
                                if hasher is not None:
                                    hasher.update(chunk)
                                received += len(chunk)
                                now = time.monotonic()
                                dt = now - t_last
                                if dt >= 0.25:
                                    inst = (received - b_last) / dt
                                    ema_bps = inst if ema_bps <= 0 else (0.35 * inst + 0.65 * ema_bps)
                                    t_last, b_last = now, received
                                ratio = (min(received / total, 0.92) if total else 0.45)
                                mb_txt = f'{received / 1048576:.1f} MB' + (f' / {total / 1048576:.1f} MB' if total else '')
                                spd_txt = f' · {ema_bps / 1048576:.1f} MB/s' if ema_bps >= 104857.6 else (
                                    f' · {ema_bps / 1024:.0f} KB/s' if ema_bps > 1024 else ''
                                )
                                progress(ratio, f'{label} ({src_tag}) · {mb_txt}{spd_txt}')
                        if received == 0 or (total and received != total):
                            raise RuntimeError('下载字节数不完整')
                        if not self._verify_archive_magic(dest):
                            raise RuntimeError(f'{src_tag} 返回了非预期的文件内容（非有效压缩包）')
                        if hasher is not None and hasher.hexdigest().lower() != want_sha:
                            raise RuntimeError(f'{src_tag} 下载文件 SHA-256 校验不匹配')
                        return
            except InterruptedError:
                dest.unlink(missing_ok=True)
                raise
            except Exception as exc:
                dest.unlink(missing_ok=True)
                last_exc = exc
                continue
        if last_exc is None and skipped_unverified_mirror:
            raise RuntimeError('官方源未提供 SHA-256 摘要，已拒绝未校验的第三方镜像下载')
        hint = '（部分无 SHA-256 摘要的第三方镜像已跳过）' if skipped_unverified_mirror else ''
        raise RuntimeError(f'下载失败{hint}: {last_exc}')

    def _install_ai_engine(self, key: str, staging: Path, progress: Callable[[float, str], None]) -> tuple[bool, str]:
        wanted_tag = self._target_tags.pop(key, '')
        progress(0.03, f'正在定位官方版本 {wanted_tag}…' if wanted_tag else '正在查询官方最新构建版本…')
        rel = self.resolve_latest_ai_release(key, target_tag=wanted_tag)
        asset_name = Path(str(rel['asset_name'])).name
        archive_path = staging / asset_name
        expected_sha256 = str(rel.get('sha256') or '')
        self._download_with_fallback(
            rel['download_url'],
            archive_path,
            progress,
            rel['tag'],
            expected_sha256=expected_sha256,
        )

        progress(0.94, '正在解压并校验引擎组件…')
        extracted = staging / 'extracted'
        extracted.mkdir(parents=True, exist_ok=True)
        lower_name = asset_name.lower()
        if lower_name.endswith('.zip'):
            from utils.file_utils import safe_extract_zip
            with zipfile.ZipFile(archive_path) as zf:
                safe_extract_zip(zf, extracted)
        else:
            extracted_root = extracted.resolve()

            def _safe_tar_filter(member: tarfile.TarInfo, dest_path: str) -> tarfile.TarInfo:
                filtered = tarfile.tar_filter(member, dest_path)
                if filtered.issym() or filtered.islnk():
                    link_target = filtered.linkname or ''
                    if os.path.isabs(link_target) or link_target.startswith(('/', '\\')):
                        raise RuntimeError(f'压缩包包含不安全的绝对链接: {filtered.name} -> {link_target}')
                    if filtered.issym():
                        resolved_target = (extracted_root / filtered.name).parent.joinpath(link_target).resolve()
                    else:
                        resolved_target = (extracted_root / link_target).resolve()
                    if not resolved_target.is_relative_to(extracted_root):
                        raise RuntimeError(f'压缩包包含越界链接: {filtered.name} -> {link_target}')
                return filtered

            with tarfile.open(archive_path) as tf:
                # 包装 tar_filter 并事后全量复核软链，防止绝对路径或链式软链逃逸
                tf.extractall(extracted, filter=_safe_tar_filter)
            for dirpath, dirnames, filenames in os.walk(extracted, followlinks=False):
                for entry in (*dirnames, *filenames):
                    ep = Path(dirpath) / entry
                    if ep.is_symlink():
                        raw_target = os.readlink(ep)
                        if os.path.isabs(raw_target) or raw_target.startswith(('/', '\\')):
                            ep.unlink(missing_ok=True)
                            raise RuntimeError(f'解压后检测到不安全的绝对软链: {ep.name} -> {raw_target}')
                        if not ep.resolve().is_relative_to(extracted_root):
                            ep.unlink(missing_ok=True)
                            raise RuntimeError(f'解压后检测到越界软链: {ep.name} -> {raw_target}')

        target_exe = self.binaries(key, staging / 'tools' / key)[0].name
        matches = [p for p in extracted.rglob(target_exe) if p.is_file()]
        if not matches:
            return False, f'压缩包中未找到可执行文件 {target_exe}'
        bin_source_dir = matches[0].parent
        sibling_lib_dir = bin_source_dir.parent / 'lib'

        candidate_root = staging / 'tools' / key
        candidate_bin = candidate_root / 'bin'
        candidate_bin.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(bin_source_dir), str(candidate_bin))
        if (
            bin_source_dir.name == 'bin'
            and sibling_lib_dir.is_dir()
            and not sibling_lib_dir.is_symlink()
        ):
            shutil.move(str(sibling_lib_dir), str(candidate_root / 'lib'))

        if platform.system() != 'Windows':
            scan_dirs = [candidate_bin]
            if (candidate_root / 'lib').is_dir():
                scan_dirs.append(candidate_root / 'lib')
            for sdir in scan_dirs:
                for item in sdir.iterdir():
                    if item.is_file() and not item.is_symlink():
                        if item.name == target_exe or item.suffix in ('', '.dylib', '.so') or '.so.' in item.name:
                            item.chmod(item.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            if platform.system() == 'Darwin':
                subprocess.run(['xattr', '-cr', str(candidate_root)], capture_output=True, timeout=5)

        manifest = {
            'tag': rel['tag'],
            'backend': rel['backend'],
            'asset': asset_name,
            'sha256': expected_sha256,
            'installed_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        (candidate_root / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        return True, f"已安装 {rel['tag']} ({rel['backend'].upper()})"

    def _install(self, key, staging, progress):
        if key in AI_ENGINE_KEYS:
            return self._install_ai_engine(key, staging, progress)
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
                with tempfile.TemporaryDirectory(prefix='.install-', dir=self.root, ignore_cleanup_errors=True) as tmp:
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
                        had_valid_prev = (
                            destination.is_dir()
                            and all(p.is_file() for p in self.binaries(key, destination))
                        )
                        backup = Path(tmp) / 'previous'
                        if destination.exists():
                            _move_dir_resilient(destination, backup)
                        try:
                            _move_dir_resilient(candidate, destination)
                        except Exception:
                            if backup.exists():
                                _move_dir_resilient(backup, destination)
                            raise
                        if had_valid_prev and backup.is_dir():
                            try:
                                rb_target = self.rollback_dir(key)
                                rb_target.parent.mkdir(parents=True, exist_ok=True)
                                old_rb = Path(tmp) / 'old_rollback'
                                if rb_target.is_symlink():
                                    rb_target.unlink(missing_ok=True)
                                elif rb_target.exists():
                                    _move_dir_resilient(rb_target, old_rb)
                                try:
                                    _move_dir_resilient(backup, rb_target)
                                except Exception:
                                    if old_rb.exists() and not rb_target.exists():
                                        _move_dir_resilient(old_rb, rb_target)
                                    raise
                            except Exception:
                                pass
                        job.state, job.progress, job.message = 'complete', 1, '安装完成'
            except InterruptedError:
                job.state, job.message = 'cancelled', '已取消，原有扩展保留'
            except Exception as exc:
                job.state, job.message = 'error', str(exc)
            finally:
                self._queue.task_done()

    def rollback(self, key: str) -> ExtensionInfo:
        """秒级离线回退至更新前自动保留的上一可用版本（并双向互换以便随时切回）。"""
        if key not in EXTENSIONS:
            raise ValueError('未知扩展')
        with self._lock:
            if key in self.jobs and self.jobs[key].state in ACTIVE_DOWNLOAD_STATES:
                raise RuntimeError('请先取消正在进行的安装任务')
            self._ensure_idle(key)
            rb_dir = self.rollback_dir(key)
            if not rb_dir.is_dir() or rb_dir.is_symlink():
                raise RuntimeError('暂无本地备份的上一版本，可使用「历史版本」从官方源选择旧版安装')
            for binary in self.binaries(key, rb_dir):
                self._version(binary, key)

            destination = self.root / key
            if destination.is_symlink():
                raise RuntimeError('安装目录是外部目录的链接，不支持在此回退')

            cur_valid = destination.is_dir() and all(p.is_file() for p in self.binaries(key, destination))
            swap_tmp = Path(tempfile.mkdtemp(prefix='.rb-swap-', dir=self.root))
            swap_hold = swap_tmp / 'current'
            cleanup_swap = False
            try:
                if destination.exists():
                    _move_dir_resilient(destination, swap_hold)
                try:
                    _move_dir_resilient(rb_dir, destination)
                except Exception:
                    if swap_hold.exists() and not destination.exists():
                        _move_dir_resilient(swap_hold, destination)
                    raise
                if cur_valid and swap_hold.is_dir():
                    _move_dir_resilient(swap_hold, rb_dir)
                cleanup_swap = True
            except Exception as exc:
                if swap_hold.exists():
                    raise RuntimeError(f'回退失败，旧版本已保留在 {swap_hold}: {exc}') from exc
                raise
            finally:
                if cleanup_swap:
                    shutil.rmtree(swap_tmp, ignore_errors=True)
            self.jobs.pop(key, None)
            return self.inspect(key)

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
            rb_dir = self.rollback_dir(key)
            if rb_dir.exists() and not rb_dir.is_symlink():
                shutil.rmtree(rb_dir, ignore_errors=True)
            self.jobs.pop(key, None)


_stores = {}
_lock = threading.Lock()


def get_extension_store(config):
    key = Path(config.get_data_dir()).resolve()
    with _lock:
        if key not in _stores:
            _stores[key] = ExtensionStore(config)
        return _stores[key]
