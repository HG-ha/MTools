# -*- coding: utf-8 -*-
"""媒体信息查看 (ffprobe) 与元数据/封面编辑视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import ResizableSplitRow, pinned_action_bar, tool_header, workspace_panel, workspace_text_field
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_edit_service import MediaEditService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import pick_files


class MediaInfoView(ft.Container):
    """媒体流信息探测与标签编辑视图类。"""

    SUPPORTED_EXTENSIONS = {
        ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".ts",
        ".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma",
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
        self.current_file: Optional[Path] = None
        self.cover_file: Optional[Path] = None
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("媒体信息", "ffprobe 音视频流详情分析、ID3/容器元数据与封面编辑", self._on_back_click)

        self.file_label = ft.Text("未选择媒体文件", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.info_field = workspace_text_field(
            label="媒体流详细信息",
            hint_text="点击「选择媒体文件」或直接拖入音视频文件，将使用 ffprobe 解析编码、码率、流详情与标签...",
            multiline=True,
            min_lines=16,
            expand=True,
            read_only=True,
        )

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择媒体文件", icon=ft.Icons.PERM_MEDIA, on_click=self._on_select_file),
                        ft.OutlinedButton("复制详情", icon=ft.Icons.COPY, on_click=self._on_copy_info),
                    ],
                    spacing=PADDING_SMALL,
                ),
                self.info_field,
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.title_input = workspace_text_field(label="标题 (title)", dense=True)
        self.artist_input = workspace_text_field(label="艺术家 / 作者 (artist)", dense=True)
        self.album_input = workspace_text_field(label="专辑 (album)", dense=True)
        self.comment_input = workspace_text_field(label="备注 (comment)", dense=True)
        self.cover_label = ft.Text("封面: 未选择", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.save_meta_btn = ft.FilledButton(
            "导出带新标签文件",
            icon=ft.Icons.SAVE,
            on_click=self._on_save_metadata,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("元数据 / 封面编辑（无损拷贝）", size=14, weight=ft.FontWeight.W_600),
                    self.title_input,
                    self.artist_input,
                    self.album_input,
                    self.comment_input,
                    ft.Row(
                        controls=[
                            ft.OutlinedButton("选择封面图", icon=ft.Icons.IMAGE, on_click=self._on_pick_cover),
                            self.cover_label,
                        ],
                        spacing=8,
                    ),
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=330,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.44,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.file_label, [self.save_meta_btn]),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.current_file = valid[0]
        self._load_probe()

    def _load_probe(self) -> None:
        if not self.current_file:
            return
        try:
            info = self.media_edit_service.probe_media_info(self.current_file)
            self.file_label.value = f"{self.current_file.name} ({format_file_size(info['size_bytes'])})"
            summary = {
                "文件": info["name"],
                "封装格式": info["format_long_name"] or info["format_name"],
                "时长(秒)": info["duration"],
                "总码率(bps)": info["bit_rate"],
                "标签": info["tags"],
                "视频流": info["video_streams"],
                "音频流": info["audio_streams"],
                "字幕流": info["subtitle_streams"],
            }
            self.info_field.value = json.dumps(summary, ensure_ascii=False, indent=2)
            tags = info["tags"]
            self.title_input.value = str(tags.get("title") or tags.get("TITLE") or "")
            self.artist_input.value = str(tags.get("artist") or tags.get("ARTIST") or "")
            self.album_input.value = str(tags.get("album") or tags.get("ALBUM") or "")
            self.comment_input.value = str(tags.get("comment") or tags.get("COMMENT") or "")
            self.save_meta_btn.disabled = False
        except Exception as exc:
            self.info_field.value = f"探测失败: {exc}"
            self.save_meta_btn.disabled = True
        self._safe_update()

    async def _on_select_file(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择媒体文件", allowed_extensions=exts)
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_pick_cover(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择封面图片", allowed_extensions=["jpg", "jpeg", "png"])
        if picked:
            self.cover_file = Path(picked[0].path)
            self.cover_label.value = self.cover_file.name
            self._safe_update()

    async def _on_copy_info(self, e=None) -> None:
        if self.info_field.value:
            await ft.Clipboard().set(self.info_field.value)
            self._show_snackbar("已复制媒体信息", ft.Colors.GREEN)

    async def _on_save_metadata(self, e=None) -> None:
        if not self.current_file:
            return
        self.save_meta_btn.disabled = True
        self._safe_update()
        try:
            out_dir = self.config_service.get_output_dir() / "media_tags"
            out_dir.mkdir(parents=True, exist_ok=True)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            out = get_unique_path(out_dir / f"{self.current_file.stem}_tagged{self.current_file.suffix}", add_sequence=add_seq)
            meta = {
                "title": self.title_input.value or "",
                "artist": self.artist_input.value or "",
                "album": self.album_input.value or "",
                "comment": self.comment_input.value or "",
            }
            await asyncio.to_thread(
                self.media_edit_service.update_media_metadata,
                self.current_file, out, meta, self.cover_file,
            )
            self._show_snackbar(f"已保存: {out.name}", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"保存媒体标签失败: {exc}")
            self._show_snackbar(f"保存失败: {exc}", ft.Colors.ERROR)
        finally:
            self.save_meta_btn.disabled = False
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
        self.current_file = None
        self.cover_file = None
        self.on_back = None
        self.content = None
