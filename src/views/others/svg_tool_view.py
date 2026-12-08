# -*- coding: utf-8 -*-
"""SVG 压缩优化与 Web Data URI / JSX 转换工具视图模块。"""

from __future__ import annotations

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
from services import ConfigService
from services.project_svg_service import SvgToolService
from utils.file_utils import pick_files, save_file


class SvgToolView(ft.Container):
    """纯 Python SVG 压缩优化、结构/色板检查及 Data URI / CSS / JSX 代码生成视图。"""

    SUPPORTED_EXTENSIONS = {".svg"}

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self.service = SvgToolService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "SVG 压缩",
            "清理注释与编辑器冗余元数据、收敛坐标精度，并生成 Data URI / CSS / React JSX",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="输出视图",
            value="optimize",
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="optimize", text="压缩优化 SVG"),
                ft.dropdown.Option(key="snippets", text="Data URI / CSS / JSX"),
                ft.dropdown.Option(key="inspect", text="结构与色板分析"),
            ],
            on_select=lambda e: self._process(),
        )
        self.precision_dropdown = workspace_dropdown(
            label="小数精度",
            value="2",
            width=115,
            dense=True,
            options=[ft.dropdown.Option(key=str(i), text=f"{i} 位") for i in range(0, 5)],
            on_select=lambda e: self._process(),
        )
        self.rm_comments_cb = ft.Checkbox(label="移除注释", value=True, on_change=lambda e: self._process())
        self.rm_meta_cb = ft.Checkbox(label="移除元数据", value=True, on_change=lambda e: self._process())
        self.rm_empty_g_cb = ft.Checkbox(label="移除空 <g>", value=True, on_change=lambda e: self._process())

        self.input_field = workspace_text_field(
            label="SVG 源码输入（支持拖入 .svg 文件）",
            value="",
            hint_text="粘贴 <svg>...</svg> 源码，或点击「打开 SVG」...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._process(),
        )
        self.output_field = workspace_text_field(
            label="输出结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )
        self.summary_label = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.precision_dropdown,
                ft.Container(self.rm_comments_cb, width=106),
                ft.Container(self.rm_meta_cb, width=120),
                ft.Container(self.rm_empty_g_cb, width=116),
                ft.OutlinedButton("打开 SVG", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("处理", icon=ft.Icons.COMPRESS, on_click=lambda e: self._process()),
                ft.OutlinedButton("大图预览", icon=ft.Icons.ZOOM_IN_ROUNDED, on_click=self._on_preview_svg),
                ft.OutlinedButton("导出 SVG", icon=ft.Icons.SAVE_ALT, on_click=self._on_save),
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
                self.summary_label,
                ResizableSplitRow(
                    workspace_panel(self.input_field, expand=True),
                    workspace_panel(self.output_field, expand=True),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_preview_svg(self, e: ft.ControlEvent) -> None:
        mode = self.mode_dropdown.value or "optimize"
        candidate = (self.output_field.value or "").strip() if mode == "optimize" else ""
        if "<svg" not in candidate.lower():
            candidate = (self.input_field.value or "").strip()
        if "<svg" not in candidate.lower():
            self._page.show_dialog(ft.SnackBar(ft.Text("请先粘贴或打开有效的 SVG 源码"), duration=2000))
            return
        from components.media_previewer import open_svg_preview
        open_svg_preview(self._page, candidate, title="SVG 矢量预览")

    def _process(self) -> None:
        raw = self.input_field.value or ""
        if not raw.strip():
            self.summary_label.value = ""
            self.output_field.value = ""
            self._safe_update()
            return
        mode = self.mode_dropdown.value or "optimize"
        try:
            if mode == "optimize":
                res = self.service.optimize_svg(
                    raw,
                    precision=int(self.precision_dropdown.value or "2"),
                    remove_comments=bool(self.rm_comments_cb.value),
                    remove_metadata=bool(self.rm_meta_cb.value),
                    remove_empty_groups=bool(self.rm_empty_g_cb.value),
                    minify_whitespace=True,
                )
                self.summary_label.value = (
                    f"原始体积: {res['original_bytes']} B  →  压缩后: {res['optimized_bytes']} B  "
                    f"(减少 {res['saved_bytes']} B, {res['saved_percent']}%)"
                )
                self.output_field.value = res["optimized"]
            elif mode == "snippets":
                res = self.service.svg_to_web_snippets(raw)
                self.summary_label.value = "已生成 UTF-8 Data URI、Base64 Data URI、CSS background 与 React JSX"
                self.output_field.value = (
                    f"=== Data URI (UTF-8) ===\n{res['data_uri_utf8']}\n\n"
                    f"=== Data URI (Base64) ===\n{res['data_uri_base64']}\n\n"
                    f"=== CSS Background ===\n{res['css_background']}\n\n"
                    f"=== React JSX ===\n{res['jsx_snippet']}"
                )
            elif mode == "inspect":
                res = self.service.inspect_svg(raw)
                self.summary_label.value = f"总节点数: {res['total_elements']}  |  颜色数: {len(res['colors'])}"
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.summary_label.value = f"解析失败: {exc}"
            self.output_field.value = f"// 错误: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")
        self._process()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 SVG 文件", allowed_extensions=["svg"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_save(self, e=None) -> None:
        if not self.output_field.value:
            return
        path = await save_file(self._page, dialog_title="导出 SVG", file_name="optimized.svg", allowed_extensions=["svg"])
        if path:
            res = self.service.optimize_svg(self.input_field.value or "")
            Path(path).write_text(res["optimized"], encoding="utf-8")
            self._page.show_dialog(ft.SnackBar(ft.Text(f"已保存到 {path}"), duration=2000))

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
