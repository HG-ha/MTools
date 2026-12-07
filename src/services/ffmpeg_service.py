# -*- coding: utf-8 -*-
"""FFmpeg 安装和管理服务模块。

提供FFmpeg的检测、下载、安装功能。
"""

import os
import platform
import subprocess
import threading
import zipfile
from pathlib import Path
from typing import Callable, Optional, Tuple, Dict

import ffmpeg
import httpx
import re

from utils.file_utils import get_app_root


def _decode_ffmpeg_stderr(stderr: Optional[bytes]) -> str:
    """宽松解码 ffmpeg 的 stderr 字节流。

    Windows 中文系统下 ffmpeg 可能输出 GBK 编码的字符，直接 utf-8 严格解码会
    触发 UnicodeDecodeError，把真正的 ffmpeg 错误原因盖掉。这里先试 utf-8，
    失败再试 gbk，最后回退到 utf-8 忽略非法字节，确保任何情况下都能拿到可读文本。
    """
    if not stderr:
        return ""
    if isinstance(stderr, str):
        return stderr
    for enc in ("utf-8", "gbk"):
        try:
            return stderr.decode(enc)
        except UnicodeDecodeError:
            continue
    return stderr.decode("utf-8", errors="replace")


class FFmpegService:
    """FFmpeg 安装和管理服务类。
    
    提供FFmpeg的检测、下载、安装功能：
    - 检测系统ffmpeg和本地ffmpeg
    - 自动下载ffmpeg
    - 安装到应用程序目录
    """
    
    # FFmpeg 下载链接（支持多个备用地址）
    # Windows essentials 版本已包含 NVIDIA GPU 硬件加速支持（NVENC/NVDEC/CUVID）
    # macOS 使用 zip 格式静态编译版本，Linux 使用 tar.xz 静态编译版本
    FFMPEG_WINDOWS_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/ffmpeg-8.0.1-essentials_build.zip",
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    ]
    # macOS x86_64 (Intel) 下载地址
    FFMPEG_MACOS_X64_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/ffmpeg-8.0.1.zip",
        "https://evermeet.cx/ffmpeg/ffmpeg-8.0.1.zip",
    ]
    FFPROBE_MACOS_X64_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/ffprobe-8.0.1.zip",
        "https://evermeet.cx/ffmpeg/ffprobe-8.0.1.zip",
    ]
    # macOS arm64 (Apple Silicon) 下载地址
    FFMPEG_MACOS_ARM64_URLS = [
        "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffmpeg.zip",
    ]
    FFPROBE_MACOS_ARM64_URLS = [
        "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/ffprobe.zip",
    ]
    FFMPEG_LINUX_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/ffmpeg-release-amd64-static.tar.xz",
        "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
    ]
    
    # 进程级探测缓存：避免每次打开媒体工具都反复拉起 ffmpeg -version / -encoders / 试编码子进程
    _PROBE_CACHE_LOCK = threading.RLock()
    _GPU_DETECT_INFLIGHT_LOCK = threading.Lock()
    _PREWARM_STARTED: bool = False
    _AVAILABILITY_CACHE: Dict[Tuple[str, bool], Tuple[bool, str]] = {}
    _GPU_ENCODERS_CACHE: Dict[str, dict] = {}
    _ENCODER_USABLE_GLOBAL_CACHE: Dict[Tuple[str, str], bool] = {}
    _SAFE_PROBE_CACHE: Dict[Tuple[str, int, int], dict] = {}

    def __init__(self, config_service=None) -> None:
        """初始化FFmpeg服务。
        
        Args:
            config_service: 配置服务实例（可选）
        """
        self.config_service = config_service
        
        # 获取应用程序根目录
        self.app_root = get_app_root()
    
        # 编码器可用性验证缓存（避免每次构建 UI 都跑一次 ffmpeg）
        self._encoder_usable_cache: Dict[str, bool] = {}

    @classmethod
    def invalidate_probe_cache(cls) -> None:
        """清空 FFmpeg 可用性与编码器探测缓存（在下载/安装后调用）。"""
        with cls._PROBE_CACHE_LOCK:
            cls._AVAILABILITY_CACHE.clear()
            cls._GPU_ENCODERS_CACHE.clear()
            cls._ENCODER_USABLE_GLOBAL_CACHE.clear()
            cls._SAFE_PROBE_CACHE.clear()
            cls._PREWARM_STARTED = False

    def prewarm_probes_async(self) -> None:
        """后台单实例预热 FFmpeg 可用性与 GPU 编码器探测，防止多处同时并发拉起数十个试编码子进程。"""
        with self._PROBE_CACHE_LOCK:
            if FFmpegService._PREWARM_STARTED:
                return
            FFmpegService._PREWARM_STARTED = True

        def _warm() -> None:
            try:
                ok, _ = self.is_ffmpeg_available()
                if ok:
                    ffprobe_path = self.get_ffprobe_path()
                    if ffprobe_path:
                        subprocess.run(
                            [ffprobe_path, "-version"],
                            capture_output=True,
                            timeout=4,
                            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                        )
                    self.detect_gpu_encoders()
            except Exception:
                pass
        threading.Thread(target=_warm, name="FFmpegProbePrewarm", daemon=True).start()
    
    @property
    def ffmpeg_dir(self) -> Path:
        """获取FFmpeg目录路径（动态读取）。"""
        system = platform.system()
        
        # 使用数据目录
        if self.config_service:
            data_dir = self.config_service.get_data_dir()
            new_dir = data_dir / "tools" / "ffmpeg"
            
            # 兼容性检查：如果旧路径存在ffmpeg而新路径没有，使用旧路径
            if system == "Windows":
                old_dir = self.app_root / "bin" / "windows" / "ffmpeg"
                old_exe = old_dir / "bin" / "ffmpeg.exe"
                new_exe = new_dir / "bin" / "ffmpeg.exe"
            else:  # macOS
                old_dir = self.app_root / "bin" / system.lower() / "ffmpeg"
                old_exe = old_dir / "bin" / "ffmpeg"
                new_exe = new_dir / "bin" / "ffmpeg"
            
            if old_exe.exists() and not new_exe.exists():
                return old_dir
            
            return new_dir
        else:
            # 回退到应用根目录
            if system == "Windows":
                return self.app_root / "bin" / "windows" / "ffmpeg"
            else:
                return self.app_root / "bin" / system.lower() / "ffmpeg"
    
    @property
    def ffmpeg_bin(self) -> Path:
        """获取FFmpeg bin目录路径（动态读取）。"""
        return self.ffmpeg_dir / "bin"
    
    @property
    def ffmpeg_exe(self) -> Path:
        """获取ffmpeg可执行文件路径（动态读取）。"""
        system = platform.system()
        if system == "Windows":
            return self.ffmpeg_bin / "ffmpeg.exe"
        else:
            return self.ffmpeg_bin / "ffmpeg"
    
    @property
    def ffprobe_exe(self) -> Path:
        """获取ffprobe可执行文件路径（动态读取）。"""
        system = platform.system()
        if system == "Windows":
            return self.ffmpeg_bin / "ffprobe.exe"
        else:
            return self.ffmpeg_bin / "ffprobe"
    
    def _get_temp_dir(self) -> Path:
        """获取临时目录。
        
        Returns:
            临时目录路径
        """
        if self.config_service:
            return self.config_service.get_temp_dir()
        
        # 回退到默认临时目录
        temp_dir = self.app_root / "storage" / "temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        return temp_dir
    
    def is_ffmpeg_available(self, *, force_refresh: bool = False) -> Tuple[bool, str]:
        """检查FFmpeg是否可用（带进程级探测缓存）。
        
        Returns:
            (是否可用, ffmpeg路径或错误信息)
        """
        local_exe = self.ffmpeg_exe
        local_exists = local_exe.exists()
        cache_key = (str(local_exe), local_exists)
        if not force_refresh:
            with self._PROBE_CACHE_LOCK:
                cached = self._AVAILABILITY_CACHE.get(cache_key)
                if cached is not None:
                    return cached

        result_pair: Tuple[bool, str] = (False, "未安装")

        # 首先检查本地ffmpeg
        if local_exists:
            try:
                result = subprocess.run(
                    [str(local_exe), "-version"],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                if result.returncode == 0:
                    result_pair = (True, str(local_exe))
            except PermissionError:
                # 文件存在但没有执行权限 - 尝试修复权限
                try:
                    import stat
                    local_exe.chmod(local_exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    if self.ffprobe_exe.exists():
                        self.ffprobe_exe.chmod(self.ffprobe_exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    # macOS: 清除 quarantine 属性
                    if platform.system() == "Darwin":
                        subprocess.run(["xattr", "-cr", str(self.ffmpeg_bin)], capture_output=True, timeout=5)
                    # 重试执行
                    result = subprocess.run(
                        [str(local_exe), "-version"],
                        capture_output=True, encoding='utf-8', errors='replace', timeout=5,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    if result.returncode == 0:
                        result_pair = (True, str(local_exe))
                except Exception:
                    pass
            except OSError as e:
                # errno 86 = Bad CPU type in executable
                # 例如在 Apple Silicon Mac 上运行了 x86_64 的二进制文件
                if e.errno == 86:
                    # 删除架构不匹配的旧文件，以便重新下载正确版本
                    try:
                        import shutil
                        if self.ffmpeg_bin.exists():
                            shutil.rmtree(self.ffmpeg_bin)
                    except Exception:
                        pass
                # 其他 OSError 也视为不可用
            except Exception:
                pass
        
        # 检查系统环境变量中的ffmpeg
        if not result_pair[0]:
            try:
                result = subprocess.run(
                    ["ffmpeg", "-version"],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                if result.returncode == 0:
                    result_pair = (True, "系统ffmpeg")
            except Exception:
                pass

        with self._PROBE_CACHE_LOCK:
            self._AVAILABILITY_CACHE[(str(local_exe), local_exe.exists())] = result_pair
        return result_pair
    
    def get_ffmpeg_path(self) -> Optional[str]:
        """获取可用的ffmpeg路径。
        
        Returns:
            ffmpeg可执行文件路径，如果不可用则返回None
        """
        # 优先使用本地ffmpeg
        if self.ffmpeg_exe.exists():
            return str(self.ffmpeg_exe)
        
        # 使用系统ffmpeg
        try:
            result = subprocess.run(
                ["ffmpeg", "-version"],
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            )
            if result.returncode == 0:
                return "ffmpeg"  # 系统PATH中的ffmpeg
        except Exception:
            pass
        
        return None
    
    def get_ffprobe_path(self) -> Optional[str]:
        """获取可用的ffprobe路径。
        
        Returns:
            ffprobe可执行文件路径，如果不可用则返回None
        """
        # 优先使用本地ffprobe
        if self.ffprobe_exe.exists():
            return str(self.ffprobe_exe)
        
        # 使用系统ffprobe
        try:
            result = subprocess.run(
                ["ffprobe", "-version"],
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            )
            if result.returncode == 0:
                return "ffprobe"  # 系统PATH中的ffprobe
        except Exception:
            pass
        
        return None
    
    def _stream_download(
        self,
        url: str,
        dest_path: Path,
        progress_callback: Optional[Callable[[float, str], None]] = None,
        progress_base: float = 0.0,
        progress_scale: float = 0.7,
        label: str = "下载中",
    ) -> None:
        """从 URL 流式下载文件，支持 SSL 错误自动降级重试。
        
        Args:
            url: 下载地址
            dest_path: 保存路径
            progress_callback: 进度回调
            progress_base: 进度基准值
            progress_scale: 进度缩放比例
            label: 进度提示标签
        
        Raises:
            Exception: 下载失败时抛出异常
        """
        # 先用默认 SSL 验证，如果 SSL 握手失败则降级为不验证重试
        for verify in (True, False):
            try:
                with httpx.stream(
                    "GET", url, follow_redirects=True, timeout=120.0, verify=verify
                ) as response:
                    response.raise_for_status()
                    
                    total_size = int(response.headers.get('content-length', 0))
                    downloaded = 0
                    
                    with open(dest_path, 'wb') as f:
                        for chunk in response.iter_bytes(chunk_size=8192):
                            if chunk:
                                f.write(chunk)
                                downloaded += len(chunk)
                                
                                if progress_callback and total_size > 0:
                                    progress = progress_base + (downloaded / total_size * progress_scale)
                                    size_mb = downloaded / (1024 * 1024)
                                    total_mb = total_size / (1024 * 1024)
                                    progress_callback(
                                        progress,
                                        f"{label}: {size_mb:.1f}/{total_mb:.1f} MB"
                                    )
                return  # 下载成功
            except Exception as e:
                err_str = str(e).lower()
                is_ssl_error = "ssl" in err_str or "ssl" in type(e).__name__.lower()
                if verify and is_ssl_error:
                    # SSL 错误，降级为不验证重试
                    from utils import logger
                    logger.warning(f"SSL 错误，尝试跳过验证重试: {e}")
                    continue
                raise  # 非 SSL 错误或已是降级模式，直接抛出

    def download_ffmpeg(
        self,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Tuple[bool, str]:
        """下载并安装FFmpeg到本地目录。
        
        Args:
            progress_callback: 进度回调函数，接收(进度0-1, 状态消息)
        
        Returns:
            (是否成功, 消息)
        """
        try:
            # 获取临时下载目录
            temp_dir = self._get_temp_dir()
            system = platform.system()
            
            # 根据平台选择下载链接和文件格式
            if system == "Darwin":
                machine = platform.machine()
                if machine == "arm64":
                    download_urls = self.FFMPEG_MACOS_ARM64_URLS
                    ffprobe_urls = self.FFPROBE_MACOS_ARM64_URLS
                else:
                    download_urls = self.FFMPEG_MACOS_X64_URLS
                    ffprobe_urls = self.FFPROBE_MACOS_X64_URLS
                archive_path = temp_dir / "ffmpeg.zip"  # macOS 使用 zip 格式
                ffprobe_path = temp_dir / "ffprobe.zip"
            elif system == "Linux":
                download_urls = self.FFMPEG_LINUX_URLS
                archive_path = temp_dir / "ffmpeg.tar.xz"
            else:  # Windows
                download_urls = self.FFMPEG_WINDOWS_URLS
                archive_path = temp_dir / "ffmpeg.zip"
            
            # 尝试多个下载地址
            if progress_callback:
                progress_callback(0.0, "开始下载FFmpeg...")
            
            last_error = None
            for url_index, download_url in enumerate(download_urls):
                try:
                    if progress_callback:
                        url_name = "主下载地址" if url_index == 0 else f"备用地址 {url_index}"
                        progress_callback(0.0, f"正在尝试从 {url_name} 下载 FFmpeg...")
                    
                    self._stream_download(
                        download_url, archive_path,
                        progress_callback=progress_callback,
                        progress_base=0.0,
                        progress_scale=0.7 if system != "Darwin" else 0.5,
                        label="下载中",
                    )
                    
                    # 下载成功，跳出循环
                    break
                
                except Exception as e:
                    last_error = str(e)
                    from utils import logger
                    logger.warning(f"从地址 {url_index + 1} 下载 FFmpeg 失败: {e}")
                    
                    # 如果不是最后一个地址，继续尝试下一个
                    if url_index < len(download_urls) - 1:
                        continue
                    else:
                        # 所有地址都失败了
                        return False, f"所有下载地址均失败，最后错误: {last_error}"
            
            # macOS 需要单独下载 ffprobe
            if system == "Darwin":
                if progress_callback:
                    progress_callback(0.5, "ffmpeg 下载完成，开始下载 ffprobe...")
                
                last_error = None
                for url_index, download_url in enumerate(ffprobe_urls):
                    try:
                        if progress_callback:
                            url_name = "主下载地址" if url_index == 0 else f"备用地址 {url_index}"
                            progress_callback(0.5, f"正在从 {url_name} 下载 ffprobe...")
                        
                        self._stream_download(
                            download_url, ffprobe_path,
                            progress_callback=progress_callback,
                            progress_base=0.5,
                            progress_scale=0.2,
                            label="下载 ffprobe",
                        )
                        
                        # 下载成功，跳出循环
                        break
                    
                    except Exception as e:
                        last_error = str(e)
                        from utils import logger
                        logger.warning(f"从地址 {url_index + 1} 下载 ffprobe 失败: {e}")
                        
                        # 如果不是最后一个地址，继续尝试下一个
                        if url_index < len(ffprobe_urls) - 1:
                            continue
                        else:
                            # 所有地址都失败了
                            return False, f"ffprobe 所有下载地址均失败，最后错误: {last_error}"
            
            if progress_callback:
                progress_callback(0.7, "下载完成，开始解压...")
            
            # 解压到临时目录
            extract_dir = temp_dir / "ffmpeg_extracted"
            if extract_dir.exists():
                import shutil
                shutil.rmtree(extract_dir)
            extract_dir.mkdir(parents=True, exist_ok=True)
            
            # 根据平台使用不同的解压方法
            if system == "Darwin":
                # macOS: 解压 zip (ffmpeg 和 ffprobe)
                with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                    zip_ref.extractall(extract_dir)
                
                # 解压 ffprobe
                ffprobe_extract_dir = temp_dir / "ffprobe_extracted"
                if ffprobe_extract_dir.exists():
                    import shutil
                    shutil.rmtree(ffprobe_extract_dir)
                ffprobe_extract_dir.mkdir(parents=True, exist_ok=True)
                
                with zipfile.ZipFile(ffprobe_path, 'r') as zip_ref:
                    zip_ref.extractall(ffprobe_extract_dir)
            elif system == "Linux":
                # Linux: 解压 tar.xz
                import tarfile
                with tarfile.open(archive_path, 'r:xz') as tar_ref:
                    tar_ref.extractall(extract_dir, filter="data")
            else:
                # Windows: 解压 zip
                with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                    zip_ref.extractall(extract_dir)
            
            if progress_callback:
                progress_callback(0.85, "解压完成，正在安装...")
            
            # 创建目标目录
            self.ffmpeg_dir.mkdir(parents=True, exist_ok=True)
            
            # 复制文件到目标目录
            import shutil
            import stat
            
            if system == "Darwin":
                # macOS: evermeet.cx 下载的 zip 包含独立的可执行文件
                # 创建 bin 目录
                if self.ffmpeg_bin.exists():
                    shutil.rmtree(self.ffmpeg_bin)
                self.ffmpeg_bin.mkdir(parents=True, exist_ok=True)
                
                # 复制 ffmpeg
                ffmpeg_exe = extract_dir / "ffmpeg"
                if ffmpeg_exe.exists():
                    dest = self.ffmpeg_bin / "ffmpeg"
                    shutil.copy2(ffmpeg_exe, dest)
                    # 确保可执行权限
                    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                
                # 复制 ffprobe
                ffprobe_exe = ffprobe_extract_dir / "ffprobe"
                if ffprobe_exe.exists():
                    dest = self.ffmpeg_bin / "ffprobe"
                    shutil.copy2(ffprobe_exe, dest)
                    # 确保可执行权限
                    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            elif system == "Linux":
                # Linux: johnvansickle 的静态编译版本，包含在子目录中
                # 创建 bin 目录
                if self.ffmpeg_bin.exists():
                    shutil.rmtree(self.ffmpeg_bin)
                self.ffmpeg_bin.mkdir(parents=True, exist_ok=True)
                
                # 查找解压后的 ffmpeg 目录
                ffmpeg_folders = list(extract_dir.glob("ffmpeg-*"))
                if ffmpeg_folders:
                    source_dir = ffmpeg_folders[0]
                    
                    # 复制 ffmpeg 和 ffprobe 可执行文件
                    for exe_name in ["ffmpeg", "ffprobe"]:
                        exe_file = source_dir / exe_name
                        if exe_file.exists():
                            dest = self.ffmpeg_bin / exe_name
                            shutil.copy2(exe_file, dest)
                            # 确保可执行权限
                            dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                else:
                    # 如果没有子目录，直接从 extract_dir 复制
                    for exe_name in ["ffmpeg", "ffprobe"]:
                        exe_file = extract_dir / exe_name
                        if exe_file.exists():
                            dest = self.ffmpeg_bin / exe_name
                            shutil.copy2(exe_file, dest)
                            # 确保可执行权限
                            dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            else:
                # Windows: 查找解压后的ffmpeg目录（通常在一个子目录中）
                ffmpeg_folders = list(extract_dir.glob("ffmpeg-*"))
                if not ffmpeg_folders:
                    return False, "下载的文件格式不正确"
                
                source_dir = ffmpeg_folders[0]
                
                # 复制 bin 目录
                source_bin = source_dir / "bin"
                if source_bin.exists():
                    if self.ffmpeg_bin.exists():
                        shutil.rmtree(self.ffmpeg_bin)
                    shutil.copytree(source_bin, self.ffmpeg_bin)
                
                # 复制其他目录（可选）
                for item in source_dir.iterdir():
                    if item.is_dir() and item.name not in ["bin"]:
                        dest = self.ffmpeg_dir / item.name
                        if dest.exists():
                            shutil.rmtree(dest)
                        shutil.copytree(item, dest)
                    elif item.is_file():
                        shutil.copy2(item, self.ffmpeg_dir / item.name)
            
            if progress_callback:
                progress_callback(0.95, "清理临时文件...")
            
            # 清理临时文件
            try:
                archive_path.unlink()
                shutil.rmtree(extract_dir)
                
                # macOS 还需要清理 ffprobe 文件
                if system == "Darwin":
                    if ffprobe_path.exists():
                        ffprobe_path.unlink()
                    if ffprobe_extract_dir.exists():
                        shutil.rmtree(ffprobe_extract_dir)
            except Exception:
                pass  # 清理失败不影响安装结果
            
            if progress_callback:
                progress_callback(0.97, "验证安装...")
            
            # 验证安装 - 不仅检查文件存在，还要验证能否执行
            if not (self.ffmpeg_exe.exists() and self.ffprobe_exe.exists()):
                return False, "安装失败：文件未正确复制"
            
            # macOS: 清除 quarantine 扩展属性，防止 Gatekeeper 阻止执行
            if system == "Darwin":
                try:
                    subprocess.run(
                        ["xattr", "-cr", str(self.ffmpeg_bin)],
                        capture_output=True, timeout=5
                    )
                except Exception:
                    pass  # xattr 失败不影响大多数情况
            
            # 验证 ffmpeg 能否正常执行
            try:
                result = subprocess.run(
                    [str(self.ffmpeg_exe), "-version"],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                )
                if result.returncode != 0:
                    return False, f"FFmpeg 已下载但无法执行（退出码: {result.returncode}），请尝试手动安装"
            except PermissionError:
                return False, "FFmpeg 已下载但没有执行权限，请检查文件权限"
            except OSError as e:
                if e.errno == 86:
                    return False, "FFmpeg 已下载但 CPU 架构不匹配（x86_64 vs arm64），请检查下载源"
                return False, f"FFmpeg 已下载但执行验证失败: {str(e)}"
            except Exception as e:
                return False, f"FFmpeg 已下载但执行验证失败: {str(e)}"
            
            self.invalidate_probe_cache()
            if progress_callback:
                progress_callback(1.0, "安装完成!")
            
            return True, f"FFmpeg 已成功安装到: {self.ffmpeg_dir}"
        
        except httpx.HTTPError as e:
            return False, f"下载失败: {str(e)}"
        except zipfile.BadZipFile:
            return False, "下载的文件损坏，请重试"
        except Exception as e:
            return False, f"安装失败: {str(e)}"

    def safe_probe(self, file_path: str) -> Optional[dict]:
        """安全地获取视频信息（处理编码问题）。
        
        Args:
            file_path: 视频文件路径
            
        Returns:
            包含视频信息的字典，如果失败则返回None
        """
        ffprobe_path = self.get_ffprobe_path()
        if not ffprobe_path:
            return None

        cache_key = None
        try:
            p = Path(file_path)
            st = p.stat()
            cache_key = (str(p), int(st.st_mtime_ns), int(st.st_size))
            with self._PROBE_CACHE_LOCK:
                cached = self._SAFE_PROBE_CACHE.get(cache_key)
                if cached is not None:
                    return dict(cached)
        except OSError:
            cache_key = None
            
        try:
            # 构建命令
            cmd = [
                ffprobe_path,
                '-show_format',
                '-show_streams',
                '-of', 'json',
                '-v', 'quiet',
                str(file_path)
            ]
            
            # 使用 subprocess 并手动处理解码
            # 注意：虽然我们尽量避免在业务层使用 subprocess，但这里是为了解决
            # ffmpeg-python 库内置 probe 函数在 Windows 下处理非 UTF-8 编码时的崩溃问题
            process = subprocess.run(
                cmd,
                capture_output=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            )
            
            if process.returncode != 0:
                return None
                
            # 尝试解码输出
            stdout_data = process.stdout
            
            # 1. 尝试 utf-8
            try:
                json_str = stdout_data.decode('utf-8')
            except UnicodeDecodeError:
                # 2. 尝试 gbk (Windows 常见)
                try:
                    json_str = stdout_data.decode('gbk')
                except UnicodeDecodeError:
                    # 3. 强制忽略错误
                    json_str = stdout_data.decode('utf-8', errors='ignore')
            
            import json
            parsed = json.loads(json_str)
            if cache_key is not None and isinstance(parsed, dict):
                with self._PROBE_CACHE_LOCK:
                    if len(self._SAFE_PROBE_CACHE) >= 256:
                        self._SAFE_PROBE_CACHE.pop(next(iter(self._SAFE_PROBE_CACHE)), None)
                    self._SAFE_PROBE_CACHE[cache_key] = parsed
            return parsed
            
        except Exception:
            return None

    def get_video_duration(self, video_path: Path) -> float:
        """获取视频时长（秒）。"""
        ffprobe_path = self.get_ffprobe_path()
        if not ffprobe_path:
            return 0.0
        try:
            probe = ffmpeg.probe(str(video_path), cmd=ffprobe_path)
            return float(probe['format']['duration'])
        except (ffmpeg.Error, KeyError):
            return 0.0

    def compress_video(
        self,
        input_path: Path,
        output_path: Path,
        params: Dict,
        progress_callback: Optional[Callable[[float, str, str], None]] = None
    ) -> Tuple[bool, str]:
        """压缩视频。

        Args:
            input_path: 输入视频路径
            output_path: 输出视频路径
            params: 压缩参数字典
            progress_callback: 进度回调 (progress, speed, remaining_time)

        Returns:
            (是否成功, 消息)
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return False, "未找到 FFmpeg"

        try:
            duration = self.get_video_duration(input_path)
            
            stream = ffmpeg.input(str(input_path))
            
            # 构建视频滤镜（分辨率缩放和帧率）
            video_filters = []
            scale = params.get("scale", "original")
            if scale == "custom":
                custom_width = params.get("custom_width")
                custom_height = params.get("custom_height")
                if custom_width and custom_height:
                    try:
                        width = int(custom_width)
                        height = int(custom_height)
                        video_filters.append(f'scale={width}:{height}')
                    except ValueError:
                        pass
            elif scale != 'original':
                height_map = {
                    '4k': 2160,
                    '2k': 1440,
                    '1080p': 1080,
                    '720p': 720,
                    '480p': 480,
                    '360p': 360,
                }
                height = height_map.get(scale)
                if height:
                    video_filters.append(f'scale=-2:{height}')
            
            # 帧率控制
            fps_mode = params.get("fps_mode", "original")
            if fps_mode == "custom":
                fps = params.get("fps")
                if fps:
                    try:
                        fps_value = float(fps)
                        video_filters.append(f'fps={fps_value}')
                    except ValueError:
                        pass
            
            # 根据模式构建参数
            if params.get("mode") == "advanced":
                # 高级模式：使用详细参数
                vcodec = params.get("vcodec", "libx264")
                
                # 如果使用默认编码器，尝试使用GPU加速
                if vcodec == "libx264":
                    gpu_encoder = self.get_preferred_gpu_encoder()
                    if gpu_encoder:
                        vcodec = gpu_encoder
                
                output_params = {
                    'vcodec': vcodec,
                    'pix_fmt': params.get("pix_fmt", "yuv420p"),
                }
                
                # 预设（某些编码器可能不支持）
                preset = params.get("preset", "medium")
                if vcodec in ["libx264", "libx265"]:
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    # NVIDIA编码器使用p1-p7预设（p4是平衡）
                    preset_map = {
                        "ultrafast": "p1", "superfast": "p2", "veryfast": "p3",
                        "faster": "p4", "fast": "p4", "medium": "p4",
                        "slow": "p5", "slower": "p6", "veryslow": "p7"
                    }
                    output_params['preset'] = preset_map.get(preset, "p4")
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf") or vcodec.startswith("av1_amf"):
                    # AMF编码器使用quality参数
                    quality_map = {
                        "ultrafast": "speed", "superfast": "speed", "veryfast": "speed",
                        "faster": "balanced", "fast": "balanced", "medium": "balanced",
                        "slow": "quality", "slower": "quality", "veryslow": "quality"
                    }
                    output_params['quality'] = quality_map.get(preset, "balanced")
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    # Intel QSV编码器
                    output_params['preset'] = preset if preset in ["veryfast", "faster", "fast", "medium", "slow"] else "medium"
                
                # 比特率控制
                bitrate_mode = params.get("bitrate_mode", "crf")
                if bitrate_mode == "crf":
                    # CRF模式（质量优先）
                    if vcodec in ["libx264", "libx265"]:
                        output_params['crf'] = params.get("crf", 23)
                    elif vcodec.startswith("libvpx") or vcodec.startswith("libaom"):
                        output_params['crf'] = params.get("crf", 30)
                    elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                        # NVIDIA编码器使用cq参数（类似CRF）
                        output_params['cq'] = params.get("crf", 23)
                    elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf") or vcodec.startswith("av1_amf"):
                        # AMD编码器使用rc参数
                        output_params['rc'] = "vbr_peak"
                        output_params['qmin'] = params.get("crf", 18)
                        output_params['qmax'] = params.get("crf", 28)
                    elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                        # Intel QSV编码器
                        output_params['global_quality'] = params.get("crf", 23)
                elif bitrate_mode == "vbr":
                    # VBR模式（可变比特率）
                    video_bitrate = params.get("video_bitrate")
                    max_bitrate = params.get("max_bitrate")
                    if video_bitrate:
                        output_params['b:v'] = f"{video_bitrate}k"
                    if max_bitrate:
                        output_params['maxrate'] = f"{max_bitrate}k"
                        output_params['bufsize'] = f"{int(max_bitrate) * 2}k"
                elif bitrate_mode == "cbr":
                    # CBR模式（恒定比特率）
                    video_bitrate = params.get("video_bitrate")
                    if video_bitrate:
                        output_params['b:v'] = f"{video_bitrate}k"
                        output_params['minrate'] = f"{video_bitrate}k"
                        output_params['maxrate'] = f"{video_bitrate}k"
                        output_params['bufsize'] = f"{int(video_bitrate) * 2}k"
                
                # 关键帧间隔（GOP）
                gop = params.get("gop")
                if gop:
                    try:
                        output_params['g'] = int(gop)
                    except ValueError:
                        pass
                
                # 音频编码
                acodec = params.get("acodec", "copy")
                output_params['acodec'] = acodec
                if acodec != "copy":
                    output_params['b:a'] = params.get("audio_bitrate", "192k")
                
                # 应用视频滤镜
                if video_filters:
                    vf_string = ','.join(video_filters)
                    output_params['vf'] = vf_string
                
                # 根据输出格式设置容器格式
                output_format = params.get("output_format", "same")
                if output_format != "same":
                    # 设置输出格式
                    output_params['format'] = output_format
                
                stream = ffmpeg.output(stream, str(output_path), **output_params)

            else:
                # 常规模式
                crf = params.get("crf", 23)
                
                # 尝试使用GPU加速编码器
                vcodec = 'libx264'
                preset = 'medium'
                gpu_encoder = self.get_preferred_gpu_encoder()
                if gpu_encoder:
                    vcodec = gpu_encoder
                    # GPU编码器可能需要不同的预设
                    if gpu_encoder.startswith("h264_nvenc") or gpu_encoder.startswith("hevc_nvenc"):
                        preset = "p4"  # NVIDIA的平衡预设
                    elif gpu_encoder.startswith("h264_amf") or gpu_encoder.startswith("hevc_amf"):
                        preset = "balanced"  # AMD的平衡预设（实际使用quality参数）
                    elif gpu_encoder.startswith("h264_qsv") or gpu_encoder.startswith("hevc_qsv"):
                        preset = "medium"  # Intel QSV
                
                output_params = {
                    'vcodec': vcodec,
                    'acodec': 'copy'
                }
                
                # 根据编码器类型设置参数
                if vcodec in ["libx264", "libx265"]:
                    output_params['crf'] = crf
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    output_params['cq'] = crf
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf"):
                    output_params['rc'] = "vbr_peak"
                    output_params['quality'] = preset
                    output_params['qmin'] = max(18, crf - 5)
                    output_params['qmax'] = min(28, crf + 5)
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    output_params['global_quality'] = crf
                    output_params['preset'] = preset
                
                # 应用视频滤镜
                if video_filters:
                    vf_string = ','.join(video_filters)
                    output_params['vf'] = vf_string
                
                # 根据输出格式设置容器格式
                output_format = params.get("output_format", "same")
                if output_format != "same":
                    output_params['format'] = output_format

                stream = ffmpeg.output(stream, str(output_path), **output_params)

            # 添加全局参数以确保进度输出
            stream = stream.global_args('-stats', '-loglevel', 'info', '-progress', 'pipe:2')
            
            # 使用 ffmpeg-python 的 run_async 运行
            process = ffmpeg.run_async(
                stream,
                cmd=ffmpeg_path,
                pipe_stderr=True,
                pipe_stdout=True,
                overwrite_output=True
            )
            
            if progress_callback and duration > 0:
                # 实时读取 stderr 获取进度
                import threading
                
                def read_stderr():
                    for line in iter(process.stderr.readline, b''):
                        try:
                            line_str = line.decode('utf-8', errors='ignore').strip()
                            
                            # 解析时间进度
                            time_match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.\d{2}", line_str)
                            speed_match = re.search(r"speed=\s*([\d.]+)x", line_str)
                            
                            if time_match:
                                hours = int(time_match.group(1))
                                minutes = int(time_match.group(2))
                                seconds = int(time_match.group(3))
                                current_time = hours * 3600 + minutes * 60 + seconds
                                
                                progress = min(current_time / duration, 0.99) if duration > 0 else 0
                                
                                speed_str = f"{speed_match.group(1)}x" if speed_match else "N/A"
                                
                                if speed_match and float(speed_match.group(1)) > 0:
                                    remaining_seconds = (duration - current_time) / float(speed_match.group(1))
                                    remaining_time_str = f"{int(remaining_seconds // 60)}m {int(remaining_seconds % 60)}s"
                                else:
                                    remaining_time_str = "计算中..."
                                
                                progress_callback(progress, speed_str, remaining_time_str)
                        except Exception:
                            pass
                    process.stderr.close()
                
                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()
                
                # 等待进程结束
                process.wait()
                stderr_thread.join(timeout=1)
            else:
                # 没有回调时直接等待
                process.wait()
            
            # 检查返回码
            if process.returncode != 0:
                stderr_output = ""
                try:
                    if process.stderr:
                        stderr_output = process.stderr.read().decode('utf-8', errors='ignore')
                except Exception:
                    pass
                return False, f"FFmpeg 执行失败，退出码: {process.returncode}\n{stderr_output}"
            
            return True, "压缩成功"

        except ffmpeg.Error as e:
            return False, f"FFmpeg 错误: {_decode_ffmpeg_stderr(e.stderr)}"
        except Exception as e:
            return False, f"压缩失败: {e}"

    def detect_gpu_encoders(self, *, force_refresh: bool = False) -> dict:
        """检测可用的GPU编码器（带进程级缓存）。
        
        Returns:
            包含可用GPU编码器信息的字典
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return {"available": False, "encoders": []}

        if not force_refresh:
            with self._PROBE_CACHE_LOCK:
                cached = self._GPU_ENCODERS_CACHE.get(ffmpeg_path)
                if cached is not None:
                    return dict(cached)

        # 使用单飞互斥锁串行化首次探测，防止后台预热与用户首次点击同时拉起多组 NVENC/AMF/QSV 子进程争抢显卡驱动锁
        with self._GPU_DETECT_INFLIGHT_LOCK:
            if not force_refresh:
                with self._PROBE_CACHE_LOCK:
                    cached = self._GPU_ENCODERS_CACHE.get(ffmpeg_path)
                    if cached is not None:
                        return dict(cached)

            try:
                result = subprocess.run(
                    [ffmpeg_path, "-encoders"],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )

                if result.returncode != 0:
                    return {"available": False, "encoders": []}

                output = result.stdout
                listed_encoders = []

                if "h264_nvenc" in output:
                    listed_encoders.append("h264_nvenc")
                if "hevc_nvenc" in output:
                    listed_encoders.append("hevc_nvenc")
                if "h264_amf" in output:
                    listed_encoders.append("h264_amf")
                if "hevc_amf" in output:
                    listed_encoders.append("hevc_amf")
                if "av1_amf" in output:
                    listed_encoders.append("av1_amf")
                if "h264_qsv" in output:
                    listed_encoders.append("h264_qsv")
                if "hevc_qsv" in output:
                    listed_encoders.append("hevc_qsv")
                if "h264_videotoolbox" in output:
                    listed_encoders.append("h264_videotoolbox")
                if "hevc_videotoolbox" in output:
                    listed_encoders.append("hevc_videotoolbox")

                # 在 Windows / Linux 下结合已识别物理显卡厂商过滤无关编码器（避免无 Intel 核显或核显休眠时 QSV 试编码卡顿 10s+）
                candidate_encoders = list(listed_encoders)
                if platform.system() in ("Windows", "Linux") and candidate_encoders:
                    try:
                        from utils.platform_utils import get_gpu_devices
                        vendors = {str(g.get("vendor", "")).upper() for g in get_gpu_devices()}
                        if vendors and "UNKNOWN" not in vendors:
                            filtered = []
                            for enc in candidate_encoders:
                                if enc.endswith("_nvenc") and "NVIDIA" not in vendors:
                                    continue
                                if enc.endswith("_amf") and "AMD" not in vendors:
                                    continue
                                if enc.endswith("_qsv") and "INTEL" not in vendors:
                                    continue
                                filtered.append(enc)
                            if filtered:
                                candidate_encoders = filtered
                    except Exception:
                        pass

                available_encoders = [e for e in candidate_encoders if self.is_encoder_usable(e)]

                info = {
                    "available": len(available_encoders) > 0,
                    "encoders": available_encoders,
                    "preferred": available_encoders[0] if available_encoders else None,
                    "listed_encoders": listed_encoders,
                }
                with self._PROBE_CACHE_LOCK:
                    self._GPU_ENCODERS_CACHE[ffmpeg_path] = info
                return dict(info)
            except Exception:
                return {"available": False, "encoders": []}

    def is_encoder_usable(self, encoder: str) -> bool:
        """判断某个视频编码器是否“真正可用”。

        说明：
        - `ffmpeg -encoders` 只能说明“FFmpeg 编译时支持”，不代表当前环境能打开硬件编码器。
        - 这里使用一个极短的 lavfi 试编码来验证可用性。
        """
        if not encoder:
            return False

        # CPU 编码器默认认为可用（不在这里验证）
        hw_suffixes = ("_nvenc", "_amf", "_qsv", "_videotoolbox")
        if not any(encoder.endswith(s) for s in hw_suffixes):
            return True

        if encoder in self._encoder_usable_cache:
            return self._encoder_usable_cache[encoder]

        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            self._encoder_usable_cache[encoder] = False
            return False

        global_key = (ffmpeg_path, encoder)
        with self._PROBE_CACHE_LOCK:
            cached_usable = self._ENCODER_USABLE_GLOBAL_CACHE.get(global_key)
            if cached_usable is not None:
                self._encoder_usable_cache[encoder] = cached_usable
                return cached_usable

        # 1 帧试编码（黑色视频），输出到 null
        # 注意：NVENC 等硬件编码器有最小分辨率限制（通常 128x128 或更高）
        # 使用 256x256 来确保所有编码器都能通过验证
        cmd = [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=256x256:r=1",
            "-frames:v",
            "1",
            "-c:v",
            encoder,
            "-f",
            "null",
            "-",
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,  # 控制单编码器验证超时，避免休眠核显长时间阻塞
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            ok = result.returncode == 0
            if not ok:
                # 记录失败原因（使用 INFO 级别，让用户能看到）
                stderr = result.stderr.strip() if result.stderr else ""
                if stderr:
                    import logging
                    logging.getLogger(__name__).info(f"编码器 {encoder} 验证失败: {stderr[:150]}")
            self._encoder_usable_cache[encoder] = ok
            with self._PROBE_CACHE_LOCK:
                self._ENCODER_USABLE_GLOBAL_CACHE[global_key] = ok
            return ok
        except subprocess.TimeoutExpired:
            import logging
            logging.getLogger(__name__).warning(f"编码器 {encoder} 验证超时")
            self._encoder_usable_cache[encoder] = False
            return False
        except Exception as ex:
            import logging
            logging.getLogger(__name__).warning(f"编码器 {encoder} 验证异常: {ex}")
            self._encoder_usable_cache[encoder] = False
            return False

    def detect_hw_accels(self) -> list:
        """检测可用的硬件加速方法。
        
        Returns:
            硬件加速方法列表 (如 ['cuda', 'dxva2', 'qsv', 'd3d11va'])
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return []
            
        try:
            # 获取 FFmpeg 支持的硬件加速列表
            result = subprocess.run(
                [ffmpeg_path, '-hwaccels'],
                capture_output=True,
                encoding='utf-8',
                errors='replace',  # 防止编码错误
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            )
            
            if result.returncode != 0:
                return []
                
            # 解析输出
            output = result.stdout.lower()
            hwaccels = []
            
            for accel in ['cuda', 'dxva2', 'qsv', 'd3d11va', 'videotoolbox', 'vaapi']:
                if accel in output:
                    hwaccels.append(accel)
                    
            return hwaccels
            
        except Exception:
            return []

    
    def get_preferred_gpu_encoder(self) -> Optional[str]:
        """获取首选的GPU编码器。
        
        Returns:
            首选的GPU编码器名称，如果没有则返回None
        """
        # 检查GPU加速开关
        if self.config_service:
            gpu_enabled = self.config_service.get_config_value("gpu_acceleration", True)
            if not gpu_enabled:
                return None
        
        gpu_info = self.detect_gpu_encoders()
        if gpu_info.get("available"):
            preferred = gpu_info.get("preferred")
            if preferred:
                return preferred
            # 如果没有首选，按优先级选择
            encoders = gpu_info.get("encoders", [])
            # 优先选择NVIDIA，然后是AMD，最后是Intel
            for encoder in ["h264_nvenc", "hevc_nvenc", "h264_amf", "hevc_amf", "h264_qsv", "hevc_qsv"]:
                if encoder in encoders:
                    return encoder
        return None
    
    def get_install_info(self) -> dict:
        """获取FFmpeg安装信息。
        
        Returns:
            包含安装状态、路径等信息的字典
        """
        is_available, location = self.is_ffmpeg_available()
        
        info = {
            "available": is_available,
            "location": location,
            "local_exists": self.ffmpeg_exe.exists(),
            "local_path": str(self.ffmpeg_dir) if self.ffmpeg_exe.exists() else None,
        }
        
        # 获取版本信息
        if is_available:
            try:
                ffmpeg_cmd = self.get_ffmpeg_path()
                if ffmpeg_cmd:
                    result = subprocess.run(
                        [ffmpeg_cmd, "-version"],
                        capture_output=True,
                        encoding='utf-8',
                        errors='replace',
                        timeout=5,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    if result.returncode == 0:
                        # 提取版本号（第一行）
                        version_line = result.stdout.split('\n')[0]
                        info["version"] = version_line
            except Exception:
                pass
        
        return info

    def adjust_video_speed(
        self,
        input_path: Path,
        output_path: Path,
        speed: float,
        adjust_audio: bool = True,
        progress_callback: Optional[Callable[[float, str, str], None]] = None
    ) -> Tuple[bool, str]:
        """调整视频播放速度。
        
        Args:
            input_path: 输入视频路径
            output_path: 输出视频路径
            speed: 速度倍数（0.1-10.0），1.0为原速，2.0为2倍速，0.5为慢放
            adjust_audio: 是否同步调整音频速度
            progress_callback: 进度回调 (progress, speed, remaining_time)
        
        Returns:
            (是否成功, 消息)
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return False, "未找到 FFmpeg"
        
        ffprobe_path = self.get_ffprobe_path()
        if not ffprobe_path:
            return False, "未找到 FFprobe"
        
        try:
            # 检测视频是否有音频流
            probe = ffmpeg.probe(str(input_path), cmd=ffprobe_path)
            has_audio = any(s['codec_type'] == 'audio' for s in probe['streams'])
            
            # 获取视频时长
            duration = self.get_video_duration(input_path)
            
            # 构建输入流
            stream = ffmpeg.input(str(input_path))
            
            # 视频滤镜：调整播放速度
            # setpts 设置presentation timestamp
            # speed=2.0 -> setpts=0.5*PTS (快放)
            # speed=0.5 -> setpts=2.0*PTS (慢放)
            video_filter = f"setpts={1/speed}*PTS"
            
            # 音频滤镜：调整音频速度
            if adjust_audio:
                # atempo只支持0.5-2.0倍速，需要链式调用来实现更大范围
                audio_filters = []
                remaining_speed = speed
                
                # 将速度分解为多个atempo滤镜
                while remaining_speed > 2.0:
                    audio_filters.append("atempo=2.0")
                    remaining_speed /= 2.0
                
                while remaining_speed < 0.5:
                    audio_filters.append("atempo=0.5")
                    remaining_speed /= 0.5
                
                if remaining_speed != 1.0:
                    audio_filters.append(f"atempo={remaining_speed}")
                
                audio_filter = ",".join(audio_filters) if audio_filters else None
            else:
                audio_filter = None
            
            # 应用滤镜
            video_stream = stream.video.filter("setpts", f"{1/speed}*PTS")
            
            # 获取GPU加速编码器（如果可用）
            vcodec = 'libx264'
            preset = 'medium'
            gpu_encoder = self.get_preferred_gpu_encoder()
            if gpu_encoder:
                vcodec = gpu_encoder
                # 根据不同GPU编码器设置预设
                if gpu_encoder.startswith("h264_nvenc") or gpu_encoder.startswith("hevc_nvenc"):
                    preset = "p4"  # NVIDIA的平衡预设
                elif gpu_encoder.startswith("h264_amf") or gpu_encoder.startswith("hevc_amf"):
                    preset = "balanced"  # AMD的平衡预设
                elif gpu_encoder.startswith("h264_qsv") or gpu_encoder.startswith("hevc_qsv"):
                    preset = "medium"  # Intel QSV
            
            if adjust_audio and audio_filter and has_audio:
                audio_stream = stream.audio
                for filter_str in audio_filter.split(","):
                    # 解析 atempo=value
                    tempo_value = filter_str.split("=")[1]
                    audio_stream = audio_stream.filter("atempo", tempo_value)
                
                # 合并音视频流
                output_params = {
                    'vcodec': vcodec,
                    'acodec': 'aac',
                    'pix_fmt': 'yuv420p',
                }
                
                # 根据编码器类型设置质量参数
                if vcodec in ["libx264", "libx265"]:
                    output_params['crf'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    output_params['cq'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf"):
                    output_params['quality'] = preset
                    output_params['rc'] = 'vbr_peak'
                    output_params['qmin'] = 18
                    output_params['qmax'] = 28
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    output_params['global_quality'] = 23
                    output_params['preset'] = preset
                
                output_stream = ffmpeg.output(
                    video_stream,
                    audio_stream,
                    str(output_path),
                    **output_params
                )
            else:
                # 只调整视频，保留原音频或移除音频
                if adjust_audio and has_audio:
                    # 保留原音频（不调速）
                    output_params = {
                        'vcodec': vcodec,
                        'acodec': 'copy',
                        'pix_fmt': 'yuv420p',
                    }
                else:
                    # 无音频或不需要音频
                    output_params = {
                        'vcodec': vcodec,
                        'pix_fmt': 'yuv420p',
                    }
                    # 如果没有音频流，不添加任何音频参数（ffmpeg会自动处理）
                
                # 根据编码器类型设置质量参数
                if vcodec in ["libx264", "libx265"]:
                    output_params['crf'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    output_params['cq'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf"):
                    output_params['quality'] = preset
                    output_params['rc'] = 'vbr_peak'
                    output_params['qmin'] = 18
                    output_params['qmax'] = 28
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    output_params['global_quality'] = 23
                    output_params['preset'] = preset
                
                output_stream = ffmpeg.output(video_stream, str(output_path), **output_params)
            
            # 添加全局参数
            output_stream = output_stream.global_args('-stats', '-loglevel', 'info', '-progress', 'pipe:2')
            
            # 运行ffmpeg
            process = ffmpeg.run_async(
                output_stream,
                cmd=ffmpeg_path,
                pipe_stderr=True,
                pipe_stdout=True,
                overwrite_output=True
            )
            
            # 实时读取进度
            if progress_callback and duration > 0:
                import threading
                
                def read_stderr():
                    for line in iter(process.stderr.readline, b''):
                        try:
                            line_str = line.decode('utf-8', errors='ignore').strip()
                            
                            # 解析时间进度
                            time_match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.\d{2}", line_str)
                            speed_match = re.search(r"speed=\s*([\d.]+)x", line_str)
                            
                            if time_match:
                                hours = int(time_match.group(1))
                                minutes = int(time_match.group(2))
                                seconds = int(time_match.group(3))
                                current_time = hours * 3600 + minutes * 60 + seconds
                                
                                # 调整后的时长
                                adjusted_duration = duration / speed
                                progress = min(current_time / adjusted_duration, 0.99) if adjusted_duration > 0 else 0
                                
                                speed_str = f"{speed_match.group(1)}x" if speed_match else "N/A"
                                
                                if speed_match and float(speed_match.group(1)) > 0:
                                    remaining_seconds = (adjusted_duration - current_time) / float(speed_match.group(1))
                                    remaining_time_str = f"{int(remaining_seconds // 60)}m {int(remaining_seconds % 60)}s"
                                else:
                                    remaining_time_str = "计算中..."
                                
                                progress_callback(progress, speed_str, remaining_time_str)
                        except Exception:
                            pass
                    process.stderr.close()
                
                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()
                
                # 等待进程结束
                process.wait()
                stderr_thread.join(timeout=1)
            else:
                # 没有回调时直接等待
                process.wait()
            
            # 检查返回码
            if process.returncode != 0:
                stderr_output = ""
                try:
                    if process.stderr:
                        stderr_output = process.stderr.read().decode('utf-8', errors='ignore')
                except Exception:
                    pass
                return False, f"FFmpeg 执行失败，退出码: {process.returncode}\n{stderr_output}"
            
            return True, "速度调整成功"
        
        except ffmpeg.Error as e:
            return False, f"FFmpeg 错误: {_decode_ffmpeg_stderr(e.stderr)}"
        except Exception as e:
            return False, f"速度调整失败: {str(e)}"

    def adjust_audio_speed(
        self,
        input_path: Path,
        output_path: Path,
        speed: float,
        progress_callback: Optional[Callable[[float, str, str], None]] = None
    ) -> Tuple[bool, str]:
        """调整音频播放速度。
        
        Args:
            input_path: 输入音频路径
            output_path: 输出音频路径
            speed: 速度倍数（0.1-10.0），1.0为原速，2.0为2倍速
            progress_callback: 进度回调 (progress, speed, remaining_time)
        
        Returns:
            (是否成功, 消息)
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return False, "未找到 FFmpeg"
        
        try:
            # 获取音频时长
            ffprobe_path = self.get_ffprobe_path()
            if ffprobe_path:
                try:
                    probe = ffmpeg.probe(str(input_path), cmd=ffprobe_path)
                    duration = float(probe['format']['duration'])
                except Exception:
                    duration = 0.0
            else:
                duration = 0.0
            
            # 构建输入流
            stream = ffmpeg.input(str(input_path))
            
            # 音频滤镜：调整播放速度
            # atempo只支持0.5-2.0倍速，需要链式调用来实现更大范围
            audio_filters = []
            remaining_speed = speed
            
            # 将速度分解为多个atempo滤镜
            while remaining_speed > 2.0:
                audio_filters.append("atempo=2.0")
                remaining_speed /= 2.0
            
            while remaining_speed < 0.5:
                audio_filters.append("atempo=0.5")
                remaining_speed /= 0.5
            
            if remaining_speed != 1.0:
                audio_filters.append(f"atempo={remaining_speed}")
            
            # 应用音频滤镜
            audio_stream = stream.audio
            for filter_str in audio_filters:
                # 解析 atempo=value
                tempo_value = filter_str.split("=")[1]
                audio_stream = audio_stream.filter("atempo", tempo_value)
            
            # 输出参数
            output_params = {
                'acodec': 'libmp3lame',  # 使用MP3编码
                'b:a': '192k',  # 比特率
            }
            
            # 根据输出格式选择编码器
            output_ext = output_path.suffix.lower()
            if output_ext == '.aac' or output_ext == '.m4a':
                output_params['acodec'] = 'aac'
            elif output_ext == '.wav':
                output_params['acodec'] = 'pcm_s16le'
                output_params.pop('b:a', None)  # WAV不需要比特率
            elif output_ext == '.flac':
                output_params['acodec'] = 'flac'
                output_params.pop('b:a', None)  # FLAC是无损格式
            elif output_ext == '.ogg':
                output_params['acodec'] = 'libvorbis'
            
            output_stream = ffmpeg.output(audio_stream, str(output_path), **output_params)
            
            # 添加全局参数
            output_stream = output_stream.global_args('-stats', '-loglevel', 'info', '-progress', 'pipe:2')
            
            # 运行ffmpeg
            process = ffmpeg.run_async(
                output_stream,
                cmd=ffmpeg_path,
                pipe_stderr=True,
                pipe_stdout=True,
                overwrite_output=True
            )
            
            # 实时读取进度
            if progress_callback and duration > 0:
                import threading
                
                def read_stderr():
                    for line in iter(process.stderr.readline, b''):
                        try:
                            line_str = line.decode('utf-8', errors='ignore').strip()
                            
                            # 解析时间进度
                            time_match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.\d{2}", line_str)
                            speed_match = re.search(r"speed=\s*([\d.]+)x", line_str)
                            
                            if time_match:
                                hours = int(time_match.group(1))
                                minutes = int(time_match.group(2))
                                seconds = int(time_match.group(3))
                                current_time = hours * 3600 + minutes * 60 + seconds
                                
                                # 调整后的时长
                                adjusted_duration = duration / speed
                                progress = min(current_time / adjusted_duration, 0.99) if adjusted_duration > 0 else 0
                                
                                speed_str = f"{speed_match.group(1)}x" if speed_match else "N/A"
                                
                                if speed_match and float(speed_match.group(1)) > 0:
                                    remaining_seconds = (adjusted_duration - current_time) / float(speed_match.group(1))
                                    remaining_time_str = f"{int(remaining_seconds // 60)}m {int(remaining_seconds % 60)}s"
                                else:
                                    remaining_time_str = "计算中..."
                                
                                progress_callback(progress, speed_str, remaining_time_str)
                        except Exception:
                            pass
                    process.stderr.close()
                
                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()
                
                # 等待进程结束
                process.wait()
                stderr_thread.join(timeout=1)
            else:
                # 没有回调时直接等待
                process.wait()
            
            # 检查返回码
            if process.returncode != 0:
                stderr_output = ""
                try:
                    if process.stderr:
                        stderr_output = process.stderr.read().decode('utf-8', errors='ignore')
                except Exception:
                    pass
                return False, f"FFmpeg 执行失败，退出码: {process.returncode}\n{stderr_output}"
            
            return True, "速度调整成功"
        
        except ffmpeg.Error as e:
            return False, f"FFmpeg 错误: {_decode_ffmpeg_stderr(e.stderr)}"
        except Exception as e:
            return False, f"音频速度调整失败: {str(e)}"

    def repair_video(
        self,
        input_path: Path,
        output_path: Path,
        repair_mode: str = "auto",
        progress_callback: Optional[Callable[[float, str, str], None]] = None
    ) -> Tuple[bool, str]:
        """修复损坏的视频文件。
        
        Args:
            input_path: 输入视频路径
            output_path: 输出视频路径
            repair_mode: 修复模式 ("auto", "remux", "reencode", "aggressive")
            progress_callback: 进度回调 (progress, speed, remaining_time)
        
        Returns:
            (是否成功, 消息)
        """
        ffmpeg_path = self.get_ffmpeg_path()
        if not ffmpeg_path:
            return False, "未找到 FFmpeg"
        
        try:
            # 获取视频时长（可能失败）
            duration = 0.0
            try:
                duration = self.get_video_duration(input_path)
            except Exception:
                pass
            
            # 构建输入流
            input_args = [str(input_path)]
            
            # 根据修复模式设置不同的参数
            if repair_mode == "remux":
                # 仅重新封装，不重新编码（最快）
                stream = ffmpeg.input(str(input_path))
                output_params = {
                    'vcodec': 'copy',
                    'acodec': 'copy',
                }
                # 添加错误容忍参数
                stream = stream.output(str(output_path), **output_params)
                stream = stream.global_args(
                    '-err_detect', 'ignore_err',
                    '-fflags', '+genpts+igndts',
                    '-avoid_negative_ts', 'make_zero'
                )
            
            elif repair_mode == "reencode":
                # 重新编码（中等速度，可修复更多问题）
                stream = ffmpeg.input(str(input_path))
                
                # 检测GPU编码器
                vcodec = 'libx264'
                preset = 'medium'
                gpu_encoder = self.get_preferred_gpu_encoder()
                if gpu_encoder:
                    vcodec = gpu_encoder
                    if gpu_encoder.startswith("h264_nvenc") or gpu_encoder.startswith("hevc_nvenc"):
                        preset = "p4"
                    elif gpu_encoder.startswith("h264_amf") or gpu_encoder.startswith("hevc_amf"):
                        preset = "balanced"
                
                output_params = {
                    'vcodec': vcodec,
                    'acodec': 'aac',
                    'pix_fmt': 'yuv420p',
                }
                
                # 根据编码器设置质量参数
                if vcodec in ["libx264", "libx265"]:
                    output_params['crf'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    output_params['cq'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf"):
                    output_params['quality'] = preset
                    output_params['rc'] = 'vbr_peak'
                    output_params['qmin'] = 18
                    output_params['qmax'] = 28
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    output_params['global_quality'] = 23
                    output_params['preset'] = preset
                
                stream = stream.output(str(output_path), **output_params)
                stream = stream.global_args(
                    '-err_detect', 'ignore_err',
                    '-fflags', '+genpts',
                )
            
            elif repair_mode == "aggressive":
                # 激进模式，尝试恢复尽可能多的内容
                stream = ffmpeg.input(str(input_path))
                
                vcodec = 'libx264'
                preset = 'medium'
                gpu_encoder = self.get_preferred_gpu_encoder()
                if gpu_encoder:
                    vcodec = gpu_encoder
                    if gpu_encoder.startswith("h264_nvenc") or gpu_encoder.startswith("hevc_nvenc"):
                        preset = "p4"
                    elif gpu_encoder.startswith("h264_amf") or gpu_encoder.startswith("hevc_amf"):
                        preset = "balanced"
                
                output_params = {
                    'vcodec': vcodec,
                    'acodec': 'aac',
                    'pix_fmt': 'yuv420p',
                }
                
                if vcodec in ["libx264", "libx265"]:
                    output_params['crf'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_nvenc") or vcodec.startswith("hevc_nvenc"):
                    output_params['cq'] = 23
                    output_params['preset'] = preset
                elif vcodec.startswith("h264_amf") or vcodec.startswith("hevc_amf"):
                    output_params['quality'] = preset
                    output_params['rc'] = 'vbr_peak'
                    output_params['qmin'] = 18
                    output_params['qmax'] = 28
                elif vcodec.startswith("h264_qsv") or vcodec.startswith("hevc_qsv"):
                    output_params['global_quality'] = 23
                    output_params['preset'] = preset
                
                stream = stream.output(str(output_path), **output_params)
                stream = stream.global_args(
                    '-err_detect', 'ignore_err',
                    '-fflags', '+genpts+igndts+discardcorrupt',
                    '-avoid_negative_ts', 'make_zero',
                    '-max_muxing_queue_size', '9999',
                )
            
            else:  # auto
                # 自动模式：先尝试remux，如果失败则reencode
                # 这里我们使用remux策略
                stream = ffmpeg.input(str(input_path))
                output_params = {
                    'vcodec': 'copy',
                    'acodec': 'copy',
                }
                stream = stream.output(str(output_path), **output_params)
                stream = stream.global_args(
                    '-err_detect', 'ignore_err',
                    '-fflags', '+genpts+igndts',
                    '-avoid_negative_ts', 'make_zero'
                )
            
            # 添加进度输出参数
            stream = stream.global_args('-stats', '-loglevel', 'info', '-progress', 'pipe:2')
            
            # 运行ffmpeg
            process = ffmpeg.run_async(
                stream,
                cmd=ffmpeg_path,
                pipe_stderr=True,
                pipe_stdout=True,
                overwrite_output=True
            )
            
            # 实时读取进度
            if progress_callback and duration > 0:
                import threading
                
                def read_stderr():
                    for line in iter(process.stderr.readline, b''):
                        try:
                            line_str = line.decode('utf-8', errors='ignore').strip()
                            
                            # 解析时间进度
                            time_match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.\d{2}", line_str)
                            speed_match = re.search(r"speed=\s*([\d.]+)x", line_str)
                            
                            if time_match:
                                hours = int(time_match.group(1))
                                minutes = int(time_match.group(2))
                                seconds = int(time_match.group(3))
                                current_time = hours * 3600 + minutes * 60 + seconds
                                
                                progress = min(current_time / duration, 0.99) if duration > 0 else 0
                                
                                speed_str = f"{speed_match.group(1)}x" if speed_match else "N/A"
                                
                                if speed_match and float(speed_match.group(1)) > 0:
                                    remaining_seconds = (duration - current_time) / float(speed_match.group(1))
                                    remaining_time_str = f"{int(remaining_seconds // 60)}m {int(remaining_seconds % 60)}s"
                                else:
                                    remaining_time_str = "计算中..."
                                
                                progress_callback(progress, speed_str, remaining_time_str)
                        except Exception:
                            pass
                    process.stderr.close()
                
                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()
                
                # 等待进程结束
                process.wait()
                stderr_thread.join(timeout=1)
            else:
                # 没有回调时直接等待
                process.wait()
            
            # 检查返回码
            if process.returncode != 0:
                stderr_output = ""
                try:
                    if process.stderr:
                        stderr_output = process.stderr.read().decode('utf-8', errors='ignore')
                except Exception:
                    pass
                
                # 如果是auto模式且remux失败，可以提示用户尝试重新编码模式
                if repair_mode == "auto":
                    return False, f"自动修复失败。建议尝试'重新编码'或'激进修复'模式\n详情: {stderr_output[:200]}"
                
                return False, f"FFmpeg 执行失败，退出码: {process.returncode}\n{stderr_output[:200]}"
            
            return True, f"视频修复成功（模式: {repair_mode}）"
        
        except ffmpeg.Error as e:
            return False, f"FFmpeg 错误: {_decode_ffmpeg_stderr(e.stderr)[:200]}"
        except Exception as e:
            return False, f"视频修复失败: {str(e)}"

    def list_audio_devices(self) -> list:
        """获取系统可用的音频输入设备列表。
        
        Returns:
            音频设备列表，每项为 (设备ID, 显示名称)
        """
        from utils.logger import logger
        import re
        
        devices = []
        ffmpeg_path = self.get_ffmpeg_path()
        
        if not ffmpeg_path:
            logger.warning("FFmpeg 路径未找到，无法获取音频设备")
            return devices
        
        system = platform.system()
        
        try:
            if system == 'Windows':
                # Windows: 使用 dshow 列出设备
                result = subprocess.run(
                    [str(ffmpeg_path), '-list_devices', 'true', '-f', 'dshow', '-i', 'dummy'],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                output = result.stderr
                
                # 直接查找标记为 (audio) 的设备
                for line in output.split('\n'):
                    if '(audio)' in line and '"' in line and 'Alternative name' not in line:
                        match = re.search(r'"([^"]+)"', line)
                        if match:
                            device_name = match.group(1)
                            devices.append((device_name, device_name))
                            logger.debug(f"找到音频设备: {device_name}")
                
            elif system == 'Darwin':
                # macOS: 使用 avfoundation 列出设备
                result = subprocess.run(
                    [str(ffmpeg_path), '-f', 'avfoundation', '-list_devices', 'true', '-i', ''],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                )
                output = result.stderr
                
                in_audio_section = False
                for line in output.split('\n'):
                    if 'AVFoundation audio devices' in line:
                        in_audio_section = True
                        continue
                    if in_audio_section:
                        match = re.search(r'\[(\d+)\]\s+(.+)', line)
                        if match:
                            device_id = match.group(1)
                            device_name = match.group(2).strip()
                            devices.append((device_id, device_name))
                            
            else:
                # Linux: 使用 pactl 列出设备
                result = subprocess.run(
                    ['pactl', 'list', 'sources', 'short'],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                )
                if result.returncode == 0:
                    for line in result.stdout.split('\n'):
                        parts = line.split('\t')
                        if len(parts) >= 2:
                            device_id = parts[1]
                            devices.append((device_id, device_id))
                            
        except Exception as ex:
            logger.warning(f"获取音频设备列表失败: {ex}")
        
        logger.info(f"找到 {len(devices)} 个音频设备")
        return devices

    def list_video_devices(self) -> list:
        """获取系统可用的视频输入设备列表（摄像头等）。
        
        Returns:
            视频设备列表，每项为 (设备ID, 显示名称)
        """
        from utils.logger import logger
        import re
        
        devices = []
        ffmpeg_path = self.get_ffmpeg_path()
        
        if not ffmpeg_path:
            return devices
        
        system = platform.system()
        
        try:
            if system == 'Windows':
                result = subprocess.run(
                    [str(ffmpeg_path), '-list_devices', 'true', '-f', 'dshow', '-i', 'dummy'],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
                output = result.stderr
                
                for line in output.split('\n'):
                    if '(video)' in line and '"' in line and 'Alternative name' not in line:
                        match = re.search(r'"([^"]+)"', line)
                        if match:
                            device_name = match.group(1)
                            devices.append((device_name, device_name))
                
            elif system == 'Darwin':
                result = subprocess.run(
                    [str(ffmpeg_path), '-f', 'avfoundation', '-list_devices', 'true', '-i', ''],
                    capture_output=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                )
                output = result.stderr
                
                in_video_section = False
                for line in output.split('\n'):
                    if 'AVFoundation video devices' in line:
                        in_video_section = True
                        continue
                    if 'AVFoundation audio devices' in line:
                        in_video_section = False
                        continue
                    if in_video_section:
                        match = re.search(r'\[(\d+)\]\s+(.+)', line)
                        if match:
                            device_id = match.group(1)
                            device_name = match.group(2).strip()
                            devices.append((device_id, device_name))
                            
        except Exception as ex:
            logger.warning(f"获取视频设备列表失败: {ex}")
        
        return devices

