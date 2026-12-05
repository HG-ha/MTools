# -*- coding: utf-8 -*-
"""音视频静音段自动切除视图模块。

支持 FFmpeg 响度检测（零模型）与 Silero VAD AI 人声检测两种模式，自动切除气口与空白片段。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import DEFAULT_VAD_MODEL_KEY, PADDING_MEDIUM, PADDING_SMALL, VAD_MODELS
from services import ConfigService, FFmpegService
from services.media_edit_service import MediaEditService
from services.vad_service import VADService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class SilenceRemoveView(ModelToolView):
    """音视频静音切除视图类。"""

    SUPPORTED_EXTENSIONS = {
        ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v",
        ".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg",
    }

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.ffmpeg_service: FFmpegService = ffmpeg_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.media_edit_service = MediaEditService(ffmpeg_service)
        self.vad_service = VADService(
            model_dir=self.config_service.get_data_dir() / "models" / "vad"
        )
        self.selected_files: list[Path] = []
        self.is_processing: bool = False
        self.detect_mode: str = "ffmpeg"
        self.model_dropdown = ft.Dropdown(value=DEFAULT_VAD_MODEL_KEY, visible=False)
        self._default_output_dir = self.config_service.get_output_dir() / "silence_removed"

        self._build_ui()
        attach_model_management(self, "vad")

    def _build_ui(self) -> None:
        header = tool_header("静音切除", "自动识别并裁掉口播/播客中的停顿与空白片段", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择音频或视频文件",
            empty_hint="点击此处选择或直接拖入需要自动切除气口与空白停顿的音视频",
            empty_icon=ft.Icons.GRAPHIC_EQ,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择音视频", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                        ft.Container(expand=True),
                        self.file_count_text,
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.file_list_view,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=PADDING_SMALL,
                ),
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.mode_dropdown = workspace_dropdown(
            label="检测引擎",
            value="ffmpeg",
            options=[
                ft.dropdown.Option(key="ffmpeg", text="FFmpeg 响度静音检测（无需模型）"),
                ft.dropdown.Option(key="vad", text="Silero VAD AI 人声检测（需下载 ~2MB 模型）"),
            ],
            dense=True,
            on_select=self._on_mode_select,
        )
        self.noise_slider = ft.Slider(
            min=-60, max=-15, divisions=45, value=-35, label="{value} dB",
            on_change=self._on_slider_change,
        )
        self.noise_label = ft.Text("静音阈值: -35 dB", size=12)
        self.min_silence_slider = ft.Slider(
            min=0.2, max=3.0, divisions=28, value=0.6, label="{value}s",
            on_change=self._on_slider_change,
        )
        self.min_silence_label = ft.Text("最短静音时长: 0.6s", size=12)
        self.padding_slider = ft.Slider(
            min=0.0, max=0.5, divisions=10, value=0.12, label="{value}s",
            on_change=self._on_slider_change,
        )
        self.padding_label = ft.Text("片段前后缓冲: 0.12s", size=12)

        self.output_dir_input = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            expand=True,
            dense=True,
        )
        self.browse_dir_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="选择输出目录",
            on_click=self._on_browse_dir,
        )

        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.progress_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始切除静音",
            icon=ft.Icons.CONTENT_CUT,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.mode_dropdown,
                    self.noise_label,
                    self.noise_slider,
                    self.min_silence_label,
                    self.min_silence_slider,
                    self.padding_label,
                    self.padding_slider,
                    ft.Divider(),
                    ft.Row([self.output_dir_input, self.browse_dir_btn], spacing=4),
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=340,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.62,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.progress_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_mode_select(self, e) -> None:
        self.detect_mode = self.mode_dropdown.value or "ffmpeg"
        is_ff = self.detect_mode == "ffmpeg"
        self.noise_label.visible = is_ff
        self.noise_slider.visible = is_ff
        self.min_silence_label.visible = is_ff
        self.min_silence_slider.visible = is_ff
        self._safe_update()

    def _on_slider_change(self, e) -> None:
        self.noise_label.value = f"静音阈值: {int(round(self.noise_slider.value))} dB"
        self.min_silence_label.value = f"最短静音时长: {self.min_silence_slider.value:.1f}s"
        self.padding_label.value = f"片段前后缓冲: {self.padding_slider.value:.2f}s"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._update_file_list()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(
            self._page,
            dialog_title="选择音频或视频文件",
            allowed_extensions=exts,
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._update_file_list()
        self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._update_file_list()
            self._safe_update()

    def _update_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.GRAPHIC_EQ, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                controls=[
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=16, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个文件" if self.selected_files else "未选择文件"
        self.process_button.disabled = (not self.selected_files) or self.is_processing

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def prepare_models(self):
        if self.detect_mode != "vad":
            return
        if self.vad_service.vad is None:
            info = VAD_MODELS[DEFAULT_VAD_MODEL_KEY]
            model_path = self.vad_service.get_model_dir(DEFAULT_VAD_MODEL_KEY) / info.filename
            await asyncio.to_thread(self.vad_service.load_model, model_path)

    def _release_sessions(self):
        self.vad_service.vad = None

    @model_action
    async def _on_process_click(self, e=None) -> None:
        if self.is_processing or not self.selected_files:
            return
        self.is_processing = True
        self.process_button.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "正在准备处理..."
        self._safe_update()

        try:
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            total = len(self.selected_files)
            summaries: list[str] = []

            for idx, src in enumerate(self.selected_files):
                out = get_unique_path(out_dir / f"{src.stem}_nosilence{src.suffix}", add_sequence=add_seq)
                self.progress_bar.value = idx / total
                self.progress_text.value = f"处理中 ({idx + 1}/{total}): {src.name}"
                self._safe_update()

                res = await asyncio.to_thread(
                    self.media_edit_service.remove_silence,
                    src,
                    out,
                    mode=self.detect_mode,
                    noise_db=float(self.noise_slider.value),
                    min_silence=float(self.min_silence_slider.value),
                    padding=float(self.padding_slider.value),
                    vad_service=self.vad_service if self.detect_mode == "vad" else None,
                )
                summaries.append(
                    f"{src.name}: {res['original_duration']}s → {res['kept_duration']}s（保留 {res['segment_count']} 段）"
                )

            self.progress_bar.value = 1.0
            self.progress_text.value = " | ".join(summaries[:2])
            self._show_snackbar("静音切除完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"静音切除失败: {exc}")
            self.progress_text.value = f"失败: {exc}"
            self._show_snackbar(f"静音切除失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.process_button.disabled = not self.selected_files
            self._safe_update()

    def _show_snackbar(self, message: str, color: str = None) -> None:
        self._page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=ft.Colors.WHITE if color else None),
                bgcolor=color,
                duration=2500,
            )
        )

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def _dispose_tool(self) -> None:
        self.selected_files.clear()
        self.vad_service.vad = None
        self.on_back = None
        self.content = None
