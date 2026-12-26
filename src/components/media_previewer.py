# -*- coding: utf-8 -*-
"""软件内全屏媒体预览器（支持图片、SVG 矢量图与视频软件内播放）。

特性：
- 全窗口半透明灯箱覆盖层（挂载于 page.overlay），Esc / 点击空白处 / 右上角按钮一键关闭；
- 图片 & SVG：基于 InteractiveViewer 支持滚轮/双指 0.2x~12x 无级缩放、拖拽平移、±90° 旋转、
  深色/纯白/灰底画布切换（方便查看透明底 PNG 与浅色/深色 SVG）、多图画廊切换与 SVG 源码视图；
- 视频：支持动态 WebP/GIF 原生播放与 MP4/MOV/MKV/WebM 软件内实时播放、暂停、进度条拖动跳转、
  逐帧步进，并保留一键调用系统播放器（含音轨）入口；
- 零泄漏保证：关闭时自动释放 OpenCV 句柄、取消后台解码协程并恢复原有键盘事件监听。
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
from pathlib import Path
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional, Sequence

import flet as ft
import flet.canvas as cv
from PIL import Image, ImageDraw, ImageOps

from constants.fonts import MONO_FONT_FAMILY
from utils.file_utils import pick_files, reveal_in_file_manager, save_file


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".tif", ".tiff"}
_ANIMATED_EXTS = {".webp", ".gif"}
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".wmv"}

_BG_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("dark", "深色画布", "#12151C"),
    ("light", "纯白画布", "#FFFFFF"),
    ("gray", "中性灰底", "#7F7F7F"),
)

_ANNOT_TOOLS: tuple[tuple[str, str, Any], ...] = (
    ("circle", "画圈", ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED),
    ("rect", "方框", ft.Icons.CROP_SQUARE_ROUNDED),
    ("arrow", "箭头", ft.Icons.NORTH_EAST_ROUNDED),
    ("brush", "画笔", ft.Icons.BRUSH_OUTLINED),
    ("mosaic", "马赛克", ft.Icons.GRID_ON_ROUNDED),
)

_ANNOT_COLORS: tuple[tuple[str, str], ...] = (
    ("#FF3B30", "醒目红"),
    ("#FF9500", "活力橙"),
    ("#FFCC00", "高亮黄"),
    ("#34C759", "翠绿"),
    ("#0A84FF", "科技蓝"),
    ("#FFFFFF", "纯白"),
)

_ANNOT_WIDTHS: tuple[tuple[str, float], ...] = (
    ("细", 2.5),
    ("中", 4.5),
    ("粗", 8.0),
)


def _hex_to_rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    s = (hex_color or "#FF3B30").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) >= 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), max(0, min(255, int(alpha))))
        except Exception:
            pass
    return (255, 59, 48, max(0, min(255, int(alpha))))


def _load_pil_image_from_src(src: Any, *, rot_deg: int = 0) -> tuple[Optional[Image.Image], bool]:
    """从文件路径、字节流或 data URI 加载 Pillow 图像，处理 EXIF 方向与顺时针旋转。"""
    try:
        raw_im: Optional[Image.Image] = None
        if isinstance(src, (bytes, bytearray)):
            raw_im = Image.open(io.BytesIO(bytes(src)))
        elif isinstance(src, Path) or (isinstance(src, str) and not src.startswith("data:")):
            p = Path(str(src))
            if p.is_file():
                raw_im = Image.open(p)
        elif isinstance(src, str) and src.startswith("data:image/") and ";base64," in src:
            raw_bytes = base64.b64decode(src.split(";base64,", 1)[1])
            raw_im = Image.open(io.BytesIO(raw_bytes))
        if raw_im is None:
            return None, False

        with raw_im:
            exif_ori = 1
            try:
                exif_ori = int(raw_im.getexif().get(274, 1) or 1)
            except Exception:
                exif_ori = 1
            has_alpha = raw_im.mode in ("RGBA", "LA", "PA") or "transparency" in raw_im.info
            im = ImageOps.exif_transpose(raw_im)
            im = im.convert("RGBA" if has_alpha else "RGB")
            deg = int(rot_deg) % 360
            if deg:
                im = im.rotate(-deg, expand=True)
            needs_reencode = bool(deg != 0 or exif_ori != 1)
            return im, needs_reencode
    except Exception:
        return None, False


def render_annotations_to_image(
    base_img: Image.Image,
    ops: Sequence[dict[str, Any]],
    *,
    display_size: Optional[tuple[int, int]] = None,
    display_ref_side: int = 720,
) -> Image.Image:
    """将归一化 [0..1] 标注与贴图操作无损高分合成至原分辨率图像（支持画圈、方框、箭头、画笔、马赛克、贴图）。"""
    has_alpha = base_img.mode == "RGBA"
    work = base_img.convert("RGBA") if not has_alpha else base_img.copy()
    if not ops:
        return work if has_alpha else work.convert("RGB")

    img_w, img_h = work.size
    if display_size and display_size[0] > 0 and display_size[1] > 0:
        width_scale = min(img_w / float(display_size[0]), img_h / float(display_size[1]))
    else:
        width_scale = max(1, min(img_w, img_h)) / float(max(120, display_ref_side))

    # 第 1 层：底层马赛克像素化处理
    for op in ops:
        if str(op.get("tool") or "") != "mosaic":
            continue
        px0 = max(0, min(img_w, int(round(min(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * img_w))))
        py0 = max(0, min(img_h, int(round(min(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * img_h))))
        px1 = max(0, min(img_w, int(round(max(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * img_w))))
        py1 = max(0, min(img_h, int(round(max(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * img_h))))
        bw, bh = px1 - px0, py1 - py0
        if bw >= 2 and bh >= 2:
            block_px = max(6, int(round(float(op.get("width", 4.5)) * 3.2 * width_scale)))
            patch = work.crop((px0, py0, px1, py1))
            sw_cells = max(1, bw // block_px)
            sh_cells = max(1, bh // block_px)
            pix = patch.resize((sw_cells, sh_cells), Image.Resampling.BILINEAR).resize(
                (bw, bh), Image.Resampling.NEAREST
            )
            work.paste(pix, (px0, py0))

    # 第 2 层：贴图叠加层（保留透明通道 LANCZOS 高清重采样与边界安全裁剪）
    for op in ops:
        if str(op.get("tool") or "") != "sticker":
            continue
        st_im: Optional[Image.Image] = op.get("image")
        if st_im is None:
            st_src = op.get("path") or op.get("src")
            if st_src:
                st_im, _ = _load_pil_image_from_src(st_src)
        if st_im is None:
            continue
        st_rgba = st_im.convert("RGBA") if st_im.mode != "RGBA" else st_im
        px0 = int(round(min(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * img_w))
        py0 = int(round(min(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * img_h))
        px1 = int(round(max(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * img_w))
        py1 = int(round(max(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * img_h))
        tw, th = px1 - px0, py1 - py0
        if tw >= 2 and th >= 2:
            resized_st = st_rgba.resize((tw, th), Image.Resampling.LANCZOS)
            cx0, cy0 = max(0, px0), max(0, py0)
            cx1, cy1 = min(img_w, px1), min(img_h, py1)
            if cx1 > cx0 and cy1 > cy0:
                vis_patch = resized_st.crop((cx0 - px0, cy0 - py0, cx1 - px0, cy1 - py0))
                work.alpha_composite(vis_patch, dest=(cx0, cy0))

    # 第 3 层：2x 超采样抗锯齿矢量标注层（画圈、方框、箭头、画笔）
    ss = 2 if max(img_w, img_h) <= 2048 else 1
    W, H = img_w * ss, img_h * ss
    vec_layer: Optional[Image.Image] = None
    vec_draw: Optional[ImageDraw.ImageDraw] = None

    for op in ops:
        tool = str(op.get("tool") or "circle")
        if tool in ("mosaic", "sticker"):
            continue

        if vec_layer is None:
            vec_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            vec_draw = ImageDraw.Draw(vec_layer)
        assert vec_draw is not None

        rgba = _hex_to_rgba(str(op.get("color") or "#FF3B30"))
        sw = max(2 * ss, int(round(float(op.get("width", 4.5)) * width_scale * ss)))

        if tool in ("circle", "rect"):
            x0 = min(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * W
            y0 = min(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * H
            x1 = max(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * W
            y1 = max(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * H
            if x1 - x0 >= 1.0 and y1 - y0 >= 1.0:
                if tool == "circle":
                    vec_draw.ellipse([x0, y0, x1, y1], outline=rgba, width=sw)
                else:
                    vec_draw.rectangle([x0, y0, x1, y1], outline=rgba, width=sw)
        elif tool == "arrow":
            sx = float(op.get("x0", 0.0)) * W
            sy = float(op.get("y0", 0.0)) * H
            tx = float(op.get("x1", 0.0)) * W
            ty = float(op.get("y1", 0.0)) * H
            dx, dy = tx - sx, ty - sy
            dist = math.hypot(dx, dy)
            if dist >= 2.0:
                ang = math.atan2(dy, dx)
                head_len = min(max(sw * 3.8, 14.0 * ss), dist * 0.58)
                wing = math.radians(27.0)
                lx = tx - head_len * math.cos(ang - wing)
                ly = ty - head_len * math.sin(ang - wing)
                rx = tx - head_len * math.cos(ang + wing)
                ry = ty - head_len * math.sin(ang + wing)
                bx = tx - head_len * 0.68 * math.cos(ang)
                by = ty - head_len * 0.68 * math.sin(ang)
                vec_draw.line([(sx, sy), (bx, by)], fill=rgba, width=sw)
                r = sw / 2.0
                vec_draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=rgba)
                vec_draw.polygon([(tx, ty), (lx, ly), (rx, ry)], fill=rgba)
        elif tool == "brush":
            pts = [(float(p[0]) * W, float(p[1]) * H) for p in (op.get("points") or [])]
            r = sw / 2.0
            if len(pts) == 1:
                px, py = pts[0]
                vec_draw.ellipse([px - r, py - r, px + r, py + r], fill=rgba)
            elif len(pts) >= 2:
                vec_draw.line(pts, fill=rgba, width=sw, joint="curve")
                for px, py in pts:
                    vec_draw.ellipse([px - r, py - r, px + r, py + r], fill=rgba)

    if vec_layer is not None:
        overlay = (
            vec_layer.resize((img_w, img_h), Image.Resampling.LANCZOS)
            if ss > 1
            else vec_layer
        )
        work = Image.alpha_composite(work, overlay)
    return work if has_alpha else work.convert("RGB")


def _fmt_bytes(num_bytes: int) -> str:
    n = max(0, int(num_bytes))
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _fmt_timecode(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def inspect_image_meta(src: Any) -> str:
    """提取本地图片文件或二进制/Base64 图像的尺寸、格式与体积摘要。"""
    parts: list[str] = []
    try:
        raw_bytes: Optional[bytes] = None
        file_size = 0
        fmt_hint = ""
        if isinstance(src, (bytes, bytearray)):
            raw_bytes = bytes(src)
            file_size = len(raw_bytes)
        elif isinstance(src, Path) or (isinstance(src, str) and not src.startswith("data:")):
            p = Path(str(src))
            if p.is_file():
                file_size = p.stat().st_size
                fmt_hint = p.suffix.lstrip(".").upper()
                with Image.open(p) as im:
                    w, h = im.size
                    fmt = (im.format or fmt_hint or "").upper()
                    parts.append(f"{w}×{h}")
                    if fmt:
                        parts.append(fmt)
                    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                        parts.append("含透明通道")
        elif isinstance(src, str) and src.startswith("data:image/") and ";base64," in src:
            raw_bytes = base64.b64decode(src.split(";base64,", 1)[1])
            file_size = len(raw_bytes)

        if raw_bytes is not None and not parts:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                w, h = im.size
                fmt = (im.format or "").upper()
                parts.append(f"{w}×{h}")
                if fmt:
                    parts.append(fmt)
                if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                    parts.append("含透明通道")
        if file_size > 0:
            parts.append(_fmt_bytes(file_size))
    except Exception:
        pass
    return " · ".join(parts)


def inspect_svg_meta(svg_code: str) -> str:
    """提取 SVG viewBox / 尺寸、图形元素数量与字节体积摘要。"""
    parts: list[str] = []
    try:
        root = ET.fromstring(svg_code)
        vb = (root.attrib.get("viewBox") or "").strip().split()
        if len(vb) == 4:
            parts.append(f"{vb[2]}×{vb[3]}")
        else:
            w = (root.attrib.get("width") or "").strip()
            h = (root.attrib.get("height") or "").strip()
            if w and h:
                parts.append(f"{w}×{h}")
        shape_tags = {"path", "circle", "rect", "ellipse", "polygon", "polyline", "line", "text", "image"}
        cnt = sum(
            1
            for el in root.iter()
            if (el.tag.rsplit("}", 1)[-1].lower() if "}" in el.tag else el.tag.lower()) in shape_tags
        )
        if cnt > 0:
            parts.append(f"{cnt} 个矢量元素")
    except Exception:
        pass
    size_b = len((svg_code or "").encode("utf-8", errors="ignore"))
    if size_b > 0:
        parts.append(_fmt_bytes(size_b))
    return " · ".join(parts) or "SVG 矢量图"


def close_media_preview(page: Any) -> None:
    """关闭当前打开的软件内媒体预览器并清理回调与资源。"""
    if page is None:
        return
    cleanup_fn = getattr(page, "_media_preview_cleanup", None)
    page._media_preview_cleanup = None
    if callable(cleanup_fn):
        try:
            cleanup_fn()
        except Exception:
            pass

    overlay_ctrl = getattr(page, "_media_preview_overlay", None)
    page._media_preview_overlay = None
    overlay = getattr(page, "overlay", None)
    if overlay_ctrl is not None and isinstance(overlay, list) and overlay_ctrl in overlay:
        overlay.remove(overlay_ctrl)

    try:
        page.update()
    except Exception:
        pass


def _mount_lightbox_overlay(
    page: Any,
    root_control: ft.Control,
    *,
    on_key: Optional[Callable[[Any], bool]] = None,
    extra_cleanup: Optional[Callable[[], None]] = None,
) -> None:
    """将灯箱根节点挂载到 page.overlay，并托管 Esc/快捷键与资源清理。"""
    close_media_preview(page)
    prev_kb_handler = getattr(page, "on_keyboard_event", None)
    closed_flag = {"done": False}

    def _cleanup() -> None:
        if closed_flag["done"]:
            return
        closed_flag["done"] = True
        if extra_cleanup is not None:
            try:
                extra_cleanup()
            except Exception:
                pass
        if getattr(page, "on_keyboard_event", None) is _kb_wrapper:
            page.on_keyboard_event = prev_kb_handler

    def _kb_wrapper(e: Any) -> None:
        if on_key is not None:
            try:
                if on_key(e):
                    return
            except Exception:
                pass
        key_up = str(getattr(e, "key", "") or "").strip().upper()
        if key_up in ("ESCAPE", "ESC"):
            close_media_preview(page)
            return
        if callable(prev_kb_handler):
            prev_kb_handler(e)

    page.on_keyboard_event = _kb_wrapper
    page._media_preview_cleanup = _cleanup
    page._media_preview_overlay = root_control
    overlay = getattr(page, "overlay", None)
    if isinstance(overlay, list):
        overlay.append(root_control)
    try:
        page.update()
    except Exception:
        pass


def _make_icon_pill_btn(
    icon: Any,
    tooltip: str,
    on_click: Callable,
    *,
    label: str = "",
    active: bool = False,
    opacity: float = 1.0,
) -> ft.Container:
    fg = "#FFFFFF" if active else "#D8DEE9"
    bg = ft.Colors.with_opacity(0.28, ft.Colors.PRIMARY) if active else ft.Colors.with_opacity(0.10, "#FFFFFF")
    row_items: list[ft.Control] = [ft.Icon(icon, size=16, color=fg)]
    if label:
        row_items.append(ft.Text(label, size=12, color=fg, weight=ft.FontWeight.W_500))
    return ft.Container(
        content=ft.Row(row_items, spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=bg,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=9 if label else 7, vertical=6),
        opacity=opacity,
        ink=opacity >= 0.99,
        tooltip=tooltip,
        on_click=on_click,
    )


def _normalize_gallery_items(
    src: Any,
    *,
    title: str = "",
    subtitle: str = "",
    is_svg: bool = False,
    svg_code: str = "",
    gallery: Optional[Sequence[Any]] = None,
    initial_index: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    if gallery:
        for entry in gallery:
            if isinstance(entry, dict):
                item_src = entry.get("src")
                item_svg = bool(entry.get("is_svg", False))
                item_code = str(entry.get("svg_code") or "")
                item_title = str(entry.get("title") or "")
                if not item_title and isinstance(item_src, (str, Path)) and not str(item_src).startswith("data:"):
                    item_title = Path(str(item_src)).name
                items.append({
                    "src": item_src,
                    "title": item_title or "媒体预览",
                    "subtitle": str(entry.get("subtitle") or ""),
                    "is_svg": item_svg,
                    "svg_code": item_code,
                    "path": str(entry.get("path") or (item_src if isinstance(item_src, (str, Path)) and not str(item_src).startswith("data:") else "")),
                })
            else:
                p_str = str(entry) if isinstance(entry, Path) else entry
                is_s = isinstance(p_str, str) and p_str.lower().endswith(".svg")
                code_s = ""
                if is_s and Path(p_str).is_file():
                    try:
                        code_s = Path(p_str).read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        pass
                items.append({
                    "src": p_str,
                    "title": Path(p_str).name if isinstance(p_str, str) and not p_str.startswith("data:") else "图片预览",
                    "subtitle": "",
                    "is_svg": is_s,
                    "svg_code": code_s,
                    "path": p_str if isinstance(p_str, str) and not p_str.startswith("data:") else "",
                })
    if not items:
        p_str = str(src) if isinstance(src, Path) else src
        auto_title = title
        if not auto_title and isinstance(p_str, str) and not p_str.startswith("data:"):
            auto_title = Path(p_str).name
        items.append({
            "src": p_str,
            "title": auto_title or ("SVG 矢量预览" if is_svg else "图片预览"),
            "subtitle": subtitle,
            "is_svg": is_svg,
            "svg_code": svg_code,
            "path": p_str if isinstance(p_str, str) and not p_str.startswith("data:") else "",
        })
        idx = 0
    else:
        idx = max(0, min(len(items) - 1, int(initial_index)))
    return items, idx


def _resolve_stage_dimensions(page: Any, *, has_transport_bar: bool = False) -> tuple[int, int]:
    """根据当前窗口尺寸计算预览画布显式宽高，确保无 width/height 属性的 viewBox SVG 与低分视频均能铺满居中渲染。"""
    win_w = 0
    win_h = 0
    try:
        win = getattr(page, "window", None)
        if win is not None:
            win_w = int(float(getattr(win, "width", 0) or 0))
            win_h = int(float(getattr(win, "height", 0) or 0))
    except Exception:
        win_w, win_h = 0, 0
    if win_w <= 100:
        try:
            win_w = int(float(getattr(page, "width", 0) or 0))
        except Exception:
            win_w = 0
    if win_h <= 100:
        try:
            win_h = int(float(getattr(page, "height", 0) or 0))
        except Exception:
            win_h = 0
    if win_w <= 100:
        win_w = 1240
    if win_h <= 100:
        win_h = 800
    stage_w = max(420, win_w - 116)
    stage_h = max(280, win_h - (236 if has_transport_bar else 188))
    return stage_w, stage_h


def open_image_preview(
    page: Any,
    src: Any,
    *,
    title: str = "",
    subtitle: str = "",
    is_svg: bool = False,
    svg_code: str = "",
    bg_mode: str = "dark",
    gallery: Optional[Sequence[Any]] = None,
    initial_index: int = 0,
    actions: Optional[list[ft.Control]] = None,
    actions_builder: Optional[Callable[[dict[str, Any]], list[ft.Control]]] = None,
    enable_annotation: bool = True,
    start_in_edit_mode: bool = False,
    on_save_edited: Optional[Callable[[Path], None]] = None,
    apply_button_label: str = "",
    edited_output_dir: Optional[Path] = None,
) -> None:
    """打开软件内全屏图片 / SVG 交互式预览灯箱（缩放、平移、旋转、背景切换、多图翻页、源码查看与交互式圈选标注）。"""
    if page is None:
        return

    items, cur_idx = _normalize_gallery_items(
        src,
        title=title,
        subtitle=subtitle,
        is_svg=is_svg,
        svg_code=svg_code,
        gallery=gallery,
        initial_index=initial_index,
    )
    init_item = items[cur_idx]
    init_bg = bg_mode if bg_mode in ("dark", "light", "gray") else ("light" if init_item.get("is_svg") else "dark")
    if bg_mode == "dark" and init_item.get("is_svg") and not is_svg:
        init_bg = "light"
    state: dict[str, Any] = {
        "idx": cur_idx,
        "zoom": 1.0,
        "rot_deg": 0,
        "bg_key": init_bg,
        "bg_user_set": False,
        "show_source": False,
        "edit_mode": False,
        "annot_tool": "circle",
        "annot_color": "#FF3B30",
        "annot_width": 4.5,
        "annot_disp_w": 640,
        "annot_disp_h": 480,
        "annot_base_im": None,
        "active_op": None,
        "selected_sticker_id": "",
        "sticker_drag": None,
    }
    annot_ops: list[dict[str, Any]] = []
    undo_stack: list[list[dict[str, Any]]] = []
    redo_stack: list[list[dict[str, Any]]] = []

    top_icon = ft.Icon(
        ft.Icons.POLYLINE_ROUNDED if init_item.get("is_svg") else ft.Icons.IMAGE_OUTLINED,
        size=18,
        color="#FFFFFF",
    )
    title_txt = ft.Text("", size=14, weight=ft.FontWeight.W_600, color="#FFFFFF", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    meta_txt = ft.Text("", size=11, color="#A8B3C5", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    counter_txt = ft.Text("", size=12, color="#D8DEE9", visible=len(items) > 1)
    zoom_lbl = ft.Text("100%", size=12, color="#FFFFFF", weight=ft.FontWeight.W_500)
    default_hint_str = "滚轮/双指缩放 · 拖拽平移 · 快捷键 +/-/0/R · 点击顶部「标注涂鸦」可画圈或贴图 · Esc 关闭"
    edit_hint_str = "拖拽画圈/框选/涂鸦 · 点击「贴图」或 Ctrl/Cmd+V 贴入图片并拖拽缩放 · Ctrl/Cmd+Z 撤销 · Esc 退出"
    bottom_hint_txt = ft.Text(
        default_hint_str,
        size=11,
        color="#9AA5B4",
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
        expand=True,
    )

    stage_w, stage_h = _resolve_stage_dimensions(page, has_transport_bar=False)
    preview_img = ft.Image(
        src="",
        width=stage_w,
        height=stage_h,
        fit=ft.BoxFit.CONTAIN,
        gapless_playback=True,
        rotate=ft.Rotate(angle=0.0),
        error_content=ft.Column(
            [
                ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, size=36, color="#9AA5B4"),
                ft.Text("无法直接渲染该文件，请点击下方按钮保存或在外部打开", size=12, color="#9AA5B4"),
            ],
            spacing=8,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    viewer = ft.InteractiveViewer(
        content=ft.Container(
            content=preview_img,
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.all(16),
        ),
        min_scale=0.2,
        max_scale=12.0,
        pan_enabled=True,
        scale_enabled=True,
        trackpad_scroll_causes_scale=True,
        boundary_margin=ft.Margin.all(280),
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
    )

    source_text = ft.Text(
        "",
        size=12,
        font_family=MONO_FONT_FAMILY,
        selectable=True,
        color="#E5E9F0",
    )
    source_box = ft.Container(
        content=ft.ListView(controls=[source_text], padding=ft.Padding.all(16)),
        bgcolor="#141821",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.16, "#FFFFFF")),
        border_radius=12,
        visible=False,
        expand=True,
    )

    bg_color_map = {k: col for k, _, col in _BG_PRESETS}
    canvas_frame = ft.Container(
        content=viewer,
        alignment=ft.Alignment.CENTER,
        bgcolor=bg_color_map.get(state["bg_key"], "#12151C"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.14, "#FFFFFF")),
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        visible=True,
        expand=True,
    )

    def _safe_update(*ctrls: ft.Control) -> None:
        if ctrls:
            for c in ctrls:
                try:
                    if getattr(c, "page", None) is not None:
                        c.update()
                        continue
                except Exception:
                    pass
                try:
                    page.update()
                    return
                except Exception:
                    return
            return
        try:
            page.update()
        except Exception:
            pass

    # ── 交互式圈选、贴图与涂鸦标注舞台 ──
    annot_bg_img = ft.Image(
        src="",
        width=640,
        height=480,
        fit=ft.BoxFit.FILL,
        gapless_playback=True,
    )
    annot_mosaic_canvas = cv.Canvas(shapes=[], width=640, height=480)
    annot_stickers_layer = ft.Stack(controls=[], width=640, height=480)
    annot_canvas = cv.Canvas(shapes=[], width=640, height=480)
    annot_hit_box = ft.Container(width=640, height=480, bgcolor=ft.Colors.TRANSPARENT)
    sticker_widget_map: dict[str, tuple[ft.Container, ft.Image]] = {}

    def _clone_ops(src_ops: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        cloned: list[dict[str, Any]] = []
        for op in src_ops:
            d = dict(op)
            if "points" in d and isinstance(d["points"], list):
                d["points"] = list(d["points"])
            cloned.append(d)
        return cloned

    def _record_undo_before_change() -> None:
        undo_stack.append(_clone_ops(annot_ops))
        if len(undo_stack) > 60:
            undo_stack.pop(0)
        redo_stack.clear()

    def _find_sticker_op(sticker_id: str) -> Optional[dict[str, Any]]:
        if not sticker_id:
            return None
        for op in annot_ops:
            if op.get("tool") == "sticker" and op.get("id") == sticker_id:
                return op
        return None

    def _rebuild_stickers_layer(*, geometry_only: bool = False) -> None:
        dw = float(state["annot_disp_w"])
        dh = float(state["annot_disp_h"])
        sticker_ops = [op for op in annot_ops if op.get("tool") == "sticker"]
        if geometry_only and len(sticker_ops) == len(annot_stickers_layer.controls):
            all_found = True
            for op in sticker_ops:
                sid = str(op.get("id") or "")
                pair = sticker_widget_map.get(sid)
                if pair is None:
                    all_found = False
                    break
                box_c, img_c = pair
                lx = float(op["x0"]) * dw
                ly = float(op["y0"]) * dh
                lw = max(8.0, (float(op["x1"]) - float(op["x0"])) * dw)
                lh = max(8.0, (float(op["y1"]) - float(op["y0"])) * dh)
                box_c.left = lx
                box_c.top = ly
                box_c.width = lw
                box_c.height = lh
                img_c.width = lw
                img_c.height = lh
            if all_found:
                return

        sticker_widget_map.clear()
        ctrls: list[ft.Control] = []
        for op in sticker_ops:
            sid = str(op.get("id") or "")
            lx = float(op["x0"]) * dw
            ly = float(op["y0"]) * dh
            lw = max(8.0, (float(op["x1"]) - float(op["x0"])) * dw)
            lh = max(8.0, (float(op["y1"]) - float(op["y0"])) * dh)
            img_c = ft.Image(
                src=op.get("png_bytes") or op.get("path") or "",
                width=lw,
                height=lh,
                fit=ft.BoxFit.FILL,
                gapless_playback=True,
            )
            box_c = ft.Container(
                content=img_c,
                left=lx,
                top=ly,
                width=lw,
                height=lh,
            )
            if sid:
                sticker_widget_map[sid] = (box_c, img_c)
            ctrls.append(box_c)
        annot_stickers_layer.controls = ctrls

    def _build_mosaic_shapes(op: dict[str, Any], dw: int, dh: int, *, is_active: bool) -> list[Any]:
        x = min(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * dw
        y = min(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * dh
        w = abs(float(op.get("x1", 0.0)) - float(op.get("x0", 0.0))) * dw
        h = abs(float(op.get("y1", 0.0)) - float(op.get("y0", 0.0))) * dh
        if w < 2.0 or h < 2.0:
            return []
        if is_active or state["annot_base_im"] is None:
            shapes: list[Any] = [
                cv.Rect(
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    paint=ft.Paint(color=ft.Colors.with_opacity(0.26, "#000000"), style=ft.PaintingStyle.FILL),
                ),
                cv.Rect(
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    paint=ft.Paint(color="#00E5FF", stroke_width=1.5, style=ft.PaintingStyle.STROKE),
                ),
            ]
            step = max(10.0, float(op.get("width", 4.5)) * 3.0)
            gx = x + step
            while gx < x + w - 1:
                shapes.append(
                    cv.Line(
                        x1=gx,
                        y1=y,
                        x2=gx,
                        y2=y + h,
                        paint=ft.Paint(color=ft.Colors.with_opacity(0.35, "#FFFFFF"), stroke_width=1.0),
                    )
                )
                gx += step
            gy = y + step
            while gy < y + h - 1:
                shapes.append(
                    cv.Line(
                        x1=x,
                        y1=gy,
                        x2=x + w,
                        y2=gy,
                        paint=ft.Paint(color=ft.Colors.with_opacity(0.35, "#FFFFFF"), stroke_width=1.0),
                    )
                )
                gy += step
            return shapes

        base_im: Image.Image = state["annot_base_im"]
        iw, ih = base_im.size
        px0 = max(0, min(iw - 1, int(round((x / dw) * iw))))
        py0 = max(0, min(ih - 1, int(round((y / dh) * ih))))
        px1 = max(px0 + 1, min(iw, int(round(((x + w) / dw) * iw))))
        py1 = max(py0 + 1, min(ih, int(round(((y + h) / dh) * ih))))
        cell_disp = max(8.0, float(op.get("width", 4.5)) * 3.2)
        cols = min(26, max(1, int(round(w / cell_disp))))
        rows = min(26, max(1, int(round(h / cell_disp))))
        small = base_im.crop((px0, py0, px1, py1)).convert("RGB").resize((cols, rows), Image.Resampling.BILINEAR)
        cw = w / cols
        ch = h / rows
        tiles: list[Any] = []
        pix_access = small.load()
        for ry in range(rows):
            for cx_i in range(cols):
                r_c, g_c, b_c = pix_access[cx_i, ry]
                tiles.append(
                    cv.Rect(
                        x=x + cx_i * cw,
                        y=y + ry * ch,
                        width=cw + 0.6,
                        height=ch + 0.6,
                        paint=ft.Paint(color=f"#{r_c:02X}{g_c:02X}{b_c:02X}", style=ft.PaintingStyle.FILL, anti_alias=False),
                    )
                )
        return tiles

    def _rebuild_annot_canvas() -> None:
        dw = int(state["annot_disp_w"])
        dh = int(state["annot_disp_h"])
        mosaic_shapes: list[Any] = []
        shapes: list[Any] = []
        all_ops: list[tuple[dict[str, Any], bool]] = [(o, False) for o in annot_ops]
        if state["active_op"] is not None:
            all_ops.append((state["active_op"], True))

        for op, is_act in all_ops:
            tool = str(op.get("tool") or "circle")
            if tool == "mosaic":
                mosaic_shapes.extend(_build_mosaic_shapes(op, dw, dh, is_active=is_act))
                continue
            if tool == "sticker":
                continue
            col = str(op.get("color") or "#FF3B30")
            sw = float(op.get("width", 4.5))
            stroke_paint = ft.Paint(
                color=col,
                stroke_width=sw,
                style=ft.PaintingStyle.STROKE,
                stroke_cap=ft.StrokeCap.ROUND,
                stroke_join=ft.StrokeJoin.ROUND,
                anti_alias=True,
            )
            if tool in ("circle", "rect"):
                x = min(float(op.get("x0", 0.0)), float(op.get("x1", 0.0))) * dw
                y = min(float(op.get("y0", 0.0)), float(op.get("y1", 0.0))) * dh
                w = abs(float(op.get("x1", 0.0)) - float(op.get("x0", 0.0))) * dw
                h = abs(float(op.get("y1", 0.0)) - float(op.get("y0", 0.0))) * dh
                if w >= 1.0 and h >= 1.0:
                    if tool == "circle":
                        shapes.append(cv.Oval(x=x, y=y, width=w, height=h, paint=stroke_paint))
                    else:
                        shapes.append(cv.Rect(x=x, y=y, width=w, height=h, border_radius=2, paint=stroke_paint))
            elif tool == "arrow":
                sx = float(op.get("x0", 0.0)) * dw
                sy = float(op.get("y0", 0.0)) * dh
                tx = float(op.get("x1", 0.0)) * dw
                ty = float(op.get("y1", 0.0)) * dh
                dist = math.hypot(tx - sx, ty - sy)
                if dist >= 2.0:
                    ang = math.atan2(ty - sy, tx - sx)
                    head_len = min(max(sw * 3.8, 14.0), dist * 0.58)
                    wing = math.radians(27.0)
                    lx = tx - head_len * math.cos(ang - wing)
                    ly = ty - head_len * math.sin(ang - wing)
                    rx = tx - head_len * math.cos(ang + wing)
                    ry = ty - head_len * math.sin(ang + wing)
                    bx = tx - head_len * 0.68 * math.cos(ang)
                    by = ty - head_len * 0.68 * math.sin(ang)
                    shapes.append(cv.Line(x1=sx, y1=sy, x2=bx, y2=by, paint=stroke_paint))
                    shapes.append(
                        cv.Path(
                            elements=[
                                cv.Path.MoveTo(tx, ty),
                                cv.Path.LineTo(lx, ly),
                                cv.Path.LineTo(rx, ry),
                                cv.Path.Close(),
                            ],
                            paint=ft.Paint(color=col, style=ft.PaintingStyle.FILL, anti_alias=True),
                        )
                    )
            elif tool == "brush":
                pts = op.get("points") or []
                if len(pts) == 1:
                    px = float(pts[0][0]) * dw
                    py = float(pts[0][1]) * dh
                    shapes.append(
                        cv.Oval(
                            x=px - sw / 2.0,
                            y=py - sw / 2.0,
                            width=sw,
                            height=sw,
                            paint=ft.Paint(color=col, style=ft.PaintingStyle.FILL, anti_alias=True),
                        )
                    )
                elif len(pts) >= 2:
                    elems: list[Any] = [cv.Path.MoveTo(float(pts[0][0]) * dw, float(pts[0][1]) * dh)]
                    for pt in pts[1:]:
                        elems.append(cv.Path.LineTo(float(pt[0]) * dw, float(pt[1]) * dh))
                    shapes.append(cv.Path(elements=elems, paint=stroke_paint))

        # 贴图选中框、右下角等比缩放手柄与右上角删除按钮
        if state["annot_tool"] == "sticker" and state["selected_sticker_id"]:
            sel_op = _find_sticker_op(state["selected_sticker_id"])
            if sel_op is not None:
                sx0 = float(sel_op["x0"]) * dw
                sy0 = float(sel_op["y0"]) * dh
                sx1 = float(sel_op["x1"]) * dw
                sy1 = float(sel_op["y1"]) * dh
                sw_box = max(8.0, sx1 - sx0)
                sh_box = max(8.0, sy1 - sy0)
                shapes.append(
                    cv.Rect(
                        x=sx0,
                        y=sy0,
                        width=sw_box,
                        height=sh_box,
                        paint=ft.Paint(color="#0A84FF", stroke_width=2.0, style=ft.PaintingStyle.STROKE, anti_alias=True),
                    )
                )
                # 右下角缩放手柄
                hr = 7.0
                shapes.append(
                    cv.Oval(
                        x=sx1 - hr,
                        y=sy1 - hr,
                        width=hr * 2,
                        height=hr * 2,
                        paint=ft.Paint(color="#FFFFFF", style=ft.PaintingStyle.FILL, anti_alias=True),
                    )
                )
                shapes.append(
                    cv.Oval(
                        x=sx1 - hr,
                        y=sy1 - hr,
                        width=hr * 2,
                        height=hr * 2,
                        paint=ft.Paint(color="#0A84FF", stroke_width=2.4, style=ft.PaintingStyle.STROKE, anti_alias=True),
                    )
                )
                # 右上角删除手柄
                dr = 8.5
                shapes.append(
                    cv.Oval(
                        x=sx1 - dr,
                        y=sy0 - dr,
                        width=dr * 2,
                        height=dr * 2,
                        paint=ft.Paint(color="#FF3B30", style=ft.PaintingStyle.FILL, anti_alias=True),
                    )
                )
                cross_paint = ft.Paint(color="#FFFFFF", stroke_width=1.8, stroke_cap=ft.StrokeCap.ROUND, anti_alias=True)
                shapes.append(cv.Line(x1=sx1 - 3.5, y1=sy0 - 3.5, x2=sx1 + 3.5, y2=sy0 + 3.5, paint=cross_paint))
                shapes.append(cv.Line(x1=sx1 + 3.5, y1=sy0 - 3.5, x2=sx1 - 3.5, y2=sy0 + 3.5, paint=cross_paint))

        annot_mosaic_canvas.shapes = mosaic_shapes
        annot_canvas.shapes = shapes

    def _extract_local_px(e: Any) -> tuple[float, float]:
        lp = getattr(e, "local_position", None)
        if lp is not None:
            return float(getattr(lp, "x", 0.0) or 0.0), float(getattr(lp, "y", 0.0) or 0.0)
        return float(getattr(e, "local_x", 0.0) or 0.0), float(getattr(e, "local_y", 0.0) or 0.0)

    def _extract_norm_xy(e: Any) -> tuple[float, float]:
        dw = max(1.0, float(state["annot_disp_w"]))
        dh = max(1.0, float(state["annot_disp_h"]))
        lx, ly = _extract_local_px(e)
        return max(0.0, min(1.0, lx / dw)), max(0.0, min(1.0, ly / dh))

    def _delete_selected_sticker() -> bool:
        sid = str(state.get("selected_sticker_id") or "")
        sel = _find_sticker_op(sid)
        if sel is None:
            return False
        _record_undo_before_change()
        annot_ops[:] = [o for o in annot_ops if not (o.get("tool") == "sticker" and o.get("id") == sid)]
        rem_stickers = [o for o in annot_ops if o.get("tool") == "sticker"]
        if rem_stickers:
            state["selected_sticker_id"] = str(rem_stickers[-1]["id"])
        else:
            state["selected_sticker_id"] = ""
            if state["annot_tool"] == "sticker":
                state["annot_tool"] = "circle"
        _rebuild_stickers_layer()
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()
        return True

    def _hit_test_sticker_at(lx: float, ly: float, dw: float, dh: float) -> Optional[dict[str, Any]]:
        for op in reversed(annot_ops):
            if op.get("tool") != "sticker":
                continue
            sx0, sy0 = float(op["x0"]) * dw, float(op["y0"]) * dh
            sx1, sy1 = float(op["x1"]) * dw, float(op["y1"]) * dh
            if sx0 <= lx <= sx1 and sy0 <= ly <= sy1:
                return op
        return None

    def _on_annot_tap_down(e: Any) -> None:
        if not state["edit_mode"] or state["annot_tool"] != "sticker":
            return
        dw = max(1.0, float(state["annot_disp_w"]))
        dh = max(1.0, float(state["annot_disp_h"]))
        lx, ly = _extract_local_px(e)
        sel = _find_sticker_op(state["selected_sticker_id"])
        if sel is not None:
            sx1, sy0 = float(sel["x1"]) * dw, float(sel["y0"]) * dh
            if math.hypot(lx - sx1, ly - sy0) <= 15.0:
                _delete_selected_sticker()
                return
        hit = _hit_test_sticker_at(lx, ly, dw, dh)
        new_id = str(hit["id"]) if hit is not None else ""
        if new_id != state["selected_sticker_id"]:
            state["selected_sticker_id"] = new_id
            _rebuild_annot_canvas()
            _safe_update(annot_canvas)

    def _on_annot_pan_start(e: Any) -> None:
        if not state["edit_mode"]:
            return
        tool = state["annot_tool"]
        if tool == "sticker":
            dw = max(1.0, float(state["annot_disp_w"]))
            dh = max(1.0, float(state["annot_disp_h"]))
            lx, ly = _extract_local_px(e)
            sel = _find_sticker_op(state["selected_sticker_id"])
            if sel is not None:
                sx0, sy0 = float(sel["x0"]) * dw, float(sel["y0"]) * dh
                sx1, sy1 = float(sel["x1"]) * dw, float(sel["y1"]) * dh
                if math.hypot(lx - sx1, ly - sy0) <= 15.0:
                    _delete_selected_sticker()
                    return
                if math.hypot(lx - sx1, ly - sy1) <= 19.0:
                    state["sticker_drag"] = {
                        "mode": "resize",
                        "id": sel["id"],
                        "anchor_x": sx0,
                        "anchor_y": sy0,
                        "aspect": float(sel.get("disp_aspect") or ((sx1 - sx0) / max(1.0, sy1 - sy0))),
                        "pre_snapshot": _clone_ops(annot_ops),
                        "moved": False,
                    }
                    return
            hit = _hit_test_sticker_at(lx, ly, dw, dh)
            if hit is not None:
                state["selected_sticker_id"] = str(hit["id"])
                state["sticker_drag"] = {
                    "mode": "move",
                    "id": hit["id"],
                    "start_lx": lx,
                    "start_ly": ly,
                    "orig_box": (float(hit["x0"]), float(hit["y0"]), float(hit["x1"]), float(hit["y1"])),
                    "pre_snapshot": _clone_ops(annot_ops),
                    "moved": False,
                }
            else:
                state["selected_sticker_id"] = ""
                state["sticker_drag"] = None
            _rebuild_annot_canvas()
            _safe_update(annot_canvas)
            return

        nx, ny = _extract_norm_xy(e)
        if tool == "brush":
            state["active_op"] = {
                "tool": "brush",
                "points": [(nx, ny)],
                "color": state["annot_color"],
                "width": state["annot_width"],
            }
        else:
            state["active_op"] = {
                "tool": tool,
                "x0": nx,
                "y0": ny,
                "x1": nx,
                "y1": ny,
                "color": state["annot_color"],
                "width": state["annot_width"],
            }
        _rebuild_annot_canvas()
        _safe_update(annot_mosaic_canvas, annot_canvas)

    def _on_annot_pan_update(e: Any) -> None:
        if not state["edit_mode"]:
            return
        sdrag = state.get("sticker_drag")
        if sdrag is not None:
            dw = max(1.0, float(state["annot_disp_w"]))
            dh = max(1.0, float(state["annot_disp_h"]))
            lx, ly = _extract_local_px(e)
            target = _find_sticker_op(str(sdrag["id"]))
            if target is None:
                state["sticker_drag"] = None
                return
            if sdrag["mode"] == "resize":
                ax, ay = float(sdrag["anchor_x"]), float(sdrag["anchor_y"])
                aspect = max(0.08, float(sdrag["aspect"]))
                raw_w = max(24.0, lx - ax)
                raw_h = max(24.0, ly - ay)
                new_w = min(dw * 1.4, max(24.0, (raw_w + raw_h * aspect) * 0.5))
                new_h = new_w / aspect
                if new_h < 20.0:
                    new_h = 20.0
                    new_w = new_h * aspect
                target["x1"] = (ax + new_w) / dw
                target["y1"] = (ay + new_h) / dh
                sdrag["moved"] = True
            else:
                ox0, oy0, ox1, oy1 = sdrag["orig_box"]
                bw_n, bh_n = ox1 - ox0, oy1 - oy0
                dx = (lx - float(sdrag["start_lx"])) / dw
                dy = (ly - float(sdrag["start_ly"])) / dh
                nx0 = max(-bw_n * 0.7, min(1.0 - bw_n * 0.3, ox0 + dx))
                ny0 = max(-bh_n * 0.7, min(1.0 - bh_n * 0.3, oy0 + dy))
                target["x0"] = nx0
                target["y0"] = ny0
                target["x1"] = nx0 + bw_n
                target["y1"] = ny0 + bh_n
                if abs(dx * dw) >= 1.0 or abs(dy * dh) >= 1.0:
                    sdrag["moved"] = True
            _rebuild_stickers_layer(geometry_only=True)
            _rebuild_annot_canvas()
            _safe_update(annot_stickers_layer, annot_canvas)
            return

        act = state["active_op"]
        if act is None:
            return
        nx, ny = _extract_norm_xy(e)
        if act["tool"] == "brush":
            pts = act["points"]
            min_step = 1.2 / max(1.0, float(max(state["annot_disp_w"], state["annot_disp_h"])))
            if not pts or math.hypot(nx - pts[-1][0], ny - pts[-1][1]) >= min_step:
                pts.append((nx, ny))
        else:
            act["x1"] = nx
            act["y1"] = ny
        _rebuild_annot_canvas()
        _safe_update(annot_mosaic_canvas, annot_canvas)

    def _on_annot_pan_end(_e: Any = None) -> None:
        if not state["edit_mode"]:
            return
        sdrag = state.get("sticker_drag")
        if sdrag is not None:
            state["sticker_drag"] = None
            if sdrag.get("moved"):
                undo_stack.append(sdrag["pre_snapshot"])
                if len(undo_stack) > 60:
                    undo_stack.pop(0)
                redo_stack.clear()
                _refresh_annot_toolbar()
                _safe_update(annot_toolbar)
            return

        act = state["active_op"]
        if act is None:
            return
        state["active_op"] = None
        dw = float(state["annot_disp_w"])
        dh = float(state["annot_disp_h"])
        if act["tool"] != "brush":
            span = math.hypot((act["x1"] - act["x0"]) * dw, (act["y1"] - act["y0"]) * dh)
            valid = span >= 2.5
        else:
            valid = len(act.get("points") or []) >= 1
        if valid:
            _record_undo_before_change()
            annot_ops.append(act)
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()

    annot_gesture = ft.GestureDetector(
        content=annot_hit_box,
        left=0,
        top=0,
        width=640,
        height=480,
        drag_interval=10,
        mouse_cursor=ft.MouseCursor.PRECISE,
        on_tap_down=_on_annot_tap_down,
        on_pan_start=_on_annot_pan_start,
        on_pan_update=_on_annot_pan_update,
        on_pan_end=_on_annot_pan_end,
    )

    annot_stack = ft.Stack(
        controls=[],
        width=640,
        height=480,
    )
    annot_board = ft.Container(
        content=annot_stack,
        width=640,
        height=480,
        border=ft.Border.all(1.5, ft.Colors.with_opacity(0.32, "#FFFFFF")),
        border_radius=4,
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
    )
    annot_stage = ft.Container(
        content=annot_board,
        alignment=ft.Alignment.CENTER,
        bgcolor=bg_color_map.get(state["bg_key"], "#12151C"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.14, "#FFFFFF")),
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        visible=False,
        expand=True,
    )

    annot_tools_host = ft.Row(controls=[], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    annot_colors_host = ft.Row(controls=[], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    annot_widths_host = ft.Row(controls=[], spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    annot_actions_host = ft.Row(controls=[], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _add_sticker_pil(raw_im: Image.Image, *, source_path: str = "") -> Optional[dict[str, Any]]:
        if not state["edit_mode"]:
            _set_edit_mode(True)
        if not state["edit_mode"]:
            return None
        try:
            st_rgba = ImageOps.exif_transpose(raw_im).convert("RGBA")
        except Exception:
            return None
        sw_px, sh_px = st_rgba.size
        if sw_px < 2 or sh_px < 2:
            return None

        preview_im = st_rgba
        if max(sw_px, sh_px) > 960:
            s_prev = 960.0 / float(max(sw_px, sh_px))
            preview_im = st_rgba.resize(
                (max(2, int(round(sw_px * s_prev))), max(2, int(round(sh_px * s_prev)))),
                Image.Resampling.BILINEAR,
            )
        buf = io.BytesIO()
        preview_im.save(buf, format="PNG", compress_level=1)
        png_bytes = buf.getvalue()

        dw = max(64.0, float(state["annot_disp_w"]))
        dh = max(64.0, float(state["annot_disp_h"]))
        aspect = sw_px / float(max(1, sh_px))
        target_side = max(56.0, min(dw, dh) * 0.38)
        if aspect >= 1.0:
            disp_sw = min(dw * 0.65, target_side)
            disp_sh = disp_sw / aspect
        else:
            disp_sh = min(dh * 0.65, target_side)
            disp_sw = disp_sh * aspect
        if disp_sw > dw * 0.75:
            ratio = (dw * 0.75) / disp_sw
            disp_sw *= ratio
            disp_sh *= ratio
        if disp_sh > dh * 0.75:
            ratio = (dh * 0.75) / disp_sh
            disp_sw *= ratio
            disp_sh *= ratio

        existing_cnt = sum(1 for o in annot_ops if o.get("tool") == "sticker")
        off = ((existing_cnt % 5) - 2) * 0.035 if existing_cnt > 0 else 0.0
        cx = max(0.25, min(0.75, 0.5 + off))
        cy = max(0.25, min(0.75, 0.5 + off))
        nw, nh = disp_sw / dw, disp_sh / dh

        sid = f"stk_{int(time.time() * 1000)}_{len(annot_ops)}"
        op: dict[str, Any] = {
            "tool": "sticker",
            "id": sid,
            "x0": cx - nw * 0.5,
            "y0": cy - nh * 0.5,
            "x1": cx + nw * 0.5,
            "y1": cy + nh * 0.5,
            "disp_aspect": disp_sw / max(1.0, disp_sh),
            "image": st_rgba,
            "png_bytes": png_bytes,
            "path": source_path,
        }
        _record_undo_before_change()
        annot_ops.append(op)
        state["annot_tool"] = "sticker"
        state["selected_sticker_id"] = sid
        annot_gesture.mouse_cursor = ft.MouseCursor.MOVE
        _rebuild_stickers_layer()
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()
        return op

    def _on_pick_sticker_files(_=None) -> None:
        async def _pick_and_add() -> None:
            picked = await pick_files(
                page,
                dialog_title="选择要贴入的图片（支持透明底 PNG / JPG / WebP）",
                allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp", "gif"],
                allow_multiple=True,
            )
            if not picked:
                return
            for f in picked:
                fp = getattr(f, "path", None)
                if not fp or not Path(fp).is_file():
                    continue
                try:
                    with Image.open(fp) as im_f:
                        _add_sticker_pil(im_f.copy(), source_path=str(fp))
                except Exception:
                    pass

        if hasattr(page, "run_task"):
            page.run_task(_pick_and_add)

    def _paste_sticker_from_clipboard(_=None) -> bool:
        try:
            from PIL import ImageGrab

            clip = ImageGrab.grabclipboard()
        except Exception:
            return False
        if isinstance(clip, Image.Image):
            return _add_sticker_pil(clip) is not None
        if isinstance(clip, list):
            added = False
            for entry in clip:
                p = Path(str(entry))
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTS:
                    try:
                        with Image.open(p) as im_c:
                            if _add_sticker_pil(im_c.copy(), source_path=str(p)) is not None:
                                added = True
                    except Exception:
                        pass
            return added
        return False

    def _select_annot_tool(tool_key: str) -> None:
        state["annot_tool"] = tool_key
        if tool_key == "sticker":
            annot_gesture.mouse_cursor = ft.MouseCursor.MOVE
            if not _find_sticker_op(state["selected_sticker_id"]):
                stickers = [o for o in annot_ops if o.get("tool") == "sticker"]
                state["selected_sticker_id"] = str(stickers[-1]["id"]) if stickers else ""
        else:
            annot_gesture.mouse_cursor = ft.MouseCursor.PRECISE
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update(annot_toolbar, annot_canvas, annot_gesture)

    def _select_annot_color(hex_col: str) -> None:
        state["annot_color"] = hex_col
        _refresh_annot_toolbar()
        _safe_update(annot_toolbar)

    def _select_annot_width(w_val: float) -> None:
        state["annot_width"] = w_val
        _refresh_annot_toolbar()
        _safe_update(annot_toolbar)

    def _undo_annot(_=None) -> None:
        if not undo_stack:
            return
        redo_stack.append(_clone_ops(annot_ops))
        annot_ops[:] = undo_stack.pop()
        if not _find_sticker_op(state["selected_sticker_id"]):
            rem = [o for o in annot_ops if o.get("tool") == "sticker"]
            state["selected_sticker_id"] = str(rem[-1]["id"]) if rem else ""
            if not rem and state["annot_tool"] == "sticker":
                state["annot_tool"] = "circle"
                annot_gesture.mouse_cursor = ft.MouseCursor.PRECISE
        _rebuild_stickers_layer()
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()

    def _redo_annot(_=None) -> None:
        if not redo_stack:
            return
        undo_stack.append(_clone_ops(annot_ops))
        annot_ops[:] = redo_stack.pop()
        rem = [o for o in annot_ops if o.get("tool") == "sticker"]
        if rem and not _find_sticker_op(state["selected_sticker_id"]):
            state["selected_sticker_id"] = str(rem[-1]["id"])
        _rebuild_stickers_layer()
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()

    def _clear_annot(_=None) -> None:
        if not annot_ops:
            return
        _record_undo_before_change()
        annot_ops.clear()
        state["selected_sticker_id"] = ""
        if state["annot_tool"] == "sticker":
            state["annot_tool"] = "circle"
            annot_gesture.mouse_cursor = ft.MouseCursor.PRECISE
        _rebuild_stickers_layer()
        _refresh_annot_toolbar()
        _rebuild_annot_canvas()
        _safe_update()

    def _render_current_annotated_pil() -> Optional[Image.Image]:
        base_im: Optional[Image.Image] = state.get("annot_base_im")
        if base_im is None:
            item = items[state["idx"]]
            base_im, _ = _load_pil_image_from_src(item["src"], rot_deg=state["rot_deg"])
        if base_im is None:
            return None
        return render_annotations_to_image(
            base_im,
            annot_ops,
            display_size=(int(state["annot_disp_w"]), int(state["annot_disp_h"])),
        )

    def _save_annotations_as(_=None) -> None:
        rendered = _render_current_annotated_pil()
        if rendered is None:
            return
        item = items[state["idx"]]
        orig_p = Path(item["path"]) if item.get("path") else None
        stem = orig_p.stem if orig_p else "annotated_image"
        init_dir = str(orig_p.parent) if (orig_p and orig_p.parent.is_dir()) else None
        suggested = f"{stem}_annotated.png"

        async def _pick_and_save() -> None:
            dest = await save_file(
                page,
                dialog_title="另存标注后的图片",
                file_name=suggested,
                initial_directory=init_dir,
                allowed_extensions=["png"],
            )
            if not dest:
                return
            out_p = Path(dest)
            if out_p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                out_p = out_p.with_suffix(".png")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            save_im = rendered.convert("RGB") if out_p.suffix.lower() in (".jpg", ".jpeg") else rendered
            save_im.save(out_p)
            meta_txt.value = f"已另存至 {out_p.name} · {inspect_image_meta(out_p)}"
            _safe_update(meta_txt)

        if hasattr(page, "run_task"):
            page.run_task(_pick_and_save)

    def _apply_annotations(_=None) -> None:
        item = items[state["idx"]]
        if not annot_ops and state["rot_deg"] == 0:
            cur_p = Path(item["path"]) if item.get("path") else None
            _set_edit_mode(False)
            if callable(on_save_edited) and cur_p and cur_p.is_file():
                on_save_edited(cur_p)
            return

        rendered = _render_current_annotated_pil()
        if rendered is None:
            _set_edit_mode(False)
            return

        out_dir = Path(edited_output_dir) if edited_output_dir else (Path(tempfile.gettempdir()) / "mtools_annotated")
        out_dir.mkdir(parents=True, exist_ok=True)
        orig_p = Path(item["path"]) if item.get("path") else None
        clean_stem = (orig_p.stem if orig_p else "image").split("_annot_")[0][:36] or "image"
        out_path = out_dir / f"{clean_stem}_annot_{int(time.time() * 1000)}.png"
        rendered.save(out_path, format="PNG")

        item["src"] = str(out_path)
        item["path"] = str(out_path)
        item["title"] = out_path.name
        item["subtitle"] = inspect_image_meta(out_path)
        state["rot_deg"] = 0
        state["zoom"] = 1.0
        zoom_lbl.value = "100%"
        preview_img.rotate = ft.Rotate(angle=0.0)
        preview_img.src = str(out_path)
        title_txt.value = item["title"]
        meta_txt.value = item["subtitle"]
        _rebuild_bottom_actions(item)
        _set_edit_mode(False)
        if callable(on_save_edited):
            on_save_edited(out_path)

    effective_apply_label = apply_button_label or ("完成并应用" if callable(on_save_edited) else "完成标注")

    def _refresh_annot_toolbar() -> None:
        cur_tool = state["annot_tool"]
        has_stickers = any(o.get("tool") == "sticker" for o in annot_ops)
        tool_pills: list[ft.Control] = [
            _make_icon_pill_btn(
                t_icon,
                f"{t_lbl} (快捷键 {idx_t + 1})",
                lambda _, tk=t_key: _select_annot_tool(tk),
                label=t_lbl,
                active=(cur_tool == t_key),
            )
            for idx_t, (t_key, t_lbl, t_icon) in enumerate(_ANNOT_TOOLS)
        ]
        tool_pills.append(
            _make_icon_pill_btn(
                ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                "选择本地图片贴入画面（支持透明 PNG，也可直接按 Ctrl/Cmd+V 粘贴剪贴板图片）",
                _on_pick_sticker_files,
                label="+贴图" if has_stickers else "贴图",
                active=False,
            )
        )
        if has_stickers:
            tool_pills.append(
                _make_icon_pill_btn(
                    ft.Icons.OPEN_WITH_ROUNDED,
                    "拖拽移动贴图位置、拉动右下角缩放或点击右上角删除 (快捷键 6)",
                    lambda _: _select_annot_tool("sticker"),
                    label="调整贴图",
                    active=(cur_tool == "sticker"),
                )
            )
        annot_tools_host.controls = tool_pills

        cur_col = state["annot_color"]
        annot_colors_host.controls = [
            ft.Container(
                width=22,
                height=22,
                border_radius=11,
                bgcolor=c_hex,
                border=ft.Border.all(
                    2.5 if cur_col == c_hex else 1.0,
                    "#FFFFFF" if cur_col == c_hex else ft.Colors.with_opacity(0.35, "#FFFFFF"),
                ),
                ink=True,
                tooltip=f"标注颜色：{c_name}",
                on_click=lambda _, ch=c_hex: _select_annot_color(ch),
            )
            for c_hex, c_name in _ANNOT_COLORS
        ]

        cur_w = state["annot_width"]
        annot_widths_host.controls = [
            ft.Container(
                content=ft.Text(
                    w_lbl,
                    size=11,
                    color="#FFFFFF" if abs(cur_w - w_val) < 0.1 else "#C5CEDB",
                    weight=ft.FontWeight.W_600 if abs(cur_w - w_val) < 0.1 else ft.FontWeight.W_400,
                ),
                bgcolor=(
                    ft.Colors.with_opacity(0.30, ft.Colors.PRIMARY)
                    if abs(cur_w - w_val) < 0.1
                    else ft.Colors.with_opacity(0.08, "#FFFFFF")
                ),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
                border_radius=6,
                padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                ink=True,
                tooltip=f"线条粗细：{w_lbl}",
                on_click=lambda _, wv=w_val: _select_annot_width(wv),
            )
            for w_lbl, w_val in _ANNOT_WIDTHS
        ]

        has_undo = bool(undo_stack)
        has_redo = bool(redo_stack)
        has_any_ops = bool(annot_ops)
        annot_actions_host.controls = [
            _make_icon_pill_btn(
                ft.Icons.UNDO_ROUNDED,
                "撤销上一步 (Ctrl/Cmd+Z)",
                _undo_annot,
                opacity=1.0 if has_undo else 0.42,
            ),
            _make_icon_pill_btn(
                ft.Icons.REDO_ROUNDED,
                "重做 (Ctrl/Cmd+Y)",
                _redo_annot,
                opacity=1.0 if has_redo else 0.42,
            ),
            _make_icon_pill_btn(
                ft.Icons.DELETE_SWEEP_OUTLINED,
                "清空全部标注与贴图",
                _clear_annot,
                label="清空",
                opacity=1.0 if has_any_ops else 0.42,
            ),
            _make_icon_pill_btn(ft.Icons.SAVE_ALT_ROUNDED, "将合成后的高清图片另存到本地", _save_annotations_as, label="另存标注图"),
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.CHECK_ROUNDED, size=16, color="#FFFFFF"),
                        ft.Text(effective_apply_label, size=12, color="#FFFFFF", weight=ft.FontWeight.W_600),
                    ],
                    spacing=5,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor="#2563EB",
                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, "#93C5FD")),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=11, vertical=6),
                ink=True,
                tooltip=f"{effective_apply_label}（无损保留原图分辨率）",
                on_click=_apply_annotations,
            ),
            _make_icon_pill_btn(ft.Icons.CLOSE_ROUNDED, "取消并退出标注模式 (Esc)", lambda _: _set_edit_mode(False), label="退出"),
        ]

    annot_toolbar = ft.Container(
        content=ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        annot_tools_host,
                        ft.Container(width=1, height=20, bgcolor=ft.Colors.with_opacity(0.16, "#FFFFFF")),
                        annot_colors_host,
                        ft.Container(width=1, height=20, bgcolor=ft.Colors.with_opacity(0.16, "#FFFFFF")),
                        annot_widths_host,
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                annot_actions_host,
            ],
            spacing=10,
            run_spacing=6,
            wrap=True,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor="#1E2430",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
        visible=False,
        data={"add_sticker_pil": _add_sticker_pil, "paste_clipboard": _paste_sticker_from_clipboard},
    )

    annot_btn_txt = ft.Text("标注涂鸦", size=12, color="#D8DEE9", weight=ft.FontWeight.W_500)
    annot_btn_icon = ft.Icon(ft.Icons.DRAW_OUTLINED, size=16, color="#D8DEE9")
    annot_toggle_btn = ft.Container(
        content=ft.Row(
            [annot_btn_icon, annot_btn_txt],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=ft.Colors.with_opacity(0.10, "#FFFFFF"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=9, vertical=6),
        ink=True,
        tooltip="在图片上画圈、框选、画箭头、涂鸦或打马赛克",
        visible=enable_annotation and not bool(init_item.get("is_svg")),
        on_click=lambda _: _set_edit_mode(not state["edit_mode"]),
    )

    def _set_edit_mode(enabled: bool) -> None:
        item = items[state["idx"]]
        if enabled:
            if not enable_annotation or item.get("is_svg"):
                return
            raw_src = item["src"]
            base_im, needs_reencode = _load_pil_image_from_src(raw_src, rot_deg=state["rot_deg"])
            if base_im is None:
                return
            iw, ih = base_im.size
            avail_w = max(240, stage_w - 32)
            avail_h = max(180, stage_h - 68)
            scale = min(avail_w / float(max(1, iw)), avail_h / float(max(1, ih)))
            dw = max(64, int(round(iw * scale)))
            dh = max(64, int(round(ih * scale)))
            state["annot_base_im"] = base_im
            state["annot_disp_w"] = dw
            state["annot_disp_h"] = dh
            state["active_op"] = None
            state["selected_sticker_id"] = ""
            state["sticker_drag"] = None
            if state["annot_tool"] == "sticker":
                state["annot_tool"] = "circle"
            annot_gesture.mouse_cursor = ft.MouseCursor.PRECISE
            annot_ops.clear()
            undo_stack.clear()
            redo_stack.clear()
            sticker_widget_map.clear()
            annot_stickers_layer.controls = []

            for ctrl_sized in (
                annot_bg_img,
                annot_mosaic_canvas,
                annot_stickers_layer,
                annot_canvas,
                annot_hit_box,
                annot_gesture,
                annot_stack,
                annot_board,
            ):
                ctrl_sized.width = dw
                ctrl_sized.height = dh
            annot_stack.controls = [annot_bg_img, annot_mosaic_canvas, annot_stickers_layer, annot_canvas, annot_gesture]

            if needs_reencode:
                buf = io.BytesIO()
                base_im.save(buf, format="PNG", compress_level=1)
                annot_bg_img.src = buf.getvalue()
            else:
                annot_bg_img.src = raw_src

            state["edit_mode"] = True
            state["show_source"] = False
            canvas_frame.visible = False
            source_box.visible = False
            annot_toolbar.visible = True
            annot_stage.visible = True
            annot_stage.bgcolor = bg_color_map.get(state["bg_key"], "#12151C")
            annot_toggle_btn.bgcolor = ft.Colors.with_opacity(0.28, ft.Colors.PRIMARY)
            annot_btn_txt.value = "退出标注"
            annot_btn_txt.color = "#FFFFFF"
            annot_btn_icon.color = "#FFFFFF"
            bottom_hint_txt.value = edit_hint_str
            _refresh_annot_toolbar()
            _rebuild_annot_canvas()
        else:
            state["edit_mode"] = False
            state["active_op"] = None
            state["annot_base_im"] = None
            state["selected_sticker_id"] = ""
            state["sticker_drag"] = None
            annot_ops.clear()
            undo_stack.clear()
            redo_stack.clear()
            sticker_widget_map.clear()
            annot_stickers_layer.controls = []
            annot_mosaic_canvas.shapes = []
            annot_canvas.shapes = []
            annot_bg_img.src = ""
            annot_stack.controls = []
            annot_toolbar.visible = False
            annot_stage.visible = False
            canvas_frame.visible = not state["show_source"]
            source_box.visible = state["show_source"]
            annot_toggle_btn.bgcolor = ft.Colors.with_opacity(0.10, "#FFFFFF")
            annot_btn_txt.value = "标注涂鸦"
            annot_btn_txt.color = "#D8DEE9"
            annot_btn_icon.color = "#D8DEE9"
            bottom_hint_txt.value = default_hint_str
        _safe_update()

    def _run_zoom(factor: float) -> None:
        if state["edit_mode"]:
            return
        new_z = max(0.2, min(12.0, state["zoom"] * factor))
        actual_factor = new_z / state["zoom"] if state["zoom"] > 0 else factor
        state["zoom"] = new_z
        zoom_lbl.value = f"{int(round(new_z * 100))}%"
        if hasattr(page, "run_task"):
            try:
                page.run_task(viewer.zoom, actual_factor)
            except Exception:
                pass
        _safe_update()

    def _reset_view(_=None) -> None:
        if state["edit_mode"]:
            return
        state["zoom"] = 1.0
        state["rot_deg"] = 0
        zoom_lbl.value = "100%"
        preview_img.rotate = ft.Rotate(angle=0.0)
        if hasattr(page, "run_task"):
            try:
                page.run_task(viewer.reset, 160)
            except Exception:
                pass
        _safe_update()

    def _rotate_by(delta_deg: int) -> None:
        if state["edit_mode"]:
            return
        state["rot_deg"] = (state["rot_deg"] + delta_deg) % 360
        preview_img.rotate = ft.Rotate(angle=math.radians(state["rot_deg"]))
        _safe_update()

    def _cycle_bg(_=None) -> None:
        order = [k for k, _, _ in _BG_PRESETS]
        nxt = order[(order.index(state["bg_key"]) + 1) % len(order)]
        state["bg_key"] = nxt
        state["bg_user_set"] = True
        canvas_frame.bgcolor = bg_color_map[nxt]
        annot_stage.bgcolor = bg_color_map[nxt]
        bg_label = next(lbl for k, lbl, _ in _BG_PRESETS if k == nxt)
        bg_btn_txt.value = bg_label
        _safe_update()

    def _toggle_source(_=None) -> None:
        item = items[state["idx"]]
        if not item.get("svg_code"):
            return
        if state["edit_mode"]:
            _set_edit_mode(False)
        state["show_source"] = not state["show_source"]
        canvas_frame.visible = not state["show_source"]
        source_box.visible = state["show_source"]
        src_btn_txt.value = "返回视图" if state["show_source"] else "查看源码"
        _safe_update()

    bg_label_init = next(lbl for k, lbl, _ in _BG_PRESETS if k == state["bg_key"])
    bg_btn_txt = ft.Text(bg_label_init, size=12, color="#D8DEE9", weight=ft.FontWeight.W_500)
    bg_toggle_btn = ft.Container(
        content=ft.Row(
            [ft.Icon(ft.Icons.CONTRAST_ROUNDED, size=16, color="#D8DEE9"), bg_btn_txt],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=ft.Colors.with_opacity(0.10, "#FFFFFF"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=9, vertical=6),
        ink=True,
        tooltip="切换预览画布背景色（深色 / 纯白 / 中性灰）",
        on_click=_cycle_bg,
    )

    src_btn_txt = ft.Text("查看源码", size=12, color="#D8DEE9", weight=ft.FontWeight.W_500)
    src_toggle_btn = ft.Container(
        content=ft.Row(
            [ft.Icon(ft.Icons.CODE_ROUNDED, size=16, color="#D8DEE9"), src_btn_txt],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=ft.Colors.with_opacity(0.10, "#FFFFFF"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, "#FFFFFF")),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=9, vertical=6),
        ink=True,
        tooltip="切换 SVG 矢量画面与源码视图",
        visible=False,
        on_click=_toggle_source,
    )

    bottom_actions_host = ft.Row(controls=[], spacing=8, run_spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _rebuild_bottom_actions(item: dict[str, Any]) -> None:
        ctrls: list[ft.Control] = []
        if callable(actions_builder):
            try:
                ctrls = list(actions_builder(item) or [])
            except Exception:
                ctrls = []
        elif actions:
            ctrls = list(actions)
        if not ctrls:
            cur_path = item.get("path") or ""
            if cur_path and Path(cur_path).is_file():
                ctrls.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, p=cur_path: reveal_in_file_manager(p),
                    )
                )
        bottom_actions_host.controls = ctrls

    def _load_item(index: int, *, reset_transform: bool = True) -> None:
        if state["edit_mode"]:
            _set_edit_mode(False)
        state["idx"] = index % len(items)
        item = items[state["idx"]]
        raw_src = item["src"]
        if item.get("is_svg") and not raw_src and item.get("svg_code"):
            raw_src = item["svg_code"].encode("utf-8")
        preview_img.src = raw_src
        top_icon.icon = ft.Icons.POLYLINE_ROUNDED if item.get("is_svg") else ft.Icons.IMAGE_OUTLINED
        title_txt.value = item["title"]
        sub = item.get("subtitle") or (
            inspect_svg_meta(item["svg_code"]) if item.get("is_svg") and item.get("svg_code") else inspect_image_meta(raw_src)
        )
        meta_txt.value = sub
        if not state["bg_user_set"]:
            auto_bg = "light" if item.get("is_svg") else (bg_mode if bg_mode in ("dark", "light", "gray") else "dark")
            state["bg_key"] = auto_bg
            canvas_frame.bgcolor = bg_color_map[auto_bg]
            annot_stage.bgcolor = bg_color_map[auto_bg]
            bg_btn_txt.value = next(lbl for k, lbl, _ in _BG_PRESETS if k == auto_bg)
        if len(items) > 1:
            counter_txt.value = f"{state['idx'] + 1} / {len(items)}"
        has_svg_src = bool(item.get("svg_code"))
        src_toggle_btn.visible = has_svg_src
        annot_toggle_btn.visible = enable_annotation and not bool(item.get("is_svg"))
        state["show_source"] = False
        canvas_frame.visible = True
        source_box.visible = False
        src_btn_txt.value = "查看源码"
        if has_svg_src:
            source_text.value = item["svg_code"]
        _rebuild_bottom_actions(item)
        if reset_transform:
            state["zoom"] = 1.0
            state["rot_deg"] = 0
            zoom_lbl.value = "100%"
            preview_img.rotate = ft.Rotate(angle=0.0)
            if hasattr(page, "run_task"):
                try:
                    page.run_task(viewer.reset, 0)
                except Exception:
                    pass

    _load_item(state["idx"], reset_transform=False)

    def _step_gallery(delta: int) -> None:
        if len(items) <= 1 or state["edit_mode"]:
            return
        _load_item(state["idx"] + delta, reset_transform=True)
        _safe_update()

    nav_controls: list[ft.Control] = []
    if len(items) > 1:
        nav_controls = [
            _make_icon_pill_btn(ft.Icons.CHEVRON_LEFT_ROUNDED, "上一张 (←)", lambda _: _step_gallery(-1)),
            counter_txt,
            _make_icon_pill_btn(ft.Icons.CHEVRON_RIGHT_ROUNDED, "下一张 (→)", lambda _: _step_gallery(1)),
        ]

    top_bar = ft.Row(
        controls=[
            top_icon,
            ft.Column(
                [title_txt, meta_txt],
                spacing=1,
                tight=True,
                expand=True,
            ),
            *nav_controls,
            annot_toggle_btn,
            _make_icon_pill_btn(ft.Icons.ZOOM_OUT_ROUNDED, "缩小 (-)", lambda _: _run_zoom(1.0 / 1.35)),
            ft.Container(
                content=zoom_lbl,
                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.08, "#FFFFFF"),
                ink=True,
                tooltip="重置缩放与旋转 (0)",
                on_click=_reset_view,
            ),
            _make_icon_pill_btn(ft.Icons.ZOOM_IN_ROUNDED, "放大 (+)", lambda _: _run_zoom(1.35)),
            _make_icon_pill_btn(ft.Icons.ROTATE_RIGHT_ROUNDED, "顺时针旋转 90° (R)", lambda _: _rotate_by(90)),
            bg_toggle_btn,
            src_toggle_btn,
            _make_icon_pill_btn(ft.Icons.CLOSE_ROUNDED, "关闭预览 (Esc)", lambda _: close_media_preview(page)),
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    bottom_row = ft.Row(
        controls=[
            bottom_hint_txt,
            bottom_actions_host,
        ],
        spacing=8,
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    modal_card = ft.Container(
        content=ft.Column(
            controls=[
                top_bar,
                annot_toolbar,
                canvas_frame,
                annot_stage,
                source_box,
                bottom_row,
            ],
            spacing=10,
        ),
        bgcolor="#161A23",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.16, "#FFFFFF")),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        left=24,
        right=24,
        top=24,
        bottom=24,
        on_click=lambda _: None,  # 阻止点击内容区穿透到背景关闭
    )

    backdrop = ft.Container(
        bgcolor=ft.Colors.with_opacity(0.84, "#080A0F"),
        left=0,
        right=0,
        top=0,
        bottom=0,
        on_click=lambda _: close_media_preview(page),
    )

    overlay_root = ft.Stack(
        controls=[backdrop, modal_card],
        expand=True,
    )

    if start_in_edit_mode and enable_annotation and not items[state["idx"]].get("is_svg"):
        _set_edit_mode(True)

    def _on_key(e: Any) -> bool:
        k = str(getattr(e, "key", "") or "").strip().upper()
        ctrl_or_cmd = bool(getattr(e, "ctrl", False) or getattr(e, "meta", False))
        shift_down = bool(getattr(e, "shift", False))
        if state["edit_mode"]:
            if k in ("ESCAPE", "ESC"):
                _set_edit_mode(False)
                return True
            if ctrl_or_cmd and k == "V":
                _paste_sticker_from_clipboard()
                return True
            if ctrl_or_cmd and k == "Z":
                if shift_down:
                    _redo_annot()
                else:
                    _undo_annot()
                return True
            if ctrl_or_cmd and k == "Y":
                _redo_annot()
                return True
            if not ctrl_or_cmd and k in ("BACKSPACE", "DELETE") and state["annot_tool"] == "sticker":
                if _delete_selected_sticker():
                    return True
            if not ctrl_or_cmd and k in ("1", "2", "3", "4", "5"):
                _select_annot_tool(_ANNOT_TOOLS[int(k) - 1][0])
                return True
            if not ctrl_or_cmd and k == "6" and any(o.get("tool") == "sticker" for o in annot_ops):
                _select_annot_tool("sticker")
                return True
            return False

        if k in ("+", "=", "NUMPAD ADD"):
            _run_zoom(1.35)
            return True
        if k in ("-", "NUMPAD SUBTRACT"):
            _run_zoom(1.0 / 1.35)
            return True
        if k in ("0", "NUMPAD 0"):
            _reset_view()
            return True
        if k == "R":
            _rotate_by(90)
            return True
        if k in ("ARROW LEFT", "LEFT") and len(items) > 1:
            _step_gallery(-1)
            return True
        if k in ("ARROW RIGHT", "RIGHT") and len(items) > 1:
            _step_gallery(1)
            return True
        return False

    _mount_lightbox_overlay(page, overlay_root, on_key=_on_key)


def wrap_preview_trigger(
    media_control: ft.Control,
    on_click: Callable,
    *,
    badge_text: str = "查看大图",
    badge_icon: Any = ft.Icons.ZOOM_IN_ROUNDED,
    tooltip: str = "点击在软件内全屏预览",
    bgcolor: Any = None,
    border: Any = None,
    border_radius: int = 8,
    padding: Any = 6,
    alignment: Any = None,
) -> ft.Container:
    """将图片/视频缩略图包装为带右下角悬浮角标的可点击预览容器。"""
    badge = ft.Container(
        content=ft.Row(
            [
                ft.Icon(badge_icon, size=13, color="#FFFFFF"),
                ft.Text(badge_text, size=11, color="#FFFFFF", weight=ft.FontWeight.W_500),
            ],
            spacing=4,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=ft.Colors.with_opacity(0.68, "#0B0E14"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.24, "#FFFFFF")),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
        right=8,
        bottom=8,
    )
    return ft.Container(
        content=ft.Stack(
            controls=[
                media_control,
                badge,
            ],
        ),
        bgcolor=bgcolor if bgcolor is not None else ft.Colors.SURFACE_CONTAINER_LOWEST,
        border=border if border is not None else ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=border_radius,
        padding=padding,
        alignment=alignment,
        ink=True,
        tooltip=tooltip,
        on_click=on_click,
    )


def open_svg_preview(
    page: Any,
    svg_code: str,
    *,
    svg_path: str = "",
    title: str = "SVG 矢量预览",
    gallery: Optional[Sequence[Any]] = None,
    initial_index: int = 0,
    actions: Optional[list[ft.Control]] = None,
    actions_builder: Optional[Callable[[dict[str, Any]], list[ft.Control]]] = None,
) -> None:
    """打开软件内 SVG 矢量大图预览灯箱（默认白底画布，支持 12x 缩放、背景切换与源码切换）。"""
    preview_src: Any = svg_path if (svg_path and Path(svg_path).is_file()) else (svg_code or "").encode("utf-8")
    open_image_preview(
        page,
        preview_src,
        title=title,
        subtitle=inspect_svg_meta(svg_code),
        is_svg=True,
        svg_code=svg_code,
        bg_mode="light",
        gallery=gallery,
        initial_index=initial_index,
        actions=actions,
        actions_builder=actions_builder,
    )


def open_video_preview(
    page: Any,
    video_path: str | Path,
    *,
    title: str = "",
    on_open_external: Optional[Callable[[], None]] = None,
    actions: Optional[list[ft.Control]] = None,
) -> None:
    """打开软件内视频播放器灯箱（支持动态 WebP/GIF 原生播放与 MP4/MOV/MKV 实时解码播放、拖动进度、逐帧步进）。"""
    if page is None:
        return
    vid_p = Path(str(video_path))
    if not vid_p.is_file():
        return

    # 动态 WebP / GIF 直接走交互式灯箱原生播放（支持缩放与平移）
    if vid_p.suffix.lower() in _ANIMATED_EXTS:
        open_image_preview(
            page,
            str(vid_p),
            title=title or vid_p.name,
            actions=actions,
        )
        return

    import cv2

    cap = cv2.VideoCapture(str(vid_p))
    if not cap.isOpened():
        cap.release()
        if callable(on_open_external):
            on_open_external()
        return

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    if fps <= 0.1 or fps > 240.0:
        fps = 24.0
    total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    duration_s = total_frames / fps

    def _encode_frame(frame_bgr) -> bytes:
        h, w = frame_bgr.shape[:2]
        if max(w, h) > 1280:
            sc = 1280.0 / float(max(w, h))
            frame_bgr = cv2.resize(frame_bgr, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
        ok_enc, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        return buf.tobytes() if ok_enc else b""

    ok0, first_bgr = cap.read()
    first_bytes = _encode_frame(first_bgr) if ok0 and first_bgr is not None else b""

    cap_lock = threading.Lock()
    state: dict[str, Any] = {
        "playing": True,
        "ended": False,
        "closed": False,
        "released": False,
        "frame_idx": 0,
        "seeking": False,
        "pending_seek": None,
    }

    vid_stage_w, vid_stage_h = _resolve_stage_dimensions(page, has_transport_bar=True)
    frame_img = ft.Image(
        src=first_bytes,
        width=vid_stage_w,
        height=vid_stage_h,
        fit=ft.BoxFit.CONTAIN,
        gapless_playback=True,
    )
    time_lbl = ft.Text(f"00:00.0 / {_fmt_timecode(duration_s)}", size=12, color="#D8DEE9", font_family=MONO_FONT_FAMILY)
    play_icon = ft.Icon(ft.Icons.PAUSE_ROUNDED, size=18, color="#FFFFFF")
    play_lbl = ft.Text("暂停", size=12, color="#FFFFFF", weight=ft.FontWeight.W_500)

    def _safe_update(*ctrls: ft.Control) -> None:
        if state["closed"]:
            return
        try:
            if ctrls:
                page.update(*ctrls)
            else:
                page.update()
        except Exception:
            pass

    def _set_playing_ui(is_playing: bool) -> None:
        play_icon.icon = ft.Icons.PAUSE_ROUNDED if is_playing else ft.Icons.PLAY_ARROW_ROUNDED
        play_lbl.value = "暂停" if is_playing else "播放"

    def _read_and_show_frame(target_idx: int) -> None:
        idx = max(0, min(total_frames - 1, int(target_idx)))
        with cap_lock:
            if state["closed"] or state["released"]:
                return
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok_f, bgr = cap.read()
        if ok_f and bgr is not None:
            enc = _encode_frame(bgr)
            if enc:
                frame_img.src = enc
                state["frame_idx"] = idx
                slider.value = float(idx)
                time_lbl.value = f"{_fmt_timecode(idx / fps)} / {_fmt_timecode(duration_s)}"
                _safe_update(frame_img, slider, time_lbl)

    from components.inline_media_player import MEDIA_PLAYER_HUB, NativeAudioController

    aud_sync = NativeAudioController(vid_p, fallback_duration=duration_s)
    lb_slot_id = f"lb_vid_{id(vid_p)}"

    def _on_slider_change_start(_=None) -> None:
        state["seeking"] = True

    def _on_slider_change(e: Any) -> None:
        try:
            target = max(0, min(int(round(float(e.control.value or 0))), max(0, total_frames - 1)))
        except Exception:
            target = 0
        time_lbl.value = f"{_fmt_timecode(target / fps)} / {_fmt_timecode(duration_s)}"
        _safe_update(time_lbl)

    def _on_slider_change_end(e: Any) -> None:
        state["seeking"] = False
        try:
            target = int(round(float(e.control.value or 0)))
        except Exception:
            target = 0
        state["ended"] = False
        state["pending_seek"] = target
        aud_sync.seek(max(0.0, target / fps))
        if not state["playing"]:
            _read_and_show_frame(target)
            state["pending_seek"] = None

    def _toggle_play(_=None) -> None:
        state["playing"] = not state["playing"]
        if state["playing"]:
            MEDIA_PLAYER_HUB.activate(lb_slot_id)
            if state["ended"] or state["frame_idx"] >= total_frames - 1:
                state["ended"] = False
                state["frame_idx"] = 0
                state["pending_seek"] = 0
                slider.value = 0.0
                time_lbl.value = f"00:00.0 / {_fmt_timecode(duration_s)}"
                aud_sync.seek(0.0)
            aud_sync.play()
        else:
            aud_sync.pause()
        _set_playing_ui(state["playing"])
        _safe_update(play_btn, slider, time_lbl)

    def _step_frame(delta: int) -> None:
        state["playing"] = False
        state["ended"] = False
        aud_sync.pause()
        _set_playing_ui(False)
        next_idx = max(0, min(state["frame_idx"] + delta, max(0, total_frames - 1)))
        aud_sync.seek(next_idx / fps)
        _read_and_show_frame(next_idx)
        _safe_update(play_btn)

    slider = ft.Slider(
        min=0,
        max=max(1, total_frames - 1),
        value=0,
        expand=True,
        on_change_start=_on_slider_change_start,
        on_change=_on_slider_change,
        on_change_end=_on_slider_change_end,
    )

    play_btn = ft.Container(
        content=ft.Row([play_icon, play_lbl], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=ft.Colors.with_opacity(0.24, ft.Colors.PRIMARY),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.28, "#FFFFFF")),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        ink=True,
        tooltip="播放 / 暂停 (Space)",
        on_click=_toggle_play,
    )

    meta_parts = []
    if vid_w and vid_h:
        meta_parts.append(f"{vid_w}×{vid_h}")
    meta_parts.append(f"{fps:.1f} fps")
    meta_parts.append(_fmt_timecode(duration_s))
    meta_parts.append(_fmt_bytes(vid_p.stat().st_size))

    top_bar = ft.Row(
        controls=[
            ft.Icon(ft.Icons.MOVIE_CREATION_OUTLINED, size=18, color="#FFFFFF"),
            ft.Column(
                [
                    ft.Text(title or vid_p.name, size=14, weight=ft.FontWeight.W_600, color="#FFFFFF", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(" · ".join(meta_parts), size=11, color="#A8B3C5"),
                ],
                spacing=1,
                tight=True,
                expand=True,
            ),
            _make_icon_pill_btn(ft.Icons.CLOSE_ROUNDED, "关闭预览 (Esc)", lambda _: close_media_preview(page)),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    transport_bar = ft.Row(
        controls=[
            play_btn,
            _make_icon_pill_btn(ft.Icons.SKIP_PREVIOUS_ROUNDED, "上一帧 (←)", lambda _: _step_frame(-1)),
            _make_icon_pill_btn(ft.Icons.SKIP_NEXT_ROUNDED, "下一帧 (→)", lambda _: _step_frame(1)),
            slider,
            time_lbl,
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    bottom_actions: list[ft.Control] = []
    if callable(on_open_external):
        bottom_actions.append(
            ft.FilledTonalButton(
                "系统播放器打开（含声音）",
                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                on_click=lambda _: on_open_external(),
            )
        )
    if actions:
        bottom_actions.extend(actions)

    bottom_actions_row = ft.Row(
        controls=bottom_actions,
        spacing=8,
        run_spacing=6,
        wrap=True,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    bottom_bar = ft.Row(
        controls=[
            ft.Text(
                "Space 播放/暂停 · ←/→ 逐帧 · 拖动进度条跳转 · Esc 关闭",
                size=11,
                color="#9AA5B4",
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            ),
            bottom_actions_row,
        ],
        spacing=8,
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    video_stage = ft.Container(
        content=frame_img,
        alignment=ft.Alignment.CENTER,
        bgcolor="#0B0D12",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.14, "#FFFFFF")),
        border_radius=12,
        padding=ft.Padding.all(12),
        expand=True,
        on_click=_toggle_play,
    )

    modal_card = ft.Container(
        content=ft.Column(
            controls=[top_bar, video_stage, transport_bar, bottom_bar],
            spacing=10,
        ),
        bgcolor="#161A23",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.16, "#FFFFFF")),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        left=24,
        right=24,
        top=24,
        bottom=24,
        on_click=lambda _: None,
    )

    backdrop = ft.Container(
        bgcolor=ft.Colors.with_opacity(0.84, "#080A0F"),
        left=0,
        right=0,
        top=0,
        bottom=0,
        on_click=lambda _: close_media_preview(page),
    )

    overlay_root = ft.Stack(
        controls=[backdrop, modal_card],
        expand=True,
    )

    def _cleanup_video() -> None:
        state["closed"] = True
        state["playing"] = False
        aud_sync.close()
        MEDIA_PLAYER_HUB.unregister(lb_slot_id)
        with cap_lock:
            if not state["released"]:
                state["released"] = True
                try:
                    cap.release()
                except Exception:
                    pass

    MEDIA_PLAYER_HUB.register(
        lb_slot_id,
        lambda: (state.__setitem__("playing", False), aud_sync.pause(), _set_playing_ui(False), _safe_update(play_btn)),
        _cleanup_video,
    )

    def _on_key(e: Any) -> bool:
        k = str(getattr(e, "key", "") or "").strip().upper()
        if k in (" ", "SPACE"):
            _toggle_play()
            return True
        if k in ("ARROW LEFT", "LEFT"):
            _step_frame(-1)
            return True
        if k in ("ARROW RIGHT", "RIGHT"):
            _step_frame(1)
            return True
        return False

    _mount_lightbox_overlay(page, overlay_root, on_key=_on_key, extra_cleanup=_cleanup_video)

    def _read_next_locked(seek_to: Optional[int], step: int) -> tuple[bool, Any, int, bool]:
        with cap_lock:
            if state["closed"] or state["released"]:
                return False, None, state["frame_idx"], True
            if seek_to is not None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, seek_to)
                state["frame_idx"] = seek_to
            elif step > 1:
                for _ in range(step - 1):
                    cap.grab()
            ok_f, bgr = cap.read()
            if not ok_f or bgr is None:
                return False, None, max(0, total_frames - 1), False
            cur_pos = max(0, int(cap.get(cv2.CAP_PROP_POS_FRAMES) or (state["frame_idx"] + 1)) - 1)
            return True, bgr, cur_pos, False

    async def _playback_loop() -> None:
        target_display_fps = min(fps, 30.0)
        frame_step = max(1, int(round(fps / target_display_fps)))
        interval = frame_step / fps
        MEDIA_PLAYER_HUB.activate(lb_slot_id)
        aud_sync.play()
        while not state["closed"]:
            if not state["playing"] or state["seeking"]:
                await asyncio.sleep(0.05)
                continue
            t0 = time.perf_counter()
            seek_to = state["pending_seek"]
            if seek_to is not None:
                state["pending_seek"] = None
            ok_f, bgr, cur_pos, stopped = await asyncio.to_thread(_read_next_locked, seek_to, frame_step)
            if stopped or state["closed"]:
                break
            if not ok_f or bgr is None:
                # 播放至尾帧自动停止（不无限循环），点击播放按钮可从头重播
                state["playing"] = False
                state["ended"] = True
                state["frame_idx"] = max(0, total_frames - 1)
                aud_sync.close()
                _set_playing_ui(False)
                if not state["seeking"]:
                    slider.value = float(max(1, total_frames - 1))
                time_lbl.value = f"{_fmt_timecode(duration_s)} / {_fmt_timecode(duration_s)}"
                _safe_update(play_btn, slider, time_lbl)
                continue
            enc = await asyncio.to_thread(_encode_frame, bgr)
            if state["closed"]:
                break
            if enc:
                frame_img.src = enc
                state["frame_idx"] = cur_pos
                if not state["seeking"]:
                    slider.value = float(min(cur_pos, max(1, total_frames - 1)))
                time_lbl.value = f"{_fmt_timecode(cur_pos / fps)} / {_fmt_timecode(duration_s)}"
                _safe_update(frame_img, slider, time_lbl)
            dt = time.perf_counter() - t0
            await asyncio.sleep(max(0.008, interval - dt))

    if hasattr(page, "run_task"):
        try:
            page.run_task(_playback_loop)
        except Exception:
            pass


def open_media_preview(page: Any, path: str | Path, **kwargs: Any) -> None:
    """按文件扩展名自动分发至软件内 SVG / 图片 / 视频预览灯箱。"""
    p = Path(str(path))
    ext = p.suffix.lower()
    if ext == ".svg":
        code = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        open_svg_preview(page, code, svg_path=str(p), title=kwargs.pop("title", "") or p.name, **kwargs)
    elif ext in _VIDEO_EXTS:
        open_video_preview(page, p, **kwargs)
    else:
        open_image_preview(page, str(p), **kwargs)
