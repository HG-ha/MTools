# -*- coding: utf-8 -*-
"""CSV / TSV / JSON / Markdown / SQL 表格数据转换工具视图模块。"""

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
from utils.file_utils import pick_files, save_file


class CsvToolView(ft.Container):
    """CSV / TSV / JSON / Markdown 表格 / SQL INSERT 转换与清洗视图。"""

    SUPPORTED_EXTENSIONS = {".csv", ".tsv", ".json", ".md"}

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
            "CSV 表格",
            "CSV / TSV / JSON / Markdown 表格 / SQL INSERT 互转，支持去重、去空白与按列排序",
            self._on_back_click,
        )

        self.src_dropdown = workspace_dropdown(
            label="源格式",
            value="csv",
            width=140,
            dense=True,
            options=[
                ft.dropdown.Option(key="csv", text="CSV"),
                ft.dropdown.Option(key="tsv", text="TSV"),
                ft.dropdown.Option(key="json", text="JSON"),
                ft.dropdown.Option(key="markdown", text="Markdown"),
            ],
            on_select=lambda e: self._convert(),
        )
        self.dst_dropdown = workspace_dropdown(
            label="目标格式",
            value="markdown",
            width=180,
            dense=True,
            options=[
                ft.dropdown.Option(key="json", text="JSON 数组"),
                ft.dropdown.Option(key="markdown", text="Markdown 表格"),
                ft.dropdown.Option(key="sql", text="SQL INSERT"),
                ft.dropdown.Option(key="csv", text="CSV"),
                ft.dropdown.Option(key="tsv", text="TSV"),
            ],
            on_select=lambda e: self._convert(),
        )
        self.delim_dropdown = workspace_dropdown(
            label="分隔符",
            value=",",
            width=135,
            dense=True,
            options=[
                ft.dropdown.Option(key=",", text="逗号 (,)"),
                ft.dropdown.Option(key=";", text="分号 (;)"),
                ft.dropdown.Option(key="\t", text="Tab"),
            ],
            on_select=lambda e: self._convert(),
        )
        self.table_input = workspace_text_field(
            label="SQL 表名",
            value="",
            hint_text="users",
            width=130,
            dense=True,
            on_change=lambda e: self._convert(),
        )
        self.sort_col_input = workspace_text_field(
            label="按列名排序",
            value="",
            width=130,
            dense=True,
            on_change=lambda e: self._convert(),
        )
        self.trim_cb = ft.Checkbox(label="去首尾空白", value=True, on_change=lambda e: self._convert())
        self.dedup_cb = ft.Checkbox(label="去除重复行", value=False, on_change=lambda e: self._convert())

        self.input_field = workspace_text_field(
            label="输入表格数据（支持拖入 .csv/.tsv/.json）",
            value="",
            hint_text="粘贴 CSV / TSV / JSON / Markdown 表格数据...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._convert(),
        )
        self.output_field = workspace_text_field(
            label="转换结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.src_dropdown,
                self.dst_dropdown,
                self.delim_dropdown,
                self.table_input,
                self.sort_col_input,
                ft.Container(self.trim_cb, width=116),
                ft.Container(self.dedup_cb, width=116),
                ft.OutlinedButton("导入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("转换", icon=ft.Icons.SWAP_HORIZ, on_click=lambda e: self._convert()),
                ft.OutlinedButton("导出", icon=ft.Icons.SAVE_ALT, on_click=self._on_save),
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
                    workspace_panel(self.input_field, expand=True),
                    workspace_panel(self.output_field, expand=True),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _convert(self) -> None:
        raw = self.input_field.value or ""
        if not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            self.output_field.value = self.service.csv_convert(
                raw,
                source_format=self.src_dropdown.value or "csv",
                target_format=self.dst_dropdown.value or "json",
                delimiter=self.delim_dropdown.value or ",",
                table_name=(self.table_input.value or "").strip() or "my_table",
                trim=bool(self.trim_cb.value),
                dedup=bool(self.dedup_cb.value),
                sort_col=(self.sort_col_input.value or "").strip(),
            )
        except Exception as exc:
            self.output_field.value = f"// 转换失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        fp = valid[0]
        ext = fp.suffix.lower()
        self.input_field.value = fp.read_text(encoding="utf-8-sig", errors="replace")
        if ext == ".tsv":
            self.src_dropdown.value = "tsv"
        elif ext == ".json":
            self.src_dropdown.value = "json"
        elif ext == ".md":
            self.src_dropdown.value = "markdown"
        else:
            self.src_dropdown.value = "csv"
        self._convert()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择表格数据文件", allowed_extensions=["csv", "tsv", "json", "md"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_save(self, e=None) -> None:
        if not self.output_field.value:
            return
        dst = self.dst_dropdown.value or "txt"
        ext = {"markdown": "md", "sql": "sql", "json": "json", "csv": "csv", "tsv": "tsv"}.get(dst, "txt")
        path = await save_file(self._page, dialog_title="导出结果", file_name=f"converted.{ext}", allowed_extensions=[ext])
        if path:
            Path(path).write_text(self.output_field.value, encoding="utf-8")
            self._page.show_dialog(ft.SnackBar(ft.Text(f"已保存到 {path}"), duration=2000))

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
