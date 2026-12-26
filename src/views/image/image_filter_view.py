# -*- coding: utf-8 -*-
"""图片滤镜与光影调色视图（支持拖入即看、松开滑块内存实时预览、一键重置参数与访达定位）。"""

from __future__ import annotations

import asyncio
import base64
import tempfile
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    WorkspacePreviewPanel,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import get_unique_path, pick_files, reveal_in_file_manager


class ImageFilterView(ft.Container):
    """内置胶片/素描/像素画/赛博朋克滤镜与亮度/对比度/饱和度/暗角实时调色工作台。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.image_service = image_service
        self.on_back = on_back
        self._last_saved_path: Optional[Path] = None
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("滤镜调色", "", self._on_back_click)
        self.img_input = workspace_text_field(
            label="图片路径",
            hint_text="选择或拖入图片",
            expand=True,
            dense=True,
            on_submit=lambda _: self._trigger_live_preview(),
        )
        self.preset_dropdown = workspace_dropdown(
            label="风格滤镜",
            value="vintage",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option(key="none", text="原图仅调色"),
                ft.dropdown.Option(key="vintage", text="复古胶片"),
                ft.dropdown.Option(key="bw_dramatic", text="高对比黑白"),
                ft.dropdown.Option(key="warm", text="暖色调"),
                ft.dropdown.Option(key="cool", text="冷色调"),
                ft.dropdown.Option(key="sketch", text="铅笔素描"),
                ft.dropdown.Option(key="pixel_art", text="像素风 (Pixel Art)"),
                ft.dropdown.Option(key="cyberpunk", text="赛博朋克"),
            ],
            on_select=lambda _: self._trigger_live_preview(),
        )
        self.bright_slider = ft.Slider(
            min=0.3, max=2.0, value=1.0, divisions=34, label="亮度 {value}",
            on_change_end=lambda _: self._trigger_live_preview(),
        )
        self.contrast_slider = ft.Slider(
            min=0.3, max=2.0, value=1.0, divisions=34, label="对比度 {value}",
            on_change_end=lambda _: self._trigger_live_preview(),
        )
        self.sat_slider = ft.Slider(
            min=0.0, max=2.0, value=1.0, divisions=40, label="饱和度 {value}",
            on_change_end=lambda _: self._trigger_live_preview(),
        )
        self.blur_slider = ft.Slider(
            min=0.0, max=12.0, value=0.0, divisions=24, label="模糊 {value}",
            on_change_end=lambda _: self._trigger_live_preview(),
        )
        self.vignette_slider = ft.Slider(
            min=0.0, max=0.8, value=0.0, divisions=16, label="暗角 {value}",
            on_change_end=lambda _: self._trigger_live_preview(),
        )

        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True)
        self.reveal_btn = ft.TextButton(
            content="定位文件",
            icon=ft.Icons.FOLDER_OPEN,
            visible=False,
            on_click=lambda _: reveal_in_file_manager(self._last_saved_path) if self._last_saved_path else None,
        )

        self.preview_panel = WorkspacePreviewPanel(
            "实时效果预览",
            empty_icon=ft.Icons.AUTO_FIX_HIGH,
            empty_title="选择或拖入图片",
            expand=2,
        )

        controls_col = ft.Column(
            controls=[
                ft.Row(
                    [
                        self.preset_dropdown,
                        ft.TextButton("重置", icon=ft.Icons.RESTART_ALT, on_click=self._on_reset_params),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text("亮度", size=12), self.bright_slider,
                ft.Text("对比度", size=12), self.contrast_slider,
                ft.Text("饱和度", size=12), self.sat_slider,
                ft.Text("高斯模糊", size=12), self.blur_slider,
                ft.Text("暗角强度", size=12), self.vignette_slider,
            ],
            spacing=2,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row(
                    [
                        self.img_input,
                        ft.OutlinedButton("选择图片", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                        ft.FilledButton("保存导出", icon=ft.Icons.SAVE_ALT, on_click=self._on_apply),
                    ],
                    spacing=PADDING_SMALL,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.output_bar,
                ft.Row([self.status_text, self.reveal_btn], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ResizableSplitRow(
                    workspace_panel(controls_col, expand=1),
                    self.preview_panel,
                    page=self._page,
                    initial_ratio=0.38,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.img_input.value = str(valid[0])
            self._trigger_live_preview()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择图片", allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_reset_params(self, e=None) -> None:
        self.preset_dropdown.value = "none"
        self.bright_slider.value = 1.0
        self.contrast_slider.value = 1.0
        self.sat_slider.value = 1.0
        self.blur_slider.value = 0.0
        self.vignette_slider.value = 0.0
        self._trigger_live_preview()

    def _trigger_live_preview(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._render_async, False)

    def _on_apply(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._render_async, True)

    async def _render_async(self, save_to_output: bool = True) -> None:
        raw_img = (self.img_input.value or "").strip()
        if not raw_img:
            if save_to_output:
                self.status_text.value = "请先选择或拖入图片文件"
                self._safe_update()
            return
        try:
            src = Path(raw_img)
            if not src.is_file():
                if save_to_output:
                    self.status_text.value = f"图片文件不存在: {src}"
                    self._safe_update()
                return
            preset = self.preset_dropdown.value or "none"
            is_temp_preview = not save_to_output
            if save_to_output:
                out_dir = self.output_bar.resolve_dir(src)
                out = get_unique_path(out_dir / f"{src.stem}_{preset}.png")
                self.output_bar.set_last_output(out)
            else:
                fd, tmp_str = tempfile.mkstemp(prefix="mt_flt_prev_", suffix=".png")
                import os
                os.close(fd)
                out = Path(tmp_str)

            try:
                await asyncio.to_thread(
                    ImageProService.apply_filter,
                    src,
                    out,
                    preset=preset,
                    brightness=float(self.bright_slider.value or 1.0),
                    contrast=float(self.contrast_slider.value or 1.0),
                    saturation=float(self.sat_slider.value or 1.0),
                    blur_radius=float(self.blur_slider.value or 0.0),
                    vignette=float(self.vignette_slider.value or 0.0),
                )
                b64 = base64.b64encode(out.read_bytes()).decode("ascii")
                self.preview_panel.set_image(f"data:image/png;base64,{b64}", meta=out.name if save_to_output else f"实时预览 · {preset}")
                if save_to_output:
                    self._last_saved_path = out
                    self.reveal_btn.visible = True
                    self.status_text.value = f"已导出至: {out}"
                else:
                    self.status_text.value = f"实时预览就绪（风格: {preset}），点击右上角「保存导出」落盘"
            finally:
                if is_temp_preview:
                    out.unlink(missing_ok=True)
        except Exception as exc:
            self.status_text.value = f"处理失败: {exc}"
        self._safe_update()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page and type(self._page).__name__ != "MagicMock":
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        try:
            self.preview_panel.clear()
        except Exception:
            pass
        self.on_back = None
        self.content = None
