# -*- coding: utf-8 -*-
"""自动更新模块。

提供完整的自动更新功能，包括下载、解压和应用更新。
"""

import asyncio
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Optional

import httpx

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False

from .update_service import UpdateService, UpdateInfo, UpdateStatus
from utils import logger
from utils.file_utils import safe_extract_zip
from utils.patch_builder import (
    PATCH_ARCHIVE_SUFFIX,
    PATCH_META_FILENAME,
    get_local_runtime_base,
    resolve_packaged_app_dir,
    sha256_file,
)
from utils.platform_utils import build_clean_relaunch_env, is_admin

_STDLIB_MKDTEMP = tempfile.mkdtemp


def _is_packaged_app() -> bool:
    """判断当前是否为打包后的应用程序。
    
    支持 Nuitka 打包（sys.frozen）和 flet build（serious_python 嵌入式环境）。
    
    Returns:
        True 表示是打包后的应用，False 表示是开发环境
    """
    # Nuitka / PyInstaller 等打包工具设置 sys.frozen
    if getattr(sys, 'frozen', False):
        return True
    
    # flet build 生产模式设置的官方环境变量
    if os.environ.get("FLET_ASSETS_DIR") or os.environ.get("FLET_APP_CONSOLE"):
        return True
    
    # flet build 使用 serious_python 嵌入 Python，会设置此环境变量
    if os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES"):
        return True
    
    exe_name = os.path.basename(sys.executable).lower()
    
    # Windows: 检查是否为 .exe 且不是 python.exe
    if sys.executable.endswith('.exe'):
        return exe_name not in ['python.exe', 'python3.exe', 'pythonw.exe']
    
    # Unix/Linux/macOS: 检查是否不是 python 解释器
    return exe_name not in ['python', 'python3', 'python2']


class UpdateCancelledError(Exception):
    """用户主动取消自动更新下载时抛出的异常。"""


class AutoUpdater:
    """自动更新器。
    
    负责下载更新包、解压并应用更新。
    支持 Windows (.zip) 和 Linux/macOS (.tar.gz / .tar.xz) 格式。
    """
    
    # 下载超时时间（秒）
    DOWNLOAD_TIMEOUT = 300
    # 下载块大小（64KB，减少大安装包异步循环与 GIL 调度开销）
    CHUNK_SIZE = 65536
    
    def __init__(self) -> None:
        """初始化自动更新器。"""
        self.update_service = UpdateService()
        self._updater_pid: Optional[int] = None
        # 启动时清理旧的临时文件
        self._cleanup_old_temp_files()

    @staticmethod
    def _resolve_updater_work_root() -> Path:
        """解析自动更新独立暂存根目录。

        当进程通过 ``ConfigService.activate_process_temp_dir()`` 将标准库 ``tempfile`` 绑定到
        ``{data_dir}/temp`` 时，应用退出钩子 ``cleanup_temp_dir(max_age_seconds=0.0)`` 会清空该目录。
        将自动更新下载包、解压目录及外部更新脚本隔离到同级 ``{data_dir}/updater_cache``
        （若 ``tempfile.gettempdir`` 被测试打桩则尊重打桩路径），避免旧进程退出时自删待更新文件。
        """
        raw_tmp = Path(tempfile.gettempdir())
        try:
            from services.config_service import ConfigService

            if getattr(ConfigService, "_PROCESS_TEMP_BOUND", False):
                bound_tmp = getattr(ConfigService, "_BOUND_TEMP_DIR", None)
                bound_data = getattr(ConfigService, "_BOUND_DATA_DIR", None)
                if bound_tmp is None or bound_data is None:
                    cfg = ConfigService()
                    bound_tmp = cfg.get_temp_dir().resolve()
                    bound_data = cfg.get_data_dir().resolve()
                if raw_tmp.resolve() == Path(bound_tmp).resolve():
                    staging = Path(bound_data).resolve() / "updater_cache"
                    staging.mkdir(parents=True, exist_ok=True)
                    return staging
        except Exception:
            pass
        return raw_tmp
    
    async def download_update(
        self,
        download_url: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        *,
        cancel_event: Optional[threading.Event] = None,
        expected_size: int = 0,
        expected_sha256: Optional[str] = None,
        fallback_urls: Optional[list[str]] = None,
    ) -> Path:
        """下载更新包（支持 .mpatch 增量包与完整包、SHA-256 校验、随时取消、断点续传与备用源切换）。"""
        if tempfile.mkdtemp is not _STDLIB_MKDTEMP:
            temp_dir = Path(tempfile.mkdtemp(prefix="mtools_update_"))
        else:
            temp_dir = Path(
                tempfile.mkdtemp(
                    prefix="mtools_update_",
                    dir=str(self._resolve_updater_work_root()),
                )
            )

        raw_name = download_url.split("?")[0].split("/")[-1]
        filename = raw_name
        if not filename.endswith((".zip", ".tar.gz", ".tar.xz", PATCH_ARCHIVE_SUFFIX)):
            ext = ".zip" if platform.system() == "Windows" else ".tar.gz"
            filename = f"update{ext}"

        download_path = temp_dir / filename

        # 提取底层原始 GitHub 链接，以便自动联动本机 GitHub 加速隧道与多节点镜像回退
        raw_gh_url: Optional[str] = None
        for u in [download_url, *(fallback_urls or [])]:
            if not u:
                continue
            idx = u.find("https://github.com/")
            if idx == 0:
                raw_gh_url = u
                break
            if idx > 0:
                raw_gh_url = u[idx:]
                break

        candidates: list[tuple[str, Optional[str]]] = []
        if raw_gh_url:
            try:
                from services.github_accel_service import LocalGithubAccelProxy
                lp = LocalGithubAccelProxy.instance().proxy_url
                if lp:
                    candidates.append((raw_gh_url, lp))
            except Exception:
                pass

        # 首选地址已由 UpdateService 按网络环境决定（国内为代理链接、海外为官方直连），必须保持第一顺位
        if download_url and (download_url, None) not in candidates:
            candidates.append((download_url, None))

        if raw_gh_url:
            try:
                from services.github_accel_service import DEFAULT_MIRRORS
                for m in DEFAULT_MIRRORS:
                    base = str(m.get("base") or "").rstrip("/")
                    if base:
                        mu = f"{base}/{raw_gh_url}"
                        if (mu, None) not in candidates:
                            candidates.append((mu, None))
            except Exception:
                pass

        for u in [download_url, *(fallback_urls or [])]:
            if u and (u, None) not in candidates:
                candidates.append((u, None))

        timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)
        last_error: Optional[Exception] = None

        def _valid_archive_header(p: Path) -> bool:
            if not p.is_file() or p.stat().st_size < 4:
                return False
            low = p.name.lower()
            try:
                with open(p, "rb") as hf:
                    head = hf.read(6)
            except OSError:
                return False
            if low.endswith((".zip", PATCH_ARCHIVE_SUFFIX)):
                return head[:2] == b"PK"
            if low.endswith(".tar.gz"):
                return head[:2] == b"\x1f\x8b"
            if low.endswith(".tar.xz") and len(head) >= 6:
                return head[:6] == b"\xfd7zXZ\x00"
            return True

        try:
            for url, proxy_url in candidates:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelledError("已取消更新下载")

                existing_bytes = download_path.stat().st_size if download_path.exists() else 0
                headers = {"User-Agent": "MTools-AutoUpdater"}
                if existing_bytes > 0:
                    headers["Range"] = f"bytes={existing_bytes}-"

                try:
                    client_kw: dict = {"timeout": timeout, "follow_redirects": True}
                    if proxy_url:
                        client_kw["proxy"] = proxy_url
                    async with httpx.AsyncClient(**client_kw) as client:
                        async with client.stream("GET", url, headers=headers) as response:
                            if existing_bytes > 0 and response.status_code == 416:
                                break
                            response.raise_for_status()

                            resumed = existing_bytes > 0 and response.status_code == 206
                            content_len = int(response.headers.get("content-length") or 0)
                            if resumed:
                                total_size = (existing_bytes + content_len) if content_len > 0 else int(expected_size or 0)
                                downloaded_size = existing_bytes
                                open_mode = "ab"
                            else:
                                total_size = content_len if content_len > 0 else int(expected_size or 0)
                                downloaded_size = 0
                                open_mode = "wb"

                            with open(download_path, open_mode) as f:
                                async for chunk in response.aiter_bytes(chunk_size=self.CHUNK_SIZE):
                                    if cancel_event is not None and cancel_event.is_set():
                                        raise UpdateCancelledError("已取消更新下载")
                                    if not chunk:
                                        continue
                                    f.write(chunk)
                                    downloaded_size += len(chunk)
                                    if progress_callback:
                                        progress_callback(downloaded_size, total_size)

                    if expected_size > 0 and downloaded_size < expected_size:
                        raise IOError(f"下载文件不完整 ({downloaded_size}/{expected_size} 字节)")
                    if not _valid_archive_header(download_path):
                        download_path.unlink(missing_ok=True)
                        raise IOError("下载源返回了非法的压缩包内容（可能为镜像限流错误页）")
                    if expected_sha256:
                        actual_hash = sha256_file(download_path)
                        if actual_hash.lower() != expected_sha256.strip().lower():
                            download_path.unlink(missing_ok=True)
                            raise IOError("安装包 SHA-256 完整性校验不匹配")
                    return download_path

                except UpdateCancelledError:
                    raise
                except Exception as candidate_exc:
                    last_error = candidate_exc
                    logger.warning(f"更新源下载中断 ({url}): {candidate_exc}")
                    continue

            if download_path.exists() and (not expected_sha256 or sha256_file(download_path).lower() == expected_sha256.strip().lower()):
                if expected_size <= 0 or download_path.stat().st_size >= expected_size:
                    return download_path
            raise Exception(str(last_error) if last_error else "未知网络错误")

        except UpdateCancelledError:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        except Exception as e:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise Exception(f"下载更新失败: {str(e)}")

    def extract_update(self, archive_path: Path, extract_dir: Optional[Path] = None) -> Path:
        """解压并校验更新包（自动识别完整安装包与 .mpatch 业务增量包）。"""
        if extract_dir is None:
            extract_dir = archive_path.parent / "extracted"

        extract_dir.mkdir(parents=True, exist_ok=True)

        try:
            if archive_path.suffix in (".zip", PATCH_ARCHIVE_SUFFIX):
                with zipfile.ZipFile(archive_path, "r") as zip_ref:
                    safe_extract_zip(zip_ref, extract_dir)
            elif archive_path.name.endswith(".tar.gz"):
                import tarfile
                with tarfile.open(archive_path, "r:gz") as tar_ref:
                    self._safe_extract_tar(tar_ref, extract_dir)
            elif archive_path.name.endswith(".tar.xz"):
                import tarfile
                with tarfile.open(archive_path, "r:xz") as tar_ref:
                    self._safe_extract_tar(tar_ref, extract_dir)
            else:
                raise Exception(f"不支持的压缩格式: {archive_path.suffix}")

            # 若为 .mpatch 增量补丁包，双重校验内部 patch_meta.json 与 app/ 结构，再将元数据移出同步源目录
            patch_meta_file = extract_dir / PATCH_META_FILENAME
            if archive_path.suffix == PATCH_ARCHIVE_SUFFIX or patch_meta_file.is_file():
                if not patch_meta_file.is_file():
                    raise Exception("增量补丁包缺少 patch_meta.json")
                import json as _json
                patch_meta = _json.loads(patch_meta_file.read_text(encoding="utf-8"))
                patch_app = extract_dir / "app"
                if not patch_app.is_dir() or not (
                    (patch_app / "main.pyc").is_file() or (patch_app / "main.py").is_file()
                ):
                    raise Exception("增量补丁包缺少有效的 app/main.pyc 入口")
                if _is_packaged_app():
                    local_base = get_local_runtime_base()
                    if not local_base or local_base.get("runtime_fingerprint") != patch_meta.get("runtime_fingerprint"):
                        raise Exception("本地运行时基座指纹与增量包不匹配，需回退完整包")
                sidecar_meta = extract_dir.parent / ".mtools_patch_meta.json"
                shutil.move(str(patch_meta_file), str(sidecar_meta))

            try:
                archive_path.unlink()
            except Exception:
                pass

            return extract_dir

        except Exception as e:
            raise Exception(f"解压更新包失败: {str(e)}")
    
    @staticmethod
    def _safe_extract_tar(tar_ref, extract_dir: Path) -> None:
        """安全解压 tar 归档：优先使用 data 过滤器，不支持时手工逐成员校验路径并禁止越界/特殊文件。"""
        import tarfile

        if hasattr(tarfile, "data_filter"):
            tar_ref.extractall(extract_dir, filter="data")
            return
        dest_root = Path(extract_dir).resolve()
        for member in tar_ref.getmembers():
            raw_name = member.name or ""
            if "\x00" in raw_name:
                raise ValueError("压缩包包含非法空字符路径")
            norm = raw_name.replace("\\", "/")
            if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha()):
                raise ValueError(f"压缩包包含越界绝对路径: {raw_name}")
            parts = [seg for seg in norm.split("/") if seg and seg != "."]
            if any(seg == ".." for seg in parts):
                raise ValueError(f"压缩包包含目录穿越路径: {raw_name}")
            if not parts:
                continue
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                raise ValueError(f"压缩包包含非法设备文件: {raw_name}")
            target = (dest_root / Path(*parts)).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise ValueError(f"压缩包路径逃逸目标目录: {raw_name}")
            if member.issym() or member.islnk():
                link_target = (target.parent / member.linkname).resolve() if not member.islnk() else (dest_root / member.linkname).resolve()
                if link_target != dest_root and dest_root not in link_target.parents:
                    raise ValueError(f"压缩包符号链接逃逸目标目录: {raw_name}")
            tar_ref.extract(member, dest_root)

    @staticmethod
    def _ps_quote(value: str) -> str:
        """将字符串安全转义为 PowerShell 单引号字面量。"""
        return "'" + str(value).replace("'", "''") + "'"

    def _resolve_target_app_dir(self) -> Path:
        """解析当前应用的安装目录（macOS 返回 .app bundle 路径）。"""
        if _is_packaged_app():
            from utils.platform_utils import get_real_executable_path
            if sys.platform == "darwin":
                return self._find_macos_app_bundle()
            return get_real_executable_path().parent
        return Path(os.getcwd())

    def needs_admin_for_update(self) -> bool:
        """判断当前安装目录应用更新时是否需要先请求管理员提权。

        - macOS 由更新脚本通过 ``osascript ... with administrator privileges`` 按需提权，无需重启提权。
        - 开发环境或已处于管理员权限时返回 False。
        - Windows / Linux 仅在安装目录（或主程序文件）实际不可写（如 ``C:\\Program Files``）时才返回 True，
          避免便携目录（如 ``F:\\MTools``）不必要地强制提权导致资源管理器拖放失效。
        """
        if sys.platform == "darwin" or not _is_packaged_app() or is_admin():
            return False

        target_dir = self._resolve_target_app_dir()
        probe_path = target_dir / f".mtools_update_write_probe_{os.getpid()}"
        try:
            with open(probe_path, "wb") as f:
                f.write(b"1")
            probe_path.unlink(missing_ok=True)
        except OSError:
            return True

        try:
            from utils.platform_utils import get_real_executable_path
            exe_path = get_real_executable_path()
            if exe_path.exists() and not os.access(exe_path, os.W_OK):
                return True
        except Exception:
            pass

        return False

    def apply_update(self, extract_dir: Path, exit_callback: Optional[Callable[[], None]] = None) -> None:
        """应用更新。
        
        创建更新脚本并重启应用以应用更新。
        
        Args:
            extract_dir: 解压后的更新文件目录
            exit_callback: 自定义退出回调函数，用于优雅关闭应用（如果不提供则使用强制退出）
        
        Raises:
            Exception: 应用更新失败时抛出异常
        """
        try:
            app_dir = self._resolve_target_app_dir()
            
            # 创建并启动独立于解压目录之外的更新脚本
            if platform.system() == 'Windows':
                self._create_windows_update_script(extract_dir, app_dir, exit_callback)
            elif sys.platform == 'darwin':
                self._create_macos_update_script(extract_dir, app_dir, exit_callback)
            else:
                self._create_unix_update_script(extract_dir, app_dir, exit_callback)
            
        except Exception as e:
            raise Exception(f"应用更新失败: {str(e)}")
    
    @staticmethod
    def _find_main_exe(search_dir: Path, expected_name: str) -> Optional[Path]:
        """在解压目录中查找主程序 exe。

        优先按名称精确匹配（不区分大小写），避免把 app_packages 里
        第三方包附带的 .exe 误认为主程序。找不到精确匹配时回退到
        顶层目录中的第一个 .exe。
        """
        expected_lower = expected_name.lower()

        # 1) 精确名称匹配
        for exe in search_dir.rglob("*.exe"):
            if exe.name.lower() == expected_lower:
                return exe

        # 2) 回退：只在顶层或一级子目录中找 .exe（跳过 app_packages 等深层目录）
        for exe in search_dir.glob("*.exe"):
            return exe
        for child in search_dir.iterdir():
            if child.is_dir():
                for exe in child.glob("*.exe"):
                    return exe

        return None

    @staticmethod
    def _find_macos_app_bundle() -> Path:
        """定位当前运行的 macOS .app bundle 根目录。

        优先使用 NSBundle（macOS 原生 API），回退到遍历 sys.executable 的
        父路径查找 .app 后缀目录。
        """
        # 方式 1: NSBundle（最可靠，不受重命名/移动影响）
        try:
            from Foundation import NSBundle
            bundle_path = NSBundle.mainBundle().bundlePath()
            if bundle_path and bundle_path.endswith(".app"):
                return Path(bundle_path)
        except Exception:
            pass

        # 方式 2: 遍历父路径
        for parent in Path(sys.executable).resolve().parents:
            if parent.suffix == ".app":
                return parent

        # 兜底：返回可执行文件所在目录
        return Path(sys.executable).parent

    @staticmethod
    def _find_app_in_extract(search_dir: Path) -> Optional[Path]:
        """在解压目录中查找 macOS .app bundle。

        递归搜索含 Contents/MacOS 子目录的 .app 目录。
        """
        for d in search_dir.rglob("*.app"):
            if d.is_dir() and (d / "Contents" / "MacOS").exists():
                return d
        return None

    @staticmethod
    def _find_unix_main_exe(search_dir: Path, expected_name: str) -> Optional[Path]:
        """在解压目录中查找 Unix 主程序可执行文件。

        优先按名称精确匹配，然后回退到顶层 / 一级子目录中的可执行文件，
        跳过 app_packages 等深层目录。
        """
        expected_lower = expected_name.lower()

        # 1) 按名称精确匹配
        for f in search_dir.rglob("*"):
            if f.is_file() and f.name.lower() == expected_lower and os.access(f, os.X_OK):
                return f

        # 2) 回退：顶层可执行文件
        for f in search_dir.iterdir():
            if f.is_file() and os.access(f, os.X_OK) and not f.name.startswith('.'):
                return f

        # 3) 回退：一级子目录中的可执行文件
        for child in search_dir.iterdir():
            if child.is_dir():
                for f in child.iterdir():
                    if f.is_file() and os.access(f, os.X_OK) and not f.name.startswith('.'):
                        return f

        return None

    @staticmethod
    def _find_powershell_executable() -> Optional[str]:
        """查找 Windows PowerShell 可执行文件路径。"""
        for candidate in ("powershell.exe", "powershell"):
            found = shutil.which(candidate)
            if found:
                return found
        sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        fallback = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if fallback.exists():
            return str(fallback)
        return None

    @classmethod
    def _build_windows_ps1_script(
        cls,
        *,
        old_pid: int,
        actual_source: Path,
        extract_root: Path,
        target_dir: Path,
        exe_name: str,
    ) -> str:
        """生成 UTF-8 PowerShell 自动更新与唤醒脚本。

        解决旧版 update.bat 的五大顽疾：
        1. 脚本置于系统临时根目录而非 extract_root 内，彻底杜绝清理临时目录时自删导致后续启动命令丢失；
        2. CREATE_NO_WINDOW 下 timeout/pause 立即报错退出导致未等进程释放句柄就 xcopy 失败中止；
        3. 按更新包实际顶层条目镜像同步（robocopy /MIR + 重试兜底），既清理旧 .pyc 又保留用户便携目录（如 tools/、models/）；
        4. 彻底剥离 FLET_DART_BRIDGE_PORT / SERIOUS_PYTHON_* / PYTHONHOME 等环境变量，防止 Flet 1.0.5 putIfAbsent 复用死端口；
        5. Start-Process Normal 窗口模式 + WScript.Shell + explorer.exe 三级兜底唤醒新版。
        """
        q_source = cls._ps_quote(str(actual_source))
        q_extract_root = cls._ps_quote(str(extract_root))
        q_target = cls._ps_quote(str(target_dir))
        q_exe_name = cls._ps_quote(exe_name)

        return f"""# MTools Windows Auto-Updater
$ErrorActionPreference = 'Continue'
$OldPid = {int(old_pid)}
$ActualSource = {q_source}
$ExtractRoot = {q_extract_root}
$TargetDir = {q_target}
$ExeName = {q_exe_name}
$TargetExe = Join-Path $TargetDir $ExeName
$ExeStem = [System.IO.Path]::GetFileNameWithoutExtension($ExeName)
$LogPath = Join-Path $env:TEMP 'mtools_update.log'

function Write-UpdateLog([string]$Message) {{
    try {{
        $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss.fff')
        Add-Content -LiteralPath $LogPath -Value "[$ts] $Message" -Encoding UTF8 -ErrorAction SilentlyContinue
    }} catch {{}}
}}

try {{
    Set-Content -LiteralPath $LogPath -Value "=== MTools Update Session (OldPid=$OldPid) ===" -Encoding UTF8 -ErrorAction SilentlyContinue
}} catch {{}}

Write-UpdateLog "Source=$ActualSource | Target=$TargetDir | Exe=$ExeName"

# [1/4] 等待旧主进程退出并清理残留句柄
Write-UpdateLog "[1/4] Waiting for old process PID=$OldPid to exit..."
for ($i = 0; $i -lt 48; $i++) {{
    $p = Get-Process -Id $OldPid -ErrorAction SilentlyContinue
    if (-not $p) {{ break }}
    Start-Sleep -Milliseconds 250
}}
if (Get-Process -Id $OldPid -ErrorAction SilentlyContinue) {{
    Write-UpdateLog "Force stopping lingering PID=$OldPid"
    Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue
    & taskkill.exe /F /PID $OldPid /T *>$null
    Start-Sleep -Milliseconds 400
}}

# 仅清理目标目录下的同名主程序或 Flet 运行时残留进程，避免误杀其他无关进程
Get-Process -ErrorAction SilentlyContinue | Where-Object {{
    $_.Id -ne $PID -and (
        $_.Name -ieq $ExeStem -or $_.Name -ieq 'flet' -or $_.Name -ieq 'fletd'
    )
}} | ForEach-Object {{
    $shouldStop = $false
    try {{
        if ($_.Path -and $_.Path.StartsWith($TargetDir, [System.StringComparison]::OrdinalIgnoreCase)) {{
            $shouldStop = $true
        }} elseif (-not $_.Path -and $_.Name -ieq $ExeStem) {{
            $shouldStop = $true
        }}
    }} catch {{
        if ($_.Name -ieq $ExeStem) {{ $shouldStop = $true }}
    }}
    if ($shouldStop) {{
        Write-UpdateLog "Stopping residual process $($_.Name) (PID=$($_.Id))"
        Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
    }}
}}
Start-Sleep -Milliseconds 450

# [2/4] 校验更新源并同步文件（带重试与只读属性清理，保留非安装包的用户便携目录）
if (-not (Test-Path -LiteralPath $ActualSource)) {{
    Write-UpdateLog "ERROR: Source directory missing: $ActualSource"
    exit 1
}}
$sourceItems = @(Get-ChildItem -LiteralPath $ActualSource -Force -ErrorAction SilentlyContinue)
if ($sourceItems.Count -eq 0) {{
    Write-UpdateLog "ERROR: Source directory is empty: $ActualSource"
    exit 1
}}
if (-not (Test-Path -LiteralPath $TargetDir)) {{
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
}}

function Clear-ReadOnlyTree([string]$RootPath) {{
    if (-not (Test-Path -LiteralPath $RootPath)) {{ return }}
    try {{
        $item = Get-Item -LiteralPath $RootPath -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [System.IO.FileAttributes]::ReadOnly)) {{
            $item.Attributes = $item.Attributes -bxor [System.IO.FileAttributes]::ReadOnly
        }}
        Get-ChildItem -LiteralPath $RootPath -Recurse -Force -ErrorAction SilentlyContinue | ForEach-Object {{
            try {{
                if ($_.Attributes -band [System.IO.FileAttributes]::ReadOnly) {{
                    $_.Attributes = $_.Attributes -bxor [System.IO.FileAttributes]::ReadOnly
                }}
            }} catch {{}}
        }}
    }} catch {{}}
}}

function Sync-BundleDirectory([string]$SrcDir, [string]$DstDir) {{
    for ($attempt = 1; $attempt -le 6; $attempt++) {{
        Clear-ReadOnlyTree $DstDir
        $robocopyCmd = Get-Command robocopy.exe -ErrorAction SilentlyContinue
        if ($robocopyCmd) {{
            & robocopy.exe $SrcDir $DstDir /MIR /R:4 /W:1 /NFL /NDL /NJH /NJS /NP *>$null
            $rc = $LASTEXITCODE
            if ($rc -lt 8) {{
                return $true
            }}
            Write-UpdateLog "robocopy attempt $attempt for $(Split-Path $DstDir -Leaf) exited with code $rc"
        }} else {{
            try {{
                if (Test-Path -LiteralPath $DstDir) {{
                    Remove-Item -LiteralPath $DstDir -Recurse -Force -ErrorAction Stop
                }}
                Copy-Item -LiteralPath $SrcDir -Destination $DstDir -Recurse -Force -ErrorAction Stop
                return $true
            }} catch {{
                Write-UpdateLog "Copy-Item dir attempt $attempt failed for $(Split-Path $DstDir -Leaf): $($_.Exception.Message)"
            }}
        }}
        Start-Sleep -Milliseconds (500 * $attempt)
    }}
    return $false
}}

function Copy-BundleFile([string]$SrcFile, [string]$DstFile) {{
    for ($attempt = 1; $attempt -le 12; $attempt++) {{
        try {{
            if (Test-Path -LiteralPath $DstFile) {{
                $existing = Get-Item -LiteralPath $DstFile -Force -ErrorAction SilentlyContinue
                if ($existing -and ($existing.Attributes -band [System.IO.FileAttributes]::ReadOnly)) {{
                    $existing.Attributes = $existing.Attributes -bxor [System.IO.FileAttributes]::ReadOnly
                }}
            }}
            [System.IO.File]::Copy($SrcFile, $DstFile, $true)
            return $true
        }} catch {{
            Write-UpdateLog "File copy attempt $attempt failed for $(Split-Path $DstFile -Leaf): $($_.Exception.Message)"
            if ($attempt -eq 4 -and (Split-Path $DstFile -Leaf) -ieq $ExeName) {{
                & taskkill.exe /F /IM $ExeName /T *>$null
            }}
            Start-Sleep -Milliseconds 600
        }}
    }}
    return $false
}}

Write-UpdateLog "[2/4] Syncing bundle directories and files..."
$copyFailed = $false

# 先同步子目录（app / site-packages / Lib / DLLs / data 等），再同步普通文件，最后写入主程序 exe
foreach ($dirItem in ($sourceItems | Where-Object {{ $_.PSIsContainer }})) {{
    $dstSubDir = Join-Path $TargetDir $dirItem.Name
    if (-not (Sync-BundleDirectory $dirItem.FullName $dstSubDir)) {{
        Write-UpdateLog "ERROR: Failed to sync directory $($dirItem.Name)"
        $copyFailed = $true
        break
    }}
}}

if (-not $copyFailed) {{
    $fileItems = @($sourceItems | Where-Object {{ -not $_.PSIsContainer }})
    $nonExeFiles = @($fileItems | Where-Object {{ $_.Name -ine $ExeName }})
    $exeFiles = @($fileItems | Where-Object {{ $_.Name -ieq $ExeName }})
    foreach ($fileItem in ($nonExeFiles + $exeFiles)) {{
        $dstFile = Join-Path $TargetDir $fileItem.Name
        if (-not (Copy-BundleFile $fileItem.FullName $dstFile)) {{
            Write-UpdateLog "ERROR: Failed to copy file $($fileItem.Name)"
            $copyFailed = $true
            break
        }}
    }}
}}

if ($copyFailed) {{
    Write-UpdateLog "Update file replacement encountered errors; attempting relaunch if executable exists."
}}

# [3/4] 清洗 Flet / 嵌入式 Python 运行时环境变量并唤醒新版本
Write-UpdateLog "[3/4] Scrubbing inherited runtime environment variables..."
$stripPrefixes = @('FLET_', 'SERIOUS_PYTHON_', '_MEI', 'PYINSTALLER_', 'NUITKA_')
$stripExact = @(
    'PYTHONHOME', 'PYTHONPATH', 'PYTHONEXECUTABLE', 'PYTHONINSPECT',
    'PYTHONNOUSERSITE', 'PYTHONUTF8', 'PYTHONDONTWRITEBYTECODE',
    'VIRTUAL_ENV', 'REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE', '__PYVENV_LAUNCHER__',
    'ORT_DISABLE_LOGGING', 'ORT_LOG_LEVEL'
)
Get-ChildItem Env: -ErrorAction SilentlyContinue | ForEach-Object {{
    $nameUpper = $_.Name.ToUpperInvariant()
    $remove = $stripExact -contains $nameUpper
    if (-not $remove) {{
        foreach ($pfx in $stripPrefixes) {{
            if ($nameUpper.StartsWith($pfx)) {{
                $remove = $true
                break
            }}
        }}
    }}
    if ($remove) {{
        Remove-Item -Path ("Env:\\" + $_.Name) -ErrorAction SilentlyContinue
    }}
}}

if (Test-Path -LiteralPath $TargetExe) {{
    Write-UpdateLog "Launching new executable: $TargetExe"
    $launched = $false

    try {{
        $proc = Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir -WindowStyle Normal -PassThru -ErrorAction Stop
        Start-Sleep -Milliseconds 1500
        if ($proc -and (-not $proc.HasExited)) {{
            $launched = $true
            Write-UpdateLog "Start-Process succeeded (NewPid=$($proc.Id))"
        }} else {{
            Write-UpdateLog "Start-Process process exited early, trying WScript.Shell fallback..."
        }}
    }} catch {{
        Write-UpdateLog "Start-Process threw: $($_.Exception.Message)"
    }}

    if (-not $launched) {{
        try {{
            $wsh = New-Object -ComObject WScript.Shell
            $wsh.CurrentDirectory = $TargetDir
            [void]$wsh.Run('"' + $TargetExe + '"', 1, $false)
            Start-Sleep -Milliseconds 1500
            if (Get-Process -Name $ExeStem -ErrorAction SilentlyContinue) {{
                $launched = $true
                Write-UpdateLog "WScript.Shell launch succeeded"
            }}
        }} catch {{
            Write-UpdateLog "WScript.Shell fallback threw: $($_.Exception.Message)"
        }}
    }}

    if (-not $launched) {{
        try {{
            Start-Process -FilePath 'explorer.exe' -ArgumentList ('"' + $TargetExe + '"') -ErrorAction Stop
            Write-UpdateLog "explorer.exe fallback dispatched for $TargetExe"
        }} catch {{
            Write-UpdateLog "explorer.exe fallback threw: $($_.Exception.Message)"
        }}
    }}
}} else {{
    Write-UpdateLog "ERROR: Target executable does not exist: $TargetExe"
}}

# [4/4] 清理更新临时目录与脚本自身
Write-UpdateLog "[4/4] Cleaning temporary files..."
if ($ExtractRoot -and (Test-Path -LiteralPath $ExtractRoot)) {{
    for ($c = 0; $c -lt 4; $c++) {{
        Remove-Item -LiteralPath $ExtractRoot -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $ExtractRoot)) {{ break }}
        Start-Sleep -Milliseconds 400
    }}
}}
Write-UpdateLog "Update sequence finished."
try {{
    if ($PSCommandPath -and (Test-Path -LiteralPath $PSCommandPath)) {{
        Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
    }}
}} catch {{}}
exit 0
"""

    @staticmethod
    def _build_windows_bat_fallback_script(
        *,
        old_pid: int,
        actual_source: Path,
        extract_root: Path,
        target_dir: Path,
        exe_name: str,
    ) -> str:
        """当极端精简系统不存在 powershell.exe 时使用的无控制台安全批处理兜底脚本。

        严禁使用 ``timeout``（CREATE_NO_WINDOW 下会因不支持输入重定向直接 0ms 报错退出）
        和 ``pause``（后台无控制台会挂起或直接触发 EOF 中止），并且脚本必须存放在
        ``extract_root`` 之外，避免清理临时目录时自删脚本导致后续启动语句被截断。
        """
        return f'''@echo off
chcp 65001 >nul
setlocal EnableExtensions
for /L %%N in (1,1,10) do (
    tasklist /FI "PID eq {int(old_pid)}" 2>nul | find "{int(old_pid)}" >nul
    if errorlevel 1 goto :old_exited
    ping 127.0.0.1 -n 2 >nul
)
taskkill /F /PID {int(old_pid)} /T >nul 2>&1
taskkill /F /IM "{exe_name}" /T >nul 2>&1
ping 127.0.0.1 -n 2 >nul
:old_exited

for /d %%D in ("{actual_source}\\*") do (
    robocopy "%%~fD" "{target_dir}\\%%~nxD" /MIR /R:6 /W:1 /NFL /NDL /NJH /NJS /NP >nul
)
robocopy "{actual_source}" "{target_dir}" *.* /LEV:1 /R:8 /W:1 /NFL /NDL /NJH /NJS /NP >nul

set "FLET_DART_BRIDGE_PORT="
set "FLET_DART_BRIDGE_EXIT_PORT="
set "FLET_ASSETS_DIR="
set "FLET_APP_CONSOLE="
set "FLET_APP_STORAGE_DATA="
set "FLET_APP_STORAGE_CACHE="
set "FLET_APP_STORAGE_TEMP="
set "FLET_PLATFORM="
set "SERIOUS_PYTHON_SITE_PACKAGES="
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONEXECUTABLE="
set "REQUESTS_CA_BUNDLE="
set "SSL_CERT_FILE="

if exist "{target_dir}\\{exe_name}" (
    start "" /D "{target_dir}" "{target_dir}\\{exe_name}"
)

rmdir /s /q "{extract_root}" >nul 2>&1
(goto) 2>nul & del /f /q "%~f0" 2>nul
exit /b 0
'''

    def _create_windows_update_script(self, source_dir: Path, target_dir: Path, exit_callback: Optional[Callable[[], None]] = None) -> None:
        """创建并后台启动 Windows 更新脚本，随后关闭当前进程。"""
        if _is_packaged_app():
            from utils.platform_utils import get_real_executable_path
            expected_name = get_real_executable_path().name
        else:
            expected_name = "MTools.exe"

        is_patch = (source_dir.parent / ".mtools_patch_meta.json").is_file()
        main_exe = None if is_patch else self._find_main_exe(source_dir, expected_name)
        if main_exe:
            actual_source = main_exe.parent
        else:
            actual_source = source_dir
            main_exe = target_dir / expected_name

        exe_name = main_exe.name
        old_pid = os.getpid()
        extract_root = source_dir.parent
        temp_base = self._resolve_updater_work_root()
        clean_env = build_clean_relaunch_env()

        creationflags = 0
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            creationflags |= subprocess.CREATE_NO_WINDOW
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP

        ps_exe = self._find_powershell_executable()
        if ps_exe:
            # 关键：脚本必须放在系统临时目录顶层而非 extract_root 内，防止清理 extract_root 时自删中断
            script_path = temp_base / f"mtools_updater_{old_pid}_{int(time.time())}.ps1"
            script_content = self._build_windows_ps1_script(
                old_pid=old_pid,
                actual_source=actual_source,
                extract_root=extract_root,
                target_dir=target_dir,
                exe_name=exe_name,
            )
            # Windows PowerShell 5.1 依赖 UTF-8 BOM 才能在任意系统代码页下无损解析中文与特殊字符路径
            with open(script_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
                f.write(script_content)
            cmd = [
                ps_exe,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ]
        else:
            script_path = temp_base / f"mtools_updater_{old_pid}_{int(time.time())}.bat"
            script_content = self._build_windows_bat_fallback_script(
                old_pid=old_pid,
                actual_source=actual_source,
                extract_root=extract_root,
                target_dir=target_dir,
                exe_name=exe_name,
            )
            # 统一 UTF-8（无 BOM）+ 脚本首行 chcp 65001：mbcs(ANSI) 与 cmd 读取批处理所用的 OEM 代码页在非中文系统上不一致，
            # 会导致含非 ASCII 字符的安装路径被解析错误
            with open(script_path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(script_content)
            cmd = ["cmd.exe", "/d", "/c", str(script_path)]

        try:
            logger.info(f"准备启动更新脚本: {script_path} -> 目标: {target_dir / exe_name}")
            popen_kwargs = {
                "cwd": str(temp_base),
                "env": clean_env,
                "close_fds": True,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if creationflags:
                popen_kwargs["creationflags"] = creationflags
            proc = subprocess.Popen(cmd, **popen_kwargs)
            self._updater_pid = getattr(proc, "pid", None)
            logger.info("更新脚本已独立启动，主程序即将退出")
        except Exception as e:
            logger.error(f"启动更新脚本失败: {e}")
            raise

        self._shutdown_for_update(exit_callback)

    def _shutdown_for_update(self, exit_callback: Optional[Callable[[], None]] = None) -> None:
        """在更新脚本启动后可靠关闭当前应用。

        0. 立即注销 ``process_temp_dir`` 退出清空钩子，防止退出清理误删待应用的更新文件；
        1. 限时异步关闭内部子服务（本地大模型引擎、远程隧道等），释放可能位于应用目录内的二进制锁；
        2. 启动 1.3s 硬件级保底退出看门狗，即使上层传入的 ``exit_callback`` 是异步调度或静默失败，
           也能保证旧进程在限定时间内通过 ``os._exit(0)`` 彻底退出。
        """
        try:
            from utils.lifecycle import AppLifecycleRegistry
            AppLifecycleRegistry.unregister("process_temp_dir")
        except Exception:
            pass

        def _stop_services_best_effort() -> None:
            try:
                from services.remote_manager_service import RemoteManagerService
                RemoteManagerService.stop_all_tunnels()
            except Exception:
                pass
            try:
                from utils.lifecycle import AppLifecycleRegistry
                AppLifecycleRegistry.shutdown_all()
            except Exception:
                pass

        svc_thread = threading.Thread(
            target=_stop_services_best_effort,
            name="MToolsUpdateServiceStopper",
            daemon=True,
        )
        svc_thread.start()
        svc_thread.join(timeout=0.9)

        # 启动不可取消的保底强退看门狗线程
        threading.Thread(
            target=lambda: (threading.Event().wait(1.3), self._force_exit_application()),
            name="MToolsUpdateExitWatchdog",
            daemon=True,
        ).start()

        if exit_callback:
            try:
                exit_callback()
            except Exception as e:
                logger.warning(f"自定义退出回调异常: {e}，立即执行强制退出")
                self._force_exit_application()
                return
            # exit_callback 可能只是向 Flet 事件循环投递了异步 destroy 任务，等待其完成或由看门狗兜底
            threading.Event().wait(1.4)
            self._force_exit_application()
        else:
            self._force_exit_application()
    
    def _force_exit_application(self) -> None:
        """强制退出应用程序（包括所有子进程）。
        
        对于 Flet 应用，需要终止主进程和所有渲染进程。
        使用多种方法确保应用完全退出。
        """
        import os
        
        if HAS_PSUTIL:
            try:
                current_process = psutil.Process()
                protected_pids: set[int] = set()
                if self._updater_pid:
                    protected_pids.add(int(self._updater_pid))
                    try:
                        updater_proc = psutil.Process(int(self._updater_pid))
                        for sub in updater_proc.children(recursive=True):
                            protected_pids.add(sub.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass

                raw_children = current_process.children(recursive=True)
                for child in raw_children:
                    if child.pid in protected_pids:
                        continue
                    try:
                        cmdline_joined = " ".join(child.cmdline() or [])
                        if "mtools_updater_" in cmdline_joined:
                            protected_pids.add(child.pid)
                            for sub in child.children(recursive=True):
                                protected_pids.add(sub.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass

                # 1. 先尝试终止所有非更新器子进程（绝对不能误杀刚拉起的外部更新脚本）
                children = [c for c in raw_children if c.pid not in protected_pids]
                for child in children:
                    try:
                        child.terminate()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                
                # 等待子进程退出
                gone, alive = psutil.wait_procs(children, timeout=1)
                
                # 2. 强制杀死还活着的非更新器子进程
                for p in alive:
                    if p.pid in protected_pids:
                        continue
                    try:
                        p.kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                
                # 3. 如果有父进程且是 flet.exe，也终止它
                try:
                    parent = current_process.parent()
                    if parent and parent.name().lower() in ['flet.exe', 'fletd.exe']:
                        parent.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                
            except Exception as e:
                if not _is_packaged_app():
                    logger.warning(f"清理子进程失败: {e}")
        
        # 4. 最后强制退出当前进程
        # 使用 os._exit 而不是 sys.exit，确保立即退出，不执行清理
        os._exit(0)
    
    @staticmethod
    def _posix_env_scrub_snippet() -> str:
        """生成 POSIX shell 清洗 FLET_*/SERIOUS_PYTHON_*/PYTHON* 环境变量的代码片段。"""
        return """for _var in $(env | awk -F= '/^(FLET_|SERIOUS_PYTHON_|_MEI|PYINSTALLER_|NUITKA_)/ {print $1}'); do
    unset "$_var" 2>/dev/null || true
done
unset PYTHONHOME PYTHONPATH PYTHONEXECUTABLE PYTHONINSPECT PYTHONNOUSERSITE PYTHONUTF8 PYTHONDONTWRITEBYTECODE VIRTUAL_ENV REQUESTS_CA_BUNDLE SSL_CERT_FILE __PYVENV_LAUNCHER__ LD_LIBRARY_PATH DYLD_LIBRARY_PATH DYLD_FALLBACK_LIBRARY_PATH __AUTHORIZATION _BASH_IMPLICIT_DASH_PEE ORT_DISABLE_LOGGING ORT_LOG_LEVEL 2>/dev/null || true"""

    @classmethod
    def _build_macos_update_script(
        cls,
        *,
        old_pid: int,
        original_uid: int,
        new_app: Path,
        extract_root: Path,
        target_app: Path,
    ) -> str:
        """生成 macOS .app 原子替换与唤醒脚本。"""
        install_dir = target_app.parent
        app_name = target_app.name
        q_new_app = shlex.quote(str(new_app))
        q_target_app = shlex.quote(str(target_app))
        q_install_dir = shlex.quote(str(install_dir))
        q_app_name = shlex.quote(app_name)
        q_extract_root = shlex.quote(str(extract_root))
        env_scrub = cls._posix_env_scrub_snippet()

        return f'''#!/bin/bash
set -u
trap '' HUP PIPE
OLD_PID={int(old_pid)}
ORIGINAL_UID={int(original_uid)}
NEW_APP={q_new_app}
TARGET_APP={q_target_app}
INSTALL_DIR={q_install_dir}
APP_NAME={q_app_name}
EXTRACT_ROOT={q_extract_root}
LOG_FILE="${{TMPDIR:-/tmp}}/mtools_update.log"

exec >>"$LOG_FILE" 2>&1
echo "=== MTools macOS Update (OLD_PID=$OLD_PID) $(date '+%Y-%m-%d %H:%M:%S') ==="

# [1/5] 等待旧进程退出（含僵尸态 Z 识别，避免父进程尚未 wait 时空等）
for _ in $(seq 1 40); do
    if ! kill -0 "$OLD_PID" 2>/dev/null; then
        break
    fi
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) break ;;
    esac
    sleep 0.25
done
if kill -0 "$OLD_PID" 2>/dev/null; then
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) ;;
        *) kill -9 "$OLD_PID" 2>/dev/null || true; sleep 0.4 ;;
    esac
fi

# [2/5] 先复制到同目录临时位置再原子替换，避免复制失败破坏原应用
STAGING_APP="${{INSTALL_DIR}}/.${{APP_NAME}}.updating.$$"
rm -rf "$STAGING_APP" 2>/dev/null || true
if command -v ditto >/dev/null 2>&1; then
    ditto "$NEW_APP" "$STAGING_APP" || {{ echo "ditto 复制新版本失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
else
    cp -R "$NEW_APP" "$STAGING_APP" || {{ echo "cp 复制新版本失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
fi

if [ "$ORIGINAL_UID" != "0" ] && [ "$(id -u)" = "0" ]; then
    chown -R "$ORIGINAL_UID":staff "$STAGING_APP" 2>/dev/null || true
fi
xattr -cr "$STAGING_APP" 2>/dev/null || true

rm -rf "$TARGET_APP" || {{ echo "删除旧版本失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
mv "$STAGING_APP" "$TARGET_APP" || {{ echo "启用新版本失败"; exit 1; }}
touch "$TARGET_APP" 2>/dev/null || true
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$TARGET_APP" 2>/dev/null || true

# [3/5] 清理更新解压目录
rm -rf "$EXTRACT_ROOT" 2>/dev/null || true

# [4/5] 剥离旧进程运行时环境变量并唤醒新版本（-n 确保 LaunchServices 拉起新 bundle）
{env_scrub}

if [ "$(id -u)" = "0" ] && [ "$ORIGINAL_UID" != "0" ]; then
    launchctl asuser "$ORIGINAL_UID" /usr/bin/open -n "$TARGET_APP" || /usr/bin/open -n "$TARGET_APP"
else
    /usr/bin/open -n "$TARGET_APP"
fi

# [5/5] 自删除脚本
rm -f "$0" 2>/dev/null || true
exit 0
'''

    @classmethod
    def _build_macos_patch_script(
        cls,
        *,
        old_pid: int,
        original_uid: int,
        patch_app_dir: Path,
        rel_app_path: str,
        extract_root: Path,
        target_app: Path,
    ) -> str:
        """生成 macOS 增量更新脚本（克隆当前 .app -> 仅替换内部 app/ -> 保留 Entitlements 重签并严格校验 -> 原子替换唤醒）。"""
        install_dir = target_app.parent
        app_name = target_app.name
        q_patch_app = shlex.quote(str(patch_app_dir))
        q_rel_app = shlex.quote(rel_app_path.strip("/"))
        q_target_app = shlex.quote(str(target_app))
        q_install_dir = shlex.quote(str(install_dir))
        q_app_name = shlex.quote(app_name)
        q_extract_root = shlex.quote(str(extract_root))
        env_scrub = cls._posix_env_scrub_snippet()

        return f'''#!/bin/bash
set -u
trap '' HUP PIPE
OLD_PID={int(old_pid)}
ORIGINAL_UID={int(original_uid)}
PATCH_APP_DIR={q_patch_app}
REL_APP_PATH={q_rel_app}
TARGET_APP={q_target_app}
INSTALL_DIR={q_install_dir}
APP_NAME={q_app_name}
EXTRACT_ROOT={q_extract_root}
LOG_FILE="${{TMPDIR:-/tmp}}/mtools_update.log"

exec >>"$LOG_FILE" 2>&1
echo "=== MTools macOS Incremental Patch (OLD_PID=$OLD_PID) $(date '+%Y-%m-%d %H:%M:%S') ==="

# [1/5] 等待旧进程退出
for _ in $(seq 1 40); do
    if ! kill -0 "$OLD_PID" 2>/dev/null; then
        break
    fi
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) break ;;
    esac
    sleep 0.25
done
if kill -0 "$OLD_PID" 2>/dev/null; then
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) ;;
        *) kill -9 "$OLD_PID" 2>/dev/null || true; sleep 0.4 ;;
    esac
fi

# [2/5] 防护：若目标 .app 已使用 Developer ID 等正式证书签名，拒绝执行 --sign - 增量改包以保护签名与 TCC 授权
SIGN_INFO="$(/usr/bin/codesign -dv --verbose=2 "$TARGET_APP" 2>&1 || true)"
if ! printf '%s\n' "$SIGN_INFO" | grep -q "Signature=adhoc"; then
    if printf '%s\n' "$SIGN_INFO" | grep -q "Authority=Developer ID" || printf '%s\n' "$SIGN_INFO" | grep "^TeamIdentifier=" | grep -vq "^TeamIdentifier=not set$"; then
        echo "检测到目标应用为正式证书签名，中止 .mpatch 原地改包重签以保护签名与 TCC 授权，请改用完整签名包更新"
        exit 1
    fi
fi

# [2/5] 克隆当前 .app 至同目录临时副本，仅替换内部业务代码 app/ 目录
STAGING_APP="${{INSTALL_DIR}}/.${{APP_NAME}}.patching.$$"
rm -rf "$STAGING_APP" 2>/dev/null || true
if command -v ditto >/dev/null 2>&1; then
    ditto "$TARGET_APP" "$STAGING_APP" || {{ echo "ditto 克隆原应用失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
else
    cp -R "$TARGET_APP" "$STAGING_APP" || {{ echo "cp 克隆原应用失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
fi

DEST_INTERNAL_APP="${{STAGING_APP}}/${{REL_APP_PATH}}"
if [ ! -d "$(dirname "$DEST_INTERNAL_APP")" ]; then
    echo "目标内部 app 父目录不存在: $(dirname "$DEST_INTERNAL_APP")"
    rm -rf "$STAGING_APP" 2>/dev/null || true
    exit 1
fi
rm -rf "$DEST_INTERNAL_APP" || {{ rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
cp -a "$PATCH_APP_DIR" "$DEST_INTERNAL_APP" || {{ echo "替换内部 app/ 失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}

if [ "$ORIGINAL_UID" != "0" ] && [ "$(id -u)" = "0" ]; then
    chown -R "$ORIGINAL_UID":staff "$STAGING_APP" 2>/dev/null || true
fi
xattr -cr "$STAGING_APP" 2>/dev/null || true

# [3/5] 保留原有 TCC Entitlements 刷新嵌套 Framework 与外层 .app 签名密封并执行严格校验
if [ -d "$STAGING_APP/Contents/Frameworks/serious_python_darwin.framework" ]; then
    /usr/bin/codesign --force --sign - --preserve-metadata=identifier,entitlements,flags,runtime \
        "$STAGING_APP/Contents/Frameworks/serious_python_darwin.framework" || {{
        echo "重签 serious_python_darwin.framework 失败"
        rm -rf "$STAGING_APP" 2>/dev/null || true
        exit 1
    }}
fi
/usr/bin/codesign --force --sign - --preserve-metadata=identifier,entitlements,flags,runtime "$STAGING_APP" || {{
    echo "重签 MTools.app 失败"
    rm -rf "$STAGING_APP" 2>/dev/null || true
    exit 1
}}
/usr/bin/codesign --verify --deep --strict "$STAGING_APP" || {{
    echo "增量签名完整性校验未通过，中止替换以保护原应用"
    rm -rf "$STAGING_APP" 2>/dev/null || true
    exit 1
}}

rm -rf "$TARGET_APP" || {{ echo "移除旧应用失败"; rm -rf "$STAGING_APP" 2>/dev/null || true; exit 1; }}
mv "$STAGING_APP" "$TARGET_APP" || {{ echo "原子启用新应用失败"; exit 1; }}
touch "$TARGET_APP" 2>/dev/null || true
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$TARGET_APP" 2>/dev/null || true

# [4/5] 清理临时目录并唤醒新版本
rm -rf "$EXTRACT_ROOT" 2>/dev/null || true
{env_scrub}

if [ "$(id -u)" = "0" ] && [ "$ORIGINAL_UID" != "0" ]; then
    launchctl asuser "$ORIGINAL_UID" /usr/bin/open -n "$TARGET_APP" || /usr/bin/open -n "$TARGET_APP"
else
    /usr/bin/open -n "$TARGET_APP"
fi

# [5/5] 自删除脚本
rm -f "$0" 2>/dev/null || true
exit 0
'''

    @staticmethod
    def _resolve_macos_rel_app_path(target_app: Path, extract_root: Path) -> str:
        """定位 macOS .app 内部业务代码 app/ 目录相对于 .app 根的精确路径。"""
        live_app = resolve_packaged_app_dir()
        if live_app is not None:
            try:
                return live_app.resolve().relative_to(target_app.resolve()).as_posix()
            except ValueError:
                pass

        sidecar = extract_root / ".mtools_patch_meta.json"
        if sidecar.is_file():
            try:
                import json as _json
                rel = str(_json.loads(sidecar.read_text(encoding="utf-8")).get("rel_app_path") or "").strip("/")
                if rel and (target_app / rel).is_dir():
                    return rel
            except Exception:
                pass

        for cand in sorted(target_app.rglob("app")):
            if cand.is_dir() and ((cand / "main.pyc").is_file() or (cand / "main.py").is_file()):
                return cand.relative_to(target_app).as_posix()

        raise Exception(f"未能在 {target_app} 内定位现有的 app/ 业务目录")

    def _create_macos_update_script(
        self,
        source_dir: Path,
        target_app: Path,
        exit_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        """创建 macOS 专用更新脚本（自动区分整包替换与 .mpatch 内部 app/ 增量热替换）。"""
        new_app = self._find_app_in_extract(source_dir)
        patch_app_dir = source_dir / "app"
        is_patch = new_app is None and patch_app_dir.is_dir() and (
            (patch_app_dir / "main.pyc").is_file() or (patch_app_dir / "main.py").is_file()
        )
        if not new_app and not is_patch:
            raise Exception("更新包中既未找到 .app bundle，也未找到有效的增量 app/ 目录")

        install_dir = target_app.parent
        needs_admin = (
            not os.access(install_dir, os.W_OK)
            or (target_app.exists() and not os.access(target_app, os.W_OK))
        )

        old_pid = os.getpid()
        original_uid = os.getuid() if hasattr(os, "getuid") else 0
        temp_base = self._resolve_updater_work_root()
        script_path = temp_base / f"mtools_updater_{old_pid}_{int(time.time())}.sh"

        if is_patch:
            rel_app_path = self._resolve_macos_rel_app_path(target_app, source_dir.parent)
            script_content = self._build_macos_patch_script(
                old_pid=old_pid,
                original_uid=original_uid,
                patch_app_dir=patch_app_dir,
                rel_app_path=rel_app_path,
                extract_root=source_dir.parent,
                target_app=target_app,
            )
        else:
            assert new_app is not None
            script_content = self._build_macos_update_script(
                old_pid=old_pid,
                original_uid=original_uid,
                new_app=new_app,
                extract_root=source_dir.parent,
                target_app=target_app,
            )

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(script_content)
        os.chmod(script_path, 0o755)

        clean_env = build_clean_relaunch_env()
        if needs_admin:
            escaped_for_applescript = str(script_path).replace("\\", "\\\\").replace('"', '\\"')
            proc = subprocess.Popen(
                [
                    "osascript",
                    "-e",
                    f'do shell script "/bin/bash \\"{escaped_for_applescript}\\"" with administrator privileges',
                ],
                cwd=str(temp_base),
                env=clean_env,
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            proc = subprocess.Popen(
                ["/bin/bash", str(script_path)],
                cwd=str(temp_base),
                env=clean_env,
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        self._updater_pid = getattr(proc, "pid", None)

        self._shutdown_for_update(exit_callback)

    @classmethod
    def _build_unix_update_script(
        cls,
        *,
        old_pid: int,
        actual_source: Path,
        extract_root: Path,
        target_dir: Path,
        target_exe: Path,
    ) -> str:
        """生成 Linux/Unix 自动更新与唤醒脚本。"""
        q_source = shlex.quote(str(actual_source))
        q_extract_root = shlex.quote(str(extract_root))
        q_target_dir = shlex.quote(str(target_dir))
        q_target_exe = shlex.quote(str(target_exe))
        env_scrub = cls._posix_env_scrub_snippet()

        return f'''#!/bin/bash
set -u
trap '' HUP PIPE
OLD_PID={int(old_pid)}
ACTUAL_SOURCE={q_source}
EXTRACT_ROOT={q_extract_root}
TARGET_DIR={q_target_dir}
TARGET_EXE={q_target_exe}
LOG_FILE="${{TMPDIR:-/tmp}}/mtools_update.log"

exec >>"$LOG_FILE" 2>&1
echo "=== MTools Unix Update (OLD_PID=$OLD_PID) $(date '+%Y-%m-%d %H:%M:%S') ==="

# [1/4] 等待旧进程退出（含僵尸态 Z 识别，避免父进程尚未 wait 时空等）
for _ in $(seq 1 40); do
    if ! kill -0 "$OLD_PID" 2>/dev/null; then
        break
    fi
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) break ;;
    esac
    sleep 0.25
done
if kill -0 "$OLD_PID" 2>/dev/null; then
    _st="$(ps -p "$OLD_PID" -o stat= 2>/dev/null | tr -d '[:space:]')"
    case "$_st" in
        ""|Z*) ;;
        *) kill -9 "$OLD_PID" 2>/dev/null || true; sleep 0.4 ;;
    esac
fi

# [2/4] 按更新包顶层条目同步到目标目录（清理旧模块同时保留用户便携数据目录）
mkdir -p "$TARGET_DIR" || exit 1
shopt -s dotglob nullglob
SOURCE_ITEMS=("$ACTUAL_SOURCE"/*)
if [ "${{#SOURCE_ITEMS[@]}}" -eq 0 ]; then
    echo "错误：更新源目录为空: $ACTUAL_SOURCE"
    exit 1
fi
for item in "${{SOURCE_ITEMS[@]}}"; do
    base_name="$(basename "$item")"
    rm -rf "$TARGET_DIR/$base_name" 2>/dev/null || true
    cp -a "$item" "$TARGET_DIR/$base_name" || {{
        echo "错误：复制 $base_name 失败！更新中止。"
        exit 1
    }}
done
shopt -u dotglob nullglob

chmod +x "$TARGET_EXE" || true

# [3/4] 清理临时目录
rm -rf "$EXTRACT_ROOT" 2>/dev/null || true

# [4/4] 清洗运行时环境变量并脱离当前会话唤醒新版本
{env_scrub}

cd "$TARGET_DIR" || exit 1
if command -v setsid >/dev/null 2>&1; then
    setsid "$TARGET_EXE" >/dev/null 2>&1 </dev/null &
else
    nohup "$TARGET_EXE" >/dev/null 2>&1 </dev/null &
fi

sleep 1
rm -f "$0" 2>/dev/null || true
exit 0
'''

    def _create_unix_update_script(self, source_dir: Path, target_dir: Path, exit_callback: Optional[Callable[[], None]] = None) -> None:
        """创建 Unix/Linux 更新脚本并重启应用。"""
        if _is_packaged_app():
            from utils.platform_utils import get_real_executable_path
            expected_name = get_real_executable_path().name
        else:
            expected_name = "MTools"
        is_patch = (source_dir.parent / ".mtools_patch_meta.json").is_file()
        main_exe = None if is_patch else self._find_unix_main_exe(source_dir, expected_name)

        if main_exe:
            actual_source = main_exe.parent
        else:
            actual_source = source_dir
            main_exe = target_dir / expected_name

        old_pid = os.getpid()
        target_exe = target_dir / main_exe.name
        temp_base = self._resolve_updater_work_root()
        script_path = temp_base / f"mtools_updater_{old_pid}_{int(time.time())}.sh"

        script_content = self._build_unix_update_script(
            old_pid=old_pid,
            actual_source=actual_source,
            extract_root=source_dir.parent,
            target_dir=target_dir,
            target_exe=target_exe,
        )

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(script_content)
        os.chmod(script_path, 0o755)

        proc = subprocess.Popen(
            ["/bin/bash", str(script_path)],
            cwd=str(temp_base),
            env=build_clean_relaunch_env(),
            start_new_session=True,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._updater_pid = getattr(proc, "pid", None)

        self._shutdown_for_update(exit_callback)
    
    async def check_and_download_update(
        self,
        progress_callback: Optional[Callable[[int, int], None]] = None
    ) -> tuple[UpdateInfo, Optional[Path]]:
        """检查更新并下载。
        
        Args:
            progress_callback: 下载进度回调函数
        
        Returns:
            (更新信息, 下载文件路径)，如果没有更新则返回 (更新信息, None)
        """
        # 检查更新
        update_info = await self.update_service.check_update_async()
        
        if update_info.status != UpdateStatus.UPDATE_AVAILABLE:
            return update_info, None
        
        if not update_info.download_url:
            return update_info, None
        
        # 下载更新
        try:
            fb_urls = [update_info.raw_download_url] if (
                update_info.raw_download_url and update_info.raw_download_url != update_info.download_url
            ) else []
            download_path = await self.download_update(
                update_info.download_url,
                progress_callback,
                expected_size=int(update_info.asset_size or 0),
                expected_sha256=update_info.patch_sha256 if update_info.is_incremental else None,
                fallback_urls=fb_urls,
            )
            return update_info, download_path
        except Exception as e:
            # 增量下载失败时自动回退至完整包下载
            if update_info.is_incremental and update_info.full_download_url and update_info.full_download_url != update_info.download_url:
                try:
                    logger.warning(f"增量下载失败 ({e})，自动回退下载完整编译包")
                    full_fb = [update_info.raw_full_download_url] if (
                        update_info.raw_full_download_url and update_info.raw_full_download_url != update_info.full_download_url
                    ) else []
                    download_path = await self.download_update(
                        update_info.full_download_url,
                        progress_callback,
                        expected_size=int(update_info.full_asset_size or 0),
                        fallback_urls=full_fb,
                    )
                    update_info.is_incremental = False
                    return update_info, download_path
                except Exception as full_exc:
                    e = full_exc
            update_info.status = UpdateStatus.ERROR
            update_info.error_message = str(e)
            return update_info, None
    
    async def full_update_process(
        self,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        extract_callback: Optional[Callable[[], None]] = None,
        apply_callback: Optional[Callable[[], None]] = None,
        exit_callback: Optional[Callable[[], None]] = None
    ) -> UpdateInfo:
        """完整的更新流程：检查 -> 下载 -> 解压 -> 应用。
        
        Args:
            progress_callback: 下载进度回调
            extract_callback: 解压开始回调
            apply_callback: 应用更新开始回调
            exit_callback: 自定义退出回调函数，用于优雅关闭应用
        
        Returns:
            更新信息
        """
        # 检查并下载
        update_info, download_path = await self.check_and_download_update(progress_callback)
        
        if not download_path:
            return update_info
        
        try:
            # 解压
            if extract_callback:
                extract_callback()
            
            extract_dir = self.extract_update(download_path)
            
            # 应用更新
            if apply_callback:
                apply_callback()
            
            self.apply_update(extract_dir, exit_callback)
            
            # 注意：apply_update 会退出应用，下面的代码不会执行
            return update_info
        
        except Exception as e:
            update_info.status = UpdateStatus.ERROR
            update_info.error_message = str(e)
            return update_info
    
    def _cleanup_old_temp_files(self) -> None:
        """清理旧的更新临时文件。
        
        在应用启动时调用，清理之前失败的更新留下的临时文件（含系统临时目录与 updater_cache）。
        """
        try:
            scan_roots: list[Path] = []
            seen_roots: set[str] = set()
            for candidate in (Path(tempfile.gettempdir()), self._resolve_updater_work_root()):
                try:
                    key = str(candidate.resolve())
                except OSError:
                    key = str(candidate)
                if key not in seen_roots and candidate.is_dir():
                    seen_roots.add(key)
                    scan_roots.append(candidate)

            patterns = (
                ("update*.bat", "update*.ps1", "mtools_updater_*")
                if platform.system() == "Windows"
                else ("update*.sh", "mtools_updater_*")
            )
            now = time.time()

            for temp_base in scan_roots:
                for temp_dir in temp_base.glob("mtools_update_*"):
                    if temp_dir.is_dir():
                        try:
                            if (now - temp_dir.stat().st_mtime) > 86400:
                                shutil.rmtree(temp_dir, ignore_errors=True)
                        except Exception:
                            pass

                for pattern in patterns:
                    for script in temp_base.glob(pattern):
                        try:
                            if (now - script.stat().st_mtime) > 86400:
                                script.unlink(missing_ok=True)
                        except Exception:
                            pass

        except Exception:
            # 清理失败不影响应用启动
            pass


# 便捷函数
async def check_for_updates() -> UpdateInfo:
    """检查更新的便捷函数。"""
    updater = AutoUpdater()
    return await updater.update_service.check_update_async()


async def auto_update(
    progress_callback: Optional[Callable[[int, int], None]] = None
) -> UpdateInfo:
    """自动更新的便捷函数。
    
    Args:
        progress_callback: 下载进度回调
    
    Returns:
        更新信息
    """
    updater = AutoUpdater()
    return await updater.full_update_process(progress_callback)
