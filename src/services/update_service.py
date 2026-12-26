# -*- coding: utf-8 -*-
"""更新检测服务模块。

提供应用版本检测和更新功能。
"""

import base64
import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from enum import Enum
from urllib.parse import urlparse

import httpx

from constants import APP_VERSION, GITHUB_API_URL, GITHUB_RELEASES_URL, DOWNLOAD_URL_CHINA
from utils import get_proxied_url
from utils.patch_builder import (
    UPDATE_MANIFEST_FILENAME,
    get_local_runtime_base,
    make_patch_asset_name,
)

# GitHub Release 资产扩展名（Linux CUDA FULL 使用 .tar.xz 以压过 2GiB 上限）
_RELEASE_ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tar.xz")

# 官方允许的 GitHub Release / API HTTPS 域名与仓库路径
_ALLOWED_GITHUB_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "api.github.com",
})
_ALLOWED_GITHUB_REPO_PREFIX = "/HG-ha/MTools/"
_ALLOWED_GITHUB_API_PREFIX = "/repos/HG-ha/MTools/"

# 可选的 Ed25519 清单签名公钥（Base64 32 字节原始公钥，维护者配置后自动启用强制验签）
# 支持通过环境变量 MTOOLS_UPDATE_ED25519_PUBKEY_B64 注入（用于测试或离线部署）。
UPDATE_MANIFEST_ED25519_PUBKEY_B64: str = ""


def is_allowed_github_url(url: str) -> bool:
    """严格校验更新下载/清单 URL 仅允许官方 HTTPS GitHub 域名及本仓库路径。"""
    raw = (url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_GITHUB_DOWNLOAD_HOSTS:
        return False
    path = parsed.path or ""
    if host == "github.com":
        return path.startswith(_ALLOWED_GITHUB_REPO_PREFIX)
    if host == "api.github.com":
        return path.startswith(_ALLOWED_GITHUB_API_PREFIX)
    return bool(path and path != "/")


def verify_manifest_ed25519_signature(
    manifest_data: Dict[str, Any],
    *,
    public_key_b64: Optional[str] = None,
) -> bool:
    """当配置了 Ed25519 公钥时验证更新清单签名；未配置公钥时返回 True（不破坏现有未签名 CI 产物）。"""
    import json

    pub_b64 = (
        public_key_b64
        if public_key_b64 is not None
        else (UPDATE_MANIFEST_ED25519_PUBKEY_B64 or os.environ.get("MTOOLS_UPDATE_ED25519_PUBKEY_B64", ""))
    ).strip()
    if not pub_b64:
        return True
    sig_b64 = str(manifest_data.get("signature_ed25519") or "").strip()
    if not sig_b64:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        pub_bytes = base64.b64decode(pub_b64)
        sig_bytes = base64.b64decode(sig_b64)
        unsigned_copy = {k: v for k, v in manifest_data.items() if k != "signature_ed25519"}
        canonical = json.dumps(unsigned_copy, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        Ed25519PublicKey.from_public_bytes(pub_bytes).verify(sig_bytes, canonical)
        return True
    except Exception:
        return False


def _is_release_archive(name: str) -> bool:
    return name.endswith(_RELEASE_ARCHIVE_SUFFIXES)


class UpdateStatus(Enum):
    """更新状态枚举。"""
    CHECKING = "checking"           # 正在检查
    UP_TO_DATE = "up_to_date"       # 已是最新版本
    UPDATE_AVAILABLE = "update_available"  # 有新版本
    ERROR = "error"                 # 检查失败


@dataclass
class UpdateInfo:
    """更新信息数据类。"""
    status: UpdateStatus
    current_version: str
    latest_version: Optional[str] = None
    release_notes: Optional[str] = None
    download_url: Optional[str] = None
    release_url: Optional[str] = None
    error_message: Optional[str] = None
    asset_name: Optional[str] = None
    asset_size: int = 0
    published_at: Optional[str] = None
    platform_label: Optional[str] = None
    raw_download_url: Optional[str] = None
    is_incremental: bool = False
    patch_sha256: Optional[str] = None
    full_download_url: Optional[str] = None
    raw_full_download_url: Optional[str] = None
    full_asset_name: Optional[str] = None
    full_asset_size: int = 0
    full_sha256: Optional[str] = None


def format_package_size(size_bytes: int) -> str:
    """将字节数格式化为易读的安装包大小文本（如 186.4 MB / 1.38 GB）。"""
    if not size_bytes or size_bytes <= 0:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(size_bytes)
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    if idx >= 3:
        return f"{val:.2f} {units[idx]}"
    if idx == 2:
        return f"{val:.1f} {units[idx]}"
    if idx == 1:
        return f"{val:.0f} {units[idx]}"
    return f"{int(val)} B"


def format_release_date(raw_iso: Optional[str]) -> Optional[str]:
    """将 GitHub ISO-8601 发布时间（如 2026-12-12T12:30:00Z）格式化为本地友好的 YYYY-MM-DD。"""
    if not raw_iso or not isinstance(raw_iso, str):
        return None
    text = raw_iso.strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text or None


class UpdateService:
    """更新检测服务类。
    
    负责检查应用更新，包括：
    - 从 GitHub Releases 获取最新版本信息
    - 比较版本号
    - 提供更新下载链接
    - 自动为中国用户提供代理加速链接
    - 智能检测网络环境，自动选择最佳下载源
    """
    
    # 请求超时时间（秒）- 缩短以避免长时间等待
    REQUEST_TIMEOUT: int = 5
    
    # 网络检测超时时间（秒）
    NETWORK_TEST_TIMEOUT: int = 2
    
    def __init__(self) -> None:
        """初始化更新检测服务。"""
        self.current_version: str = APP_VERSION
        self._is_china_network: Optional[bool] = None  # 缓存网络检测结果
    
    @staticmethod
    def detect_china_network() -> bool:
        """检测是否在中国大陆网络环境。
        
        通过测试访问国内镜像和 GitHub 的速度来判断。
        优先级：国内镜像 > GitHub 代理 > GitHub 直连
        
        Returns:
            True 表示应使用国内镜像或代理
            False 表示可以直接访问 GitHub
        """
        try:
            import time
            
            # 首先测试国内镜像（优先级最高）
            china_reachable = False
            china_time = float('inf')
            
            try:
                start = time.time()
                with httpx.Client(timeout=UpdateService.NETWORK_TEST_TIMEOUT, follow_redirects=True) as client:
                    # 测试国内镜像网站的可达性
                    response = client.head("https://openlist.wer.plus")
                    if response.status_code < 500:
                        china_time = time.time() - start
                        china_reachable = True
            except Exception:
                pass  # 国内镜像不可访问
            
            # 测试 GitHub 访问速度
            github_reachable = False
            github_time = float('inf')
            
            try:
                start = time.time()
                with httpx.Client(timeout=UpdateService.NETWORK_TEST_TIMEOUT, follow_redirects=True) as client:
                    response = client.head("https://github.com")
                    if response.status_code < 500:
                        github_time = time.time() - start
                        github_reachable = True
            except Exception:
                pass  # GitHub 不可访问
            
            # 判断逻辑（优先使用国内镜像）：
            # 1. 如果国内镜像可访问，优先使用（无论 GitHub 是否可访问）
            # 2. 如果国内镜像不可访问但 GitHub 也不可访问，尝试使用代理
            # 3. 如果国内镜像不可访问但 GitHub 可访问，直接使用 GitHub
            
            if china_reachable:
                return True  # 国内镜像可用，优先使用
            
            if not github_reachable:
                return True  # GitHub 不可访问，尝试使用代理（fallback）
            
            return False  # GitHub 直连正常，使用 GitHub
            
        except Exception:
            # 检测失败，默认返回 True（优先尝试国内镜像）
            return True
    
    def is_china_network(self) -> bool:
        """获取网络环境检测结果（带缓存）。
        
        Returns:
            True 表示在中国大陆网络环境
        """
        if self._is_china_network is None:
            self._is_china_network = self.detect_china_network()
        return self._is_china_network
    
    @staticmethod
    def detect_cuda_variant() -> str:
        """检测当前运行的 CUDA 变体版本。
        
        优先使用构建时写入的 BUILD_CUDA_VARIANT 常量。
        只有在开发环境（未编译）时才使用运行时检测。
        
        Returns:
            CUDA 变体标识：'none', 'cuda', 或 'cuda_full'
        """
        # 检查是否是编译后的程序（支持 Nuitka 和 flet build）
        import sys
        from services.auto_updater import _is_packaged_app
        is_frozen = _is_packaged_app()
        
        # 优先使用构建时写入的信息
        try:
            from constants import BUILD_CUDA_VARIANT
            
            # 如果是编译后的程序，直接信任 BUILD_CUDA_VARIANT
            # 因为它是在编译时写入的，必定准确
            if is_frozen:
                if BUILD_CUDA_VARIANT in ('none', 'cuda', 'cuda_full'):
                    return BUILD_CUDA_VARIANT
                else:
                    # 编译后的程序应该有明确的值，如果没有则说明编译配置有问题
                    from utils import logger
                    logger.warning(f"编译后的程序 BUILD_CUDA_VARIANT 值异常: {BUILD_CUDA_VARIANT}")
                    # 继续尝试运行时检测
            else:
                # 开发环境：如果有明确的非默认值，使用它
                if BUILD_CUDA_VARIANT in ('cuda', 'cuda_full'):
                    return BUILD_CUDA_VARIANT
                # 如果是 'none' 或其他值，继续运行时检测（开发环境可能在测试不同配置）
        except ImportError:
            pass  # 如果导入失败，继续使用运行时检测
        
        # 运行时检测（主要用于开发环境）
        try:
            import onnxruntime as ort
            
            # 获取可用的执行提供程序
            providers = ort.get_available_providers()
            
            # 检查是否有 CUDA 支持
            has_cuda = 'CUDAExecutionProvider' in providers
            
            if not has_cuda:
                # 没有 CUDA 支持，检查是否有 DirectML (Windows 标准版)
                if 'DmlExecutionProvider' in providers:
                    return 'none'  # DirectML 版本
                return 'none'  # CPU 版本
            
            # 有 CUDA 支持，检测是否内置了 CUDA 库
            try:
                # cuda_full 版本会内置 NVIDIA CUDA 库（如 nvidia-cudnn-cu12）
                # cuda 版本需要系统安装 CUDA
                # 检查方法：查找 nvidia 子包
                import importlib.util
                from pathlib import Path as PathLib
                
                # 检查是否有 nvidia 子包（cuda_full 特征）
                has_nvidia_packages = False
                try:
                    # 尝试查找 nvidia 相关的包
                    # cuda_full 版本会包含 nvidia-cudnn-cu12, nvidia-cublas-cu12 等
                    import site
                    site_packages = site.getsitepackages()
                    
                    for site_pkg in site_packages:
                        nvidia_dir = PathLib(site_pkg) / "nvidia"
                        if nvidia_dir.exists() and nvidia_dir.is_dir():
                            # 检查是否有实际的库文件（至少有一个子包）
                            nvidia_subdirs = [d for d in nvidia_dir.iterdir() if d.is_dir() and not d.name.startswith('_')]
                            if len(nvidia_subdirs) > 0:
                                has_nvidia_packages = True
                                break
                except Exception:
                    pass
                
                if has_nvidia_packages:
                    return 'cuda_full'
                else:
                    return 'cuda'
                
            except Exception:
                # 无法确定具体版本，默认为 cuda
                return 'cuda'
                
        except ImportError:
            # onnxruntime 未安装或导入失败
            return 'none'
        except Exception:
            # 其他错误，默认返回 none
            return 'none'
    
    @staticmethod
    def get_platform_name() -> str:
        """获取平台相关的名称，与 build.py 保持一致。
        
        包含 CUDA 变体检测，返回完整的平台标识。
        
        Returns:
            平台名称，例如：
            - "Windows_amd64" (DirectML 标准版)
            - "Windows_amd64_CUDA" (需要外部 CUDA)
            - "Windows_amd64_CUDA_FULL" (内置 CUDA)
            - "Darwin_arm64" (macOS)
            - "Linux_amd64" (CPU 版)
            - "Linux_amd64_CUDA" (需要外部 CUDA)
            - "Linux_amd64_CUDA_FULL" (内置 CUDA)
        """
        system = platform.system()
        machine = platform.machine().upper()
        
        # 统一机器架构名称（与 build.py 保持一致）
        arch_map = {
            'X86_64': 'amd64',   # Linux/macOS 常用
            'AMD64': 'amd64',    # Windows 常用
            'ARM64': 'arm64',    # Apple Silicon
            'AARCH64': 'arm64',  # Linux ARM64
            'I386': 'x86',
            'I686': 'x86',
        }
        
        arch = arch_map.get(machine, machine.lower())
        base_name = f"{system}_{arch}"
        
        # 检测 CUDA 变体
        cuda_variant = UpdateService.detect_cuda_variant()
        
        if cuda_variant == 'cuda':
            return f"{base_name}_CUDA"
        elif cuda_variant == 'cuda_full':
            return f"{base_name}_CUDA_FULL"
        else:
            return base_name

    @staticmethod
    def get_friendly_platform_label(platform_name: Optional[str] = None) -> str:
        """生成面向用户展示的友好平台与加速变体标签。"""
        pname = platform_name or UpdateService.get_platform_name()
        if pname.startswith("Windows_"):
            os_part = "Windows"
        elif pname.startswith("Darwin_"):
            os_part = "macOS"
        elif pname.startswith("Linux_"):
            os_part = "Linux"
        else:
            os_part = platform.system()

        arch_part = "ARM64" if "arm64" in pname.lower() else ("x64" if "amd64" in pname.lower() else "x86")
        if os_part == "macOS" and arch_part == "ARM64":
            base_label = "macOS · Apple Silicon"
        else:
            base_label = f"{os_part} {arch_part}"

        if pname.endswith("_CUDA_FULL"):
            return f"{base_label} · CUDA Full"
        if pname.endswith("_CUDA"):
            return f"{base_label} · CUDA"
        return base_label

    @classmethod
    def _match_release_asset(cls, assets: list, platform_name: str) -> Tuple[Optional[str], Optional[str], int]:
        """按平台与 CUDA 变体匹配最佳 Release 资产，返回 (browser_download_url, asset_name, asset_size)。

        必须精确匹配变体后缀：``Windows_amd64`` 是 ``MTools_Windows_amd64_CUDA.zip`` 的子串，
        若用包含关系匹配，标准版用户可能被“更新”成体积数倍的 CUDA 版（取决于资产排列顺序）。
        """
        def _exact(variant: str):
            pat = re.compile(r"(?:^|_)" + re.escape(variant) + r"\.(?:zip|tar\.gz|tar\.xz)$")
            for asset in assets:
                asset_name = asset.get("name", "")
                if pat.search(asset_name):
                    return (
                        asset.get("browser_download_url"),
                        asset_name,
                        int(asset.get("size") or 0),
                    )
            return None

        # 1) 精确匹配
        hit = _exact(platform_name)
        if hit:
            return hit

        # 2) 变体降级匹配：CUDA_FULL -> CUDA -> 标准版
        fallback_variants = []
        if "_CUDA_FULL" in platform_name:
            base = platform_name.replace("_CUDA_FULL", "")
            fallback_variants = [f"{base}_CUDA", base]
        elif "_CUDA" in platform_name:
            base = platform_name.replace("_CUDA", "")
            fallback_variants = [base]

        for variant in fallback_variants:
            hit = _exact(variant)
            if hit:
                return hit

        # 3) 系统模糊兜底
        system_lower = platform.system().lower()
        for asset in assets:
            asset_name = asset.get("name", "")
            if system_lower in asset_name.lower() and _is_release_archive(asset_name):
                return (
                    asset.get("browser_download_url"),
                    asset_name,
                    int(asset.get("size") or 0),
                )

        return None, None, 0
    
    @staticmethod
    def parse_version(version_str: str) -> Tuple[int, ...]:
        """解析版本号字符串为主版本号元组（仅供展示/兼容）。

        仅返回主版本号的数字部分（不含预发布标签），用于简单场景的展示或兼容
        旧代码。真正的版本比较请统一走 :meth:`compare_versions`，它会按 PEP 440
        / SemVer 规则正确处理 ``-beta`` / ``-rc`` 等预发布后缀。

        支持格式：v1.0.0, 1.0.0, 1.0, 1.0.0-beta 等

        Args:
            version_str: 版本号字符串

        Returns:
            版本号元组，例如 (1, 0, 0)。对于 ``1.0.0-beta``，仍然返回 (1, 0, 0)。
        """
        version_str = version_str.lstrip('vV')
        # 去掉预发布 / 构建标签
        version_str = re.split(r'[-+]', version_str)[0]
        parts = version_str.split('.')
        return tuple(int(part) for part in parts if part.isdigit())

    @staticmethod
    def compare_versions(version1: str, version2: str) -> int:
        """按 PEP 440 规则比较两个版本号，正确处理预发布后缀。

        规则要点：
            - ``0.0.17-beta < 0.0.17``（预发布小于同号正式版）
            - ``0.0.17 < 0.0.18``（主版本号递增）
            - ``0.0.17-beta.1 < 0.0.17-beta.2``（预发布序号递增）
            - ``0.0.17-alpha < 0.0.17-beta < 0.0.17-rc < 0.0.17``

        这样装了 ``0.0.17-beta`` 的测试版用户在正式版 ``0.0.17`` 发布后，能被
        正确识别为"有更新可用"，收到升级提示。

        无法解析的版本号（例如完全非法的字符串）回退到旧的元组比较逻辑，
        保证不会因为版本号格式异常导致崩溃。

        Args:
            version1: 第一个版本号
            version2: 第二个版本号

        Returns:
            -1: version1 < version2
             0: version1 == version2
             1: version1 > version2
        """
        # 使用 packaging.version 进行 PEP 440 兼容的比较。packaging 是 pip /
        # setuptools / uv 的基础依赖，环境中必定存在，无需新增依赖。
        def _normalize(raw: str) -> str:
            # 去掉 v/V 前缀；把我们约定的 -test.N SemVer 后缀映射成 PEP 440
            # 的 .devN（语义：开发版，排在同号正式版之前），让 packaging 能识别。
            s = raw.lstrip('vV')
            s = re.sub(r'-test\.?(\d+)?', lambda m: f'.dev{m.group(1) or 0}', s)
            return s

        try:
            from packaging.version import InvalidVersion, Version

            v1 = Version(_normalize(version1))
            v2 = Version(_normalize(version2))
        except (ImportError, InvalidVersion):
            # 回退：旧的主版本号元组比较（丢失预发布信息，但至少能比）
            t1 = UpdateService.parse_version(version1)
            t2 = UpdateService.parse_version(version2)
            max_len = max(len(t1), len(t2))
            t1 = t1 + (0,) * (max_len - len(t1))
            t2 = t2 + (0,) * (max_len - len(t2))
            if t1 < t2:
                return -1
            if t1 > t2:
                return 1
            return 0

        if v1 < v2:
            return -1
        if v1 > v2:
            return 1
        return 0
    
    @staticmethod
    def _find_incremental_assets(assets: list, platform_name: str) -> Tuple[Optional[dict], Optional[dict]]:
        """在 Release 资产列表中查找 MTools_update_manifest.json 与当前平台精确对应的 .mpatch 增量包。"""
        expected_patch = make_patch_asset_name(platform_name)
        manifest_asset = None
        patch_asset = None
        for asset in assets:
            name = asset.get("name", "")
            if name == UPDATE_MANIFEST_FILENAME:
                manifest_asset = asset
            elif name == expected_patch:
                patch_asset = asset
        return manifest_asset, patch_asset

    @staticmethod
    def _verify_incremental_eligibility(
        *,
        platform_name: str,
        local_base: Optional[Dict[str, Any]],
        manifest_data: Optional[Dict[str, Any]],
        patch_asset_name: str,
    ) -> Optional[Dict[str, Any]]:
        """严格校验本地 runtime_base.json 与远端 manifest 的基座指纹、平台变体与 Python 主次版本是否完全一致。"""
        if not local_base or not isinstance(manifest_data, dict):
            return None
        platforms = manifest_data.get("platforms")
        if not isinstance(platforms, dict):
            return None
        remote_entry = platforms.get(platform_name)
        if not isinstance(remote_entry, dict):
            return None

        current_py = f"{sys.version_info.major}.{sys.version_info.minor}"
        local_fp = str(local_base.get("runtime_fingerprint") or "").strip()
        remote_fp = str(remote_entry.get("runtime_fingerprint") or "").strip()

        if not local_fp or local_fp != remote_fp:
            return None
        if local_base.get("platform_name") != platform_name:
            return None
        if local_base.get("python_version") != current_py or remote_entry.get("python_version") != current_py:
            return None
        if remote_entry.get("patch_asset") != patch_asset_name:
            return None
        return remote_entry

    @staticmethod
    def is_macos_formally_signed(app_bundle: Optional[Path] = None) -> bool:
        """探测 macOS 应用是否使用非 ad-hoc 的正式证书（如 Developer ID Application）签名。

        正式签名版若在客户端原地应用 .mpatch 并以 --sign - 重签，会破坏正式签名导致 TCC 授权失效；
        因此正式签名版 macOS 自动改走已签名的完整包更新。
        """
        if sys.platform != "darwin":
            return False
        target = app_bundle
        if target is None:
            exe = Path(sys.executable).resolve()
            for p in (exe, *exe.parents):
                if p.suffix == ".app" and p.is_dir():
                    target = p
                    break
        if target is None or not target.is_dir():
            return False
        try:
            import subprocess
            cp = subprocess.run(
                ["/usr/bin/codesign", "-dv", "--verbose=2", str(target)],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if cp.returncode != 0:
                return False
            info = (cp.stdout or "") + "\n" + (cp.stderr or "")
            if "Signature=adhoc" in info:
                return False
            has_team = False
            for line in info.splitlines():
                if line.startswith("TeamIdentifier="):
                    val = line.split("=", 1)[1].strip()
                    if val and val.lower() != "not set":
                        has_team = True
                        break
            return has_team or "Authority=Developer ID" in info
        except Exception:
            return False

    @staticmethod
    def _extract_asset_sha256(asset: Optional[dict]) -> Optional[str]:
        if not isinstance(asset, dict):
            return None
        raw_digest = str(asset.get("digest") or "").strip()
        if raw_digest.lower().startswith("sha256:"):
            hex_part = raw_digest.split(":", 1)[1].strip().lower()
            if len(hex_part) == 64 and all(c in "0123456789abcdef" for c in hex_part):
                return hex_part
        return None

    def _finalize_release_info(
        self,
        data: Dict[str, Any],
        fetch_manifest_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    ) -> UpdateInfo:
        """从 GitHub Release JSON 构建完整 UpdateInfo（自动识别可否走 ~5MB 增量更新并保留完整包回退信息与 SHA-256）。"""
        latest_version = data.get("tag_name", "").lstrip("vV")
        release_notes = data.get("body", "")
        release_url = data.get("html_url", GITHUB_RELEASES_URL)
        if not is_allowed_github_url(release_url):
            release_url = GITHUB_RELEASES_URL
        published_at = format_release_date(data.get("published_at"))

        assets = data.get("assets", [])
        platform_name = self.get_platform_name()
        platform_label = self.get_friendly_platform_label(platform_name)
        raw_full_url, full_asset_name, full_asset_size = self._match_release_asset(assets, platform_name)
        if raw_full_url and not is_allowed_github_url(raw_full_url):
            raw_full_url = None
            full_asset_name = None
            full_asset_size = 0

        full_asset_obj = next((a for a in assets if a.get("name") == full_asset_name), None) if full_asset_name else None
        full_sha256: Optional[str] = self._extract_asset_sha256(full_asset_obj)

        comparison = self.compare_versions(self.current_version, latest_version)
        proxied_full_url = get_proxied_url(raw_full_url) if raw_full_url else None
        if raw_full_url and self.is_china_network():
            release_url = DOWNLOAD_URL_CHINA

        if comparison >= 0:
            return UpdateInfo(
                status=UpdateStatus.UP_TO_DATE,
                current_version=self.current_version,
                latest_version=latest_version,
                release_url=release_url,
                published_at=published_at,
                platform_label=platform_label,
            )

        # 默认走完整包；仅当本地存在 runtime_base.json 且与远端 manifest 指纹精确一致时升级为增量包
        chosen_url = proxied_full_url
        chosen_raw_url = raw_full_url
        chosen_name = full_asset_name
        chosen_size = full_asset_size
        is_incremental = False
        patch_sha256: Optional[str] = None

        manifest_asset, patch_asset = self._find_incremental_assets(assets, platform_name)
        manifest_raw_url = (manifest_asset or {}).get("browser_download_url")
        if manifest_raw_url and not is_allowed_github_url(manifest_raw_url):
            manifest_raw_url = None
        manifest_data: Optional[Dict[str, Any]] = None
        if fetch_manifest_fn is not None and manifest_raw_url:
            fetched_manifest = fetch_manifest_fn(manifest_raw_url)
            if isinstance(fetched_manifest, dict) and verify_manifest_ed25519_signature(fetched_manifest):
                manifest_data = fetched_manifest

        # 从清单中交叉提取完整包 SHA-256（兼容旧版无 digest 字段的 GitHub Release API 响应）
        if manifest_data and full_asset_name:
            full_pkgs = manifest_data.get("full_packages")
            if isinstance(full_pkgs, dict):
                fp_entry = full_pkgs.get(full_asset_name)
                if isinstance(fp_entry, dict):
                    cand_sha = str(fp_entry.get("sha256") or "").strip().lower()
                    if len(cand_sha) == 64 and all(c in "0123456789abcdef" for c in cand_sha):
                        full_sha256 = cand_sha
                elif isinstance(fp_entry, str):
                    cand_sha = fp_entry.strip().lower()
                    if len(cand_sha) == 64 and all(c in "0123456789abcdef" for c in cand_sha):
                        full_sha256 = cand_sha

        local_base = get_local_runtime_base()
        # 正式签名的 macOS 应用跳过原地 .mpatch（避免 --sign - 覆盖 Developer ID 签名导致 TCC 授权失效）
        if local_base and manifest_data is not None and not self.is_macos_formally_signed():
            raw_patch_url = (patch_asset or {}).get("browser_download_url")
            if raw_patch_url and not is_allowed_github_url(raw_patch_url):
                raw_patch_url = None
            patch_name = (patch_asset or {}).get("name") or ""
            if raw_patch_url and patch_name:
                matched_entry = self._verify_incremental_eligibility(
                    platform_name=platform_name,
                    local_base=local_base,
                    manifest_data=manifest_data,
                    patch_asset_name=patch_name,
                )
                if matched_entry is not None:
                    is_incremental = True
                    chosen_raw_url = raw_patch_url
                    chosen_url = get_proxied_url(raw_patch_url)
                    chosen_name = patch_name
                    chosen_size = int(patch_asset.get("size") or matched_entry.get("patch_size") or 0)
                    patch_sha256 = str(matched_entry.get("patch_sha256") or "") or None

        return UpdateInfo(
            status=UpdateStatus.UPDATE_AVAILABLE,
            current_version=self.current_version,
            latest_version=latest_version,
            release_notes=release_notes,
            download_url=chosen_url,
            release_url=release_url,
            asset_name=chosen_name,
            asset_size=chosen_size,
            published_at=published_at,
            platform_label=platform_label,
            raw_download_url=chosen_raw_url,
            is_incremental=is_incremental,
            patch_sha256=patch_sha256,
            full_download_url=proxied_full_url,
            raw_full_download_url=raw_full_url,
            full_asset_name=full_asset_name,
            full_asset_size=full_asset_size,
            full_sha256=full_sha256,
        )

    def _build_api_candidates(self, raw_url: str) -> list[tuple[str, Optional[str]]]:
        """构建检查更新 / 拉取更新清单时的 (URL, 本地代理) 候选序列（联动本机 GitHub 加速隧道与多镜像回退）。"""
        cands: list[tuple[str, Optional[str]]] = []
        try:
            from services.github_accel_service import LocalGithubAccelProxy
            lp = LocalGithubAccelProxy.instance().proxy_url
            if lp:
                cands.append((raw_url, lp))
        except Exception:
            pass

        mirror_urls: list[tuple[str, Optional[str]]] = []
        proxied = get_proxied_url(raw_url)
        if proxied and proxied != raw_url:
            mirror_urls.append((proxied, None))
        try:
            from services.github_accel_service import DEFAULT_MIRRORS
            for m in DEFAULT_MIRRORS:
                if not m.get("supports_api", True):
                    continue
                base = str(m.get("base") or "").rstrip("/")
                if base:
                    mu = f"{base}/{raw_url}"
                    if (mu, None) not in mirror_urls:
                        mirror_urls.append((mu, None))
        except Exception:
            pass

        if self._is_china_network is True or (proxied and proxied != raw_url):
            cands.append((raw_url, None))
            cands.extend(mirror_urls)
        else:
            cands.append((raw_url, None))
            cands.extend(mirror_urls)
        return cands

    def _fetch_manifest_sync(self, raw_url: str) -> Optional[Dict[str, Any]]:
        for url, proxy_url in self._build_api_candidates(raw_url):
            try:
                kw: Dict[str, Any] = {"timeout": 3.5, "follow_redirects": True}
                if proxy_url:
                    kw["proxy"] = proxy_url
                with httpx.Client(**kw) as client:
                    r = client.get(url, headers={"User-Agent": "MTools-UpdateService"})
                    r.raise_for_status()
                    parsed = r.json()
                    if isinstance(parsed, dict):
                        return parsed
            except Exception:
                continue
        return None

    async def _fetch_manifest_async(self, raw_url: str) -> Optional[Dict[str, Any]]:
        for url, proxy_url in self._build_api_candidates(raw_url):
            try:
                kw: Dict[str, Any] = {"timeout": 3.5, "follow_redirects": True}
                if proxy_url:
                    kw["proxy"] = proxy_url
                async with httpx.AsyncClient(**kw) as client:
                    r = await client.get(url, headers={"User-Agent": "MTools-UpdateService"})
                    r.raise_for_status()
                    parsed = r.json()
                    if isinstance(parsed, dict):
                        return parsed
            except Exception:
                continue
        return None

    def check_update(self) -> UpdateInfo:
        """检查更新（支持本机 GitHub 加速隧道与多节点 API 镜像自动回退）。"""
        last_exc: Optional[Exception] = None
        data: Optional[Dict[str, Any]] = None
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": f"MTools/{self.current_version}",
        }
        for url, proxy_url in self._build_api_candidates(GITHUB_API_URL):
            try:
                kw: Dict[str, Any] = {"timeout": self.REQUEST_TIMEOUT, "follow_redirects": True}
                if proxy_url:
                    kw["proxy"] = proxy_url
                with httpx.Client(**kw) as client:
                    response = client.get(url, headers=headers)
                    if response.status_code == 404:
                        return UpdateInfo(
                            status=UpdateStatus.UP_TO_DATE,
                            current_version=self.current_version,
                            latest_version=self.current_version,
                            release_url=GITHUB_RELEASES_URL,
                        )
                    response.raise_for_status()
                    parsed = response.json()
                    if isinstance(parsed, dict) and "tag_name" in parsed:
                        data = parsed
                        break
            except Exception as exc:
                last_exc = exc
                continue

        if data is None:
            if isinstance(last_exc, httpx.TimeoutException):
                return UpdateInfo(
                    status=UpdateStatus.ERROR,
                    current_version=self.current_version,
                    error_message="检查更新超时，请检查网络连接",
                )
            if isinstance(last_exc, httpx.HTTPStatusError):
                return UpdateInfo(
                    status=UpdateStatus.ERROR,
                    current_version=self.current_version,
                    error_message=f"服务器返回错误: {last_exc.response.status_code}",
                )
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"检查更新失败: {str(last_exc) if last_exc else '无法连接更新服务器'}",
            )

        try:
            return self._finalize_release_info(data, self._fetch_manifest_sync)
        
        except httpx.TimeoutException:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message="检查更新超时，请检查网络连接",
            )
        except httpx.HTTPStatusError as e:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"服务器返回错误: {e.response.status_code}",
            )
        except Exception as e:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"检查更新失败: {str(e)}",
            )
    
    async def check_update_async(self) -> UpdateInfo:
        """异步检查更新（支持本机 GitHub 加速隧道与多节点 API 镜像自动回退）。"""
        last_exc: Optional[Exception] = None
        data: Optional[Dict[str, Any]] = None
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": f"MTools/{self.current_version}",
        }
        for url, proxy_url in self._build_api_candidates(GITHUB_API_URL):
            try:
                kw: Dict[str, Any] = {"timeout": self.REQUEST_TIMEOUT, "follow_redirects": True}
                if proxy_url:
                    kw["proxy"] = proxy_url
                async with httpx.AsyncClient(**kw) as client:
                    response = await client.get(url, headers=headers)
                    if response.status_code == 404:
                        return UpdateInfo(
                            status=UpdateStatus.UP_TO_DATE,
                            current_version=self.current_version,
                            latest_version=self.current_version,
                            release_url=GITHUB_RELEASES_URL,
                        )
                    response.raise_for_status()
                    parsed = response.json()
                    if isinstance(parsed, dict) and "tag_name" in parsed:
                        data = parsed
                        break
            except Exception as exc:
                last_exc = exc
                continue

        if data is None:
            if isinstance(last_exc, httpx.TimeoutException):
                return UpdateInfo(
                    status=UpdateStatus.ERROR,
                    current_version=self.current_version,
                    error_message="检查更新超时，请检查网络连接",
                )
            if isinstance(last_exc, httpx.HTTPStatusError):
                return UpdateInfo(
                    status=UpdateStatus.ERROR,
                    current_version=self.current_version,
                    error_message=f"服务器返回错误: {last_exc.response.status_code}",
                )
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"检查更新失败: {str(last_exc) if last_exc else '无法连接更新服务器'}",
            )

        try:
            manifest_cache: Optional[Dict[str, Any]] = None
            platform_name = self.get_platform_name()
            manifest_asset, _patch_asset = self._find_incremental_assets(
                data.get("assets", []), platform_name
            )
            raw_m_url = (manifest_asset or {}).get("browser_download_url")
            if raw_m_url and is_allowed_github_url(raw_m_url) and self.compare_versions(
                self.current_version, data.get("tag_name", "").lstrip("vV")
            ) < 0:
                manifest_cache = await self._fetch_manifest_async(raw_m_url)

            return self._finalize_release_info(
                data,
                (lambda _u: manifest_cache) if manifest_cache is not None else None,
            )
        
        except httpx.TimeoutException:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message="检查更新超时，请检查网络连接",
            )
        except httpx.HTTPStatusError as e:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"服务器返回错误: {e.response.status_code}",
            )
        except Exception as e:
            return UpdateInfo(
                status=UpdateStatus.ERROR,
                current_version=self.current_version,
                error_message=f"检查更新失败: {str(e)}",
            )
