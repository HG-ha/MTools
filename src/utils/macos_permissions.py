# -*- coding: utf-8 -*-
"""macOS 系统权限检测、授权请求与宿主进程诊断辅助模块。

集中管理 MTools 在 macOS 上涉及的全部 TCC 隐私与系统权限：
1. 屏幕录制（ScreenCapture）：屏幕录制工具、OCR 截图识别、OCR 截图翻译；
2. 辅助功能 / 事件注入（Accessibility + PostEvent）：剪贴板浮窗「选中自动粘贴 ⌘+V」
   （全局呼出快捷键、浮窗本身、拖动与图文复制均免权限）；
3. 麦克风（Microphone / AVFoundation）：屏幕录制「录制麦克风」音频采集；
4. 自动化（Automation / AppleEvents）：远程主机管理外部 Terminal/iTerm SSH、Docker 外部容器终端；
5. 本地网络（LocalNetwork，macOS 15+）：局域网快传、静态服务器、FTP/TFTP、反向代理、端口扫描、SSH/VNC、本地 AI 网关；
6. 文件与文件夹 / 完全磁盘访问（Files & Folders / Full Disk Access，可选）：磁盘空间分析、文件夹监控扫描受保护系统目录；
7. 桌面通知（Notifications）：定时提醒系统通知中心横幅（未开启时右上角无焦点悬浮提醒卡仍免权限可用）；
8. 登录项（Login Items）：开机自启动后台项目。

所有被动状态检测（is_* / get_*_status）均保证不会在打开设置页时意外触发系统弹窗；
仅在用户主动点击「请求授权」或触发对应功能时调用主动授权 API。
非 macOS 平台（Windows / Linux）下所有检测接口安全返回 True / 降级无副作用。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import threading
from typing import Any, Optional

from utils.logger import logger

MTOOLS_BUNDLE_ID = "com.hgha.mtools"

TCC_SERVICE_MAP: dict[str, str] = {
    "accessibility": "Accessibility",
    "screen_recording": "ScreenCapture",
    "microphone": "Microphone",
    "camera": "Camera",
    "automation": "AppleEvents",
    "full_disk_access": "SystemPolicyAllFiles",
    "all": "All",
}

PRIVACY_URLS: dict[str, str] = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "camera": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "local_network": "x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork",
    "files_and_folders": "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders",
    "full_disk_access": "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
    "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "notifications": "x-apple.systempreferences:com.apple.preference.notifications",
    "login_items": "x-apple.systempreferences:com.apple.LoginItems-Settings.extension",
}


def is_macos() -> bool:
    return sys.platform == "darwin"


def _load_framework(name: str):
    lib_path = ctypes.util.find_library(name)
    if not lib_path:
        return None
    try:
        return ctypes.cdll.LoadLibrary(lib_path)
    except Exception:
        return None


# ── 1. 辅助功能 / 事件发送（自动粘贴 ⌘+V） ─────────────────────────


def is_accessibility_trusted() -> bool:
    """检查当前进程是否已获得 macOS「辅助功能」权限（AXIsProcessTrusted）。"""
    if not is_macos():
        return True
    try:
        lib = _load_framework("ApplicationServices")
        if lib is None:
            return False
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        lib.AXIsProcessTrusted.argtypes = []
        return bool(lib.AXIsProcessTrusted())
    except Exception as ex:
        logger.debug(f"检查 AXIsProcessTrusted 失败: {ex}")
        return False


def is_post_event_granted() -> bool:
    """检查当前进程是否允许向 HID 事件流发送合成键盘事件（CGPreflightPostEventAccess）。"""
    if not is_macos():
        return True
    try:
        from Quartz import CGPreflightPostEventAccess  # type: ignore

        return bool(CGPreflightPostEventAccess())
    except Exception:
        pass
    try:
        cg = _load_framework("CoreGraphics") or _load_framework("ApplicationServices")
        if cg is not None and hasattr(cg, "CGPreflightPostEventAccess"):
            cg.CGPreflightPostEventAccess.restype = ctypes.c_bool
            cg.CGPreflightPostEventAccess.argtypes = []
            return bool(cg.CGPreflightPostEventAccess())
    except Exception as ex:
        logger.debug(f"检查 CGPreflightPostEventAccess 失败: {ex}")
    return is_accessibility_trusted()


def can_auto_paste_macos() -> bool:
    """检查当前进程在 macOS 上是否可真实向其他应用模拟 ⌘+V 自动粘贴。"""
    if not is_macos():
        return True
    return bool(is_accessibility_trusted() and is_post_event_granted())


def _prompt_ax_trusted_with_options() -> Optional[bool]:
    """使用纯 CoreFoundation CFDictionaryCreate 调用 AXIsProcessTrustedWithOptions({Prompt: True})。"""
    cf = _load_framework("CoreFoundation")
    app = _load_framework("ApplicationServices")
    if cf is None or app is None:
        return None
    cfd = None
    try:
        k_prompt = ctypes.c_void_p.in_dll(app, "kAXTrustedCheckOptionPrompt")
        k_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        k_key_cb = ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        k_val_cb = ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")

        cf.CFDictionaryCreate.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        app.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        app.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool

        keys = (ctypes.c_void_p * 1)(k_prompt.value)
        vals = (ctypes.c_void_p * 1)(k_true.value)
        cfd = cf.CFDictionaryCreate(
            None, keys, vals, 1, ctypes.byref(k_key_cb), ctypes.byref(k_val_cb)
        )
        if not cfd:
            return None
        return bool(app.AXIsProcessTrustedWithOptions(cfd))
    except Exception as ex:
        logger.debug(f"调用 AXIsProcessTrustedWithOptions 失败: {ex}")
        return None
    finally:
        if cfd:
            try:
                cf.CFRelease(cfd)
            except Exception:
                pass


def _request_post_event_access() -> Optional[bool]:
    """触发 macOS PostEvent TCC 授权请求（CGRequestPostEventAccess）。"""
    try:
        from Quartz import CGRequestPostEventAccess  # type: ignore

        return bool(CGRequestPostEventAccess())
    except Exception:
        pass
    try:
        cg = _load_framework("CoreGraphics") or _load_framework("ApplicationServices")
        if cg is not None and hasattr(cg, "CGRequestPostEventAccess"):
            cg.CGRequestPostEventAccess.restype = ctypes.c_bool
            cg.CGRequestPostEventAccess.argtypes = []
            return bool(cg.CGRequestPostEventAccess())
    except Exception as ex:
        logger.debug(f"调用 CGRequestPostEventAccess 失败: {ex}")
    return None


def request_accessibility_permission(*, open_settings: bool = True) -> bool:
    """触发 macOS 辅助功能与事件注入授权流程（同时调用 CGRequestPostEventAccess 与 AXIsProcessTrustedWithOptions）。"""
    if not is_macos():
        return True
    if can_auto_paste_macos():
        return True

    _request_post_event_access()
    _prompt_ax_trusted_with_options()

    if can_auto_paste_macos():
        return True
    if open_settings:
        open_system_privacy_pane("accessibility")
    return can_auto_paste_macos()


# ── 2. 屏幕录制（录屏 / OCR 截图 / 截图翻译） ──────────────────────


def is_screen_recording_granted() -> bool:
    """检查当前进程是否已获得 macOS「屏幕录制」权限（CGPreflightScreenCaptureAccess）。"""
    if not is_macos():
        return True
    try:
        from Quartz.CoreGraphics import CGPreflightScreenCaptureAccess  # type: ignore

        return bool(CGPreflightScreenCaptureAccess())
    except Exception:
        pass
    try:
        cg = _load_framework("CoreGraphics")
        if cg is not None and hasattr(cg, "CGPreflightScreenCaptureAccess"):
            cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
            cg.CGPreflightScreenCaptureAccess.argtypes = []
            return bool(cg.CGPreflightScreenCaptureAccess())
    except Exception as ex:
        logger.debug(f"检查 CGPreflightScreenCaptureAccess 失败: {ex}")
    return True


def request_screen_recording_permission(*, open_settings: bool = True) -> bool:
    """触发 macOS「屏幕录制」系统授权弹窗并可选直达系统设置页。"""
    if not is_macos():
        return True
    if is_screen_recording_granted():
        return True
    try:
        from Quartz.CoreGraphics import CGRequestScreenCaptureAccess  # type: ignore

        CGRequestScreenCaptureAccess()
    except Exception:
        try:
            cg = _load_framework("CoreGraphics")
            if cg is not None and hasattr(cg, "CGRequestScreenCaptureAccess"):
                cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
                cg.CGRequestScreenCaptureAccess.argtypes = []
                cg.CGRequestScreenCaptureAccess()
        except Exception as ex:
            logger.debug(f"调用 CGRequestScreenCaptureAccess 失败: {ex}")

    if is_screen_recording_granted():
        return True
    if open_settings:
        open_system_privacy_pane("screen_recording")
    return is_screen_recording_granted()


# ── 3. 麦克风（屏幕录制采集麦克风音频） ────────────────────────────


_AV_CAPTURE_METADATA_REGISTERED = False


def _get_av_capture_device_cls():
    """懒加载 macOS AVFoundation.framework 中的 AVCaptureDevice 并注册 Block 回调签名（零额外三方依赖）。"""
    global _AV_CAPTURE_METADATA_REGISTERED
    try:
        import objc
        from Foundation import NSBundle

        bundle = NSBundle.bundleWithPath_("/System/Library/Frameworks/AVFoundation.framework")
        if bundle is not None:
            bundle.load()
        if not _AV_CAPTURE_METADATA_REGISTERED:
            objc.registerMetaDataForSelector(
                b"AVCaptureDevice",
                b"requestAccessForMediaType:completionHandler:",
                {
                    "arguments": {
                        3: {
                            "callable": {
                                "retval": {"type": b"v"},
                                "arguments": {
                                    0: {"type": b"^v"},
                                    1: {"type": objc._C_NSBOOL},
                                },
                            }
                        }
                    }
                },
            )
            _AV_CAPTURE_METADATA_REGISTERED = True
        return objc.lookUpClass("AVCaptureDevice")
    except Exception as ex:
        logger.debug(f"加载 AVFoundation AVCaptureDevice 失败: {ex}")
        return None


def get_microphone_status() -> str:
    """被动查询 macOS 麦克风权限状态（不触发系统弹窗）。

    返回: "authorized" | "not_determined" | "denied" | "restricted" | "unknown"
    """
    if not is_macos():
        return "authorized"
    cls = _get_av_capture_device_cls()
    if cls is None:
        return "unknown"
    try:
        # AVAuthorizationStatus: 0=NotDetermined, 1=Restricted, 2=Denied, 3=Authorized
        code = int(cls.authorizationStatusForMediaType_("soun"))
        return {
            0: "not_determined",
            1: "restricted",
            2: "denied",
            3: "authorized",
        }.get(code, "unknown")
    except Exception as ex:
        logger.debug(f"查询麦克风权限状态失败: {ex}")
        return "unknown"


def is_microphone_granted() -> bool:
    """返回当前进程是否已获 macOS「麦克风」权限。"""
    if not is_macos():
        return True
    st = get_microphone_status()
    return st == "authorized"


def request_microphone_permission(*, open_settings: bool = True, wait_seconds: float = 15.0) -> bool:
    """请求 macOS「麦克风」权限（未询问时触发系统弹窗，已拒绝时直达系统设置）。"""
    if not is_macos():
        return True
    st = get_microphone_status()
    if st == "authorized":
        return True

    if st == "not_determined":
        cls = _get_av_capture_device_cls()
        if cls is not None:
            done = threading.Event()
            granted_box = [False]

            def _handler(ok: bool) -> None:
                granted_box[0] = bool(ok)
                done.set()

            try:
                cls.requestAccessForMediaType_completionHandler_("soun", _handler)
                done.wait(timeout=max(0.5, float(wait_seconds)))
                if granted_box[0]:
                    return True
            except Exception as ex:
                logger.debug(f"调用 AVCaptureDevice 请求麦克风权限失败: {ex}")

    if open_settings and not is_microphone_granted():
        open_system_privacy_pane("microphone")
    return is_microphone_granted()


def get_camera_status() -> str:
    """被动查询 macOS 摄像头权限状态（不触发系统弹窗）。

    返回: "authorized" | "not_determined" | "denied" | "restricted" | "unknown"
    """
    if not is_macos():
        return "authorized"
    cls = _get_av_capture_device_cls()
    if cls is None:
        return "unknown"
    try:
        code = int(cls.authorizationStatusForMediaType_("vide"))
        return {
            0: "not_determined",
            1: "restricted",
            2: "denied",
            3: "authorized",
        }.get(code, "unknown")
    except Exception as ex:
        logger.debug(f"查询摄像头权限状态失败: {ex}")
        return "unknown"


def is_camera_granted() -> bool:
    """返回当前进程是否已获 macOS「摄像头」权限。"""
    if not is_macos():
        return True
    return get_camera_status() == "authorized"


def request_camera_permission(*, open_settings: bool = True, wait_seconds: float = 15.0) -> bool:
    """请求 macOS「摄像头」权限（未询问时触发系统原生授权弹窗，已拒绝时可直达系统隐私设置）。"""
    if not is_macos():
        return True
    st = get_camera_status()
    if st == "authorized":
        return True

    if st == "not_determined":
        cls = _get_av_capture_device_cls()
        if cls is not None:
            done = threading.Event()
            granted_box = [False]

            def _handler(ok: bool) -> None:
                granted_box[0] = bool(ok)
                done.set()

            try:
                cls.requestAccessForMediaType_completionHandler_("vide", _handler)
                done.wait(timeout=max(0.5, float(wait_seconds)))
                if granted_box[0]:
                    return True
            except Exception as ex:
                logger.debug(f"调用 AVCaptureDevice 请求摄像头权限失败: {ex}")

    if open_settings and not is_camera_granted():
        open_system_privacy_pane("camera")
    return is_camera_granted()


# ── 4. 自动化（控制 Terminal / iTerm2 等外部应用） ─────────────────


def _determine_automation_permission(bundle_id: str = "com.apple.Terminal", *, ask_user: bool = False) -> str:
    """查询或主动请求对指定目标应用的 AppleEvents 自动化权限。"""
    if not is_macos():
        return "authorized"
    ae_path = "/System/Library/Frameworks/CoreServices.framework/Frameworks/AE.framework/AE"
    try:
        ae = ctypes.cdll.LoadLibrary(ae_path)

        class AEDesc(ctypes.Structure):
            _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]

        ae.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_long, ctypes.POINTER(AEDesc)]
        ae.AECreateDesc.restype = ctypes.c_int32
        ae.AEDisposeDesc.argtypes = [ctypes.POINTER(AEDesc)]
        ae.AEDisposeDesc.restype = ctypes.c_int32
        ae.AEDeterminePermissionToAutomateTarget.argtypes = [
            ctypes.POINTER(AEDesc),
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_bool,
        ]
        ae.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32

        type_bundle_id = 0x62756E64  # 'bund'
        type_wildcard = 0x2A2A2A2A   # '****'
        desc = AEDesc()
        bid = bundle_id.encode("utf-8")
        if ae.AECreateDesc(type_bundle_id, bid, len(bid), ctypes.byref(desc)) != 0:
            return "unknown"
        try:
            code = int(
                ae.AEDeterminePermissionToAutomateTarget(
                    ctypes.byref(desc), type_wildcard, type_wildcard, bool(ask_user)
                )
            )
        finally:
            ae.AEDisposeDesc(ctypes.byref(desc))

        if code == 0:
            return "authorized"
        if code == -1743:  # errAEEventNotPermitted
            return "denied"
        if code == -1744:  # errAEEventWouldRequireUserConsent
            return "not_determined"
        if code == -600:  # procNotFound (目标应用当前未启动)
            return "on_demand"
        return "unknown"
    except Exception as ex:
        logger.debug(f"检测自动化权限失败 ({bundle_id}, ask_user={ask_user}): {ex}")
        return "unknown"


def get_automation_status(bundle_id: str = "com.apple.Terminal") -> str:
    """被动检测对指定目标应用的 AppleEvents 自动化权限（askUserIfNeeded=False，绝不弹窗）。

    返回: "authorized" | "denied" | "not_determined" | "on_demand" | "unknown"
    """
    return _determine_automation_permission(bundle_id, ask_user=False)


def request_automation_permission(
    bundle_id: str = "com.apple.Terminal",
    *,
    open_settings: bool = True,
) -> bool:
    """主动触发 macOS「自动化」系统授权弹窗（使应用注册进系统隐私列表），若已拒绝则跳转系统设置。"""
    if not is_macos():
        return True
    st = get_automation_status(bundle_id)
    if st == "authorized":
        return True

    if st == "on_demand":
        # 目标应用尚未运行时 AEDeterminePermissionToAutomateTarget 返回 -600 无法弹窗；
        # 以无焦点后台隐藏方式 (-g -j) 预热目标进程后再发起授权请求，不抢占用户当前窗口焦点。
        try:
            subprocess.run(
                ["open", "-g", "-j", "-b", bundle_id],
                capture_output=True,
                timeout=3.5,
            )
            import time as _time

            for _ in range(10):
                _time.sleep(0.15)
                st = get_automation_status(bundle_id)
                if st != "on_demand":
                    break
        except Exception as ex:
            logger.debug(f"后台预热自动化目标应用失败 ({bundle_id}): {ex}")

    if st in ("not_determined", "unknown"):
        st = _determine_automation_permission(bundle_id, ask_user=True)
        if st == "authorized":
            return True

    if open_settings and st != "authorized":
        open_system_privacy_pane("automation")
    return get_automation_status(bundle_id) == "authorized"


def is_automation_error(stderr_text: str) -> bool:
    """判断 AppleScript / osascript 输出是否因缺少 macOS「自动化」权限（-1743）而失败。"""
    low = (stderr_text or "").lower()
    return (
        "-1743" in low
        or "not authorized to send apple events" in low
        or "not permitted to send apple events" in low
    )


# ── 5. 完全磁盘访问（可选，仅扫描受保护系统目录需要） ──────────────


def is_full_disk_access_granted() -> bool:
    """被动探测是否具备 macOS「完全磁盘访问权限」（绝不触发桌面/文稿 TCC 弹窗）。"""
    if not is_macos():
        return True
    probes = (
        "/Library/Application Support/com.apple.TCC/TCC.db",
        os.path.expanduser("~/Library/Safari/Bookmarks.plist"),
        os.path.expanduser("~/Library/Safari"),
    )
    for target in probes:
        if not os.path.exists(target):
            continue
        try:
            if os.path.isdir(target):
                os.listdir(target)
            else:
                with open(target, "rb") as f:
                    f.read(1)
            return True
        except PermissionError:
            return False
        except OSError:
            continue
    return False


# ── 统一面板跳转、授权分发与宿主诊断 ──────────────────────────────


def open_system_privacy_pane(pane: str) -> bool:
    """打开指定的 macOS 系统设置隐私与安全性/通知/登录项面板。"""
    if not is_macos():
        return False
    url = PRIVACY_URLS.get(pane)
    if not url:
        return False
    try:
        subprocess.Popen(
            ["open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as ex:
        logger.debug(f"打开 macOS 系统设置面板失败 ({pane}): {ex}")
        return False


def request_macos_permission(key: str, *, open_settings: bool = True) -> Optional[bool]:
    """根据权限键统一执行主动请求授权或打开对应系统设置面板。"""
    if not is_macos():
        return True
    if key == "accessibility":
        return request_accessibility_permission(open_settings=open_settings)
    if key == "screen_recording":
        return request_screen_recording_permission(open_settings=open_settings)
    if key == "camera":
        return request_camera_permission(open_settings=open_settings)
    if key == "microphone":
        return request_microphone_permission(open_settings=open_settings)
    if key == "automation":
        return request_automation_permission(open_settings=open_settings)
    if key in PRIVACY_URLS:
        if open_settings:
            open_system_privacy_pane(key)
        if key == "full_disk_access":
            return is_full_disk_access_granted()
        return None
    return None


def bundle_declares_usage_description(info_key: str) -> bool:
    """检查当前打包 .app 的 Info.plist 是否已声明指定的隐私权限描述键（源码模式默认返回 True）。"""
    if not is_macos():
        return True
    info = get_responsible_app_info()
    if info.get("is_dev"):
        return True
    app_path = str(info.get("host_app_path") or "").strip()
    if not app_path:
        return True
    plist_file = Path(app_path) / "Contents" / "Info.plist"
    if not plist_file.is_file():
        return True
    try:
        raw = plistlib.loads(plist_file.read_bytes())
        return bool(str(raw.get(info_key) or "").strip())
    except Exception:
        return True


def _extract_app_bundle(path_str: str) -> Optional[Path]:
    """从可执行文件路径中提取所在的 .app 包路径（若存在）。"""
    if not path_str:
        return None
    p = Path(path_str)
    for cand in (p, *p.parents):
        if cand.suffix == ".app":
            return cand
    return None


def get_responsible_app_info() -> dict[str, Any]:
    """诊断 macOS TCC 实际归属的授权对象（打包 MTools.app 或源码运行时的启动宿主/Python 进程）。"""
    exe_real = os.path.realpath(sys.executable or "")
    exe_name = Path(exe_real).name if exe_real else "python"

    # 1) 打包后的 .app（如 MTools.app/Contents/...）
    own_bundle = _extract_app_bundle(exe_real) or _extract_app_bundle(sys.executable or "")
    if own_bundle is not None and own_bundle.name.lower() == "mtools.app":
        return {
            "is_dev": False,
            "host_app_name": own_bundle.stem,
            "host_app_path": str(own_bundle),
            "executable_name": exe_name,
            "executable_path": exe_real,
            "reveal_path": str(own_bundle),
            "hint": f"请在 macOS 权限列表中找到并开启「{own_bundle.stem}」，开启后立即生效。",
        }

    # 2) 源码/开发环境：追溯父进程链中最近的 .app 宿主（如终端、IDE 等）
    host_bundle: Optional[Path] = None
    try:
        import psutil

        for parent in psutil.Process(os.getpid()).parents():
            try:
                p_exe = parent.exe()
            except Exception:
                continue
            b = _extract_app_bundle(p_exe)
            if b is not None:
                host_bundle = b
                break
    except Exception:
        host_bundle = None

    if host_bundle is not None:
        host_name = host_bundle.stem
        hint = (
            f"当前为源码运行模式：macOS 会将权限归属到启动宿主「{host_name}」。"
            f"请在系统设置列表中开启「{host_name}」；如列表中无此项，点「定位执行文件」将 {exe_name} 拖入列表后重启生效。"
        )
        return {
            "is_dev": True,
            "host_app_name": host_name,
            "host_app_path": str(host_bundle),
            "executable_name": exe_name,
            "executable_path": exe_real,
            "reveal_path": exe_real or str(host_bundle),
            "hint": hint,
        }

    return {
        "is_dev": True,
        "host_app_name": "",
        "host_app_path": "",
        "executable_name": exe_name,
        "executable_path": exe_real,
        "reveal_path": exe_real,
        "hint": f"当前为源码运行模式：请在系统设置列表中开启当前终端/IDE，或点「定位执行文件」将 {exe_name} 拖入列表。",
    }


def reveal_path_in_finder(target: str | Path) -> bool:
    """在 macOS Finder 中定位任意文件或 .app 包。"""
    if not is_macos():
        return False
    p = str(target or "").strip()
    if not p or not os.path.exists(p):
        return False
    try:
        subprocess.Popen(
            ["open", "-R", p],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as ex:
        logger.debug(f"在 Finder 中定位路径失败 ({p}): {ex}")
        return False


def reveal_executable_in_finder() -> bool:
    """在 macOS Finder 中定位当前需要授权的应用包或 Python 可执行文件，方便拖入隐私列表。"""
    if not is_macos():
        return False
    info = get_responsible_app_info()
    target = info.get("reveal_path") or info.get("executable_path") or ""
    return reveal_path_in_finder(target)


def get_drag_authorization_targets() -> list[dict[str, str]]:
    """返回可直接从悬浮拖入授权助手中拖入 macOS 隐私列表的目标应用/可执行文件列表。"""
    info = get_responsible_app_info()
    targets: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(label: str, role: str, path_str: str) -> None:
        p = str(path_str or "").strip()
        if not p or not os.path.exists(p):
            return
        rp = os.path.realpath(p)
        if rp in seen:
            return
        seen.add(rp)
        targets.append({"label": label, "role": role, "path": p})

    if not info.get("is_dev"):
        app_path = info.get("host_app_path") or info.get("reveal_path") or ""
        app_name = f"{info.get('host_app_name') or 'MTools'}.app"
        _add(app_name, "按住直接拖入左侧权限列表", app_path)
    else:
        host_path = info.get("host_app_path") or ""
        host_name = info.get("host_app_name") or ""
        if host_path and host_name:
            _add(f"{host_name}.app", "推荐拖入（当前启动宿主）", host_path)
        exe_path = info.get("executable_path") or ""
        exe_name = info.get("executable_name") or "python"
        _add(exe_name, "备选拖入（Python 执行文件）", exe_path)

    return targets


def inspect_app_bundle(bundle_path: str | Path) -> Optional[dict[str, Any]]:
    """读取一个 macOS .app 包的 Info.plist 元数据（名称、Bundle ID、版本）。"""
    bp = Path(bundle_path)
    info_plist = bp / "Contents" / "Info.plist"
    try:
        if not bp.is_dir() or not info_plist.is_file():
            return None
        raw = plistlib.loads(info_plist.read_bytes())
    except Exception:
        return None
    return {
        "path": str(bp),
        "real_path": os.path.realpath(str(bp)),
        "name": str(raw.get("CFBundleDisplayName") or raw.get("CFBundleName") or bp.stem),
        "bundle_id": str(raw.get("CFBundleIdentifier") or ""),
        "version": str(raw.get("CFBundleShortVersionString") or ""),
        "build": str(raw.get("CFBundleVersion") or ""),
    }


def _check_bundle_is_adhoc_signed(bundle_path: str) -> bool:
    """检测 .app 包是否为 Ad-Hoc 签名（Ad-Hoc 签名每次更新都会改变 CDHash，易产生旧版 TCC 失效条目）。"""
    if not is_macos() or not bundle_path or not os.path.exists(bundle_path):
        return False
    cs = shutil.which("codesign")
    if not cs:
        return False
    try:
        cp = subprocess.run(
            [cs, "-dv", bundle_path],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        out = (cp.stderr or "") + "\n" + (cp.stdout or "")
        return "signature=adhoc" in out.lower() or "code object is not signed at all" in out.lower()
    except Exception:
        return False


def detect_macos_app_conflicts(*, use_spotlight: bool = True) -> dict[str, Any]:
    """扫描本机是否存在会导致 macOS TCC 授权失效的同名应用、旧版 MTools 副本或 App Translocation。"""
    from constants import APP_VERSION

    info = get_responsible_app_info()
    is_dev = bool(info.get("is_dev"))
    cur_bundle_path = "" if is_dev else str(info.get("host_app_path") or "")
    cur_real = os.path.realpath(cur_bundle_path) if cur_bundle_path else ""
    exe_str = str(sys.executable or "")
    exe_real = os.path.realpath(exe_str) if exe_str else ""
    is_translocated = "/AppTranslocation/" in exe_str or "/AppTranslocation/" in exe_real

    if not is_macos():
        return {
            "is_translocated": False,
            "is_dev": is_dev,
            "is_adhoc_signed": False,
            "current_version": APP_VERSION,
            "current_bundle_path": cur_bundle_path,
            "conflicts": [],
            "has_issues": False,
            "summary": "",
        }

    candidates: list[Path] = []
    # 1) 常见目录快速扫描
    scan_roots = (
        Path("/Applications"),
        Path.home() / "Applications",
        Path.home() / "Downloads",
        Path.home() / "Desktop",
    )
    for root in scan_roots:
        try:
            if not root.is_dir():
                continue
            for entry in root.iterdir():
                if entry.suffix == ".app" and "mtools" in entry.name.lower():
                    candidates.append(entry)
        except Exception:
            continue

    # 2) Spotlight 快速补全其它路径下的同名/旧版 MTools.app（约 0.3s）
    if use_spotlight and shutil.which("mdfind"):
        try:
            cp = subprocess.run(
                [
                    "mdfind",
                    'kMDItemContentType == "com.apple.application-bundle" && kMDItemFSName == "*MTools*"c',
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            if cp.returncode == 0:
                for line in (cp.stdout or "").splitlines():
                    p_str = line.strip()
                    if not p_str:
                        continue
                    if "/.Trash/" in p_str or p_str.startswith("/Volumes/"):
                        continue
                    candidates.append(Path(p_str))
        except Exception:
            pass

    seen_real: set[str] = set()
    conflicts: list[dict[str, Any]] = []
    for cand in candidates:
        meta = inspect_app_bundle(cand)
        if not meta:
            continue
        rp = meta["real_path"]
        if rp in seen_real:
            continue
        seen_real.add(rp)

        if cur_real and rp == cur_real:
            continue

        bid = meta["bundle_id"]
        ver = meta["version"]
        if bid and bid != MTOOLS_BUNDLE_ID:
            kind = "other_vendor_same_name"
            reason = (
                f"发现其他同名应用「{meta['name']}」（Bundle ID: {bid}，与本软件 {MTOOLS_BUNDLE_ID} 不同），"
                f"在系统设置勾选时极易选错。"
            )
        else:
            kind = "older_or_duplicate"
            if is_dev:
                ver_hint = f" v{ver}" if ver else ""
                reason = (
                    f"检测到已安装的 MTools.app{ver_hint}（与当前源码模式进程不同）；"
                    f"在系统设置里勾选旧「MTools」不会对当前源码进程生效。"
                )
            else:
                ver_hint = f" v{ver}" if ver else ""
                reason = (
                    f"检测到另一份 MTools.app 副本{ver_hint}，可能与当前版本（v{APP_VERSION}）产生签名/TCC 冲突。"
                )
        conflicts.append({**meta, "kind": kind, "reason": reason})

    is_adhoc = _check_bundle_is_adhoc_signed(cur_bundle_path) if cur_bundle_path else False

    notes: list[str] = []
    if is_translocated:
        notes.append("当前应用正从 macOS 临时随机路径（App Translocation）运行，请先将 MTools.app 移入「应用程序」目录后再授权。")
    if conflicts:
        notes.append(f"共检测到 {len(conflicts)} 个可能干扰授权的同名/旧版 MTools 应用。")
    if is_adhoc and not is_dev:
        notes.append("当前构建为本地 Ad-Hoc 签名：版本更新后若原勾选失效，需先点「-」删除旧项或执行一次「重置旧版 TCC 记录」再重新拖入。")

    has_issues = bool(is_translocated or conflicts or (is_adhoc and not is_dev))
    return {
        "is_translocated": is_translocated,
        "is_dev": is_dev,
        "is_adhoc_signed": is_adhoc,
        "current_version": APP_VERSION,
        "current_bundle_path": cur_bundle_path,
        "conflicts": conflicts,
        "has_issues": has_issues,
        "summary": " ".join(notes),
    }


def reset_macos_tcc_permission(
    permission_key: str = "all",
    *,
    bundle_id: Optional[str] = None,
) -> tuple[bool, str]:
    """安全调用 `tccutil reset <Service> <bundle_id>` 清理 MTools 旧版/损坏的 TCC 授权记录。

    安全约束：始终强制指定明确的 bundle_id（默认 com.hgha.mtools），绝不全局清空用户其他应用的权限。
    """
    if not is_macos():
        return False, "仅 macOS 支持 TCC 权限重置"
    service = TCC_SERVICE_MAP.get(permission_key)
    if not service:
        return False, f"不支持重置的权限类型: {permission_key}"
    target_bid = (bundle_id or "").strip() or MTOOLS_BUNDLE_ID
    tccutil_bin = shutil.which("tccutil") or "/usr/bin/tccutil"
    if not os.path.exists(tccutil_bin):
        return False, "未找到系统工具 /usr/bin/tccutil"
    try:
        cp = subprocess.run(
            [tccutil_bin, "reset", service, target_bid],
            capture_output=True,
            text=True,
            timeout=8.0,
        )
        if cp.returncode == 0:
            return True, f"已重置 {target_bid} 的 {service} 旧授权记录，现在可直接重新拖入或勾选授权"
        err = (cp.stderr or cp.stdout or "").strip()
        return False, f"tccutil 重置失败（可改在系统设置中选中旧条目点「-」删除）: {err}"
    except Exception as ex:
        return False, f"执行 tccutil 异常: {ex}"


def get_all_macos_permissions() -> list[dict[str, Any]]:
    """返回 MTools 在 macOS 上全部关键功能权限的实时状态摘要（纯被动查询，绝不弹窗）。"""
    auto_st = get_automation_status("com.apple.Terminal")
    auto_granted: Optional[bool]
    if auto_st == "authorized":
        auto_granted = True
    elif auto_st in ("denied", "not_determined"):
        auto_granted = False
    else:
        auto_granted = None

    return [
        {
            "key": "screen_recording",
            "title": "屏幕录制",
            "granted": is_screen_recording_granted(),
            "optional": False,
            "supports_drag": True,
            "pane": "screen_recording",
            "tools": "屏幕录制、OCR 截图识别、OCR 截图翻译",
            "detail": "用于屏幕录制、窗口选择与全局快捷键框选截图识别",
            "action_label": "请求授权",
        },
        {
            "key": "accessibility",
            "title": "辅助功能（自动粘贴 ⌘+V）",
            "granted": can_auto_paste_macos(),
            "optional": False,
            "supports_drag": True,
            "pane": "accessibility",
            "tools": "剪贴板浮窗选中自动粘贴",
            "detail": "仅模拟 ⌘+V 自动粘贴需要；全局快捷键呼出与浮窗拖动本身免权限",
            "action_label": "请求授权",
        },
        {
            "key": "camera",
            "title": "摄像头",
            "granted": is_camera_granted(),
            "optional": False,
            "supports_drag": False,
            "pane": "camera",
            "tools": "AI 换脸（摄像头实时换脸与直播推流）",
            "detail": "实时采集摄像头画面进行本地离线换脸预览、录制与推流时需要",
            "action_label": "请求授权",
        },
        {
            "key": "microphone",
            "title": "麦克风",
            "granted": is_microphone_granted(),
            "optional": False,
            "supports_drag": False,
            "pane": "microphone",
            "tools": "屏幕录制（录制麦克风旁白）",
            "detail": "屏幕录制勾选「录制麦克风」采集语音输入时需要",
            "action_label": "请求授权",
        },
        {
            "key": "automation",
            "title": "自动化（控制终端）",
            "granted": auto_granted,
            "optional": False,
            "supports_drag": False,
            "pane": "automation",
            "tools": "远程主机 SSH 外部终端、Docker 外部容器终端",
            "detail": "一键拉起系统 Terminal / iTerm2 执行 SSH 或容器 Shell 时需要",
            "action_label": "请求授权",
        },
        {
            "key": "local_network",
            "title": "本地网络",
            "granted": None,
            "optional": False,
            "supports_drag": False,
            "pane": "local_network",
            "tools": "局域网快传、静态服务器、FTP/TFTP、反向代理、端口扫描、本地 AI 网关",
            "detail": "macOS 15+ 局域网收发与内网共享服务由系统按需弹窗管理",
            "action_label": "打开设置",
        },
        {
            "key": "full_disk_access",
            "title": "完全磁盘访问 / 文件与文件夹",
            "granted": is_full_disk_access_granted(),
            "optional": True,
            "supports_drag": True,
            "pane": "full_disk_access",
            "tools": "磁盘空间分析、文件夹监控、目录同步 / 文件去重",
            "detail": "常规目录免此权限；仅扫描 ~/Library 等受保护目录或全盘分析时建议开启（可选）",
            "action_label": "打开设置",
        },
        {
            "key": "notifications",
            "title": "桌面通知",
            "granted": None,
            "optional": True,
            "supports_drag": False,
            "pane": "notifications",
            "tools": "定时提醒、OCR / 剪贴板系统通知",
            "detail": "系统通知中心横幅由系统管理；未开启时右上角无焦点提醒卡仍免权限弹出",
            "action_label": "通知设置",
        },
    ]
