# -*- coding: utf-8 -*-
"""社交媒体尺寸预设裁剪 / 一维条形码 / ASCII 字符画视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from constants.fonts import MONO_FONT_FAMILY
from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import get_unique_path, pick_files


class SocialAsciiView(ft.Container):
    """社媒尺寸预设裁剪（小红书/公众号/B站/头像/壁纸）、Code128/Code39 条形码与图片转 ASCII 字符画。"""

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("社媒裁剪", "一键裁剪小红书/公众号/B站尺寸、生成 Code128/39 条形码与图片转 ASCII 字符画", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="social",
            width=185,
            dense=True,
            options=[
                ft.dropdown.Option(key="social", text="社媒尺寸预设裁剪"),
                ft.dropdown.Option(key="barcode", text="一维条形码生成"),
                ft.dropdown.Option(key="ascii", text="图片转 ASCII 字符画"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.preset_dropdown = workspace_dropdown(
            label="社媒尺寸预设",
            value="xiaohongshu_3_4",
            width=215,
            dense=True,
            options=[ft.dropdown.Option(key=k, text=v[2]) for k, v in ImageProService.SOCIAL_PRESETS.items()],
        )
        self.fit_dropdown = workspace_dropdown(
            label="适配方式",
            value="cover",
            width=135,
            dense=True,
            options=[ft.dropdown.Option(key="cover", text="居中裁剪"), ft.dropdown.Option(key="contain", text="留白填充")],
        )
        self.barcode_type = workspace_dropdown(
            label="码制",
            value="code128",
            width=145,
            dense=True,
            visible=False,
            options=[ft.dropdown.Option(key="code128", text="Code 128"), ft.dropdown.Option(key="code39", text="Code 39")],
        )
        self.img_or_text_input = workspace_text_field(
            label="图片路径（支持拖入）",
            value="",
            hint_text="拖入或选择要裁剪的图片文件...",
            expand=True,
            dense=True,
        )
        self.pick_btn = ft.OutlinedButton("选择图片", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "处理结果",
            empty_icon=ft.Icons.IMAGE_ASPECT_RATIO_OUTLINED,
            empty_title="选择图片或输入条形码内容",
            expand=2,
        )
        self.preview_panel = WorkspacePreviewPanel(
            "图片预览",
            empty_icon=ft.Icons.CROP_ORIGINAL,
            empty_title="暂无预览",
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.mode_dropdown,
                    self.preset_dropdown,
                    self.fit_dropdown,
                    self.barcode_type,
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.img_or_text_input,
                    self.pick_btn,
                    ft.FilledButton("执行", icon=ft.Icons.PLAY_ARROW, on_click=self._on_run),
                    ft.OutlinedButton("复制", icon=ft.Icons.COPY, on_click=self._on_copy),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                ResizableSplitRow(
                    self.result_panel,
                    self.preview_panel,
                    page=self._page,
                    initial_ratio=0.55,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "social"
        self.preset_dropdown.visible = mode == "social"
        self.fit_dropdown.visible = mode == "social"
        self.barcode_type.visible = mode == "barcode"
        self.pick_btn.visible = mode in ("social", "ascii")
        self.output_bar.visible = mode in ("social", "barcode")
        if mode == "barcode":
            self.img_or_text_input.label = "条形码内容"
            self.img_or_text_input.hint_text = "输入条形码编码内容（如 MTOOLS-2026）"
        elif mode == "ascii":
            self.img_or_text_input.label = "图片路径（支持拖入）"
            self.img_or_text_input.hint_text = "拖入或选择要转为 ASCII 字符画的图片..."
        else:
            self.img_or_text_input.label = "图片路径（支持拖入）"
            self.img_or_text_input.hint_text = "拖入或选择要裁剪的图片文件..."
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.img_or_text_input.value = str(valid[0])
            if (self.mode_dropdown.value or "social") == "barcode":
                self.mode_dropdown.value = "social"
                self._on_mode_change()
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择图片", allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        mode = self.mode_dropdown.value or "social"
        raw = (self.img_or_text_input.value or "").strip()
        if not raw:
            self.result_panel.set_message("请先输入条形码内容" if mode == "barcode" else "请先选择或拖入图片文件", tone="info")
            self._safe_update()
            return
        try:
            if mode == "social":
                src = Path(raw)
                preset = self.preset_dropdown.value or "xiaohongshu_3_4"
                out_dir = self.output_bar.resolve_dir(src)
                out = get_unique_path(out_dir / f"{src.stem}_{preset}.png")
                res = await asyncio.to_thread(ImageProService.social_crop, src, out, preset, self.fit_dropdown.value or "cover")
                self.output_bar.set_last_output(out)
                self.result_panel.set_dict_result(res, badge="裁剪完成", output_path=out)
                self.preview_panel.set_image(str(out), meta=out.name)
            elif mode == "barcode":
                out_dir = self.output_bar.resolve_dir()
                out = get_unique_path(out_dir / f"barcode_{self.barcode_type.value}.png")
                await asyncio.to_thread(ImageProService.generate_barcode, raw, out, self.barcode_type.value or "code128")
                self.output_bar.set_last_output(out)
                self.result_panel.set_dict_result({"output_path": str(out), "format": self.barcode_type.value, "text": raw}, badge="条形码已生成", output_path=out)
                self.preview_panel.set_image(str(out), meta=out.name)
            else:
                art = await asyncio.to_thread(ImageProService.image_to_ascii, Path(raw), 72)
                self.result_panel.set_sections(
                    [ft.Text(art, size=10, font_family=MONO_FONT_FAMILY, selectable=True)],
                    raw_text=art,
                    badge="ASCII 已生成",
                )
                self.preview_panel.clear()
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
