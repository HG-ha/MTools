# -*- coding: utf-8 -*-
"""JSON 查询 / 对比 / Schema 工具视图模块。"""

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
from services.dev_data_service import DevDataService
from utils.file_utils import pick_files
from utils.tool_handoff import build_handoff_menu


class JsonQueryDiffView(ft.Container):
    """JSONPath 查询、结构对比、扁平化与 JSON Schema 推导视图。"""

    SUPPORTED_EXTENSIONS = {".json"}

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
        self.service = DevDataService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "JSON 对比",
            "JSONPath 表达式查询、语义结构 Diff、扁平/反扁平与 JSON Schema 推导",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="query",
            width=175,
            dense=True,
            options=[
                ft.dropdown.Option(key="query", text="JSONPath 查询"),
                ft.dropdown.Option(key="diff", text="JSON 结构对比"),
                ft.dropdown.Option(key="flatten", text="扁平化 (Flatten)"),
                ft.dropdown.Option(key="unflatten", text="反扁平化 (Unflatten)"),
                ft.dropdown.Option(key="schema", text="生成 JSON Schema"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.expr_input = workspace_text_field(
            label="JSONPath 表达式 / 分隔符",
            value="",
            hint_text="如 $.items[*].name（输入即时过滤）",
            width=215,
            dense=True,
            on_change=lambda e: self._run(),
            on_submit=lambda e: self._run(),
        )

        self.left_input = workspace_text_field(
            label="JSON 输入（或对比左侧）",
            value="",
            hint_text="粘贴 JSON 或点击「打开 JSON」导入...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.right_input = workspace_text_field(
            label="对比右侧 JSON",
            value="",
            hint_text="粘贴右侧 JSON 进行语义 Diff...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.right_panel = workspace_panel(self.right_input, expand=True)
        self.right_panel.visible = False

        self.output_field = workspace_text_field(
            label="输出结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.expr_input,
                ft.OutlinedButton("打开 JSON", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("执行", icon=ft.Icons.PLAY_ARROW, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
                build_handoff_menu(
                    self._page,
                    lambda: self.output_field.value or "",
                    [
                        ("dev.mermaid_table", "发送到 Mermaid / 表格转换"),
                        ("dev.json_to_code", "发送到 JSON 转代码模型"),
                        ("others.data_chart", "发送到表格统计与图表生成"),
                        ("dev.llm_token", "发送到 LLM Token 估算"),
                    ],
                ),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.main_split = ResizableSplitRow(
            workspace_panel(self.left_input, expand=True),
            ResizableSplitRow(
                self.right_panel,
                workspace_panel(self.output_field, expand=True),
                page=self._page,
                initial_ratio=0.5,
            ),
            page=self._page,
            initial_ratio=0.5,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                self.main_split,
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "query"
        is_diff = mode == "diff"
        self.right_panel.visible = is_diff
        self.main_split.initial_ratio = 0.34 if is_diff else 0.5
        self.main_split.set_ratio(self.main_split.initial_ratio, notify=False)
        self.expr_input.visible = mode in ("query", "flatten", "unflatten")
        if mode == "query":
            self.expr_input.label = "JSONPath 表达式"
            self.expr_input.hint_text = "如 $..id / $.items[*].name"
            if self.expr_input.value == ".":
                self.expr_input.value = ""
        elif mode in ("flatten", "unflatten"):
            self.expr_input.label = "键分隔符（默认 .）"
            self.expr_input.hint_text = "."
            if (self.expr_input.value or "").startswith("$"):
                self.expr_input.value = ""
        self._run()

    def _run(self) -> None:
        mode = self.mode_dropdown.value or "query"
        left_raw = self.left_input.value or ""
        if not left_raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if mode == "query":
                res = self.service.json_path_query(left_raw, self.expr_input.value or "$")
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            elif mode == "diff":
                res = self.service.json_semantic_diff(left_raw, self.right_input.value or "{}")
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            elif mode == "flatten":
                sep = self.expr_input.value or "."
                res = self.service.json_flatten(left_raw, separator=sep)
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            elif mode == "unflatten":
                sep = self.expr_input.value or "."
                res = self.service.json_unflatten(left_raw, separator=sep)
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            elif mode == "schema":
                res = self.service.json_to_schema(left_raw, title="Root")
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.output_field.value = f"// 执行失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.left_input.value = valid[0].read_text(encoding="utf-8", errors="replace")
        if len(valid) > 1:
            self.right_input.value = valid[1].read_text(encoding="utf-8", errors="replace")
            self.mode_dropdown.value = "diff"
            self.right_panel.visible = True
            self.main_split.initial_ratio = 0.34
            self.main_split.set_ratio(0.34, notify=False)
        self._run()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 JSON 文件", allowed_extensions=["json"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("结果已复制到剪贴板"), duration=2000))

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
