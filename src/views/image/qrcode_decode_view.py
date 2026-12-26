# -*- coding: utf-8 -*-
"""二维码批量识别解码视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    StructuredResultPanel,
    result_list_tile,
    tool_header,
    workspace_panel,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_extra_service import ImageExtraService
from utils import format_file_size, logger
from utils.file_utils import pick_files


class QRCodeDecodeView(ft.Container):
    """二维码识别解码视图类。"""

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
        self.results: list[dict] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("二维码识别", "批量识别图片中的二维码内容，支持复制与 JSON 导出", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择含二维码的图片",
            empty_hint="点击此处选择或直接拖入多张二维码图片",
            empty_icon=ft.Icons.QR_CODE_SCANNER,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择图片", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择图片", icon=ft.Icons.QR_CODE_SCANNER, on_click=self._on_select_files),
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

        self.result_panel = StructuredResultPanel(
            "二维码识别结果",
            empty_icon=ft.Icons.QR_CODE_SCANNER,
            empty_title="选择图片并点击「开始识别」",
            expand=True,
        )
        self.decode_button = ft.FilledButton(
            "开始识别",
            icon=ft.Icons.SEARCH,
            on_click=self._on_decode_click,
            disabled=True,
        )
        self.copy_btn = ft.OutlinedButton("复制全部", icon=ft.Icons.COPY, on_click=self._on_copy_result)

        right_panel = ft.Column(
            controls=[
                self.result_panel,
                ft.Row([self.copy_btn, ft.Container(expand=True), self.decode_button], spacing=8),
            ],
            expand=True,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.56,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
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
        picked = await pick_files(self._page, dialog_title="选择含二维码的图片", allowed_extensions=exts, allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self.result_panel.set_empty()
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
                            ft.Icon(ft.Icons.QR_CODE_2, size=18, color=ft.Colors.PRIMARY),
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
        self.decode_button.disabled = not self.selected_files

    async def _on_decode_click(self, e=None) -> None:
        if not self.selected_files:
            return
        self.decode_button.disabled = True
        self._safe_update()
        try:
            lines: list[str] = []
            tiles: list[ft.Control] = []
            total_codes = 0
            self.results.clear()
            for p in list(self.selected_files):
                items = await asyncio.to_thread(self.extra_service.decode_qrcodes, p)
                texts = [item["text"] for item in items]
                self.results.append({"file": p.name, "codes": texts})
                if texts:
                    lines.append(f"[{p.name}] ({len(texts)} 个)\n" + "\n".join(texts))
                    for txt in texts:
                        total_codes += 1
                        is_url = txt.strip().lower().startswith(("http://", "https://"))
                        tiles.append(
                            result_list_tile(
                                txt,
                                index=total_codes,
                                subtitle=p.name,
                                badge="URL" if is_url else "文本",
                                badge_tone="info" if is_url else "ok",
                                copy_value=txt,
                            )
                        )
                else:
                    lines.append(f"[{p.name}] 未检测到二维码")
                    tiles.append(
                        result_list_tile(
                            p.name,
                            subtitle="未检测到二维码",
                            badge="无结果",
                            badge_tone="warn",
                            mono=False,
                        )
                    )
            self.result_panel.set_sections(
                [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                raw_text="\n\n".join(lines),
                badge=f"识别出 {total_codes} 个二维码",
                badge_tone="ok" if total_codes > 0 else "warn",
            )
            self._show_snackbar("识别完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"二维码识别失败: {exc}")
            self.result_panel.set_message(f"识别失败: {exc}", tone="error")
        finally:
            self.decode_button.disabled = not self.selected_files
            self._safe_update()

    async def _on_copy_result(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)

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
        self.results.clear()
        self.on_back = None
        self.content = None

    @property
    def result_field(self) -> StructuredResultPanel:
        return self.result_panel
