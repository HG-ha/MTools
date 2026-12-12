# -*- coding: utf-8 -*-
"""字幕时间轴平移、双语合并与清洗工具箱视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from constants.fonts import MONO_FONT_FAMILY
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


class SubtitleToolView(ft.Container):
    """字幕时间轴整体偏移、两条字幕合并双语、样式标签清理与格式导出视图。"""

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("字幕编辑", "字幕整体提前/延后偏移、双语两条合并、HTML/ASS 标签清洗并导出 SRT/VTT/ASS/LRC", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="shift",
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="shift", text="时间轴整体平移"),
                ft.dropdown.Option(key="bilingual", text="双语字幕合并"),
                ft.dropdown.Option(key="clean", text="清洗样式标签与空行"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.fmt_dropdown = workspace_dropdown(
            label="导出格式",
            value="srt",
            width=110,
            dense=True,
            options=[ft.dropdown.Option(key=f, text=f.upper()) for f in ("srt", "vtt", "ass", "lrc", "txt")],
        )
        self.primary_input = workspace_text_field(label="主字幕路径 (.srt/.vtt/.ass/.lrc)", expand=True, dense=True)
        self.secondary_input = workspace_text_field(label="第二字幕路径", expand=True, dense=True, visible=False)
        self.pick_sec_btn = ft.OutlinedButton("选副字幕", icon=ft.Icons.TRANSLATE, on_click=lambda e: self._page.run_task(self._pick, False), visible=False)
        self.offset_input = workspace_text_field(label="偏移秒数（正延后/负提前）", value="0.5", width=195, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "处理结果与字幕预览",
            empty_icon=ft.Icons.SUBTITLES_OUTLINED,
            empty_title="选择字幕文件并开始处理",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.primary_input,
                    ft.OutlinedButton("选主字幕", icon=ft.Icons.SUBTITLES, on_click=lambda e: self._page.run_task(self._pick, True)),
                    self.secondary_input,
                    self.pick_sec_btn,
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.mode_dropdown,
                    self.offset_input,
                    self.fmt_dropdown,
                    ft.FilledButton("开始处理", icon=ft.Icons.PLAY_ARROW, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                self.result_panel,
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "shift"
        self.secondary_input.visible = mode == "bilingual"
        self.pick_sec_btn.visible = mode == "bilingual"
        self.offset_input.visible = mode == "shift"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if len(valid) >= 2:
            self.primary_input.value = str(valid[0])
            self.secondary_input.value = str(valid[1])
            self.mode_dropdown.value = "bilingual"
            self._on_mode_change()
        elif valid:
            self.primary_input.value = str(valid[0])
        self._safe_update()

    async def _pick(self, is_primary: bool) -> None:
        picked = await pick_files(self._page, dialog_title="选择字幕文件", allowed_extensions=["srt", "vtt", "ass", "ssa", "lrc", "txt"])
        if picked:
            (self.primary_input if is_primary else self.secondary_input).value = picked[0].path
            self._safe_update()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_src = (self.primary_input.value or "").strip()
        if not raw_src:
            self.result_panel.set_message("请先选择或拖入主字幕文件", tone="info")
            self._safe_update()
            return
        src = Path(raw_src)
        if not src.is_file():
            self.result_panel.set_message(f"主字幕文件不存在: {src}", tone="error")
            self._safe_update()
            return
        try:
            fmt = self.fmt_dropdown.value or "srt"
            mode = self.mode_dropdown.value or "shift"
            out_dir = self.output_bar.resolve_dir(src)
            out = get_unique_path(out_dir / f"{src.stem}_{mode}.{fmt}")
            if mode == "shift":
                res = await asyncio.to_thread(MediaProService.shift_subtitle, src, out, float((self.offset_input.value or "0").strip() or "0"), fmt)
            elif mode == "bilingual":
                raw_sec = (self.secondary_input.value or "").strip()
                if not raw_sec or not Path(raw_sec).is_file():
                    self.result_panel.set_message("双语合并模式需要选择有效的第二字幕文件", tone="info")
                    self._safe_update()
                    return
                sec = Path(raw_sec)
                res = await asyncio.to_thread(MediaProService.merge_bilingual_subtitles, src, sec, out, fmt)
            else:
                res = await asyncio.to_thread(MediaProService.clean_subtitle, src, out, True, True, fmt)
            self.output_bar.set_last_output(out)
            preview = out.read_text(encoding="utf-8", errors="replace")[:3000]
            self.result_panel.set_dict_result(
                res,
                badge="处理完成",
                output_path=out,
                extra_sections=[
                    ft.Text("输出内容预览", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(preview, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                ],
            )
            self.result_panel.raw_text = preview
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
