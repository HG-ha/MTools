# -*- coding: utf-8 -*-
"""配置服务模块。

提供应用配置管理，包括数据目录设置、用户偏好设置等。
配置以加密形式存储（Fernet / AES-128），密钥基于机器特征自动派生。
"""

import base64
import getpass
import hashlib
import json
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from flet.security import encrypt, decrypt

from constants import PRIMARY_COLOR
from constants.app_config import DEFAULT_COMPONENT_OPACITIES


class ConfigService:
    """配置服务类。
    
    负责管理应用配置，包括：
    - 数据存储目录管理
    - 用户设置保存和读取
    - 跨平台目录规范支持
    - 配置加密存储（对外接口透明）
    """

    _CONFIG_FILENAME = "config.dat"
    _LEGACY_FILENAME = "config.json"
    # 缓存 PBKDF2 派生后的 Fernet 实例，避免每次读写 config.dat 都重复执行 60 万次 PBKDF2（每次阻塞 ~1.1s）。
    # 仍与 flet.security.encrypt / decrypt 的 base64url(salt + fernet_token) 格式 100% 兼容，
    # 且 Fernet 每次加密都会生成全新随机 IV。
    _CACHE_LOCK = threading.RLock()
    _FERNET_CACHE: Dict[tuple[str, bytes], Fernet] = {}
    _DEFAULT_SALT_CACHE: Dict[str, bytes] = {}
    _PROCESS_TEMP_BOUND: bool = False
    _BOUND_TEMP_DIR: Optional[Path] = None
    _BOUND_DATA_DIR: Optional[Path] = None
    _PROTECTED_UPDATER_PREFIXES = (
        "mtools_update_",
        "mtools_updater_",
        "mtools_update.log",
        ".mtools_patch",
    )
    
    def __init__(self) -> None:
        """初始化配置服务。"""
        self._io_lock = threading.RLock()
        self._cached_salt: Optional[bytes] = None
        self._config_dir: Path = self._get_config_dir()
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._secret_key: str = self._load_or_create_secret_key(self._config_dir)
        self.config_file: Path = self._config_dir / self._CONFIG_FILENAME
        self.config: Dict[str, Any] = self._load_config()

    @staticmethod
    def _derive_legacy_secret_key() -> str:
        """仅用于透明迁移旧版使用机器特征派生的 config.dat。"""
        raw = f"MTools:{getpass.getuser()}@{platform.node()}"
        return hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def _derive_secret_key() -> str:
        """向后兼容保留方法签名；实际密钥由 _load_or_create_secret_key 从钥匙串/随机密钥文件加载。"""
        return ConfigService._load_or_create_secret_key(ConfigService._get_config_dir())

    @staticmethod
    def _os_config_dir_real() -> Path:
        system = platform.system()
        if system == "Windows":
            return Path.home() / "AppData" / "Roaming" / "MTools"
        if system == "Darwin":
            return Path.home() / "Library" / "Application Support" / "MTools"
        return Path.home() / ".config" / "MTools"

    @staticmethod
    def _keychain_get(service: str, account: str) -> Optional[str]:
        system = platform.system()
        try:
            if system == "Darwin":
                res = subprocess.run(
                    ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                val = (res.stdout or "").strip()
                if res.returncode == 0 and len(val) >= 32:
                    return val
            elif system == "Linux":
                st_bin = shutil.which("secret-tool")
                if st_bin:
                    res = subprocess.run(
                        [st_bin, "lookup", "service", service, "account", account],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        check=False,
                    )
                    val = (res.stdout or "").strip()
                    if res.returncode == 0 and len(val) >= 32:
                        return val
        except Exception:
            pass
        return None

    @staticmethod
    def _keychain_set(service: str, account: str, secret_hex: str) -> bool:
        system = platform.system()
        try:
            if system == "Darwin":
                res = subprocess.run(
                    ["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", secret_hex],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                return res.returncode == 0
            elif system == "Linux":
                st_bin = shutil.which("secret-tool")
                if st_bin:
                    res = subprocess.run(
                        [st_bin, "store", "--label", "MTools Config Vault Key", "service", service, "account", account],
                        input=secret_hex,
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        check=False,
                    )
                    return res.returncode == 0
        except Exception:
            pass
        return False

    @staticmethod
    def _dpapi_protect(raw_bytes: bytes) -> Optional[bytes]:
        if sys.platform != "win32":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class _DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

            buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
            in_blob = _DATA_BLOB(len(raw_bytes), buf)
            out_blob = _DATA_BLOB()
            if not ctypes.windll.crypt32.CryptProtectData(  # type: ignore[attr-defined]
                ctypes.byref(in_blob), "MToolsVault", None, None, None, 0, ctypes.byref(out_blob)
            ):
                return None
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                ctypes.windll.kernel32.LocalFree(out_blob.pbData)  # type: ignore[attr-defined]
        except Exception:
            return None

    @staticmethod
    def _dpapi_unprotect(enc_bytes: bytes) -> Optional[bytes]:
        if sys.platform != "win32":
            return None
        try:
            import ctypes
            from ctypes import wintypes

            class _DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

            buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
            in_blob = _DATA_BLOB(len(enc_bytes), buf)
            out_blob = _DATA_BLOB()
            if not ctypes.windll.crypt32.CryptUnprotectData(  # type: ignore[attr-defined]
                ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
            ):
                return None
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                ctypes.windll.kernel32.LocalFree(out_blob.pbData)  # type: ignore[attr-defined]
        except Exception:
            return None

    @classmethod
    def _load_or_create_secret_key(cls, config_dir: Path) -> str:
        """获取随机 32 字节密钥：优先系统钥匙串 / Windows DPAPI，回退到权限 0o600 的随机密钥文件。"""
        cfg_dir = Path(config_dir)
        cfg_dir.mkdir(parents=True, exist_ok=True)
        key_file = cfg_dir / ".vault_key"
        use_os_keychain = False
        try:
            use_os_keychain = cfg_dir.resolve() == cls._os_config_dir_real().resolve()
        except Exception:
            use_os_keychain = False

        kc_service = "MTools.ConfigVault"
        kc_account = "vault_key"

        # 1. 优先读取 OS 钥匙串（仅默认用户配置目录，避免测试 tmp_path 污染系统钥匙串）
        if use_os_keychain and sys.platform in ("darwin", "linux"):
            existing = cls._keychain_get(kc_service, kc_account)
            if existing:
                return existing

        # 2. 读取本地 .vault_key（Windows 优先解开 DPAPI 封装）
        if key_file.is_file():
            try:
                raw_data = key_file.read_bytes()
                if sys.platform == "win32" and raw_data.startswith(b"DPAPI:"):
                    plain = cls._dpapi_unprotect(base64.b64decode(raw_data[6:]))
                    if plain and len(plain) >= 32:
                        return plain.decode("ascii").strip()
                txt = raw_data.decode("ascii", errors="ignore").strip()
                if len(txt) >= 32:
                    if use_os_keychain and sys.platform in ("darwin", "linux"):
                        cls._keychain_set(kc_service, kc_account, txt)
                    return txt
            except Exception:
                pass

        # 3. 首次生成高熵随机 32 字节密钥
        new_key = secrets.token_hex(32)
        if use_os_keychain and sys.platform in ("darwin", "linux"):
            if cls._keychain_set(kc_service, kc_account, new_key):
                return new_key

        payload = new_key.encode("ascii")
        if sys.platform == "win32":
            enc = cls._dpapi_protect(payload)
            if enc is not None:
                payload = b"DPAPI:" + base64.b64encode(enc)
        tmp_key = key_file.with_name(f".vault_key.tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            fd = os.open(str(tmp_key), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp_key, key_file)
            if os.name != "nt":
                try:
                    os.chmod(key_file, 0o600)
                except OSError:
                    pass
        except Exception:
            try:
                tmp_key.unlink(missing_ok=True)
            except OSError:
                pass
        return new_key

    def _get_default_data_dir(self) -> Path:
        """获取默认数据目录（遵循平台规范）。
        
        Returns:
            默认数据目录路径
        """
        system: str = platform.system()
        app_name: str = "MTools"
        
        if system == "Windows":
            base_dir: Path = Path.home() / "AppData" / "Roaming"
        elif system == "Darwin":
            base_dir = Path.home() / "Library" / "Application Support"
        else:
            base_dir = Path.home() / ".local" / "share"
        
        data_dir: Path = base_dir / app_name
        return data_dir
    
    @staticmethod
    def _get_config_dir() -> Path:
        """获取配置文件所在目录（遵循平台规范）。"""
        system: str = platform.system()
        app_name: str = "MTools"
        
        if system == "Windows":
            return Path.home() / "AppData" / "Roaming" / app_name
        elif system == "Darwin":
            return Path.home() / "Library" / "Application Support" / app_name
        else:
            return Path.home() / ".config" / app_name

    # ------------------------------------------------------------------
    # 加密读写（兼容 flet.security 格式，并缓存 PBKDF2 派生密钥）
    # ------------------------------------------------------------------

    @classmethod
    def _get_fernet(cls, secret_key: str, salt: bytes) -> Fernet:
        """获取或派生 (secret_key, salt) 对应的 Fernet 实例。"""
        cache_key = (secret_key, salt)
        with cls._CACHE_LOCK:
            cached = cls._FERNET_CACHE.get(cache_key)
            if cached is not None:
                return cached
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=600000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(secret_key.encode("utf-8")))
        fernet = Fernet(key)
        with cls._CACHE_LOCK:
            cls._FERNET_CACHE[cache_key] = fernet
        return fernet

    def _get_write_salt(self) -> bytes:
        if self._cached_salt is not None:
            return self._cached_salt
        with self._CACHE_LOCK:
            salt = self._DEFAULT_SALT_CACHE.get(self._secret_key)
            if salt is None:
                salt = os.urandom(16)
                self._DEFAULT_SALT_CACHE[self._secret_key] = salt
        self._cached_salt = salt
        return salt

    def _encrypt_and_write(self, data: Dict[str, Any], path: Path) -> None:
        """将配置字典加密后原子写入文件。"""
        json_str = json.dumps(data, ensure_ascii=False, indent=2)
        salt = self._get_write_salt()
        fernet = self._get_fernet(self._secret_key, salt)
        token = fernet.encrypt(json_str.encode("utf-8"))
        encrypted = base64.urlsafe_b64encode(salt + token).decode()
        with self._io_lock:
            tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            if os.name != "nt":
                fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(encrypted)
            else:
                tmp_path.write_text(encrypted, encoding="utf-8")
            os.replace(tmp_path, path)
            if os.name != "nt":
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass

    def _read_and_decrypt(self, path: Path, *, secret_key: Optional[str] = None) -> Dict[str, Any]:
        """从加密文件读取并解密为配置字典。

        Raises:
            Exception: 解密或 JSON 解析失败
        """
        use_key = self._secret_key if secret_key is None else secret_key
        encrypted = path.read_text(encoding="utf-8").strip()
        raw = base64.urlsafe_b64decode(encrypted)
        if len(raw) > 16:
            salt, token = raw[:16], raw[16:]
            fernet = self._get_fernet(use_key, salt)
            json_str = fernet.decrypt(token).decode("utf-8")
            if use_key == self._secret_key:
                self._cached_salt = salt
                with self._CACHE_LOCK:
                    self._DEFAULT_SALT_CACHE.setdefault(use_key, salt)
            return json.loads(json_str)
        json_str = decrypt(encrypted, use_key)
        return json.loads(json_str)

    # ------------------------------------------------------------------
    # 配置加载（含旧版明文迁移）
    # ------------------------------------------------------------------

    def _load_config(self) -> Dict[str, Any]:
        """加载配置文件。

        优先读取加密的 config.dat；若不存在则尝试迁移旧版明文 config.json。
        解密失败时会尝试从明文备份恢复。
        加载后始终与默认值合并并校验关键字段，防止老配置导致白屏。
        """
        legacy_file = self._config_dir / self._LEGACY_FILENAME
        backup_file = self._config_dir / "config.json.bak"

        config: Optional[Dict[str, Any]] = None

        # 1) 优先读取加密配置（兼容旧版机器特征派生密钥并自动透明迁移至随机密钥）
        if self.config_file.exists():
            try:
                config = self._read_and_decrypt(self.config_file)
            except Exception:
                legacy_key = self._derive_legacy_secret_key()
                if legacy_key != self._secret_key:
                    try:
                        config = self._read_and_decrypt(self.config_file, secret_key=legacy_key)
                        self._cached_salt = None
                        self._encrypt_and_write(config, self.config_file)
                    except Exception:
                        config = None
                if config is None:
                    # 解密失败（密钥变化等），尝试从明文备份恢复
                    config = self._try_load_legacy(legacy_file, backup_file)

        # 2) 尝试迁移旧版明文 config.json
        if config is None and legacy_file.exists():
            try:
                with open(legacy_file, "r", encoding="utf-8") as f:
                    config = json.load(f)
                self._encrypt_and_write(config, self.config_file)
                try:
                    legacy_file.rename(backup_file)
                except Exception:
                    pass
            except Exception:
                config = None

        # 3) 全新安装
        if config is None:
            return self._get_default_config()

        # 用默认值补全缺失的 key（老配置可能缺少新版本新增的字段）
        defaults = self._get_default_config()
        for key, value in defaults.items():
            config.setdefault(key, value)

        # 校验关键字段，防止无效值导致 UI 白屏
        config = self._sanitize_config(config, defaults)
        return config

    def _try_load_legacy(self, *paths: Path) -> Dict[str, Any] | None:
        """尝试从明文 JSON 文件恢复配置，成功后重新加密保存。"""
        for path in paths:
            if not path.exists():
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    config: Dict[str, Any] = json.load(f)
                self._encrypt_and_write(config, self.config_file)
                return config
            except Exception:
                continue
        return None
    
    def _get_default_config(self) -> Dict[str, Any]:
        """获取默认配置。
        
        Returns:
            默认配置字典
        """
        return {
            "data_dir": str(self._get_default_data_dir()),
            "use_custom_dir": False,
            "theme_mode": "system",  # system, light, dark
            "language": "zh_CN",
            "font_family": "System",
            "font_scale": 1.0,
            "window_left": None,
            "window_top": None,
            "window_width": None,
            "window_height": None,
            "window_maximized": False,
            "auto_start": False,
            "window_opacity": 1.0,
            "background_image": None,
            "background_image_fit": "cover",
            **DEFAULT_COMPONENT_OPACITIES,
            "gpu_acceleration": platform.system() != "Darwin" or "arm" in (platform.machine() or "").lower(),
            "gpu_memory_limit": 8192,
            "gpu_device_id": 0,
            "gpu_enable_memory_arena": False,
            "onnx_cpu_threads": 0,
            "onnx_execution_mode": "sequential",
            "onnx_enable_model_cache": platform.system() == "Darwin" and "arm" in (platform.machine() or "").lower(),
        }

    @staticmethod
    def _sanitize_config(config: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
        """校验并修正配置中可能导致 UI 异常的值。

        老版本配置可能包含新版本不兼容的值（格式变更、类型不匹配等），
        此方法将无效值替换为默认值，防止启动白屏。
        """
        # theme_color: 必须是 #RRGGBB 格式
        tc = config.get("theme_color")
        if tc is not None and not (isinstance(tc, str) and re.match(r'^#[0-9A-Fa-f]{6}$', tc)):
            config["theme_color"] = defaults.get("theme_color", PRIMARY_COLOR)

        # theme_mode: 必须是已知值
        if config.get("theme_mode") not in ("system", "light", "dark"):
            config["theme_mode"] = "system"

        # window_opacity: 必须是 0~1 之间的数值
        try:
            op = float(config.get("window_opacity", 1.0))
            if not (0.1 <= op <= 1.0):
                op = 1.0
            config["window_opacity"] = op
        except (TypeError, ValueError):
            config["window_opacity"] = 1.0

        for key, default in DEFAULT_COMPONENT_OPACITIES.items():
            default = defaults.get(key, default)
            try:
                value = float(config.get(key, default))
                config[key] = min(1.0, max(0.0, value)) if math.isfinite(value) else default
            except (TypeError, ValueError):
                config[key] = default

        # font_family: 必须是字符串
        if not isinstance(config.get("font_family"), str) or not config["font_family"]:
            config["font_family"] = "System"

        # Apple Silicon macOS 旧版配置曾默认锁定 gpu_acceleration=False；若用户未手动改动过则自动升级开启 Metal/CoreML 加速
        if (
            platform.system() == "Darwin"
            and "arm" in (platform.machine() or "").lower()
            and not config.get("gpu_acceleration_user_set")
        ):
            config["gpu_acceleration"] = True
        if (
            platform.system() == "Darwin"
            and "arm" in (platform.machine() or "").lower()
            and not config.get("onnx_model_cache_user_set")
        ):
            config["onnx_enable_model_cache"] = True

        # window 尺寸: 必须是正数或 None
        for key in ("window_width", "window_height"):
            val = config.get(key)
            if val is not None:
                try:
                    val = float(val)
                    if val <= 0:
                        config[key] = None
                except (TypeError, ValueError):
                    config[key] = None

        return config

    def save_config(self) -> bool:
        """保存配置到加密文件。
        
        Returns:
            是否保存成功
        """
        with self._io_lock:
            try:
                self._encrypt_and_write(self.config, self.config_file)
                return True
            except Exception:
                return False
    
    # ------------------------------------------------------------------
    # 导入 / 导出（明文 JSON，供设置界面使用）
    # ------------------------------------------------------------------

    def export_config(self, path: Path) -> bool:
        """将当前配置导出为明文 JSON 文件。"""
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, ensure_ascii=False, indent=2)
            return True
        except Exception:
            return False

    _LOCAL_ONLY_KEYS = {"data_dir", "use_custom_dir"}

    def import_config(self, path: Path) -> bool:
        """从明文 JSON 文件导入配置并加密保存。

        数据存储路径等本机相关设置不会被覆盖。
        """
        try:
            with open(path, "r", encoding="utf-8") as f:
                imported: Dict[str, Any] = json.load(f)
            for key in self._LOCAL_ONLY_KEYS:
                if key in self.config:
                    imported[key] = self.config[key]
            self.config = imported
            ok = self.save_config()
            if ok and self._PROCESS_TEMP_BOUND:
                self.activate_process_temp_dir()
            return ok
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 公共接口（与旧版完全兼容）
    # ------------------------------------------------------------------

    def get_data_dir(self) -> Path:
        """获取数据目录。
        
        Returns:
            数据目录路径
        """
        data_dir_str: str = self.config.get("data_dir", str(self._get_default_data_dir()))
        data_dir: Path = Path(data_dir_str)
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir
    
    def get_models_dir(self) -> Path:
        """模型文件始终跟随设置中的数据存储目录。"""
        return self.get_data_dir() / "models"

    def set_data_dir(self, path: str, is_custom: bool = True) -> bool:
        """设置数据目录。
        
        Args:
            path: 目录路径
            is_custom: 是否为自定义目录
        
        Returns:
            是否设置成功
        """
        try:
            data_dir: Path = Path(path)
            if not data_dir.exists():
                data_dir.mkdir(parents=True, exist_ok=True)
            
            self.config["data_dir"] = str(data_dir)
            self.config["use_custom_dir"] = is_custom
            ok = self.save_config()
            if ok and self._PROCESS_TEMP_BOUND:
                self.activate_process_temp_dir()
            return ok
        except Exception:
            return False
    
    def check_data_exists(self, directory: Path = None) -> bool:
        """检查数据目录是否包含数据。
        
        Args:
            directory: 要检查的目录，默认为当前数据目录
        
        Returns:
            是否包含数据
        """
        if directory is None:
            directory = self.get_data_dir()
        
        if not directory.exists():
            return False
        
        try:
            items = list(directory.iterdir())
            significant_items = [
                item for item in items 
                if not item.name.startswith('.') and item.name != 'temp'
            ]
            return len(significant_items) > 0
        except Exception:
            return False
    
    def migrate_data(self, source_dir: Path, dest_dir: Path, progress_callback=None) -> tuple[bool, str]:
        """迁移数据从源目录到目标目录。
        
        Args:
            source_dir: 源数据目录
            dest_dir: 目标数据目录
            progress_callback: 进度回调函数 (current, total, message)
        
        Returns:
            (是否成功, 消息)
        """
        import shutil
        
        try:
            src_path = Path(source_dir)
            dst_path = Path(dest_dir)
            if not src_path.exists():
                return False, "源目录不存在"
            src_res = src_path.resolve()
            dst_res = dst_path.resolve()
            if src_res == dst_res:
                return False, "源目录与目标目录相同，无需迁移"
            if dst_res.is_relative_to(src_res):
                return False, "目标目录不能位于源目录内部"

            dst_path.mkdir(parents=True, exist_ok=True)

            skip_names = {self._CONFIG_FILENAME, self._LEGACY_FILENAME, ".vault_key"}
            items = [
                item for item in src_res.iterdir()
                if item.name not in skip_names
            ]

            total_items = len(items)

            if total_items == 0:
                return True, "没有需要迁移的数据"

            migrated_count = 0
            failed_items: list[str] = []

            for i, item in enumerate(items):
                try:
                    dest_item = dst_res / item.name

                    if progress_callback:
                        progress_callback(i, total_items, f"正在迁移: {item.name}")

                    if item.is_symlink():
                        if dest_item.exists() or dest_item.is_symlink():
                            if dest_item.is_dir() and not dest_item.is_symlink():
                                shutil.rmtree(dest_item)
                            else:
                                dest_item.unlink()
                        dest_item.symlink_to(os.readlink(item))
                    elif item.is_dir():
                        if dest_item.is_symlink():
                            dest_item.unlink()
                        elif dest_item.exists():
                            shutil.rmtree(dest_item)
                        shutil.copytree(item, dest_item, symlinks=True)
                    else:
                        if dest_item.is_symlink() or dest_item.is_file():
                            dest_item.unlink(missing_ok=True)
                        shutil.copy2(item, dest_item)

                    migrated_count += 1
                except Exception:
                    failed_items.append(item.name)
                    continue

            if progress_callback:
                progress_callback(total_items, total_items, "迁移完成" if not failed_items else "迁移部分失败")

            if failed_items:
                preview = "、".join(failed_items[:3])
                return False, f"部分数据迁移失败 ({migrated_count}/{total_items} 成功，失败项: {preview})"
            return True, f"迁移成功: {migrated_count} 项"

        except Exception as e:
            return False, f"迁移失败: {str(e)}"
    
    def reset_to_default_dir(self) -> bool:
        """重置为默认数据目录。
        
        Returns:
            是否重置成功
        """
        default_dir: Path = self._get_default_data_dir()
        return self.set_data_dir(str(default_dir), is_custom=False)
    
    def get_config_value(self, key: str, default: Any = None) -> Any:
        """获取配置值。
        
        Args:
            key: 配置键
            default: 默认值
        
        Returns:
            配置值
        """
        with self._io_lock:
            return self.config.get(key, default)
    
    def set_config_value(self, key: str, value: Any) -> bool:
        """设置配置值。
        
        Args:
            key: 配置键
            value: 配置值
        
        Returns:
            是否设置成功
        """
        with self._io_lock:
            self.config[key] = value
            return self.save_config()
    
    def record_tool_usage(self, tool_name: str) -> None:
        """记录工具使用次数。
        
        Args:
            tool_name: 工具名称
        """
        tool_usage_count = self.get_config_value("tool_usage_count", {})
        
        if tool_name not in tool_usage_count:
            tool_usage_count[tool_name] = 0
        
        tool_usage_count[tool_name] += 1
        
        self.set_config_value("tool_usage_count", tool_usage_count)
    
    def get_pinned_tools(self) -> list:
        """获取置顶工具列表。
        
        Returns:
            置顶工具ID列表
        """
        return self.get_config_value("pinned_tools", [])
    
    def pin_tool(self, tool_id: str) -> None:
        """置顶工具。
        
        Args:
            tool_id: 工具ID
        """
        pinned = self.get_pinned_tools()
        if tool_id not in pinned:
            pinned.insert(0, tool_id)
            self.set_config_value("pinned_tools", pinned)
    
    def unpin_tool(self, tool_id: str) -> None:
        """取消置顶工具。
        
        Args:
            tool_id: 工具ID
        """
        pinned = self.get_pinned_tools()
        if tool_id in pinned:
            pinned.remove(tool_id)
            self.set_config_value("pinned_tools", pinned)
    
    def is_tool_pinned(self, tool_id: str) -> bool:
        """检查工具是否已置顶。
        
        Args:
            tool_id: 工具ID
            
        Returns:
            是否已置顶
        """
        return tool_id in self.get_pinned_tools()

    def record_recent_tool(self, tool_id: str, max_items: int = 16) -> None:
        """记录最近打开的工具（按最近使用时间倒序去重）。"""
        tid = str(tool_id or "").strip()
        if not tid or "." not in tid:
            return
        recent = [str(x) for x in self.get_config_value("recent_tools", []) if x]
        if tid in recent:
            recent.remove(tid)
        recent.insert(0, tid)
        self.set_config_value("recent_tools", recent[: max(1, int(max_items))])

    def get_recent_tools(self, limit: int = 12) -> list[str]:
        """获取最近使用的 tool_id 列表（最新在前）。"""
        recent = [str(x) for x in self.get_config_value("recent_tools", []) if x]
        return recent[: max(0, int(limit))]
    
    def get_temp_dir(self) -> Path:
        """获取临时文件目录。
        
        Returns:
            临时文件目录路径
        """
        temp_dir: Path = self.get_data_dir() / "temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        return temp_dir

    def activate_process_temp_dir(self) -> Path:
        """将当前 Python 进程标准库 tempfile 默认目录绑定到设置中的 {data_dir}/temp。

        绑定后，所有工具与第三方库调用 tempfile.mkstemp / mkdtemp / NamedTemporaryFile /
        TemporaryDirectory / gettempdir 产生的中间缓存均统一落入用户设置的数据目录下，
        不再散落到系统盘 C:\\Temp 或 /var/folders。
        类 Unix 系统下若自定义目录字节长度超过 68 字节，自动通过 /tmp 短软链桥接，规避 macOS 104 字节 AF_UNIX sun_path 限制。
        """
        temp_dir = self.get_temp_dir().resolve()
        bind_str = str(temp_dir)
        if os.name != "nt" and len(bind_str.encode("utf-8")) > 68:
            try:
                uid = os.getuid() if hasattr(os, "getuid") else os.getpid()
                short_link = Path("/tmp") / f"mtools_tmp_{uid}"
                tmp_link = Path("/tmp") / f".mtools_tmp_{uid}.{os.getpid()}"
                tmp_link.unlink(missing_ok=True)
                tmp_link.symlink_to(temp_dir, target_is_directory=True)
                os.replace(tmp_link, short_link)
                if short_link.is_dir() and short_link.resolve() == temp_dir:
                    bind_str = str(short_link)
            except OSError:
                pass
        tempfile.tempdir = bind_str
        ConfigService._PROCESS_TEMP_BOUND = True
        ConfigService._BOUND_TEMP_DIR = temp_dir
        ConfigService._BOUND_DATA_DIR = self.get_data_dir().resolve()
        return temp_dir

    def cleanup_temp_dir(self, *, max_age_seconds: float = 0.0) -> Dict[str, int]:
        """自动清理 {data_dir}/temp 下的中间临时缓存文件与子目录。

        Args:
            max_age_seconds: 仅清理最后修改时间早于该秒数的条目；<= 0 时清理全部临时项（用于软件正常退出时自动释放）。
        """
        temp_dir = self.get_temp_dir()
        now = time.time()
        removed_count = 0
        freed_bytes = 0

        def _tree_stats(root: Path) -> tuple[int, float]:
            total_sz = 0
            newest_mtime = 0.0
            try:
                newest_mtime = root.stat().st_mtime
            except OSError:
                pass
            for dirpath, _, filenames in os.walk(root):
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    try:
                        if not fp.is_symlink():
                            st = fp.stat()
                            total_sz += st.st_size
                            if st.st_mtime > newest_mtime:
                                newest_mtime = st.st_mtime
                    except OSError:
                        pass
            return total_sz, newest_mtime

        try:
            children = list(temp_dir.iterdir())
        except OSError:
            return {"removed_count": 0, "freed_bytes": 0}

        for child in children:
            if child.name == ".DS_Store":
                continue
            is_protected_updater = child.name.startswith(self._PROTECTED_UPDATER_PREFIXES)
            effective_min_age = (
                max(86400.0, float(max_age_seconds))
                if is_protected_updater
                else float(max_age_seconds)
            )
            try:
                if child.is_symlink():
                    st = os.lstat(child)
                    sz, mtime = st.st_size, st.st_mtime
                    if effective_min_age > 0 and (now - mtime) < effective_min_age:
                        continue
                    child.unlink(missing_ok=True)
                elif child.is_dir():
                    sz, mtime = _tree_stats(child)
                    if effective_min_age > 0 and (now - mtime) < effective_min_age:
                        continue
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    st = os.lstat(child)
                    sz, mtime = st.st_size, st.st_mtime
                    if effective_min_age > 0 and (now - mtime) < effective_min_age:
                        continue
                    child.unlink(missing_ok=True)
                if not child.exists() and not child.is_symlink():
                    removed_count += 1
                    freed_bytes += sz
            except OSError:
                continue

        temp_dir.mkdir(parents=True, exist_ok=True)
        return {"removed_count": removed_count, "freed_bytes": freed_bytes}
    
    def get_output_dir(self) -> Path:
        """获取输出文件目录。
        
        Returns:
            输出文件目录路径
        """
        output_dir: Path = self.get_data_dir() / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir
