# -*- coding: utf-8 -*-
"""图片主色调提取与色卡海报生成视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import ResizableSplitRow, WorkspacePreviewPanel, tool_header, workspace_panel, workspace_text_field
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import pick_files


class ImagePaletteView(ft.Container):
    """提取图片 K-Means 主色调，生成带 HEX 比例的色卡海报与 CSS 变量。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: Optional[ImageService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.image_service = image_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("主色提取", "K-Means 智能提取图片主色，一键生成色卡海报图与 CSS 变量", self._on_back_click)
        self.img_input = workspace_text_field(label="图片路径（支持拖入）", expand=True, dense=True)
        self.count_input = workspace_text_field(label="提取色数 (2-12)", value="6", width=130, dense=True)
        self.swatches_row = ft.Row(spacing=8, wrap=True)
        self.css_output = workspace_text_field(label="CSS 变量与色值列表", multiline=True, min_lines=10, read_only=True, expand=True)
        self.poster_panel = WorkspacePreviewPanel(
            "色卡海报预览",
            empty_icon=ft.Icons.PALETTE_OUTLINED,
            empty_title="暂无色卡海报",
            empty_hint="选择图片并点击「提取主色并生成色卡」后在此预览",
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.img_input,
                    ft.OutlinedButton("选择图片", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.count_input,
                    ft.FilledButton("提取主色并生成色卡", icon=ft.Icons.PALETTE, on_click=self._on_extract),
                    ft.OutlinedButton("复制 CSS", icon=ft.Icons.COPY, on_click=self._on_copy),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.swatches_row,
                ResizableSplitRow(
                    workspace_panel(self.css_output, expand=1),
                    self.poster_panel,
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.img_input.value = str(valid[0])
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择图片", allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_extract(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._extract_async)

    async def _extract_async(self) -> None:
        raw_img = (self.img_input.value or "").strip()
        if not raw_img:
            self.css_output.value = "/* 请先选择或拖入图片文件 */"
            self._safe_update()
            return
        try:
            src = Path(raw_img)
            if not src.is_file():
                self.css_output.value = f"/* 图片文件不存在: {src} */"
                self._safe_update()
                return
            out = Path(self.config_service.get_output_dir()) / f"{src.stem}_palette.png"
            n = int((self.count_input.value or "6").strip())
            res = await asyncio.to_thread(ImageProService.extract_palette, src, n, out)
            self.swatches_row.controls.clear()
            for c in res["colors"]:
                self.swatches_row.controls.append(
                    ft.Container(
                        width=105,
                        height=54,
                        bgcolor=c["hex"],
                        border_radius=8,
                        padding=6,
                        content=ft.Text(f"{c['hex']}\n{c['percent']}%", size=11, color=ft.Colors.WHITE, weight=ft.FontWeight.BOLD),
                    )
                )
            self.css_output.value = f"/* 色卡已保存: {res['poster_path']} */\n\n{res['css_variables']}"
            self.poster_panel.set_image(res["poster_path"], meta=f"{len(res['colors'])} 色")
        except Exception as exc:
            self.css_output.value = f"/* 提取失败: {exc} */"
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.css_output.value:
            await ft.Clipboard().set(self.css_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("CSS 变量已复制"), duration=2000))

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
