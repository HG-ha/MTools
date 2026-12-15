# -*- coding: utf-8 -*-
"""原位贴合截图翻译悬浮窗（支持点击一键切换「译文 / 原文」、拖动贴图、复制原文/译文、Esc 关闭）。

跨平台原生实现（零额外依赖）：
- 图像合成：Pillow + NumPy 自适应局部背景采样抹除与高对比度 Retina 字体排版
- macOS：PyObjC 无边框置顶 NSPanel（像素级对齐原屏幕选区，不阻塞 Flet 事件循环）
- Windows：ctypes Win32 WS_POPUP | WS_EX_TOPMOST 原生顶层贴图窗口
"""

from __future__ import annotations

import io
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from utils.logger import logger


_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
_ACTIVE_OVERLAY_LOCK = threading.Lock()
_ACTIVE_MAC_OVERLAY: Any = None
_ACTIVE_WIN32_HWND: int = 0


def _candidate_cjk_font_paths() -> List[str]:
    if sys.platform == "darwin":
        return [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/Supplemental/Songti.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        fdir = os.path.join(windir, "Fonts")
        return [
            os.path.join(fdir, "msyh.ttc"),
            os.path.join(fdir, "msyhbd.ttc"),
            os.path.join(fdir, "simhei.ttf"),
            os.path.join(fdir, "simsun.ttc"),
            os.path.join(fdir, "segoeui.ttf"),
        ]
    return [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]


def _load_cjk_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(10, min(220, int(size_px)))
    for fp in _candidate_cjk_font_paths():
        key = (fp, px)
        cached = _FONT_CACHE.get(key)
        if cached is not None:
            return cached
        if os.path.isfile(fp):
            try:
                font = ImageFont.truetype(fp, px)
                _FONT_CACHE[key] = font
                return font
            except Exception:
                continue
    return ImageFont.load_default()


def _needs_space_join(left: str, right: str) -> bool:
    if not left or not right:
        return False
    a, b = left[-1], right[0]
    return a.isascii() and b.isascii() and (a.isalnum() or a in ",.;:!?)]") and b.isalnum()


def merge_ocr_line_boxes(
    ocr_results: Sequence[Tuple[Any, str, float]],
    img_w: int,
    img_h: int,
) -> List[Dict[str, Any]]:
    """将 OCR 文本框按阅读顺序排序，并合并同一视觉行内紧邻的碎片框。"""
    raw_boxes: List[Dict[str, Any]] = []
    for quad, text, conf in ocr_results or []:
        clean_t = str(text or "").strip()
        if not clean_t or not quad:
            continue
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
        x1 = max(0, min(img_w - 2, int(round(min(xs)))))
        y1 = max(0, min(img_h - 2, int(round(min(ys)))))
        x2 = max(x1 + 2, min(img_w, int(round(max(xs)))))
        y2 = max(y1 + 2, min(img_h, int(round(max(ys)))))
        raw_boxes.append({
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "src_text": clean_t,
            "conf": float(conf or 0.0),
        })

    if not raw_boxes:
        return []

    # 先按垂直中心粗分行，再在同行按 x1 排序合并紧邻块
    raw_boxes.sort(key=lambda b: ((b["y1"] + b["y2"]) * 0.5, b["x1"]))
    lines: List[List[Dict[str, Any]]] = []
    for box in raw_boxes:
        cy = (box["y1"] + box["y2"]) * 0.5
        bh = max(4, box["y2"] - box["y1"])
        placed = False
        for line_group in reversed(lines[-4:]):
            ref_y1 = min(x["y1"] for x in line_group)
            ref_y2 = max(x["y2"] for x in line_group)
            ref_cy = (ref_y1 + ref_y2) * 0.5
            ref_h = max(4, ref_y2 - ref_y1)
            if abs(cy - ref_cy) <= 0.46 * min(bh, ref_h):
                line_group.append(box)
                placed = True
                break
        if not placed:
            lines.append([box])

    merged: List[Dict[str, Any]] = []
    for line_group in lines:
        line_group.sort(key=lambda b: b["x1"])
        cur = dict(line_group[0])
        for nxt in line_group[1:]:
            cur_h = max(4, cur["y2"] - cur["y1"])
            nxt_h = max(4, nxt["y2"] - nxt["y1"])
            gap = nxt["x1"] - cur["x2"]
            if gap <= 1.35 * max(cur_h, nxt_h):
                sep = " " if _needs_space_join(cur["src_text"], nxt["src_text"]) else ""
                cur["src_text"] = f"{cur['src_text']}{sep}{nxt['src_text']}"
                cur["x1"] = min(cur["x1"], nxt["x1"])
                cur["y1"] = min(cur["y1"], nxt["y1"])
                cur["x2"] = max(cur["x2"], nxt["x2"])
                cur["y2"] = max(cur["y2"], nxt["y2"])
            else:
                merged.append(cur)
                cur = dict(nxt)
        merged.append(cur)

    for item in merged:
        item["bbox"] = (item["x1"], item["y1"], item["x2"], item["y2"])
    return merged


def _sample_bg_and_fg_colors(
    arr: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    """从文字框边缘采样局部背景色，并推导高对比度前景色（保留明显的彩色文字色调）。"""
    h, w = arr.shape[:2]
    pad = max(2, min(6, int(round((y2 - y1) * 0.12))))
    ox1 = max(0, x1 - pad)
    oy1 = max(0, y1 - pad)
    ox2 = min(w, x2 + pad)
    oy2 = min(h, y2 + pad)

    ring_chunks: List[np.ndarray] = []
    ring_t = min(3, max(1, (oy2 - oy1) // 4))
    if oy1 + ring_t <= oy2:
        ring_chunks.append(arr[oy1 : oy1 + ring_t, ox1:ox2].reshape(-1, 3))
        ring_chunks.append(arr[max(oy1, oy2 - ring_t) : oy2, ox1:ox2].reshape(-1, 3))
    if ox1 + ring_t <= ox2:
        ring_chunks.append(arr[oy1:oy2, ox1 : ox1 + ring_t].reshape(-1, 3))
        ring_chunks.append(arr[oy1:oy2, max(ox1, ox2 - ring_t) : ox2].reshape(-1, 3))

    if ring_chunks:
        ring_pts = np.concatenate(ring_chunks, axis=0)
    else:
        ring_pts = arr[oy1:oy2, ox1:ox2].reshape(-1, 3)

    if ring_pts.size == 0:
        return (28, 32, 40), (245, 247, 250)

    bg_med = np.median(ring_pts, axis=0)
    bg_rgb = (int(round(bg_med[0])), int(round(bg_med[1])), int(round(bg_med[2])))
    bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]

    # 分析框内与背景温差最大的前 12% 像素（即原文字笔画颜色）
    inner = arr[y1:y2, x1:x2].reshape(-1, 3)
    if inner.shape[0] >= 16:
        diffs = np.linalg.norm(inner.astype(np.float32) - bg_med.astype(np.float32), axis=1)
        k_top = max(4, inner.shape[0] // 8)
        max_diff = float(np.max(diffs))
        if max_diff >= 72.0:
            top_idx = np.argpartition(diffs, -k_top)[-k_top:]
            fg_med = np.median(inner[top_idx], axis=0)
            fg_cand = (int(round(fg_med[0])), int(round(fg_med[1])), int(round(fg_med[2])))
            fg_lum = 0.299 * fg_cand[0] + 0.587 * fg_cand[1] + 0.114 * fg_cand[2]
            if abs(fg_lum - bg_lum) >= 95.0:
                return bg_rgb, fg_cand

    fg_rgb = (246, 248, 252) if bg_lum < 134.0 else (20, 23, 31)
    return bg_rgb, fg_rgb


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: Any) -> Tuple[int, int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1]), int(bbox[1])


def _wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int, max_lines: int = 2) -> List[str]:
    if not text:
        return [""]
    lines: List[str] = []
    cur = ""
    for ch in text:
        cand = cur + ch
        w, _, _ = _measure_text(draw, cand, font)
        if w <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur.rstrip())
            cur = ch.lstrip()
            if len(lines) >= max_lines - 1:
                break
    used = sum(len(x) for x in lines)
    # 拼回剩余文本到最后一行
    idx_rest = text.find(cur, used) if cur else used
    tail = text[idx_rest:] if idx_rest >= 0 else cur
    if tail:
        lines.append(tail.strip())
    return lines[:max_lines] or [text]


def render_inplace_translated_image(
    orig_rgb: Image.Image,
    blocks: Sequence[Dict[str, Any]],
) -> Image.Image:
    """在原截图对应文字坐标处无痕抹除底字并原位绘制高对比度译文（保持原始 Retina 分辨率）。"""
    base = orig_rgb.convert("RGB")
    if not blocks:
        return base.copy()

    arr = np.array(base)
    img_h, img_w = arr.shape[:2]

    # 第 1 步：绘制柔和羽化的背景色块覆盖原文字
    patch_layer = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    patch_draw = ImageDraw.Draw(patch_layer)
    block_styles: List[Tuple[Dict[str, Any], Tuple[int, int, int], Tuple[int, int, int]]] = []

    for blk in blocks:
        dst = str(blk.get("dst_text") or blk.get("src_text") or "").strip()
        if not dst:
            continue
        x1, y1, x2, y2 = blk["bbox"]
        bh = max(6, y2 - y1)
        pad_x = max(2, min(8, int(round(bh * 0.14))))
        pad_y = max(1, min(6, int(round(bh * 0.10))))
        bg_rgb, fg_rgb = _sample_bg_and_fg_colors(arr, x1, y1, x2, y2)
        block_styles.append((blk, bg_rgb, fg_rgb))
        rx1 = max(0, x1 - pad_x)
        ry1 = max(0, y1 - pad_y)
        rx2 = min(img_w, x2 + pad_x)
        ry2 = min(img_h, y2 + pad_y)
        rad = max(3, min(10, bh // 4))
        patch_draw.rounded_rectangle(
            [rx1, ry1, rx2, ry2],
            radius=rad,
            fill=(bg_rgb[0], bg_rgb[1], bg_rgb[2], 246),
        )

    # 轻微高斯柔化边缘 0.8px 让原位底色与背景自然融合
    feathered = patch_layer.filter(ImageFilter.GaussianBlur(radius=0.75))
    composed_rgba = Image.alpha_composite(base.convert("RGBA"), feathered)
    canvas = composed_rgba.convert("RGB")
    draw = ImageDraw.Draw(canvas)

    # 第 2 步：在原框位置自适应字号居中绘制译文
    for blk, _bg_rgb, fg_rgb in block_styles:
        dst = str(blk.get("dst_text") or blk.get("src_text") or "").strip()
        x1, y1, x2, y2 = blk["bbox"]
        bw = max(12, x2 - x1)
        bh = max(10, y2 - y1)
        avail_w = min(int(round(bw * 1.06)), max(bw, img_w - x1 - 3))

        start_px = max(11, int(round(bh * 0.80)))
        min_px = max(10, int(round(bh * 0.44)))
        chosen_font = _load_cjk_font(start_px)
        tw, th, t_top = _measure_text(draw, dst, chosen_font)

        if tw > avail_w and tw > 0:
            est_px = max(min_px, int(start_px * avail_w / float(tw)))
            for try_px in range(est_px, min_px - 1, -1):
                chosen_font = _load_cjk_font(try_px)
                tw, th, t_top = _measure_text(draw, dst, chosen_font)
                if tw <= avail_w:
                    break

        # 若缩到最小单行字号仍显著超宽且框高足够，自动折为双行紧凑排布
        if tw > avail_w * 1.12 and bh >= 28:
            two_px = max(10, min(start_px, int(round(bh * 0.46))))
            font2 = _load_cjk_font(two_px)
            lines = _wrap_text_lines(draw, dst, font2, avail_w, max_lines=2)
            line_metrics = [_measure_text(draw, ln, font2) for ln in lines]
            line_gap = max(1, two_px // 6)
            total_h = sum(m[1] for m in line_metrics) + line_gap * (len(lines) - 1)
            cur_y = y1 + (bh - total_h) * 0.5
            for ln, (_lw, lh, l_top) in zip(lines, line_metrics):
                draw.text((x1, cur_y - l_top), ln, fill=fg_rgb, font=font2)
                cur_y += lh + line_gap
        else:
            ty = y1 + (bh - th) * 0.5 - t_top
            draw.text((x1, ty), dst, fill=fg_rgb, font=chosen_font)

    return canvas


def dismiss_active_translate_overlay() -> bool:
    """关闭当前已打开的原位翻译悬浮窗（如果存在）。"""
    global _ACTIVE_MAC_OVERLAY, _ACTIVE_WIN32_HWND
    if sys.platform == "darwin":
        with _ACTIVE_OVERLAY_LOCK:
            ctrl = _ACTIVE_MAC_OVERLAY
            _ACTIVE_MAC_OVERLAY = None
        if ctrl is not None:
            try:
                from Foundation import NSOperationQueue

                NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.closeOverlay())
                return True
            except Exception:
                pass
    elif sys.platform == "win32":
        with _ACTIVE_OVERLAY_LOCK:
            hwnd = _ACTIVE_WIN32_HWND
            _ACTIVE_WIN32_HWND = 0
        if hwnd:
            try:
                import ctypes

                ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                return True
            except Exception:
                pass
    return False


# ═══════════════════════════════════════════════════════════════════
#  macOS 原生原位贴合悬浮窗（PyObjC NSPanel，零焦点劫持、Retina 原生锐度）
# ═══════════════════════════════════════════════════════════════════

_MAC_OVERLAY_CLASSES = None


def _ensure_macos_overlay_classes():
    global _MAC_OVERLAY_CLASSES
    if _MAC_OVERLAY_CLASSES is not None:
        return _MAC_OVERLAY_CLASSES

    import objc
    from AppKit import (
        NSBezierPath,
        NSColor,
        NSCompositingOperationSourceOver,
        NSCursor,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
        NSPanel,
        NSParagraphStyleAttributeName,
        NSTrackingActiveAlways,
        NSTrackingArea,
        NSTrackingInVisibleRect,
        NSTrackingMouseEnteredAndExited,
        NSTrackingMouseMoved,
        NSView,
    )
    from Foundation import (
        NSAttributedString,
        NSDictionary,
        NSMakePoint,
        NSMakeRect,
        NSMutableParagraphStyle,
        NSObject,
        NSZeroRect,
    )

    try:
        PanelCls = objc.lookUpClass("MToolsTranslateOverlayPanelV1")
        ViewCls = objc.lookUpClass("MToolsTranslateOverlayViewV1")
        CtrlCls = objc.lookUpClass("MToolsTranslateOverlayCtrlV1")
        _MAC_OVERLAY_CLASSES = (PanelCls, ViewCls, CtrlCls)
        return _MAC_OVERLAY_CLASSES
    except objc.nosuchclass_error:
        pass

    class MToolsTranslateOverlayPanelV1(NSPanel):
        def canBecomeKeyWindow(self):
            return True

        def canBecomeMainWindow(self):
            return False

        def keyDown_(self, event):
            code = int(event.keyCode())
            if code == 53:  # ESC
                if getattr(self, "_ctrl", None) is not None:
                    self._ctrl.closeOverlay()
                return
            if code in (49, 48):  # Space / Tab -> 切换原文/译文
                if getattr(self, "_ctrl", None) is not None:
                    self._ctrl.toggleMode()
                return
            chars = (event.charactersIgnoringModifiers() or "").lower()
            flags = int(event.modifierFlags())
            if chars == "c" and (flags & (1 << 20)):  # Cmd+C
                if getattr(self, "_ctrl", None) is not None:
                    self._ctrl.copyActiveText()
                return
            objc.super(MToolsTranslateOverlayPanelV1, self).keyDown_(event)

    class MToolsTranslateOverlayViewV1(NSView):
        def initWithFrame_(self, frame):
            self = objc.super(MToolsTranslateOverlayViewV1, self).initWithFrame_(frame)
            if self is None:
                return None
            self._ctrl = None
            self._hover_btn: Optional[str] = None
            self._mouse_down_screen = None
            self._win_origin_start = None
            self._did_drag = False
            self._pressed_btn: Optional[str] = None
            ta = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(),
                NSTrackingMouseMoved
                | NSTrackingMouseEnteredAndExited
                | NSTrackingActiveAlways
                | NSTrackingInVisibleRect,
                self,
                None,
            )
            self.addTrackingArea_(ta)
            return self

        @objc.python_method
        def bind_ctrl(self, ctrl):
            self._ctrl = ctrl
            return self

        def acceptsFirstResponder(self):
            return True

        def acceptsFirstMouse_(self, _event):
            return True

        @objc.python_method
        def _hit_button(self, pt) -> Optional[str]:
            for bid, rc in self._ctrl.button_rects:
                if (
                    rc.origin.x <= pt.x <= rc.origin.x + rc.size.width
                    and rc.origin.y <= pt.y <= rc.origin.y + rc.size.height
                ):
                    return bid
            return None

        @objc.python_method
        def _in_rect(self, pt, rc) -> bool:
            return bool(
                rc.origin.x <= pt.x <= rc.origin.x + rc.size.width
                and rc.origin.y <= pt.y <= rc.origin.y + rc.size.height
            )

        def mouseMoved_(self, event):
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            hit = self._hit_button(pt)
            if hit != self._hover_btn:
                self._hover_btn = hit
                self.setNeedsDisplay_(True)
            if hit or self._in_rect(pt, self._ctrl.img_rect):
                NSCursor.pointingHandCursor().set()
            else:
                NSCursor.arrowCursor().set()

        def mouseExited_(self, _event):
            if self._hover_btn is not None:
                self._hover_btn = None
                self.setNeedsDisplay_(True)
            NSCursor.arrowCursor().set()

        def rightMouseDown_(self, _event):
            self._ctrl.closeOverlay()

        def mouseDown_(self, event):
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            self._pressed_btn = self._hit_button(pt)
            self._did_drag = False
            win = self.window()
            if win is not None:
                self._mouse_down_screen = win.convertPointToScreen_(event.locationInWindow())
                self._win_origin_start = win.frame().origin

        def mouseDragged_(self, event):
            if self._pressed_btn is not None or self._mouse_down_screen is None:
                return
            win = self.window()
            if win is None:
                return
            cur_screen = win.convertPointToScreen_(event.locationInWindow())
            dx = cur_screen.x - self._mouse_down_screen.x
            dy = cur_screen.y - self._mouse_down_screen.y
            if not self._did_drag and math.hypot(dx, dy) < 4.5:
                return
            self._did_drag = True
            win.setFrameOrigin_(
                NSMakePoint(self._win_origin_start.x + dx, self._win_origin_start.y + dy)
            )

        def mouseUp_(self, event):
            pt = self.convertPoint_fromView_(event.locationInWindow(), None)
            if self._pressed_btn is not None:
                rel_btn = self._hit_button(pt)
                btn_id = self._pressed_btn
                self._pressed_btn = None
                if rel_btn == btn_id:
                    self._ctrl.handleButton_(btn_id)
                return
            if not self._did_drag and self._in_rect(pt, self._ctrl.img_rect):
                self._ctrl.toggleMode()

        @objc.python_method
        def _draw_centered_label(self, text: str, rc, size: float, bold: bool, color) -> None:
            font = NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size)
            para = NSMutableParagraphStyle.alloc().init()
            para.setAlignment_(1)
            attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                [font, color, para],
                [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
            )
            astr = NSAttributedString.alloc().initWithString_attributes_(text, attrs)
            sz = astr.size()
            ty = rc.origin.y + (rc.size.height - sz.height) * 0.5
            astr.drawInRect_(NSMakeRect(rc.origin.x, ty, rc.size.width, sz.height + 2))

        def drawRect_(self, _dirty):
            c = self._ctrl
            img_rc = c.img_rect
            active_img = c.trans_nsimg if c.showing_translated else c.orig_nsimg

            # 1. 绘制原位截图/译文图 + 圆角裁切与高辨识度细描边
            NSColor.clearColor().setFill()
            clip_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(img_rc, 5.0, 5.0)
            from AppKit import NSGraphicsContext

            ctx = NSGraphicsContext.currentContext()
            if ctx is not None:
                ctx.saveGraphicsState()
                clip_path.addClip()
                active_img.drawInRect_fromRect_operation_fraction_(
                    img_rc, NSZeroRect, NSCompositingOperationSourceOver, 1.0
                )
                ctx.restoreGraphicsState()

            if c.showing_translated:
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.30, 0.64, 1.0, 0.92).setStroke()
            else:
                NSColor.colorWithCalibratedWhite_alpha_(0.78, 0.88).setStroke()
            border_p = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(img_rc.origin.x + 0.75, img_rc.origin.y + 0.75, max(2, img_rc.size.width - 1.5), max(2, img_rc.size.height - 1.5)),
                5.0,
                5.0,
            )
            border_p.setLineWidth_(1.5)
            border_p.stroke()

            # 右上角轻巧模式徽标（仅当选区宽高足够不遮挡单行小字时绘制）
            if img_rc.size.width >= 130 and img_rc.size.height >= 44:
                badge_w, badge_h = 34.0, 18.0
                b_rc = NSMakeRect(
                    img_rc.origin.x + img_rc.size.width - badge_w - 5.0,
                    img_rc.origin.y + img_rc.size.height - badge_h - 5.0,
                    badge_w,
                    badge_h,
                )
                if c.showing_translated:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.14, 0.44, 0.88, 0.86).setFill()
                else:
                    NSColor.colorWithCalibratedWhite_alpha_(0.16, 0.84).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b_rc, 5.0, 5.0).fill()
                self._draw_centered_label(
                    "译文" if c.showing_translated else "原文",
                    b_rc,
                    10.5,
                    True,
                    NSColor.whiteColor(),
                )

            # 2. 绘制底部/顶部悬浮控制胶囊栏
            tb_rc = c.toolbar_rect
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.09, 0.11, 0.15, 0.94).setFill()
            tb_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(tb_rc, 9.0, 9.0)
            tb_path.fill()
            NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.16).setStroke()
            tb_path.setLineWidth_(1.0)
            tb_path.stroke()

            for bid, b_rect in c.button_rects:
                is_hov = (bid == self._hover_btn)
                if bid == "toggle":
                    if c.showing_translated:
                        fill_c = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.50, 0.92, 0.95 if is_hov else 0.82)
                    else:
                        fill_c = NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.22 if is_hov else 0.14)
                    lbl = "⇄ 点击看原文" if c.showing_translated else "⇄ 点击看译文"
                elif bid == "copy_dst":
                    fill_c = NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.18 if is_hov else 0.08)
                    lbl = "✓ 已复制" if c.flash_btn == "copy_dst" else "复制译文"
                elif bid == "copy_src":
                    fill_c = NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.18 if is_hov else 0.08)
                    lbl = "✓ 已复制" if c.flash_btn == "copy_src" else "复制原文"
                else:
                    fill_c = (
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.86, 0.24, 0.24, 0.88)
                        if is_hov
                        else NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.08)
                    )
                    lbl = "✕"
                fill_c.setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b_rect, 6.0, 6.0).fill()
                self._draw_centered_label(lbl, b_rect, 11.5, bid == "toggle", NSColor.whiteColor())

    class MToolsTranslateOverlayCtrlV1(NSObject):
        @objc.python_method
        def setup(
            self,
            *,
            orig_nsimg,
            trans_nsimg,
            img_rect,
            toolbar_rect,
            src_text: str,
            dst_text: str,
            copy_fn: Callable[[str], bool],
        ):
            self.orig_nsimg = orig_nsimg
            self.trans_nsimg = trans_nsimg
            self.img_rect = img_rect
            self.toolbar_rect = toolbar_rect
            self.src_text = src_text
            self.dst_text = dst_text
            self.copy_fn = copy_fn
            self.showing_translated = True
            self.flash_btn: str = ""
            self.panel = None
            self.view = None

            tx, ty, _tw, th = (
                toolbar_rect.origin.x,
                toolbar_rect.origin.y,
                toolbar_rect.size.width,
                toolbar_rect.size.height,
            )
            bh = th - 8.0
            by = ty + 4.0
            self.button_rects = [
                ("toggle", NSMakeRect(tx + 6.0, by, 98.0, bh)),
                ("copy_dst", NSMakeRect(tx + 110.0, by, 70.0, bh)),
                ("copy_src", NSMakeRect(tx + 186.0, by, 70.0, bh)),
                ("close", NSMakeRect(tx + 262.0, by, 30.0, bh)),
            ]
            return self

        @objc.python_method
        def toggleMode(self):
            self.showing_translated = not self.showing_translated
            if self.view is not None:
                self.view.setNeedsDisplay_(True)

        @objc.python_method
        def copyActiveText(self):
            bid = "copy_dst" if self.showing_translated else "copy_src"
            self.handleButton_(bid)

        @objc.python_method
        def handleButton_(self, bid: str):
            if bid == "toggle":
                self.toggleMode()
            elif bid == "copy_dst":
                self.copy_fn(self.dst_text)
                self._trigger_flash("copy_dst")
            elif bid == "copy_src":
                self.copy_fn(self.src_text)
                self._trigger_flash("copy_src")
            elif bid == "close":
                self.closeOverlay()

        @objc.python_method
        def _trigger_flash(self, bid: str):
            self.flash_btn = bid
            if self.view is not None:
                self.view.setNeedsDisplay_(True)

            def _clear():
                time.sleep(1.1)
                if self.flash_btn == bid and self.view is not None:
                    self.flash_btn = ""
                    from Foundation import NSOperationQueue

                    NSOperationQueue.mainQueue().addOperationWithBlock_(
                        lambda: self.view is not None and self.view.setNeedsDisplay_(True)
                    )

            threading.Thread(target=_clear, daemon=True).start()

        @objc.python_method
        def closeOverlay(self):
            global _ACTIVE_MAC_OVERLAY
            with _ACTIVE_OVERLAY_LOCK:
                if _ACTIVE_MAC_OVERLAY is self:
                    _ACTIVE_MAC_OVERLAY = None
            if self.panel is not None:
                try:
                    self.panel.orderOut_(None)
                    self.panel.close()
                except Exception:
                    pass
                self.panel = None
                self.view = None

    _MAC_OVERLAY_CLASSES = (
        MToolsTranslateOverlayPanelV1,
        MToolsTranslateOverlayViewV1,
        MToolsTranslateOverlayCtrlV1,
    )
    return _MAC_OVERLAY_CLASSES


def grab_macos_retina_region(pt_x: float, pt_y: float, pt_w: float, pt_h: float) -> Optional[Image.Image]:
    """macOS 进程内直接通过 CoreGraphics 截取原尺寸 Retina 2x 区域图像（免外部 screencapture 降采样模糊）。"""
    if sys.platform != "darwin":
        return None
    try:
        from AppKit import NSBitmapImageRep, NSPNGFileType
        from Foundation import NSDictionary
        from Quartz import (
            CGRectMake,
            CGWindowListCreateImage,
            kCGNullWindowID,
            kCGWindowImageDefault,
            kCGWindowListOptionOnScreenOnly,
        )

        cg_img = CGWindowListCreateImage(
            CGRectMake(float(pt_x), float(pt_y), float(pt_w), float(pt_h)),
            kCGWindowListOptionOnScreenOnly,
            kCGNullWindowID,
            kCGWindowImageDefault,
        )
        if not cg_img:
            return None
        rep = NSBitmapImageRep.alloc().initWithCGImage_(cg_img)
        if rep is None:
            return None
        png_data = rep.representationUsingType_properties_(NSPNGFileType, NSDictionary.dictionary())
        if not png_data:
            return None
        return Image.open(io.BytesIO(bytes(png_data))).convert("RGB")
    except Exception as exc:
        logger.debug(f"CoreGraphics Retina 截图回退 ImageGrab: {exc}")
        return None


def _pil_to_nsimage(pil_img: Image.Image, pt_w: float, pt_h: float):
    from AppKit import NSImage
    from Foundation import NSData, NSMakeSize

    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    raw = buf.getvalue()
    ns_data = NSData.dataWithBytes_length_(raw, len(raw))
    ns_img = NSImage.alloc().initWithData_(ns_data)
    ns_img.setSize_(NSMakeSize(pt_w, pt_h))
    return ns_img


def _show_macos_translate_overlay(
    orig_rgb: Image.Image,
    trans_rgb: Image.Image,
    region_px: Tuple[int, int, int, int],
    scale: float,
    src_text: str,
    dst_text: str,
    copy_fn: Callable[[str], bool],
) -> None:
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

    dismiss_active_translate_overlay()

    px_x, px_y, px_w, px_h = region_px
    sc = max(1.0, float(scale or 1.0))
    pt_x = px_x / sc
    pt_y = px_y / sc
    pt_w = max(24.0, px_w / sc)
    pt_h = max(18.0, px_h / sc)

    def _mount() -> None:
        global _ACTIVE_MAC_OVERLAY
        try:
            PanelCls, ViewCls, CtrlCls = _ensure_macos_overlay_classes()
            primary_h = float(NSScreen.mainScreen().frame().size.height)
            img_cocoa_x = pt_x
            img_cocoa_y = primary_h - pt_y - pt_h

            # 找到选区所在显示器可视范围，决定工具栏挂在图片下方还是上方（确保图片 0 像素偏移原位贴合）
            target_vis = NSScreen.mainScreen().visibleFrame()
            center_x = img_cocoa_x + pt_w * 0.5
            center_y = img_cocoa_y + pt_h * 0.5
            for s_obj in NSScreen.screens() or []:
                fr = s_obj.frame()
                if fr.origin.x <= center_x <= fr.origin.x + fr.size.width and fr.origin.y <= center_y <= fr.origin.y + fr.size.height:
                    target_vis = s_obj.visibleFrame()
                    break

            tb_w = 298.0
            tb_h = 34.0
            gap = 6.0
            win_w = max(pt_w, tb_w)
            win_h = pt_h + gap + tb_h

            # 计算窗口 X 与内部图片偏移，保证图片屏幕绝对坐标恒等于 img_cocoa_x
            vis_right = target_vis.origin.x + target_vis.size.width
            if img_cocoa_x + win_w <= vis_right - 4.0:
                win_x = img_cocoa_x
                img_local_x = 0.0
                tb_local_x = 0.0
            else:
                # 右侧靠近屏幕边缘时，工具栏向左对齐图片右缘
                win_x = min(img_cocoa_x, max(target_vis.origin.x + 4.0, img_cocoa_x + pt_w - tb_w))
                img_local_x = img_cocoa_x - win_x
                tb_local_x = max(0.0, img_local_x + pt_w - tb_w)

            if img_cocoa_y - gap - tb_h >= target_vis.origin.y + 4.0:
                # 工具栏位于图片正下方
                win_y = img_cocoa_y - gap - tb_h
                tb_local_y = 0.0
                img_local_y = tb_h + gap
            else:
                # 靠近屏幕底边时，工具栏自动吸附到图片正上方，图片仍在原坐标不偏移
                win_y = img_cocoa_y
                img_local_y = 0.0
                tb_local_y = pt_h + gap

            orig_ns = _pil_to_nsimage(orig_rgb, pt_w, pt_h)
            trans_ns = _pil_to_nsimage(trans_rgb, pt_w, pt_h)

            ctrl = CtrlCls.alloc().init().setup(
                orig_nsimg=orig_ns,
                trans_nsimg=trans_ns,
                img_rect=NSMakeRect(img_local_x, img_local_y, pt_w, pt_h),
                toolbar_rect=NSMakeRect(tb_local_x, tb_local_y, tb_w, tb_h),
                src_text=src_text,
                dst_text=dst_text,
                copy_fn=copy_fn,
            )

            panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(win_x, win_y, win_w, win_h),
                NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered,
                False,
            )
            panel._ctrl = ctrl
            ctrl.panel = panel
            panel.setOpaque_(False)
            panel.setBackgroundColor_(NSColor.clearColor())
            panel.setHasShadow_(True)
            panel.setLevel_(NSFloatingWindowLevel + 6)
            panel.setFloatingPanel_(True)
            panel.setHidesOnDeactivate_(False)
            panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
            )

            view = ViewCls.alloc().initWithFrame_(NSMakeRect(0, 0, win_w, win_h))
            view.bind_ctrl(ctrl)
            ctrl.view = view
            panel.setContentView_(view)
            panel.makeKeyAndOrderFront_(None)
            panel.makeFirstResponder_(view)

            with _ACTIVE_OVERLAY_LOCK:
                _ACTIVE_MAC_OVERLAY = ctrl
        except Exception as exc:
            logger.error(f"创建 macOS 原位截图翻译浮窗失败: {exc}", exc_info=True)

    NSOperationQueue.mainQueue().addOperationWithBlock_(_mount)


# ═══════════════════════════════════════════════════════════════════
#  Windows 原生原位贴合悬浮窗（Win32 Topmost Popup，独立 UI 线程）
# ═══════════════════════════════════════════════════════════════════

def _show_win32_translate_overlay(
    orig_rgb: Image.Image,
    trans_rgb: Image.Image,
    region_px: Tuple[int, int, int, int],
    src_text: str,
    dst_text: str,
    copy_fn: Callable[[str], bool],
) -> None:
    dismiss_active_translate_overlay()

    def _win_thread() -> None:
        global _ACTIVE_WIN32_HWND
        import ctypes
        import ctypes.wintypes as wintypes

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        try:
            set_dpi = user32.SetThreadDpiAwarenessContext
            set_dpi.argtypes = [ctypes.c_void_p]
            set_dpi.restype = ctypes.c_void_p
            set_dpi(ctypes.c_void_p(-4))
        except Exception:
            pass

        px_x, px_y, px_w, px_h = region_px
        tb_w, tb_h, gap = 320, 36, 6
        win_w = max(px_w, tb_w)
        win_h = px_h + gap + tb_h

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", wintypes.BYTE * 32),
            ]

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

        state = {
            "translated": True,
            "dragging": False,
            "did_drag": False,
            "start_pt": (0, 0),
            "start_pos": (px_x, px_y),
            "flash": "",
        }

        def _compose_panel_frame(show_trans: bool, flash_key: str) -> bytes:
            canvas = Image.new("RGB", (win_w, win_h), (20, 24, 32))
            canvas.paste(trans_rgb if show_trans else orig_rgb, (0, 0))
            dr = ImageDraw.Draw(canvas)
            border_c = (77, 163, 255) if show_trans else (190, 198, 210)
            dr.rectangle([0, 0, px_w - 1, px_h - 1], outline=border_c, width=2)
            ty = px_h + gap
            dr.rounded_rectangle([0, ty, tb_w - 1, ty + tb_h - 1], radius=8, fill=(23, 27, 36), outline=(65, 74, 92))
            fnt = _load_cjk_font(13)
            btns = [
                ("toggle", 6, 106, "⇄ 点击看原文" if show_trans else "⇄ 点击看译文", (54, 122, 224) if show_trans else (56, 64, 80)),
                ("copy_dst", 118, 76, "✓ 已复制" if flash_key == "copy_dst" else "复制译文", (45, 52, 66)),
                ("copy_src", 200, 76, "✓ 已复制" if flash_key == "copy_src" else "复制原文", (45, 52, 66)),
                ("close", 282, 32, "✕", (140, 48, 48)),
            ]
            for _bid, bx, bw, lbl, bgc in btns:
                dr.rounded_rectangle([bx, ty + 4, bx + bw, ty + tb_h - 5], radius=5, fill=bgc)
                tw, th, t_top = _measure_text(dr, lbl, fnt)
                dr.text((bx + (bw - tw) // 2, ty + (tb_h - th) // 2 - t_top), lbl, fill=(245, 247, 250), font=fnt)
            bgr = np.array(canvas)[:, :, ::-1]
            return np.ascontiguousarray(bgr).tobytes()

        def _hit_win_btn(mx: int, my: int) -> Optional[str]:
            ty = px_h + gap
            if not (ty <= my <= ty + tb_h):
                return None
            for bid, bx, bw in (("toggle", 6, 106), ("copy_dst", 118, 76), ("copy_src", 200, 76), ("close", 282, 32)):
                if bx <= mx <= bx + bw:
                    return bid
            return None

        def _wnd_proc(hwnd, msg, wparam, lparam):
            if msg == 0x000F:  # WM_PAINT
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                raw = _compose_panel_frame(state["translated"], state["flash"])
                bmi = BITMAPINFOHEADER()
                bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                bmi.biWidth = win_w
                bmi.biHeight = -win_h
                bmi.biPlanes = 1
                bmi.biBitCount = 24
                bmi.biCompression = 0
                gdi32.SetDIBitsToDevice(
                    hdc, 0, 0, win_w, win_h, 0, 0, 0, win_h, raw, ctypes.byref(bmi), 0
                )
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == 0x0100:  # WM_KEYDOWN
                if wparam == 0x1B:  # VK_ESCAPE
                    user32.DestroyWindow(hwnd)
                    return 0
                if wparam in (0x20, 0x09):  # Space / Tab
                    state["translated"] = not state["translated"]
                    user32.InvalidateRect(hwnd, None, False)
                    return 0
            if msg == 0x0204:  # WM_RBUTTONDOWN
                user32.DestroyWindow(hwnd)
                return 0
            if msg == 0x0201:  # WM_LBUTTONDOWN
                mx = ctypes.c_short(lparam & 0xFFFF).value
                my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                hit = _hit_win_btn(mx, my)
                if hit == "toggle":
                    state["translated"] = not state["translated"]
                    user32.InvalidateRect(hwnd, None, False)
                elif hit == "copy_dst":
                    copy_fn(dst_text)
                    state["flash"] = "copy_dst"
                    user32.InvalidateRect(hwnd, None, False)
                elif hit == "copy_src":
                    copy_fn(src_text)
                    state["flash"] = "copy_src"
                    user32.InvalidateRect(hwnd, None, False)
                elif hit == "close":
                    user32.DestroyWindow(hwnd)
                else:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    rc = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rc))
                    state["dragging"] = True
                    state["did_drag"] = False
                    state["start_pt"] = (pt.x, pt.y)
                    state["start_pos"] = (rc.left, rc.top)
                    user32.SetCapture(hwnd)
                return 0
            if msg == 0x0200 and state["dragging"]:  # WM_MOUSEMOVE
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                dx = pt.x - state["start_pt"][0]
                dy = pt.y - state["start_pt"][1]
                if state["did_drag"] or math.hypot(dx, dy) >= 5:
                    state["did_drag"] = True
                    user32.SetWindowPos(
                        hwnd, -1, state["start_pos"][0] + dx, state["start_pos"][1] + dy, 0, 0, 0x0001 | 0x0010
                    )
                return 0
            if msg == 0x0202 and state["dragging"]:  # WM_LBUTTONUP
                user32.ReleaseCapture()
                was_drag = state["did_drag"]
                state["dragging"] = False
                mx = ctypes.c_short(lparam & 0xFFFF).value
                my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if not was_drag and 0 <= mx <= px_w and 0 <= my <= px_h:
                    state["translated"] = not state["translated"]
                    user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        proc_cb = WNDPROC(_wnd_proc)
        cls_name = f"MToolsTranslateOverlay_{int(time.time() * 1000)}"
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = proc_cb
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, 32649)  # IDC_HAND
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0x00000008 | 0x00000080,  # WS_EX_TOPMOST | WS_EX_TOOLWINDOW
            cls_name,
            "MTools Translate",
            0x80000000 | 0x10000000,  # WS_POPUP | WS_VISIBLE
            px_x,
            px_y,
            win_w,
            win_h,
            None,
            None,
            hinst,
            None,
        )
        with _ACTIVE_OVERLAY_LOCK:
            _ACTIVE_WIN32_HWND = int(hwnd or 0)
        user32.SetForegroundWindow(hwnd)
        msg_obj = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg_obj), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg_obj))
            user32.DispatchMessageW(ctypes.byref(msg_obj))
        with _ACTIVE_OVERLAY_LOCK:
            if _ACTIVE_WIN32_HWND == hwnd:
                _ACTIVE_WIN32_HWND = 0
        user32.UnregisterClassW(cls_name, hinst)

    threading.Thread(target=_win_thread, daemon=True, name="win32-tr-overlay").start()


def show_screen_translate_overlay(
    *,
    orig_rgb: Image.Image,
    trans_rgb: Image.Image,
    region_px: Tuple[int, int, int, int],
    scale: float = 1.0,
    src_text: str = "",
    dst_text: str = "",
    copy_fn: Optional[Callable[[str], bool]] = None,
) -> bool:
    """在原截图屏幕位置弹出原位贴合翻译悬浮层（点击切换原文/译文，支持拖拽与一键复制）。"""
    safe_copy = copy_fn or (lambda _s: False)
    if sys.platform == "darwin":
        _show_macos_translate_overlay(
            orig_rgb=orig_rgb,
            trans_rgb=trans_rgb,
            region_px=region_px,
            scale=scale,
            src_text=src_text,
            dst_text=dst_text,
            copy_fn=safe_copy,
        )
        return True
    if sys.platform == "win32":
        _show_win32_translate_overlay(
            orig_rgb=orig_rgb,
            trans_rgb=trans_rgb,
            region_px=region_px,
            src_text=src_text,
            dst_text=dst_text,
            copy_fn=safe_copy,
        )
        return True
    return False
