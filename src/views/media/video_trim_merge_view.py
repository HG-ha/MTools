# -*- coding: utf-8 -*-
"""视频裁剪与合并视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.media_previewer import open_media_preview
from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    pinned_action_bar,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_output_options_panel,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, FFmpegService
from services.media_edit_service import MediaEditService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files, reveal_in_file_manager


def _fmt_hms(seconds: float) -> str:
    if seconds <= 0:
        return "00:00"
    total_ms = int(round(seconds * 10))
    tenths = total_ms % 10
    whole = total_ms // 10
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    base = f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
    return f"{base}.{tenths}" if tenths else base


class VideoTrimMergeView(ft.Container):
    """视频片段截取、剔除中间片段、多段区间提取与多视频合并视图。"""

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
        self._media_meta_cache: dict[str, dict[str, Any]] = {}
        self._user_manually_picked_mode: bool = False
        self._last_outputs: list[Path] = []
        self.is_processing: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "video_edit"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("视频剪辑", "帧级精准截取片段、剔除中间冗余画面、多区间提取与多视频无缝合并", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择视频文件",
            empty_hint="点击此处选择或直接拖入视频（支持预览时长、单段/多段截取与多视频合并）",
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
                ft.dropdown.Option(key="trim", text="视频片段截取（保留起止区间）"),
                ft.dropdown.Option(key="cut_out", text="剔除中间片段（删掉区间并拼接头尾）"),
                ft.dropdown.Option(key="multi_trim", text="多段区间截取（提取多个时间段）"),
                ft.dropdown.Option(key="merge", text="多段视频合并（按列表顺序拼接）"),
            ],
            dense=True,
            on_select=self._on_mode_select,
        )
        self.cut_mode_dropdown = workspace_dropdown(
            label="截取精度",
            value="accurate",
            options=[
                ft.dropdown.Option(key="accurate", text="帧级精准截取（推荐，毫秒级对齐）"),
                ft.dropdown.Option(key="smart", text="智能截取（关键帧对齐时无损，否则重编码）"),
                ft.dropdown.Option(key="keyframe", text="关键帧流拷贝（不重编码，起点对齐关键帧）"),
            ],
            dense=True,
        )
        self.start_time_input = workspace_text_field(
            label="开始时间（如 00:00:05 或 5.5）",
            value="0",
            dense=True,
        )
        self.end_time_input = workspace_text_field(
            label="结束时间（如 00:01:30，留空到末尾）",
            value="",
            dense=True,
        )
        self.multi_ranges_input = workspace_text_field(
            label="多段截取区间（每行一段：开始 - 结束）",
            hint_text="例如：\n00:03 - 00:08\n00:15 - 00:25\n01:00 - end",
            value="",
            multiline=True,
            min_lines=3,
            max_lines=5,
            visible=False,
        )
        self.merge_multi_switch = workspace_switch(
            label="将截取的多段直接合并为一个视频",
            value=False,
        )
        self.merge_multi_container = ft.Container(content=self.merge_multi_switch, visible=False)

        self.lossless_checkbox = ft.Checkbox(
            label="同规格极速无损合并（规格不一致自动重编码）",
            tooltip="当所有视频编码、分辨率、音轨一致时直接无损流拷贝；不一致时自动重编码对齐",
            value=True,
            visible=False,
        )

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input

        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.preview_output_btn = ft.OutlinedButton(
            "预览结果",
            icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
            visible=False,
            on_click=self._on_preview_last_output,
        )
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
                    self.multi_ranges_input,
                    self.merge_multi_container,
                    self.cut_mode_dropdown,
                    self.lossless_checkbox,
                    ft.Divider(),
                    self.output_options,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=356,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.60,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.preview_output_btn, self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )
        self._apply_mode_visibility()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _apply_mode_visibility(self) -> None:
        mode = self.mode_dropdown.value or "trim"
        is_single_range = mode in ("trim", "cut_out")
        is_multi = mode == "multi_trim"
        is_merge = mode == "merge"

        self.start_time_input.visible = is_single_range
        self.end_time_input.visible = is_single_range
        if mode == "cut_out":
            self.start_time_input.label = "剔除起点（如 00:00:05 或 5）"
            self.end_time_input.label = "剔除终点（必填，如 00:00:12）"
        else:
            self.start_time_input.label = "开始时间（如 00:00:05 或 5.5）"
            self.end_time_input.label = "结束时间（如 00:01:30，留空到末尾）"

        self.multi_ranges_input.visible = is_multi
        self.merge_multi_container.visible = is_multi
        self.cut_mode_dropdown.visible = mode in ("trim", "multi_trim")
        self.lossless_checkbox.visible = is_merge
        self._refresh_button_state()

    def _on_mode_select(self, e) -> None:
        if e is not None:
            self._user_manually_picked_mode = True
        self._apply_mode_visibility()
        self._safe_update()

    def _probe_meta_cached(self, path: Path) -> dict[str, Any]:
        key = str(path)
        cached = self._media_meta_cache.get(key)
        if cached is not None:
            return cached
        try:
            info = self.media_edit_service.probe_media_info(path)
        except Exception:
            info = {}
        self._media_meta_cache[key] = info
        return info

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        was_empty = len(self.selected_files) == 0
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        # 仅在初始空列表一次性拖入多个视频、且用户尚未主动切换模式时自动切至合并模式
        if was_empty and len(self.selected_files) >= 2 and not self._user_manually_picked_mode and self.mode_dropdown.value == "trim":
            self.mode_dropdown.value = "merge"
            self._apply_mode_visibility()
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
        self._last_outputs.clear()
        self.preview_output_btn.visible = False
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

    def _preview_video(self, path: Path) -> None:
        if path.is_file() and self._page:
            open_media_preview(self._page, str(path))

    def _on_preview_last_output(self, e=None) -> None:
        for p in self._last_outputs:
            if p.is_file():
                self._preview_video(p)
                return

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            info = self._probe_meta_cached(p)
            dur = float(info.get("duration") or 0.0)
            vs = (info.get("video_streams") or [{}])[0] if info.get("video_streams") else {}
            meta_parts: list[str] = []
            if dur > 0:
                meta_parts.append(f"时长 {_fmt_hms(dur)} ({dur:.1f}s)")
            if vs.get("width") and vs.get("height"):
                meta_parts.append(f"{vs['width']}×{vs['height']}")
            if vs.get("codec"):
                meta_parts.append(str(vs["codec"]).upper())
            meta_parts.append(sz)

            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.VIDEO_FILE, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                controls=[
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(" · ".join(meta_parts), size=11, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                                icon_size=17,
                                tooltip="软件内预览视频与时间点",
                                on_click=lambda e, fp=p: self._preview_video(fp),
                            ),
                            ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=16, on_click=lambda e, i=idx: self._move_file(i, -1), disabled=idx == 0),
                            ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=16, on_click=lambda e, i=idx: self._move_file(i, 1), disabled=idx == len(self.selected_files) - 1),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=16, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=2,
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
        self.preview_output_btn.visible = False
        self.progress_bar.visible = True
        self.progress_bar.value = None
        self.status_text.value = "正在处理视频..."
        self._safe_update()

        try:
            mode = self.mode_dropdown.value or "trim"
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            cut_mode = self.cut_mode_dropdown.value or "accurate"
            lossless_merge = bool(self.lossless_checkbox.value)
            outputs: list[Path] = []

            if mode == "merge":
                first = self.selected_files[0]
                out_dir = self.output_options.resolve_dir(first)
                out = get_unique_path(out_dir / f"{first.stem}_merged{first.suffix}", add_sequence=add_seq)
                await asyncio.to_thread(self.media_edit_service.merge_videos, self.selected_files, out, lossless=lossless_merge)
                outputs.append(out)
            elif mode == "cut_out":
                for src in self.selected_files:
                    out_dir = self.output_options.resolve_dir(src)
                    out = get_unique_path(out_dir / f"{src.stem}_cutout{src.suffix}", add_sequence=add_seq)
                    await asyncio.to_thread(
                        self.media_edit_service.cut_out_video_segment,
                        src,
                        out,
                        start_time=self.start_time_input.value or "0",
                        end_time=self.end_time_input.value or "",
                        cut_mode=cut_mode,
                    )
                    outputs.append(out)
            elif mode == "multi_trim":
                merge_segs = bool(self.merge_multi_switch.value)
                ranges_txt = self.multi_ranges_input.value or ""
                for src in self.selected_files:
                    out_dir = self.output_options.resolve_dir(src)
                    if merge_segs:
                        target = get_unique_path(out_dir / f"{src.stem}_highlights{src.suffix}", add_sequence=add_seq)
                    else:
                        target = out_dir
                    seg_outs = await asyncio.to_thread(
                        self.media_edit_service.extract_video_segments,
                        src,
                        target,
                        ranges_text=ranges_txt,
                        merge_segments=merge_segs,
                        cut_mode="accurate" if merge_segs else cut_mode,
                    )
                    outputs.extend(seg_outs)
            else:
                # mode == "trim": 支持单视频或批量对所选全部视频截取同一时间区间
                s_val = (self.start_time_input.value or "").strip() or "0"
                e_val = (self.end_time_input.value or "").strip()
                for idx, src in enumerate(self.selected_files, start=1):
                    if len(self.selected_files) > 1:
                        self.status_text.value = f"正在截取 ({idx}/{len(self.selected_files)}): {src.name}..."
                        self._safe_update()
                    out_dir = self.output_options.resolve_dir(src)
                    out = get_unique_path(out_dir / f"{src.stem}_trim{src.suffix}", add_sequence=add_seq)
                    await asyncio.to_thread(
                        self.media_edit_service.trim_video,
                        src,
                        out,
                        start_time=s_val,
                        end_time=e_val,
                        lossless=(cut_mode == "keyframe"),
                        cut_mode=cut_mode,
                    )
                    outputs.append(out)

            if outputs:
                self.output_options.set_last_output(outputs[0])

            self._last_outputs = outputs
            self.preview_output_btn.visible = bool(outputs and outputs[0].is_file())
            if len(outputs) == 1:
                out0 = outputs[0]
                dur_str = ""
                try:
                    out_info = await asyncio.to_thread(self.media_edit_service.probe_media_info, out0)
                    od = float(out_info.get("duration") or 0.0)
                    if od > 0:
                        dur_str = f"（时长 {_fmt_hms(od)} / {od:.2f}s）"
                except Exception:
                    pass
                self.status_text.value = f"已完成: {out0.name}{dur_str}"
                self._show_snackbar(f"已保存: {out0.name}{dur_str}", ft.Colors.GREEN)
            else:
                self.status_text.value = f"已完成 {len(outputs)} 个输出文件 → {out_dir}"
                self._show_snackbar(f"已生成 {len(outputs)} 个剪辑视频", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"视频剪辑处理失败: {exc}")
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
                duration=2800,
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
        self._media_meta_cache.clear()
        self._last_outputs.clear()
        self.on_back = None
        self.content = None
