# -*- coding: utf-8 -*-
"""双视频分屏对比、画中画（PiP）与绿幕抠像合成视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_creative_service import MediaCreativeService
from utils.file_utils import pick_files


class VideoComposeFxView(ft.Container):
    """支持左右/上下双视频对比合成、画中画小窗叠加以及绿幕/蓝幕 Chroma Key 换背景。"""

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
            "视频合成",
            "一键合成双视频左右/上下分屏画质对比、录屏+头像画中画叠加及绿幕抠像换背景",
            self._on_back_click,
        )

        self.media_a_input = workspace_text_field(label="主视频 / 前景绿幕视频 A", expand=True, dense=True)
        self.media_b_input = workspace_text_field(label="对比视频 / 画中画 / 背景图视频 B", expand=True, dense=True)
        self.mode_dropdown = workspace_dropdown(
            label="合成模式",
            value="hstack",
            width=220,
            dense=True,
            options=[
                ft.dropdown.Option(key="hstack", text="双视频左右分屏对比"),
                ft.dropdown.Option(key="vstack", text="双视频上下分屏对比"),
                ft.dropdown.Option(key="pip", text="画中画小窗叠加 (PiP)"),
                ft.dropdown.Option(key="chromakey", text="绿幕/蓝幕抠像换背景"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.pos_dropdown = workspace_dropdown(
            label="PiP 位置",
            value="bottom_right",
            width=130,
            dense=True,
            visible=False,
            options=[
                ft.dropdown.Option(key="bottom_right", text="右下角"),
                ft.dropdown.Option(key="bottom_left", text="左下角"),
                ft.dropdown.Option(key="top_right", text="右上角"),
                ft.dropdown.Option(key="top_left", text="左上角"),
            ],
        )
        self.key_color_input = workspace_text_field(label="抠像色 HEX", value="#00FF00", width=115, dense=True, visible=False)
        self.sim_input = workspace_text_field(label="容差 (0.05-0.6)", value="0.25", width=130, dense=True, visible=False)
        self.result_panel = StructuredResultPanel(
            "视频合成结果",
            empty_icon=ft.Icons.MOVIE_FILTER,
            empty_title="选择两路素材并开始合成",
            empty_hint="支持左右/上下双视频对比、画中画小窗叠加 (PiP) 与绿幕/蓝幕抠像换背景",
            expand=True,
        )

        row_files = ft.Row(
            controls=[
                self.media_a_input,
                ft.OutlinedButton("选素材 A", icon=ft.Icons.VIDEO_FILE, on_click=lambda e: self._page.run_task(self._pick, True)),
                self.media_b_input,
                ft.OutlinedButton("选素材 B", icon=ft.Icons.PERM_MEDIA, on_click=lambda e: self._page.run_task(self._pick, False)),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row_opts = ft.Row(
            controls=[
                self.mode_dropdown,
                self.pos_dropdown,
                self.key_color_input,
                self.sim_input,
                ft.FilledButton("开始合成", icon=ft.Icons.MOVIE_FILTER, on_click=self._on_run),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                row_files,
                row_opts,
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "hstack"
        self.pos_dropdown.visible = mode == "pip"
        self.key_color_input.visible = mode == "chromakey"
        self.sim_input.visible = mode == "chromakey"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if len(valid) >= 2:
            self.media_a_input.value = str(valid[0])
            self.media_b_input.value = str(valid[1])
        elif valid:
            if not (self.media_a_input.value or "").strip():
                self.media_a_input.value = str(valid[0])
            else:
                self.media_b_input.value = str(valid[0])
        self._safe_update()

    async def _pick(self, is_a: bool) -> None:
        picked = await pick_files(self._page, dialog_title="选择视频或背景图片", allowed_extensions=["mp4", "mkv", "mov", "avi", "webm", "png", "jpg", "jpeg"])
        if picked:
            (self.media_a_input if is_a else self.media_b_input).value = picked[0].path
            self._safe_update()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_a = (self.media_a_input.value or "").strip()
        raw_b = (self.media_b_input.value or "").strip()
        if not raw_a or not raw_b:
            self.result_panel.set_message("请先选择素材 A 和素材 B", tone="info")
            self._safe_update()
            return
        pa = Path(raw_a)
        pb = Path(raw_b)
        if not pa.is_file() or not pb.is_file():
            self.result_panel.set_message("素材文件路径不存在，请检查输入", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在合成视频，请稍候...", tone="info")
        self._safe_update()
        try:
            mode = self.mode_dropdown.value or "hstack"
            out = Path(self.config_service.get_output_dir()) / f"{pa.stem}_{mode}.mp4"
            if mode in ("hstack", "vstack"):
                res = await asyncio.to_thread(self.service.compare_videos_split, pa, pb, out, mode)
            elif mode == "pip":
                res = await asyncio.to_thread(self.service.compose_pip_video, pa, pb, out, self.pos_dropdown.value or "bottom_right")
            else:
                res = await asyncio.to_thread(
                    self.service.chroma_key_video,
                    pa,
                    pb,
                    out,
                    self.key_color_input.value or "#00FF00",
                    float((self.sim_input.value or "0.25").strip() or "0.25"),
                )
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("视频合成完成", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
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
