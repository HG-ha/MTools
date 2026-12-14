# -*- coding: utf-8 -*-
"""音频剪辑 / 拼接 / 音量响度标准化视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_output_options_panel,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_edit_service import MediaEditService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class AudioEditView(ft.Container):
    """音频剪辑、拼接与响度标准化视图类。"""

    SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma", ".aiff"}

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
        self.selected_files: list[Path] = []
        self.is_processing: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "audio_edit"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("音频剪辑", "裁剪淡入淡出、多段合并、音量增益与 EBU R128 响度标准化", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择音频文件",
            empty_hint="点击此处选择或直接拖入 MP3 / WAV / FLAC / M4A 等音频",
            empty_icon=ft.Icons.AUDIO_FILE_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择音频", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择音频", icon=ft.Icons.AUDIO_FILE, on_click=self._on_select_files),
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
            label="操作模式",
            value="trim",
            options=[
                ft.dropdown.Option(key="trim", text="音频裁剪与淡入淡出"),
                ft.dropdown.Option(key="concat", text="多段音频拼接"),
                ft.dropdown.Option(key="loudnorm", text="响度标准化 (EBU R128)"),
                ft.dropdown.Option(key="gain", text="固定音量增益 (dB)"),
            ],
            dense=True,
            on_select=self._on_mode_select,
        )
        self.start_input = workspace_text_field(label="开始时间（秒或 HH:MM:SS）", value="0", dense=True)
        self.end_input = workspace_text_field(label="结束时间（留空到结尾）", value="", dense=True)
        self.fade_in_input = workspace_text_field(label="淡入时长（秒）", value="0", dense=True, expand=True)
        self.fade_out_input = workspace_text_field(label="淡出时长（秒）", value="0", dense=True, expand=True)
        self.lufs_input = workspace_text_field(label="目标响度 (LUFS，推荐 -16)", value="-16", dense=True)
        self.gain_input = workspace_text_field(label="音量增益 (dB，如 +6 或 -3)", value="3", dense=True)

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始处理",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.mode_dropdown,
                    self.start_input,
                    self.end_input,
                    ft.Row([self.fade_in_input, self.fade_out_input], spacing=8),
                    self.lufs_input,
                    self.gain_input,
                    ft.Divider(),
                    self.output_options,
                ],
                spacing=10,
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
                pinned_action_bar(self.status_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )
        self._on_mode_select(None)

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_mode_select(self, e) -> None:
        mode = self.mode_dropdown.value or "trim"
        self.start_input.visible = mode == "trim"
        self.end_input.visible = mode == "trim"
        self.fade_in_input.visible = mode == "trim"
        self.fade_out_input.visible = mode == "trim"
        self.lufs_input.visible = mode == "loudnorm"
        self.gain_input.visible = mode == "gain"
        self._refresh_button_state()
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
        self._refresh_file_list()
        self._refresh_button_state()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(
            self._page,
            dialog_title="选择音频文件",
            allowed_extensions=exts,
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._refresh_button_state()
        self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._refresh_file_list()
            self._refresh_button_state()
            self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.MUSIC_NOTE, size=18, color=ft.Colors.PRIMARY),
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
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个音频" if self.selected_files else "未选择音频"

    def _refresh_button_state(self) -> None:
        mode = self.mode_dropdown.value or "trim"
        ready = len(self.selected_files) >= 2 if mode == "concat" else len(self.selected_files) >= 1
        self.process_button.disabled = (not ready) or self.is_processing

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_process_click(self, e=None) -> None:
        if self.is_processing or not self.selected_files:
            return
        self.is_processing = True
        self.process_button.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = None
        self.status_text.value = "正在处理音频..."
        self._safe_update()

        try:
            mode = self.mode_dropdown.value or "trim"
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            last_out: Optional[Path] = None

            if mode == "concat":
                first = self.selected_files[0]
                out_dir = self.output_options.resolve_dir(first)
                out = get_unique_path(out_dir / f"{first.stem}_concat{first.suffix}", add_sequence=add_seq)
                await asyncio.to_thread(self.media_edit_service.concat_audio, self.selected_files, out)
                last_out = out
            else:
                for src in self.selected_files:
                    out_dir = self.output_options.resolve_dir(src)
                    if mode == "trim":
                        out = get_unique_path(out_dir / f"{src.stem}_trim{src.suffix}", add_sequence=add_seq)
                        await asyncio.to_thread(
                            self.media_edit_service.trim_audio,
                            src, out,
                            start_time=self.start_input.value or "0",
                            end_time=self.end_input.value or "",
                            fade_in=float(self.fade_in_input.value or "0"),
                            fade_out=float(self.fade_out_input.value or "0"),
                        )
                        last_out = out
                    elif mode == "loudnorm":
                        out = get_unique_path(out_dir / f"{src.stem}_loudnorm{src.suffix}", add_sequence=add_seq)
                        await asyncio.to_thread(
                            self.media_edit_service.normalize_audio,
                            src, out, mode="loudnorm", target_lufs=float(self.lufs_input.value or "-16"),
                        )
                        last_out = out
                    elif mode == "gain":
                        out = get_unique_path(out_dir / f"{src.stem}_gain{src.suffix}", add_sequence=add_seq)
                        await asyncio.to_thread(
                            self.media_edit_service.normalize_audio,
                            src, out, mode="gain", gain_db=float(self.gain_input.value or "0"),
                        )
                        last_out = out

            if last_out is not None:
                self.output_options.set_last_output(last_out)
                self.status_text.value = f"处理完成: {last_out.parent}"
            self._show_snackbar("音频处理完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"音频处理失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.progress_bar.visible = False
            self._refresh_button_state()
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

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.on_back = None
        self.content = None
