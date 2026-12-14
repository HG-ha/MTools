# -*- coding: utf-8 -*-
"""App 图标生成器视图模块（.ico / .icns / 多尺寸 PNG 切图）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    image_canvas,
    image_picker_prompt,
    pinned_action_bar,
    tool_header,
    workspace_output_options_panel,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_extra_service import ImageExtraService
from utils import logger
from utils.file_utils import get_directory_path, pick_files


class AppIconGeneratorView(ft.Container):
    """App 多平台图标生成器视图类。"""

    SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}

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
        self.current_file: Optional[Path] = None
        self._default_output_dir = self.config_service.get_output_dir() / "app_icons"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("App 图标", "一键生成 Windows (.ico)、macOS (.icns) 及多尺寸 PNG 图标包", self._on_back_click)

        self.preview_image = ft.Image(src="", visible=False)
        self.preview_box = ft.Container(
            content=image_picker_prompt("选择源图标", "建议 512×512 以上方形 PNG，支持拖入", self._on_select_file),
            expand=True,
            alignment=ft.Alignment.CENTER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=PADDING_MEDIUM,
        )

        self.ico_cb = ft.Checkbox(label="生成 Windows .ico (16~256px)", value=True)
        self.icns_cb = ft.Checkbox(label="生成 macOS .icns", value=True)
        self.png_cb = ft.Checkbox(label="生成多尺寸 PNG 切图 (16~512px)", value=True)

        self.radius_slider = ft.Slider(min=0.0, max=0.5, divisions=10, value=0.18, label="{value}", on_change=self._on_slider_change)
        self.radius_label = ft.Text("圆角比例: 0.18", size=12)
        self.padding_slider = ft.Slider(min=0.0, max=0.25, divisions=10, value=0.05, label="{value}", on_change=self._on_slider_change)
        self.padding_label = ft.Text("内边距比例: 0.05", size=12)

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.generate_button = ft.FilledButton(
            "生成图标包",
            icon=ft.Icons.APPS,
            on_click=self._on_generate_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Button("更换源图片", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_select_file),
                    ft.Divider(),
                    self.ico_cb,
                    self.icns_cb,
                    self.png_cb,
                    self.radius_label,
                    self.radius_slider,
                    self.padding_label,
                    self.padding_slider,
                    ft.Divider(),
                    self.output_options,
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
                    initial_ratio=0.54,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.generate_button]),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_slider_change(self, e) -> None:
        self.radius_label.value = f"圆角比例: {self.radius_slider.value:.2f}"
        self.padding_label.value = f"内边距比例: {self.padding_slider.value:.2f}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.current_file = valid[0]
        self.preview_image.src = str(self.current_file)
        self.preview_image.visible = True
        self.preview_box.content = image_canvas(self.preview_image)
        self.generate_button.disabled = False
        self.status_text.value = f"已载入: {self.current_file.name}"
        self._safe_update()

    async def _on_select_file(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择源图标图片", allowed_extensions=exts)
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_generate_click(self, e=None) -> None:
        if not self.current_file:
            return
        targets: list[str] = []
        if self.ico_cb.value:
            targets.append("ico")
        if self.icns_cb.value:
            targets.append("icns")
        if self.png_cb.value:
            targets.append("png_pack")
        if not targets:
            self._show_snackbar("请至少勾选一种输出格式", ft.Colors.ERROR)
            return

        self.generate_button.disabled = True
        self.status_text.value = "正在生成..."
        self._safe_update()
        try:
            base_out = self.output_options.resolve_dir(self.current_file)
            out_dir = base_out / f"{self.current_file.stem}_icons"
            outputs = await asyncio.to_thread(
                self.extra_service.generate_app_icons,
                self.current_file,
                out_dir,
                targets=tuple(targets),
                corner_radius_ratio=float(self.radius_slider.value),
                padding_ratio=float(self.padding_slider.value),
            )
            self.output_options.set_last_output(out_dir)
            self.status_text.value = f"已生成 {len(outputs)} 个文件至: {out_dir}"
            self._show_snackbar(f"已生成 {len(outputs)} 个图标文件", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"生成 App 图标失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"生成失败: {exc}", ft.Colors.ERROR)
        finally:
            self.generate_button.disabled = False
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
        self.current_file = None
        self.on_back = None
        self.content = None
