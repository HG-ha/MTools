# -*- coding: utf-8 -*-
"""CSS Sprite 雪碧图打包与透明图集自动拆图视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import pick_files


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
        self.pad_input = workspace_text_field(label="间距 (px)", value="4", width=90, dense=True)
        self.prefix_input = workspace_text_field(label="CSS 前缀", value="icon", width=95, dense=True)
        self.files_field = workspace_text_field(label="已选图片路径（每行一个）", multiline=True, expand=True)
        self.output_field = workspace_text_field(label="CSS 样式 / Atlas 坐标 / 拆图列表", multiline=True, read_only=True, expand=True)

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.pad_input,
                self.prefix_input,
                ft.OutlinedButton("选图", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=self._on_pick),
                ft.OutlinedButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear),
                ft.FilledButton("开始执行", icon=ft.Icons.GRID_VIEW, on_click=self._on_run),
                ft.OutlinedButton("复制", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                ResizableSplitRow(
                    workspace_panel(self.files_field, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_pack = (self.mode_dropdown.value or "pack") == "pack"
        self.pad_input.visible = is_pack
        self.prefix_input.visible = is_pack
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self._files.extend(valid)
            self.files_field.value = "\n".join(str(p) for p in self._files)
            self._safe_update()

    def _on_clear(self, e=None) -> None:
        self._files.clear()
        self.files_field.value = ""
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
        paths = [Path(ln.strip()) for ln in (self.files_field.value or "").splitlines() if ln.strip()]
        mode = self.mode_dropdown.value or "pack"
        out_root = Path(self.config_service.get_output_dir())
        try:
            if mode == "pack":
                out_img = out_root / "sprite_sheet.png"
                res = await asyncio.to_thread(
                    ImageCreativeService.pack_sprite_sheet,
                    paths,
                    out_img,
                    padding=int((self.pad_input.value or "4").strip()),
                    css_prefix=(self.prefix_input.value or "icon").strip(),
                )
                self.output_field.value = (
                    f"/* 雪碧图已保存: {res['sprite_path']} ({res['width']}x{res['height']}, {res['count']} 张) */\n\n"
                    f"{res['css']}\n\n/* JSON Atlas */\n{json.dumps(res['atlas'], ensure_ascii=False, indent=2)}"
                )
            else:
                if not paths:
                    raise ValueError("请先选择雪碧图集文件")
                out_dir = out_root / f"{paths[0].stem}_sprites"
                res = await asyncio.to_thread(ImageCreativeService.unpack_sprite_sheet, paths[0], out_dir)
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.output_field.value = f"// 执行失败: {exc}"
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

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
