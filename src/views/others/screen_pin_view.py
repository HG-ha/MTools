# -*- coding: utf-8 -*-
"""屏幕贴图与轻量标注视图模块。

支持框选屏幕区域 / 从剪贴板 / 从本地图片置顶悬浮贴屏，
并内置矩形框、箭头、椭圆、马赛克与文字标注编辑器及 OCR / 翻译 / 美化一键流转。
"""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from PIL import Image

from components.workspace_ui import (
    ResizableSplitRow,
    pinned_action_bar,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from utils import logger
from utils.file_utils import get_directory_path, pick_files, reveal_in_file_manager
from utils.tool_handoff import build_result_handoff_bar, send_to_tool


class ScreenPinView(ft.Container):
    """屏幕贴图与轻量标注工作台。"""

    SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        from services.screen_overlay_service import AnnotationItem, ScreenPinManager

        self._ann_cls = AnnotationItem
        self.pin_manager = ScreenPinManager(config_service)
        self._current_image: Optional[Image.Image] = None
        self._current_path: Optional[Path] = None
        self._annotations: list = []
        self._preview_rendered_path: Optional[Path] = None
        self._preview_box_size: tuple[float, float] = (0.0, 0.0)
        self._drag_start_px: Optional[tuple[float, float]] = None
        self._drag_last_px: Optional[tuple[float, float]] = None

        self._build_ui()
        self._refresh_history()

    def _build_ui(self) -> None:
        header = tool_header(
            "屏幕贴图与标注",
            "截图置顶悬浮贴屏、滚轮缩放改透明度，支持框线/箭头/马赛克/文字标注与 OCR/翻译流转",
            self._on_back_click,
        )

        # 工具栏
        top_bar = ft.Row(
            controls=[
                ft.Row(
                    [
                        ft.FilledButton("框选屏幕贴图", icon=ft.Icons.SCREENSHOT_MONITOR, on_click=self._on_capture_screen),
                        ft.Button("从剪贴板贴图", icon=ft.Icons.CONTENT_PASTE_ROUNDED, on_click=self._on_paste_clipboard),
                        ft.Button("选择图片", icon=ft.Icons.IMAGE_OUTLINED, on_click=self._on_pick_image),
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=6,
                ),
                ft.Row(
                    [
                        ft.FilledButton("置顶悬浮显示", icon=ft.Icons.PUSH_PIN_ROUNDED, on_click=self._on_pin_floating),
                        ft.Button("保存标注图", icon=ft.Icons.SAVE_ALT_ROUNDED, on_click=self._on_save_annotated),
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=6,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            wrap=True,
            spacing=8,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 左侧预览与历史
        self.preview_img = ft.Image(
            src="",
            fit=ft.BoxFit.CONTAIN,
            visible=False,
            expand=True,
        )
        self.preview_placeholder = ft.Column(
            [
                ft.Icon(ft.Icons.PUSH_PIN_OUTLINED, size=48, color=ft.Colors.OUTLINE),
                ft.Text("点击「框选屏幕贴图」、从剪贴板粘贴或拖入图片开始", size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text("悬浮贴图支持拖拽移动、滚轮缩放、Esc / 双击关闭，右键直达 OCR / 翻译 / 美化", size=11, color=ft.Colors.OUTLINE),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
            expand=True,
        )
        self.preview_gesture = ft.GestureDetector(
            content=ft.Stack([self.preview_placeholder, self.preview_img], expand=True),
            mouse_cursor=ft.MouseCursor.PRECISE,
            on_pan_start=self._on_canvas_pan_start,
            on_pan_update=self._on_canvas_pan_update,
            on_pan_end=self._on_canvas_pan_end,
            on_tap_up=self._on_canvas_tap_up,
            expand=True,
        )
        self.preview_box = ft.Container(
            content=self.preview_gesture,
            expand=True,
            border_radius=10,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            alignment=ft.Alignment.CENTER,
            padding=8,
            on_size_change=self._on_preview_resize,
        )

        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.handoff_bar = build_result_handoff_bar(
            self._page,
            source_tool_id="others.screen_pin",
            get_files=lambda: [self._preview_rendered_path] if self._preview_rendered_path and self._preview_rendered_path.is_file() else ([self._current_path] if self._current_path and self._current_path.is_file() else []),
        )

        left_pane = workspace_panel(
            ft.Column(
                [
                    self.preview_box,
                    self.handoff_bar,
                    self.status_text,
                ],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

        # 右侧：标注参数 + 历史贴图
        self.ann_kind = workspace_dropdown(
            label="标注类型",
            value="rect",
            options=[
                ft.dropdown.Option(key="rect", text="矩形框"),
                ft.dropdown.Option(key="ellipse", text="椭圆圈选"),
                ft.dropdown.Option(key="arrow", text="指向箭头"),
                ft.dropdown.Option(key="mosaic", text="马赛克遮挡"),
                ft.dropdown.Option(key="text", text="文字批注"),
            ],
            dense=True,
        )
        self.ann_color = workspace_dropdown(
            label="标注颜色",
            value="#EF4444",
            options=[
                ft.dropdown.Option(key="#EF4444", text="警示红"),
                ft.dropdown.Option(key="#F59E0B", text="琥珀黄"),
                ft.dropdown.Option(key="#10B981", text="翡翠绿"),
                ft.dropdown.Option(key="#3B82F6", text="天青蓝"),
                ft.dropdown.Option(key="#FFFFFF", text="纯白"),
            ],
            dense=True,
        )
        self.ann_x1 = workspace_text_field(label="起点 X (%)", value="20", dense=True, expand=True)
        self.ann_y1 = workspace_text_field(label="起点 Y (%)", value="20", dense=True, expand=True)
        self.ann_x2 = workspace_text_field(label="终点 X (%)", value="60", dense=True, expand=True)
        self.ann_y2 = workspace_text_field(label="终点 Y (%)", value="55", dense=True, expand=True)
        self.ann_width = workspace_text_field(label="线宽 / 块大小", value="4", dense=True)
        self.ann_text = workspace_text_field(label="批注文字（文字模式）", hint_text="输入要添加的文字...", dense=True)
        self.ann_count_pill = status_pill("0 条标注", tone="neutral")

        self.history_list = ft.Column(spacing=6)

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("轻量标注", size=13, weight=ft.FontWeight.W_600, expand=True),
                            self.ann_count_pill,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.ann_kind,
                    self.ann_color,
                    ft.Row([self.ann_x1, self.ann_y1], spacing=6),
                    ft.Row([self.ann_x2, self.ann_y2], spacing=6),
                    self.ann_width,
                    self.ann_text,
                    ft.Row(
                        [
                            ft.Button("添加标注", icon=ft.Icons.ADD_ROUNDED, on_click=self._on_add_annotation, expand=True),
                            ft.TextButton("撤销", icon=ft.Icons.UNDO_ROUNDED, on_click=self._on_undo_annotation),
                            ft.TextButton("清空", icon=ft.Icons.DELETE_SWEEP_OUTLINED, on_click=self._on_clear_annotations),
                        ],
                        spacing=4,
                    ),
                    ft.Divider(height=1),
                    ft.Row(
                        [
                            ft.Text("最近贴图历史", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(icon=ft.Icons.REFRESH, icon_size=16, tooltip="刷新历史", on_click=lambda e: self._refresh_history()),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.history_list,
                ],
                spacing=8,
                expand=True,
                scroll=ft.ScrollMode.AUTO,
            ),
            width=330,
        )

        self.content = ft.Column(
            [
                header,
                top_bar,
                ResizableSplitRow(left=left_pane, right=right_pane, page=self._page, initial_ratio=0.66, min_ratio=0.38, max_ratio=0.80, expand=True),
            ],
            spacing=10,
            expand=True,
        )

    def _safe_update(self) -> None:
        if self._page:
            try:
                self._page.update()
            except Exception:
                pass

    def _set_status(self, msg: str) -> None:
        self.status_text.value = msg
        self._safe_update()

    def _load_pil_image(self, img: Image.Image, source_path: Optional[Path] = None, save_history: bool = True) -> None:
        self._current_image = img.convert("RGBA")
        self._annotations = []
        if save_history:
            try:
                meta = self.pin_manager.create_pin_from_image(self._current_image)
                self._current_path = Path(meta.get("image_path") or meta.get("path") or "")
            except Exception as exc:
                logger.warning(f"保存贴图历史失败: {exc}")
                self._current_path = source_path
        else:
            self._current_path = source_path
        self._render_preview()
        self._refresh_history()

    def _render_preview(self) -> None:
        if self._current_image is None:
            self.preview_img.visible = False
            self.preview_placeholder.visible = True
            self.ann_count_pill.content.value = "0 条标注"
            self._safe_update()
            return
        from services.screen_overlay_service import render_annotations

        rendered = render_annotations(self._current_image, self._annotations)
        preview_dir = self.config_service.get_temp_dir() / "screen_pin_preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        prev_p = getattr(self, "_preview_rendered_path", None)
        import uuid as _uuid
        out_p = preview_dir / f"pin_preview_{_uuid.uuid4().hex[:8]}.png"
        rendered.save(out_p, format="PNG")
        if prev_p is not None and Path(prev_p).parent == preview_dir and Path(prev_p) != out_p:
            try:
                Path(prev_p).unlink(missing_ok=True)
            except OSError:
                pass
        self._preview_rendered_path = out_p
        self.preview_img.src = str(out_p)
        self.preview_img.visible = True
        self.preview_placeholder.visible = False
        self.ann_count_pill.content.value = f"{len(self._annotations)} 条标注"
        self.status_text.value = f"尺寸: {rendered.width} × {rendered.height} px · 标注 {len(self._annotations)} 处"
        self._safe_update()

    async def _on_capture_screen(self, e=None) -> None:
        self._set_status("请在屏幕上框选要贴图的区域...")
        from services.screen_overlay_service import capture_screen_region_to_pil

        try:
            img = await asyncio.to_thread(capture_screen_region_to_pil)
            if img is None:
                self._set_status("已取消框选")
                return
            self._load_pil_image(img, save_history=True)
        except Exception as exc:
            self._set_status(f"屏幕截图失败: {exc}")

    async def _on_paste_clipboard(self, e=None) -> None:
        try:
            from PIL import ImageGrab
            grab = await asyncio.to_thread(ImageGrab.grabclipboard)
            if isinstance(grab, Image.Image):
                self._load_pil_image(grab, save_history=True)
            elif isinstance(grab, list) and grab and Path(str(grab[0])).is_file():
                p = Path(str(grab[0]))
                with Image.open(p) as im:
                    self._load_pil_image(im.copy(), source_path=p, save_history=True)
            else:
                self._set_status("剪贴板中未检测到图片")
        except Exception as exc:
            self._set_status(f"读取剪贴板图片失败: {exc}")

    async def _on_pick_image(self, e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择要贴图的图片",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp", "tiff", "tif"],
            allow_multiple=False,
        )
        if files:
            self.add_files([Path(f.path) if hasattr(f, "path") else Path(f) for f in files])

    def add_files(self, files: list) -> None:
        if not files:
            return
        p = Path(files[0])
        if not p.is_file() or p.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
            self._set_status("不支持的图片格式")
            return
        try:
            with Image.open(p) as im:
                self._load_pil_image(im.copy(), source_path=p, save_history=True)
        except Exception as exc:
            self._set_status(f"打开图片失败: {exc}")

    def _on_preview_resize(self, e) -> None:
        w = float(getattr(e, "width", 0.0) or 0.0)
        h = float(getattr(e, "height", 0.0) or 0.0)
        if w > 0 and h > 0:
            self._preview_box_size = (w, h)

    def _map_canvas_pos_to_image(self, lx: float, ly: float) -> Optional[tuple[float, float]]:
        if self._current_image is None:
            return None
        iw, ih = self._current_image.size
        bw, bh = self._preview_box_size
        # 减去 preview_box 左右/上下 padding=8
        cw = max(1.0, bw - 16.0) if bw > 20 else 640.0
        ch = max(1.0, bh - 16.0) if bh > 20 else 440.0
        scale = min(cw / max(1, iw), ch / max(1, ih))
        rw, rh = iw * scale, ih * scale
        ox, oy = (cw - rw) / 2.0, (ch - rh) / 2.0
        ix = max(0.0, min(float(iw), (lx - ox) / max(1e-6, scale)))
        iy = max(0.0, min(float(ih), (ly - oy) / max(1e-6, scale)))
        return (ix, iy)

    def _sync_ann_inputs(self, p1: tuple[float, float], p2: tuple[float, float]) -> None:
        if self._current_image is None:
            return
        iw, ih = self._current_image.size
        self.ann_x1.value = f"{p1[0] / max(1, iw) * 100.0:.1f}"
        self.ann_y1.value = f"{p1[1] / max(1, ih) * 100.0:.1f}"
        self.ann_x2.value = f"{p2[0] / max(1, iw) * 100.0:.1f}"
        self.ann_y2.value = f"{p2[1] / max(1, ih) * 100.0:.1f}"

    def _on_canvas_pan_start(self, e) -> None:
        if self._current_image is None:
            return
        pt = self._map_canvas_pos_to_image(float(e.local_position.x), float(e.local_position.y))
        self._drag_start_px = pt
        self._drag_last_px = pt

    def _on_canvas_pan_update(self, e) -> None:
        if self._current_image is None or self._drag_start_px is None:
            return
        self._drag_last_px = self._map_canvas_pos_to_image(float(e.local_position.x), float(e.local_position.y))

    def _on_canvas_pan_end(self, e) -> None:
        if self._current_image is None or self._drag_start_px is None:
            self._drag_start_px = None
            self._drag_last_px = None
            return
        end_pt = self._drag_last_px or self._drag_start_px
        p1, p2 = self._drag_start_px, end_pt
        self._drag_start_px = None
        self._drag_last_px = None
        if abs(p2[0] - p1[0]) < 3 and abs(p2[1] - p1[1]) < 3:
            return
        try:
            lw = max(1, int(float(self.ann_width.value or 4)))
        except ValueError:
            lw = 4
        kind = self.ann_kind.value or "rect"
        if kind == "text":
            kind = "rect"
        self._sync_ann_inputs(p1, p2)
        self._annotations.append(
            self._ann_cls(
                kind=kind,
                p1=p1,
                p2=p2,
                color=self.ann_color.value or "#EF4444",
                width=lw,
                text=str(self.ann_text.value or ""),
            )
        )
        self._render_preview()

    def _on_canvas_tap_up(self, e) -> None:
        if self._current_image is None or (self.ann_kind.value or "rect") != "text":
            return
        txt = str(self.ann_text.value or "").strip()
        if not txt:
            self._set_status("请先在右侧填写批注文字，再点击图片落位")
            return
        pt = self._map_canvas_pos_to_image(float(e.local_position.x), float(e.local_position.y))
        if pt is None:
            return
        self._sync_ann_inputs(pt, pt)
        try:
            lw = max(1, int(float(self.ann_width.value or 4)))
        except ValueError:
            lw = 4
        self._annotations.append(
            self._ann_cls(
                kind="text",
                p1=pt,
                p2=pt,
                color=self.ann_color.value or "#EF4444",
                width=lw,
                text=txt,
            )
        )
        self._render_preview()

    def _on_add_annotation(self, e=None) -> None:
        if self._current_image is None:
            self._set_status("请先截图或选择一张图片")
            return
        w, h = self._current_image.size
        try:
            x1 = max(0.0, min(100.0, float(self.ann_x1.value or 20))) / 100.0 * w
            y1 = max(0.0, min(100.0, float(self.ann_y1.value or 20))) / 100.0 * h
            x2 = max(0.0, min(100.0, float(self.ann_x2.value or 60))) / 100.0 * w
            y2 = max(0.0, min(100.0, float(self.ann_y2.value or 55))) / 100.0 * h
            lw = max(1, int(float(self.ann_width.value or 4)))
        except ValueError:
            self._set_status("坐标或线宽需为数字")
            return
        item = self._ann_cls(
            kind=self.ann_kind.value or "rect",
            p1=(x1, y1),
            p2=(x2, y2),
            color=self.ann_color.value or "#EF4444",
            width=lw,
            text=str(self.ann_text.value or ""),
        )
        self._annotations.append(item)
        self._render_preview()

    def _on_undo_annotation(self, e=None) -> None:
        if self._annotations:
            self._annotations.pop()
            self._render_preview()

    def _on_clear_annotations(self, e=None) -> None:
        if self._annotations:
            self._annotations.clear()
            self._render_preview()

    def _on_pin_floating(self, e=None) -> None:
        if self._current_image is None:
            self._set_status("请先截图或选择一张图片")
            return
        from services.screen_overlay_service import render_annotations, show_floating_pin_window

        rendered = render_annotations(self._current_image, self._annotations)
        target_file = self._preview_rendered_path or self._current_path

        def _handoff(tid: str) -> None:
            if target_file and target_file.is_file():
                send_to_tool(self._page, tid, files=[target_file])

        try:
            show_floating_pin_window(
                rendered,
                title="MTools 贴图",
                on_ocr=lambda: _handoff("image.ocr"),
                on_translate=lambda: _handoff("others.translate"),
                on_beautify=lambda: _handoff("image.screenshot_beautify"),
            )
            self._set_status("已置顶悬浮贴图（拖拽移动 · 滚轮缩放 · Esc 关闭）")
        except Exception as exc:
            self._set_status(f"拉起悬浮贴图失败: {exc}")

    async def _on_save_annotated(self, e=None) -> None:
        if self._current_image is None:
            self._set_status("没有可保存的图像")
            return
        out_dir = await get_directory_path(self._page, dialog_title="选择保存目录")
        target_dir = Path(out_dir) if out_dir else (self.config_service.get_output_dir() / "screen_pins")
        target_dir.mkdir(parents=True, exist_ok=True)
        from services.screen_overlay_service import render_annotations
        from utils.file_utils import get_unique_path
        import time

        out_path = get_unique_path(target_dir / f"pin_annotated_{int(time.time())}.png")
        render_annotations(self._current_image, self._annotations).save(out_path, format="PNG")
        self._preview_rendered_path = out_path
        self._set_status(f"已保存到 {out_path}")
        reveal_in_file_manager(out_path)

    def _refresh_history(self) -> None:
        try:
            items = self.pin_manager.list_pins()
        except Exception:
            items = []
        rows: list[ft.Control] = []
        for meta in items[:20]:
            pid = meta.get("pin_id") or meta.get("id") or ""
            fpath = Path(meta.get("image_path") or meta.get("path") or "")
            if not fpath.is_file():
                continue
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Image(src=str(fpath), width=44, height=32, fit=ft.BoxFit.COVER, border_radius=6),
                            ft.Column(
                                [
                                    ft.Text(fpath.name, size=11, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(f"{meta.get('width', '?')}×{meta.get('height', '?')}", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=15,
                                tooltip="删除",
                                on_click=lambda e, target_id=pid: self._delete_pin(target_id),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=6, vertical=4),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                    ink=True,
                    on_click=lambda e, p=fpath: self._open_history_pin(p),
                )
            )
        if not rows:
            rows.append(ft.Text("暂无历史贴图", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT))
        self.history_list.controls = rows
        self._safe_update()

    def _open_history_pin(self, path: Path) -> None:
        try:
            with Image.open(path) as im:
                self._load_pil_image(im.copy(), source_path=path, save_history=False)
        except Exception as exc:
            self._set_status(f"加载失败: {exc}")

    def _delete_pin(self, pin_id: str) -> None:
        if not pin_id:
            return
        try:
            self.pin_manager.delete_pin(pin_id)
        except Exception:
            pass
        self._refresh_history()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        prev_p = getattr(self, "_preview_rendered_path", None)
        if prev_p is not None:
            try:
                p = Path(prev_p)
                if "screen_pin_preview" in p.parts:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
            self._preview_rendered_path = None
        self._current_image = None
        self._annotations.clear()
        self.on_back = None
        self.content = None
