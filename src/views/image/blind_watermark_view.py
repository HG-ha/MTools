# -*- coding: utf-8 -*-
"""频域隐形盲水印嵌入与提取视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import get_unique_path, pick_files


class BlindWatermarkView(ft.Container):
    """基于 8x8 DCT 频域系数调制嵌入与提取肉眼不可见的版权盲水印。"""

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
        header = tool_header("隐形水印", "将不可见版权文本嵌入图片 DCT 频域并支持无原图提取验证", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="embed",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option(key="embed", text="嵌入盲水印"),
                ft.dropdown.Option(key="extract", text="提取盲水印"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.img_input = workspace_text_field(label="图片路径", hint_text="选择或拖入图片", expand=True, dense=True)
        self.wm_text_input = workspace_text_field(label="水印文本", value="", hint_text="最多 120 字节", width=250, dense=True)
        self.strength_input = workspace_text_field(label="强度 (10-60)", value="28", width=130, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "执行结果",
            empty_icon=ft.Icons.VERIFIED_USER_OUTLINED,
            empty_title="选择图片嵌入或提取隐形水印",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.mode_dropdown,
                    self.img_input,
                    ft.OutlinedButton("选择图片", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.wm_text_input,
                    self.strength_input,
                    ft.FilledButton("执行", icon=ft.Icons.VERIFIED_USER, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                self.result_panel,
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        is_embed = (self.mode_dropdown.value or "embed") == "embed"
        self.wm_text_input.visible = is_embed
        self.strength_input.visible = is_embed
        self.output_bar.visible = is_embed
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.img_input.value = str(valid[0])
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择图片", allowed_extensions=["png", "jpg", "jpeg", "bmp", "webp"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_img = (self.img_input.value or "").strip()
        if not raw_img:
            self.result_panel.set_message("请先选择或拖入图片文件", tone="info")
            self._safe_update()
            return
        try:
            src = Path(raw_img)
            if not src.is_file():
                self.result_panel.set_message(f"图片文件不存在: {src}", tone="error")
                self._safe_update()
                return
            mode = self.mode_dropdown.value or "embed"
            if mode == "embed":
                if not (self.wm_text_input.value or "").strip():
                    self.result_panel.set_message("请输入要嵌入的隐形水印文本", tone="info")
                    self._safe_update()
                    return
                out_dir = self.output_bar.resolve_dir(src)
                out = get_unique_path(out_dir / f"{src.stem}_blind_wm.png")
                res = await asyncio.to_thread(
                    ImageProService.embed_blind_watermark,
                    src,
                    out,
                    self.wm_text_input.value or "",
                    float((self.strength_input.value or "28").strip() or "28"),
                )
                self.output_bar.set_last_output(out)
                self.result_panel.set_dict_result(res, badge="水印嵌入完成", output_path=out)
            else:
                res = await asyncio.to_thread(ImageProService.extract_blind_watermark, src)
                self.result_panel.set_dict_result(res, badge="水印提取完成")
        except Exception as exc:
            self.result_panel.set_message(f"执行失败: {exc}", tone="error")
        self._safe_update()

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
