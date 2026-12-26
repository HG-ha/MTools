# -*- coding: utf-8 -*-
"""文档拍照矫正与去阴影漂白视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_output_options_panel,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_extra_service import ImageExtraService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class ImageDocScanView(ft.Container):
    """文档扫描矫正与增强视图类。"""

    SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}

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
        self.is_processing: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "doc_scan"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("文档扫描", "自动边缘透视拉直、去除拍摄阴影与黑白漂白增强", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择文档拍照图片",
            empty_hint="点击此处选择或直接拖入文档照片（支持批量）",
            empty_icon=ft.Icons.DOCUMENT_SCANNER_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择图片", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择拍照图片", icon=ft.Icons.DOCUMENT_SCANNER, on_click=self._on_select_files),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                        ft.Container(expand=True),
                        self.file_count_text,
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.file_list_view,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=PADDING_SMALL,
                ),
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.auto_crop_checkbox = ft.Checkbox(label="自动检测文档四角并透视矫正", value=True)
        self.enhance_dropdown = workspace_dropdown(
            label="增强模式",
            value="shadow_remove",
            options=[
                ft.dropdown.Option(key="shadow_remove", text="彩色去阴影漂白（推荐）"),
                ft.dropdown.Option(key="bw_scan", text="黑白文档扫描件（高对比）"),
                ft.dropdown.Option(key="gray_clahe", text="灰度均匀增强"),
                ft.dropdown.Option(key="original", text="仅透视矫正（保留原色）"),
            ],
            dense=True,
        )
        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始扫描增强",
            icon=ft.Icons.AUTO_FIX_HIGH,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.auto_crop_checkbox,
                    self.enhance_dropdown,
                    ft.Divider(),
                    self.output_options,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=340,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.62,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_file_list()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择文档照片", allowed_extensions=exts, allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.DESCRIPTION, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                controls=[
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE, icon_size=16,
                                on_click=lambda e, i=idx: (self.selected_files.pop(i), self._refresh_file_list(), self._safe_update()),
                            ),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 张图片" if self.selected_files else "未选择图片"
        self.process_button.disabled = (not self.selected_files) or self.is_processing

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_process_click(self, e=None) -> None:
        if self.is_processing or not self.selected_files:
            return
        self.is_processing = True
        self.process_button.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = None
        self.status_text.value = "正在矫正增强..."
        self._safe_update()

        try:
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            auto_crop = bool(self.auto_crop_checkbox.value)
            enhance_mode = self.enhance_dropdown.value or "shadow_remove"
            last_out: Optional[Path] = None

            files_snapshot = list(self.selected_files)
            for src in files_snapshot:
                out_dir = self.output_options.resolve_dir(src)
                out_dir.mkdir(parents=True, exist_ok=True)
                out = get_unique_path(out_dir / f"{src.stem}_scan.png", add_sequence=add_seq)
                await asyncio.to_thread(
                    self.extra_service.scan_document,
                    src, out, auto_crop=auto_crop, enhance_mode=enhance_mode,
                )
                last_out = out

            if last_out is not None:
                self.output_options.set_last_output(last_out)
                self.status_text.value = f"已完成 {len(files_snapshot)} 张，保存至 {last_out.parent}"
            self._show_snackbar("文档扫描处理完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"文档扫描矫正失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.progress_bar.visible = False
            self.process_button.disabled = not self.selected_files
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
            from utils.lifecycle import is_control_mounted
            if self._page and is_control_mounted(self):
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.on_back = None
        self.content = None
