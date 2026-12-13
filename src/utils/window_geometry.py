"""在桌面显示器的可用区域内恢复 Flet 窗口。"""

import math
import sys
from typing import NamedTuple

import flet as ft

from constants import WINDOW_HEIGHT, WINDOW_MIN_HEIGHT, WINDOW_MIN_WIDTH, WINDOW_WIDTH
from utils import logger


class Rect(NamedTuple):
    left: float
    top: float
    width: float
    height: float


def _work_areas(pixel_ratio: float) -> list[Rect]:
    """返回 Flet 逻辑坐标中的工作区，主屏排在首位。"""
    try:
        if sys.platform == "darwin":
            from AppKit import NSScreen

            screens = NSScreen.screens()
            if not screens:
                return []
            primary_height = screens[0].frame().size.height
            frames = [screen.visibleFrame() for screen in screens]
            return [
                Rect(f.origin.x, primary_height - f.origin.y - f.size.height,
                     f.size.width, f.size.height)
                for f in frames
            ]
        if sys.platform == "win32":
            import ctypes
            import win32api

            eff_ratio = pixel_ratio
            if not (eff_ratio and eff_ratio > 0):
                try:
                    if hasattr(ctypes.windll.user32, "GetDpiForSystem"):
                        ctypes.windll.user32.GetDpiForSystem.argtypes = []
                        ctypes.windll.user32.GetDpiForSystem.restype = ctypes.c_uint
                        dpi = int(ctypes.windll.user32.GetDpiForSystem())
                        if dpi >= 96:
                            eff_ratio = dpi / 96.0
                except Exception:
                    eff_ratio = 0.0
            if not (eff_ratio and eff_ratio > 0):
                return []

            # window_manager 用当前 Flutter 窗口的缩放比换算整个虚拟桌面的物理坐标。
            set_dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
            set_dpi.argtypes = [ctypes.c_void_p]
            set_dpi.restype = ctypes.c_void_p
            previous = set_dpi(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            try:
                monitors = [win32api.GetMonitorInfo(m[0]) for m in win32api.EnumDisplayMonitors()]
            finally:
                if previous:
                    set_dpi(previous)
            monitors.sort(key=lambda m: not (m["Flags"] & 1))
            areas = []
            for monitor in monitors:
                left, top, right, bottom = monitor["Work"]
                areas.append(Rect(
                    left / eff_ratio, top / eff_ratio,
                    (right - left) / eff_ratio, (bottom - top) / eff_ratio,
                ))
            return areas
        if sys.platform.startswith("linux"):
            import gi

            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk

            display = Gdk.Display.get_default() or Gdk.Display.open(None)
            if display:
                monitors = [display.get_monitor(i) for i in range(display.get_n_monitors())]
                monitors.sort(key=lambda m: not m.is_primary())
                return [Rect(r.x, r.y, r.width, r.height) for r in (m.get_workarea() for m in monitors)]
    except Exception as exc:
        # 原生显示服务或可选绑定不可用时继续启动，由窗口宿主定位。
        logger.debug("无法读取显示器工作区: %s", exc)
    return []


def _number(value) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def fit_window(areas, left, top, width, height) -> tuple[Rect, Rect]:
    """跨屏时选择交集最大的工作区，完全离屏时在主屏居中。"""
    x, y = _number(left), _number(top)
    w, h = _number(width), _number(height)
    w = max(WINDOW_MIN_WIDTH, w if w and w > 0 else WINDOW_WIDTH)
    h = max(WINDOW_MIN_HEIGHT, h if h and h > 0 else WINDOW_HEIGHT)
    area = areas[0]
    overlap = 0
    if x is not None and y is not None:
        for candidate in areas:
            dx = min(x + w, candidate.left + candidate.width) - max(x, candidate.left)
            dy = min(y + h, candidate.top + candidate.height) - max(y, candidate.top)
            shared = max(0, dx) * max(0, dy)
            if shared > overlap:
                area, overlap = candidate, shared
    w, h = min(w, area.width), min(h, area.height)
    if overlap:
        x = min(max(x, area.left), area.left + area.width - w)
        y = min(max(y, area.top), area.top + area.height - h)
    else:
        x = area.left + (area.width - w) / 2
        y = area.top + (area.height - h) / 2
    return Rect(x, y, w, h), area


def configure_window(page, config=None) -> bool:
    """启动或手动重置时校正位置，返回是否使用了已知工作区。"""
    if page.web:
        return False
    window = page.window
    media = getattr(page, "media", None)
    dpr = float(getattr(media, "device_pixel_ratio", 0.0) or 0.0) if media is not None else 0.0
    areas = [r for r in _work_areas(dpr) if r.width > 0 and r.height > 0]
    if areas:
        keys = ("window_left", "window_top", "window_width", "window_height")
        values = [config.get_config_value(k) if config else None for k in keys]
        bounds, area = fit_window(areas, *values)
        window.min_width = min(WINDOW_MIN_WIDTH, area.width)
        window.min_height = min(WINDOW_MIN_HEIGHT, area.height)
        window.left, window.top, window.width, window.height = bounds
        return True
    # 无法查询显示器时由宿主定位，避免回放未经检查的坐标和尺寸。
    window.min_width, window.min_height = WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT
    window.width, window.height = WINDOW_WIDTH, WINDOW_HEIGHT
    window.alignment = ft.Alignment.TOP_LEFT
    return False


def save_window_state(window, config) -> None:
    """只保存普通窗口的边界，托盘或最小化事件可能带有屏幕外的坐标。"""
    if window.minimized or not window.visible or window.full_screen:
        return
    updates = {"window_maximized": window.maximized}
    if not window.maximized:
        x, y, w, h = map(_number, (window.left, window.top, window.width, window.height))
        if (x, y) == (-32000, -32000):
            return
        if x is not None and y is not None:
            updates.update(window_left=x, window_top=y)
        if w and h and w > 0 and h > 0:
            updates.update(window_width=w, window_height=h)
    if any(config.get_config_value(k) != v for k, v in updates.items()):
        config.config.update(updates)
        config.save_config()
