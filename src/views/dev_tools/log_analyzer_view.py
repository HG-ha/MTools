# -*- coding: utf-8 -*-
"""日志分析与 JSONL 过滤视图模块。"""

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
from services.dev_ops_service import DevOpsService
from utils.file_utils import pick_files


class LogAnalyzerView(ft.Container):
    """按日志级别统计、正则/关键字过滤、聚合高频报错并自动提取 JSONL 字段。"""

    SUPPORTED_EXTENSIONS = {".log", ".txt", ".jsonl", ".ndjson"}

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
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "日志分析",
            "拖入 .log / .jsonl 按级别统计分布、正则筛选日志行、聚合高频错误与展开结构化字段",
            self._on_back_click,
        )

        self.level_dropdown = workspace_dropdown(
            label="级别过滤",
            value="ALL",
            width=130,
            dense=True,
            options=[ft.dropdown.Option(key=k, text=k) for k in ("ALL", "ERROR", "WARN", "INFO", "DEBUG")],
            on_select=lambda e: self._analyze(),
        )
        self.kw_input = workspace_text_field(
            label="关键字或正则表达式",
            value="",
            width=240,
            dense=True,
            on_change=lambda e: self._analyze(),
        )
        self.regex_cb = ft.Checkbox(label="正则", value=False, on_change=lambda e: self._analyze())
        self.summary_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.log_input = workspace_text_field(
            label="原始日志 / JSONL（支持拖入 .log/.jsonl）",
            value="",
            hint_text="粘贴日志内容或点击「导入日志」...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._analyze(),
        )
        self.result_output = workspace_text_field(
            label="过滤后日志与高频错误汇总",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.level_dropdown,
                self.kw_input,
                ft.Container(self.regex_cb, width=84),
                ft.OutlinedButton("导入日志", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("分析", icon=ft.Icons.ANALYTICS, on_click=lambda e: self._analyze()),
                ft.OutlinedButton("复制筛选结果", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                self.summary_text,
                ResizableSplitRow(
                    workspace_panel(self.log_input, expand=1),
                    workspace_panel(self.result_output, expand=1),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _analyze(self) -> None:
        raw = self.log_input.value or ""
        if not raw.strip():
            self.summary_text.value = ""
            self.result_output.value = ""
            self._safe_update()
            return
        try:
            res = DevOpsService.analyze_logs(
                raw,
                keyword=self.kw_input.value or "",
                use_regex=bool(self.regex_cb.value),
                level_filter=self.level_dropdown.value or "ALL",
            )
            lvl_str = "  ".join(f"{k}:{v}" for k, v in res["levels"].items())
            self.summary_text.value = f"总行数: {res['total_lines']}  |  命中: {res['matched_count']}  |  级别分布: {lvl_str}"
            sections = ["=== 命中日志 ===", "\n".join(res["matched_lines"])]
            if res["top_errors"]:
                sections.append("\n=== 高频报错 Top ===")
                for e in res["top_errors"]:
                    sections.append(f"[{e['count']}次] {e['message']}")
            if res["is_jsonl"]:
                sections.append(f"\n=== JSONL 字段 ({', '.join(res['jsonl_columns'])}) ===")
                sections.append(json.dumps(res["jsonl_preview"][:10], ensure_ascii=False, indent=2))
            self.result_output.value = "\n".join(sections)
        except Exception as exc:
            self.result_output.value = f"// 分析失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        self.log_input.value = valid[0].read_text(encoding="utf-8", errors="replace")[:500_000]
        self._analyze()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择日志文件", allowed_extensions=["log", "txt", "jsonl", "ndjson"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.result_output.value:
            await ft.Clipboard().set(self.result_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("分析结果已复制"), duration=2000))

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
