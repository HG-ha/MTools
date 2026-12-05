# -*- coding: utf-8 -*-
"""视频缩略图预览墙（Contact Sheet）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_creative_service import MediaCreativeService
from utils.file_utils import pick_files


class VideoContactSheetView(ft.Container):
    """均匀抽帧并拼合带元数据与时间戳的高清视频缩略图预览墙。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: Optional[FFmpegService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.ffmpeg_service = ffmpeg_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "视频预览墙",
            "按行列网格均匀抽帧，一键拼成带分辨率/时长元信息与每帧时间戳的 Contact Sheet 大图",
            self._on_back_click,
        )

        self.video_input = workspace_text_field(label="视频文件路径（支持拖入）", expand=True, dense=True)
        self.cols_input = workspace_text_field(label="列数", value="4", width=85, dense=True)
        self.rows_input = workspace_text_field(label="行数", value="4", width=85, dense=True)
        self.tile_w_input = workspace_text_field(label="单帧宽度 (px)", value="320", width=130, dense=True)
        self.ts_cb = ft.Checkbox(label="叠加每帧时间戳", value=True)
        self.result_panel = StructuredResultPanel(
            "生成结果",
            empty_icon=ft.Icons.MOVIE_FILTER,
            empty_title="选择视频生成预览墙",
            empty_hint="将按设定行列均匀抽帧并拼合带时间戳的大图",
            expand=1,
        )
        self.preview_panel = WorkspacePreviewPanel(
            "预览墙缩略图",
            empty_icon=ft.Icons.GRID_ON,
            empty_title="暂无预览墙图片",
            empty_hint="生成完成后将在此展示 Contact Sheet 预览",
            expand=2,
        )

        row1 = ft.Row(
            controls=[
                self.video_input,
                ft.OutlinedButton("选择视频", icon=ft.Icons.VIDEO_FILE, on_click=self._on_pick),
                ft.FilledButton("生成预览墙", icon=ft.Icons.GRID_ON, on_click=self._on_run),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row2 = ft.Row(
            controls=[
                self.cols_input,
                self.rows_input,
                self.tile_w_input,
                ft.Container(self.ts_cb, width=155),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                row1,
                row2,
                ResizableSplitRow(
                    self.result_panel,
                    self.preview_panel,
                    page=self._page,
                    initial_ratio=0.42,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.video_input.value = str(valid[0])
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择视频文件", allowed_extensions=["mp4", "mkv", "mov", "avi", "webm"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_v = (self.video_input.value or "").strip()
        if not raw_v:
            self.result_panel.set_message("请先选择或拖入视频文件", tone="info")
            self._safe_update()
            return
        src = Path(raw_v)
        if not src.is_file():
            self.result_panel.set_message(f"视频文件不存在: {src}", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在抽帧合成预览墙，请稍候...", tone="info")
        self._safe_update()
        try:
            out = Path(self.config_service.get_output_dir()) / f"{src.stem}_contact_sheet.png"
            res = await asyncio.to_thread(
                MediaCreativeService.generate_contact_sheet,
                src,
                out,
                cols=int((self.cols_input.value or "4").strip() or "4"),
                rows=int((self.rows_input.value or "4").strip() or "4"),
                tile_width=int((self.tile_w_input.value or "320").strip() or "320"),
                show_timestamps=bool(self.ts_cb.value),
            )
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("生成完成", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
            self.preview_panel.set_image(str(out), meta=out.name)
        except Exception as exc:
            self.result_panel.set_message(f"生成失败: {exc}", tone="error")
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
