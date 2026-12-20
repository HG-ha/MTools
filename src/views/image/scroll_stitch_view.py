# -*- coding: utf-8 -*-
"""滚动长截图拼接视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    image_canvas,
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
from services import ConfigService
from utils import format_file_size
from utils.file_utils import pick_files, reveal_in_file_manager
from utils.tool_handoff import build_result_handoff_bar


class ScrollStitchView(ft.Container):
    """基于 OpenCV 特征/模板无缝对齐与固定顶底栏自动剔除的长截图拼接工作台。"""

    SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        self.selected_files: list[Path] = []
        self._result_path: Optional[Path] = None
        self.is_processing = False
        self._default_output_dir = self.config_service.get_output_dir() / "scroll_stitch"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "滚动长截图拼接",
            "自动剔除固定顶栏/底栏、多帧去重并平滑羽化接缝，支持纵向长图与横向滚动拼接",
            self._on_back_click,
        )

        self.file_list = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择按滚动顺序排列的多张截图",
            empty_hint="点击选择或拖入 2 张及以上截图（支持上移/下移调整顺序）",
            empty_icon=ft.Icons.VIEW_AGENDA_OUTLINED,
            spacing=6,
        )
        self.count_label = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Button("添加截图", icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, on_click=self._on_select_files),
                            ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                            ft.Container(expand=True),
                            self.count_label,
                        ],
                        spacing=6,
                    ),
                    ft.Container(
                        content=self.file_list,
                        expand=True,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=10,
                        padding=PADDING_SMALL,
                    ),
                ],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

        self.direction_dd = workspace_dropdown(
            label="拼接方向",
            value="vertical",
            options=[
                ft.dropdown.Option(key="vertical", text="纵向滚动长图"),
                ft.dropdown.Option(key="horizontal", text="横向滚动拼接"),
            ],
            dense=True,
        )
        self.crop_sticky_sw = workspace_switch(label="自动剔除固定顶栏 / 底栏", value=True)
        self.feather_input = workspace_text_field(label="接缝羽化像素 (px)", value="24", dense=True, keyboard_type=ft.KeyboardType.NUMBER)

        self.output_panel = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
            subdir="scroll_stitch",
        )

        self.result_img = ft.Image(src="", fit=ft.BoxFit.CONTAIN, visible=False, height=220)
        self.result_meta = ft.Text("等待拼接", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.stitch_btn = ft.FilledButton("开始智能拼接", icon=ft.Icons.AUTO_AWESOME_MOTION, on_click=self._on_stitch)
        self.open_btn = ft.TextButton("打开位置", icon=ft.Icons.FOLDER_OPEN, visible=False, on_click=self._on_reveal_result)

        self.handoff_bar = build_result_handoff_bar(
            self._page,
            source_tool_id="image.scroll_stitch",
            get_files=lambda: [self._result_path] if self._result_path and self._result_path.is_file() else [],
        )

        self.result_img_box = ft.Container(
            content=image_canvas(self.result_img, previewable=True, preview_title="滚动长截图拼接结果"),
            height=220,
            border_radius=8,
            border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
            padding=4,
            visible=False,
        )

        right_pane = workspace_panel(
            ft.Column(
                [
                    self.direction_dd,
                    self.crop_sticky_sw,
                    self.feather_input,
                    self.output_panel,
                    ft.Divider(height=1),
                    self.result_img_box,
                    self.handoff_bar,
                    pinned_action_bar(self.result_meta, [self.open_btn, self.stitch_btn]),
                ],
                spacing=8,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
            width=360,
        )

        self.content = ft.Column(
            [
                header,
                ResizableSplitRow(left=left_pane, right=right_pane, page=self._page, initial_ratio=0.58, min_ratio=0.35, max_ratio=0.78, expand=True),
            ],
            spacing=10,
            expand=True,
        )

    def _safe_update(self) -> None:
        if self._page:
            try:
                self._page.update()
            except Exception:
                pass

    async def _on_select_files(self, e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="按顺序选择要拼接的截图",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp", "tiff", "tif"],
            allow_multiple=True,
        )
        if files:
            self.add_files([Path(f.path) if hasattr(f, "path") else Path(f) for f in files])

    def add_files(self, files: list) -> None:
        for f in files:
            p = Path(f)
            if p.is_file() and p.suffix.lower() in self.SUPPORTED_EXTENSIONS and p not in self.selected_files:
                self.selected_files.append(p)
        self._render_file_list()

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._render_file_list()

    def _move_file(self, idx: int, delta: int) -> None:
        new_idx = idx + delta
        if 0 <= idx < len(self.selected_files) and 0 <= new_idx < len(self.selected_files):
            self.selected_files[idx], self.selected_files[new_idx] = self.selected_files[new_idx], self.selected_files[idx]
            self._render_file_list()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._render_file_list()

    def _render_file_list(self) -> None:
        rows: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            status_pill(f"#{idx + 1}", tone="info"),
                            ft.Image(src=str(p), width=42, height=34, fit=ft.BoxFit.COVER, border_radius=5),
                            ft.Column(
                                [
                                    ft.Text(p.name, size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(format_file_size(p.stat().st_size), size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=15, on_click=lambda e, i=idx: self._move_file(i, -1)),
                            ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=15, on_click=lambda e, i=idx: self._move_file(i, 1)),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=15, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                )
            )
        self.file_list.set_items(rows)
        self.count_label.value = f"已选 {len(self.selected_files)} 张" if self.selected_files else "未选择文件"
        self._safe_update()

    def _resolve_output_dir(self) -> Path:
        if hasattr(self.output_panel, "resolve_dir"):
            return Path(self.output_panel.resolve_dir(self.selected_files[0] if self.selected_files else self._default_output_dir))
        self._default_output_dir.mkdir(parents=True, exist_ok=True)
        return self._default_output_dir

    async def _on_stitch(self, e=None) -> None:
        if len(self.selected_files) < 2:
            self.result_meta.value = "请至少选择 2 张截图"
            self._safe_update()
            return
        self.is_processing = True
        self.stitch_btn.disabled = True
        self.result_meta.value = "正在对齐接缝并拼接..."
        self._safe_update()
        try:
            from services.scroll_stitch_service import ScrollStitchService
            import time

            feather = max(0, min(120, int(self.feather_input.value or 24)))
            out_dir = self._resolve_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"stitched_{int(time.time())}.png"
            res = await asyncio.to_thread(
                ScrollStitchService().stitch_images,
                list(self.selected_files),
                direction=self.direction_dd.value or "vertical",
                crop_sticky=bool(self.crop_sticky_sw.value),
                feather_px=feather,
                output_path=out_path,
            )
            self._result_path = Path(res["output_path"])
            if hasattr(self.output_panel, "set_last_output"):
                self.output_panel.set_last_output(out_dir)
            self.result_img.src = str(self._result_path)
            self.result_img.visible = True
            self.result_img_box.visible = True
            self.open_btn.visible = True
            self.result_meta.value = (
                f"完成：{res['width']}×{res['height']} px · "
                f"{res['frame_count']} 帧 · 剔除顶/底栏 {res.get('sticky_top_px', 0)}/{res.get('sticky_bottom_px', 0)} px"
            )
        except Exception as exc:
            self.result_meta.value = f"拼接失败: {exc}"
        finally:
            self.is_processing = False
            self.stitch_btn.disabled = False
            self._safe_update()

    def _on_reveal_result(self, e=None) -> None:
        if self._result_path and self._result_path.is_file():
            reveal_in_file_manager(self._result_path)

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()
