# -*- coding: utf-8 -*-
"""屏幕贴图、标注、取色器与像素标尺服务（纯 Python，零额外依赖）。

跨平台实现：
- 标注渲染：Pillow + NumPy 非破坏性绘制（矩形、箭头、椭圆、马赛克块像素化、CJK 文字）
- 贴图管理：持久化到 `{data_dir}/screen_pins/`
- 悬浮贴图窗：macOS PyObjC 无边框置顶 `NSPanel`（拖拽、滚轮缩放/调透明度、右键菜单、Esc/双击关闭），
  Windows/Linux 回退 `tkinter` 顶层浮窗
- 屏幕取色器 & 像素标尺：色彩格式转换（HEX/RGB/HSL/CSS变量/Tailwind/SwiftUI/Flutter）、
  颜色收藏持久化、交互式放大镜取色/标尺浮层（无显示环境安全降级）
"""

from __future__ import annotations

import colorsys
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw

from utils.logger import logger
from utils.screen_translate_overlay import _load_cjk_font, _pil_to_nsimage


AnnotationKind = Literal["rect", "arrow", "ellipse", "mosaic", "text"]

_ACTIVE_PIN_LOCK = threading.Lock()
_ACTIVE_PIN_CTRLS: List[Any] = []
_ACTIVE_TOOL_LOCK = threading.Lock()
_ACTIVE_TOOL_CTRLS: List[Any] = []
_MAC_PIN_CLASSES: Optional[Tuple[Any, Any, Any]] = None
_MAC_LOUPE_CLASSES: Optional[Tuple[Any, Any, Any]] = None
_MAC_RULER_CLASSES: Optional[Tuple[Any, Any, Any]] = None


# ═══════════════════════════════════════════════════════════════════
#  通用工具
# ═══════════════════════════════════════════════════════════════════

def _clamp_byte(v: float | int) -> int:
    return max(0, min(255, int(round(v))))


def _parse_hex_rgba(color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    raw = str(color or "#EF4444").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) == 8:
        try:
            return (
                int(raw[0:2], 16),
                int(raw[2:4], 16),
                int(raw[4:6], 16),
                int(raw[6:8], 16),
            )
        except ValueError:
            return (239, 68, 68, _clamp_byte(alpha))
    if len(raw) == 6:
        try:
            return (
                int(raw[0:2], 16),
                int(raw[2:4], 16),
                int(raw[4:6], 16),
                _clamp_byte(alpha),
            )
        except ValueError:
            return (239, 68, 68, _clamp_byte(alpha))
    return (239, 68, 68, _clamp_byte(alpha))


def _resolve_data_dir(config_service: Any = None, data_dir: Optional[Path | str] = None) -> Path:
    if data_dir is not None:
        p = Path(data_dir)
    elif config_service is not None and hasattr(config_service, "get_data_dir"):
        p = Path(config_service.get_data_dir())
    else:
        p = Path.cwd() / "storage" / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _copy_text_to_clipboard(text: str) -> bool:
    try:
        if sys.platform == "darwin":
            proc = subprocess.run(
                ["pbcopy"],
                input=text.encode("utf-8"),
                timeout=3,
                check=False,
            )
            return proc.returncode == 0
        if sys.platform == "win32":
            proc = subprocess.run(
                ["clip"],
                input=text.encode("utf-16le"),
                timeout=3,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            return proc.returncode == 0
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"], ["wl-copy"]):
            try:
                proc = subprocess.run(cmd, input=text.encode("utf-8"), timeout=3, check=False)
                if proc.returncode == 0:
                    return True
            except FileNotFoundError:
                continue
    except Exception as exc:
        logger.debug(f"复制文本到剪贴板失败: {exc}")
    return False


def _is_gui_available() -> bool:
    if sys.platform == "darwin":
        try:
            import AppKit  # noqa: F401
            import Quartz  # noqa: F401
            return True
        except Exception:
            return False
    if sys.platform == "win32":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _grab_fullscreen_pil() -> Tuple[Optional[Image.Image], float, str]:
    """截取主屏幕全屏图像，返回 (PIL.Image RGB, backing_scale, error_msg)。"""
    if sys.platform == "darwin":
        try:
            from AppKit import NSBitmapImageRep, NSPNGFileType, NSScreen
            from Foundation import NSDictionary
            from Quartz import (
                CGDisplayBounds,
                CGMainDisplayID,
                CGWindowListCreateImage,
                kCGNullWindowID,
                kCGWindowImageDefault,
                kCGWindowListOptionOnScreenOnly,
            )

            main_screen = NSScreen.mainScreen()
            scale = float(main_screen.backingScaleFactor()) if main_screen is not None else 1.0
            bounds = CGDisplayBounds(CGMainDisplayID())
            cg_img = CGWindowListCreateImage(
                bounds,
                kCGWindowListOptionOnScreenOnly,
                kCGNullWindowID,
                kCGWindowImageDefault,
            )
            if cg_img:
                rep = NSBitmapImageRep.alloc().initWithCGImage_(cg_img)
                if rep is not None:
                    png_data = rep.representationUsingType_properties_(
                        NSPNGFileType, NSDictionary.dictionary()
                    )
                    if png_data:
                        img = Image.open(io.BytesIO(bytes(png_data))).convert("RGB")
                        return img, max(1.0, scale), ""
        except Exception as exc:
            logger.debug(f"CoreGraphics 全屏截图失败，回退 ImageGrab: {exc}")

    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        if img is None:
            return None, 1.0, "无法捕获屏幕图像"
        return img.convert("RGB"), 1.0, ""
    except Exception as exc:
        return None, 1.0, f"当前环境不支持屏幕截图: {exc}"


# ═══════════════════════════════════════════════════════════════════
#  1. 截图贴图与非破坏性标注
# ═══════════════════════════════════════════════════════════════════

@dataclass
class AnnotationItem:
    """单个非破坏性标注图元。"""

    kind: str  # "rect" | "arrow" | "ellipse" | "mosaic" | "text"
    p1: Tuple[float, float]
    p2: Tuple[float, float]
    color: str = "#EF4444"
    width: int = 3
    text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "p1": [float(self.p1[0]), float(self.p1[1])],
            "p2": [float(self.p2[0]), float(self.p2[1])],
            "color": self.color,
            "width": int(self.width),
            "text": self.text,
        }


def _apply_mosaic_region(
    canvas: Image.Image,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    block_size: int,
) -> None:
    w, h = canvas.size
    cx1 = max(0, min(w, x1))
    cy1 = max(0, min(h, y1))
    cx2 = max(0, min(w, x2))
    cy2 = max(0, min(h, y2))
    if cx2 - cx1 < 2 or cy2 - cy1 < 2:
        return
    region = canvas.crop((cx1, cy1, cx2, cy2))
    rw, rh = region.size
    bs = max(4, min(64, int(block_size)))
    small_w = max(1, rw // bs)
    small_h = max(1, rh // bs)
    pixelated = region.resize((small_w, small_h), Image.Resampling.BILINEAR).resize(
        (rw, rh), Image.Resampling.NEAREST
    )
    canvas.paste(pixelated, (cx1, cy1))


def _draw_arrow(
    draw: ImageDraw.ImageDraw,
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    color: Tuple[int, int, int, int],
    width: int,
) -> None:
    x1, y1 = float(p1[0]), float(p1[1])
    x2, y2 = float(p2[0]), float(p2[1])
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    if length < 1.0:
        draw.ellipse([x1 - width, y1 - width, x1 + width, y1 + width], fill=color)
        return

    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    head_len = max(12.0, min(length * 0.45, width * 4.5 + 8.0))
    head_w = max(6.0, head_len * 0.46)

    shaft_end_x = x2 - ux * (head_len * 0.72)
    shaft_end_y = y2 - uy * (head_len * 0.72)
    draw.line([(x1, y1), (shaft_end_x, shaft_end_y)], fill=color, width=max(1, width))

    tip = (x2, y2)
    left = (x2 - ux * head_len + px * head_w, y2 - uy * head_len + py * head_w)
    right = (x2 - ux * head_len - px * head_w, y2 - uy * head_len - py * head_w)
    draw.polygon([tip, left, right], fill=color)


def render_annotations(image: Image.Image, items: Sequence[AnnotationItem]) -> Image.Image:
    """将标注图元列表非破坏性地渲染到图像副本上。"""
    base_mode = image.mode if image.mode in ("RGB", "RGBA") else "RGBA"
    result = image.convert("RGBA").copy()
    if not items:
        return result.convert(base_mode)

    overlay = Image.new("RGBA", result.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    for item in items:
        kind = str(item.kind or "").strip().lower()
        x1, y1 = float(item.p1[0]), float(item.p1[1])
        x2, y2 = float(item.p2[0]), float(item.p2[1])
        lx1, rx2 = int(round(min(x1, x2))), int(round(max(x1, x2)))
        ty1, by2 = int(round(min(y1, y2))), int(round(max(y1, y2)))
        stroke_w = max(1, int(item.width or 3))
        rgba = _parse_hex_rgba(item.color)

        if kind == "mosaic":
            # 先把已绘制的叠加层合成进 result 再做局部马赛克，避免马赛克覆盖顺序错乱
            if overlay.getbbox() is not None:
                result = Image.alpha_composite(result, overlay)
                overlay = Image.new("RGBA", result.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
            _apply_mosaic_region(result, lx1, ty1, rx2, by2, block_size=max(8, stroke_w * 4))
        elif kind == "rect":
            if rx2 > lx1 and by2 > ty1:
                draw.rectangle([lx1, ty1, rx2, by2], outline=rgba, width=stroke_w)
        elif kind == "ellipse":
            if rx2 > lx1 and by2 > ty1:
                draw.ellipse([lx1, ty1, rx2, by2], outline=rgba, width=stroke_w)
        elif kind == "arrow":
            _draw_arrow(draw, (x1, y1), (x2, y2), rgba, stroke_w)
        elif kind == "text":
            txt = str(item.text or "").strip()
            if txt:
                font_px = max(14, min(140, stroke_w * 7 + 8))
                font = _load_cjk_font(font_px)
                lum = 0.299 * rgba[0] + 0.587 * rgba[1] + 0.114 * rgba[2]
                shadow_color = (0, 0, 0, 170) if lum > 100 else (255, 255, 255, 190)
                draw.text((int(round(x1)) + 1, int(round(y1)) + 1), txt, font=font, fill=shadow_color)
                draw.text((int(round(x1)), int(round(y1))), txt, font=font, fill=rgba)

    result = Image.alpha_composite(result, overlay)
    return result.convert(base_mode)


class ScreenPinManager:
    """管理屏幕贴图历史（持久化至 `{data_dir}/screen_pins/`）。"""

    def __init__(
        self,
        config_service: Any = None,
        data_dir: Optional[Path | str] = None,
        max_history: int = 100,
    ) -> None:
        self._base_dir = _resolve_data_dir(config_service, data_dir)
        self.pins_dir = self._base_dir / "screen_pins"
        self.pins_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.pins_dir / "pins.json"
        self.max_history = max(1, int(max_history))
        self._lock = threading.Lock()

    def _load_index(self) -> List[Dict[str, Any]]:
        if not self.index_path.is_file():
            return []
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        except Exception as exc:
            logger.warning(f"读取贴图历史索引失败: {exc}")
        return []

    def _save_index(self, items: List[Dict[str, Any]]) -> None:
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def create_pin_from_image(
        self,
        pil_img: Image.Image,
        *,
        title: str = "MTools 贴图",
        annotations: Optional[Sequence[AnnotationItem]] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """保存贴图（可选渲染标注）并写入历史索引，返回元数据字典。"""
        rendered = render_annotations(pil_img, list(annotations)) if annotations else pil_img.copy()
        pin_id = uuid.uuid4().hex[:12]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        img_path = self.pins_dir / f"pin_{ts}_{pin_id}.png"
        rendered.save(img_path, format="PNG")

        meta: Dict[str, Any] = {
            "id": pin_id,
            "title": str(title or "MTools 贴图"),
            "image_path": str(img_path),
            "width": int(rendered.width),
            "height": int(rendered.height),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "note": str(note or ""),
            "annotations": [a.to_dict() for a in (annotations or [])],
        }

        with self._lock:
            items = self._load_index()
            items.insert(0, meta)
            overflow = items[self.max_history :]
            items = items[: self.max_history]
            for old in overflow:
                old_p = Path(str(old.get("image_path", "")))
                if old_p.is_file():
                    try:
                        old_p.unlink()
                    except OSError:
                        pass
            self._save_index(items)
        return meta

    def list_pins(self) -> List[Dict[str, Any]]:
        """返回按时间倒序排列且图片仍存在的贴图记录。"""
        with self._lock:
            items = self._load_index()
            valid = [it for it in items if Path(str(it.get("image_path", ""))).is_file()]
            if len(valid) != len(items):
                self._save_index(valid)
            return valid

    def get_pin(self, pin_id: str) -> Optional[Dict[str, Any]]:
        for item in self.list_pins():
            if item.get("id") == pin_id:
                return item
        return None

    def delete_pin(self, pin_id: str) -> bool:
        """删除指定 ID 的贴图记录及其 PNG 文件。"""
        with self._lock:
            items = self._load_index()
            kept: List[Dict[str, Any]] = []
            removed: Optional[Dict[str, Any]] = None
            for item in items:
                if item.get("id") == pin_id and removed is None:
                    removed = item
                else:
                    kept.append(item)
            if removed is None:
                return False
            self._save_index(kept)

        img_path = Path(str(removed.get("image_path", "")))
        if img_path.is_file():
            try:
                img_path.unlink()
            except OSError:
                pass
        return True


def capture_screen_region_to_pil(timeout_sec: int = 60) -> Optional[Image.Image]:
    """交互式框选截取屏幕区域，返回 PIL Image（用户取消则返回 None）。"""
    if sys.platform == "darwin":
        fd, tmp_name = tempfile.mkstemp(prefix="mtools_pin_", suffix=".png")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            proc = subprocess.run(
                ["screencapture", "-i", "-x", "-r", str(tmp_path)],
                timeout=max(5, int(timeout_sec)),
                check=False,
            )
            if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                return None
            with Image.open(tmp_path) as im:
                return im.convert("RGBA").copy()
        except Exception as exc:
            logger.debug(f"macOS screencapture 区域截图失败: {exc}")
            return None
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass

    # Windows / Linux 回退：全屏抓取（或可配合 UI 框选裁剪）
    img, _scale, err = _grab_fullscreen_pil()
    if img is None:
        logger.debug(f"ImageGrab 截图失败: {err}")
        return None
    return img.convert("RGBA")


def _ensure_macos_pin_classes() -> Tuple[Any, Any, Any]:
    global _MAC_PIN_CLASSES
    if _MAC_PIN_CLASSES is not None:
        return _MAC_PIN_CLASSES

    import objc
    from AppKit import (
        NSColor,
        NSMenu,
        NSMenuItem,
        NSObject,
        NSPanel,
        NSScreen,
        NSView,
        NSEventModifierFlagCommand,
        NSEventModifierFlagControl,
        NSEventModifierFlagOption,
        NSEventModifierFlagShift,
    )
    from Foundation import NSMakePoint, NSMakeRect, NSMakeSize

    class MToolsPinOverlayPanelV1(NSPanel):
        def canBecomeKeyWindow(self):
            return True

        def canBecomeMainWindow(self):
            return False

    class MToolsPinOverlayCtrlV1(NSObject):
        @objc.python_method
        def setup(
            self,
            *,
            ns_image,
            base_w: float,
            base_h: float,
            title: str,
            on_ocr: Optional[Callable[[], Any]],
            on_translate: Optional[Callable[[], Any]],
            on_beautify: Optional[Callable[[], Any]],
            on_copy: Optional[Callable[[], Any]],
        ):
            self.ns_image = ns_image
            self.base_w = max(32.0, float(base_w))
            self.base_h = max(24.0, float(base_h))
            self.scale = 1.0
            self.opacity = 1.0
            self.title_text = title
            self.on_ocr = on_ocr
            self.on_translate = on_translate
            self.on_beautify = on_beautify
            self.on_copy = on_copy
            self.panel = None
            self.view = None
            return self

        @objc.python_method
        def _apply_zoom(self, new_scale: float) -> None:
            new_scale = max(0.25, min(5.0, float(new_scale)))
            if self.panel is None or abs(new_scale - self.scale) < 1e-4:
                return
            frame = self.panel.frame()
            cx = frame.origin.x + frame.size.width * 0.5
            cy = frame.origin.y + frame.size.height * 0.5
            nw = max(48.0, self.base_w * new_scale)
            nh = max(36.0, self.base_h * new_scale)
            self.scale = new_scale
            self.panel.setFrame_display_(
                NSMakeRect(cx - nw * 0.5, cy - nh * 0.5, nw, nh), True
            )
            if self.view is not None:
                self.view.setFrame_(NSMakeRect(0, 0, nw, nh))
                self.view.setNeedsDisplay_(True)

        @objc.python_method
        def _apply_opacity(self, new_opacity: float) -> None:
            new_opacity = max(0.25, min(1.0, float(new_opacity)))
            self.opacity = new_opacity
            if self.panel is not None:
                self.panel.setAlphaValue_(new_opacity)

        @objc.python_method
        def _invoke(self, cb: Optional[Callable[[], Any]]) -> None:
            if callable(cb):
                threading.Thread(target=cb, daemon=True, name="pin-menu-action").start()

        def menuCopy_(self, _sender):
            self._invoke(self.on_copy)

        def menuOCR_(self, _sender):
            self._invoke(self.on_ocr)

        def menuTranslate_(self, _sender):
            self._invoke(self.on_translate)

        def menuBeautify_(self, _sender):
            self._invoke(self.on_beautify)

        def menuReset_(self, _sender):
            self._apply_opacity(1.0)
            self._apply_zoom(1.0)

        def menuOpacity_(self, sender):
            tag = int(sender.tag())
            self._apply_opacity(tag / 100.0)

        def menuClose_(self, _sender):
            self.closePin()

        @objc.python_method
        def closePin(self) -> None:
            with _ACTIVE_PIN_LOCK:
                if self in _ACTIVE_PIN_CTRLS:
                    _ACTIVE_PIN_CTRLS.remove(self)
            if self.panel is not None:
                try:
                    self.panel.orderOut_(None)
                    self.panel.close()
                except Exception:
                    pass
                self.panel = None
                self.view = None

    class MToolsPinOverlayViewV1(NSView):
        @objc.python_method
        def bind_ctrl(self, ctrl):
            self._ctrl = ctrl
            self._drag_origin = None
            self._win_origin = None

        def acceptsFirstResponder(self):
            return True

        def drawRect_(self, _rect):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.ns_image is None:
                return
            bounds = self.bounds()
            ctrl.ns_image.drawInRect_(bounds)
            NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.25).setStroke()
            from AppKit import NSBezierPath

            bp = NSBezierPath.bezierPathWithRect_(NSMakeRect(0.5, 0.5, bounds.size.width - 1.0, bounds.size.height - 1.0))
            bp.setLineWidth_(1.0)
            bp.stroke()

        def mouseDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.panel is None:
                return
            if event.clickCount() == 2:
                ctrl.closePin()
                return
            self._drag_origin = event.locationInWindow()
            loc_screen = self.window().convertPointToScreen_(self._drag_origin)
            self._drag_screen_start = loc_screen
            self._win_origin = ctrl.panel.frame().origin

        def mouseDragged_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.panel is None or getattr(self, "_win_origin", None) is None:
                return
            cur_win = event.locationInWindow()
            cur_screen = self.window().convertPointToScreen_(cur_win)
            dx = cur_screen.x - self._drag_screen_start.x
            dy = cur_screen.y - self._drag_screen_start.y
            ctrl.panel.setFrameOrigin_(NSMakePoint(self._win_origin.x + dx, self._win_origin.y + dy))

        def scrollWheel_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            dy = float(event.scrollingDeltaY())
            if abs(dy) < 1e-4:
                return
            flags = int(event.modifierFlags())
            mod_opacity = (
                NSEventModifierFlagShift
                | NSEventModifierFlagOption
                | NSEventModifierFlagCommand
                | NSEventModifierFlagControl
            )
            if flags & mod_opacity:
                step = 0.04 if dy > 0 else -0.04
                ctrl._apply_opacity(ctrl.opacity + step)
            else:
                factor = 1.06 if dy > 0 else (1.0 / 1.06)
                ctrl._apply_zoom(ctrl.scale * factor)

        def keyDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            if int(event.keyCode()) == 53:  # Escape
                ctrl.closePin()

        def menuForEvent_(self, _event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return None
            menu = NSMenu.alloc().initWithTitle_(ctrl.title_text)
            actions = [
                ("复制图片", "menuCopy_", ctrl.on_copy),
                ("OCR 提取文字", "menuOCR_", ctrl.on_ocr),
                ("翻译图片文字", "menuTranslate_", ctrl.on_translate),
                ("截图美化", "menuBeautify_", ctrl.on_beautify),
            ]
            has_action = False
            for label, sel, cb in actions:
                if callable(cb):
                    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label, sel, "")
                    item.setTarget_(ctrl)
                    menu.addItem_(item)
                    has_action = True
            if has_action:
                menu.addItem_(NSMenuItem.separatorItem())

            op_menu = NSMenu.alloc().initWithTitle_("透明度")
            for pct in (100, 80, 60, 40):
                op_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(f"{pct}%", "menuOpacity_", "")
                op_item.setTag_(pct)
                op_item.setTarget_(ctrl)
                op_menu.addItem_(op_item)
            op_root = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("透明度", None, "")
            op_root.setSubmenu_(op_menu)
            menu.addItem_(op_root)

            reset_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("重置大小与透明度", "menuReset_", "")
            reset_item.setTarget_(ctrl)
            menu.addItem_(reset_item)

            menu.addItem_(NSMenuItem.separatorItem())
            close_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("关闭贴图 (Esc)", "menuClose_", "")
            close_item.setTarget_(ctrl)
            menu.addItem_(close_item)
            return menu

    _MAC_PIN_CLASSES = (MToolsPinOverlayPanelV1, MToolsPinOverlayViewV1, MToolsPinOverlayCtrlV1)
    return _MAC_PIN_CLASSES


def _show_macos_pin_window(
    image: Image.Image,
    *,
    title: str,
    on_ocr: Optional[Callable[[], Any]],
    on_translate: Optional[Callable[[], Any]],
    on_beautify: Optional[Callable[[], Any]],
    on_copy: Optional[Callable[[], Any]],
) -> bool:
    try:
        from AppKit import (
            NSBackingStoreBuffered,
            NSColor,
            NSFloatingWindowLevel,
            NSScreen,
            NSWindowCollectionBehaviorCanJoinAllSpaces,
            NSWindowCollectionBehaviorFullScreenAuxiliary,
            NSWindowStyleMaskBorderless,
            NSWindowStyleMaskNonactivatingPanel,
        )
        from Foundation import NSMakeRect, NSOperationQueue
    except Exception as exc:
        logger.warning(f"PyObjC 不可用，无法创建 macOS 贴图窗: {exc}")
        return False

    def _mount() -> None:
        try:
            PanelCls, ViewCls, CtrlCls = _ensure_macos_pin_classes()
            screen = NSScreen.mainScreen()
            scale = float(screen.backingScaleFactor()) if screen is not None else 1.0
            vis = screen.visibleFrame() if screen is not None else NSMakeRect(0, 0, 1440, 900)

            pt_w = max(80.0, image.width / max(1.0, scale))
            pt_h = max(60.0, image.height / max(1.0, scale))
            max_w = vis.size.width * 0.72
            max_h = vis.size.height * 0.72
            if pt_w > max_w or pt_h > max_h:
                ratio = min(max_w / pt_w, max_h / pt_h)
                pt_w *= ratio
                pt_h *= ratio

            with _ACTIVE_PIN_LOCK:
                cascade = (len(_ACTIVE_PIN_CTRLS) % 6) * 24.0
            win_x = vis.origin.x + (vis.size.width - pt_w) * 0.5 + cascade
            win_y = vis.origin.y + (vis.size.height - pt_h) * 0.5 - cascade

            ns_img = _pil_to_nsimage(image.convert("RGBA"), pt_w, pt_h)
            ctrl = CtrlCls.alloc().init().setup(
                ns_image=ns_img,
                base_w=pt_w,
                base_h=pt_h,
                title=title,
                on_ocr=on_ocr,
                on_translate=on_translate,
                on_beautify=on_beautify,
                on_copy=on_copy,
            )

            panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(win_x, win_y, pt_w, pt_h),
                NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered,
                False,
            )
            panel._ctrl = ctrl
            ctrl.panel = panel
            panel.setTitle_(title)
            panel.setOpaque_(False)
            panel.setBackgroundColor_(NSColor.clearColor())
            panel.setHasShadow_(True)
            panel.setLevel_(NSFloatingWindowLevel + 4)
            panel.setFloatingPanel_(True)
            panel.setHidesOnDeactivate_(False)
            panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces
                | NSWindowCollectionBehaviorFullScreenAuxiliary
            )

            view = ViewCls.alloc().initWithFrame_(NSMakeRect(0, 0, pt_w, pt_h))
            view.bind_ctrl(ctrl)
            ctrl.view = view
            panel.setContentView_(view)
            panel.makeKeyAndOrderFront_(None)
            panel.makeFirstResponder_(view)

            with _ACTIVE_PIN_LOCK:
                _ACTIVE_PIN_CTRLS.append(ctrl)
        except Exception as exc:
            logger.error(f"创建 macOS 贴图悬浮窗失败: {exc}", exc_info=True)

    NSOperationQueue.mainQueue().addOperationWithBlock_(_mount)
    return True


def _show_tk_pin_window(
    image: Image.Image,
    *,
    title: str,
    on_ocr: Optional[Callable[[], Any]],
    on_translate: Optional[Callable[[], Any]],
    on_beautify: Optional[Callable[[], Any]],
    on_copy: Optional[Callable[[], Any]],
) -> bool:
    if not _is_gui_available():
        return False

    def _run() -> None:
        try:
            import tkinter as tk
            from PIL import ImageTk

            root = tk.Tk()
            root.title(title)
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.attributes("-alpha", 1.0)

            state = {
                "scale": 1.0,
                "alpha": 1.0,
                "dx": 0,
                "dy": 0,
                "photo": None,
                "orig": image.convert("RGBA").copy(),
            }
            lbl = tk.Label(root, bd=1, relief="solid", bg="#222222")
            lbl.pack()

            def _render_size() -> None:
                orig = state["orig"]
                nw = max(48, int(round(orig.width * state["scale"])))
                nh = max(36, int(round(orig.height * state["scale"])))
                resized = orig.resize((nw, nh), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(resized)
                state["photo"] = photo
                lbl.config(image=photo)
                root.geometry(f"{nw}x{nh}")

            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            init_scale = min(1.0, (sw * 0.72) / max(1, image.width), (sh * 0.72) / max(1, image.height))
            state["scale"] = init_scale
            _render_size()
            x0 = int((sw - image.width * init_scale) / 2)
            y0 = int((sh - image.height * init_scale) / 2)
            root.geometry(f"+{x0}+{y0}")

            def _start_drag(evt):
                state["dx"] = evt.x
                state["dy"] = evt.y

            def _do_drag(evt):
                nx = root.winfo_x() + evt.x - state["dx"]
                ny = root.winfo_y() + evt.y - state["dy"]
                root.geometry(f"+{nx}+{ny}")

            def _on_wheel(evt, delta_override: Optional[int] = None):
                delta = delta_override if delta_override is not None else getattr(evt, "delta", 0)
                if getattr(evt, "state", 0) & 0x0001:  # Shift -> opacity
                    step = 0.05 if delta > 0 else -0.05
                    state["alpha"] = max(0.25, min(1.0, state["alpha"] + step))
                    root.attributes("-alpha", state["alpha"])
                else:
                    factor = 1.08 if delta > 0 else (1.0 / 1.08)
                    state["scale"] = max(0.25, min(5.0, state["scale"] * factor))
                    _render_size()

            def _invoke(cb):
                if callable(cb):
                    threading.Thread(target=cb, daemon=True).start()

            menu = tk.Menu(root, tearoff=0)
            if callable(on_copy):
                menu.add_command(label="复制图片", command=lambda: _invoke(on_copy))
            if callable(on_ocr):
                menu.add_command(label="OCR 提取文字", command=lambda: _invoke(on_ocr))
            if callable(on_translate):
                menu.add_command(label="翻译图片文字", command=lambda: _invoke(on_translate))
            if callable(on_beautify):
                menu.add_command(label="截图美化", command=lambda: _invoke(on_beautify))
            menu.add_separator()
            menu.add_command(label="关闭贴图 (Esc)", command=root.destroy)

            lbl.bind("<Button-1>", _start_drag)
            lbl.bind("<B1-Motion>", _do_drag)
            lbl.bind("<Double-Button-1>", lambda _e: root.destroy())
            lbl.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
            lbl.bind("<MouseWheel>", _on_wheel)
            lbl.bind("<Button-4>", lambda e: _on_wheel(e, 120))
            lbl.bind("<Button-5>", lambda e: _on_wheel(e, -120))
            root.bind("<Escape>", lambda _e: root.destroy())
            root.mainloop()
        except Exception as exc:
            logger.debug(f"tkinter 贴图窗异常: {exc}")

    threading.Thread(target=_run, daemon=True, name="tk-pin-overlay").start()
    return True


def show_floating_pin_window(
    image: Image.Image,
    *,
    title: str = "MTools 贴图",
    on_ocr: Optional[Callable[[], Any]] = None,
    on_translate: Optional[Callable[[], Any]] = None,
    on_beautify: Optional[Callable[[], Any]] = None,
    on_copy: Optional[Callable[[], Any]] = None,
) -> bool:
    """弹出非阻塞无边框置顶贴图窗（支持拖拽、滚轮缩放、Shift/Cmd+滚轮透明度、右键菜单、Esc/双击关闭）。"""
    if sys.platform == "darwin":
        return _show_macos_pin_window(
            image,
            title=title,
            on_ocr=on_ocr,
            on_translate=on_translate,
            on_beautify=on_beautify,
            on_copy=on_copy,
        )
    return _show_tk_pin_window(
        image,
        title=title,
        on_ocr=on_ocr,
        on_translate=on_translate,
        on_beautify=on_beautify,
        on_copy=on_copy,
    )


def dismiss_all_pin_windows() -> None:
    """关闭所有当前活动的 macOS 贴图浮窗。"""
    with _ACTIVE_PIN_LOCK:
        ctrls = list(_ACTIVE_PIN_CTRLS)
        _ACTIVE_PIN_CTRLS.clear()
    for ctrl in ctrls:
        try:
            ctrl.closePin()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════
#  2. 取色器与像素标尺
# ═══════════════════════════════════════════════════════════════════

_TAILWIND_PALETTE: List[Tuple[str, str]] = [
    ("black", "#000000"),
    ("white", "#FFFFFF"),
    ("slate-50", "#F8FAFC"), ("slate-100", "#F1F5F9"), ("slate-200", "#E2E8F0"),
    ("slate-300", "#CBD5E1"), ("slate-400", "#94A3B8"), ("slate-500", "#64748B"),
    ("slate-600", "#475569"), ("slate-700", "#334155"), ("slate-800", "#1E293B"),
    ("slate-900", "#0F172A"), ("slate-950", "#020617"),
    ("gray-50", "#F9FAFB"), ("gray-100", "#F3F4F6"), ("gray-200", "#E5E7EB"),
    ("gray-300", "#D1D5DB"), ("gray-400", "#9CA3AF"), ("gray-500", "#6B7280"),
    ("gray-600", "#4B5563"), ("gray-700", "#374151"), ("gray-800", "#1F2937"),
    ("gray-900", "#111827"), ("gray-950", "#030712"),
    ("zinc-50", "#FAFAFA"), ("zinc-100", "#F4F4F5"), ("zinc-200", "#E4E4E7"),
    ("zinc-300", "#D4D4D8"), ("zinc-400", "#A1A1AA"), ("zinc-500", "#71717A"),
    ("zinc-600", "#52525B"), ("zinc-700", "#3F3F46"), ("zinc-800", "#27272A"),
    ("zinc-900", "#18181B"), ("zinc-950", "#09090B"),
    ("neutral-50", "#FAFAFA"), ("neutral-100", "#F5F5F5"), ("neutral-200", "#E5E5E5"),
    ("neutral-300", "#D4D4D4"), ("neutral-400", "#A3A3A3"), ("neutral-500", "#737373"),
    ("neutral-600", "#525252"), ("neutral-700", "#404040"), ("neutral-800", "#262626"),
    ("neutral-900", "#171717"), ("neutral-950", "#0A0A0A"),
    ("stone-50", "#FAFAF9"), ("stone-100", "#F5F5F4"), ("stone-200", "#E7E5E4"),
    ("stone-300", "#D6D3D1"), ("stone-400", "#A8A29E"), ("stone-500", "#78716C"),
    ("stone-600", "#57534E"), ("stone-700", "#44403C"), ("stone-800", "#292524"),
    ("stone-900", "#1C1917"), ("stone-950", "#0C0A09"),
    ("red-50", "#FEF2F2"), ("red-100", "#FEE2E2"), ("red-200", "#FECACA"),
    ("red-300", "#FCA5A5"), ("red-400", "#F87171"), ("red-500", "#EF4444"),
    ("red-600", "#DC2626"), ("red-700", "#B91C1C"), ("red-800", "#991B1B"),
    ("red-900", "#7F1D1D"), ("red-950", "#450A0A"),
    ("orange-50", "#FFF7ED"), ("orange-100", "#FFEDD5"), ("orange-200", "#FED7AA"),
    ("orange-300", "#FDBA74"), ("orange-400", "#FB923C"), ("orange-500", "#F97316"),
    ("orange-600", "#EA580C"), ("orange-700", "#C2410C"), ("orange-800", "#9A3412"),
    ("orange-900", "#7C2D12"), ("orange-950", "#431407"),
    ("amber-50", "#FFFBEB"), ("amber-100", "#FEF3C7"), ("amber-200", "#FDE68A"),
    ("amber-300", "#FCD34D"), ("amber-400", "#FBBF24"), ("amber-500", "#F59E0B"),
    ("amber-600", "#D97706"), ("amber-700", "#B45309"), ("amber-800", "#92400E"),
    ("amber-900", "#78350F"), ("amber-950", "#451A03"),
    ("yellow-50", "#FEFCE8"), ("yellow-100", "#FEF9C3"), ("yellow-200", "#FEF08A"),
    ("yellow-300", "#FDE047"), ("yellow-400", "#FACC15"), ("yellow-500", "#EAB308"),
    ("yellow-600", "#CA8A04"), ("yellow-700", "#A16207"), ("yellow-800", "#854D0E"),
    ("yellow-900", "#713F12"), ("yellow-950", "#422006"),
    ("lime-50", "#F7FEE7"), ("lime-100", "#ECFCCB"), ("lime-200", "#D9F99D"),
    ("lime-300", "#BEF264"), ("lime-400", "#A3E635"), ("lime-500", "#84CC16"),
    ("lime-600", "#65A30D"), ("lime-700", "#4D7C0F"), ("lime-800", "#3F6212"),
    ("lime-900", "#365314"), ("lime-950", "#1A2E05"),
    ("green-50", "#F0FDF4"), ("green-100", "#DCFCE7"), ("green-200", "#BBF7D0"),
    ("green-300", "#86EFAC"), ("green-400", "#4ADE80"), ("green-500", "#22C55E"),
    ("green-600", "#16A34A"), ("green-700", "#15803D"), ("green-800", "#166534"),
    ("green-900", "#14532D"), ("green-950", "#052E16"),
    ("emerald-50", "#ECFDF5"), ("emerald-100", "#D1FAE5"), ("emerald-200", "#A7F3D0"),
    ("emerald-300", "#6EE7B7"), ("emerald-400", "#34D399"), ("emerald-500", "#10B981"),
    ("emerald-600", "#059669"), ("emerald-700", "#047857"), ("emerald-800", "#065F46"),
    ("emerald-900", "#064E3B"), ("emerald-950", "#022C22"),
    ("teal-50", "#F0FDFA"), ("teal-100", "#CCFBF1"), ("teal-200", "#99F6E4"),
    ("teal-300", "#5EEAD4"), ("teal-400", "#2DD4BF"), ("teal-500", "#14B8A6"),
    ("teal-600", "#0D9488"), ("teal-700", "#0F766E"), ("teal-800", "#115E59"),
    ("teal-900", "#134E4A"), ("teal-950", "#042F2E"),
    ("cyan-50", "#ECFEFF"), ("cyan-100", "#CFFAFE"), ("cyan-200", "#A5F3FC"),
    ("cyan-300", "#67E8F9"), ("cyan-400", "#22D3EE"), ("cyan-500", "#06B6D4"),
    ("cyan-600", "#0891B2"), ("cyan-700", "#0E7490"), ("cyan-800", "#155E75"),
    ("cyan-900", "#164E63"), ("cyan-950", "#083344"),
    ("sky-50", "#F0F9FF"), ("sky-100", "#E0F2FE"), ("sky-200", "#BAE6FD"),
    ("sky-300", "#7DD3FC"), ("sky-400", "#38BDF8"), ("sky-500", "#0EA5E9"),
    ("sky-600", "#0284C7"), ("sky-700", "#0369A1"), ("sky-800", "#075985"),
    ("sky-900", "#0C4A6E"), ("sky-950", "#082F49"),
    ("blue-50", "#EFF6FF"), ("blue-100", "#DBEAFE"), ("blue-200", "#BFDBFE"),
    ("blue-300", "#93C5FD"), ("blue-400", "#60A5FA"), ("blue-500", "#3B82F6"),
    ("blue-600", "#2563EB"), ("blue-700", "#1D4ED8"), ("blue-800", "#1E40AF"),
    ("blue-900", "#1E3A8A"), ("blue-950", "#172554"),
    ("indigo-50", "#EEF2FF"), ("indigo-100", "#E0E7FF"), ("indigo-200", "#C7D2FE"),
    ("indigo-300", "#A5B4FC"), ("indigo-400", "#818CF8"), ("indigo-500", "#6366F1"),
    ("indigo-600", "#4F46E5"), ("indigo-700", "#4338CA"), ("indigo-800", "#3730A3"),
    ("indigo-900", "#312E81"), ("indigo-950", "#1E1B4B"),
    ("violet-50", "#F5F3FF"), ("violet-100", "#EDE9FE"), ("violet-200", "#DDD6FE"),
    ("violet-300", "#C4B5FD"), ("violet-400", "#A78BFA"), ("violet-500", "#8B5CF6"),
    ("violet-600", "#7C3AED"), ("violet-700", "#6D28D9"), ("violet-800", "#5B21B6"),
    ("violet-900", "#4C1D95"), ("violet-950", "#2E1065"),
    ("purple-50", "#FAF5FF"), ("purple-100", "#F3E8FF"), ("purple-200", "#E9D5FF"),
    ("purple-300", "#D8B4FE"), ("purple-400", "#C084FC"), ("purple-500", "#A855F7"),
    ("purple-600", "#9333EA"), ("purple-700", "#7E22CE"), ("purple-800", "#6B21A8"),
    ("purple-900", "#581C87"), ("purple-950", "#3B0764"),
    ("fuchsia-50", "#FDF4FF"), ("fuchsia-100", "#FAE8FF"), ("fuchsia-200", "#F5D0FE"),
    ("fuchsia-300", "#F0ABFC"), ("fuchsia-400", "#E879F9"), ("fuchsia-500", "#D946EF"),
    ("fuchsia-600", "#C026D3"), ("fuchsia-700", "#A21CAF"), ("fuchsia-800", "#86198F"),
    ("fuchsia-900", "#701A75"), ("fuchsia-950", "#4A044E"),
    ("pink-50", "#FDF2F8"), ("pink-100", "#FCE7F3"), ("pink-200", "#FBCFE8"),
    ("pink-300", "#F9A8D4"), ("pink-400", "#F472B6"), ("pink-500", "#EC4899"),
    ("pink-600", "#DB2777"), ("pink-700", "#BE185D"), ("pink-800", "#9D174D"),
    ("pink-900", "#831843"), ("pink-950", "#500724"),
    ("rose-50", "#FFF1F2"), ("rose-100", "#FFE4E6"), ("rose-200", "#FECDD3"),
    ("rose-300", "#FDA4AF"), ("rose-400", "#FB7185"), ("rose-500", "#F43F5E"),
    ("rose-600", "#E11D48"), ("rose-700", "#BE123C"), ("rose-800", "#9F1239"),
    ("rose-900", "#881337"), ("rose-950", "#4C0519"),
]


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{_clamp_byte(r):02X}{_clamp_byte(g):02X}{_clamp_byte(b):02X}"


def rgb_to_hsl(r: int, g: int, b: int) -> Tuple[int, int, int]:
    rr, gg, bb = _clamp_byte(r) / 255.0, _clamp_byte(g) / 255.0, _clamp_byte(b) / 255.0
    h, l, s = colorsys.rgb_to_hls(rr, gg, bb)
    return int(round(h * 360.0)) % 360, int(round(s * 100.0)), int(round(l * 100.0))


def nearest_tailwind_color(r: int, g: int, b: int) -> Dict[str, Any]:
    cr, cg, cb = _clamp_byte(r), _clamp_byte(g), _clamp_byte(b)
    best_name = "black"
    best_hex = "#000000"
    best_rgb = (0, 0, 0)
    best_dist = float("inf")
    for name, hx in _TAILWIND_PALETTE:
        tr, tg, tb = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
        rmean = 0.5 * (cr + tr)
        dr, dg, db = cr - tr, cg - tg, cb - tb
        dist = math.sqrt(
            (2.0 + rmean / 256.0) * dr * dr
            + 4.0 * dg * dg
            + (2.0 + (255.0 - rmean) / 256.0) * db * db
        )
        if dist < best_dist:
            best_dist = dist
            best_name = name
            best_hex = hx
            best_rgb = (tr, tg, tb)
    return {
        "name": best_name,
        "hex": best_hex,
        "rgb": best_rgb,
        "distance": round(best_dist, 2),
    }


def format_color_codes(r: int, g: int, b: int) -> Dict[str, str]:
    cr, cg, cb = _clamp_byte(r), _clamp_byte(g), _clamp_byte(b)
    hx = rgb_to_hex(cr, cg, cb)
    h, s, l = rgb_to_hsl(cr, cg, cb)
    tw = nearest_tailwind_color(cr, cg, cb)
    return {
        "hex": hx,
        "rgb": f"rgb({cr}, {cg}, {cb})",
        "hsl": f"hsl({h}, {s}%, {l}%)",
        "css_var": f"--color-picked: {hx};",
        "tailwind": f"bg-{tw['name']}",
        "swiftui": f"Color(red: {cr / 255.0:.3f}, green: {cg / 255.0:.3f}, blue: {cb / 255.0:.3f})",
        "flutter": f"Color(0xFF{cr:02X}{cg:02X}{cb:02X})",
    }


def compute_ruler_metrics(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
) -> Dict[str, Any]:
    dx = float(p2[0]) - float(p1[0])
    dy = float(p2[1]) - float(p1[1])
    adx, ady = abs(dx), abs(dy)
    dist = math.hypot(dx, dy)
    angle_deg = math.degrees(math.atan2(-dy, dx)) if dist > 1e-9 else 0.0
    if adx < 1e-9 and ady < 1e-9:
        aspect_ratio = "0:0"
    elif ady < 1e-9:
        aspect_ratio = "∞:1"
    else:
        g = math.gcd(max(1, int(round(adx))), max(1, int(round(ady))))
        rw = max(1, int(round(adx))) // g
        rh = max(1, int(round(ady))) // g
        if rw <= 64 and rh <= 64:
            aspect_ratio = f"{rw}:{rh}"
        else:
            aspect_ratio = f"{adx / ady:.2f}:1"

    w_int = int(round(adx))
    h_int = int(round(ady))
    return {
        "dx": round(dx, 2),
        "dy": round(dy, 2),
        "distance": round(dist, 2),
        "angle_deg": round(angle_deg, 2),
        "aspect_ratio": aspect_ratio,
        "css_width": f"width: {w_int}px;",
        "css_height": f"height: {h_int}px;",
    }


class ColorSwatchStore:
    """将最近拾取的颜色持久化至 `{data_dir}/color_swatches.json`。"""

    def __init__(
        self,
        config_service: Any = None,
        data_dir: Optional[Path | str] = None,
        max_items: int = 48,
    ) -> None:
        self._base_dir = _resolve_data_dir(config_service, data_dir)
        self.store_path = self._base_dir / "color_swatches.json"
        self.max_items = max(1, int(max_items))
        self._lock = threading.Lock()

    def list_swatches(self) -> List[Dict[str, Any]]:
        with self._lock:
            return self._load()

    def _load(self) -> List[Dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        except Exception as exc:
            logger.warning(f"读取色板历史失败: {exc}")
        return []

    def _save(self, items: List[Dict[str, Any]]) -> None:
        tmp = self.store_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def add_swatch(self, r: int, g: int, b: int, *, label: str = "") -> Dict[str, Any]:
        cr, cg, cb = _clamp_byte(r), _clamp_byte(g), _clamp_byte(b)
        hx = rgb_to_hex(cr, cg, cb)
        codes = format_color_codes(cr, cg, cb)
        entry: Dict[str, Any] = {
            "hex": hx,
            "r": cr,
            "g": cg,
            "b": cb,
            "codes": codes,
            "label": str(label or ""),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            items = [it for it in self._load() if str(it.get("hex", "")).upper() != hx]
            items.insert(0, entry)
            self._save(items[: self.max_items])
        return entry

    def remove_swatch(self, hex_code: str) -> bool:
        target = str(hex_code or "").strip().upper()
        with self._lock:
            items = self._load()
            kept = [it for it in items if str(it.get("hex", "")).upper() != target]
            if len(kept) == len(items):
                return False
            self._save(kept)
            return True

    def clear(self) -> None:
        with self._lock:
            self._save([])


def _ensure_macos_loupe_classes() -> Tuple[Any, Any, Any]:
    global _MAC_LOUPE_CLASSES
    if _MAC_LOUPE_CLASSES is not None:
        return _MAC_LOUPE_CLASSES

    import objc
    from AppKit import (
        NSBezierPath,
        NSColor,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
        NSGraphicsContext,
        NSImageInterpolationNone,
        NSObject,
        NSPanel,
        NSView,
    )
    from Foundation import NSDictionary, NSMakePoint, NSMakeRect, NSString

    class MToolsColorLoupePanelV1(NSPanel):
        def canBecomeKeyWindow(self):
            return True

    class MToolsColorLoupeCtrlV1(NSObject):
        @objc.python_method
        def setup(self, *, bg_nsimg, pil_rgb: Image.Image, scale: float, on_picked: Optional[Callable[[Dict[str, Any]], Any]]):
            self.bg_nsimg = bg_nsimg
            self.arr = np.array(pil_rgb)
            self.scale = max(1.0, float(scale))
            self.on_picked = on_picked
            self.panel = None
            self.view = None
            self.cur_pt = (0.0, 0.0)
            self.cur_rgb = (0, 0, 0)
            return self

        @objc.python_method
        def sample_at_view_point(self, vx: float, vy: float, view_h: float) -> Tuple[int, int, int]:
            px = int(round(vx * self.scale))
            py = int(round((view_h - vy) * self.scale))
            h, w = self.arr.shape[:2]
            px = max(0, min(w - 1, px))
            py = max(0, min(h - 1, py))
            pix = self.arr[py, px]
            return int(pix[0]), int(pix[1]), int(pix[2])

        @objc.python_method
        def finish_pick(self) -> None:
            r, g, b = self.cur_rgb
            codes = format_color_codes(r, g, b)
            _copy_text_to_clipboard(codes["hex"])
            cb = self.on_picked
            self.close()
            if callable(cb):
                payload = {"r": r, "g": g, "b": b, **codes}
                threading.Thread(target=lambda: cb(payload), daemon=True).start()

        @objc.python_method
        def close(self) -> None:
            with _ACTIVE_TOOL_LOCK:
                if self in _ACTIVE_TOOL_CTRLS:
                    _ACTIVE_TOOL_CTRLS.remove(self)
            if self.panel is not None:
                try:
                    self.panel.orderOut_(None)
                    self.panel.close()
                except Exception:
                    pass
                self.panel = None
                self.view = None

    class MToolsColorLoupeViewV1(NSView):
        @objc.python_method
        def bind_ctrl(self, ctrl):
            self._ctrl = ctrl

        def acceptsFirstResponder(self):
            return True

        def updateTrackingAreas(self):
            from AppKit import NSTrackingActiveAlways, NSTrackingArea, NSTrackingMouseMoved

            for ta in list(self.trackingAreas() or []):
                self.removeTrackingArea_(ta)
            area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(), NSTrackingMouseMoved | NSTrackingActiveAlways, self, None
            )
            self.addTrackingArea_(area)

        def mouseMoved_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.cur_pt = (float(pt.x), float(pt.y))
            ctrl.cur_rgb = ctrl.sample_at_view_point(pt.x, pt.y, float(self.bounds().size.height))
            self.setNeedsDisplay_(True)

        def mouseDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.cur_rgb = ctrl.sample_at_view_point(pt.x, pt.y, float(self.bounds().size.height))
            ctrl.finish_pick()

        def rightMouseDown_(self, _event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is not None:
                ctrl.close()

        def keyDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is not None and int(event.keyCode()) == 53:
                ctrl.close()

        def drawRect_(self, _rect):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.bg_nsimg is None:
                return
            bounds = self.bounds()
            ctrl.bg_nsimg.drawInRect_(bounds)

            vx, vy = ctrl.cur_pt
            vh = float(bounds.size.height)
            vw = float(bounds.size.width)
            box_sz = 128.0
            lx = vx + 22.0 if vx + 22.0 + box_sz < vw else vx - 22.0 - box_sz
            ly = vy + 22.0 if vy + 22.0 + box_sz + 30.0 < vh else vy - 22.0 - box_sz - 30.0

            # 放大镜像素采样
            h, w = ctrl.arr.shape[:2]
            cx = int(round(vx * ctrl.scale))
            cy = int(round((vh - vy) * ctrl.scale))
            rad = 7
            grid_sz = rad * 2 + 1
            cell = box_sz / grid_sz
            ctx = NSGraphicsContext.currentContext()
            if ctx is not None:
                ctx.saveGraphicsState()
                ctx.setImageInterpolation_(NSImageInterpolationNone)
            NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.92).setFill()
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(lx - 2, ly - 32, box_sz + 4, box_sz + 36), 8.0, 8.0
            ).fill()
            for dy in range(-rad, rad + 1):
                sy = max(0, min(h - 1, cy + dy))
                for dx in range(-rad, rad + 1):
                    sx = max(0, min(w - 1, cx + dx))
                    pr, pg, pb = ctrl.arr[sy, sx]
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(
                        pr / 255.0, pg / 255.0, pb / 255.0, 1.0
                    ).setFill()
                    rx = lx + (dx + rad) * cell
                    ry = ly + (rad - dy) * cell
                    NSBezierPath.bezierPathWithRect_(NSMakeRect(rx, ry, cell + 0.5, cell + 0.5)).fill()
            if ctx is not None:
                ctx.restoreGraphicsState()

            # 中心准星
            mid_x = lx + rad * cell
            mid_y = ly + rad * cell
            NSColor.whiteColor().setStroke()
            bp = NSBezierPath.bezierPathWithRect_(NSMakeRect(mid_x, mid_y, cell, cell))
            bp.setLineWidth_(1.5)
            bp.stroke()

            hx = rgb_to_hex(*ctrl.cur_rgb)
            txt = f"{hx}  ({ctrl.cur_rgb[0]},{ctrl.cur_rgb[1]},{ctrl.cur_rgb[2]})"
            attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                [NSFont.monospacedSystemFontOfSize_weight_(11.0, 0.3), NSColor.whiteColor()],
                [NSFontAttributeName, NSForegroundColorAttributeName],
            )
            NSString.stringWithString_(txt).drawAtPoint_withAttributes_(
                NSMakePoint(lx + 6.0, ly - 24.0), attrs
            )

    _MAC_LOUPE_CLASSES = (MToolsColorLoupePanelV1, MToolsColorLoupeViewV1, MToolsColorLoupeCtrlV1)
    return _MAC_LOUPE_CLASSES


def _ensure_macos_ruler_classes() -> Tuple[Any, Any, Any]:
    global _MAC_RULER_CLASSES
    if _MAC_RULER_CLASSES is not None:
        return _MAC_RULER_CLASSES

    import objc
    from AppKit import (
        NSBezierPath,
        NSColor,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
        NSObject,
        NSPanel,
        NSView,
    )
    from Foundation import NSDictionary, NSMakePoint, NSMakeRect, NSString

    class MToolsRulerPanelV1(NSPanel):
        def canBecomeKeyWindow(self):
            return True

    class MToolsRulerCtrlV1(NSObject):
        @objc.python_method
        def setup(self, *, bg_nsimg, scale: float, on_measured: Optional[Callable[[Dict[str, Any]], Any]]):
            self.bg_nsimg = bg_nsimg
            self.scale = max(1.0, float(scale))
            self.on_measured = on_measured
            self.panel = None
            self.view = None
            self.p1: Optional[Tuple[float, float]] = None
            self.p2: Optional[Tuple[float, float]] = None
            self.cursor_pt: Tuple[float, float] = (0.0, 0.0)
            return self

        @objc.python_method
        def close(self) -> None:
            with _ACTIVE_TOOL_LOCK:
                if self in _ACTIVE_TOOL_CTRLS:
                    _ACTIVE_TOOL_CTRLS.remove(self)
            if self.panel is not None:
                try:
                    self.panel.orderOut_(None)
                    self.panel.close()
                except Exception:
                    pass
                self.panel = None
                self.view = None

    class MToolsRulerViewV1(NSView):
        @objc.python_method
        def bind_ctrl(self, ctrl):
            self._ctrl = ctrl

        def acceptsFirstResponder(self):
            return True

        def updateTrackingAreas(self):
            from AppKit import NSTrackingActiveAlways, NSTrackingArea, NSTrackingMouseMoved

            for ta in list(self.trackingAreas() or []):
                self.removeTrackingArea_(ta)
            area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(), NSTrackingMouseMoved | NSTrackingActiveAlways, self, None
            )
            self.addTrackingArea_(area)

        def _to_top_left_px(self, pt) -> Tuple[float, float]:
            ctrl = self._ctrl
            vh = float(self.bounds().size.height)
            return float(pt.x) * ctrl.scale, (vh - float(pt.y)) * ctrl.scale

        def mouseMoved_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.cursor_pt = (float(pt.x), float(pt.y))
            if ctrl.p1 is not None:
                ctrl.p2 = (float(pt.x), float(pt.y))
            self.setNeedsDisplay_(True)

        def mouseDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.p1 = (float(pt.x), float(pt.y))
            ctrl.p2 = (float(pt.x), float(pt.y))
            self.setNeedsDisplay_(True)

        def mouseDragged_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.p2 = (float(pt.x), float(pt.y))
            ctrl.cursor_pt = (float(pt.x), float(pt.y))
            self.setNeedsDisplay_(True)

        def mouseUp_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.p1 is None:
                return
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            ctrl.p2 = (float(pt.x), float(pt.y))
            p1_px = self._to_top_left_px(NSMakePoint(*ctrl.p1))
            p2_px = self._to_top_left_px(NSMakePoint(*ctrl.p2))
            metrics = compute_ruler_metrics(p1_px, p2_px)
            cb = ctrl.on_measured
            if metrics["distance"] >= 2.0:
                ctrl.close()
                if callable(cb):
                    threading.Thread(target=lambda: cb(metrics), daemon=True).start()

        def rightMouseDown_(self, _event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is not None:
                ctrl.close()

        def keyDown_(self, event):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is not None and int(event.keyCode()) == 53:
                ctrl.close()

        def drawRect_(self, _rect):
            ctrl = getattr(self, "_ctrl", None)
            if ctrl is None or ctrl.bg_nsimg is None:
                return
            bounds = self.bounds()
            vw, vh = float(bounds.size.width), float(bounds.size.height)
            ctrl.bg_nsimg.drawInRect_(bounds)
            NSColor.colorWithCalibratedWhite_alpha_(0.0, 0.14).setFill()
            NSBezierPath.bezierPathWithRect_(bounds).fill()

            # 十字辅助线
            cx, cy = ctrl.cursor_pt
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.74, 0.97, 0.45).setStroke()
            guide = NSBezierPath.bezierPath()
            guide.moveToPoint_(NSMakePoint(0, cy))
            guide.lineToPoint_(NSMakePoint(vw, cy))
            guide.moveToPoint_(NSMakePoint(cx, 0))
            guide.lineToPoint_(NSMakePoint(cx, vh))
            guide.setLineWidth_(1.0)
            guide.stroke()

            if ctrl.p1 is not None and ctrl.p2 is not None:
                x1, y1 = ctrl.p1
                x2, y2 = ctrl.p2
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.45, 0.09, 0.95).setStroke()
                line = NSBezierPath.bezierPath()
                line.moveToPoint_(NSMakePoint(x1, y1))
                line.lineToPoint_(NSMakePoint(x2, y2))
                line.setLineWidth_(2.0)
                line.stroke()

                rx, ry = min(x1, x2), min(y1, y2)
                rw, rh = abs(x2 - x1), abs(y2 - y1)
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.74, 0.97, 0.80).setStroke()
                rect_bp = NSBezierPath.bezierPathWithRect_(NSMakeRect(rx, ry, rw, rh))
                rect_bp.setLineWidth_(1.2)
                rect_bp.stroke()

                p1_px = self._to_top_left_px(NSMakePoint(x1, y1))
                p2_px = self._to_top_left_px(NSMakePoint(x2, y2))
                m = compute_ruler_metrics(p1_px, p2_px)
                hud = f"W {abs(m['dx']):.0f}px  H {abs(m['dy']):.0f}px  D {m['distance']:.1f}px  {m['angle_deg']:.1f}°"
                hud_w, hud_h = 310.0, 28.0
                hx = min(vw - hud_w - 8.0, max(8.0, x2 + 14.0))
                hy = min(vh - hud_h - 8.0, max(8.0, y2 + 14.0))
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.07, 0.09, 0.14, 0.92).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(hx, hy, hud_w, hud_h), 6.0, 6.0
                ).fill()
                attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [NSFont.monospacedSystemFontOfSize_weight_(11.5, 0.3), NSColor.whiteColor()],
                    [NSFontAttributeName, NSForegroundColorAttributeName],
                )
                NSString.stringWithString_(hud).drawAtPoint_withAttributes_(
                    NSMakePoint(hx + 10.0, hy + 7.0), attrs
                )

    _MAC_RULER_CLASSES = (MToolsRulerPanelV1, MToolsRulerViewV1, MToolsRulerCtrlV1)
    return _MAC_RULER_CLASSES


def launch_screen_color_picker(
    on_picked: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Dict[str, Any]:
    """启动全屏放大镜取色器浮层；点击拾取并回调 on_picked(color_dict)，Esc/右键取消。"""
    if not _is_gui_available():
        return {"ok": False, "error": "当前环境为无图形界面（headless），无法启动屏幕取色器"}

    shot, scale, err = _grab_fullscreen_pil()
    if shot is None:
        return {"ok": False, "error": err or "截屏失败，无法启动取色器"}

    if sys.platform == "darwin":
        try:
            from AppKit import (
                NSBackingStoreBuffered,
                NSColor,
                NSScreen,
                NSScreenSaverWindowLevel,
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
                NSWindowStyleMaskBorderless,
            )
            from Foundation import NSOperationQueue

            def _mount() -> None:
                try:
                    PanelCls, ViewCls, CtrlCls = _ensure_macos_loupe_classes()
                    screen = NSScreen.mainScreen()
                    frame = screen.frame()
                    ns_img = _pil_to_nsimage(shot, frame.size.width, frame.size.height)
                    ctrl = CtrlCls.alloc().init().setup(
                        bg_nsimg=ns_img, pil_rgb=shot, scale=scale, on_picked=on_picked
                    )
                    panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
                        frame, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False
                    )
                    panel._ctrl = ctrl
                    ctrl.panel = panel
                    panel.setOpaque_(True)
                    panel.setBackgroundColor_(NSColor.blackColor())
                    panel.setLevel_(NSScreenSaverWindowLevel)
                    panel.setCollectionBehavior_(
                        NSWindowCollectionBehaviorCanJoinAllSpaces
                        | NSWindowCollectionBehaviorFullScreenAuxiliary
                    )
                    view = ViewCls.alloc().initWithFrame_(
                        panel.contentView().bounds()
                    )
                    view.bind_ctrl(ctrl)
                    ctrl.view = view
                    panel.setContentView_(view)
                    panel.makeKeyAndOrderFront_(None)
                    panel.makeFirstResponder_(view)
                    with _ACTIVE_TOOL_LOCK:
                        _ACTIVE_TOOL_CTRLS.append(ctrl)
                except Exception as exc:
                    logger.error(f"启动 macOS 屏幕取色器失败: {exc}", exc_info=True)

            NSOperationQueue.mainQueue().addOperationWithBlock_(_mount)
            return {"ok": True, "backend": "macos-pyobjc"}
        except Exception as exc:
            return {"ok": False, "error": f"PyObjC 取色器启动失败: {exc}"}

    # Windows / Linux tkinter 放大镜取色器
    def _tk_picker() -> None:
        try:
            import tkinter as tk
            from PIL import ImageTk

            arr = np.array(shot)
            root = tk.Tk()
            root.attributes("-fullscreen", True)
            root.attributes("-topmost", True)
            root.config(cursor="crosshair")
            canvas = tk.Canvas(root, highlightthickness=0)
            canvas.pack(fill=tk.BOTH, expand=True)
            bg_photo = ImageTk.PhotoImage(shot)
            canvas.create_image(0, 0, anchor=tk.NW, image=bg_photo)
            hud = canvas.create_rectangle(12, 12, 260, 48, fill="#111827", outline="#38BDF8")
            hud_txt = canvas.create_text(22, 30, anchor=tk.W, fill="#F8FAFC", font=("Consolas", 11), text="")

            def _move(evt):
                x = max(0, min(arr.shape[1] - 1, int(evt.x)))
                y = max(0, min(arr.shape[0] - 1, int(evt.y)))
                r, g, b = int(arr[y, x, 0]), int(arr[y, x, 1]), int(arr[y, x, 2])
                hx = rgb_to_hex(r, g, b)
                canvas.itemconfig(hud_txt, text=f"{hx}  rgb({r}, {g}, {b})")

            def _click(evt):
                x = max(0, min(arr.shape[1] - 1, int(evt.x)))
                y = max(0, min(arr.shape[0] - 1, int(evt.y)))
                r, g, b = int(arr[y, x, 0]), int(arr[y, x, 1]), int(arr[y, x, 2])
                codes = format_color_codes(r, g, b)
                _copy_text_to_clipboard(codes["hex"])
                root.destroy()
                if callable(on_picked):
                    on_picked({"r": r, "g": g, "b": b, **codes})

            canvas.bind("<Motion>", _move)
            canvas.bind("<Button-1>", _click)
            canvas.bind("<Button-3>", lambda _e: root.destroy())
            root.bind("<Escape>", lambda _e: root.destroy())
            root.mainloop()
        except Exception as exc:
            logger.debug(f"tkinter 取色器异常: {exc}")

    threading.Thread(target=_tk_picker, daemon=True, name="tk-color-picker").start()
    return {"ok": True, "backend": "tkinter"}


def launch_screen_ruler(
    on_measured: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Dict[str, Any]:
    """启动全屏像素标尺浮层；拖拽测量两点后回调 on_measured(metrics_dict)，Esc/右键取消。"""
    if not _is_gui_available():
        return {"ok": False, "error": "当前环境为无图形界面（headless），无法启动像素标尺"}

    shot, scale, err = _grab_fullscreen_pil()
    if shot is None:
        return {"ok": False, "error": err or "截屏失败，无法启动像素标尺"}

    if sys.platform == "darwin":
        try:
            from AppKit import (
                NSBackingStoreBuffered,
                NSColor,
                NSScreen,
                NSScreenSaverWindowLevel,
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
                NSWindowStyleMaskBorderless,
            )
            from Foundation import NSOperationQueue

            def _mount() -> None:
                try:
                    PanelCls, ViewCls, CtrlCls = _ensure_macos_ruler_classes()
                    screen = NSScreen.mainScreen()
                    frame = screen.frame()
                    ns_img = _pil_to_nsimage(shot, frame.size.width, frame.size.height)
                    ctrl = CtrlCls.alloc().init().setup(
                        bg_nsimg=ns_img, scale=scale, on_measured=on_measured
                    )
                    panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
                        frame, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False
                    )
                    panel._ctrl = ctrl
                    ctrl.panel = panel
                    panel.setOpaque_(True)
                    panel.setBackgroundColor_(NSColor.blackColor())
                    panel.setLevel_(NSScreenSaverWindowLevel)
                    panel.setCollectionBehavior_(
                        NSWindowCollectionBehaviorCanJoinAllSpaces
                        | NSWindowCollectionBehaviorFullScreenAuxiliary
                    )
                    view = ViewCls.alloc().initWithFrame_(
                        panel.contentView().bounds()
                    )
                    view.bind_ctrl(ctrl)
                    ctrl.view = view
                    panel.setContentView_(view)
                    panel.makeKeyAndOrderFront_(None)
                    panel.makeFirstResponder_(view)
                    with _ACTIVE_TOOL_LOCK:
                        _ACTIVE_TOOL_CTRLS.append(ctrl)
                except Exception as exc:
                    logger.error(f"启动 macOS 像素标尺失败: {exc}", exc_info=True)

            NSOperationQueue.mainQueue().addOperationWithBlock_(_mount)
            return {"ok": True, "backend": "macos-pyobjc"}
        except Exception as exc:
            return {"ok": False, "error": f"PyObjC 像素标尺启动失败: {exc}"}

    # Windows / Linux tkinter 标尺
    def _tk_ruler() -> None:
        try:
            import tkinter as tk
            from PIL import ImageTk

            root = tk.Tk()
            root.attributes("-fullscreen", True)
            root.attributes("-topmost", True)
            root.config(cursor="crosshair")
            canvas = tk.Canvas(root, highlightthickness=0)
            canvas.pack(fill=tk.BOTH, expand=True)
            bg_photo = ImageTk.PhotoImage(shot)
            canvas.create_image(0, 0, anchor=tk.NW, image=bg_photo)

            state = {"p1": None, "rect": None, "line": None, "label": None}

            def _down(evt):
                state["p1"] = (evt.x, evt.y)

            def _drag(evt):
                if state["p1"] is None:
                    return
                x1, y1 = state["p1"]
                x2, y2 = evt.x, evt.y
                for key in ("rect", "line", "label"):
                    if state[key] is not None:
                        canvas.delete(state[key])
                state["rect"] = canvas.create_rectangle(x1, y1, x2, y2, outline="#38BDF8", width=1)
                state["line"] = canvas.create_line(x1, y1, x2, y2, fill="#F97316", width=2)
                m = compute_ruler_metrics((x1, y1), (x2, y2))
                txt = f"W {abs(m['dx']):.0f}px  H {abs(m['dy']):.0f}px  D {m['distance']:.1f}px  {m['angle_deg']:.1f}°"
                state["label"] = canvas.create_text(x2 + 12, y2 + 12, anchor=tk.NW, fill="#FFFFFF", text=txt)

            def _up(evt):
                if state["p1"] is None:
                    return
                m = compute_ruler_metrics(state["p1"], (evt.x, evt.y))
                if m["distance"] >= 2.0:
                    root.destroy()
                    if callable(on_measured):
                        on_measured(m)

            canvas.bind("<Button-1>", _down)
            canvas.bind("<B1-Motion>", _drag)
            canvas.bind("<ButtonRelease-1>", _up)
            canvas.bind("<Button-3>", lambda _e: root.destroy())
            root.bind("<Escape>", lambda _e: root.destroy())
            root.mainloop()
        except Exception as exc:
            logger.debug(f"tkinter 像素标尺异常: {exc}")

    threading.Thread(target=_tk_ruler, daemon=True, name="tk-screen-ruler").start()
    return {"ok": True, "backend": "tkinter"}
