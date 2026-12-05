# -*- coding: utf-8 -*-
"""电影台词长图拼接与长图分页切片视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import pick_files


class SubtitleLongImageView(ft.Container):
    """电影台词长图无缝拼接（首图全画幅 + 后续仅拼字幕条）与超长截图按高度分页切片。"""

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
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._files: list[Path] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "台词长图",
            "保留首张完整画面 + 后续仅裁剪底部字幕条无缝拼成台词长图；也支持超长图按高度分页切片",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="stitch",
            width=200,
            dense=True,
            options=[
                ft.dropdown.Option(key="stitch", text="电影台词长图拼接"),
                ft.dropdown.Option(key="slice", text="超长图按高度切片"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.ratio_input = workspace_text_field(label="字幕占比 (0.05-0.6)", value="0.18", width=155, dense=True)
        self.slice_h_input = workspace_text_field(label="单片高度 (px)", value="1600", width=125, dense=True, visible=False)
        self.gap_input = workspace_text_field(label="拼接间距 (px)", value="0", width=115, dense=True)
        self.files_field = workspace_text_field(label="已选图片列表（按顺序，每行一个路径）", multiline=True, expand=True)
        self.output_field = workspace_text_field(label="执行结果", multiline=True, read_only=True, expand=True)
        self.preview_img = ft.Image(src="", height=280, fit=ft.BoxFit.CONTAIN, visible=False)

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.ratio_input,
                self.slice_h_input,
                self.gap_input,
                ft.OutlinedButton("选择多张截图", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=self._on_pick),
                ft.OutlinedButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear),
                ft.FilledButton("开始生成", icon=ft.Icons.THEATERS, on_click=self._on_run),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.files_field, expand=1),
                    workspace_panel(
                            ft.Column([self.output_field, self.preview_img], expand=True, spacing=8, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                            expand=1,
                        ),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_stitch = (self.mode_dropdown.value or "stitch") == "stitch"
        self.ratio_input.visible = is_stitch
        self.gap_input.visible = is_stitch
        self.slice_h_input.visible = not is_stitch
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        self._files.extend(valid)
        self.files_field.value = "\n".join(str(p) for p in self._files)
        self._safe_update()

    def _on_clear(self, e=None) -> None:
        self._files.clear()
        self.files_field.value = ""
        self.preview_img.visible = False
        self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="按顺序选择截图或长图",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(p.path) for p in picked])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        paths = [Path(ln.strip()) for ln in (self.files_field.value or "").splitlines() if ln.strip()]
        mode = self.mode_dropdown.value or "stitch"
        out_root = Path(self.config_service.get_output_dir())
        try:
            if mode == "stitch":
                out_p = out_root / "subtitle_long_image.png"
                res = await asyncio.to_thread(
                    ImageCreativeService.stitch_subtitle_long_image,
                    paths,
                    out_p,
                    subtitle_ratio=float((self.ratio_input.value or "0.18").strip()),
                    gap=int((self.gap_input.value or "0").strip()),
                )
                self.preview_img.src = str(out_p)
                self.preview_img.visible = True
            else:
                if not paths:
                    raise ValueError("请先选择要切片的长图")
                out_dir = out_root / f"{paths[0].stem}_slices"
                res = await asyncio.to_thread(
                    ImageCreativeService.slice_long_image,
                    paths[0],
                    out_dir,
                    slice_height=int((self.slice_h_input.value or "1600").strip()),
                )
                self.preview_img.visible = False
            self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.output_field.value = f"// 执行失败: {exc}"
        self._safe_update()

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
