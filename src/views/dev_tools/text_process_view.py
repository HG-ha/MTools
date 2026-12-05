# -*- coding: utf-8 -*-
"""文本批处理、统计与命名风格转换工具视图模块。"""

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
from services.dev_data_service import DevDataService
from utils.file_utils import pick_files


class TextProcessView(ft.Container):
    """文本行处理（去重/排序/编号/合并）、字符与字数统计、代码命名风格转换视图。"""

    SUPPORTED_EXTENSIONS = {".txt", ".md", ".log", ".csv", ".py", ".ts", ".js", ".json"}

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
            "文本处理",
            "文本去重/排序/加前后缀/合并单行、字数中文统计，以及 camelCase / snake_case 批量转换",
            self._on_back_click,
        )

        self.input_field = workspace_text_field(
            label="输入文本（每行一条）",
            value="",
            hint_text="粘贴待处理文本或标识符（每行一条）...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._refresh_stats(),
        )
        self.output_field = workspace_text_field(
            label="处理结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )
        self.stats_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.op_dropdown = workspace_dropdown(
            label="行处理操作",
            value="dedup",
            width=180,
            dense=True,
            options=[
                ft.dropdown.Option(key="dedup", text="按行去重"),
                ft.dropdown.Option(key="sort_asc", text="字典序升序"),
                ft.dropdown.Option(key="sort_desc", text="字典序降序"),
                ft.dropdown.Option(key="sort_natural", text="自然数字排序"),
                ft.dropdown.Option(key="remove_empty", text="去除空行"),
                ft.dropdown.Option(key="trim_lines", text="去除首尾空白"),
                ft.dropdown.Option(key="add_line_numbers", text="添加行号"),
                ft.dropdown.Option(key="reverse", text="行序反转"),
                ft.dropdown.Option(key="add_affix", text="批量加前后缀"),
                ft.dropdown.Option(key="join_lines", text="合并为单行"),
            ],
            on_select=lambda e: self._on_op_change(),
        )
        self.case_dropdown = workspace_dropdown(
            label="命名风格",
            value="camel",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option(key="camel", text="camelCase"),
                ft.dropdown.Option(key="pascal", text="PascalCase"),
                ft.dropdown.Option(key="snake", text="snake_case"),
                ft.dropdown.Option(key="kebab", text="kebab-case"),
                ft.dropdown.Option(key="constant", text="CONSTANT_CASE"),
                ft.dropdown.Option(key="title", text="Title Case"),
                ft.dropdown.Option(key="dot", text="dot.case"),
                ft.dropdown.Option(key="path", text="path/case"),
            ],
            on_select=lambda e: self._convert_case(),
        )
        self.prefix_input = workspace_text_field(label="前缀", value="", width=90, dense=True, visible=False)
        self.suffix_input = workspace_text_field(label="后缀", value="", width=90, dense=True, visible=False)
        self.join_sep_input = workspace_text_field(label="拼接分隔符", value=", ", width=110, dense=True, visible=False)

        actions_row = ft.Row(
            controls=[
                self.op_dropdown,
                self.prefix_input,
                self.suffix_input,
                self.join_sep_input,
                ft.FilledButton("执行处理", icon=ft.Icons.PLAY_ARROW, on_click=lambda e: self._apply_op(self.op_dropdown.value or "dedup")),
                ft.OutlinedButton("导入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.OutlinedButton("结果→输入", icon=ft.Icons.ARROW_BACK, on_click=self._use_output_as_input),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        case_row = ft.Row(
            controls=[
                self.case_dropdown,
                ft.OutlinedButton("转为所选命名", icon=ft.Icons.TEXT_FIELDS, on_click=lambda e: self._convert_case()),
                self.stats_text,
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                actions_row,
                case_row,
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

    def _on_op_change(self) -> None:
        op = self.op_dropdown.value or "dedup"
        self.prefix_input.visible = op == "add_affix"
        self.suffix_input.visible = op == "add_affix"
        self.join_sep_input.visible = op == "join_lines"
        if (self.input_field.value or "").strip():
            self._apply_op(op)
        else:
            self._safe_update()

    def _refresh_stats(self) -> None:
        st = self.service.text_stats(self.input_field.value or "")
        self.stats_text.value = (
            f"字符: {st['chars']} (不含空格 {st['chars_no_space']})  |  "
            f"UTF-8 字节: {st['bytes_utf8']}  |  行数: {st['lines']} (非空 {st['non_empty_lines']})  |  "
            f"词数: {st['words']}  |  汉字: {st['cjk_chars']}"
        )
        self._safe_update()

    def _apply_op(self, op: str) -> None:
        try:
            self.output_field.value = self.service.process_text(
                self.input_field.value or "",
                [op],
                prefix=self.prefix_input.value or "",
                suffix=self.suffix_input.value or "",
                separator=self.join_sep_input.value or ", ",
            )
        except Exception as exc:
            self.output_field.value = f"// 处理失败: {exc}"
        self._safe_update()

    def _convert_case(self) -> None:
        try:
            self.output_field.value = self.service.convert_case(
                self.input_field.value or "",
                self.case_dropdown.value or "camel",
            )
        except Exception as exc:
            self.output_field.value = f"// 转换失败: {exc}"
        self._safe_update()

    def _use_output_as_input(self, e=None) -> None:
        if self.output_field.value:
            self.input_field.value = self.output_field.value
            self._refresh_stats()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")
        self._refresh_stats()
        self._apply_op("dedup")

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择文本文件")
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
