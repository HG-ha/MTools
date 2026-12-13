# -*- coding: utf-8 -*-
"""Windows 64 位安全原生浮窗底层工具集（ctypes，零外部依赖）。

解决的核心问题：
1. 64 位 Windows Python 下 ctypes 默认返回/参数类型为 32 位 c_int，未显式声明 WPARAM / LPARAM / HWND / HGDIOBJ
   会导致 DefWindowProcW 在 WM_NCCREATE 收到 64 位指针时抛出 OverflowError 并使 CreateWindowExW 失败；
2. 多显示器（副屏）与高分屏（125% / 150% / 200% DPI）工作区定位与缩放；
3. Windows 10/11 后台线程呼出浮窗时的 AttachThreadInput 强制前台聚焦与关闭后焦点无损归还；
4. Windows 11 原生 DWM 圆角暗色边框（DWMWA_WINDOW_CORNER_PREFERENCE / IMMERSIVE_DARK_MODE）；
5. 基于 Pillow + StretchDIBits 的高速无闪烁 32 位 BGRA 缩略图绘制（无需初始化 GDI+ COM）。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional, Tuple

from PIL import Image, ImageDraw

LRESULT = ctypes.c_ssize_t
WNDPROC_TYPE = (
    ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    if hasattr(ctypes, "WINFUNCTYPE")
    else None
)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


def rgb(r: int, g: int, b: int) -> int:
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


def bind_win32_popup_apis(user32: Any, gdi32: Any, kernel32: Any) -> None:
    """为所有 Win32 GDI/User32 函数绑定严格的 64 位安全 argtypes 与 restype。"""
    # kernel32
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetCurrentProcessId.argtypes = []
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD

    # user32 窗口生命周期与消息队列
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.UpdateWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
    user32.IsChild.restype = wintypes.BOOL
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadCursorW.restype = wintypes.HANDLE

    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = LRESULT

    # user32 焦点、前台与输入线程绑定
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.GetFocus.argtypes = []
    user32.GetFocus.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = wintypes.SHORT
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    # user32 文本、坐标与绘制
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SetWindowTextW.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
    user32.InvalidateRect.restype = wintypes.BOOL
    user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.BeginPaint.restype = wintypes.HDC
    user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.EndPaint.restype = wintypes.BOOL
    user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.FillRect.restype = ctypes.c_int
    user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.FrameRect.restype = ctypes.c_int
    user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
    user32.DrawTextW.restype = ctypes.c_int
    user32.ReleaseCapture.argtypes = []
    user32.ReleaseCapture.restype = wintypes.BOOL

    # gdi32
    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    gdi32.CreatePen.restype = wintypes.HPEN
    gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBkMode.restype = ctypes.c_int
    gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetBkColor.restype = wintypes.COLORREF
    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetTextColor.restype = wintypes.COLORREF
    gdi32.RoundRect.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    gdi32.RoundRect.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.SaveDC.argtypes = [wintypes.HDC]
    gdi32.SaveDC.restype = ctypes.c_int
    gdi32.RestoreDC.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.RestoreDC.restype = wintypes.BOOL
    gdi32.IntersectClipRect.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    gdi32.IntersectClipRect.restype = ctypes.c_int
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetStretchBltMode.restype = ctypes.c_int
    gdi32.StretchDIBits.argtypes = [
        wintypes.HDC,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
        wintypes.DWORD,
    ]
    gdi32.StretchDIBits.restype = ctypes.c_int


def get_win32_dpi_scale(user32: Any) -> float:
    """获取当前 Windows 显示缩放倍率（1.0 ~ 2.25）。"""
    try:
        if hasattr(user32, "GetDpiForSystem"):
            user32.GetDpiForSystem.argtypes = []
            user32.GetDpiForSystem.restype = wintypes.UINT
            dpi = int(user32.GetDpiForSystem())
            if dpi >= 96:
                return max(1.0, min(2.25, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def compute_win32_popup_rect(user32: Any, base_w: int, base_h: int) -> Tuple[int, int, int, int, float]:
    """在鼠标所在显示器（含多屏副屏）工作区内计算不遮挡任务栏的浮窗位置与 DPI 尺寸。"""
    scale = get_win32_dpi_scale(user32)
    win_w = int(round(base_w * scale))
    win_h = int(round(base_h * scale))

    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))

    work_l, work_t = 0, 0
    work_r = int(user32.GetSystemMetrics(0))
    work_b = int(user32.GetSystemMetrics(1)) - 48

    try:
        MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                work_l = int(mi.rcWork.left)
                work_t = int(mi.rcWork.top)
                work_r = int(mi.rcWork.right)
                work_b = int(mi.rcWork.bottom)
    except Exception:
        pass

    pad = int(round(12 * scale))
    wx = max(work_l + pad, min(int(pt.x) - win_w // 2, work_r - win_w - pad))
    wy = max(work_t + pad, min(int(pt.y) - int(round(20 * scale)), work_b - win_h - pad))
    return wx, wy, win_w, win_h, scale


def apply_win11_dark_rounded_window(hwnd: Any) -> None:
    """在 Windows 11 上启用原生 DWM 圆角阴影与深色边框（Windows 10 自动静默忽略）。"""
    try:
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        dark = ctypes.c_int(1)
        corner_round = ctypes.c_int(2)  # DWMWCP_ROUND
        border_col = ctypes.c_uint(rgb(58, 66, 82))
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_round), ctypes.sizeof(corner_round))
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col))
    except Exception:
        pass


def apply_dark_control_theme(hwnd: Any) -> None:
    """为 Win32 子控件启用深色 Explorer 主题（消除亮色经典边框与滚动条残影）。"""
    if not hwnd:
        return
    try:
        uxtheme = ctypes.windll.uxtheme
        uxtheme.SetWindowTheme.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        uxtheme.SetWindowTheme.restype = ctypes.c_long
        uxtheme.SetWindowTheme(hwnd, "DarkMode_Explorer", None)
    except Exception:
        pass


class Win32ModernCanvas:
    """基于 2 倍超采样 Pillow 的抗锯齿圆角暗色画布（毫秒级生成顶向下 32 位 BGRA 缓冲供 Win32 GDI 绘制）。

    彻底替代原始 GDI FillRect / FrameRect 的直角方框，带来圆角胶囊、分段标签栏、
    Fluent 左侧高亮色条、矢量搜索放大镜与极简纤细圆角滚动条。
    """

    def __init__(self, width: int, height: int, bg_rgb: Tuple[int, int, int] = (22, 25, 32), *, ss: int = 2) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.ss = max(1, int(ss))
        self._img = Image.new("RGB", (self.width * self.ss, self.height * self.ss), bg_rgb)
        self._draw = ImageDraw.Draw(self._img)

    def _sbox(self, box: Tuple[float, float, float, float]) -> Tuple[int, int, int, int]:
        s = self.ss
        x1, y1, x2, y2 = box
        ix1, iy1 = int(round(x1 * s)), int(round(y1 * s))
        ix2, iy2 = max(ix1 + 1, int(round(x2 * s)) - 1), max(iy1 + 1, int(round(y2 * s)) - 1)
        return (ix1, iy1, ix2, iy2)

    def round_rect(
        self,
        box: Tuple[float, float, float, float],
        radius: float = 8.0,
        *,
        fill: Optional[Tuple[int, int, int]] = None,
        outline: Optional[Tuple[int, int, int]] = None,
        width: float = 1.0,
    ) -> None:
        s = self.ss
        r = max(0, int(round(radius * s)))
        w = max(1, int(round(width * s))) if outline else 0
        self._draw.rounded_rectangle(self._sbox(box), radius=r, fill=fill, outline=outline, width=w)

    def hline(self, x1: float, x2: float, y: float, color: Tuple[int, int, int], width: float = 1.0) -> None:
        s = self.ss
        iy = int(round(y * s))
        self._draw.line(
            (int(round(x1 * s)), iy, int(round(x2 * s)), iy),
            fill=color,
            width=max(1, int(round(width * s))),
        )

    def circle(
        self,
        cx: float,
        cy: float,
        r: float,
        *,
        fill: Optional[Tuple[int, int, int]] = None,
        outline: Optional[Tuple[int, int, int]] = None,
        width: float = 1.0,
    ) -> None:
        s = self.ss
        scx, scy, sr = cx * s, cy * s, r * s
        w = max(1, int(round(width * s))) if outline else 0
        self._draw.ellipse(
            (int(round(scx - sr)), int(round(scy - sr)), int(round(scx + sr)), int(round(scy + sr))),
            fill=fill,
            outline=outline,
            width=w,
        )

    def search_icon(
        self,
        cx: float,
        cy: float,
        r: float,
        color: Tuple[int, int, int] = (132, 144, 166),
        width: float = 1.5,
    ) -> None:
        s = self.ss
        w = max(1, int(round(width * s)))
        ring_cx = (cx - r * 0.16) * s
        ring_cy = (cy - r * 0.16) * s
        ring_r = r * 0.68 * s
        self._draw.ellipse(
            (
                int(round(ring_cx - ring_r)),
                int(round(ring_cy - ring_r)),
                int(round(ring_cx + ring_r)),
                int(round(ring_cy + ring_r)),
            ),
            outline=color,
            width=w,
        )
        hx1 = ring_cx + ring_r * 0.68
        hy1 = ring_cy + ring_r * 0.68
        hx2 = (cx + r * 0.85) * s
        hy2 = (cy + r * 0.85) * s
        self._draw.line((int(round(hx1)), int(round(hy1)), int(round(hx2)), int(round(hy2))), fill=color, width=w)

    def scrollbar(
        self,
        right_x: float,
        top_y: float,
        bottom_y: float,
        scroll_offset: float,
        viewport_span: float,
        total_span: float,
        *,
        bar_width: float = 4.0,
        thumb_color: Tuple[int, int, int] = (88, 100, 124),
    ) -> None:
        if total_span <= viewport_span or viewport_span <= 8:
            return
        track_h = max(12.0, bottom_y - top_y)
        ratio = max(0.08, min(1.0, viewport_span / float(total_span)))
        thumb_h = max(20.0, track_h * ratio)
        max_scroll = max(1.0, float(total_span - viewport_span))
        prog = max(0.0, min(1.0, float(scroll_offset) / max_scroll))
        ty1 = top_y + (track_h - thumb_h) * prog
        ty2 = ty1 + thumb_h
        self.round_rect(
            (right_x - bar_width, ty1, right_x, ty2),
            radius=bar_width * 0.5,
            fill=thumb_color,
        )

    def to_image(self) -> Image.Image:
        if self.ss == 1:
            return self._img
        return self._img.resize((self.width, self.height), Image.Resampling.BILINEAR)

    def to_bgra_bytes(self) -> bytes:
        out = self.to_image()
        r, g, b = out.split()
        a = Image.new("L", (self.width, self.height), 255)
        return Image.merge("RGBA", (b, g, r, a)).tobytes()


def force_foreground_and_focus(
    user32: Any,
    kernel32: Any,
    hwnd: Any,
    focus_hwnd: Optional[Any] = None,
) -> None:
    """绕过 Windows 后台线程焦点限制，确保全局热键呼出的浮窗立即获得键盘输入焦点。"""
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    cur_tid = kernel32.GetCurrentThreadId()
    attached = False
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_SHOWWINDOW = 0x0040
    try:
        try:
            user32.AllowSetForegroundWindow(kernel32.GetCurrentProcessId())
        except Exception:
            pass
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(focus_hwnd if focus_hwnd else hwnd)
    except Exception:
        pass
    finally:
        if attached:
            try:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                pass


def restore_foreground_window(user32: Any, kernel32: Any, prev_hwnd: Any) -> None:
    """关闭浮窗后将输入焦点无缝归还给呼出前的原前台窗口，确保紧随其后的 Ctrl+V 准确落入目标窗口。"""
    if not prev_hwnd or not user32.IsWindow(prev_hwnd):
        return
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    target_tid = user32.GetWindowThreadProcessId(prev_hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    attached_fg = False
    attached_target = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and target_tid != cur_tid and target_tid != fg_tid:
            attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
        user32.SetForegroundWindow(prev_hwnd)
    except Exception:
        pass
    finally:
        if attached_target:
            try:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            except Exception:
                pass
        if attached_fg:
            try:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                pass


def load_bgra_thumbnail_dib(
    image_path: str | Path,
    max_w: int,
    max_h: int,
    bg_rgb: Tuple[int, int, int] = (32, 35, 43),
) -> Optional[Tuple[int, int, bytes]]:
    """使用 Pillow 将缩略图解码为顶向下 32 位 BGRA 字节流，可直接传给 Win32 StretchDIBits。"""
    p = Path(image_path)
    if not p.is_file() or max_w <= 0 or max_h <= 0:
        return None
    try:
        with Image.open(p) as im:
            im.load()
            thumb = im.copy()
        thumb.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        tw, th = thumb.size
        if tw <= 0 or th <= 0:
            return None
        canvas = Image.new("RGB", (tw, th), bg_rgb)
        if thumb.mode in ("RGBA", "LA") or ("transparency" in thumb.info):
            rgba = thumb.convert("RGBA")
            canvas.paste(rgba, mask=rgba.split()[3])
        else:
            canvas.paste(thumb.convert("RGB"))
        # RGB -> BGRA (4 字节对齐，天然满足 Win32 DWORD 行对齐要求)
        r, g, b = canvas.split()
        a = Image.new("L", (tw, th), 255)
        bgra = Image.merge("RGBA", (b, g, r, a))
        return tw, th, bgra.tobytes()
    except Exception:
        return None


def draw_bgra_dib(
    gdi32: Any,
    hdc: Any,
    dst_x: int,
    dst_y: int,
    dst_w: int,
    dst_h: int,
    src_w: int,
    src_h: int,
    bgra_bytes: bytes,
) -> None:
    """在 Win32 HDC 上绘制预解码的顶向下 32 位 BGRA 缩略图。"""
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = src_w
    bmi.bmiHeader.biHeight = -src_h  # 负值表示 top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bmi.bmiHeader.biSizeImage = len(bgra_bytes)
    HALFTONE = 4
    SRCCOPY = 0x00CC0020
    gdi32.SetStretchBltMode(hdc, HALFTONE)
    buf = ctypes.create_string_buffer(bgra_bytes)
    gdi32.StretchDIBits(
        hdc,
        dst_x, dst_y, dst_w, dst_h,
        0, 0, src_w, src_h,
        buf,
        ctypes.byref(bmi),
        0,
        SRCCOPY,
    )
