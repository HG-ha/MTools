# -*- coding: utf-8 -*-
"""视频裁剪与合并视图模块。"""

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
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_edit_service import MediaEditService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class VideoTrimMergeView(ft.Container):
    """视频裁剪与多段合并视图类。"""

    SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".ts"}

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
        self._default_output_dir = self.config_service.get_output_dir() / "video_edit"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("视频剪辑", "支持无损快速截取片段与多段视频无缝拼接", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择视频文件",
            empty_hint="点击此处选择或直接拖入视频（拖入多个视频将自动切至合并模式）",
            empty_icon=ft.Icons.MOVIE_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择视频", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择视频", icon=ft.Icons.VIDEO_FILE, on_click=self._on_select_files),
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
                ft.dropdown.Option(key="trim", text="视频片段截取"),
                ft.dropdown.Option(key="merge", text="多段视频合并"),
            ],
            dense=True,
            on_select=self._on_mode_select,
        )
        self.start_time_input = workspace_text_field(
            label="开始时间（如 00:00:05 或 5）",
            value="0",
            dense=True,
        )
        self.end_time_input = workspace_text_field(
            label="结束时间（如 00:01:30，留空到末尾）",
            value="",
            dense=True,
        )
        self.lossless_checkbox = ft.Checkbox(
            label="无损流拷贝（不重编码）",
            tooltip="极速无损拷贝不重编码；多段拼接编码不一致时请取消勾选",
            value=True,
        )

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
                    self.start_time_input,
                    self.end_time_input,
                    self.lossless_checkbox,
                    ft.Divider(),
                    ft.Row([self.output_dir_input, self.browse_dir_btn], spacing=4),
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

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_mode_select(self, e) -> None:
        is_trim = (self.mode_dropdown.value or "trim") == "trim"
        self.start_time_input.visible = is_trim
        self.end_time_input.visible = is_trim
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
        if len(self.selected_files) >= 2 and self.mode_dropdown.value == "trim":
            self.mode_dropdown.value = "merge"
            self._on_mode_select(None)
        self._refresh_file_list()
        self._refresh_button_state()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(
            self._page,
            dialog_title="选择视频文件",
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

    def _move_file(self, idx: int, delta: int) -> None:
        target = idx + delta
        if 0 <= target < len(self.selected_files):
            self.selected_files[idx], self.selected_files[target] = (
                self.selected_files[target],
                self.selected_files[idx],
            )
            self._refresh_file_list()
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
                            ft.Icon(ft.Icons.VIDEO_FILE, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                controls=[
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=16, on_click=lambda e, i=idx: self._move_file(i, -1), disabled=idx == 0),
                            ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=16, on_click=lambda e, i=idx: self._move_file(i, 1), disabled=idx == len(self.selected_files) - 1),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=16, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=4,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个视频" if self.selected_files else "未选择视频"

    def _refresh_button_state(self) -> None:
        mode = self.mode_dropdown.value or "trim"
        ready = len(self.selected_files) >= 2 if mode == "merge" else len(self.selected_files) >= 1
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
        self.status_text.value = "正在处理视频..."
        self._safe_update()

        try:
            mode = self.mode_dropdown.value or "trim"
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            lossless = bool(self.lossless_checkbox.value)
            first = self.selected_files[0]

            if mode == "merge":
                out = get_unique_path(out_dir / f"{first.stem}_merged{first.suffix}", add_sequence=add_seq)
                await asyncio.to_thread(self.media_edit_service.merge_videos, self.selected_files, out, lossless=lossless)
            else:
                out = get_unique_path(out_dir / f"{first.stem}_trim{first.suffix}", add_sequence=add_seq)
                await asyncio.to_thread(
                    self.media_edit_service.trim_video,
                    first,
                    out,
                    start_time=self.start_time_input.value or "0",
                    end_time=self.end_time_input.value or "",
                    lossless=lossless,
                )

            self.status_text.value = f"已完成: {out}"
            self._show_snackbar(f"已保存: {out.name}", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"视频裁剪/合并失败: {exc}")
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
