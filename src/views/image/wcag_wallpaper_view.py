# -*- coding: utf-8 -*-
"""WCAG 无障碍配色对比度检测与 4K 程序化壁纸生成器视图模块。"""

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
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import get_unique_path


class WcagWallpaperView(ft.Container):
    """校验前景/背景 WCAG AA/AAA 对比度并自动推荐合规色；离线生成 Mesh/Low-Poly/极光/颗粒壁纸。"""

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
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "配色与壁纸",
            "实时评估文本/背景色 WCAG AA/AAA 无障碍对比度并推荐合规色，离线生成弥散渐变/极光/低多边形高清壁纸",
            self._on_back_click,
        )

        # WCAG controls
        self.fg_input = workspace_text_field(label="前景色 HEX", value="#E2E8F0", width=135, dense=True, on_change=lambda e: self._check_wcag())
        self.bg_input = workspace_text_field(label="背景色 HEX", value="#1E293B", width=135, dense=True, on_change=lambda e: self._check_wcag())
        self.sample_box = ft.Container(
            padding=14,
            border_radius=10,
            bgcolor="#1E293B",
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Text("无障碍文本对比度实时预览 AaBbCc 123", size=16, weight=ft.FontWeight.W_600, color="#E2E8F0"),
        )
        self.wcag_panel = StructuredResultPanel(
            "WCAG 2.1 评估详情",
            empty_icon=ft.Icons.CONTRAST,
            empty_title="输入前景与背景 HEX 色值",
            empty_hint="实时计算对比度并评估正文/大字 AA 与 AAA 等级",
            expand=True,
        )

        # Wallpaper controls
        self.style_dropdown = workspace_dropdown(
            label="壁纸风格",
            value="mesh",
            width=155,
            dense=True,
            options=[
                ft.dropdown.Option(key="mesh", text="Mesh 弥散渐变"),
                ft.dropdown.Option(key="aurora", text="极光波纹 (Aurora)"),
                ft.dropdown.Option(key="lowpoly", text="Low-Poly 几何晶体"),
                ft.dropdown.Option(key="grain", text="胶片颗粒渐变"),
            ],
        )
        self.res_dropdown = workspace_dropdown(
            label="分辨率",
            value="1920x1080",
            width=175,
            dense=True,
            options=[
                ft.dropdown.Option(key="1920x1080", text="1080P (1920×1080)"),
                ft.dropdown.Option(key="2560x1440", text="2K (2560×1440)"),
                ft.dropdown.Option(key="3840x2160", text="4K (3840×2160)"),
                ft.dropdown.Option(key="1290x2796", text="手机竖屏 (1290×2796)"),
            ],
        )
        self.colors_input = workspace_text_field(
            label="色板 HEX（逗号分隔）",
            value="#0F172A,#4F46E5,#EC4899,#06B6D4",
            width=265,
            dense=True,
        )
        self.seed_input = workspace_text_field(label="种子", value="42", width=88, dense=True)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=False)
        self.wp_status = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.wp_preview = WorkspacePreviewPanel(
            "壁纸预览",
            empty_icon=ft.Icons.WALLPAPER_OUTLINED,
            empty_title="暂无壁纸预览",
            expand=True,
        )

        left_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("WCAG 2.1 无障碍配色对比度", weight=ft.FontWeight.W_600),
                    ft.Row(
                        [
                            self.fg_input,
                            self.bg_input,
                            ft.OutlinedButton("互换前背景", icon=ft.Icons.SWAP_HORIZ, on_click=self._swap_colors),
                        ],
                        spacing=PADDING_SMALL,
                        run_spacing=PADDING_SMALL,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.sample_box,
                    self.wcag_panel,
                ],
                expand=True,
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=1,
        )
        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("程序化 4K 壁纸生成器", weight=ft.FontWeight.W_600),
                    ft.Row(
                        [
                            self.style_dropdown,
                            self.res_dropdown,
                            self.seed_input,
                        ],
                        spacing=PADDING_SMALL,
                        run_spacing=PADDING_SMALL,
                        wrap=True,
                    ),
                    ft.Row(
                        [
                            self.colors_input,
                            ft.FilledButton("生成壁纸", icon=ft.Icons.WALLPAPER, on_click=self._on_gen_wp),
                        ],
                        spacing=PADDING_SMALL,
                        run_spacing=PADDING_SMALL,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.output_bar,
                    self.wp_status,
                    self.wp_preview,
                ],
                expand=True,
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_panel,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=10,
        )
        self._check_wcag()

    def _swap_colors(self, e=None) -> None:
        self.fg_input.value, self.bg_input.value = self.bg_input.value, self.fg_input.value
        self._check_wcag()

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    def _check_wcag(self) -> None:
        try:
            res = ImageCreativeService.check_wcag_contrast(self.fg_input.value or "#FFFFFF", self.bg_input.value or "#000000")
            self.sample_box.bgcolor = res["bg"]
            if isinstance(self.sample_box.content, ft.Text):
                self.sample_box.content.color = res["fg"]
            ratio = res.get("contrast_ratio", 0)
            aa_n = bool(res.get("aa_normal"))
            aa_l = bool(res.get("aa_large"))
            aaa_n = bool(res.get("aaa_normal"))
            aaa_l = bool(res.get("aaa_large"))
            sug = str(res.get("suggested_aa_fg", ""))
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            kpis = ft.Row(
                [
                    metric_card("对比度", f"{ratio} : 1", accent_color=ft.Colors.GREEN if aa_n else ft.Colors.AMBER, min_width=130),
                    metric_card("综合等级", "AAA" if aaa_n else ("AA" if aa_n else ("AA 大字" if aa_l else "未达标")), min_width=115),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            pills = ft.Row(
                [
                    status_pill(f"正文 AA (≥4.5) · {'通过' if aa_n else '未过'}", tone="ok" if aa_n else "error"),
                    status_pill(f"大字 AA (≥3.0) · {'通过' if aa_l else '未过'}", tone="ok" if aa_l else "error"),
                    status_pill(f"正文 AAA (≥7.0) · {'通过' if aaa_n else '未过'}", tone="ok" if aaa_n else "warn"),
                    status_pill(f"大字 AAA (≥4.5) · {'通过' if aaa_l else '未过'}", tone="ok" if aaa_l else "warn"),
                ],
                spacing=6,
                run_spacing=6,
                wrap=True,
            )
            rows = [
                kv_row("当前前景色", str(res["fg"]), label_width=105, on_copy=lambda _, v=str(res["fg"]): self._page.run_task(self._copy_text, v)),
                kv_row("当前背景色", str(res["bg"]), label_width=105, on_copy=lambda _, v=str(res["bg"]): self._page.run_task(self._copy_text, v)),
                kv_row("推荐 AA 前景色", sug, label_width=105, on_copy=lambda _, v=sug: self._page.run_task(self._copy_text, v)),
            ]
            self.wcag_panel.set_sections([kpis, pills, ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.wcag_panel.set_message(f"校验失败: {exc}", tone="error")
        self._safe_update()

    def _on_gen_wp(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._gen_wp_async)

    async def _gen_wp_async(self) -> None:
        self.wp_status.value = "正在渲染壁纸..."
        self._safe_update()
        try:
            w_str, h_str = (self.res_dropdown.value or "1920x1080").split("x")
            cols = [c.strip() for c in (self.colors_input.value or "").split(",") if c.strip()]
            style = self.style_dropdown.value or "mesh"
            seed = int((self.seed_input.value or "42").strip())
            out_dir = self.output_bar.resolve_dir()
            out = get_unique_path(out_dir / f"wallpaper_{style}_{seed}.png")
            res = await asyncio.to_thread(
                ImageCreativeService.generate_wallpaper,
                out,
                style=style,
                width=int(w_str),
                height=int(h_str),
                colors=cols,
                seed=seed,
            )
            self.output_bar.set_last_output(out)
            self.wp_status.value = f"已保存: {res['output_path']}"
            self.wp_preview.set_image(res["output_path"], meta=f"{res['width']}×{res['height']}")
        except Exception as exc:
            self.wp_status.value = f"生成失败: {exc}"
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
