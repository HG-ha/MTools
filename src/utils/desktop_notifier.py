# -*- coding: utf-8 -*-
"""跨平台系统级桌面通知、提示音与右上角无焦点抢占悬浮提醒卡（零外部依赖）。

支持双通道送达（确保即使系统开启勿扰模式或源码运行未授予通知中心横幅权限也能可靠提醒）：
1. 系统原生通知中心：
   - Windows: PowerShell WinRT ToastNotificationManager 原生系统通知（CREATE_NO_WINDOW 无黑框）+ 托盘气泡兜底；
   - macOS: AppleScript `on run argv` 参数化安全调用 `display notification`（杜绝引号注入）；
   - Linux: `notify-send`。
2. 屏幕右上角极简无焦点抢占悬浮提醒卡（不打断当前打字与前台窗口焦点）：
   - Windows: `WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW` + `SW_SHOWNOACTIVATE` 64 位安全双缓冲卡片，
     支持一键「稍后 5 分钟」与「知道了」；
   - macOS: `NSWindowStyleMaskNonactivatingPanel` + `orderFrontRegardless` 原生暗色圆角悬浮横幅，
     支持一键「稍后 5 分钟」与「知道了」。
3. 柔和系统提示音：
   - Windows: `winsound.MessageBeep`；
   - macOS: `NSSound` ("Glass") / `afplay`。
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import xml.sax.saxutils as saxutils
from typing import Any, Callable, Optional

from utils.logger import logger


def play_reminder_sound() -> bool:
    """跨平台播放轻柔系统提醒音效（非阻塞）。"""
    if sys.platform == "darwin":
        try:
            from AppKit import NSSound
            snd = NSSound.soundNamed_("Glass") or NSSound.soundNamed_("Ping")
            if snd is not None:
                snd.play()
                return True
        except Exception:
            pass
        sound_file = Path("/System/Library/Sounds/Glass.aiff")
        if sound_file.is_file() and shutil.which("afplay"):
            try:
                subprocess.Popen(
                    ["afplay", str(sound_file)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception:
                return False
        return False

    if sys.platform == "win32":
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            return True
        except Exception:
            return False

    return False


def send_system_notification(
    title: str,
    message: str,
    *,
    subtitle: str = "MTools 定时提醒",
    tray_icon: Any = None,
) -> bool:
    """向操作系统原生通知中心投递一条桌面通知。"""
    clean_title = (title or "定时提醒").strip()[:120]
    clean_msg = (message or "时间到了").strip()[:400]

    # 若Windows/macOS 挂载了活跃 pystray 托盘图标且系统支持 notify，可作为可靠补充或兜底
    if sys.platform == "darwin":
        script = (
            "on run argv\n"
            "  set t to item 1 of argv\n"
            "  set m to item 2 of argv\n"
            "  set s to item 3 of argv\n"
            "  display notification m with title t subtitle s\n"
            "end run"
        )
        try:
            res = subprocess.run(
                ["osascript", "-e", script, clean_title, clean_msg, subtitle],
                capture_output=True,
                timeout=4.0,
            )
            if res.returncode == 0:
                return True
        except Exception as ex:
            logger.debug(f"macOS osascript 桌面通知发送失败: {ex}")

    elif sys.platform == "win32":
        # 优先发送 Windows 10/11 原生 WinRT Toast 通知（CREATE_NO_WINDOW 静默执行，零弹窗闪烁）
        # 使用 Base64 编码 UTF-8 XML 传递，彻底避免单引号/特殊字符 PowerShell 命令注入。
        xml_illegal_re = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
        xml_entities = {"'": "&apos;", '"': "&quot;"}
        t_xml = saxutils.escape(xml_illegal_re.sub("", clean_title), entities=xml_entities)
        m_xml = saxutils.escape(xml_illegal_re.sub("", clean_msg), entities=xml_entities)
        toast_xml = (
            '<toast><visual><binding template="ToastGeneric">'
            f"<text>{t_xml}</text><text>{m_xml}</text>"
            "</binding></visual></toast>"
        )
        xml_b64 = base64.b64encode(toast_xml.encode("utf-8")).decode("ascii")
        ps_code = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
            f"$xmlStr = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{xml_b64}'));"
            "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
            "$xml.LoadXml($xmlStr);"
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('MTools').Show($toast);"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        for shell_bin in ("powershell", "pwsh"):
            if shutil.which(shell_bin):
                try:
                    res = subprocess.run(
                        [shell_bin, "-NoProfile", "-NonInteractive", "-Command", ps_code],
                        capture_output=True,
                        timeout=5.0,
                        creationflags=creationflags,
                    )
                    if res.returncode == 0:
                        return True
                except Exception as ex:
                    logger.debug(f"Windows Toast 通知执行异常: {ex}")
                    break

    else:
        if shutil.which("notify-send"):
            try:
                res = subprocess.run(
                    ["notify-send", clean_title, clean_msg],
                    capture_output=True,
                    timeout=3.0,
                )
                if res.returncode == 0:
                    return True
            except Exception:
                pass

    # pystray 托盘气泡通知兜底
    if tray_icon is not None and hasattr(tray_icon, "notify"):
        try:
            tray_icon.notify(clean_msg, clean_title)
            return True
        except Exception as ex:
            logger.debug(f"托盘通知兜底失败: {ex}")

    return False


def show_corner_reminder_banner(
    title: str,
    message: str,
    *,
    duration_sec: float = 8.0,
    sticky: bool = False,
    on_snooze: Optional[Callable[[int], None]] = None,
) -> None:
    """在屏幕右上角异步弹出不抢占焦点的原生暗色悬浮提醒横幅（支持「稍后 5 分钟」与「知道了」）。"""
    if sys.platform not in ("darwin", "win32"):
        return

    eff_duration = 0.0 if sticky else max(3.0, float(duration_sec))

    def _worker() -> None:
        try:
            act = None
            if sys.platform == "darwin":
                act = _show_macos_corner_banner(title, message, duration_sec=eff_duration)
            elif sys.platform == "win32":
                act = _show_win32_corner_banner(title, message, duration_sec=eff_duration)
            if isinstance(act, dict) and act.get("action") == "snooze" and callable(on_snooze):
                mins = int(act.get("minutes") or 5)
                on_snooze(mins)
        except Exception as ex:
            logger.debug(f"右上角提醒横幅展示异常: {ex}")

    threading.Thread(target=_worker, name="MToolsReminderBanner", daemon=True).start()


def deliver_reminder_notification(
    title: str,
    message: str,
    *,
    use_system_notification: bool = True,
    use_corner_banner: bool = True,
    use_sound: bool = True,
    sticky_banner: bool = False,
    tray_icon: Any = None,
    on_snooze: Optional[Callable[[int], None]] = None,
) -> dict[str, bool]:
    """统一执行一次提醒送达（系统通知 + 右上角无焦点悬浮横幅 + 提示音）。"""
    sound_ok = play_reminder_sound() if use_sound else False
    sys_ok = (
        send_system_notification(title, message, tray_icon=tray_icon)
        if use_system_notification
        else False
    )
    if use_corner_banner:
        show_corner_reminder_banner(
            title,
            message,
            duration_sec=10.0,
            sticky=sticky_banner,
            on_snooze=on_snooze,
        )
    return {
        "system_notification": sys_ok,
        "corner_banner": bool(use_corner_banner and sys.platform in ("darwin", "win32")),
        "sound": sound_ok,
    }


# ═══════════════════════════════════════════════════════════════════
#  macOS 右上角不抢焦点原生提醒横幅（NSNonactivatingPanel）
# ═══════════════════════════════════════════════════════════════════

_MAC_BANNER_LOCK = threading.Lock()
_MAC_BANNER_CLASSES: Optional[tuple] = None


def _show_macos_corner_banner(title: str, message: str, *, duration_sec: float) -> Optional[dict[str, Any]]:
    try:
        from AppKit import NSApplication
    except ImportError:
        return None

    app = NSApplication.sharedApplication()
    if app is not None and app.isRunning():
        return _run_macos_banner_embedded(title, message, duration_sec=duration_sec)

    payload = json.dumps(
        {"title": title, "message": message, "duration_sec": duration_sec},
        ensure_ascii=False,
    )
    src_dir = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else src_dir

    timeout_val = max(30.0, duration_sec + 15.0) if duration_sec > 0 else 3600.0
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "utils.desktop_notifier"],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=timeout_val,
            env=env,
        )
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                return json.loads(line)
        return None
    except Exception:
        return None


def _ensure_macos_banner_classes():
    global _MAC_BANNER_CLASSES
    with _MAC_BANNER_LOCK:
        if _MAC_BANNER_CLASSES is not None:
            return _MAC_BANNER_CLASSES

        import objc
        from AppKit import NSBezierPath, NSColor, NSPanel, NSView
        from Foundation import NSMakeRect, NSObject

        try:
            PCls = objc.lookUpClass("MToolsReminderBannerPanel")
            BCls = objc.lookUpClass("MToolsReminderBannerBg")
            CCls = objc.lookUpClass("MToolsReminderBannerCtrl")
            _MAC_BANNER_CLASSES = (PCls, BCls, CCls)
            return _MAC_BANNER_CLASSES
        except Exception:
            pass

        class MToolsReminderBannerPanel(NSPanel):
            def canBecomeKeyWindow(self):
                return False

            def canBecomeMainWindow(self):
                return False

        class MToolsReminderBannerBg(NSView):
            def mouseDown_(self, event):
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)
                else:
                    objc.super(MToolsReminderBannerBg, self).mouseDown_(event)

            def drawRect_(self, dirty):
                b = self.bounds()
                path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b, 13.0, 13.0)
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.10, 0.115, 0.148, 0.96).setFill()
                path.fill()
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.35, 0.62, 1.0, 0.50).setStroke()
                path.setLineWidth_(1.2)
                path.stroke()

                # 顶部独立拖动手柄带（与下方标题留出 8px 净距）
                grip = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect((b.size.width - 34.0) * 0.5, b.size.height - 8.0, 34.0, 3.0), 1.5, 1.5
                )
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.24).setFill()
                grip.fill()

                # 左侧醒目蓝色竖条
                accent = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(10.0, 14.0, 4.0, b.size.height - 28.0), 2.0, 2.0
                )
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.32, 0.62, 1.0, 0.95).setFill()
                accent.fill()

        class MToolsReminderBannerCtrl(NSObject):
            def initWithDone_result_standalone_(self, done_event, result_box, standalone):
                self = objc.super(MToolsReminderBannerCtrl, self).init()
                if self is None:
                    return None
                self._done = done_event
                self._res = result_box
                self._standalone = standalone
                self._closed = False
                self._panel = None
                return self

            def onSnooze_(self, _sender):
                self._finish({"action": "snooze", "minutes": 5})

            def onDismiss_(self, _sender):
                self._finish({"action": "dismiss"})

            def onAutoTimeout_(self, _timer):
                self._finish({"action": "timeout"})

            @objc.python_method
            def _finish(self, payload: dict[str, Any]):
                if self._closed:
                    return
                self._closed = True
                self._res[0] = payload
                try:
                    if self._panel is not None:
                        self._panel.orderOut_(None)
                except Exception:
                    pass
                if self._done is not None:
                    self._done.set()
                if self._standalone:
                    from AppKit import NSApplication, NSEvent
                    from Foundation import NSPoint
                    NSApplication.sharedApplication().stop_(None)
                    ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                        15, NSPoint(0, 0), 0, 0, 0, None, 0, 0, 0
                    )
                    if ev is not None:
                        NSApplication.sharedApplication().postEvent_atStart_(ev, True)

        _MAC_BANNER_CLASSES = (MToolsReminderBannerPanel, MToolsReminderBannerBg, MToolsReminderBannerCtrl)
        return _MAC_BANNER_CLASSES


def _build_and_show_macos_banner(
    title: str,
    message: str,
    *,
    duration_sec: float,
    done_event: Optional[threading.Event],
    result_box: list,
    standalone: bool,
):
    from AppKit import (
        NSAppearance,
        NSBackingStoreBuffered,
        NSBezelStyleRounded,
        NSButton,
        NSColor,
        NSFloatingWindowLevel,
        NSFont,
        NSScreen,
        NSTextField,
        NSWindowCollectionBehaviorCanJoinAllSpaces,
        NSWindowCollectionBehaviorFullScreenAuxiliary,
        NSWindowStyleMaskBorderless,
        NSWindowStyleMaskNonactivatingPanel,
    )
    from Foundation import NSMakeRect, NSTimer

    PCls, BCls, CCls = _ensure_macos_banner_classes()
    ctrl = CCls.alloc().initWithDone_result_standalone_(done_event, result_box, standalone)

    win_w, win_h = 356.0, 120.0
    sc = NSScreen.mainScreen()
    vf = sc.visibleFrame() if sc is not None else NSMakeRect(0, 0, 1440, 900)
    wx = vf.origin.x + vf.size.width - win_w - 18.0
    wy = vf.origin.y + vf.size.height - win_h - 18.0

    panel = PCls.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(wx, wy, win_w, win_h),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered,
        False,
    )
    ctrl._panel = panel
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setFloatingPanel_(True)
    panel.setBecomesKeyOnlyIfNeeded_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setLevel_(NSFloatingWindowLevel + 8)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
    )
    try:
        dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
        if dark is not None:
            panel.setAppearance_(dark)
    except Exception:
        pass

    bg = BCls.alloc().initWithFrame_(NSMakeRect(0, 0, win_w, win_h))
    panel.setContentView_(bg)

    hdr = NSTextField.labelWithString_((title or "定时提醒")[:48])
    hdr.setFrame_(NSMakeRect(24, win_h - 36, win_w - 38, 20))
    hdr.setFont_(NSFont.boldSystemFontOfSize_(13.5))
    hdr.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.97, 1.0))
    bg.addSubview_(hdr)

    body = NSTextField.wrappingLabelWithString_((message or "设定的提醒时间已到")[:140])
    body.setFrame_(NSMakeRect(24, 38, win_w - 38, 42))
    body.setFont_(NSFont.systemFontOfSize_(12.0))
    body.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.78, 1.0))
    bg.addSubview_(body)

    snooze_btn = NSButton.alloc().initWithFrame_(NSMakeRect(win_w - 172, 8, 86, 24))
    snooze_btn.setTitle_("稍后 5 分钟")
    snooze_btn.setBezelStyle_(NSBezelStyleRounded)
    snooze_btn.setFont_(NSFont.systemFontOfSize_(11.0))
    snooze_btn.setTarget_(ctrl)
    snooze_btn.setAction_("onSnooze:")
    bg.addSubview_(snooze_btn)

    ok_btn = NSButton.alloc().initWithFrame_(NSMakeRect(win_w - 82, 8, 68, 24))
    ok_btn.setTitle_("知道了")
    ok_btn.setBezelStyle_(NSBezelStyleRounded)
    ok_btn.setFont_(NSFont.systemFontOfSize_(11.0))
    ok_btn.setTarget_(ctrl)
    ok_btn.setAction_("onDismiss:")
    bg.addSubview_(ok_btn)

    # 不调用 activateIgnoringOtherApps，纯无焦点展示！
    panel.orderFrontRegardless()

    if duration_sec > 0:
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            float(duration_sec), ctrl, "onAutoTimeout:", None, False
        )
    return ctrl


def _run_macos_banner_embedded(title: str, message: str, *, duration_sec: float) -> Optional[dict[str, Any]]:
    from Foundation import NSOperationQueue

    done = threading.Event()
    res_box: list[Optional[dict[str, Any]]] = [None]
    holder: list[Any] = []

    def _show():
        try:
            holder.append(
                _build_and_show_macos_banner(
                    title, message, duration_sec=duration_sec,
                    done_event=done, result_box=res_box, standalone=False,
                )
            )
        except Exception:
            done.set()

    NSOperationQueue.mainQueue().addOperationWithBlock_(_show)
    wait_t = (duration_sec + 10.0) if duration_sec > 0 else 3600.0
    done.wait(timeout=wait_t)
    holder.clear()
    return res_box[0]


def _run_macos_banner_cli() -> None:
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    from AppKit import NSApplication

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)  # Accessory: 无 Dock 图标、不抢前台焦点
    res_box: list[Optional[dict[str, Any]]] = [None]
    _build_and_show_macos_banner(
        str(data.get("title") or "定时提醒"),
        str(data.get("message") or ""),
        duration_sec=float(data.get("duration_sec", 8.0)),
        done_event=None,
        result_box=res_box,
        standalone=True,
    )
    app.run()
    if res_box[0] is not None:
        sys.stdout.write(json.dumps(res_box[0], ensure_ascii=False) + "\n")
        sys.stdout.flush()


# ═══════════════════════════════════════════════════════════════════
#  Windows 右上角不抢焦点原生提醒横幅（WS_EX_NOACTIVATE）
# ═══════════════════════════════════════════════════════════════════

def _show_win32_corner_banner(title: str, message: str, *, duration_sec: float) -> Optional[dict[str, Any]]:
    try:
        import ctypes
        from ctypes import wintypes
        from utils.win32_popup_utils import (
            MONITORINFO,
            PAINTSTRUCT,
            WNDPROC_TYPE,
            apply_win11_dark_rounded_window,
            bind_win32_popup_apis,
            get_win32_dpi_scale,
            rgb,
        )
    except Exception:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    bind_win32_popup_apis(user32, gdi32, kernel32)

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL

    WS_POPUP = 0x80000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    SW_SHOWNOACTIVATE = 4
    WM_DESTROY = 0x0002
    WM_PAINT = 0x000F
    WM_ERASEBKGND = 0x0014
    WM_MOUSEACTIVATE = 0x0021
    WM_TIMER = 0x0113
    WM_LBUTTONDOWN = 0x0201
    MA_NOACTIVATE = 3
    DT_LEFT = 0x0000
    DT_CENTER = 0x0001
    DT_VCENTER = 0x0004
    DT_WORDBREAK = 0x0010
    DT_SINGLELINE = 0x0020
    DT_END_ELLIPSIS = 0x8000
    DT_NOPREFIX = 0x0800
    TRANSPARENT = 1
    IDC_ARROW = 32512
    SRCCOPY = 0x00CC0020

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC_TYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    sc = get_win32_dpi_scale(user32)

    def S(px: int) -> int:
        return int(round(px * sc))

    win_w, win_h = S(356), S(120)
    pt = wintypes.POINT(0, 0)
    user32.GetCursorPos(ctypes.byref(pt))
    work_r = int(user32.GetSystemMetrics(0))
    work_t = 0
    try:
        hmon = user32.MonitorFromPoint(pt, 2)
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                work_r = int(mi.rcWork.right)
                work_t = int(mi.rcWork.top)
    except Exception:
        pass

    wx = work_r - win_w - S(18)
    wy = work_t + S(18)

    bg_brush = gdi32.CreateSolidBrush(rgb(25, 29, 38))
    border_brush = gdi32.CreateSolidBrush(rgb(78, 136, 235))
    accent_brush = gdi32.CreateSolidBrush(rgb(82, 152, 255))
    btn_brush = gdi32.CreateSolidBrush(rgb(42, 48, 62))
    ok_brush = gdi32.CreateSolidBrush(rgb(46, 88, 156))

    font_title = gdi32.CreateFontW(-S(14), 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_body = gdi32.CreateFontW(-S(12), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_btn = gdi32.CreateFontW(-S(11), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")

    snooze_box = (win_w - S(172), win_h - S(32), win_w - S(84), win_h - S(8))
    ok_box = (win_w - S(78), win_h - S(32), win_w - S(12), win_h - S(8))
    state: dict[str, Any] = {"result": {"action": "timeout"}, "closed": False}

    def close_with(hwnd, payload: dict[str, Any]) -> None:
        if state["closed"]:
            return
        state["closed"] = True
        state["result"] = payload
        try:
            user32.KillTimer(hwnd, 1)
        except Exception:
            pass
        user32.DestroyWindow(hwnd)

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_TIMER:
            close_with(hwnd, {"action": "timeout"})
            return 0
        if msg == WM_LBUTTONDOWN:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if snooze_box[0] <= mx <= snooze_box[2] and snooze_box[1] <= my <= snooze_box[3]:
                close_with(hwnd, {"action": "snooze", "minutes": 5})
                return 0
            if ok_box[0] <= mx <= ok_box[2] and ok_box[1] <= my <= ok_box[3]:
                close_with(hwnd, {"action": "dismiss"})
                return 0
            # 按住提醒卡背景任意空白处可自由拖动位置，不误触关闭
            WM_NCLBUTTONDOWN = 0x00A1
            HTCAPTION = 2
            user32.ReleaseCapture()
            user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
            return 0
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc_s = user32.BeginPaint(hwnd, ctypes.byref(ps))
            hdc = gdi32.CreateCompatibleDC(hdc_s)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_s, win_w, win_h)
            old = gdi32.SelectObject(hdc, hbmp)

            full = wintypes.RECT(0, 0, win_w, win_h)
            user32.FillRect(hdc, ctypes.byref(full), bg_brush)
            user32.FrameRect(hdc, ctypes.byref(full), border_brush)

            grip_rc = wintypes.RECT((win_w - S(34)) // 2, S(5), (win_w + S(34)) // 2, S(8))
            user32.FillRect(hdc, ctypes.byref(grip_rc), btn_brush)

            acc_rc = wintypes.RECT(S(10), S(16), S(14), win_h - S(12))
            user32.FillRect(hdc, ctypes.byref(acc_rc), accent_brush)

            gdi32.SetBkMode(hdc, TRANSPARENT)
            gdi32.SelectObject(hdc, font_title)
            gdi32.SetTextColor(hdc, rgb(244, 247, 252))
            t_rc = wintypes.RECT(S(24), S(16), win_w - S(14), S(38))
            user32.DrawTextW(
                hdc, (title or "定时提醒")[:48], -1, ctypes.byref(t_rc),
                DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX,
            )

            gdi32.SelectObject(hdc, font_body)
            gdi32.SetTextColor(hdc, rgb(196, 205, 220))
            b_rc = wintypes.RECT(S(24), S(40), win_w - S(14), win_h - S(38))
            user32.DrawTextW(
                hdc, (message or "设定的提醒时间已到")[:140], -1, ctypes.byref(b_rc),
                DT_LEFT | DT_WORDBREAK | DT_NOPREFIX,
            )

            gdi32.SelectObject(hdc, font_btn)
            sn_rc = wintypes.RECT(*snooze_box)
            user32.FillRect(hdc, ctypes.byref(sn_rc), btn_brush)
            gdi32.SetTextColor(hdc, rgb(214, 224, 240))
            user32.DrawTextW(hdc, "稍后 5 分钟", -1, ctypes.byref(sn_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

            ok_rc = wintypes.RECT(*ok_box)
            user32.FillRect(hdc, ctypes.byref(ok_rc), ok_brush)
            gdi32.SetTextColor(hdc, rgb(242, 247, 255))
            user32.DrawTextW(hdc, "知道了", -1, ctypes.byref(ok_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

            gdi32.BitBlt(hdc_s, 0, 0, win_w, win_h, hdc, 0, 0, SRCCOPY)
            gdi32.SelectObject(hdc, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"MToolsReminderBanner_{os.getpid()}_{threading.get_ident()}"
    proc_cb = WNDPROC_TYPE(wnd_proc)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = proc_cb
    wc.hInstance = hinst
    wc.hCursor = user32.LoadCursorW(None, ctypes.cast(IDC_ARROW, wintypes.LPCWSTR))
    wc.hbrBackground = bg_brush
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        cls_name,
        "MToolsReminder",
        WS_POPUP,
        wx, wy, win_w, win_h,
        None, None, hinst, None,
    )
    if not hwnd:
        user32.UnregisterClassW(cls_name, hinst)
        return None

    apply_win11_dark_rounded_window(hwnd)
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    if duration_sec > 0:
        user32.SetTimer(hwnd, 1, int(duration_sec * 1000), None)

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        for obj in (bg_brush, border_brush, accent_brush, btn_brush, ok_brush, font_title, font_body, font_btn):
            try:
                gdi32.DeleteObject(obj)
            except Exception:
                pass
        try:
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass

    return state["result"]


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_macos_banner_cli()
