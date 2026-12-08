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
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional, Sequence

import flet as ft
from PIL import Image

from constants.fonts import MONO_FONT_FAMILY
from utils.file_utils import reveal_in_file_manager


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".tif", ".tiff"}
_ANIMATED_EXTS = {".webp", ".gif"}
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".wmv"}

_BG_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("dark", "深色画布", "#12151C"),
    ("light", "纯白画布", "#FFFFFF"),
    ("gray", "中性灰底", "#7F7F7F"),
)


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
        key_up = str(getattr(e, "key", "") or "").strip().upper()
        if key_up in ("ESCAPE", "ESC"):
            close_media_preview(page)
            return
        if on_key is not None:
            try:
                if on_key(e):
                    return
            except Exception:
                pass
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
        ink=True,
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
) -> None:
    """打开软件内全屏图片 / SVG 交互式预览灯箱（缩放、平移、旋转、背景切换、多图翻页、源码查看）。"""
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
    }

    top_icon = ft.Icon(
        ft.Icons.POLYLINE_ROUNDED if init_item.get("is_svg") else ft.Icons.IMAGE_OUTLINED,
        size=18,
        color="#FFFFFF",
    )
    title_txt = ft.Text("", size=14, weight=ft.FontWeight.W_600, color="#FFFFFF", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    meta_txt = ft.Text("", size=11, color="#A8B3C5", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    counter_txt = ft.Text("", size=12, color="#D8DEE9", visible=len(items) > 1)
    zoom_lbl = ft.Text("100%", size=12, color="#FFFFFF", weight=ft.FontWeight.W_500)

    preview_img = ft.Image(
        src="",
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
            padding=ft.Padding.all(20),
        ),
        min_scale=0.2,
        max_scale=12.0,
        pan_enabled=True,
        scale_enabled=True,
        trackpad_scroll_causes_scale=True,
        boundary_margin=ft.Margin.all(280),
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
        left=0,
        right=0,
        top=0,
        bottom=0,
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
        border_radius=10,
        left=0,
        right=0,
        top=0,
        bottom=0,
        visible=False,
    )

    bg_color_map = {k: col for k, _, col in _BG_PRESETS}
    canvas_frame = ft.Container(
        content=ft.Stack(
            controls=[
                viewer,
                source_box,
            ],
            expand=True,
        ),
        bgcolor=bg_color_map.get(state["bg_key"], "#12151C"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.14, "#FFFFFF")),
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        expand=True,
    )

    def _safe_update() -> None:
        try:
            page.update()
        except Exception:
            pass

    def _run_zoom(factor: float) -> None:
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
        state["rot_deg"] = (state["rot_deg"] + delta_deg) % 360
        preview_img.rotate = ft.Rotate(angle=math.radians(state["rot_deg"]))
        _safe_update()

    def _cycle_bg(_=None) -> None:
        order = [k for k, _, _ in _BG_PRESETS]
        nxt = order[(order.index(state["bg_key"]) + 1) % len(order)]
        state["bg_key"] = nxt
        state["bg_user_set"] = True
        canvas_frame.bgcolor = bg_color_map[nxt]
        bg_label = next(lbl for k, lbl, _ in _BG_PRESETS if k == nxt)
        bg_btn_txt.value = bg_label
        _safe_update()

    def _toggle_source(_=None) -> None:
        item = items[state["idx"]]
        if not item.get("svg_code"):
            return
        state["show_source"] = not state["show_source"]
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
        state["idx"] = index % len(items)
        item = items[state["idx"]]
        raw_src = item["src"]
        if item.get("is_svg") and not raw_src and item.get("svg_code"):
            raw_src = item["svg_code"].encode("utf-8")
        preview_img.src = raw_src
        top_icon.name = ft.Icons.POLYLINE_ROUNDED if item.get("is_svg") else ft.Icons.IMAGE_OUTLINED
        title_txt.value = item["title"]
        sub = item.get("subtitle") or (
            inspect_svg_meta(item["svg_code"]) if item.get("is_svg") and item.get("svg_code") else inspect_image_meta(raw_src)
        )
        meta_txt.value = sub
        if not state["bg_user_set"]:
            auto_bg = "light" if item.get("is_svg") else (bg_mode if bg_mode in ("dark", "light", "gray") else "dark")
            state["bg_key"] = auto_bg
            canvas_frame.bgcolor = bg_color_map[auto_bg]
            bg_btn_txt.value = next(lbl for k, lbl, _ in _BG_PRESETS if k == auto_bg)
        if len(items) > 1:
            counter_txt.value = f"{state['idx'] + 1} / {len(items)}"
        has_svg_src = bool(item.get("svg_code"))
        src_toggle_btn.visible = has_svg_src
        state["show_source"] = False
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
        if len(items) <= 1:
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
            ft.Text(
                "滚轮/双指缩放 · 拖拽平移 · 快捷键 +/-/0/R · Esc 关闭",
                size=11,
                color="#9AA5B4",
            ),
            ft.Container(expand=True),
            bottom_actions_host,
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        wrap=True,
    )

    modal_card = ft.Container(
        content=ft.Column(
            controls=[
                top_bar,
                canvas_frame,
                bottom_row,
            ],
            spacing=10,
            expand=True,
        ),
        bgcolor="#161A23",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.16, "#FFFFFF")),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        expand=True,
        on_click=lambda _: None,  # 阻止点击内容区穿透到背景关闭
    )

    backdrop = ft.Container(
        content=modal_card,
        bgcolor=ft.Colors.with_opacity(0.84, "#080A0F"),
        padding=ft.Padding.all(24),
        left=0,
        right=0,
        top=0,
        bottom=0,
        on_click=lambda _: close_media_preview(page),
    )

    def _on_key(e: Any) -> bool:
        k = str(getattr(e, "key", "") or "").strip().upper()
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

    _mount_lightbox_overlay(page, backdrop, on_key=_on_key)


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
        "closed": False,
        "released": False,
        "frame_idx": 0,
        "seeking": False,
        "pending_seek": None,
    }

    frame_img = ft.Image(
        src=first_bytes,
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
        play_icon.name = ft.Icons.PAUSE_ROUNDED if is_playing else ft.Icons.PLAY_ARROW_ROUNDED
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

    def _on_slider_change_start(_=None) -> None:
        state["seeking"] = True

    def _on_slider_change_end(e: Any) -> None:
        state["seeking"] = False
        try:
            target = int(round(float(e.control.value or 0)))
        except Exception:
            target = 0
        state["pending_seek"] = target
        if not state["playing"]:
            _read_and_show_frame(target)
            state["pending_seek"] = None

    def _toggle_play(_=None) -> None:
        state["playing"] = not state["playing"]
        if state["playing"] and state["frame_idx"] >= total_frames - 1:
            state["pending_seek"] = 0
        _set_playing_ui(state["playing"])
        _safe_update(play_btn)

    def _step_frame(delta: int) -> None:
        state["playing"] = False
        _set_playing_ui(False)
        _read_and_show_frame(state["frame_idx"] + delta)
        _safe_update(play_btn)

    slider = ft.Slider(
        min=0,
        max=max(1, total_frames - 1),
        value=0,
        expand=True,
        on_change_start=_on_slider_change_start,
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

    bottom_bar = ft.Row(
        controls=[
            ft.Text("Space 播放/暂停 · ←/→ 逐帧 · Esc 关闭（软件内画面预览静音播放）", size=11, color="#9AA5B4"),
            ft.Container(expand=True),
            *bottom_actions,
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        wrap=True,
    )

    video_stage = ft.Container(
        content=frame_img,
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
            expand=True,
        ),
        bgcolor="#161A23",
        border=ft.Border.all(1, ft.Colors.with_opacity(0.16, "#FFFFFF")),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        expand=True,
        on_click=lambda _: None,
    )

    backdrop = ft.Container(
        content=modal_card,
        bgcolor=ft.Colors.with_opacity(0.84, "#080A0F"),
        padding=ft.Padding.all(24),
        left=0,
        right=0,
        top=0,
        bottom=0,
        on_click=lambda _: close_media_preview(page),
    )

    def _cleanup_video() -> None:
        state["closed"] = True
        state["playing"] = False
        with cap_lock:
            if not state["released"]:
                state["released"] = True
                try:
                    cap.release()
                except Exception:
                    pass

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

    _mount_lightbox_overlay(page, backdrop, on_key=_on_key, extra_cleanup=_cleanup_video)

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
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                state["frame_idx"] = 0
                return False, None, 0, False
            cur_pos = max(0, int(cap.get(cv2.CAP_PROP_POS_FRAMES) or (state["frame_idx"] + 1)) - 1)
            return True, bgr, cur_pos, False

    async def _playback_loop() -> None:
        target_display_fps = min(fps, 30.0)
        frame_step = max(1, int(round(fps / target_display_fps)))
        interval = frame_step / fps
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
                await asyncio.sleep(0.05)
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
