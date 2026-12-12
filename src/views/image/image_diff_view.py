# -*- coding: utf-8 -*-
"""图片像素差异对比视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    metric_card,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_pro_service import ImageProService
from utils.file_utils import get_unique_path, pick_files


class ImageDiffView(ft.Container):
    """两张图片像素级差异对比，计算 PSNR/相似度并输出高亮/热力/三栏对比图。"""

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
        header = tool_header("图片对比", "比较两张图片像素级差异，统计 PSNR 与变化占比并生成差异高亮图", self._on_back_click)
        self.img_a_input = workspace_text_field(label="基准图片 A 路径", expand=True, dense=True)
        self.img_b_input = workspace_text_field(label="对比图片 B 路径", expand=True, dense=True)
        self.mode_dropdown = workspace_dropdown(
            label="输出样式",
            value="highlight",
            width=160,
            dense=True,
            options=[
                ft.dropdown.Option(key="highlight", text="红色高亮差异"),
                ft.dropdown.Option(key="heatmap", text="热力图 (Heatmap)"),
                ft.dropdown.Option(key="side_by_side", text="三栏对比拼图"),
            ],
        )
        self.thresh_input = workspace_text_field(label="敏感阈值 (0-255)", value="15", width=130, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "对比指标",
            empty_icon=ft.Icons.COMPARE,
            empty_title="选择两张图片开始对比",
            expand=1,
        )
        self.preview_panel = WorkspacePreviewPanel(
            "差异预览图",
            empty_icon=ft.Icons.IMAGE_SEARCH,
            empty_title="暂无差异预览",
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.img_a_input,
                    ft.OutlinedButton("选图 A", icon=ft.Icons.IMAGE, on_click=lambda e: self._page.run_task(self._pick, True)),
                    self.img_b_input,
                    ft.OutlinedButton("选图 B", icon=ft.Icons.IMAGE_OUTLINED, on_click=lambda e: self._page.run_task(self._pick, False)),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.mode_dropdown,
                    self.thresh_input,
                    ft.FilledButton("开始对比", icon=ft.Icons.COMPARE, on_click=self._on_compare),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                ResizableSplitRow(
                    self.result_panel,
                    self.preview_panel,
                    page=self._page,
                    initial_ratio=0.45,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def add_files(self, files: list[Path]) -> None:
        imgs = [Path(f) for f in files if Path(f).is_file()]
        if len(imgs) >= 2:
            self.img_a_input.value = str(imgs[0])
            self.img_b_input.value = str(imgs[1])
        elif len(imgs) == 1:
            if not (self.img_a_input.value or "").strip():
                self.img_a_input.value = str(imgs[0])
            else:
                self.img_b_input.value = str(imgs[0])
        self._safe_update()

    async def _pick(self, is_a: bool) -> None:
        picked = await pick_files(self._page, dialog_title="选择图片", allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"])
        if picked:
            (self.img_a_input if is_a else self.img_b_input).value = picked[0].path
            self._safe_update()

    def _on_compare(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._compare_async)

    async def _compare_async(self) -> None:
        raw_a = (self.img_a_input.value or "").strip()
        raw_b = (self.img_b_input.value or "").strip()
        if not raw_a or not raw_b:
            self.result_panel.set_message("请先选择基准图片 A 和对比图片 B", tone="info")
            self._safe_update()
            return
        try:
            pa = Path(raw_a)
            pb = Path(raw_b)
            if not pa.is_file() or not pb.is_file():
                self.result_panel.set_message("图片路径不存在或不是有效文件，请检查输入", tone="error")
                self._safe_update()
                return
            out_dir = self.output_bar.resolve_dir(pa)
            out = get_unique_path(out_dir / f"diff_{pa.stem}_vs_{pb.stem}.png")
            res = await asyncio.to_thread(
                ImageProService.compare_images,
                pa,
                pb,
                out,
                self.mode_dropdown.value or "highlight",
                int((self.thresh_input.value or "15").strip() or "15"),
            )
            self.output_bar.set_last_output(out)
            sim = res.get("similarity_percent", res.get("similarity", "-"))
            psnr = res.get("psnr", "-")
            diff_pct = res.get("diff_percent", res.get("changed_percent", "-"))
            cards = ft.Row(
                [
                    metric_card("相似度", f"{sim}%" if isinstance(sim, (int, float)) else str(sim), accent_color=ft.Colors.PRIMARY, min_width=115),
                    metric_card("PSNR", f"{psnr} dB" if isinstance(psnr, (int, float)) else str(psnr), min_width=115),
                    metric_card("变化占比", f"{diff_pct}%" if isinstance(diff_pct, (int, float)) else str(diff_pct), min_width=115),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            self.result_panel.set_dict_result(res, badge="对比完成", output_path=out, extra_sections=[cards])
            self.preview_panel.set_image(str(out), meta=out.name)
        except Exception as exc:
            self.result_panel.set_message(f"对比失败: {exc}", tone="error")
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
