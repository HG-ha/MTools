# -*- coding: utf-8 -*-
"""音频降噪、声道处理与高清波形图导出视图模块。"""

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
    workspace_dropdown,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_pro_service import MediaProService
from utils.file_utils import pick_files


class AudioEffectsView(ft.Container):
    """音频 FFT 降噪 (afftdn)、高低音 EQ、声道分离/单声道转换与高清波形图 PNG 生成。"""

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self.service = MediaProService(ffmpeg_service)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("音频降噪", "FFmpeg afftdn 频域降噪、低高音均衡、声道拆分及高清音频波形 PNG 导出", self._on_back_click)
        self.audio_input = workspace_text_field(label="音频文件路径（支持拖入）", expand=True, dense=True)
        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="effects",
            width=215,
            dense=True,
            options=[
                ft.dropdown.Option(key="effects", text="音频降噪 / EQ / 声道"),
                ft.dropdown.Option(key="waveform", text="导出高清波形图 PNG"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.denoise_cb = ft.Checkbox(label="启用 FFT 降噪", value=True)
        self.denoise_box = ft.Container(self.denoise_cb, width=140)
        self.channel_dropdown = workspace_dropdown(
            label="声道模式",
            value="keep",
            width=150,
            dense=True,
            options=[
                ft.dropdown.Option(key="keep", text="保持原声道"),
                ft.dropdown.Option(key="mono", text="合并为单声道"),
                ft.dropdown.Option(key="left", text="仅提取左声道"),
                ft.dropdown.Option(key="right", text="仅提取右声道"),
                ft.dropdown.Option(key="swap", text="左右声道互换"),
            ],
        )
        self.bass_input = workspace_text_field(label="低音 dB", value="0", width=95, dense=True)
        self.treble_input = workspace_text_field(label="高音 dB", value="0", width=95, dense=True)
        self.wave_color_input = workspace_text_field(label="波形颜色", value="#4FACFE", width=115, dense=True, visible=False)
        self.result_panel = StructuredResultPanel(
            "处理结果",
            empty_icon=ft.Icons.GRAPHIC_EQ,
            empty_title="选择音频并开始处理",
            empty_hint="支持 FFT 降噪、高低音 EQ、声道分离与高清波形图导出",
            expand=1,
        )
        self.wave_panel = WorkspacePreviewPanel(
            "波形图预览",
            empty_icon=ft.Icons.WAVES,
            empty_title="暂无波形预览",
            empty_hint="切换至「导出高清波形图 PNG」执行后将在此预览",
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.audio_input,
                    ft.OutlinedButton("选择音频", icon=ft.Icons.AUDIO_FILE, on_click=self._on_pick),
                    self.mode_dropdown,
                    ft.FilledButton("开始执行", icon=ft.Icons.GRAPHIC_EQ, on_click=self._on_run),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.denoise_box,
                    self.channel_dropdown,
                    self.bass_input,
                    self.treble_input,
                    self.wave_color_input,
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ResizableSplitRow(
                    self.result_panel,
                    self.wave_panel,
                    page=self._page,
                    initial_ratio=0.45,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_wave = (self.mode_dropdown.value or "effects") == "waveform"
        self.denoise_box.visible = not is_wave
        self.channel_dropdown.visible = not is_wave
        self.bass_input.visible = not is_wave
        self.treble_input.visible = not is_wave
        self.wave_color_input.visible = is_wave
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.audio_input.value = str(valid[0])
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择音频", allowed_extensions=["mp3", "wav", "flac", "aac", "m4a", "ogg"])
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
        self.result_panel.set_message("正在处理音频，请稍候...", tone="info")
        self._safe_update()
        try:
            if (self.mode_dropdown.value or "effects") == "waveform":
                out = Path(self.config_service.get_output_dir()) / f"{src.stem}_waveform.png"
                res = await asyncio.to_thread(
                    self.service.render_waveform_png,
                    src,
                    out,
                    color=self.wave_color_input.value or "#4FACFE",
                )
                self.wave_panel.set_image(str(out), meta=out.name)
            else:
                out = Path(self.config_service.get_output_dir()) / f"{src.stem}_fx{src.suffix or '.mp3'}"
                res = await asyncio.to_thread(
                    self.service.process_audio_effects,
                    src,
                    out,
                    denoise=bool(self.denoise_cb.value),
                    channel_mode=self.channel_dropdown.value or "keep",
                    bass_db=float((self.bass_input.value or "0").strip() or "0"),
                    treble_db=float((self.treble_input.value or "0").strip() or "0"),
                )
                self.wave_panel.clear()
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("处理完成", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"处理失败: {exc}", tone="error")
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
