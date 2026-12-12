# -*- coding: utf-8 -*-
"""平台相关工具函数。"""

import sys
import subprocess
from pathlib import Path
from typing import Tuple, List, Dict, Optional


def get_windows_version() -> Tuple[int, int, int]:
    """获取 Windows 版本号。
    
    Returns:
        (major, minor, build) 版本号元组，非 Windows 返回 (0, 0, 0)
    """
    if sys.platform != "win32":
        return (0, 0, 0)
    
    try:
        version = sys.getwindowsversion()
        return (version.major, version.minor, version.build)
    except Exception:
        return (0, 0, 0)


def is_windows() -> bool:
    """检查是否为 Windows 系统。"""
    return sys.platform == "win32"


def is_windows_10_or_later() -> bool:
    """检查是否为 Windows 10 或更高版本。
    
    Windows 10 和 Windows 11 的 major 版本号都是 10。
    """
    if not is_windows():
        return False
    
    major, _, _ = get_windows_version()
    return major >= 10


def is_windows_11() -> bool:
    """检查是否为 Windows 11。
    
    Windows 11 的版本号为 10.0.22000 及以上。
    """
    if not is_windows():
        return False
    
    major, _, build = get_windows_version()
    return major >= 10 and build >= 22000


def is_macos() -> bool:
    """检查是否为 macOS 系统。"""
    return sys.platform == "darwin"


def is_linux() -> bool:
    """检查是否为 Linux 系统。"""
    return sys.platform.startswith("linux")


def supports_file_drop() -> bool:
    """检查当前系统是否支持文件拖放功能。
    
    支持 Windows 10/11 和 macOS。
    """
    return is_windows_10_or_later() or is_macos()


_CACHED_GPU_DEVICES: Optional[List[Dict[str, str]]] = None
_GPU_DEVICES_LOCK = __import__("threading").Lock()


def get_gpu_devices() -> List[Dict[str, str]]:
    """获取系统中所有 GPU 设备信息（带进程级缓存，避免重复拉起 WMI / PowerShell 阻塞 UI）。
    
    跨平台支持 Windows、macOS、Linux。
    
    Returns:
        GPU 设备列表，每个设备包含:
        - index: 设备索引
        - name: 设备名称
        - vendor: 厂商（NVIDIA/AMD/Intel/Apple 等）
    """
    global _CACHED_GPU_DEVICES
    if _CACHED_GPU_DEVICES is not None:
        return [dict(g) for g in _CACHED_GPU_DEVICES]

    with _GPU_DEVICES_LOCK:
        if _CACHED_GPU_DEVICES is not None:
            return [dict(g) for g in _CACHED_GPU_DEVICES]

        gpus: List[Dict[str, str]] = []
        if is_windows():
            gpus = _get_gpu_devices_windows()
        elif is_macos():
            gpus = _get_gpu_devices_macos()
        elif is_linux():
            gpus = _get_gpu_devices_linux()

        resolved = gpus if gpus else [{"index": 0, "name": "Unknown GPU", "vendor": "Unknown"}]
        _CACHED_GPU_DEVICES = resolved
        return [dict(g) for g in resolved]


def get_cuda_devices() -> List[Dict[str, str]]:
    """获取 CUDA 可见的 GPU 设备列表（仅 NVIDIA GPU）。
    
    使用 nvidia-smi 获取设备信息，确保 device_id 与 CUDA 一致。
    
    Returns:
        CUDA 设备列表，每个设备包含:
        - index: CUDA device_id
        - name: GPU 名称
        - vendor: "NVIDIA"
    """
    gpus = []
    
    # 使用 nvidia-smi 获取 CUDA 设备列表
    try:
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=index,name', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if is_windows() and hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
        )
        if result.returncode == 0 and result.stdout.strip():
            for line in result.stdout.strip().split('\n'):
                parts = line.split(', ')
                if len(parts) >= 2:
                    idx = int(parts[0].strip())
                    name = parts[1].strip()
                    gpus.append({
                        "index": idx,
                        "name": name,
                        "vendor": "NVIDIA",
                    })
            if gpus:
                return gpus
    except Exception:
        pass
    
    # 回退：从 WMI 过滤 NVIDIA GPU（顺序可能不准确）
    all_gpus = get_gpu_devices()
    nvidia_gpus = [g for g in all_gpus if g.get("vendor") == "NVIDIA"]
    for i, gpu in enumerate(nvidia_gpus):
        gpus.append({
            "index": i,
            "name": gpu["name"],
            "vendor": "NVIDIA",
        })
    
    return gpus


def _is_virtual_adapter(name: str) -> bool:
    """检查是否为虚拟显示适配器（应排除）。
    
    Args:
        name: GPU 名称
        
    Returns:
        True 表示是虚拟适配器，应排除
    """
    name_upper = name.upper()
    
    # 虚拟显示适配器关键词
    virtual_keywords = [
        "VIRTUAL",
        "REMOTE DESKTOP",
        "REMOTE DISPLAY",
        "BASIC DISPLAY",
        "MICROSOFT BASIC",
        "VMWARE",
        "VIRTUALBOX",
        "PARSEC",
        "SUNSHINE",
        "GAMEVIEWER",
        "SPACEDESK",
        "DUET",
        "SPLASHTOP",
        "ANYDESK",
        "ORAY",
        "TODESK",
        "IDD",  # Indirect Display Driver
    ]
    
    for keyword in virtual_keywords:
        if keyword in name_upper:
            return True
    
    return False


def _get_gpu_devices_windows() -> List[Dict[str, str]]:
    """Windows 平台获取 GPU 设备信息（优先零开销注册表与显式 CoInitialize WMI，避免冷启动 PowerShell 卡死 UI）。"""
    gpus = []
    all_adapters = []

    # 方法1: 直接读取 Windows 显示适配器注册表类（纯内存 <1ms，无 COM 线程套间冲突与杀软扫描延迟）
    try:
        import winreg
        display_cls = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, display_cls) as root_key:
            sub_count = winreg.QueryInfoKey(root_key)[0]
            for i in range(sub_count):
                sub_name = winreg.EnumKey(root_key, i)
                if not sub_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root_key, sub_name) as sub_key:
                        desc, _ = winreg.QueryValueEx(sub_key, "DriverDesc")
                        try:
                            provider, _ = winreg.QueryValueEx(sub_key, "ProviderName")
                        except OSError:
                            provider = ""
                        if desc:
                            vram_bytes = 0
                            for mem_key in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                                try:
                                    raw_mem, _ = winreg.QueryValueEx(sub_key, mem_key)
                                    if isinstance(raw_mem, int) and raw_mem > 0:
                                        vram_bytes = raw_mem
                                        break
                                    if isinstance(raw_mem, bytes) and len(raw_mem) >= 4:
                                        vram_bytes = int.from_bytes(
                                            raw_mem[:8] if len(raw_mem) >= 8 else raw_mem[:4],
                                            "little",
                                        )
                                        break
                                except OSError:
                                    pass
                            all_adapters.append({
                                "name": str(desc),
                                "vendor": _detect_vendor(str(desc), str(provider)),
                                "_vram_bytes": vram_bytes,
                            })
                except OSError:
                    continue
        if any(a.get("_vram_bytes", 0) > 0 for a in all_adapters):
            # 注册表子键按驱动安装先后编号（常使核显排在独显之前），按显存容量降序对齐 DXGI/DirectML 默认主卡顺序
            all_adapters.sort(key=lambda a: int(a.get("_vram_bytes", 0)), reverse=True)
    except Exception:
        pass

    # 方法2: 使用 WMI（子线程中必须显式 CoInitialize，否则 COM 未初始化会抛异常回退 PowerShell）
    if not all_adapters:
        co_inited = False
        try:
            try:
                import pythoncom
                pythoncom.CoInitialize()
                co_inited = True
            except Exception:
                pass
            import wmi
            c = wmi.WMI()
            for gpu in c.Win32_VideoController():
                name = gpu.Name or "Unknown GPU"
                all_adapters.append({
                    "name": name,
                    "vendor": _detect_vendor(name, gpu.AdapterCompatibility or ""),
                })
        except Exception:
            pass
        finally:
            if co_inited:
                try:
                    import pythoncom
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    # 方法3: 使用 PowerShell (-NoProfile) 作为最后兜底
    if not all_adapters:
        try:
            result = subprocess.run(
                [
                    "powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Get-CimInstance Win32_VideoController | Select-Object Name, AdapterCompatibility | ConvertTo-Json"
                ],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            )
            if result.returncode == 0 and result.stdout.strip():
                import json
                data = json.loads(result.stdout)
                if isinstance(data, dict):
                    data = [data]
                for gpu in data:
                    name = gpu.get("Name", "Unknown GPU")
                    vendor = _detect_vendor(name, gpu.get("AdapterCompatibility", ""))
                    all_adapters.append({
                        "name": name,
                        "vendor": vendor,
                    })
        except Exception:
            pass
    
    # 过滤掉虚拟适配器，重新分配索引
    for adapter in all_adapters:
        if not _is_virtual_adapter(adapter["name"]):
            gpus.append({
                "index": len(gpus),  # 使用过滤后的索引
                "name": adapter["name"],
                "vendor": adapter["vendor"],
            })
    
    return gpus


def _get_gpu_devices_macos() -> List[Dict[str, str]]:
    """macOS 平台获取 GPU 设备信息。"""
    gpus = []
    
    try:
        result = subprocess.run(
            ["system_profiler", "SPDisplaysDataType", "-json"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0 and result.stdout.strip():
            import json
            data = json.loads(result.stdout)
            for i, display in enumerate(data.get("SPDisplaysDataType", [])):
                name = display.get("sppci_model", "Unknown GPU")
                vendor = display.get("spdisplays_vendor", "")
                if not vendor:
                    vendor = "Apple" if "Apple" in name or "M1" in name or "M2" in name or "M3" in name else "Unknown"
                gpus.append({
                    "index": i,
                    "name": name,
                    "vendor": vendor,
                })
    except Exception:
        pass
    
    return gpus


def _get_gpu_devices_linux() -> List[Dict[str, str]]:
    """Linux 平台获取 GPU 设备信息。"""
    gpus = []
    
    try:
        result = subprocess.run(
            ["lspci", "-mm"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                # 过滤 VGA/Display/3D 控制器
                if "VGA" in line or "Display" in line or "3D" in line:
                    # lspci -mm 格式: slot "class" "vendor" "device" ...
                    parts = line.split('"')
                    if len(parts) >= 6:
                        vendor_str = parts[3] if len(parts) > 3 else ""
                        name = parts[5] if len(parts) > 5 else "Unknown GPU"
                        vendor = _detect_vendor(name, vendor_str)
                        gpus.append({
                            "index": len(gpus),
                            "name": name,
                            "vendor": vendor,
                        })
    except Exception:
        pass
    
    return gpus


def _detect_vendor(name: str, adapter_compatibility: str = "") -> str:
    """检测 GPU 厂商。"""
    name_upper = name.upper()
    compat_upper = adapter_compatibility.upper()
    
    if "NVIDIA" in name_upper or "NVIDIA" in compat_upper or "GEFORCE" in name_upper or "RTX" in name_upper or "GTX" in name_upper:
        return "NVIDIA"
    elif "AMD" in name_upper or "AMD" in compat_upper or "RADEON" in name_upper or "RX " in name_upper:
        return "AMD"
    elif "INTEL" in name_upper or "INTEL" in compat_upper or "UHD" in name_upper or "IRIS" in name_upper or "ARC" in name_upper:
        return "Intel"
    elif "APPLE" in name_upper or "M1" in name_upper or "M2" in name_upper or "M3" in name_upper:
        return "Apple"
    else:
        return adapter_compatibility if adapter_compatibility else "Unknown"


def get_available_compute_devices() -> Dict[str, List[Dict]]:
    """获取可用的计算设备信息（结合 ONNX Runtime Provider 和实际硬件）。
    
    Returns:
        包含以下键的字典:
        - cpu: CPU 信息
        - gpus: GPU 设备列表（带有可用的加速方式）
        - available_providers: ONNX Runtime 可用的 Provider 列表
        - recommended_provider: 推荐使用的 Provider
    """
    result = {
        "cpu": {"name": "CPU", "available": True},
        "gpus": [],
        "available_providers": [],
        "recommended_provider": "CPUExecutionProvider",
    }
    
    # 获取 ONNX Runtime 可用的 Providers
    try:
        import onnxruntime as ort
        result["available_providers"] = ort.get_available_providers()
    except ImportError:
        result["available_providers"] = ["CPUExecutionProvider"]
    
    # 获取实际的 GPU 设备
    gpus = get_gpu_devices()
    
    # 确定每个 GPU 可用的加速方式
    providers = result["available_providers"]
    
    for gpu in gpus:
        vendor = gpu["vendor"]
        gpu_info = {
            "index": gpu["index"],
            "name": gpu["name"],
            "vendor": vendor,
            "acceleration": [],
        }
        
        # 根据厂商和可用的 Provider 确定加速方式
        if vendor == "NVIDIA":
            if "CUDAExecutionProvider" in providers:
                gpu_info["acceleration"].append("CUDA")
            if "TensorrtExecutionProvider" in providers:
                gpu_info["acceleration"].append("TensorRT")
            if "DmlExecutionProvider" in providers:
                gpu_info["acceleration"].append("DirectML")
        elif vendor == "AMD":
            if "ROCMExecutionProvider" in providers:
                gpu_info["acceleration"].append("ROCm")
            if "DmlExecutionProvider" in providers:
                gpu_info["acceleration"].append("DirectML")
            if "MIGraphXExecutionProvider" in providers:
                gpu_info["acceleration"].append("MIGraphX")
        elif vendor == "Intel":
            if "OpenVINOExecutionProvider" in providers:
                gpu_info["acceleration"].append("OpenVINO")
            if "DmlExecutionProvider" in providers:
                gpu_info["acceleration"].append("DirectML")
        elif vendor == "Apple":
            if "CoreMLExecutionProvider" in providers:
                gpu_info["acceleration"].append("CoreML")
        else:
            # 未知厂商，尝试通用加速
            if "DmlExecutionProvider" in providers:
                gpu_info["acceleration"].append("DirectML")
        
        result["gpus"].append(gpu_info)
    
    # 确定推荐的 Provider
    if "CUDAExecutionProvider" in providers:
        result["recommended_provider"] = "CUDAExecutionProvider"
    elif "CoreMLExecutionProvider" in providers:
        result["recommended_provider"] = "CoreMLExecutionProvider"
    elif "DmlExecutionProvider" in providers:
        result["recommended_provider"] = "DmlExecutionProvider"
    elif "ROCMExecutionProvider" in providers:
        result["recommended_provider"] = "ROCMExecutionProvider"
    elif "OpenVINOExecutionProvider" in providers:
        result["recommended_provider"] = "OpenVINOExecutionProvider"
    
    return result


def get_real_executable_path():
    """获取真实的主程序可执行文件路径。

    在 ``flet build`` 打包的应用里，``sys.executable`` 指向的是
    serious_python 嵌入的 Python 解释器（例如 ``python312.exe``），而
    不是用户看到的 ``MTools.exe``。``sys.argv[0]`` 同理，指向内部
    入口脚本 ``.../flet/app/src/main.py``，也不可用。

    本函数返回当前进程真正的启动可执行文件路径，优先顺序：

    1. Windows: ``GetModuleFileNameW(NULL)`` 直接向内核取当前进程 exe
    2. macOS: ``NSBundle.mainBundle().executablePath``
    3. ``SERIOUS_PYTHON_SITE_PACKAGES`` 的父目录下第一个非 python/flet 的 ``.exe``
    4. 兜底返回 ``Path(sys.executable)``

    Returns:
        Path: 真实的 exe 路径（在打包/开发环境下都尽量返回合理值）
    """
    from pathlib import Path
    import os

    # 方式 1: Windows API 直接取当前进程 exe
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            GetModuleFileNameW = kernel32.GetModuleFileNameW
            GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
            GetModuleFileNameW.restype = wintypes.DWORD

            # 使用 32K 缓冲以支持长路径，避免 MAX_PATH 限制
            buf = ctypes.create_unicode_buffer(32768)
            length = GetModuleFileNameW(None, buf, len(buf))
            if length > 0:
                p = Path(buf.value)
                if p.exists():
                    return p
        except Exception:
            pass

    # 方式 2: macOS NSBundle
    if sys.platform == "darwin":
        try:
            from Foundation import NSBundle  # type: ignore
            exe = NSBundle.mainBundle().executablePath()
            if exe:
                p = Path(str(exe))
                if p.exists():
                    return p
        except Exception:
            pass

    # 方式 2b: Linux /proc/self/exe（仅当指向非裸 python 解释器时采用）
    if sys.platform.startswith("linux"):
        try:
            proc_exe = Path("/proc/self/exe").resolve()
            if proc_exe.exists() and not proc_exe.name.lower().startswith("python"):
                return proc_exe
        except Exception:
            pass

    # 方式 3: serious_python 环境变量兜底
    sp = os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES")
    if sp:
        app_root = Path(sp).parent
        if app_root.is_dir():
            # 排除 python 解释器、flet runtime 等已知非主程序可执行文件
            excluded = {
                "python.exe", "pythonw.exe", "python3.exe", "python312.exe",
                "python311.exe", "python310.exe",
                "flet.exe", "fletd.exe",
            }
            try:
                for candidate in sorted(app_root.glob("*.exe")):
                    if candidate.name.lower() not in excluded:
                        return candidate
            except Exception:
                pass

    # 方式 4: 兜底
    return Path(sys.executable)


def is_admin() -> bool:
    """检测当前程序是否以管理员/root 身份运行。
    
    Returns:
        True 如果是管理员/root 权限，False 否则
    """
    import os
    
    try:
        if sys.platform == "win32":
            # Windows: 使用 ctypes 调用 Windows API
            import ctypes
            return ctypes.windll.shell32.IsUserAnAdmin() != 0
        else:
            # Linux/macOS: 检测是否是 root 用户
            return os.getuid() == 0
    except Exception:
        return False


_RELAUNCH_STRIP_ENV_PREFIXES = (
    "FLET_",
    "SERIOUS_PYTHON_",
    "_MEI",
    "PYINSTALLER_",
    "NUITKA_",
)

_RELAUNCH_STRIP_ENV_KEYS = {
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONEXECUTABLE",
    "PYTHONINSPECT",
    "PYTHONNOUSERSITE",
    "PYTHONUTF8",
    "PYTHONDONTWRITEBYTECODE",
    "VIRTUAL_ENV",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
    "__PYVENV_LAUNCHER__",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "__AUTHORIZATION",
    "_BASH_IMPLICIT_DASH_PEE",
    "ORT_DISABLE_LOGGING",
    "ORT_LOG_LEVEL",
}


def build_clean_relaunch_env(base_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """构建供子进程/更新脚本拉起新版 MTools 使用的干净环境变量字典。

    关键原因：Flet 1.0.5 生产运行时（main.dart / native_runtime.dart）使用
    ``putIfAbsent("FLET_DART_BRIDGE_PORT", ...)`` 等方式注入进程内 FFI 通信端口与资源目录。
    若自动更新或提权重启的子进程继承了旧进程的 ``FLET_DART_BRIDGE_PORT``、
    ``FLET_DART_BRIDGE_EXIT_PORT``、``SERIOUS_PYTHON_*``、``PYTHONHOME`` 等变量，
    新启动的主程序会复用已失效的旧进程端口导致界面永远无法唤醒。
    """
    import os

    src = os.environ if base_env is None else base_env
    cleaned: Dict[str, str] = {}
    for k, v in src.items():
        ku = k.upper()
        if ku in _RELAUNCH_STRIP_ENV_KEYS:
            continue
        if any(ku.startswith(prefix) for prefix in _RELAUNCH_STRIP_ENV_PREFIXES):
            continue
        cleaned[k] = v
    return cleaned


def request_admin_restart() -> bool:
    """请求以管理员身份重新启动程序。

    Windows: 通过 UAC 提权重启（启动前临时剥离 FLET_*/SERIOUS_PYTHON_* 环境变量，防止新进程继承失效端口）。
    macOS: 通过 osascript 以管理员权限重新打开 .app。

    Returns:
        True 如果成功请求重启（程序将退出），False 如果失败或用户取消
    """
    if sys.platform == "darwin":
        return _request_admin_restart_macos()
    if sys.platform != "win32":
        return False

    import os
    removed_env: Dict[str, str] = {}
    try:
        import ctypes

        # 在 flet build 环境下 sys.executable 指向嵌入的 python.exe，不是
        # 用户看到的 MTools.exe。必须拿到真实的主程序 exe，UAC 重启才会
        # 启动 MTools 本身而不是一个裸的 python 解释器。
        exe_path = get_real_executable_path()
        executable = str(exe_path)

        # 打包环境下直接以可执行文件重启，不传任何参数（flet build 下
        # sys.argv 是内部 .py 入口路径，传给 exe 反而会让它尝试把脚本
        # 路径当作参数解析，失败）。
        is_packaged = (
            getattr(sys, 'frozen', False)
            or os.environ.get("FLET_ASSETS_DIR")
            or os.environ.get("FLET_APP_CONSOLE")
            or os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES")
            or exe_path.suffix.lower() == '.exe'
        )
        if is_packaged:
            params = ''
        else:
            # 开发环境：保留原有行为
            params = ' '.join(sys.argv) if getattr(sys, 'argv', None) else ''

        # 工作目录指向 exe 所在目录，避免 cwd 继承到 FLET_APP_STORAGE_DATA
        working_dir = str(exe_path.parent) if exe_path.parent.exists() else None

        # ShellExecuteW 会继承当前进程环境块，必须在调用前剥离 FLET_*/SERIOUS_PYTHON_* 等运行时变量
        clean_keys = set(build_clean_relaunch_env(dict(os.environ)).keys())
        for k in list(os.environ.keys()):
            if k not in clean_keys:
                removed_env[k] = os.environ.pop(k)

        # 使用 ShellExecuteW 请求提权运行
        # 参数: hwnd, operation, file, params, directory, show
        ret = ctypes.windll.shell32.ShellExecuteW(
            None,           # 父窗口句柄
            "runas",        # 请求管理员权限
            executable,     # 可执行文件
            params,         # 参数
            working_dir,    # 工作目录
            1               # SW_SHOWNORMAL
        )

        # ShellExecuteW 返回值 > 32 表示成功
        if ret > 32:
            os._exit(0)
            return True

        # 用户取消 UAC 或启动失败：恢复原进程环境变量
        os.environ.update(removed_env)
        return False

    except Exception:
        if removed_env:
            os.environ.update(removed_env)
        return False


def _request_admin_restart_macos() -> bool:
    """macOS: 通过 osascript 以管理员权限重新打开 .app bundle。"""
    import os
    import subprocess
    from pathlib import Path

    try:
        # 找到 .app bundle 路径
        try:
            from Foundation import NSBundle
            bundle = NSBundle.mainBundle().bundlePath()
            if bundle and bundle.endswith(".app"):
                app_path = bundle
            else:
                raise ValueError("NSBundle 未返回有效 .app 路径")
        except Exception:
            app_path = None
            for parent in Path(sys.executable).resolve().parents:
                if parent.suffix == ".app":
                    app_path = str(parent)
                    break

        if not app_path:
            return False

        subprocess.Popen(
            [
                'osascript', '-e',
                f'do shell script "/usr/bin/open -n \\"{app_path}\\"" '
                f'with administrator privileges',
            ],
            start_new_session=True,
            env=build_clean_relaunch_env(),
        )

        os._exit(0)
        return True
    except Exception:
        return False


def resolve_macos_app_bundle_path() -> Optional[Path]:
    """在 macOS 打包环境下解析当前 .app bundle 根目录；源码开发态返回 None。"""
    if sys.platform != "darwin":
        return None
    import os

    try:
        from Foundation import NSBundle

        bundle = NSBundle.mainBundle().bundlePath()
        if bundle and str(bundle).endswith(".app"):
            bp = Path(str(bundle))
            if bp.is_dir():
                return bp
    except Exception:
        pass

    probe_paths = [Path(sys.executable)]
    assets_env = os.environ.get("FLET_ASSETS_DIR")
    if assets_env:
        probe_paths.append(Path(assets_env))

    for probe in probe_paths:
        try:
            for parent in probe.resolve().parents:
                if parent.suffix == ".app" and (parent / "Contents" / "Info.plist").is_file():
                    return parent
        except Exception:
            continue
    return None


def refresh_macos_launch_services_icon_async() -> None:
    """在 macOS 打包版后台静默刷新当前 .app 的 LaunchServices 注册，防止升级后 Dock/Finder 残留旧图标缓存。"""
    if sys.platform != "darwin":
        return
    bundle_path = resolve_macos_app_bundle_path()
    if bundle_path is None:
        return
    lsregister = Path(
        "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    )
    if not lsregister.is_file():
        return

    import threading

    def _worker() -> None:
        try:
            subprocess.run(
                [str(lsregister), "-f", str(bundle_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except Exception:
            pass

    threading.Thread(target=_worker, name="MToolsMacIconRefresh", daemon=True).start()


def relaunch_clean_app_once(*, exit_current: bool = True) -> bool:
    """当检测到旧版（<= v0.2.20）更新脚本泄漏了失效的 FLET_DART_BRIDGE_PORT 导致首屏握手超时时，
    自动清洗运行时环境变量并重拉起一次全新主进程，实现跨旧版升级无感自愈。

    通过 ``MTOOLS_BRIDGE_RECOVERED=1`` 单次熔断标记确保绝不会发生递归重启循环。
    """
    import os

    if os.environ.get("MTOOLS_BRIDGE_RECOVERED") == "1":
        return False
    if not os.environ.get("FLET_DART_BRIDGE_PORT"):
        return False

    is_packaged = bool(
        getattr(sys, "frozen", False)
        or os.environ.get("FLET_ASSETS_DIR")
        or os.environ.get("FLET_APP_CONSOLE")
        or os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES")
        or os.environ.get("FLET_PLATFORM")
    )
    if not is_packaged:
        return False

    clean_env = build_clean_relaunch_env()
    clean_env["MTOOLS_BRIDGE_RECOVERED"] = "1"

    try:
        if sys.platform == "darwin":
            bundle_path = resolve_macos_app_bundle_path()
            if bundle_path is None or not bundle_path.is_dir():
                return False
            subprocess.Popen(
                ["/usr/bin/open", "-n", str(bundle_path)],
                cwd=str(Path.home()),
                env=clean_env,
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif sys.platform == "win32":
            exe_path = get_real_executable_path()
            if not exe_path.is_file():
                return False
            flags = 0
            if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                flags |= subprocess.CREATE_NEW_PROCESS_GROUP
            if hasattr(subprocess, "DETACHED_PROCESS"):
                flags |= subprocess.DETACHED_PROCESS
            popen_kwargs: Dict[str, object] = {
                "cwd": str(exe_path.parent),
                "env": clean_env,
                "close_fds": True,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if flags:
                popen_kwargs["creationflags"] = flags
            subprocess.Popen([str(exe_path)], **popen_kwargs)
        else:
            exe_path = get_real_executable_path()
            if not exe_path.is_file():
                return False
            subprocess.Popen(
                [str(exe_path)],
                cwd=str(exe_path.parent),
                env=clean_env,
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        if exit_current:
            os._exit(0)
        return True
    except Exception:
        return False
