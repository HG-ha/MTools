# -*- coding: utf-8 -*-
"""视频去黑边、裁切、旋转与镜像翻转视图模块。"""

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
from services.media_pro_service import MediaProService
from utils.file_utils import pick_files


class VideoTransformView(ft.Container):
    """FFmpeg 视频自动去黑边 (cropdetect)、自定义裁切、90/180/270° 旋转与镜像。"""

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
        header = tool_header("视频裁切", "FFmpeg cropdetect 自动检测并裁除黑边、自定义裁切、画面旋转与水平/垂直镜像", self._on_back_click)
        self.video_input = workspace_text_field(label="视频文件路径（支持拖入）", expand=True, dense=True)
        self.crop_input = workspace_text_field(label="裁切区域 w:h:x:y", hint_text="留空则自动去黑边", value="", width=220, dense=True)
        self.auto_crop_cb = ft.Checkbox(label="自动检测去黑边", value=True)
        self.rotate_dropdown = workspace_dropdown(
            label="旋转角度",
            value="0",
            width=120,
            dense=True,
            options=[ft.dropdown.Option(key=str(a), text=f"{a}°") for a in (0, 90, 180, 270)],
        )
        self.fliph_cb = ft.Checkbox(label="水平镜像", value=False)
        self.flipv_cb = ft.Checkbox(label="垂直翻转", value=False)
        self.result_panel = StructuredResultPanel(
            "处理日志与输出",
            empty_icon=ft.Icons.CROP_ROTATE,
            empty_title="选择视频进行去黑边、裁切或旋转",
            empty_hint="可先点「仅探测黑边」自动填入 cropdetect 裁切区域，再执行转换",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.video_input,
                    ft.OutlinedButton("选择视频", icon=ft.Icons.VIDEO_FILE, on_click=self._on_pick),
                    ft.OutlinedButton("仅探测黑边", icon=ft.Icons.CROP_FREE, on_click=self._on_detect),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.crop_input,
                    ft.Container(self.auto_crop_cb, width=148),
                    self.rotate_dropdown,
                    ft.Container(self.fliph_cb, width=106),
                    ft.Container(self.flipv_cb, width=106),
                    ft.FilledButton("开始转换", icon=ft.Icons.TRANSFORM, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.result_panel,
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
        picked = await pick_files(self._page, dialog_title="选择视频", allowed_extensions=["mp4", "mkv", "mov", "avi", "webm"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_detect(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._detect_async)

    async def _detect_async(self) -> None:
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
        self.result_panel.set_message("正在探测黑边区域...", tone="info")
        self._safe_update()
        try:
            res = await asyncio.to_thread(self.service.detect_black_bars, src)
            if res.get("crop"):
                self.crop_input.value = res["crop"]
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("黑边探测完成", tone="info")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"探测失败: {exc}", tone="error")
        self._safe_update()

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
        self.result_panel.set_message("正在处理视频，请稍候...", tone="info")
        self._safe_update()
        try:
            out = Path(self.config_service.get_output_dir()) / f"{src.stem}_transformed{src.suffix or '.mp4'}"
            res = await asyncio.to_thread(
                self.service.transform_video,
                src,
                out,
                crop=self.crop_input.value or "",
                rotate=int(self.rotate_dropdown.value or "0"),
                flip_h=bool(self.fliph_cb.value),
                flip_v=bool(self.flipv_cb.value),
                auto_crop=bool(self.auto_crop_cb.value),
            )
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("视频裁切转换完成", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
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
