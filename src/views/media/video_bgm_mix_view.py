# -*- coding: utf-8 -*-
"""视频 BGM 混音与音轨替换视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_pro_service import MediaProService
from utils.file_utils import get_unique_path, pick_files


class VideoBgmMixView(ft.Container):
    """给视频替换配乐或将背景音乐与原声按比例混音（支持自动循环 BGM）。"""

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
        header = tool_header("视频配乐", "无损保留视频画面，替换音轨或按音量比例叠加循环背景音乐", self._on_back_click)
        self.video_input = workspace_text_field(label="视频文件路径", expand=True, dense=True)
        self.audio_input = workspace_text_field(label="BGM 音频文件路径", expand=True, dense=True)
        self.mode_dropdown = workspace_dropdown(
            label="混音模式",
            value="mix",
            width=195,
            dense=True,
            options=[
                ft.dropdown.Option(key="mix", text="原声 + BGM 混音"),
                ft.dropdown.Option(key="replace", text="完全替换原音轨"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.orig_vol = workspace_text_field(label="原声音量 (0-2)", value="1.0", width=130, dense=True)
        self.bgm_vol = workspace_text_field(label="BGM 音量 (0-2)", value="0.35", width=130, dense=True)
        self.loop_cb = ft.Checkbox(label="BGM 短于视频时自动循环", value=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "配乐合成结果",
            empty_icon=ft.Icons.LIBRARY_MUSIC_OUTLINED,
            empty_title="选择视频与 BGM 音频开始合成",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.video_input,
                    ft.OutlinedButton("选视频", icon=ft.Icons.VIDEO_FILE, on_click=lambda e: self._page.run_task(self._pick, True)),
                    self.audio_input,
                    ft.OutlinedButton("选 BGM", icon=ft.Icons.MUSIC_NOTE, on_click=lambda e: self._page.run_task(self._pick, False)),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.mode_dropdown,
                    self.orig_vol,
                    self.bgm_vol,
                    ft.Container(self.loop_cb, width=205),
                    ft.FilledButton("开始合成", icon=ft.Icons.LIBRARY_MUSIC, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                self.result_panel,
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        self.orig_vol.visible = (self.mode_dropdown.value or "mix") == "mix"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        audio_exts = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"}
        for f in files:
            p = Path(f)
            if not p.is_file():
                continue
            if p.suffix.lower() in audio_exts:
                self.audio_input.value = str(p)
            else:
                self.video_input.value = str(p)
        self._safe_update()

    async def _pick(self, is_video: bool) -> None:
        exts = ["mp4", "mkv", "mov", "avi", "webm"] if is_video else ["mp3", "wav", "flac", "aac", "m4a", "ogg"]
        picked = await pick_files(self._page, dialog_title="选择媒体文件", allowed_extensions=exts)
        if picked:
            (self.video_input if is_video else self.audio_input).value = picked[0].path
            self._safe_update()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_v = (self.video_input.value or "").strip()
        raw_a = (self.audio_input.value or "").strip()
        if not raw_v or not raw_a:
            self.result_panel.set_message("请先选择视频文件和 BGM 音频文件", tone="info")
            self._safe_update()
            return
        v_src = Path(raw_v)
        a_src = Path(raw_a)
        if not v_src.is_file() or not a_src.is_file():
            self.result_panel.set_message("视频或音频文件不存在，请检查路径", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在合成音轨，请稍候...", tone="info")
        self._safe_update()
        try:
            out_dir = self.output_bar.resolve_dir(v_src)
            out = get_unique_path(out_dir / f"{v_src.stem}_bgm{v_src.suffix or '.mp4'}")
            res = await asyncio.to_thread(
                self.service.mix_video_bgm,
                v_src,
                a_src,
                out,
                mode=self.mode_dropdown.value or "mix",
                orig_volume=float((self.orig_vol.value or "1.0").strip() or "1.0"),
                bgm_volume=float((self.bgm_vol.value or "0.35").strip() or "0.35"),
                loop_bgm=bool(self.loop_cb.value),
            )
            self.output_bar.set_last_output(out)
            self.result_panel.set_dict_result(res, badge="音轨合成完成", output_path=out)
        except Exception as exc:
            self.result_panel.set_message(f"合成失败: {exc}", tone="error")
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
