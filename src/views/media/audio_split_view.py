# -*- coding: utf-8 -*-
"""音频分轨切片（固定时长 / 时间点与 CUE / 静音停顿拆分）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_creative_service import MediaCreativeService
from utils.file_utils import pick_files


class AudioSplitView(ft.Container):
    """按固定时长、时间戳/CUE 分轨表或静音停顿点将长音频无损切分为多段独立音频。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.ffmpeg_service = ffmpeg_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self.service = MediaCreativeService(ffmpeg_service)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "音频切片",
            "按固定时长、章节时间点/CUE 表或静音停顿自动把长播客/网课/整轨专辑切分为独立音轨",
            self._on_back_click,
        )

        self.audio_input = workspace_text_field(label="音频文件路径（支持拖入）", expand=True, dense=True)
        self.mode_dropdown = workspace_dropdown(
            label="切分模式",
            value="timestamps",
            width=225,
            dense=True,
            options=[
                ft.dropdown.Option(key="timestamps", text="按时间点 / CUE 表分轨"),
                ft.dropdown.Option(key="fixed", text="按固定时长等分"),
                ft.dropdown.Option(key="silence", text="按静音停顿自动拆分"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.seg_input = workspace_text_field(label="每段时长 (秒)", value="300", width=130, dense=True, visible=False)
        self.noise_input = workspace_text_field(label="静音阈值 (dB)", value="-35", width=130, dense=True, visible=False)
        self.cue_input = workspace_text_field(
            label="时间点列表或 CUE 内容（每行：HH:MM:SS 标题）",
            value="",
            hint_text="例如：\n00:00 开场\n01:30 第一章",
            multiline=True,
            expand=True,
        )
        self.cue_panel = workspace_panel(self.cue_input, expand=1)
        self.result_panel = StructuredResultPanel(
            "切分输出列表",
            empty_icon=ft.Icons.CONTENT_CUT,
            empty_title="选择音频并设置切分方式",
            empty_hint="支持按章节时间点 / CUE 表、固定时长或静音停顿无损分轨",
            expand=1,
        )

        row1 = ft.Row(
            controls=[
                self.audio_input,
                ft.OutlinedButton("选择音频", icon=ft.Icons.AUDIO_FILE, on_click=self._on_pick),
                ft.FilledButton("开始切分", icon=ft.Icons.CONTENT_CUT, on_click=self._on_run),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row2 = ft.Row(
            controls=[self.mode_dropdown, self.seg_input, self.noise_input],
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
                    self.cue_panel,
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.44,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "timestamps"
        self.seg_input.visible = mode == "fixed"
        self.noise_input.visible = mode == "silence"
        self.cue_panel.visible = mode == "timestamps"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        for f in files:
            p = Path(f)
            if not p.is_file():
                continue
            if p.suffix.lower() == ".cue":
                self.cue_input.value = p.read_text(encoding="utf-8", errors="replace")
            else:
                self.audio_input.value = str(p)
        self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择音频或 CUE 文件", allowed_extensions=["mp3", "wav", "flac", "m4a", "aac", "ogg", "cue"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_audio = (self.audio_input.value or "").strip()
        if not raw_audio:
            self.result_panel.set_message("请先选择或拖入音频文件", tone="info")
            self._safe_update()
            return
        src = Path(raw_audio)
        if not src.is_file():
            self.result_panel.set_message(f"音频文件不存在: {src}", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在切分音频，请稍候...", tone="info")
        self._safe_update()
        try:
            out_dir = Path(self.config_service.get_output_dir()) / f"{src.stem}_tracks"
            mode = self.mode_dropdown.value or "timestamps"
            if mode == "fixed":
                res = await asyncio.to_thread(self.service.split_audio_fixed, src, out_dir, int((self.seg_input.value or "300").strip() or "300"))
            elif mode == "silence":
                res = await asyncio.to_thread(self.service.split_audio_by_silence, src, out_dir, float((self.noise_input.value or "-35").strip() or "-35"))
            else:
                res = await asyncio.to_thread(self.service.split_audio_by_timestamps, src, out_dir, self.cue_input.value or "")
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            files = res.get("files") or res.get("outputs") or []
            rows = [kv_row("输出目录", str(res.get("output_dir", out_dir)))]
            if isinstance(files, list):
                for idx, f in enumerate(files[:100], 1):
                    rows.append(kv_row(f"音轨 #{idx}", str(f), label_width=85))
            self.result_panel.set_sections([ft.Row([status_pill(f"已切分 {res.get('count', len(files))} 段", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"切分失败: {exc}", tone="error")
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
