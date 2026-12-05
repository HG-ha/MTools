# -*- coding: utf-8 -*-
"""截图美化视图模块（离线 Shots.so 风格渐变背景、圆角、阴影、窗口标题栏）。"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    image_canvas,
    image_picker_prompt,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services import ConfigService, ImageService
from services.image_extra_service import GRADIENT_PRESETS, ImageExtraService
from utils import get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files, reveal_in_file_manager


class ScreenshotBeautifyView(ft.Container):
    """截图美化视图类。"""

    SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.image_service: ImageService = image_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.extra_service = ImageExtraService()
        self.selected_files: list[Path] = []
        self._preview_tmp: Optional[Path] = None
        self._default_output_dir = self.config_service.get_output_dir() / "beautified"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("截图美化", "添加渐变背景、圆角、柔和阴影与 macOS 窗口框，支持批量导出", self._on_back_click)

        self.preview_image = ft.Image(src="", visible=False)
        self.preview_box = ft.Container(
            content=image_picker_prompt("选择截图", "拖入或点击选择一张/多张截图进行美化", self._on_select_files),
            expand=True,
            alignment=ft.Alignment.CENTER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=PADDING_MEDIUM,
        )

        self.gradient_dropdown = workspace_dropdown(
            label="背景渐变主题",
            value="sunset",
            options=[ft.dropdown.Option(key=k, text=f"{k.title()} ({c1} → {c2})") for k, (c1, c2) in GRADIENT_PRESETS.items()],
            dense=True,
            on_select=lambda e: self._refresh_preview(),
        )
        self.aspect_dropdown = workspace_dropdown(
            label="画布比例",
            value="auto",
            options=[
                ft.dropdown.Option(key="auto", text="自适应截图尺寸"),
                ft.dropdown.Option(key="16:9", text="16:9 横屏"),
                ft.dropdown.Option(key="4:3", text="4:3 演示"),
                ft.dropdown.Option(key="1:1", text="1:1 方形"),
            ],
            dense=True,
            on_select=lambda e: self._refresh_preview(),
        )
        self.padding_slider = ft.Slider(min=16, max=140, divisions=31, value=64, label="{value}px", on_change=self._on_param_change)
        self.padding_label = ft.Text("外边距: 64px", size=12)
        self.radius_slider = ft.Slider(min=0, max=40, divisions=20, value=16, label="{value}px", on_change=self._on_param_change)
        self.radius_label = ft.Text("圆角: 16px", size=12)
        self.shadow_slider = ft.Slider(min=0, max=60, divisions=15, value=28, label="{value}", on_change=self._on_param_change)
        self.shadow_label = ft.Text("阴影羽化: 28", size=12)
        self.window_bar_cb = ft.Checkbox(label="添加 macOS 红绿灯标题栏", value=True, on_change=lambda e: self._refresh_preview())

        self.output_dir_input = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            expand=True,
            dense=True,
        )
        self.browse_dir_btn = ft.IconButton(icon=ft.Icons.FOLDER_OPEN, on_click=self._on_browse_dir)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.reveal_dir_btn = ft.OutlinedButton(
            "打开输出目录",
            icon=ft.Icons.FOLDER_OPEN,
            on_click=lambda _: reveal_in_file_manager(self.output_dir_input.value or str(self._default_output_dir)),
        )
        self.export_button = ft.FilledButton(
            "批量导出美化图",
            icon=ft.Icons.SAVE_ALT,
            on_click=self._on_export_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Button("选择图片", icon=ft.Icons.IMAGE, on_click=self._on_select_files),
                    self.gradient_dropdown,
                    self.aspect_dropdown,
                    self.padding_label,
                    self.padding_slider,
                    self.radius_label,
                    self.radius_slider,
                    self.shadow_label,
                    self.shadow_slider,
                    self.window_bar_cb,
                    ft.Divider(),
                    ft.Row([self.output_dir_input, self.browse_dir_btn], spacing=4),
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=330,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    self.preview_box,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.58,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.reveal_dir_btn, self.export_button]),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_param_change(self, e) -> None:
        self.padding_label.value = f"外边距: {int(round(self.padding_slider.value))}px"
        self.radius_label.value = f"圆角: {int(round(self.radius_slider.value))}px"
        self.shadow_label.value = f"阴影羽化: {int(round(self.shadow_slider.value))}"
        self._refresh_preview()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.selected_files = valid
        self.export_button.disabled = False
        self.status_text.value = f"已选择 {len(valid)} 张截图"
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        if not self.selected_files:
            self._safe_update()
            return
        try:
            if self._preview_tmp is None:
                fd, tmp_name = tempfile.mkstemp(suffix=".png")
                import os
                os.close(fd)
                self._preview_tmp = Path(tmp_name)
            self.extra_service.beautify_screenshot(
                self.selected_files[0],
                self._preview_tmp,
                gradient=self.gradient_dropdown.value or "sunset",
                padding=int(round(self.padding_slider.value)),
                corner_radius=int(round(self.radius_slider.value)),
                shadow_blur=int(round(self.shadow_slider.value)),
                window_controls=bool(self.window_bar_cb.value),
                aspect_ratio=self.aspect_dropdown.value or "auto",
            )
            import base64
            b64 = base64.b64encode(self._preview_tmp.read_bytes()).decode("ascii")
            self.preview_image.src = f"data:image/png;base64,{b64}"
            self.preview_image.visible = True
            self.preview_box.content = image_canvas(self.preview_image)
        except Exception as exc:
            logger.debug(f"截图美化预览失败: {exc}")
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择截图图片", allowed_extensions=exts, allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_export_click(self, e=None) -> None:
        if not self.selected_files:
            return
        self.export_button.disabled = True
        self.status_text.value = "正在导出..."
        self._safe_update()
        try:
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)

            for src in self.selected_files:
                out = get_unique_path(out_dir / f"{src.stem}_beautified.png", add_sequence=add_seq)
                await asyncio.to_thread(
                    self.extra_service.beautify_screenshot,
                    src,
                    out,
                    gradient=self.gradient_dropdown.value or "sunset",
                    padding=int(round(self.padding_slider.value)),
                    corner_radius=int(round(self.radius_slider.value)),
                    shadow_blur=int(round(self.shadow_slider.value)),
                    window_controls=bool(self.window_bar_cb.value),
                    aspect_ratio=self.aspect_dropdown.value or "auto",
                )

            self.status_text.value = f"已导出 {len(self.selected_files)} 张至: {out_dir}"
            self._show_snackbar("截图美化导出完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"截图美化导出失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"导出失败: {exc}", ft.Colors.ERROR)
        finally:
            self.export_button.disabled = False
            self._safe_update()

    def _show_snackbar(self, message: str, color: str = None) -> None:
        self._page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=ft.Colors.WHITE if color else None),
                bgcolor=color,
                duration=2500,
            )
        )

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        if self._preview_tmp is not None:
            self._preview_tmp.unlink(missing_ok=True)
            self._preview_tmp = None
        self.on_back = None
        self.content = None
