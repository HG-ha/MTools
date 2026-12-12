# -*- coding: utf-8 -*-
"""CSS Sprite 雪碧图打包与透明图集自动拆图视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    StructuredResultPanel,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import get_unique_path, pick_files


class SpriteSheetView(ft.Container):
    """多图标紧凑打包为 CSS Sprite 雪碧图并生成 CSS/JSON 坐标，或自动拆分游戏/UI 透明图集。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: Optional[ImageService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.image_service = image_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._files: list[Path] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "CSS 雪碧图",
            "多张小图自动打包为紧凑 PNG 雪碧图并输出 CSS/JSON Atlas，或按透明连通域自动拆成独立 PNG",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="pack",
            width=230,
            dense=True,
            options=[
                ft.dropdown.Option(key="pack", text="多图打包为雪碧图 + CSS"),
                ft.dropdown.Option(key="unpack", text="图集连通域自动拆图"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.pad_input = workspace_text_field(label="间距 (px)", value="4", width=98, dense=True)
        self.prefix_input = workspace_text_field(label="CSS 前缀", value="icon", width=108, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.files_list = FileWorkspaceColumn(
            on_empty_click=self._on_pick,
            empty_title="选择小图标或图集图片",
            empty_hint="点击选择或直接拖入多张图片",
            empty_icon=ft.Icons.GRID_VIEW_OUTLINED,
            spacing=4,
        )
        self.result_panel = StructuredResultPanel(
            "打包 / 拆图结果",
            empty_icon=ft.Icons.GRID_ON_OUTLINED,
            empty_title="执行后显示雪碧图坐标与文件列表",
            expand=1,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.pad_input,
                self.prefix_input,
                ft.OutlinedButton("选图", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=self._on_pick),
                ft.OutlinedButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear),
                ft.FilledButton("开始执行", icon=ft.Icons.GRID_VIEW, on_click=self._on_run),
                ft.OutlinedButton("复制 CSS", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                self.output_bar,
                ResizableSplitRow(
                    workspace_panel(self.files_list, expand=1),
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.44,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        is_pack = (self.mode_dropdown.value or "pack") == "pack"
        self.pad_input.visible = is_pack
        self.prefix_input.visible = is_pack
        self._safe_update()

    def _refresh_files_ui(self) -> None:
        self.files_list.set_items([
            result_list_tile(
                p.name,
                index=idx,
                subtitle=str(p.parent),
                trailing=[
                    ft.IconButton(
                        icon=ft.Icons.CLOSE_ROUNDED,
                        icon_size=14,
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="移除",
                        on_click=lambda _, i=idx - 1: self._remove_at(i),
                    )
                ],
            )
            for idx, p in enumerate(self._files, 1)
        ])

    def _remove_at(self, idx: int) -> None:
        if 0 <= idx < len(self._files):
            self._files.pop(idx)
            self._refresh_files_ui()
            self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self._files.extend(valid)
            self._refresh_files_ui()
            self._safe_update()

    def _on_clear(self, e=None) -> None:
        self._files.clear()
        self._refresh_files_ui()
        self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择小图标或雪碧图",
            allowed_extensions=["png", "jpg", "jpeg", "webp"],
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(p.path) for p in picked])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        paths = list(self._files)
        mode = self.mode_dropdown.value or "pack"
        if not paths:
            self.result_panel.set_message("请先选择或拖入图片文件", tone="info")
            self._safe_update()
            return
        out_root = self.output_bar.resolve_dir(paths[0])
        try:
            if mode == "pack":
                out_img = get_unique_path(out_root / "sprite_sheet.png")
                res = await asyncio.to_thread(
                    ImageCreativeService.pack_sprite_sheet,
                    paths,
                    out_img,
                    padding=int((self.pad_input.value or "4").strip()),
                    css_prefix=(self.prefix_input.value or "icon").strip(),
                )
                self.output_bar.set_last_output(out_img)
                atlas = res.get("atlas") or {}
                atlas_tiles = [
                    result_list_tile(
                        name,
                        index=idx,
                        meta=f"x={rect.get('x', 0)}, y={rect.get('y', 0)} · {rect.get('w', 0)}×{rect.get('h', 0)}",
                        copy_value=f".{(self.prefix_input.value or 'icon').strip()}-{name}",
                    )
                    for idx, (name, rect) in enumerate(atlas.items(), 1)
                    if isinstance(rect, dict)
                ]
                self.result_panel.set_dict_result(
                    {"output_path": res["sprite_path"], "width": res["width"], "height": res["height"], "count": res["count"]},
                    badge="打包完成",
                    output_path=out_img,
                    extra_sections=[
                        ft.Text(f"图块坐标 ({len(atlas_tiles)})", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Column(atlas_tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                    ],
                )
                self.result_panel.raw_text = res.get("css") or self.result_panel.raw_text
            else:
                out_dir = out_root / f"{paths[0].stem}_sprites"
                res = await asyncio.to_thread(ImageCreativeService.unpack_sprite_sheet, paths[0], out_dir)
                self.output_bar.set_last_output(out_dir)
                self.result_panel.set_dict_result(res, badge="拆图完成", output_path=out_dir)
        except Exception as exc:
            self.result_panel.set_message(f"执行失败: {exc}", tone="error")
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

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
