# -*- coding: utf-8 -*-
"""图片处理服务模块。

提供图片格式转换、压缩、尺寸调整等功能。
"""

import gc
import os
import platform
import subprocess
import sys
import threading
import zipfile
import shutil
from pathlib import Path
from typing import List, Optional, Tuple, Callable, TYPE_CHECKING

import cv2
import httpx
import numpy as np
from PIL import Image

from models import GifAdjustmentOptions
from utils import GifUtils, logger, create_onnx_session
from utils.file_utils import get_app_root, safe_extract_zip

if TYPE_CHECKING:
    from services import ConfigService


class ImageService:
    """图片处理服务类。
    
    提供图片处理相关功能，包括：
    - 格式转换
    - 图片压缩（Pillow、mozjpeg、pngquant）
    - 尺寸调整
    - 批量处理
    """
    
    # 图片压缩工具下载链接（支持多个备用地址）
    # 注意：勿把会返回 HTML 错误页的代理放在首位；下载后会校验文件魔数再解压。
    MOZJPEG_DOWNLOAD_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/mozjpeg-v4.0.3-win-x64.zip",
        "https://gh-proxy.org/https://github.com/mozilla/mozjpeg/releases/download/v4.0.3/mozjpeg-v4.0.3-win-x64.zip",
        "https://github.com/mozilla/mozjpeg/releases/download/v4.0.3/mozjpeg-v4.0.3-win-x64.zip",
    ]
    PNGQUANT_WINDOWS_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/pngquant-windows.zip",
        "https://pngquant.org/pngquant-windows.zip",
    ]
    PNGQUANT_MACOS_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/pngquant.tar.bz2",
        "https://pngquant.org/pngquant.tar.bz2",
    ]
    PNGQUANT_LINUX_URLS = [
        "https://openlist.wer.plus/d/share/MTools/Tools/pngquant-linux.tar.bz2",
        "https://pngquant.org/pngquant-linux.tar.bz2",
    ]
    
    def __init__(self, config_service=None) -> None:
        """初始化图片处理服务。
        
        Args:
            config_service: 配置服务实例（可选）
        """
        self.config_service = config_service

    @staticmethod
    def _file_starts_with(path: Path, magic: bytes) -> bool:
        try:
            with open(path, "rb") as f:
                return f.read(len(magic)) == magic
        except Exception:
            return False

    @classmethod
    def _is_valid_zip(cls, path: Path, min_size: int = 1024) -> bool:
        """校验下载结果是否为有效 zip（避免代理返回 HTML 仍被当成功）。"""
        if not path.exists() or path.stat().st_size < min_size:
            return False
        # ZIP local file header / empty archive
        return cls._file_starts_with(path, b"PK")

    @classmethod
    def _is_valid_bz2(cls, path: Path, min_size: int = 256) -> bool:
        if not path.exists() or path.stat().st_size < min_size:
            return False
        return cls._file_starts_with(path, b"BZh")
    
    @property
    def mozjpeg_path(self) -> Path:
        """获取mozjpeg工具路径（动态读取）。"""
        base_path = get_app_root()
        system = platform.system()
        
        # 使用数据目录存储工具
        if self.config_service:
            data_dir = self.config_service.get_data_dir()
            tools_dir = data_dir / "tools"
        else:
            # 回退到应用根目录
            tools_dir = base_path / "bin" / "windows" if system == "Windows" else base_path / "bin" / system.lower()
        
        if system == "Windows":
            new_path = tools_dir / "mozjpeg" / "shared" / "Release" / "cjpeg.exe"
            
            # 兼容性检查：如果旧路径存在工具而新路径没有，使用旧路径
            if not new_path.exists():
                old_path = base_path / "bin" / "windows" / "mozjpeg" / "shared" / "Release" / "cjpeg.exe"
                if old_path.exists():
                    return old_path
            
            return new_path
        elif system == "Darwin":
            return tools_dir / "mozjpeg" / "cjpeg"
        else:  # Linux
            return tools_dir / "mozjpeg" / "cjpeg"
    
    @property
    def pngquant_path(self) -> Path:
        """获取pngquant工具路径（动态读取）。"""
        base_path = get_app_root()
        system = platform.system()
        
        # 使用数据目录存储工具
        if self.config_service:
            data_dir = self.config_service.get_data_dir()
            tools_dir = data_dir / "tools"
        else:
            # 回退到应用根目录
            tools_dir = base_path / "bin" / "windows" if system == "Windows" else base_path / "bin" / system.lower()
        
        if system == "Windows":
            new_path = tools_dir / "pngquant" / "pngquant" / "pngquant.exe"
            
            # 兼容性检查：如果旧路径存在工具而新路径没有，使用旧路径
            if not new_path.exists():
                old_path = base_path / "bin" / "windows" / "pngquant" / "pngquant" / "pngquant.exe"
                if old_path.exists():
                    return old_path
            
            return new_path
        elif system == "Darwin":
            return tools_dir / "pngquant" / "pngquant"
        else:  # Linux
            return tools_dir / "pngquant" / "pngquant"
    
    def _is_tool_available(self, tool_name: str) -> bool:
        """检查压缩工具是否可用。
        
        Args:
            tool_name: 工具名称（'mozjpeg' 或 'pngquant'）
        
        Returns:
            是否可用
        """
        if tool_name == "mozjpeg":
            # macOS 和 Linux 下不支持 mozjpeg，直接返回 False
            if platform.system() in ["Darwin", "Linux"]:
                return False
            return self.mozjpeg_path.exists()
        elif tool_name == "pngquant":
            return self.pngquant_path.exists()
        return False
    
    def check_tools_installed(self) -> dict:
        """检查图片压缩工具是否已安装。
        
        Returns:
            包含工具安装状态的字典：
            - mozjpeg: bool - mozjpeg是否已安装
            - pngquant: bool - pngquant是否已安装
            - all_installed: bool - 所有工具是否都已安装
        """
        mozjpeg_available = self._is_tool_available("mozjpeg")
        pngquant_available = self._is_tool_available("pngquant")
        
        # macOS/Linux 不支持 mozjpeg，只需 pngquant 即视为全部就绪
        if platform.system() in ("Darwin", "Linux"):
            all_installed = pngquant_available
        else:
            all_installed = mozjpeg_available and pngquant_available
        
        return {
            "mozjpeg": mozjpeg_available,
            "pngquant": pngquant_available,
            "all_installed": all_installed,
        }
    
    def _get_temp_dir(self) -> Path:
        """获取临时目录。
        
        Returns:
            临时目录路径
        """
        if self.config_service:
            return self.config_service.get_temp_dir()
        
        # 回退到默认临时目录
        base_path = get_app_root()
        temp_dir = base_path / "storage" / "temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        return temp_dir
    
    def download_and_install_tools(
        self,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Tuple[bool, str]:
        """下载并安装图片压缩工具。
        
        Args:
            progress_callback: 进度回调函数，接收(进度0-1, 状态消息)
        
        Returns:
            (是否成功, 消息)
        """
        try:
            system = platform.system()
            
            # macOS 和 Linux 下跳过 mozjpeg，仅下载 pngquant
            if system in ["Darwin", "Linux"]:
                if progress_callback:
                    progress_callback(0.0, "开始下载 pngquant...")
                
                success, message = self._download_pngquant(progress_callback)
                if not success:
                    return False, f"pngquant 安装失败: {message}"
                
                if progress_callback:
                    progress_callback(1.0, "安装完成！")
                
                platform_name = "macOS" if system == "Darwin" else "Linux"
                return True, f"图片压缩工具安装成功！（{platform_name} 下使用 Pillow 处理 JPEG）"
            
            # Windows 下载 mozjpeg 和 pngquant
            # 下载并安装 mozjpeg
            if progress_callback:
                progress_callback(0.0, "开始下载 mozjpeg...")
            
            success, message = self._download_mozjpeg(progress_callback)
            if not success:
                return False, f"mozjpeg 安装失败: {message}"
            
            # 下载并安装 pngquant
            if progress_callback:
                progress_callback(0.5, "开始下载 pngquant...")
            
            success, message = self._download_pngquant(progress_callback)
            if not success:
                return False, f"pngquant 安装失败: {message}"
            
            if progress_callback:
                progress_callback(1.0, "安装完成！")
            
            return True, "图片压缩工具安装成功！"
        
        except Exception as e:
            return False, f"安装失败: {str(e)}"
    
    def _download_mozjpeg(
        self,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Tuple[bool, str]:
        """下载并安装 mozjpeg。
        
        Args:
            progress_callback: 进度回调函数
        
        Returns:
            (是否成功, 消息)
        """
        try:
            temp_dir = self._get_temp_dir()
            zip_path = temp_dir / "mozjpeg.zip"
            
            # 尝试多个下载地址
            last_error = None
            for url_index, download_url in enumerate(self.MOZJPEG_DOWNLOAD_URLS):
                try:
                    if progress_callback:
                        url_name = "主下载地址" if url_index == 0 else f"备用地址 {url_index}"
                        progress_callback(0.0, f"正在尝试从 {url_name} 下载 mozjpeg...")
                    
                    # 下载
                    with httpx.stream("GET", download_url, follow_redirects=True, timeout=60.0) as response:
                        response.raise_for_status()
                        
                        total_size = int(response.headers.get('content-length', 0))
                        downloaded = 0
                        
                        with open(zip_path, 'wb') as f:
                            for chunk in response.iter_bytes(chunk_size=8192):
                                if chunk:
                                    f.write(chunk)
                                    downloaded += len(chunk)
                                    
                                    if progress_callback and total_size > 0:
                                        progress = downloaded / total_size * 0.2  # mozjpeg下载占20%进度
                                        size_mb = downloaded / (1024 * 1024)
                                        total_mb = total_size / (1024 * 1024)
                                        progress_callback(
                                            progress,
                                            f"下载 mozjpeg: {size_mb:.1f}/{total_mb:.1f} MB"
                                        )

                    # 代理失效时常返回 HTML 页面且 HTTP 200，需校验后再继续
                    if not self._is_valid_zip(zip_path, min_size=100_000):
                        raise ValueError(
                            f"下载内容不是有效 zip（大小 {zip_path.stat().st_size if zip_path.exists() else 0} 字节）"
                        )
                    
                    # 下载成功，跳出循环
                    break
                
                except Exception as e:
                    last_error = str(e)
                    logger.warning(f"从地址 {url_index + 1} 下载 mozjpeg 失败: {e}")
                    if zip_path.exists():
                        try:
                            zip_path.unlink()
                        except Exception:
                            pass
                    
                    # 如果不是最后一个地址，继续尝试下一个
                    if url_index < len(self.MOZJPEG_DOWNLOAD_URLS) - 1:
                        continue
                    else:
                        # 所有地址都失败了
                        return False, f"所有下载地址均失败，最后错误: {last_error}"
            
            if progress_callback:
                progress_callback(0.2, "mozjpeg 下载完成，开始解压...")
            
            # 解压
            extract_dir = temp_dir / "mozjpeg_extracted"
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            extract_dir.mkdir(parents=True, exist_ok=True)
            
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                safe_extract_zip(zip_ref, extract_dir)
            
            if progress_callback:
                progress_callback(0.35, "mozjpeg 解压完成，正在安装...")
            
            # 获取解压后的目录
            system = platform.system()
            if system != "Windows":
                shutil.rmtree(extract_dir, ignore_errors=True)
                zip_path.unlink(missing_ok=True)
                return False, "当前系统不支持自动安装 mozjpeg Windows 预编译包"
            if system == "Windows":
                # 使用数据目录
                if self.config_service:
                    tools_dir = self.config_service.get_data_dir() / "tools"
                else:
                    tools_dir = get_app_root() / "bin" / "windows"
                mozjpeg_dest = tools_dir / "mozjpeg"
                
                # 创建目标目录
                mozjpeg_dest.mkdir(parents=True, exist_ok=True)
                
                # 复制文件（mozjpeg解压后直接是shared和static目录）
                for item in extract_dir.iterdir():
                    dest = mozjpeg_dest / item.name
                    if dest.exists():
                        if dest.is_dir():
                            shutil.rmtree(dest)
                        else:
                            dest.unlink()
                    
                    if item.is_dir():
                        shutil.copytree(item, dest)
                    else:
                        shutil.copy2(item, dest)
            
            if progress_callback:
                progress_callback(0.45, "mozjpeg 安装完成，清理临时文件...")
            
            # 清理
            try:
                zip_path.unlink()
                shutil.rmtree(extract_dir)
            except Exception:
                pass
            
            return True, "mozjpeg 安装成功"
        
        except Exception as e:
            return False, str(e)
    
    def _download_pngquant(
        self,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Tuple[bool, str]:
        """下载并安装 pngquant。
        
        Args:
            progress_callback: 进度回调函数
        
        Returns:
            (是否成功, 消息)
        """
        try:
            import tarfile
            
            temp_dir = self._get_temp_dir()
            system = platform.system()
            
            # 根据平台选择下载链接和文件格式
            if system == "Darwin":
                download_urls = self.PNGQUANT_MACOS_URLS
                archive_path = temp_dir / "pngquant.tar.bz2"
            elif system == "Linux":
                download_urls = self.PNGQUANT_LINUX_URLS
                archive_path = temp_dir / "pngquant.tar.bz2"
            else:  # Windows
                download_urls = self.PNGQUANT_WINDOWS_URLS
                archive_path = temp_dir / "pngquant.zip"
            
            # 尝试多个下载地址
            last_error = None
            for url_index, download_url in enumerate(download_urls):
                try:
                    if progress_callback:
                        url_name = "主下载地址" if url_index == 0 else f"备用地址 {url_index}"
                        progress_callback(0.0 if system != "Windows" else 0.5, f"正在尝试从 {url_name} 下载 pngquant...")
                    
                    # 下载
                    with httpx.stream("GET", download_url, follow_redirects=True, timeout=60.0) as response:
                        response.raise_for_status()
                        
                        total_size = int(response.headers.get('content-length', 0))
                        downloaded = 0
                        
                        with open(archive_path, 'wb') as f:
                            for chunk in response.iter_bytes(chunk_size=8192):
                                if chunk:
                                    f.write(chunk)
                                    downloaded += len(chunk)
                                    
                                    if progress_callback and total_size > 0:
                                        # Windows 下从 50% 开始，macOS/Linux 下从 0% 开始
                                        progress_start = 0.5 if system == "Windows" else 0.0
                                        progress = progress_start + (downloaded / total_size * 0.2)
                                        size_mb = downloaded / (1024 * 1024)
                                        total_mb = total_size / (1024 * 1024)
                                        progress_callback(
                                            progress,
                                            f"下载 pngquant: {size_mb:.1f}/{total_mb:.1f} MB"
                                        )

                    if system == "Windows":
                        if not self._is_valid_zip(archive_path, min_size=10_000):
                            raise ValueError(
                                f"下载内容不是有效 zip（大小 {archive_path.stat().st_size if archive_path.exists() else 0} 字节）"
                            )
                    else:
                        if not self._is_valid_bz2(archive_path):
                            raise ValueError(
                                f"下载内容不是有效 bz2（大小 {archive_path.stat().st_size if archive_path.exists() else 0} 字节）"
                            )
                    
                    # 下载成功，跳出循环
                    break
                
                except Exception as e:
                    last_error = str(e)
                    logger.warning(f"从地址 {url_index + 1} 下载 pngquant 失败: {e}")
                    if archive_path.exists():
                        try:
                            archive_path.unlink()
                        except Exception:
                            pass
                    
                    # 如果不是最后一个地址，继续尝试下一个
                    if url_index < len(download_urls) - 1:
                        continue
                    else:
                        # 所有地址都失败了
                        return False, f"所有下载地址均失败，最后错误: {last_error}"
            
            if progress_callback:
                progress_val = 0.7 if system == "Windows" else 0.2
                progress_callback(progress_val, "pngquant 下载完成，开始解压...")
            
            # 解压
            extract_dir = temp_dir / "pngquant_extracted"
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            extract_dir.mkdir(parents=True, exist_ok=True)
            
            # 根据平台使用不同的解压方法
            if system in ["Darwin", "Linux"]:
                # macOS/Linux: 解压 tar.bz2
                with tarfile.open(archive_path, 'r:bz2') as tar_ref:
                    tar_ref.extractall(extract_dir, filter="data")
            else:
                # Windows: 解压 zip
                with zipfile.ZipFile(archive_path, 'r') as zip_ref:
                    safe_extract_zip(zip_ref, extract_dir)
            
            if progress_callback:
                progress_val = 0.85 if system == "Windows" else 0.35
                progress_callback(progress_val, "pngquant 解压完成，正在安装...")
            
            # 使用数据目录
            if self.config_service:
                tools_dir = self.config_service.get_data_dir() / "tools"
            else:
                tools_dir = get_app_root() / "bin" / ("windows" if system == "Windows" else system.lower())
            
            pngquant_dest = tools_dir / "pngquant"
            pngquant_dest.mkdir(parents=True, exist_ok=True)
            
            if system in ["Darwin", "Linux"]:
                # macOS/Linux: tar.bz2 解压后通常会有一个目录结构
                # 查找 pngquant 可执行文件
                import os
                import stat
                
                pngquant_exe = None
                for root, dirs, files in os.walk(extract_dir):
                    for file in files:
                        if file == "pngquant":
                            file_path = Path(root) / file
                            # 检查是否可执行
                            if os.access(file_path, os.X_OK):
                                pngquant_exe = file_path
                                break
                    if pngquant_exe:
                        break
                
                if pngquant_exe:
                    # 复制可执行文件到目标目录
                    dest_file = pngquant_dest / "pngquant"
                    shutil.copy2(pngquant_exe, dest_file)
                    # 确保可执行权限
                    dest_file.chmod(dest_file.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                else:
                    # 如果找不到可执行文件，尝试编译（假设有 Makefile）
                    # 这里简化处理：直接复制所有内容
                    for item in extract_dir.iterdir():
                        dest = pngquant_dest / item.name
                        if item.is_dir():
                            if dest.exists():
                                shutil.rmtree(dest)
                            shutil.copytree(item, dest)
                        else:
                            shutil.copy2(item, dest)
            else:
                # Windows: pngquant解压后是一个pngquant文件夹
                pngquant_folder = extract_dir / "pngquant"
                if pngquant_folder.exists():
                    dest_folder = pngquant_dest / "pngquant"
                    if dest_folder.exists():
                        shutil.rmtree(dest_folder)
                    shutil.copytree(pngquant_folder, dest_folder)
                else:
                    # 如果直接是文件，复制所有内容
                    dest_folder = pngquant_dest / "pngquant"
                    dest_folder.mkdir(parents=True, exist_ok=True)
                    for item in extract_dir.iterdir():
                        dest = dest_folder / item.name
                        if item.is_dir():
                            if dest.exists():
                                shutil.rmtree(dest)
                            shutil.copytree(item, dest)
                        else:
                            shutil.copy2(item, dest)
            
            if progress_callback:
                progress_val = 0.95 if system == "Windows" else 0.95
                progress_callback(progress_val, "pngquant 安装完成，清理临时文件...")
            
            # 清理
            try:
                archive_path.unlink()
                shutil.rmtree(extract_dir)
            except Exception:
                pass
            
            return True, "pngquant 安装成功"
        
        except Exception as e:
            return False, str(e)
    
    def get_image_info(self, image_path: Path) -> dict:
        """获取图片信息。
        
        Args:
            image_path: 图片路径
        
        Returns:
            包含图片信息的字典，包括：
            - width: 宽度
            - height: 高度
            - format: 格式
            - mode: 颜色模式
            - file_size: 文件大小（字节）
            如果读取失败，返回包含 'error' 键的字典
        """
        try:
            with Image.open(image_path) as img:
                info = {
                    'width': img.width,
                    'height': img.height,
                    'format': img.format,
                    'mode': img.mode,
                    'file_size': image_path.stat().st_size,
                }
                return info
        except Exception as e:
            return {'error': str(e)}
    
    def convert_format(
        self,
        input_path: Path,
        output_path: Path,
        quality: int = 85
    ) -> bool:
        """转换图片格式。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            quality: 输出质量（1-100）
        
        Returns:
            是否成功
        """
        try:
            with Image.open(input_path) as img:
                ext = output_path.suffix.lower()
                save_kwargs = {}
                
                # 根据目标格式处理图片模式和参数
                fmt_map = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.jfif': 'JPEG', '.tif': 'TIFF', '.tiff': 'TIFF'}
                save_fmt = fmt_map.get(ext, ext.lstrip('.').upper()) if ext else None
                if save_fmt:
                    save_kwargs['format'] = save_fmt
                if ext in ['.jpg', '.jpeg', '.jfif']:
                    # JPEG/JFIF 不支持透明通道
                    if img.mode in ('RGBA', 'LA', 'PA', 'P'):
                        rgba = img.convert('RGBA')
                        background = Image.new('RGB', rgba.size, (255, 255, 255))
                        background.paste(rgba, mask=rgba.split()[-1])
                        img = background
                    elif img.mode != 'RGB':
                        img = img.convert('RGB')
                    save_kwargs.update({'quality': max(1, min(100, int(quality))), 'optimize': True, 'progressive': True})
                
                elif ext == '.png':
                    save_kwargs.update({'optimize': True, 'compress_level': 9})
                
                elif ext == '.webp':
                    save_kwargs.update({'quality': max(1, min(100, int(quality))), 'method': 6, 'optimize': True})
                
                elif ext == '.gif':
                    # GIF 需要调色板模式
                    if img.mode != 'P':
                        img = img.convert('P', palette=Image.Palette.ADAPTIVE, colors=256)
                    save_kwargs.update({'optimize': True, 'save_all': True})
                
                elif ext in ['.tiff', '.tif']:
                    save_kwargs.update({'compression': 'tiff_lzw', 'optimize': True})
                
                elif ext == '.bmp':
                    # BMP 通常不支持压缩
                    if img.mode not in ('RGB', 'L', '1', 'P'):
                        img = img.convert('RGB')
                
                elif ext == '.ico':
                    pass
                
                elif ext in ['.avif', '.heic', '.heif']:
                    save_kwargs.update({'quality': max(1, min(100, int(quality))), 'optimize': True})
                
                else:
                    save_kwargs.update({'quality': max(1, min(100, int(quality))), 'optimize': True})
                
                output_path.parent.mkdir(parents=True, exist_ok=True)
                img.save(output_path, **save_kwargs)
            
            return True
        except Exception as e:
            return False
    
    def compress_image(
        self,
        input_path: Path,
        output_path: Path,
        mode: str = 'balanced',
        quality: int = 85
    ) -> Tuple[bool, str]:
        """压缩图片。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            mode: 压缩模式 ('fast', 'balanced', 'max')
            quality: 质量参数（1-100）
        
        Returns:
            (是否成功, 消息)
        """
        ext = input_path.suffix.lower()
        quality = max(1, min(100, int(quality)))
        
        try:
            if mode == 'fast':
                # 快速压缩 - 使用 Pillow
                return self._compress_with_pillow(input_path, output_path, quality)
            
            elif mode == 'balanced':
                # 标准压缩 - 使用专业工具
                if ext in ['.jpg', '.jpeg', '.jfif']:
                    if self._is_tool_available('mozjpeg'):
                        return self._compress_with_mozjpeg(input_path, output_path, quality)
                    else:
                        return self._compress_with_pillow(input_path, output_path, quality)
                
                elif ext == '.png':
                    if self._is_tool_available('pngquant'):
                        return self._compress_with_pngquant(input_path, output_path, quality)
                    else:
                        return self._compress_with_pillow(input_path, output_path, quality)
                
                else:
                    return self._compress_with_pillow(input_path, output_path, quality)
            
            elif mode == 'max':
                # 极限压缩 - 两次压缩
                if ext in ['.jpg', '.jpeg', '.jfif'] and self._is_tool_available('mozjpeg'):
                    return self._compress_with_mozjpeg(input_path, output_path, max(1, quality - 5))
                elif ext == '.png' and self._is_tool_available('pngquant'):
                    return self._compress_with_pngquant(input_path, output_path, max(1, quality - 10))
                else:
                    return self._compress_with_pillow(input_path, output_path, max(1, quality - 10))
            
            else:
                return False, f"未知的压缩模式: {mode}"
        
        except Exception as e:
            return False, f"压缩失败: {e}"
    
    def _compress_with_pillow(
        self,
        input_path: Path,
        output_path: Path,
        quality: int
    ) -> Tuple[bool, str]:
        """使用 Pillow 压缩图片。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            quality: 质量参数
        
        Returns:
            (是否成功, 消息)
        """
        try:
            with Image.open(input_path) as img:
                ext = output_path.suffix.lower()
                save_kwargs = {}
                
                # 根据不同格式设置压缩参数
                if ext == '.png':
                    save_kwargs = {
                        'optimize': True,
                        'compress_level': 9
                    }
                elif ext in ['.jpg', '.jpeg', '.jfif']:
                    save_kwargs = {
                        'format': 'JPEG',
                        'quality': max(1, min(100, int(quality))),
                        'optimize': True,
                        'progressive': True
                    }
                    # JPEG/JFIF 不支持透明通道，需要转换
                    if img.mode in ('RGBA', 'LA', 'PA', 'P'):
                        rgba = img.convert('RGBA')
                        background = Image.new('RGB', rgba.size, (255, 255, 255))
                        background.paste(rgba, mask=rgba.split()[-1])
                        img = background
                    elif img.mode != 'RGB':
                        img = img.convert('RGB')
                elif ext == '.webp':
                    save_kwargs = {
                        'quality': max(1, min(100, int(quality))),
                        'method': 6,  # 最慢但最好的压缩
                        'optimize': True
                    }
                elif ext == '.gif':
                    # GIF 需要保持调色板模式
                    if img.mode != 'P':
                        img = img.convert('P', palette=Image.Palette.ADAPTIVE, colors=256)
                    save_kwargs = {
                        'optimize': True,
                        'save_all': True,  # 保存所有帧（动图）
                    }
                elif ext in ['.tiff', '.tif']:
                    save_kwargs = {
                        'format': 'TIFF',
                        'compression': 'tiff_lzw',  # 使用 LZW 压缩
                        'optimize': True
                    }
                elif ext == '.ico':
                    # ICO 格式通常用于小图标
                    save_kwargs = {}
                elif ext in ['.avif', '.heic', '.heif']:
                    # 现代格式，高效压缩
                    save_kwargs = {
                        'quality': max(1, min(100, int(quality))),
                        'optimize': True
                    }
                else:
                    # 默认设置
                    save_kwargs = {
                        'quality': max(1, min(100, int(quality))),
                        'optimize': True
                    }
                
                output_path.parent.mkdir(parents=True, exist_ok=True)
                original_size = input_path.stat().st_size
                img.save(output_path, **save_kwargs)
            
            # 计算压缩率
            compressed_size = output_path.stat().st_size
            ratio = (1 - compressed_size / (original_size or 1)) * 100
            
            return True, f"压缩成功 (Pillow): 减小 {ratio:.1f}%"
        
        except Exception as e:
            return False, f"Pillow 压缩失败: {e}"
    
    def _compress_with_mozjpeg(
        self,
        input_path: Path,
        output_path: Path,
        quality: int
    ) -> Tuple[bool, str]:
        """使用 mozjpeg 压缩 JPEG 图片。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            quality: 质量参数
        
        Returns:
            (是否成功, 消息)
        """
        try:
            quality = max(0, min(100, int(quality)))
            output_path.parent.mkdir(parents=True, exist_ok=True)
            original_size = input_path.stat().st_size
            # 构建命令
            cmd = [
                str(self.mozjpeg_path),
                '-quality', str(quality),
                '-optimize',
                '-progressive',
                '-outfile', str(output_path),
                str(input_path)
            ]
            
            # 执行压缩
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
            )
            
            if result.returncode != 0:
                return False, f"mozjpeg 执行失败: {result.stderr}"
            
            # 计算压缩率
            compressed_size = output_path.stat().st_size
            ratio = (1 - compressed_size / (original_size or 1)) * 100
            
            return True, f"压缩成功 (mozjpeg): 减小 {ratio:.1f}%"
        
        except Exception as e:
            return False, f"mozjpeg 压缩失败: {e}"
    
    def _compress_with_pngquant(
        self,
        input_path: Path,
        output_path: Path,
        quality: int
    ) -> Tuple[bool, str]:
        """使用 pngquant 压缩 PNG 图片。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            quality: 质量参数
        
        Returns:
            (是否成功, 消息)
        """
        try:
            # pngquant 的质量范围
            max_quality = max(0, min(100, int(quality)))
            min_quality = max(0, max_quality - 15)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            original_size = input_path.stat().st_size
            
            # 构建命令
            cmd = [
                str(self.pngquant_path),
                '--quality', f'{min_quality}-{max_quality}',
                '--speed', '3',  # 1=最慢最好, 11=最快
                '--force',
                '--output', str(output_path),
                str(input_path)
            ]
            
            # 执行压缩
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
            )
            
            # pngquant 在质量不满足时会返回 99（不会写出 output_path），回退 Pillow 兜底
            if result.returncode != 0 or not output_path.exists():
                return self._compress_with_pillow(input_path, output_path, max_quality)
            
            # 计算压缩率
            compressed_size = output_path.stat().st_size
            ratio = (1 - compressed_size / (original_size or 1)) * 100
            
            return True, f"压缩成功 (pngquant): 减小 {ratio:.1f}%"
        
        except Exception as e:
            return False, f"pngquant 压缩失败: {e}"
    
    def resize_image(
        self,
        input_path: Path,
        output_path: Path,
        width: Optional[int] = None,
        height: Optional[int] = None,
        keep_aspect: bool = True
    ) -> bool:
        """调整图片尺寸。
        
        Args:
            input_path: 输入图片路径
            output_path: 输出图片路径
            width: 目标宽度
            height: 目标高度
            keep_aspect: 是否保持宽高比
        
        Returns:
            是否成功
        """
        try:
            with Image.open(input_path) as img:
                original_width, original_height = img.size
                
                if keep_aspect:
                    # 保持宽高比
                    if width and not height:
                        height = int(original_height * width / original_width)
                    elif height and not width:
                        width = int(original_width * height / original_height)
                    elif width and height:
                        # 按照最小缩放比例
                        ratio = min(width / original_width, height / original_height)
                        width = int(original_width * ratio)
                        height = int(original_height * ratio)
                
                if not width or not height:
                    return False
                
                # 使用高质量重采样
                resized = img.resize((width, height), Image.Resampling.LANCZOS)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                ext = output_path.suffix.lower()
                fmt_map = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.jfif': 'JPEG', '.tif': 'TIFF', '.tiff': 'TIFF'}
                save_kwargs = {}
                if ext in fmt_map:
                    save_kwargs['format'] = fmt_map[ext]
                if ext in ('.jpg', '.jpeg', '.jfif'):
                    if resized.mode in ('RGBA', 'LA', 'PA', 'P'):
                        rgba = resized.convert('RGBA')
                        bg = Image.new('RGB', rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[-1])
                        resized = bg
                    elif resized.mode != 'RGB':
                        resized = resized.convert('RGB')
                    save_kwargs.update({'quality': 95, 'optimize': True})
                elif ext in ('.webp', '.avif', '.heic', '.heif'):
                    save_kwargs.update({'quality': 95, 'optimize': True})
                elif ext == '.png':
                    save_kwargs.update({'optimize': True})
                resized.save(output_path, **save_kwargs)
            
            return True
        except Exception as e:
            return False
    
    def adjust_gif(
        self,
        input_path: Path,
        output_path: Path,
        options: GifAdjustmentOptions
    ) -> Tuple[bool, str]:
        """根据配置调整 GIF 动画。

        Args:
            input_path: 源 GIF 文件路径
            output_path: 输出 GIF 文件路径
            options: 调整配置

        Returns:
            (是否成功, 描述信息)
        """
        if input_path.suffix.lower() != ".gif":
            return False, "仅支持 GIF 格式文件"

        frames, durations, original_loop = GifUtils.load_frames_with_metadata(input_path)
        if not frames:
            return False, "未能读取 GIF 帧数据"

        total_frames = len(frames)
        # 处理截取范围
        start_index = max(0, options.trim_start or 0)
        end_index = options.trim_end if options.trim_end is not None else total_frames - 1
        end_index = max(start_index, min(total_frames - 1, end_index))

        frames = frames[start_index:end_index + 1]
        durations = durations[start_index:end_index + 1]

        if not frames:
            return False, "截取范围无有效帧"

        # 按步长保留帧
        if options.drop_every_n > 1:
            frames, durations = self._drop_frames_with_step(frames, durations, options.drop_every_n)
            if not frames:
                return False, "跳帧设置导致无有效帧"

        # 反转帧顺序
        if options.reverse_order:
            frames.reverse()
            durations.reverse()

        # 调整播放速度
        speed_factor = options.speed_factor if options.speed_factor > 0 else 1.0
        if abs(speed_factor - 1.0) > 0.001:
            # 计算新的帧持续时间
            # 注意：GIF 格式的帧延迟最小单位是 10ms (1/100秒)
            # 但我们仍然允许更小的值，由 GIF 编码器处理取整
            durations = [max(2, int(round(duration / speed_factor))) for duration in durations]

        # 设定封面帧（首帧）
        if options.cover_frame_index is not None and frames:
            relative_index = options.cover_frame_index
            relative_index = max(0, min(len(frames) - 1, relative_index))
            if relative_index != 0:
                frames = frames[relative_index:] + frames[:relative_index]
                durations = durations[relative_index:] + durations[:relative_index]

        loop_value = options.loop if options.loop is not None else original_loop
        loop_value = max(0, loop_value)

        success = GifUtils.save_frames_to_gif(frames, durations, output_path, loop=loop_value)
        if not success:
            return False, "保存 GIF 失败"

        return True, f"GIF 调整完成，共 {len(frames)} 帧"

    @staticmethod
    def _drop_frames_with_step(
        frames: List[Image.Image],
        durations: List[int],
        step: int
    ) -> Tuple[List[Image.Image], List[int]]:
        """按照指定步长保留帧并累加持续时间。

        Args:
            frames: 原始帧列表
            durations: 原始持续时间列表
            step: 保留步长

        Returns:
            (新的帧列表, 新的持续时间列表)
        """
        if step <= 1:
            return frames, durations

        new_frames: List[Image.Image] = []
        new_durations: List[int] = []
        accumulated = 0

        for index, (frame, duration) in enumerate(zip(frames, durations)):
            accumulated += duration
            if index % step == 0:
                new_frames.append(frame)
                new_durations.append(accumulated)
                accumulated = 0

        if accumulated > 0 and new_durations:
            new_durations[-1] += accumulated

        return new_frames, new_durations

    def get_detailed_image_info(self, image_path: Path) -> dict:
        """获取详细的图片信息，包括EXIF、DPI、色彩统计等专业数据。
        
        Args:
            image_path: 图片路径
        
        Returns:
            包含详细图片信息的字典
        """
        try:
            from datetime import datetime
            import hashlib
            
            # 获取文件统计信息
            file_stat = image_path.stat()
            
            # 计算文件哈希值
            with open(image_path, 'rb') as f:
                file_data = f.read()
                md5_hash = hashlib.md5(file_data).hexdigest()
                sha256_hash = hashlib.sha256(file_data).hexdigest()
            
            # 检测实况图信息
            live_photo_info = self._detect_live_photo(image_path, file_data)
            
            with Image.open(image_path) as img:
                # 基本信息
                info = {
                    'filename': image_path.name,
                    'filepath': str(image_path.absolute()),
                    'format': img.format or '未知',
                    'format_description': img.format_description if hasattr(img, 'format_description') else '',
                    'mode': img.mode,
                    'width': img.width,
                    'height': img.height,
                    'size': img.size,
                    'file_size': file_stat.st_size,
                    'aspect_ratio': f"{img.width}:{img.height}",
                }
                
                # 计算更精确的宽高比
                from math import gcd
                ratio_gcd = gcd(img.width, img.height)
                info['aspect_ratio_simplified'] = f"{img.width // ratio_gcd}:{img.height // ratio_gcd}"
                
                # 像素统计
                info['total_pixels'] = img.width * img.height
                info['megapixels'] = round(img.width * img.height / 1_000_000, 2)
                
                # 位深度信息
                mode_bits = {
                    '1': 1, 'L': 8, 'P': 8, 'RGB': 24, 'RGBA': 32,
                    'CMYK': 32, 'YCbCr': 24, 'LAB': 24, 'HSV': 24,
                    'I': 32, 'F': 32, 'LA': 16, 'PA': 16,
                    'RGBX': 32, 'RGBa': 32, 'La': 16
                }
                info['bit_depth'] = mode_bits.get(img.mode, '未知')
                info['bytes_per_pixel'] = len(img.mode) if img.mode in ['RGB', 'RGBA', 'CMYK'] else 1
                
                # 文件哈希
                info['md5'] = md5_hash
                info['sha256'] = sha256_hash
                
                # 获取 DPI 信息
                dpi = img.info.get('dpi', None)
                if dpi:
                    info['dpi'] = f"{dpi[0]} × {dpi[1]}"
                    info['dpi_x'] = dpi[0]
                    info['dpi_y'] = dpi[1]
                else:
                    info['dpi'] = '未指定'
                    info['dpi_x'] = None
                    info['dpi_y'] = None
                
                # 颜色信息
                info['color_mode_description'] = self._get_mode_description(img.mode)
                
                # 获取调色板信息
                if img.mode == 'P':
                    palette = img.getpalette()
                    if palette:
                        info['palette_size'] = len(palette) // 3
                    else:
                        info['palette_size'] = 0
                
                # 透明度信息
                info['has_transparency'] = img.mode in ('RGBA', 'LA', 'PA', 'P')
                if img.mode == 'P' and 'transparency' in img.info:
                    info['has_transparency'] = True
                
                # 压缩和质量信息
                if img.format == 'JPEG':
                    # JPEG 质量估算
                    if 'quality' in img.info:
                        info['jpeg_quality'] = img.info['quality']
                    if 'progressive' in img.info:
                        info['progressive'] = img.info['progressive']
                    elif 'progression' in img.info:
                        info['progressive'] = img.info['progression']
                
                if img.format == 'PNG':
                    if 'interlace' in img.info:
                        info['interlaced'] = img.info['interlace'] == 1
                
                # ICC配置文件
                if 'icc_profile' in img.info:
                    info['has_icc_profile'] = True
                    info['icc_profile_size'] = len(img.info['icc_profile'])
                else:
                    info['has_icc_profile'] = False
                
                # 色彩统计（对于RGB图像）
                try:
                    if img.mode in ('RGB', 'RGBA', 'L'):
                        import numpy as np
                        img_array = np.array(img)
                        
                        if img.mode == 'L':
                            # 灰度图
                            info['average_brightness'] = round(float(np.mean(img_array)), 2)
                            info['std_deviation'] = round(float(np.std(img_array)), 2)
                        elif img.mode in ('RGB', 'RGBA'):
                            # RGB图像
                            rgb_array = img_array[:, :, :3] if img.mode == 'RGBA' else img_array
                            info['average_color'] = {
                                'R': int(np.mean(rgb_array[:, :, 0])),
                                'G': int(np.mean(rgb_array[:, :, 1])),
                                'B': int(np.mean(rgb_array[:, :, 2])),
                            }
                            info['average_brightness'] = round(float(np.mean(rgb_array)), 2)
                            info['std_deviation'] = round(float(np.std(rgb_array)), 2)
                except Exception:
                    pass
                
                # 动画信息（GIF）
                if hasattr(img, 'is_animated'):
                    info['is_animated'] = img.is_animated
                    if img.is_animated:
                        info['n_frames'] = getattr(img, 'n_frames', 1)
                else:
                    info['is_animated'] = False
                    info['n_frames'] = 1
                
                # 获取 EXIF 信息
                exif_data = {}
                gps_data = {}
                camera_data = {}
                
                try:
                    from PIL import ExifTags
                    exif = img._getexif()
                    if exif:
                        for tag_id, value in exif.items():
                            tag = ExifTags.TAGS.get(tag_id, tag_id)
                            # 转换特殊类型为字符串
                            if isinstance(value, bytes):
                                # 尝试多种编码方式解码字节数据
                                decoded_value = self._decode_exif_bytes(value)
                                value = decoded_value
                            exif_data[str(tag)] = value
                            
                            # 提取GPS信息
                            if tag == 'GPSInfo':
                                try:
                                    for gps_tag_id in value:
                                        gps_tag = ExifTags.GPSTAGS.get(gps_tag_id, gps_tag_id)
                                        gps_data[str(gps_tag)] = value[gps_tag_id]
                                    
                                    # 转换GPS坐标
                                    if 'GPSLatitude' in gps_data and 'GPSLongitude' in gps_data:
                                        lat = self._convert_gps_to_degrees(
                                            gps_data['GPSLatitude'],
                                            gps_data.get('GPSLatitudeRef', 'N')
                                        )
                                        lon = self._convert_gps_to_degrees(
                                            gps_data['GPSLongitude'],
                                            gps_data.get('GPSLongitudeRef', 'E')
                                        )
                                        info['gps_latitude'] = lat
                                        info['gps_longitude'] = lon
                                        info['gps_coordinates'] = f"{lat:.6f}, {lon:.6f}"
                                except Exception:
                                    pass
                            
                            # 提取主要拍摄参数
                            if tag == 'Make':
                                camera_data['制造商'] = value
                            elif tag == 'Model':
                                camera_data['型号'] = value
                            elif tag == 'LensModel':
                                camera_data['镜头'] = value
                            elif tag == 'DateTime':
                                camera_data['拍摄时间'] = value
                            elif tag == 'ExposureTime':
                                try:
                                    if isinstance(value, tuple) and len(value) == 2:
                                        camera_data['曝光时间'] = f"{value[0]}/{value[1]}s"
                                    else:
                                        camera_data['曝光时间'] = f"{value}s"
                                except Exception:
                                    camera_data['曝光时间'] = str(value)
                            elif tag == 'FNumber':
                                try:
                                    if isinstance(value, tuple) and len(value) == 2:
                                        camera_data['光圈'] = f"f/{value[0]/value[1]:.1f}"
                                    else:
                                        camera_data['光圈'] = f"f/{value:.1f}"
                                except Exception:
                                    camera_data['光圈'] = str(value)
                            elif tag == 'ISOSpeedRatings':
                                camera_data['ISO'] = value
                            elif tag == 'FocalLength':
                                try:
                                    if isinstance(value, tuple) and len(value) == 2:
                                        camera_data['焦距'] = f"{value[0]/value[1]:.1f}mm"
                                    else:
                                        camera_data['焦距'] = f"{value:.1f}mm"
                                except Exception:
                                    camera_data['焦距'] = str(value)
                except Exception:
                    pass
                
                info['exif'] = exif_data
                info['gps'] = gps_data
                info['camera'] = camera_data
                
                # 文件时间信息
                info['created_time'] = datetime.fromtimestamp(file_stat.st_ctime).strftime('%Y-%m-%d %H:%M:%S')
                info['modified_time'] = datetime.fromtimestamp(file_stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                
                # 其他元数据
                info['info'] = dict(img.info)
                
                # 添加实况图信息
                if live_photo_info:
                    info['live_photo'] = live_photo_info
                
                return info
        except Exception as e:
            return {'error': str(e)}
    
    def _decode_exif_bytes(self, data: bytes) -> str:
        """智能解码 EXIF 字节数据。
        
        尝试多种编码方式解码 EXIF 中的字节数据。
        
        Args:
            data: 字节数据
        
        Returns:
            解码后的字符串
        """
        if not data:
            return ''
        
        # 去除尾部的空字节
        data = data.rstrip(b'\x00')
        
        if not data:
            return ''
        
        # 尝试的编码列表（按优先级排序）
        encodings = [
            'utf-8',
            'ascii',
            'gbk',          # 中文 Windows 常用
            'gb2312',       # 简体中文
            'gb18030',      # 中文超集
            'big5',         # 繁体中文
            'shift_jis',    # 日文
            'euc-kr',       # 韩文
            'iso-8859-1',   # 西欧语言
            'cp1252',       # Windows 西欧
        ]
        
        # 尝试每种编码
        for encoding in encodings:
            try:
                decoded = data.decode(encoding)
                # 检查解码后的字符串是否包含有效字符
                # 过滤掉只包含控制字符的结果
                if decoded and any(c.isprintable() or c.isspace() for c in decoded):
                    # 清理字符串：移除首尾空白和不可打印字符
                    cleaned = ''.join(c for c in decoded if c.isprintable() or c.isspace())
                    cleaned = cleaned.strip()
                    if cleaned:
                        return cleaned
            except (UnicodeDecodeError, LookupError):
                continue
        
        # 如果所有编码都失败，返回可打印的 ASCII 字符
        # 或者返回十六进制表示
        try:
            # 尝试只提取 ASCII 可打印字符
            ascii_chars = ''.join(chr(b) for b in data if 32 <= b < 127)
            if ascii_chars:
                return ascii_chars.strip()
        except Exception:
            pass
        
        # 最后的选择：返回十六进制表示
        return f"<binary: {data[:20].hex()}...>" if len(data) > 20 else f"<binary: {data.hex()}>"
    
    def _get_mode_description(self, mode: str) -> str:
        """获取颜色模式描述。
        
        Args:
            mode: PIL 颜色模式
        
        Returns:
            模式描述
        """
        mode_descriptions = {
            '1': '1位像素，黑白',
            'L': '8位像素，灰度',
            'P': '8位像素，使用调色板',
            'RGB': '3×8位像素，真彩色',
            'RGBA': '4×8位像素，带透明通道的真彩色',
            'CMYK': '4×8位像素，印刷色彩分色',
            'YCbCr': '3×8位像素，彩色视频格式',
            'LAB': 'L*a*b 色彩空间',
            'HSV': 'HSV 色彩空间',
            'I': '32位整型像素',
            'F': '32位浮点型像素',
            'LA': '灰度 + Alpha',
            'PA': '调色板 + Alpha',
            'RGBX': 'RGB + 填充',
            'RGBa': 'RGB + Alpha (预乘)',
            'La': '灰度 + Alpha (预乘)',
        }
        return mode_descriptions.get(mode, f'未知模式 ({mode})')
    
    def _convert_gps_to_degrees(self, value: tuple, ref: str) -> float:
        """将GPS坐标从度分秒格式转换为十进制度数。
        
        Args:
            value: GPS坐标元组 (度, 分, 秒)
            ref: 方向参考 ('N', 'S', 'E', 'W')
        
        Returns:
            十进制度数
        """
        try:
            degrees = float(value[0])
            minutes = float(value[1]) if len(value) > 1 else 0
            seconds = float(value[2]) if len(value) > 2 else 0
            
            decimal = degrees + (minutes / 60.0) + (seconds / 3600.0)
            
            if ref in ['S', 'W']:
                decimal = -decimal
            
            return decimal
        except Exception:
            return 0.0
    
    def _detect_live_photo(self, image_path: Path, file_data: bytes) -> Optional[dict]:
        """检测是否为实况图（Live Photo / Motion Photo）。
        
        Args:
            image_path: 图片路径
            file_data: 图片文件数据
        
        Returns:
            实况图信息字典，如果不是实况图则返回None
        """
        live_info = {}
        
        # 检测 Android Motion Photo (Google Pixel 等)
        android_motion = self._detect_android_motion_photo(image_path, file_data)
        if android_motion:
            live_info.update(android_motion)
        
        # 检测 iPhone Live Photo
        iphone_live = self._detect_iphone_live_photo(image_path, file_data)
        if iphone_live:
            live_info.update(iphone_live)
        
        # 检测 Samsung Motion Photo
        samsung_motion = self._detect_samsung_motion_photo(file_data)
        if samsung_motion:
            live_info.update(samsung_motion)
        
        return live_info if live_info else None
    
    def _detect_android_motion_photo(self, image_path: Path, file_data: bytes) -> Optional[dict]:
        """检测 Android Motion Photo（Google Pixel 等设备）。
        
        Args:
            image_path: 图片路径
            file_data: 图片文件数据
        
        Returns:
            Motion Photo 信息字典，如果不是则返回None
        """
        try:
            import re
            
            # 方法1: 直接在文件数据中搜索 XMP 元数据
            # JPEG 文件中 XMP 数据通常在 APP1 段中
            xmp_data = None
            
            # 搜索 XMP 包标记
            xmp_start_marker = b'<x:xmpmeta'
            xmp_end_marker = b'</x:xmpmeta>'
            
            if xmp_start_marker in file_data:
                xmp_start_pos = file_data.find(xmp_start_marker)
                xmp_end_pos = file_data.find(xmp_end_marker, xmp_start_pos)
                
                if xmp_end_pos > xmp_start_pos:
                    xmp_data = file_data[xmp_start_pos:xmp_end_pos + len(xmp_end_marker)].decode('utf-8', errors='ignore')
            
            # 方法2: 使用 Pillow 读取 XMP（作为备选）
            if not xmp_data:
                try:
                    with Image.open(image_path) as img:
                        if hasattr(img, 'info') and 'XML:com.adobe.xmp' in img.info:
                            xmp_data_raw = img.info['XML:com.adobe.xmp']
                            if isinstance(xmp_data_raw, bytes):
                                xmp_data = xmp_data_raw.decode('utf-8', errors='ignore')
                            else:
                                xmp_data = xmp_data_raw
                except Exception:
                    pass
            
            # 如果找到 XMP 数据，检查是否包含 MotionPhoto 标记
            if xmp_data and ('MotionPhoto' in xmp_data or 'MicroVideo' in xmp_data or 'GCamera' in xmp_data):
                info = {
                    'type': 'Android Motion Photo',
                    'is_live_photo': True,
                    'platform': 'Android (Google)',
                }
                
                # 查找 MicroVideo 偏移量
                micro_video_match = re.search(r'GCamera:MicroVideoOffset="(\d+)"', xmp_data)
                if micro_video_match:
                    offset = int(micro_video_match.group(1))
                    info['video_offset'] = offset
                    info['video_size'] = offset
                
                # 查找 MicroVideo 版本
                version_match = re.search(r'GCamera:MicroVideoVersion="(\d+)"', xmp_data)
                if version_match:
                    info['micro_video_version'] = version_match.group(1)
                
                # 查找 MotionPhoto 版本
                motion_version_match = re.search(r'GCamera:MotionPhotoVersion="(\d+)"', xmp_data)
                if motion_version_match:
                    info['motion_photo_version'] = motion_version_match.group(1)
                
                # 查找 MotionPhotoPresentationTimestampUs (用于同步)
                timestamp_match = re.search(r'GCamera:MotionPhotoPresentationTimestampUs="(\d+)"', xmp_data)
                if timestamp_match:
                    info['presentation_timestamp'] = timestamp_match.group(1)
                
                # 尝试检测嵌入的视频
                if 'video_offset' in info:
                    video_start = len(file_data) - info['video_offset']
                    if video_start > 0 and video_start < len(file_data):
                        video_data = file_data[video_start:]
                        # 检查是否是 MP4 视频
                        if (len(video_data) >= 8 and 
                            (video_data[:4] == b'\x00\x00\x00\x18' or 
                             video_data[:4] == b'\x00\x00\x00\x1c' or
                             video_data[4:8] == b'ftyp')):
                            info['has_embedded_video'] = True
                            info['embedded_video_format'] = 'MP4'
                else:
                    # 即使没有偏移量，也尝试搜索嵌入的视频
                    # 搜索 MP4 文件头
                    mp4_signature = b'ftyp'
                    last_ftyp_pos = file_data.rfind(mp4_signature)
                    
                    if last_ftyp_pos > 0 and last_ftyp_pos > len(file_data) * 0.5:  # 在文件后半部分
                        # 回退到大小字段（ftyp 前面4字节）
                        video_start = last_ftyp_pos - 4
                        if video_start > 0:
                            info['video_offset'] = len(file_data) - video_start
                            info['video_size'] = len(file_data) - video_start
                            info['has_embedded_video'] = True
                            info['embedded_video_format'] = 'MP4'
                            info['detection_method'] = 'File signature search'
                
                return info
            
            # 方法3: 检查 EXIF 中的 MakerNote
            try:
                with Image.open(image_path) as img:
                    from PIL import ExifTags
                    exif = img._getexif()
                    if exif:
                        for tag_id, value in exif.items():
                            tag = ExifTags.TAGS.get(tag_id, tag_id)
                            if tag == 'MakerNote' and isinstance(value, bytes):
                                value_str = value.decode('utf-8', errors='ignore')
                                if 'MotionPhoto' in value_str or 'MicroVideo' in value_str:
                                    return {
                                        'type': 'Android Motion Photo',
                                        'is_live_photo': True,
                                        'platform': 'Android',
                                        'detection_method': 'EXIF MakerNote'
                                    }
            except Exception:
                pass
            
            return None
        except Exception as e:
            return None
    
    def _detect_iphone_live_photo(self, image_path: Path, file_data: bytes) -> Optional[dict]:
        """检测 iPhone Live Photo。
        
        Args:
            image_path: 图片路径
            file_data: 图片文件数据
        
        Returns:
            Live Photo 信息字典，如果不是则返回None
        """
        try:
            with Image.open(image_path) as img:
                # 检查 HEIC/HEIF 格式（iPhone 常用）
                is_heic = img.format in ('HEIF', 'HEIC')
                
                # 检查是否有 Apple MakerNote
                try:
                    from PIL import ExifTags
                    exif = img._getexif()
                    if exif:
                        for tag_id, value in exif.items():
                            tag = ExifTags.TAGS.get(tag_id, tag_id)
                            
                            # 检查 MakerNote 中的 Apple 标记
                            if tag == 'MakerNote' and isinstance(value, bytes):
                                # Apple 的 MakerNote 包含特定标识
                                if b'Apple iOS' in value or b'Apple' in value[:20]:
                                    # 检查是否有 Live Photo 标识
                                    # Apple 在 MakerNote 中使用特定的标记
                                    info = {
                                        'type': 'iPhone Live Photo',
                                        'is_live_photo': True,
                                        'platform': 'iOS (iPhone/iPad)',
                                    }
                                    
                                    if is_heic:
                                        info['format'] = 'HEIC'
                                    else:
                                        info['format'] = 'JPEG'
                                    
                                    # Live Photo 通常有对应的 MOV 文件
                                    # 检查同目录下是否有对应的视频文件
                                    video_extensions = ['.MOV', '.mov', '.MP4', '.mp4']
                                    base_name = image_path.stem
                                    
                                    for ext in video_extensions:
                                        video_path = image_path.parent / (base_name + ext)
                                        if video_path.exists():
                                            info['has_companion_video'] = True
                                            info['companion_video_path'] = str(video_path)
                                            info['companion_video_size'] = video_path.stat().st_size
                                            break
                                    else:
                                        info['has_companion_video'] = False
                                    
                                    return info
                            
                            # 检查 QuickTime 相关标签（Live Photo 的标识）
                            if tag == 'Software' and isinstance(value, str):
                                if 'iOS' in value or 'iPhone' in value:
                                    # 可能是 iPhone 拍摄的照片，检查其他标记
                                    pass
                except Exception:
                    pass
                
                # 检查文件元数据中的 QuickTime 标识
                # HEIC 文件内部包含 QuickTime 容器，Live Photo 会有特殊标记
                if is_heic:
                    # 搜索文件中的 Live Photo 标识符
                    # Apple 使用 "com.apple.quicktime.content.identifier" 作为 Live Photo 标识
                    if b'com.apple.quicktime' in file_data or b'LivePhoto' in file_data:
                        info = {
                            'type': 'iPhone Live Photo (Possible)',
                            'is_live_photo': True,
                            'platform': 'iOS (iPhone/iPad)',
                            'format': 'HEIC',
                            'detection_method': 'File metadata'
                        }
                        
                        # 检查对应的视频文件
                        video_extensions = ['.MOV', '.mov']
                        base_name = image_path.stem
                        
                        for ext in video_extensions:
                            video_path = image_path.parent / (base_name + ext)
                            if video_path.exists():
                                info['has_companion_video'] = True
                                info['companion_video_path'] = str(video_path)
                                info['companion_video_size'] = video_path.stat().st_size
                                break
                        else:
                            info['has_companion_video'] = False
                        
                        return info
            
            return None
        except Exception as e:
            return None
    
    def _detect_samsung_motion_photo(self, file_data: bytes) -> Optional[dict]:
        """检测 Samsung Motion Photo。
        
        Args:
            file_data: 图片文件数据
        
        Returns:
            Motion Photo 信息字典，如果不是则返回None
        """
        try:
            # Samsung Motion Photo 在 JPG 文件末尾嵌入视频
            # 通过搜索特定的标记来检测
            
            # Samsung 使用 SEFT (Samsung Embedded File Tags)
            if b'MotionPhoto_Data' in file_data or b'SEFT' in file_data:
                info = {
                    'type': 'Samsung Motion Photo',
                    'is_live_photo': True,
                    'platform': 'Android (Samsung)',
                }
                
                # 尝试查找视频部分
                # Samsung 通常在文件末尾嵌入 MP4
                # 搜索 MP4 文件头
                mp4_signature = b'\x00\x00\x00\x1cftyp'
                if mp4_signature in file_data:
                    video_start = file_data.rfind(mp4_signature)
                    if video_start > 0:
                        info['has_embedded_video'] = True
                        info['embedded_video_format'] = 'MP4'
                        info['video_offset'] = len(file_data) - video_start
                        info['video_size'] = len(file_data) - video_start
                else:
                    # 尝试其他 MP4 签名
                    mp4_signatures = [b'ftypisom', b'ftypmp42', b'ftypMSNV']
                    for sig in mp4_signatures:
                        if sig in file_data:
                            video_start = file_data.rfind(sig) - 4  # 减去前4字节的大小字段
                            if video_start > 0:
                                info['has_embedded_video'] = True
                                info['embedded_video_format'] = 'MP4'
                                info['video_offset'] = len(file_data) - video_start
                                info['video_size'] = len(file_data) - video_start
                                break
                
                return info
            
            return None
        except Exception as e:
            return None
    
    def debug_live_photo_detection(self, image_path: Path) -> dict:
        """调试实况图检测（用于开发和测试）。
        
        Args:
            image_path: 图片路径
        
        Returns:
            包含调试信息的字典
        """
        debug_info = {
            'file_size': 0,
            'has_xmp_marker': False,
            'has_ftyp_marker': False,
            'xmp_content': '',
            'ftyp_positions': [],
            'file_end_preview': '',
        }
        
        try:
            with open(image_path, 'rb') as f:
                file_data = f.read()
            
            debug_info['file_size'] = len(file_data)
            
            # 检查 XMP 标记
            if b'<x:xmpmeta' in file_data:
                debug_info['has_xmp_marker'] = True
                xmp_start = file_data.find(b'<x:xmpmeta')
                xmp_end = file_data.find(b'</x:xmpmeta>', xmp_start)
                if xmp_end > xmp_start:
                    xmp_content = file_data[xmp_start:xmp_end + 12].decode('utf-8', errors='ignore')
                    debug_info['xmp_content'] = xmp_content[:1000]  # 前1000字符
            
            # 检查 ftyp 标记（MP4 视频）
            if b'ftyp' in file_data:
                debug_info['has_ftyp_marker'] = True
                # 查找所有 ftyp 位置
                pos = 0
                while True:
                    pos = file_data.find(b'ftyp', pos)
                    if pos == -1:
                        break
                    debug_info['ftyp_positions'].append(pos)
                    pos += 4
            
            # 文件末尾预览（最后1KB）
            if len(file_data) > 1024:
                end_preview = file_data[-1024:]
                # 检查是否包含视频标记
                if b'ftyp' in end_preview or b'mdat' in end_preview or b'moov' in end_preview:
                    debug_info['file_end_preview'] = f"末尾包含可能的视频数据标记"
            
            # 检查其他 Motion Photo 标记
            debug_info['has_motion_photo_marker'] = b'MotionPhoto' in file_data
            debug_info['has_micro_video_marker'] = b'MicroVideo' in file_data
            debug_info['has_gcamera_marker'] = b'GCamera' in file_data
            
        except Exception as e:
            debug_info['error'] = str(e)
        
        return debug_info
    
    def extract_live_photo_video(self, image_path: Path, output_path: Path) -> Tuple[bool, str]:
        """从实况图中提取嵌入的视频。
        
        Args:
            image_path: 实况图路径
            output_path: 输出视频路径
        
        Returns:
            (是否成功, 消息)
        """
        try:
            from utils import format_file_size
            
            # 首先检测是否是实况图
            with open(image_path, 'rb') as f:
                file_data = f.read()
            
            live_info = self._detect_live_photo(image_path, file_data)
            if not live_info:
                return False, "这不是实况图"
            
            # iPhone Live Photo - 复制配套视频文件
            if live_info.get('has_companion_video') and live_info.get('companion_video_path'):
                import shutil
                companion_path = Path(live_info['companion_video_path'])
                if companion_path.exists():
                    shutil.copy2(companion_path, output_path)
                    return True, f"成功导出配套视频 ({format_file_size(output_path.stat().st_size)})"
                else:
                    return False, "配套视频文件不存在"
            
            # Android/Samsung Motion Photo - 提取嵌入视频
            if live_info.get('has_embedded_video') and 'video_offset' in live_info:
                video_offset = live_info['video_offset']
                video_start = len(file_data) - video_offset
                
                if video_start < 0 or video_start >= len(file_data):
                    return False, "视频偏移量无效"
                
                video_data = file_data[video_start:]
                
                # 验证视频数据
                # MP4 通常以 ftyp 开始
                if not (video_data[:4] == b'\x00\x00\x00\x18' or 
                        video_data[:4] == b'\x00\x00\x00\x1c' or
                        b'ftyp' in video_data[:20]):
                    # 尝试查找正确的视频开始位置
                    mp4_signatures = [b'\x00\x00\x00\x1cftyp', b'ftyp']
                    found = False
                    for sig in mp4_signatures:
                        if sig in video_data:
                            sig_pos = video_data.find(sig)
                            if sig == b'ftyp':
                                sig_pos -= 4  # 回退到大小字段
                            video_data = video_data[sig_pos:]
                            found = True
                            break
                    
                    if not found:
                        return False, "无法找到有效的视频数据"
                
                # 写入视频文件
                with open(output_path, 'wb') as f:
                    f.write(video_data)
                
                return True, f"成功提取嵌入视频 ({format_file_size(len(video_data))})"
            
            return False, "此实况图不包含可提取的视频"
        
        except Exception as e:
            return False, f"提取视频失败: {e}"
    
    def create_motion_photo(
        self, 
        cover_image_path: Path, 
        video_data: bytes, 
        output_path: Path,
        photo_type: str = "Google Motion Photo"
    ) -> Tuple[bool, str]:
        """创建 Motion Photo（实况图）。
        
        支持 Google Motion Photo 和 Samsung Motion Photo 格式。
        
        Args:
            cover_image_path: 封面图片路径（JPEG）
            video_data: 视频数据（MP4格式）
            output_path: 输出实况图路径
            photo_type: 实况图类型 ("Google Motion Photo" 或 "Samsung Motion Photo")
        
        Returns:
            (是否成功, 消息)
        """
        try:
            from PIL import Image
            from PIL.ExifTags import TAGS
            import io
            
            # 读取封面图片
            with Image.open(cover_image_path) as img:
                # 确保是 RGB 模式
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                
                # 保存原始 EXIF 数据
                exif_data = img.info.get('exif', b'')
                
                # 创建临时 JPEG
                jpeg_buffer = io.BytesIO()
                
                # 保存为 JPEG（不包含视频）
                save_kwargs = {'format': 'JPEG', 'quality': 95}
                if exif_data:
                    save_kwargs['exif'] = exif_data
                
                img.save(jpeg_buffer, **save_kwargs)
                jpeg_data = jpeg_buffer.getvalue()
            
            # 验证视频数据是 MP4 格式
            if not (b'ftyp' in video_data[:32] or 
                    video_data[:4] in [b'\x00\x00\x00\x18', b'\x00\x00\x00\x1c']):
                return False, "视频数据不是有效的 MP4 格式"
            
            # 计算视频偏移量
            video_offset = len(video_data)
            
            # 构建 XMP 元数据
            xmp_metadata = self._build_motion_photo_xmp(video_offset, photo_type)
            
            # 将 XMP 插入到 JPEG 中
            jpeg_with_xmp = self._inject_xmp_into_jpeg(jpeg_data, xmp_metadata)
            
            # 合并 JPEG 和视频数据
            final_data = jpeg_with_xmp + video_data
            
            # 写入输出文件
            with open(output_path, 'wb') as f:
                f.write(final_data)
            
            from utils import format_file_size
            file_size = format_file_size(len(final_data))
            
            return True, f"成功创建 {photo_type} ({file_size})"
        
        except Exception as e:
            import traceback
            traceback.print_exc()
            return False, f"创建实况图失败: {e}"
    
    def _build_motion_photo_xmp(self, video_offset: int, photo_type: str = "Google Motion Photo") -> str:
        """构建 Motion Photo 的 XMP 元数据。
        
        Args:
            video_offset: 视频数据偏移量（从文件末尾算起）
            photo_type: 实况图类型
        
        Returns:
            XMP 元数据字符串
        """
        import datetime
        
        # 生成时间戳（微秒）
        timestamp_us = int(datetime.datetime.now().timestamp() * 1000000)
        
        if photo_type == "Samsung Motion Photo":
            # Samsung Motion Photo XMP 格式
            xmp = f'''<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Adobe XMP Core 5.1.0-jc003">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
        xmlns:Container="http://ns.google.com/photos/1.0/container/"
        xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
        GCamera:MicroVideo="1"
        GCamera:MicroVideoVersion="1"
        GCamera:MicroVideoOffset="{video_offset}"
        GCamera:MicroVideoPresentationTimestampUs="{timestamp_us}"
        Container:Version="1">
      <Container:Directory>
      <rdf:Seq>
        <rdf:li rdf:parseType="Resource">
          <Container:Item
            Item:Semantic="Primary"
            Item:Mime="image/jpeg"/>
        </rdf:li>
        <rdf:li rdf:parseType="Resource">
          <Container:Item
            Item:Semantic="MotionPhoto"
            Item:Mime="video/mp4"
            Item:Length="{video_offset}"/>
        </rdf:li>
      </rdf:Seq>
      </Container:Directory>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
        else:
            # Google Motion Photo XMP 格式（默认）
            xmp = f'''<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Adobe XMP Core 5.1.0-jc003">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:GCamera="http://ns.google.com/photos/1.0/camera/"
        xmlns:Container="http://ns.google.com/photos/1.0/container/"
        xmlns:Item="http://ns.google.com/photos/1.0/container/item/"
        GCamera:MotionPhoto="1"
        GCamera:MotionPhotoVersion="1"
        GCamera:MotionPhotoPresentationTimestampUs="{timestamp_us}"
        GCamera:MicroVideo="1"
        GCamera:MicroVideoVersion="1"
        GCamera:MicroVideoOffset="{video_offset}"
        Container:Version="1">
      <Container:Directory>
        <rdf:Seq>
          <rdf:li rdf:parseType="Resource">
            <Container:Item
              Item:Semantic="Primary"
              Item:Mime="image/jpeg"/>
          </rdf:li>
          <rdf:li rdf:parseType="Resource">
            <Container:Item
              Item:Semantic="MotionPhoto"
              Item:Mime="video/mp4"
              Item:Length="{video_offset}"/>
          </rdf:li>
        </rdf:Seq>
      </Container:Directory>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''
        
        return xmp
    
    def _inject_xmp_into_jpeg(self, jpeg_data: bytes, xmp_metadata: str) -> bytes:
        """将 XMP 元数据注入到 JPEG 文件中。
        
        Args:
            jpeg_data: 原始 JPEG 数据
            xmp_metadata: XMP 元数据字符串
        
        Returns:
            包含 XMP 的 JPEG 数据
        """
        # JPEG 文件结构：
        # SOI (FF D8) + [Segments] + EOI (FF D9)
        # APP1 段格式：FF E1 + 长度(2字节) + "http://ns.adobe.com/xap/1.0/\0" + XMP数据
        
        # 检查是否是有效的 JPEG
        if len(jpeg_data) < 2 or jpeg_data[:2] != b'\xff\xd8':
            raise ValueError("不是有效的 JPEG 文件")
        
        # XMP 命名空间标识符
        xmp_namespace = b'http://ns.adobe.com/xap/1.0/\x00'
        
        # 将 XMP 字符串转换为字节
        xmp_bytes = xmp_metadata.encode('utf-8')
        
        # 构建 APP1 段
        # APP1 标记 (FF E1) + 长度(2字节, 包括长度字段本身) + 命名空间 + XMP数据
        app1_data = xmp_namespace + xmp_bytes
        app1_length = len(app1_data) + 2  # +2 for length field itself
        
        if app1_length > 0xFFFF:
            raise ValueError("XMP 数据太大，超过 APP1 段最大长度")
        
        # 构建完整的 APP1 段
        app1_segment = b'\xff\xe1' + app1_length.to_bytes(2, 'big') + app1_data
        
        # 在 SOI 之后插入 APP1 段
        # 通常 APP1 段应该在 SOI 之后立即出现
        result = jpeg_data[:2] + app1_segment + jpeg_data[2:]
        
        return result
    
    @staticmethod
    def apply_denoise(image: np.ndarray, strength: int) -> np.ndarray:
        """应用降噪处理。
        
        Args:
            image: 输入图像 (BGR格式)
            strength: 降噪强度 (0-100)
        
        Returns:
            处理后的图像
        """
        if strength <= 0:
            return image
        
        # 将强度映射到合适的范围
        h = int(strength * 0.1)  # 0-10
        if h <= 0:
            return image
        
        # 使用非局部均值降噪（保留细节）
        return cv2.fastNlMeansDenoisingColored(image, None, h, h, 7, 21)
    
    @staticmethod
    def apply_sharpen(image: np.ndarray, strength: int) -> np.ndarray:
        """应用锐化处理。
        
        Args:
            image: 输入图像 (BGR格式)
            strength: 锐化强度 (0-100)
        
        Returns:
            处理后的图像
        """
        if strength <= 0:
            return image
        
        # 将强度映射到合适的范围
        amount = strength / 100.0  # 0-1
        
        # 使用 Unsharp Mask 算法
        gaussian = cv2.GaussianBlur(image, (0, 0), 2.0)
        sharpened = cv2.addWeighted(image, 1.0 + amount, gaussian, -amount, 0)
        
        return sharpened


class BackgroundRemover:
    """背景移除器类。
    
    使用ONNX模型进行图像背景移除，支持GPU加速。
    """
    
    def __init__(
        self, 
        model_path: Path, 
        config_service: Optional['ConfigService'] = None
    ) -> None:
        """初始化背景移除器。
        
        Args:
            model_path: ONNX模型路径
            config_service: 配置服务实例（用于自动读取ONNX配置）
        """
        try:
            import onnxruntime as ort
        except ImportError:
            raise ImportError("需要安装 onnxruntime 库。请运行: pip install onnxruntime")
        
        if not model_path.exists():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")
        
        self._model_path = model_path
        self._config_service = config_service

        # 使用统一的工具函数创建会话（若加载阶段即遭遇显存不足则自动回退 CPU）
        try:
            self.sess = create_onnx_session(
                model_path=model_path,
                config_service=config_service
            )
        except Exception as load_err:
            from utils import parse_onnx_error
            if parse_onnx_error(load_err)["type"] == "gpu_memory":
                logger.warning(f"BackgroundRemover GPU 加载显存不足，自动回退 CPU 模式: {load_err}")
                self.sess = create_onnx_session(
                    model_path=model_path,
                    config_service=config_service,
                    use_gpu=False,
                )
            else:
                raise
        
        # 记录实际使用的提供者
        actual_provider = self.sess.get_providers()[0]
        self.using_gpu = actual_provider != 'CPUExecutionProvider'
        
        self.input_name: str = self.sess.get_inputs()[0].name
        self.output_name: str = self.sess.get_outputs()[0].name
        self.model_input_size: Tuple[int, int] = (1024, 1024)
        
        # 记录实际使用的执行提供者
        self.device_info = self.sess.get_providers()[0]
    
    def __del__(self):
        """析构函数：确保对象销毁时清理 ONNX Runtime 会话。"""
        try:
            if hasattr(self, 'sess') and self.sess is not None:
                del self.sess
        except Exception:
            # 忽略析构时的任何错误（包括日志管理器错误）
            pass
    
    def unload_model(self) -> None:
        """卸载模型并释放内存。"""
        try:
            if hasattr(self, 'sess') and self.sess is not None:
                del self.sess
                self.sess = None
            gc.collect()
            logger.info("BackgroundRemover 模型已卸载")
        except Exception as e:
            logger.error(f"卸载 BackgroundRemover 模型失败: {e}")
    
    def is_using_gpu(self) -> bool:
        """返回是否正在使用GPU加速。
        
        Returns:
            如果使用GPU则返回True，否则返回False
        """
        return self.using_gpu
    
    def get_device_info(self) -> str:
        """获取当前使用的设备信息。
        
        Returns:
            设备信息字符串，例如 "CUDA GPU"、"DirectML GPU"、"CPU"
        """
        provider_map = {
            'CUDAExecutionProvider': 'CUDA GPU',
            'DmlExecutionProvider': 'DirectML GPU',
            'ROCMExecutionProvider': 'ROCm GPU',
            'CPUExecutionProvider': 'CPU',
        }
        return provider_map.get(self.device_info, self.device_info)
    
    def _preprocess_image(self, im: np.ndarray, model_input_size: Tuple[int, int]) -> np.ndarray:
        """预处理图像，优化内存使用和性能。
        
        Args:
            im: 输入图像数组
            model_input_size: 模型输入尺寸
        
        Returns:
            预处理后的图像张量
        """
        if len(im.shape) < 3:
            im = im[:, :, np.newaxis]
        
        # 直接使用 cv2.resize，避免多次转换
        resized_im = cv2.resize(im, (model_input_size[1], model_input_size[0]))
        
        # 一次性完成类型转换、归一化和维度变换
        im_tensor = resized_im.astype(np.float32).transpose(2, 0, 1) / 255.0
        
        # 归一化
        im_tensor = (im_tensor - 0.5) / 0.5
        
        # 添加批次维度
        return np.expand_dims(im_tensor, axis=0)
    
    def _postprocess_image(self, result: np.ndarray, im_size: Tuple[int, int]) -> np.ndarray:
        """后处理图像，优化性能。
        
        Args:
            result: 模型输出结果
            im_size: 原始图像尺寸
        
        Returns:
            处理后的掩码图像
        """
        # 如果是3维或4维，取第一个通道作为掩码
        if len(result.shape) > 2:
            if len(result.shape) == 4:  # [B, C, H, W]
                result = result[0, 0]  # 取第一个批次的第一个通道
            elif len(result.shape) == 3:  # [C, H, W]
                result = result[0]  # 取第一个通道
        
        # 确保结果在有效范围内并转换类型
        result_image = np.clip(result * 255, 0, 255).astype(np.uint8)
        
        # 调整图像大小 - 掩码应该是2D的
        if result_image.shape != im_size:
            result_image = cv2.resize(result_image, (im_size[1], im_size[0]))
        
        return result_image
    
    def _clear_memory(self) -> None:
        """清理内存。"""
        try:
            # 强制垃圾回收
            gc.collect()
        except Exception:
            pass  # 静默处理清理异常
    
    def _run_seg_with_oom_fallback(self, image_tensor: np.ndarray) -> np.ndarray:
        """执行背景分割推理；若运行时触发 GPU 显存不足则自动释放并回退 CPU 会话重试。"""
        try:
            return self.sess.run([self.output_name], {self.input_name: image_tensor})[0]
        except Exception as e:
            from utils import parse_onnx_error
            error_info = parse_onnx_error(e)
            if error_info["type"] == "gpu_memory" and getattr(self, "using_gpu", False) and getattr(self, "_model_path", None) is not None and Path(self._model_path).is_file():
                logger.warning("BackgroundRemover 推理显存不足，释放 GPU 会话并切换 CPU 重试")
                try:
                    new_sess = create_onnx_session(
                        model_path=self._model_path,
                        config_service=getattr(self, "_config_service", None),
                        use_gpu=False,
                    )
                    self.sess = new_sess
                    self.using_gpu = False
                    self.device_info = "CPUExecutionProvider"
                    gc.collect()
                    return self.sess.run([self.output_name], {self.input_name: image_tensor})[0]
                except Exception as retry_e:
                    retry_info = parse_onnx_error(retry_e)
                    raise RuntimeError(f"{retry_info['message']}: {retry_info['suggestion']}") from retry_e
            raise RuntimeError(f"{error_info['message']}: {error_info['suggestion']}")

    def remove_background(self, image: Image.Image) -> Image.Image:
        """处理图像并去除背景，返回RGBA格式的PIL图像。
        
        Args:
            image: 输入的PIL图像
        
        Returns:
            去除背景后的RGBA图像
        """
        try:
            if image.mode != "RGB":
                orig_im = image.convert("RGB")
            else:
                orig_im = image
            
            orig_im_size = orig_im.size[::-1]  # PIL size 是 (width, height)，需要反转为 (height, width)
            
            # 将 PIL 图像转换为 numpy 数组
            image_np = np.array(orig_im)
            
            # 预处理图像
            image_tensor = self._preprocess_image(image_np, self.model_input_size)
            
            # 模型推理（含显存不足自动降级 CPU）
            result = self._run_seg_with_oom_fallback(image_tensor)
            
            # 后处理图像
            mask = self._postprocess_image(result, orig_im_size)
            
            # 创建RGBA图像
            rgba_image = Image.new("RGBA", orig_im.size)
            rgba_image.paste(orig_im, (0, 0))
            
            # 应用掩码
            mask_pil = Image.fromarray(mask, mode='L')
            rgba_image.putalpha(mask_pil)
            
            return rgba_image
        finally:
            # 确保每次处理后都清理内存
            self._clear_memory()
    
    def remove_background_batch(self, images: list[Image.Image]) -> list[Image.Image]:
        """批量处理多个图像。
        
        Args:
            images: 输入的PIL图像列表
        
        Returns:
            去除背景后的RGBA图像列表
        """
        results = []
        try:
            for img in images:
                # 单独处理每张图片
                if img.mode != "RGB":
                    orig_im = img.convert("RGB")
                else:
                    orig_im = img
                
                orig_im_size = orig_im.size[::-1]
                image_np = np.array(orig_im)
                image_tensor = self._preprocess_image(image_np, self.model_input_size)
                
                result = self._run_seg_with_oom_fallback(image_tensor)
                
                mask = self._postprocess_image(result, orig_im_size)
                rgba_image = Image.new("RGBA", orig_im.size)
                rgba_image.paste(orig_im, (0, 0))
                mask_pil = Image.fromarray(mask, mode='L')
                rgba_image.putalpha(mask_pil)
                results.append(rgba_image)
                
                # 每处理一张图片后进行一次轻量级清理
                gc.collect()
        finally:
            # 批量处理完成后进行完整的内存清理
            self._clear_memory()
        return results


class ImageEnhancer:
    """图像增强器类。
    
    使用 Real-ESRGAN ONNX 模型进行图像超分辨率增强，支持GPU加速。
    """
    
    def __init__(
        self, 
        model_path: Path,
        data_path: Optional[Path] = None,
        use_gpu: bool = False,
        gpu_device_id: int = 0,
        gpu_memory_limit: int = 8192,
        enable_memory_arena: bool = True,
        scale: int = 4,
        cpu_threads: int = 0,
        execution_mode: str = "sequential",
        enable_model_cache: bool = False
    ) -> None:
        """初始化图像增强器。
        
        Args:
            model_path: ONNX模型路径（.onnx文件）
            data_path: 模型权重数据路径（.data文件），如果模型使用外部数据格式
            use_gpu: 是否启用GPU加速
            gpu_device_id: GPU设备ID，默认0（第一个GPU）
            gpu_memory_limit: GPU内存限制（MB），默认8192MB
            enable_memory_arena: 是否启用内存池优化，默认False
            scale: 放大倍数，默认4
            cpu_threads: CPU推理线程数，0=自动检测
            execution_mode: 执行模式（sequential/parallel）
            enable_model_cache: 是否启用模型缓存优化
        """
        self._video_cancel_lock = threading.Lock()
        self._video_cancel_event = None
        self._active_run_options = None
        try:
            import onnxruntime as ort
        except ImportError:
            raise ImportError("需要安装 onnxruntime 库。请运行: pip install onnxruntime")
        
        if not model_path.exists():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")
        
        # 如果指定了 data_path，检查是否存在
        if data_path and not data_path.exists():
            raise FileNotFoundError(f"模型数据文件不存在: {data_path}")
        
        # 配置会话选项，启用内存优化
        sess_options = ort.SessionOptions()
        from utils.onnx_helper import configure_memory_safety
        configure_memory_safety(sess_options)
        sess_options.enable_mem_pattern = True
        sess_options.enable_mem_reuse = True
        sess_options.enable_cpu_mem_arena = enable_memory_arena
        sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_options.log_severity_level = 3  # ERROR级别
        
        # 应用性能优化参数
        # 自动模式充分利用大核并行度，同时禁用推理线程池空转
        sess_options.intra_op_num_threads = cpu_threads if cpu_threads > 0 else max(2, min(8, (os.cpu_count() or 4) - 2))
        sess_options.inter_op_num_threads = 1
        sess_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        sess_options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        
        # 执行模式
        if execution_mode == "parallel":
            sess_options.execution_mode = ort.ExecutionMode.ORT_PARALLEL
        else:
            sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        
        # 模型缓存优化（携带外部权重 .onnx.data 的模型跳过优化图落盘，避免外部数据相对路径失效）
        has_external_data = bool(
            data_path is not None
            or (model_path.parent / f"{model_path.name}.data").exists()
            or model_path.with_suffix(".onnx.data").exists()
        )
        self._enable_model_cache = bool(enable_model_cache) and not has_external_data
        if self._enable_model_cache:
            cache_path = model_path.with_suffix('.optimized.onnx')
            sess_options.optimized_model_filepath = str(cache_path)
        
        from utils.onnx_helper import create_provider_options
        is_darwin = platform.system() == "Darwin"
        providers = create_provider_options(
            use_gpu, gpu_device_id, gpu_memory_limit,
            allowed_providers=("CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider", "ROCMExecutionProvider"),
            allow_darwin_gpu=False,
        )
        if any((provider[0] if isinstance(provider, tuple) else provider) == "DmlExecutionProvider"
               for provider in providers):
            # DirectML 不支持 memory pattern 和 parallel，覆盖不兼容的通用配置。
            sess_options.enable_mem_pattern = False
            sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        
        self._model_path = model_path
        self._data_path = data_path
        self._gpu_device_id = gpu_device_id
        self._gpu_memory_limit = gpu_memory_limit
        self._enable_memory_arena = enable_memory_arena
        self._execution_mode = execution_mode
        self._sess_options = sess_options
        self._sess_providers = providers
        self._cpu_threads = sess_options.intra_op_num_threads
        self._coreml_enabled = False
        self._coreml_sessions: dict[tuple[int, int, int], object] = {}

        # 统计模型总权重体积，区分重型 RRDBNet（如 RealESRGAN_x4plus 67MB / anime_6B 18MB）与轻量 SRVGGNet V3（3~5MB）
        weight_bytes = 0
        try:
            weight_bytes += model_path.stat().st_size
            for cand in (
                data_path,
                model_path.parent / f"{model_path.name}.data",
                model_path.with_suffix(".onnx.data"),
            ):
                if cand is not None and cand.is_file():
                    weight_bytes += cand.stat().st_size
                    break
        except OSError:
            pass
        self._model_weight_bytes = weight_bytes
        self._is_heavy_model = weight_bytes >= 12 * 1024 * 1024

        try:
            self.sess = ort.InferenceSession(
                str(model_path),
                sess_options=sess_options,
                providers=providers
            )
        except Exception as e:
            from utils import parse_onnx_error
            if use_gpu and parse_onnx_error(e)["type"] == "gpu_memory":
                logger.warning(f"ImageEnhancer GPU 会话初始化显存不足，自动切换至 CPU 模式: {e}")
                providers = ["CPUExecutionProvider"]
                self._sess_providers = providers
                try:
                    self.sess = ort.InferenceSession(
                        str(model_path),
                        sess_options=sess_options,
                        providers=providers,
                    )
                except Exception as cpu_e:
                    raise RuntimeError(f"加载ONNX模型失败: {cpu_e}") from cpu_e
            else:
                raise RuntimeError(f"加载ONNX模型失败: {e}")

        actual_provider = self.sess.get_providers()[0]
        prov_name = actual_provider[0] if isinstance(actual_provider, tuple) else actual_provider
        can_coreml = (
            is_darwin
            and bool(use_gpu)
            and prov_name == 'CPUExecutionProvider'
            and 'CoreMLExecutionProvider' in ort.get_available_providers()
            and isinstance(self.sess, ort.InferenceSession)
        )
        if can_coreml:
            prov_name = 'CoreMLExecutionProvider'
            self._coreml_enabled = True
        self.using_gpu = prov_name != 'CPUExecutionProvider'
        
        self.input_name: str = self.sess.get_inputs()[0].name
        self.output_name: str = self.sess.get_outputs()[0].name
        self.model_scale: int = scale  # 模型的原生放大倍率
        self.current_scale: float = float(scale)  # 当前实际使用的放大倍率（可自定义）
        
        # 记录实际使用的执行提供者
        self.device_info = prov_name
        
        # 获取模型的输入尺寸要求
        input_shape = self.sess.get_inputs()[0].shape
        self._symbolic_input_shape = list(input_shape)
        self._dynamic_spatial = not (
            len(input_shape) >= 3 and isinstance(input_shape[-2], int) and isinstance(input_shape[-1], int)
        )
        # tile之间的重叠像素（用于避免边缘伪影）
        self.tile_overlap = 8
        self.tile_size = self._choose_initial_tile_size(
            input_shape=input_shape,
            prov_name=prov_name,
            providers=providers,
            gpu_device_id=gpu_device_id,
            gpu_memory_limit=gpu_memory_limit,
        )

        # Apple Silicon CoreML Metal 1-Partition 融合会话预热（将 PRelu 转为纯 GPU 图并固定分块尺寸）
        if self._coreml_enabled:
            try:
                self._get_coreml_session(1, self.tile_size, self.tile_size)
            except Exception as exc:
                logger.debug(f"CoreML 静态尺寸预热回退 CPU 会话: {exc}")
                self._coreml_enabled = False
                self.using_gpu = False
                self.device_info = 'CPUExecutionProvider'
                self.tile_size = 192 if self._is_heavy_model else 256
    
    def __del__(self):
        """析构函数：确保对象销毁时清理 ONNX Runtime 会话。"""
        try:
            if hasattr(self, 'sess') and self.sess is not None:
                del self.sess
        except Exception:
            # 忽略析构时的任何错误（包括日志管理器错误）
            pass
    
    def warmup(self) -> None:
        """在后台线程中用极小张量预热显卡着色器/算子编译，避免 Windows 首次进入视频管线时并发卡死。"""
        if not self.using_gpu or getattr(self, "_coreml_enabled", False) or self.sess is None:
            return
        try:
            import onnxruntime as ort
            if not isinstance(self.sess, ort.InferenceSession):
                return
            sym = getattr(self, "_symbolic_input_shape", [])
            if len(sym) >= 4 and isinstance(sym[-2], int) and isinstance(sym[-1], int):
                wh_h, wh_w = int(sym[-2]), int(sym[-1])
            else:
                wh_h = wh_w = 64
            dummy = np.zeros((1, 3, wh_h, wh_w), dtype=np.float32)
            self.sess.run([self.output_name], {self.input_name: dummy})
        except Exception as exc:
            logger.debug(f"ImageEnhancer 首次着色器预热跳过: {exc}")

    def unload_model(self) -> None:
        """卸载模型并释放内存。"""
        try:
            if hasattr(self, '_coreml_sessions') and self._coreml_sessions:
                self._coreml_sessions.clear()
            if hasattr(self, 'sess') and self.sess is not None:
                del self.sess
                self.sess = None
            gc.collect()
            logger.info("ImageEnhancer 模型已卸载")
        except Exception as e:
            logger.error(f"卸载 ImageEnhancer 模型失败: {e}")

    def _get_coreml_session(self, batch: int, h: int, w: int):
        cache = getattr(self, "_coreml_sessions", None)
        if cache is None:
            self._coreml_sessions = cache = {}
        key = (int(batch), int(h), int(w))
        hit = cache.get(key)
        if hit is not None:
            return hit
        if len(cache) >= 2:
            # 最多保留分块会话与整帧会话两份缓存，控制常驻内存
            oldest_key = next(iter(cache))
            cache.pop(oldest_key, None)
        sym = getattr(self, "_symbolic_input_shape", [])
        overrides: list[tuple[str, int]] = []
        target_dims = (batch, 3, h, w)
        for idx, dim in enumerate(sym[:4]):
            if isinstance(dim, str) and dim:
                overrides.append((dim, target_dims[idx]))
        from utils.onnx_gpu_fastpath import build_coreml_shaped_session
        sess = build_coreml_shaped_session(
            self._model_path,
            overrides,
            cpu_threads=getattr(self, "_cpu_threads", 0),
            enable_disk_cache=bool(getattr(self, "_enable_model_cache", True)),
        )
        cache[key] = sess
        return sess
    
    def set_scale(self, scale: float) -> None:
        """设置自定义放大倍率。
        
        Args:
            scale: 放大倍率（1.0-4.0），支持小数
        
        Raises:
            ValueError: 如果倍率超出范围
        """
        if scale < 1.0 or scale > self.model_scale:
            raise ValueError(f"放大倍率必须在 1.0 到 {self.model_scale} 之间")
        self.current_scale = scale
    
    def get_scale(self) -> float:
        """获取当前放大倍率。
        
        Returns:
            当前放大倍率
        """
        return self.current_scale
    
    def is_using_gpu(self) -> bool:
        """返回是否正在使用GPU加速。
        
        Returns:
            如果使用GPU则返回True，否则返回False
        """
        return self.using_gpu
    
    def get_device_info(self) -> str:
        """获取当前使用的设备信息。
        
        Returns:
            设备信息字符串
        """
        provider_map = {
            'CUDAExecutionProvider': 'CUDA GPU',
            'DmlExecutionProvider': 'DirectML GPU',
            'CoreMLExecutionProvider': 'CoreML GPU',
            'ROCMExecutionProvider': 'ROCm GPU',
            'CPUExecutionProvider': 'CPU',
        }
        return provider_map.get(self.device_info, self.device_info)
    
    def _preprocess_image(self, image: np.ndarray) -> np.ndarray:
        """预处理图像（单次连续内存重排 + 原地归一化，消除多余拷贝）。"""
        if image.ndim == 2:
            chw = np.broadcast_to(image[np.newaxis, :, :], (3, image.shape[0], image.shape[1]))
        elif image.shape[2] == 4:
            chw = image[:, :, 2::-1].transpose(2, 0, 1)
        else:
            chw = image.transpose(2, 0, 1)[::-1]
        tensor = np.ascontiguousarray(chw, dtype=np.float32)
        tensor *= np.float32(1.0 / 255.0)
        return tensor[np.newaxis, ...]
    
    def _postprocess_image(self, output: np.ndarray) -> np.ndarray:
        """后处理模型输出（通道轴零拷贝翻转 BGR，省去 4K cvtColor 拷贝）。"""
        chw_bgr = output[0][::-1]
        hwc = np.transpose(chw_bgr, (1, 2, 0))
        scaled = np.clip(hwc * np.float32(255.0), 0.0, 255.0)
        return scaled.astype(np.uint8)
    
    def _clear_memory(self) -> None:
        """清理内存。"""
        try:
            gc.collect()
        except Exception:
            pass
    
    def begin_video_task(self):
        with self._video_cancel_lock:
            self._video_cancel_event = threading.Event()

    def finish_video_task(self):
        # 仅在推理线程返回后调用，不让 UI 线程销毁正在使用的 RunOptions。
        with self._video_cancel_lock:
            self._active_run_options = None
            self._video_cancel_event = None

    def request_cancel(self):
        with self._video_cancel_lock:
            if self._video_cancel_event is not None:
                self._video_cancel_event.set()
            if self._active_run_options is not None:
                self._active_run_options.terminate = True

    def _run_model(self, inputs):
        target_sess = self.sess
        if getattr(self, "_coreml_enabled", False):
            arr = inputs.get(self.input_name)
            if arr is not None and arr.ndim == 4:
                try:
                    target_sess = self._get_coreml_session(arr.shape[0], arr.shape[2], arr.shape[3])
                except Exception:
                    target_sess = self.sess

        event = getattr(self, "_video_cancel_event", None)
        if event is None:
            return target_sess.run([self.output_name], inputs)
        import onnxruntime as ort
        with self._video_cancel_lock:
            if event.is_set():
                raise InterruptedError("已取消视频增强")
            options = ort.RunOptions()
            self._active_run_options = options
        try:
            output = target_sess.run([self.output_name], inputs, run_options=options)
            if event.is_set():
                raise InterruptedError("已取消视频增强")
            return output
        except Exception:
            if event.is_set():
                raise InterruptedError("已取消视频增强") from None
            raise
        finally:
            with self._video_cancel_lock:
                self._active_run_options = None

    def _process_tile(self, tile: np.ndarray) -> np.ndarray:
        """处理单个图像块。
        
        Args:
            tile: 输入图像块 (H, W, C)，BGR格式
        
        Returns:
            处理后的图像块 (H*scale, W*scale, C)，BGR格式
        """
        # 预处理
        input_tensor = self._preprocess_image(tile)
        
        # 推理
        try:
            output = self._run_model({self.input_name: input_tensor})[0]
        except InterruptedError:
            raise
        except Exception as e:
            from utils import parse_onnx_error
            error_info = parse_onnx_error(e)
            raise RuntimeError(f"{error_info['message']}: {error_info['suggestion']}")
        
        # 后处理
        result = self._postprocess_image(output)
        
        return result
    
    def _process_tiles_batch(self, tiles: list[np.ndarray], batch_size: int = 4) -> list[np.ndarray]:
        """批量处理多个图像块（性能优化，含显存自适应降级）。
        
        Args:
            tiles: 输入图像块列表 [(H, W, C), ...]，BGR格式
            batch_size: 批量大小，默认4（可根据GPU显存调整）
        
        Returns:
            处理后的图像块列表 [(H*scale, W*scale, C), ...]
            
        Note:
            显存不足时会自动降级：
            1. 先尝试减小 batch_size 到一半
            2. 如果仍然失败，回退到逐个处理
            3. 如果逐个处理也失败，抛出错误（让上层处理）
        """
        if not tiles:
            return []
        
        results = []
        total_tiles = len(tiles)
        current_batch_size = batch_size
        oom_occurred = False  # 标记是否发生过显存不足
        
        i = 0
        while i < total_tiles:
            batch_tiles = tiles[i:i + current_batch_size]
            actual_batch_size = len(batch_tiles)
            
            # 预处理整个批次
            batch_tensors = []
            for tile in batch_tiles:
                tensor = self._preprocess_image(tile)
                batch_tensors.append(tensor)
            
            # 堆叠成批量输入 (batch_size, C, H, W)
            batch_input = np.concatenate(batch_tensors, axis=0)
            
            # 批量推理 - 关键优化点！
            try:
                batch_output = self._run_model({self.input_name: batch_input})[0]
                
                # 后处理每个输出
                for j in range(actual_batch_size):
                    output_single = batch_output[j:j+1]  # 保持维度
                    result = self._postprocess_image(output_single)
                    results.append(result)
                
                i += actual_batch_size
                
            except InterruptedError:
                raise
            except Exception as e:
                # 检测是否是显存不足
                from utils import parse_onnx_error
                error_info = parse_onnx_error(e)
                
                if error_info['type'] == 'gpu_memory':
                    oom_occurred = True
                    
                    # 尝试降低 batch_size
                    if current_batch_size > 1:
                        new_batch_size = max(1, current_batch_size // 2)
                        logger.warning(
                            f"GPU 显存不足（batch_size={current_batch_size}），"
                            f"自动降级到 batch_size={new_batch_size}"
                        )
                        current_batch_size = new_batch_size
                        # 清理显存后重试
                        gc.collect()
                        continue  # 重试当前批次
                    else:
                        # batch_size 已经是 1，尝试逐个处理
                        logger.warning("GPU 显存不足，回退到逐个处理...")
                        for tile in batch_tiles:
                            result = self._process_tile(tile)
                            results.append(result)
                        i += actual_batch_size
                else:
                    # 非显存错误，回退到逐个处理
                    logger.warning(f"批量推理失败({actual_batch_size}个tile)，回退到逐个处理: {e}")
                    for tile in batch_tiles:
                        result = self._process_tile(tile)
                        results.append(result)
                    i += actual_batch_size
        
        # 如果发生过 OOM，记录最终使用的 batch_size 供下次参考
        if oom_occurred and current_batch_size < batch_size:
            logger.info(f"✓ 处理完成，建议下次使用 batch_size={current_batch_size} 或降低显存限制设置")
        
        return results
    
    def _split_into_tiles(self, image: np.ndarray) -> list[tuple[np.ndarray, int, int, int, int]]:
        """将大图像分割成小块。
        
        Args:
            image: 输入图像 (H, W, C)
        
        Returns:
            图像块列表，每个元素为 (tile, y_start, y_end, x_start, x_end)
        """
        h, w = image.shape[:2]
        tile_size = self.tile_size
        overlap = self.tile_overlap
        
        tiles = []
        
        # 计算需要的行数和列数
        for y in range(0, h, tile_size - overlap):
            for x in range(0, w, tile_size - overlap):
                # 计算当前tile的边界
                y_end = min(y + tile_size, h)
                x_end = min(x + tile_size, w)
                y_start = max(0, y_end - tile_size)
                x_start = max(0, x_end - tile_size)
                
                # 提取tile
                tile = image[y_start:y_end, x_start:x_end]
                
                # 如果tile尺寸不足（图像本身小于tile_size），使用边缘延拓替代黑边零填充，消除边缘暗晕
                if tile.shape[0] < tile_size or tile.shape[1] < tile_size:
                    pad_h = tile_size - tile.shape[0]
                    pad_w = tile_size - tile.shape[1]
                    tile = np.pad(tile, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
                
                tiles.append((tile, y_start, y_end, x_start, x_end))
        
        return tiles
    
    def _merge_tiles(self, tiles, output_h: int, output_w: int) -> np.ndarray:
        """Blend overlaps with the same edge weights in all three channels."""
        output = np.zeros((output_h, output_w, 3), dtype=np.float32)
        weights = np.zeros((output_h, output_w), dtype=np.float32)
        overlap = self.tile_overlap * self.model_scale
        masks = {}
        for tile, top, bottom, left, right in tiles:
            y = slice(top * self.model_scale, bottom * self.model_scale)
            x = slice(left * self.model_scale, right * self.model_scale)
            h, w = y.stop - y.start, x.stop - x.start
            if (h, w) not in masks:
                mask = np.ones((h, w), dtype=np.float32)
                for i in range(min(overlap, h)):
                    mask[i, :] *= (i + 1) / (overlap + 1)
                    mask[-1-i, :] *= (i + 1) / (overlap + 1)
                for i in range(min(overlap, w)):
                    mask[:, i] *= (i + 1) / (overlap + 1)
                    mask[:, -1-i] *= (i + 1) / (overlap + 1)
                masks[h, w] = mask
            mask = masks[h, w]
            output[y, x] += tile[:h, :w] * mask[:, :, None]
            weights[y, x] += mask
        np.maximum(weights, 1e-8, out=weights)
        output /= weights[:, :, None]
        np.clip(output, 0, 255, out=output)
        return np.rint(output, out=output).astype(np.uint8)

    def _enhance_video_tiles(self, frame, previous, previous_tiles, batch_size, cancelled):
        # 只保留一行图块的浮点合成缓冲，避免 4x 视频为整帧申请数倍内存。
        from itertools import groupby

        height, width = frame.shape[:2]
        scale = self.model_scale
        output = np.empty((height * scale, width * scale, 3), dtype=np.uint8)
        band_height = min(self.tile_size, height) * scale
        band = np.zeros((band_height, width * scale, 3), dtype=np.float32)
        weights = np.zeros((band_height, width * scale), dtype=np.float32)
        origin = 0
        cache, cache_bytes = {}, 0
        cache_limit = 64 * 1024**2
        masks = {}

        def flush(end):
            nonlocal origin
            count = min(end - origin, band_height)
            if count <= 0:
                return
            # 分段转换，保持浮点临时数组的大小与行数相关。
            for start in range(0, count, 64):
                stop = min(start + 64, count)
                values = band[start:stop] / np.maximum(weights[start:stop, :, None], 1e-8)
                np.clip(values, 0, 255, out=values)
                output[origin + start:origin + stop] = np.rint(values).astype(np.uint8)
            band[:band_height - count] = band[count:]
            weights[:band_height - count] = weights[count:]
            band[band_height - count:] = 0
            weights[band_height - count:] = 0
            origin += count

        tiles = self._split_into_tiles(frame)
        for top, row in groupby(tiles, key=lambda tile: tile[1]):
            flush(top * scale)
            row = list(row)
            results = {}
            changed = {}
            for tile, t, bottom, left, right in row:
                position = (t, bottom, left, right)
                if position in results or position in changed:
                    continue
                region = np.s_[t:bottom, left:right]
                if position in previous_tiles and np.array_equal(frame[region], previous[region]):
                    results[position] = previous_tiles[position]
                else:
                    changed[position] = tile
            positions = list(changed)
            for start in range(0, len(positions), batch_size):
                if cancelled is not None and cancelled():
                    raise InterruptedError("已取消视频增强")
                batch = positions[start:start + batch_size]
                if len(batch) == 1:
                    results[batch[0]] = self._process_tile(changed[batch[0]])
                else:
                    enhanced = self._process_tiles_batch([changed[pos] for pos in batch], batch_size)
                    results.update(zip(batch, enhanced, strict=True))
            if cancelled is not None and cancelled():
                raise InterruptedError("已取消视频增强")
            for _, t, bottom, left, right in row:
                position = (t, bottom, left, right)
                tile = results[position]
                h, w = (bottom - t) * scale, (right - left) * scale
                if (h, w) not in masks:
                    mask = np.ones((h, w), dtype=np.float32)
                    overlap = self.tile_overlap * scale
                    for i in range(min(overlap, h)):
                        mask[i] *= (i + 1) / (overlap + 1)
                        mask[-1-i] *= (i + 1) / (overlap + 1)
                    for i in range(min(overlap, w)):
                        mask[:, i] *= (i + 1) / (overlap + 1)
                        mask[:, -1-i] *= (i + 1) / (overlap + 1)
                    masks[h, w] = mask
                mask = masks[h, w]
                y = slice(t * scale - origin, bottom * scale - origin)
                x = slice(left * scale, right * scale)
                band[y, x] += tile[:h, :w] * mask[:, :, None]
                weights[y, x] += mask
                if position not in cache and cache_bytes + tile.nbytes <= cache_limit:
                    cache[position] = tile
                    cache_bytes += tile.nbytes
        flush(height * scale)
        return output, cache

    _TILE_SIZE_LADDER: tuple[int, ...] = (512, 384, 256, 192, 128, 96, 64)

    def _estimate_gpu_vram_budget_mb(
        self,
        prov_name: str,
        providers: list,
        gpu_device_id: int,
        gpu_memory_limit: int,
    ) -> int:
        """估算当前 ONNX 会话可安全使用的显存预算（MB），避免重型 4x 模型首次分块即冲破显存上限。"""
        limit_mb = max(256, int(gpu_memory_limit or 8192))
        if prov_name == "CUDAExecutionProvider":
            for p in providers or []:
                if isinstance(p, tuple) and p[0] == "CUDAExecutionProvider" and isinstance(p[1], dict):
                    raw_bytes = p[1].get("gpu_mem_limit")
                    if isinstance(raw_bytes, (int, float)) and raw_bytes > 0:
                        return max(256, int(raw_bytes // (1024 * 1024)))
        if prov_name in ("CUDAExecutionProvider", "DmlExecutionProvider", "ROCMExecutionProvider"):
            try:
                from services._gguf.hardware import _probe_discrete_gpus
                gpus = _probe_discrete_gpus()
                if gpus:
                    idx = gpu_device_id if 0 <= int(gpu_device_id or 0) < len(gpus) else 0
                    g = gpus[idx]
                    free_gb = float(g.get("free_gb") or 0.0)
                    total_gb = float(g.get("vram_gb") or 0.0)
                    avail_mb = int((free_gb * 0.85 if free_gb > 0 else total_gb * 0.72) * 1024)
                    if avail_mb > 0:
                        return min(limit_mb, max(256, avail_mb))
                elif prov_name == "DmlExecutionProvider":
                    # 未探测到独立显卡（如轻薄本核显共享内存），采用保守 2GB 预算
                    return min(limit_mb, 2048)
            except Exception:
                pass
        return min(limit_mb, 3072 if prov_name == "DmlExecutionProvider" else limit_mb)

    def _choose_initial_tile_size(
        self,
        *,
        input_shape,
        prov_name: str,
        providers: list,
        gpu_device_id: int,
        gpu_memory_limit: int,
    ) -> int:
        """按模型权重体量与实际可用显存分档选择初始分块尺寸。

        重型 23 层 RRDBNet（如 RealESRGAN_x4plus 67MB）在 512x512 输入下仅 4x 上采样尾部单张特征图
        (2048x2048x64 FP32) 即占 1.07GB，峰值需 2.6~3.2GB 连续显存；按显存自适应选择 128~384 可彻底避免首次 OOM。
        """
        if len(input_shape) >= 3 and isinstance(input_shape[-2], int) and isinstance(input_shape[-1], int):
            return int(input_shape[-1])
        is_heavy = bool(getattr(self, "_is_heavy_model", False))
        if not self.using_gpu:
            return 192 if is_heavy else 256
        if prov_name == "CoreMLExecutionProvider":
            return 256 if is_heavy else 512

        budget_mb = self._estimate_gpu_vram_budget_mb(prov_name, providers, gpu_device_id, gpu_memory_limit)
        if is_heavy:
            # DirectML 下重型 RRDB 最高限制 256，兼顾 D3D12 堆分配安全与 WDDM 2 秒 TDR 防超时
            if prov_name != "DmlExecutionProvider" and budget_mb >= 6144:
                return 384
            if budget_mb >= 2560:
                return 256
            if budget_mb >= 1400:
                return 192
            return 128

        # 轻量 SRVGGNet V3 系列（3~5MB）激活占用低，高显存保持 512 高吞吐
        if prov_name == "DmlExecutionProvider":
            if budget_mb >= 4096:
                return 384
            return 256 if budget_mb >= 2048 else 192
        if budget_mb >= 3072:
            return 512
        return 256 if budget_mb >= 1536 else 192

    def _is_dynamic_spatial(self) -> bool:
        if hasattr(self, "_dynamic_spatial"):
            return bool(self._dynamic_spatial)
        try:
            shape = self.sess.get_inputs()[0].shape
            return all(not isinstance(dim, int) for dim in shape[-2:])
        except Exception:
            return True

    def _recommended_tile_batch_size(self) -> int:
        shape = self.sess.get_inputs()[0].shape
        use_coreml = getattr(self, "_coreml_enabled", False)
        is_dml = getattr(self, "device_info", "") == "DmlExecutionProvider"
        if not self.using_gpu or use_coreml or shape[0] == 1 or getattr(self, "_is_heavy_model", False):
            return 1
        if is_dml:
            return 1 if self.tile_size >= 512 else 2
        return max(1, min(8, 1024 // max(64, self.tile_size)))

    @staticmethod
    def _is_oom_exception(exc: BaseException) -> bool:
        if isinstance(exc, MemoryError):
            return True
        from utils import parse_onnx_error
        return parse_onnx_error(exc)["type"] == "gpu_memory"

    def _rebuild_gpu_session(self) -> bool:
        """在缩减分块后重建真实 ONNX GPU 会话，彻底释放前次 OOM 遗留的 BFCArena 显存碎片。"""
        try:
            import onnxruntime as ort
        except ImportError:
            return True
        if not isinstance(getattr(self, "sess", None), ort.InferenceSession):
            return True
        m_path = getattr(self, "_model_path", None)
        if m_path is None or not Path(m_path).is_file():
            return True
        sess_opts = getattr(self, "_sess_options", None)
        providers = getattr(self, "_sess_providers", None)
        if sess_opts is None or not providers:
            return True
        try:
            new_sess = ort.InferenceSession(
                str(m_path),
                sess_options=sess_opts,
                providers=providers,
            )
            self.sess = new_sess
            gc.collect()
            return True
        except Exception as rebuild_err:
            if self._is_oom_exception(rebuild_err):
                return self._fallback_to_cpu_session()
            raise

    def _fallback_to_cpu_session(self) -> bool:
        """当最小 GPU 分块仍显存不足（或固定输入模型 GPU 显存不足）时，自动释放显存并切换至 CPU 会话完成推理。"""
        if not getattr(self, "using_gpu", False):
            return False
        if hasattr(self, "_coreml_sessions") and self._coreml_sessions:
            self._coreml_sessions.clear()
        cpu_factory = getattr(self, "_cpu_session_factory", None)
        if callable(cpu_factory):
            new_sess = cpu_factory()
            self.sess = new_sess
            gc.collect()
        else:
            try:
                import onnxruntime as ort
            except ImportError:
                return False
            m_path = getattr(self, "_model_path", None)
            if m_path is None or not Path(m_path).is_file():
                return False
            sess_opts = getattr(self, "_sess_options", None)
            if sess_opts is None:
                sess_opts = ort.SessionOptions()
            new_sess = ort.InferenceSession(
                str(m_path),
                sess_options=sess_opts,
                providers=["CPUExecutionProvider"],
            )
            self.sess = new_sess
            gc.collect()
        self.using_gpu = False
        self._coreml_enabled = False
        self.device_info = "CPUExecutionProvider"
        if self._is_dynamic_spatial():
            self.tile_size = 192 if getattr(self, "_is_heavy_model", False) else 256
        logger.warning("图像增强 GPU 显存不足，已自动释放显存并切换至 CPU 模式继续完成处理")
        return True

    def _step_down_on_oom(self) -> bool:
        """显存/内存不足时的阶梯自愈：先逐级缩小 tile_size (512->384->256->192->128->96->64)，触底后自动回退 CPU。"""
        if self._is_dynamic_spatial():
            min_tile = max(64, int(getattr(self, "tile_overlap", 8)) * 4)
            cur_tile = int(getattr(self, "tile_size", 256))
            next_tile = None
            for cand in self._TILE_SIZE_LADDER:
                if min_tile <= cand < cur_tile:
                    next_tile = cand
                    break
            if next_tile is None and cur_tile > min_tile:
                half_aligned = max(min_tile, (cur_tile // 2) // 16 * 16)
                if half_aligned < cur_tile:
                    next_tile = half_aligned
            if next_tile is not None:
                self.tile_size = next_tile
                if hasattr(self, "_coreml_sessions") and self._coreml_sessions:
                    self._coreml_sessions.clear()
                gc.collect()
                logger.warning(f"图像增强显存不足，自动将分块尺寸从 {cur_tile} 降至 {self.tile_size} 重试")
                if getattr(self, "using_gpu", False):
                    self._rebuild_gpu_session()
                return True
        if getattr(self, "using_gpu", False):
            return self._fallback_to_cpu_session()
        return False

    def enhance_video_frames(self, frames, *, cancelled=None):
        """Yield BGR frames in order. Reuse only byte-identical inputs within this clip."""
        from utils.inference_memory import InferenceMemoryGuard
        memory_guard = InferenceMemoryGuard()
        scale = self.current_scale
        previous = last_output = None
        previous_tiles = {}
        dynamic_spatial = self._is_dynamic_spatial()
        checked_shape = None
        frame_idx = 0
        for frame in frames:
            if cancelled is not None and cancelled():
                raise InterruptedError("已取消视频增强")
            if previous is not None and np.array_equal(frame, previous):
                yield last_output
                continue

            h, w = frame.shape[:2]
            frame_idx += 1

            while True:
                if cancelled is not None and cancelled():
                    raise InterruptedError("已取消视频增强")
                cur_tile = self.tile_size
                batch_size = self._recommended_tile_batch_size()
                if checked_shape != (h, w, cur_tile) or (frame_idx & 31) == 1:
                    native_pixels = h * w * self.model_scale**2
                    target_pixels = int(h * scale) * int(w * scale)
                    memory_guard.check(native_pixels * 3 + target_pixels * 6 + cur_tile**2 * 2048 * batch_size)
                    checked_shape = (h, w, cur_tile)

                try:
                    output = None
                    # 仅在严格不超出当前安全分块面积 (cur_tile^2) 时整帧直跑，杜绝 640x480 绕过分块上限冲爆显存
                    if dynamic_spatial and h <= cur_tile and w <= cur_tile and h % 4 == 0 and w % 4 == 0:
                        try:
                            output = self._process_tile(frame)
                        except RuntimeError as direct_err:
                            if self._is_oom_exception(direct_err):
                                raise
                            dynamic_spatial = False
                    if output is None:
                        output, previous_tiles = self._enhance_video_tiles(
                            frame, previous, previous_tiles, batch_size, cancelled
                        )
                    else:
                        previous_tiles = {}
                    break
                except InterruptedError:
                    raise
                except Exception as exc:
                    if self._is_oom_exception(exc) and self._step_down_on_oom():
                        previous_tiles = {}
                        checked_shape = None
                        continue
                    raise

            if cancelled is not None and cancelled():
                raise InterruptedError("已取消视频增强")
            if abs(scale - self.model_scale) > 0.01:
                interp = cv2.INTER_AREA if scale < self.model_scale else cv2.INTER_LANCZOS4
                output = cv2.resize(output, (int(w * scale), int(h * scale)), interpolation=interp)
            previous, last_output = frame, output
            yield output

    def enhance_image(self, image: Image.Image, *, cancelled=None) -> Image.Image:
        """增强单张图像（流式行带融合 + 显存阶梯缩块自愈 + CoreML 静态分块复用 + RGBA 透明通道保留）。"""
        has_alpha = image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info)
        alpha_np = None
        if has_alpha:
            rgba_np = np.array(image.convert('RGBA'))
            alpha_np = rgba_np[:, :, 3]
            image_np = np.ascontiguousarray(rgba_np[:, :, 2::-1])
        else:
            if image.mode not in ('RGB', 'L'):
                image = image.convert('RGB')
            arr = np.array(image)
            if arr.ndim == 2:
                image_np = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
            else:
                image_np = np.ascontiguousarray(arr[:, :, ::-1])

        h, w = image_np.shape[:2]
        dynamic_spatial = self._is_dynamic_spatial()

        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("已取消图像增强")
            cur_tile = self.tile_size
            batch_size = self._recommended_tile_batch_size()
            try:
                result_np = None
                if dynamic_spatial and h <= cur_tile and w <= cur_tile:
                    # 补齐到 4 的整数倍后单次过卡（严格受限于 cur_tile，不再越界放大或反向补成 512x512）
                    pad_h = (-h) % 4
                    pad_w = (-w) % 4
                    inp_bgr = (
                        np.pad(image_np, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
                        if (pad_h or pad_w)
                        else image_np
                    )
                    try:
                        out_padded = self._process_tile(inp_bgr)
                        result_np = out_padded[: h * self.model_scale, : w * self.model_scale]
                    except RuntimeError as direct_err:
                        if self._is_oom_exception(direct_err):
                            raise
                        result_np = None

                if result_np is None:
                    if h <= cur_tile and w <= cur_tile:
                        pad_h = cur_tile - h
                        pad_w = cur_tile - w
                        padded = (
                            np.pad(image_np, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
                            if (pad_h or pad_w)
                            else image_np
                        )
                        result_np = self._process_tile(padded)[: h * self.model_scale, : w * self.model_scale]
                    else:
                        # 采用与视频一致的行带流式浮点羽化，峰值内存降低 10 倍以上并支持随时取消
                        result_np, _ = self._enhance_video_tiles(image_np, None, {}, batch_size, cancelled)
                break
            except InterruptedError:
                raise
            except Exception as exc:
                if self._is_oom_exception(exc) and self._step_down_on_oom():
                    continue
                raise

        target_h = max(1, int(h * self.current_scale))
        target_w = max(1, int(w * self.current_scale))
        if (result_np.shape[0], result_np.shape[1]) != (target_h, target_w):
            interp = cv2.INTER_AREA if self.current_scale < self.model_scale else cv2.INTER_LANCZOS4
            result_np = cv2.resize(result_np, (target_w, target_h), interpolation=interp)

        if alpha_np is not None:
            if (alpha_np.shape[0], alpha_np.shape[1]) != (target_h, target_w):
                a_interp = cv2.INTER_AREA if self.current_scale < 1.0 else cv2.INTER_LANCZOS4
                alpha_np = cv2.resize(alpha_np, (target_w, target_h), interpolation=a_interp)
            out_rgba = np.dstack((result_np[:, :, ::-1], alpha_np))
            return Image.fromarray(out_rgba, mode='RGBA')

        return Image.fromarray(np.ascontiguousarray(result_np[:, :, ::-1]))
    
    def enhance_image_batch(self, images: list[Image.Image]) -> list[Image.Image]:
        """批量增强多张图像（真正的批量推理优化）。
        
        Args:
            images: 输入的PIL图像列表
        
        Returns:
            增强后的PIL图像列表
        """
        if not images:
            return []
        
        # CoreML 静态分块会话已针对 batch=1 编译预热，逐张直跑比动态重编 batch 更快更省内存
        if getattr(self, "_coreml_enabled", False) or not self.using_gpu:
            return [self.enhance_image(img) for img in images]

        # 检查所有图像是否尺寸相同（视频帧通常尺寸相同）
        first_size = images[0].size
        all_same_size = all(img.size == first_size for img in images)
        
        # 如果尺寸相同且较小，可以真正批量处理
        if all_same_size and first_size[0] <= self.tile_size and first_size[1] <= self.tile_size:
            return self._enhance_batch_small_images(images)
        elif all_same_size:
            # 🔥 关键优化：尺寸相同的大图像，使用批量tile处理
            return self._enhance_batch_large_images(images)
        else:
            # 尺寸不同，逐个处理（但tile级别仍用批量推理）
            results = []
            try:
                for img in images:
                    result = self.enhance_image(img)
                    results.append(result)
                    if len(results) % 2 == 0:
                        gc.collect()
            finally:
                self._clear_memory()
            return results
    
    def _enhance_batch_large_images(self, images: list[Image.Image]) -> list[Image.Image]:
        """批量处理尺寸相同的大图像（tile级批量推理）。
        
        Args:
            images: 尺寸相同的PIL图像列表
        
        Returns:
            增强后的PIL图像列表
        """
        try:
            import cv2
            
            # 转换所有图像为numpy数组（BGR）
            image_arrays = []
            for img in images:
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                
                image_np = np.array(img)
                if len(image_np.shape) == 2:
                    image_np = cv2.cvtColor(image_np, cv2.COLOR_GRAY2BGR)
                else:
                    image_np = cv2.cvtColor(image_np, cv2.COLOR_RGB2BGR)
                
                image_arrays.append(image_np)
            
            h, w = image_arrays[0].shape[:2]
            
            # 对每个图像分割tiles
            all_tiles_with_pos = []
            for image_np in image_arrays:
                tiles_with_pos = self._split_into_tiles(image_np)
                all_tiles_with_pos.append(tiles_with_pos)
            
            num_frames = len(image_arrays)
            num_tiles_per_frame = len(all_tiles_with_pos[0])
            
            logger.info(f"批量处理 {num_frames} 帧，每帧 {num_tiles_per_frame} 个tiles")
            
            # 🚀 关键：按tile位置批量处理
            # 即：所有帧的第1个tile一起处理，所有帧的第2个tile一起处理...
            all_processed_tiles = [[] for _ in range(num_frames)]
            
            for tile_idx in range(num_tiles_per_frame):
                # 收集所有帧的当前位置的tile
                tiles_to_process = []
                positions = []
                
                for frame_idx in range(num_frames):
                    tile, y_start, y_end, x_start, x_end = all_tiles_with_pos[frame_idx][tile_idx]
                    tiles_to_process.append(tile)
                    positions.append((y_start, y_end, x_start, x_end))
                
                # 批量处理这些tiles
                # 🔥 增大批量以提高GPU利用率（根据显存自动调整）
                # 小tile(512): 最多16帧
                # 中tile(1024): 最多8帧
                # 大tile(2048): 最多4帧
                is_dml = getattr(self, "device_info", "") == "DmlExecutionProvider"
                if is_dml:
                    max_batch = 1 if self.tile_size >= 512 else 2
                else:
                    max_batch = max(1, min(8, 2048 // self.tile_size))
                batch_size = min(num_frames, max_batch)
                processed_tiles = self._process_tiles_batch(tiles_to_process, batch_size=batch_size)
                
                # 分配回各帧
                for frame_idx in range(num_frames):
                    y_start, y_end, x_start, x_end = positions[frame_idx]
                    all_processed_tiles[frame_idx].append((
                        processed_tiles[frame_idx],
                        y_start, y_end, x_start, x_end
                    ))
            
            # 合并所有帧的tiles
            results = []
            output_h = h * self.model_scale
            output_w = w * self.model_scale
            
            for frame_idx in range(num_frames):
                result_np = self._merge_tiles(all_processed_tiles[frame_idx], output_h, output_w)
                
                # 如果需要自定义缩放
                if abs(self.current_scale - self.model_scale) > 0.01:
                    target_h = int(h * self.current_scale)
                    target_w = int(w * self.current_scale)
                    result_np = cv2.resize(result_np, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
                
                # 转换回PIL
                result_rgb = cv2.cvtColor(result_np, cv2.COLOR_BGR2RGB)
                result_image = Image.fromarray(result_rgb)
                results.append(result_image)
            
            logger.info(f"✓ 批量处理完成，返回 {len(results)} 帧")
            return results
        except Exception as e:
            logger.error(f"批量处理大图像失败: {e}")
            import traceback
            logger.error(traceback.format_exc())
            # 回退到逐个处理
            return [self.enhance_image(img) for img in images]
        finally:
            self._clear_memory()
    
    def _enhance_batch_small_images(self, images: list[Image.Image]) -> list[Image.Image]:
        """批量处理尺寸相同的小图像（真正的帧级批量推理）。
        
        Args:
            images: 尺寸相同的PIL图像列表
        
        Returns:
            增强后的PIL图像列表
        """
        try:
            # 转换所有图像为numpy数组（BGR）
            image_arrays = []
            for img in images:
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                
                image_np = np.array(img)
                if len(image_np.shape) == 2:
                    image_np = cv2.cvtColor(image_np, cv2.COLOR_GRAY2BGR)
                else:
                    image_np = cv2.cvtColor(image_np, cv2.COLOR_RGB2BGR)
                
                image_arrays.append(image_np)
            
            h, w = image_arrays[0].shape[:2]
            
            # Padding到tile_size
            padded_arrays = []
            for image_np in image_arrays:
                padded = np.zeros((self.tile_size, self.tile_size, 3), dtype=image_np.dtype)
                padded[:h, :w] = image_np
                padded_arrays.append(padded)
            
            # 🚀 关键：批量推理所有帧！
            processed_arrays = self._process_tiles_batch(padded_arrays, batch_size=len(padded_arrays))
            
            # 裁剪和缩放
            results = []
            for result_np in processed_arrays:
                # 裁剪到实际输出尺寸
                result_np = result_np[:h * self.model_scale, :w * self.model_scale]
                
                # 如果需要自定义缩放
                if abs(self.current_scale - self.model_scale) > 0.01:
                    target_h = int(h * self.current_scale)
                    target_w = int(w * self.current_scale)
                    result_np = cv2.resize(result_np, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
                
                # 转换回PIL
                result_rgb = cv2.cvtColor(result_np, cv2.COLOR_BGR2RGB)
                result_image = Image.fromarray(result_rgb)
                results.append(result_image)
            
            return results
        except Exception as e:
            if self._is_oom_exception(e) and self._step_down_on_oom():
                return [self.enhance_image(img) for img in images]
            raise
        finally:
            self._clear_memory()


def make_image_enhancer(cfg, model_path: Path, model):
    """使用全局推理设置创建图像或视频增强器。"""
    if not model_path.exists():
        raise FileNotFoundError(f"增强模型未下载: {model_path}")
    data_name = getattr(model, "data_filename", None)
    data_path = model_path.parent / data_name if data_name else None
    if data_path is not None and not data_path.exists():
        raise FileNotFoundError(f"增强模型数据未下载: {data_path}")
    return ImageEnhancer(
        model_path,
        data_path=data_path,
        use_gpu=bool(cfg.get_config_value("gpu_acceleration", True)),
        gpu_device_id=int(cfg.get_config_value("gpu_device_id", 0) or 0),
        gpu_memory_limit=int(cfg.get_config_value("gpu_memory_limit", 8192) or 8192),
        enable_memory_arena=bool(cfg.get_config_value("gpu_enable_memory_arena", False)),
        scale=int(getattr(model, "scale", 4) or 4),
        cpu_threads=int(cfg.get_config_value("onnx_cpu_threads", 0) or 0),
        execution_mode=str(cfg.get_config_value("onnx_execution_mode", "sequential") or "sequential"),
        enable_model_cache=bool(cfg.get_config_value("onnx_enable_model_cache", False)),
    )
