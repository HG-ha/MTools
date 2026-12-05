# -*- coding: utf-8 -*-
"""Mermaid 图表生成与表格 / HTML-Markdown 互转工坊视图模块。"""

from __future__ import annotations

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
from services.dev_binary_git_service import DevBinaryGitService
from utils.tool_handoff import build_handoff_menu


class MermaidTableView(ft.Container):
    """SQL DDL/JSON 一键生成 Mermaid ER/类图，以及 Excel/CSV/Markdown/HTML/LaTeX 表格与 HTML→MD 互转。"""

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
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        self.mode_dropdown = workspace_dropdown(
            label="工坊模式",
            value="ddl_er",
            width=285,
            dense=True,
            options=[
                ft.dropdown.Option(key="ddl_er", text="SQL DDL → Mermaid ER 图"),
                ft.dropdown.Option(key="json_class", text="JSON → Mermaid 类图"),
                ft.dropdown.Option(key="table_md", text="表格 → Markdown 表格"),
                ft.dropdown.Option(key="table_html", text="表格 → HTML <table>"),
                ft.dropdown.Option(key="table_latex", text="表格 → LaTeX 表格"),
                ft.dropdown.Option(key="html_md", text="HTML 富文本 → Markdown"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )

        self.input_field = workspace_text_field(
            label="源输入 (SQL DDL / JSON / Excel TSV / HTML)",
            value="",
            hint_text="粘贴 SQL DDL、JSON、表格文本或 HTML 源码...",
            multiline=True,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.output_field = workspace_text_field(
            label="生成结果",
            multiline=True,
            read_only=True,
            expand=True,
        )

        handoff_btn = build_handoff_menu(
            self._page,
            lambda: self.output_field.value or "",
            [
                ("dev.markdown_viewer", "发送到 Markdown 编辑器"),
                ("dev.web_css_tool", "发送到 前端工具"),
            ],
        )
        header = tool_header(
            "Mermaid 表格",
            "从 SQL DDL / JSON 一键推导 Mermaid ER/类图；支持 Excel/CSV/Markdown/HTML/LaTeX 表格与 HTML→MD",
            self._on_back_click,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                ft.FilledButton("转换生成", icon=ft.Icons.SCHEMA, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
                handoff_btn,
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
                    workspace_panel(self.input_field, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        self._run()

    def _run(self) -> None:
        m = self.mode_dropdown.value or "ddl_er"
        raw = self.input_field.value or ""
        if not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if m == "ddl_er":
                self.output_field.value = DevBinaryGitService.ddl_to_mermaid_er(raw)
            elif m == "json_class":
                self.output_field.value = DevBinaryGitService.json_to_mermaid_class(raw)
            elif m == "table_md":
                self.output_field.value = DevBinaryGitService.convert_table_text(raw, "markdown")
            elif m == "table_html":
                self.output_field.value = DevBinaryGitService.convert_table_text(raw, "html")
            elif m == "table_latex":
                self.output_field.value = DevBinaryGitService.convert_table_text(raw, "latex")
            else:
                self.output_field.value = DevBinaryGitService.html_to_markdown(raw)
        except Exception as exc:
            self.output_field.value = f"// 转换失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")[:200_000]
            self._run()

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("结果已复制"), duration=2000))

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
