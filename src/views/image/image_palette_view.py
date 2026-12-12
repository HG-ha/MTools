# -*- coding: utf-8 -*-
"""图片主色调提取与色卡海报生成视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    result_list_tile,
    tool_header,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import get_unique_path, pick_files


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
        header = tool_header("主色提取", "", self._on_back_click)
        self._last_css = ""
        self.img_input = workspace_text_field(label="图片路径", hint_text="选择或拖入图片", expand=True, dense=True)
        self.count_input = workspace_text_field(label="提取色数 (2-12)", value="6", width=130, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.palette_panel = StructuredResultPanel(
            "主色调列表",
            empty_icon=ft.Icons.COLOR_LENS_OUTLINED,
            empty_title="选择图片提取主色调",
            expand=1,
        )
        self.poster_panel = WorkspacePreviewPanel(
            "色卡海报预览",
            empty_icon=ft.Icons.PALETTE_OUTLINED,
            empty_title="暂无色卡海报",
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
                    ft.FilledButton("提取主色", icon=ft.Icons.PALETTE, on_click=self._on_extract),
                    ft.OutlinedButton("复制 CSS 变量", icon=ft.Icons.COPY, on_click=self._on_copy),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                ResizableSplitRow(
                    self.palette_panel,
                    self.poster_panel,
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=8,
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
            self.palette_panel.set_message("请先选择或拖入图片文件", tone="info")
            self._safe_update()
            return
        try:
            src = Path(raw_img)
            if not src.is_file():
                self.palette_panel.set_message(f"图片文件不存在: {src}", tone="error")
                self._safe_update()
                return
            out_dir = self.output_bar.resolve_dir(src)
            out = get_unique_path(out_dir / f"{src.stem}_palette.png")
            n = int((self.count_input.value or "6").strip())
            res = await asyncio.to_thread(ImageProService.extract_palette, src, n, out)
            self.output_bar.set_last_output(out)
            self._last_css = res.get("css_variables") or ""
            tiles: list[ft.Control] = []
            for idx, c in enumerate(res["colors"], 1):
                rgb = c.get("rgb") or []
                rgb_str = f"rgb({rgb[0]}, {rgb[1]}, {rgb[2]})" if len(rgb) >= 3 else ""
                swatch = ft.Container(
                    width=22,
                    height=22,
                    bgcolor=c["hex"],
                    border_radius=5,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                )
                tiles.append(
                    result_list_tile(
                        c["hex"],
                        leading=swatch,
                        subtitle=rgb_str,
                        meta=f"--palette-{idx}",
                        badge=f"{c['percent']}%",
                        badge_tone="info",
                        copy_value=c["hex"],
                    )
                )
            self.palette_panel.set_sections(
                [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                raw_text=self._last_css,
                badge=f"{len(res['colors'])} 种主色",
                output_path=out,
            )
            self.poster_panel.set_image(res["poster_path"], meta=f"{len(res['colors'])} 色")
        except Exception as exc:
            self.palette_panel.set_message(f"提取失败: {exc}", tone="error")
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self._last_css:
            await ft.Clipboard().set(self._last_css)
            self._page.show_dialog(ft.SnackBar(ft.Text("CSS 变量已复制"), duration=1800))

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
