# -*- coding: utf-8 -*-
"""视频转动图 / 抽帧 / 缩略图墙视图模块。"""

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


class VideoToGifView(ft.Container):
    """视频转 GIF / WebP 动图 / 批量抽帧 / 缩略图预览墙视图类。"""

    SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv"}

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
        self._default_output_dir = self.config_service.get_output_dir() / "video_gif"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("视频转动图", "高质量 GIF / WebP 动图制作、批量抽帧与缩略图预览墙", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择视频文件",
            empty_hint="点击此处选择或直接拖入 MP4 / MOV / MKV 等视频",
            empty_icon=ft.Icons.VIDEO_FILE_OUTLINED,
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
            label="导出模式",
            value="gif",
            options=[
                ft.dropdown.Option(key="gif", text="视频转 GIF 动图（高精度调色板）"),
                ft.dropdown.Option(key="webp", text="视频转 WebP 动图"),
                ft.dropdown.Option(key="frames", text="批量抽帧导出图片"),
                ft.dropdown.Option(key="thumbnail_grid", text="生成缩略图预览墙"),
            ],
            dense=True,
            on_select=self._on_mode_select,
        )
        self.fps_input = workspace_text_field(label="帧率 (FPS)", value="12", dense=True)
        self.width_input = workspace_text_field(label="输出宽度（像素，0 为原宽）", value="480", dense=True)
        self.start_input = workspace_text_field(label="起始时间（可选，如 00:00:05）", value="", dense=True)
        self.duration_input = workspace_text_field(label="持续时长秒数（可选）", value="", dense=True)
        self.grid_cols_input = workspace_text_field(label="预览墙列数", value="4", dense=True)
        self.grid_rows_input = workspace_text_field(label="预览墙行数", value="4", dense=True)

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始生成",
            icon=ft.Icons.GIF_BOX,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.mode_dropdown,
                    self.fps_input,
                    self.width_input,
                    self.start_input,
                    self.duration_input,
                    ft.Row([self.grid_cols_input, self.grid_rows_input], spacing=8),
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
        mode = self.mode_dropdown.value or "gif"
        self.fps_input.visible = mode in ("gif", "webp", "frames")
        self.width_input.visible = mode in ("gif", "webp", "thumbnail_grid")
        self.start_input.visible = mode in ("gif", "webp")
        self.duration_input.visible = mode in ("gif", "webp")
        self.grid_cols_input.visible = mode == "thumbnail_grid"
        self.grid_rows_input.visible = mode == "thumbnail_grid"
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
        self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._refresh_file_list()
            self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.MOVIE, size=18, color=ft.Colors.PRIMARY),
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
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个视频" if self.selected_files else "未选择视频"
        self.process_button.disabled = (not self.selected_files) or self.is_processing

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
        self.status_text.value = "正在处理..."
        self._safe_update()

        try:
            mode = self.mode_dropdown.value or "gif"
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            fps = float((self.fps_input.value or "12").strip() or "12")
            width = int((self.width_input.value or "480").strip() or "480")
            last_target: Optional[Path] = None

            for src in self.selected_files:
                out_dir = self.output_options.resolve_dir(src)
                last_target = out_dir
                if mode == "gif":
                    out = get_unique_path(out_dir / f"{src.stem}.gif", add_sequence=add_seq)
                    await asyncio.to_thread(
                        self.media_edit_service.video_to_gif,
                        src, out, fps=int(fps), width=width,
                        start_time=self.start_input.value or "",
                        duration=self.duration_input.value or "",
                    )
                    last_target = out
                elif mode == "webp":
                    out = get_unique_path(out_dir / f"{src.stem}.webp", add_sequence=add_seq)
                    await asyncio.to_thread(
                        self.media_edit_service.video_to_webp,
                        src, out, fps=int(fps), width=width,
                        start_time=self.start_input.value or "",
                        duration=self.duration_input.value or "",
                    )
                    last_target = out
                elif mode == "frames":
                    frame_dir = out_dir / f"{src.stem}_frames"
                    await asyncio.to_thread(self.media_edit_service.extract_frames, src, frame_dir, fps=fps)
                    last_target = frame_dir
                elif mode == "thumbnail_grid":
                    cols = int((self.grid_cols_input.value or "4").strip() or "4")
                    rows = int((self.grid_rows_input.value or "4").strip() or "4")
                    out = get_unique_path(out_dir / f"{src.stem}_grid.jpg", add_sequence=add_seq)
                    await asyncio.to_thread(
                        self.media_edit_service.create_thumbnail_grid,
                        src, out, cols=cols, rows=rows, tile_width=max(120, width),
                    )
                    last_target = out

            if last_target is not None:
                self.output_options.set_last_output(last_target)
                self.status_text.value = f"已完成，输出至: {last_target}"
            self._show_snackbar("处理完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"视频转动图/抽帧失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.progress_bar.visible = False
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

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.on_back = None
        self.content = None
