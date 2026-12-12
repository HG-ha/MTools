# -*- coding: utf-8 -*-
"""电影台词长图拼接与长图分页切片视图模块。"""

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
    WorkspacePreviewPanel,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import get_unique_path, pick_files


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
        self.slice_h_input = workspace_text_field(label="单片高度 (px)", value="1600", width=128, dense=True, visible=False)
        self.gap_input = workspace_text_field(label="拼接间距 (px)", value="0", width=122, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.files_list = FileWorkspaceColumn(
            on_empty_click=self._on_pick,
            empty_title="按顺序选择多张截图或长图",
            empty_hint="点击选择或直接拖入图片",
            empty_icon=ft.Icons.THEATERS_OUTLINED,
            spacing=4,
        )
        self.result_panel = StructuredResultPanel(
            "生成结果",
            empty_icon=ft.Icons.VIEW_AGENDA_OUTLINED,
            empty_title="执行后显示输出文件列表",
            expand=1,
        )
        self.preview_panel = WorkspacePreviewPanel(
            "长图预览",
            empty_icon=ft.Icons.IMAGE_OUTLINED,
            empty_title="暂无预览",
            expand=1,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.ratio_input,
                self.slice_h_input,
                self.gap_input,
                ft.OutlinedButton("选择图片", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=self._on_pick),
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
                self.output_bar,
                ResizableSplitRow(
                    workspace_panel(self.files_list, expand=1),
                    ResizableSplitRow(
                        self.result_panel,
                        self.preview_panel,
                        page=self._page,
                        initial_ratio=0.52,
                    ),
                    page=self._page,
                    initial_ratio=0.38,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        is_stitch = (self.mode_dropdown.value or "stitch") == "stitch"
        self.ratio_input.visible = is_stitch
        self.gap_input.visible = is_stitch
        self.slice_h_input.visible = not is_stitch
        self.preview_panel.visible = is_stitch
        self._safe_update()

    def _refresh_files_ui(self) -> None:
        self.files_list.set_items([
            result_list_tile(
                p.name,
                index=idx,
                subtitle=str(p.parent),
                trailing=[
                    ft.IconButton(
                        icon=ft.Icons.CLOSE_ROUNDED,
                        icon_size=14,
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="移除",
                        on_click=lambda _, i=idx - 1: self._remove_at(i),
                    )
                ],
            )
            for idx, p in enumerate(self._files, 1)
        ])

    def _remove_at(self, idx: int) -> None:
        if 0 <= idx < len(self._files):
            self._files.pop(idx)
            self._refresh_files_ui()
            self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        self._files.extend(valid)
        self._refresh_files_ui()
        self._safe_update()

    def _on_clear(self, e=None) -> None:
        self._files.clear()
        self._refresh_files_ui()
        self.result_panel.set_empty()
        self.preview_panel.clear()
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
        paths = list(self._files)
        mode = self.mode_dropdown.value or "stitch"
        if not paths:
            self.result_panel.set_message("请先选择或拖入图片文件", tone="info")
            self._safe_update()
            return
        out_root = self.output_bar.resolve_dir(paths[0])
        try:
            if mode == "stitch":
                out_p = get_unique_path(out_root / f"{paths[0].stem}_long.png")
                res = await asyncio.to_thread(
                    ImageCreativeService.stitch_subtitle_long_image,
                    paths,
                    out_p,
                    subtitle_ratio=float((self.ratio_input.value or "0.18").strip()),
                    gap=int((self.gap_input.value or "0").strip()),
                )
                self.output_bar.set_last_output(out_p)
                self.preview_panel.set_image(str(out_p), meta=out_p.name)
                self.result_panel.set_dict_result(res, badge="拼接完成", output_path=out_p)
            else:
                out_dir = out_root / f"{paths[0].stem}_slices"
                res = await asyncio.to_thread(
                    ImageCreativeService.slice_long_image,
                    paths[0],
                    out_dir,
                    slice_height=int((self.slice_h_input.value or "1600").strip()),
                )
                self.output_bar.set_last_output(out_dir)
                self.preview_panel.clear()
                self.result_panel.set_dict_result(res, badge="切片完成", output_path=out_dir)
        except Exception as exc:
            self.result_panel.set_message(f"执行失败: {exc}", tone="error")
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
