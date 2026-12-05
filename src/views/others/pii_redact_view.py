# -*- coding: utf-8 -*-
"""敏感信息一键脱敏（PII Redactor）视图模块。"""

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
from services.others_pro_service import OthersProService
from utils.file_utils import pick_files
from utils.tool_handoff import build_handoff_menu


class PiiRedactView(ft.Container):
    """自动识别并打码手机号、身份证、银行卡、邮箱、IP、JWT 与 API Key，安全分享日志或提问 AI。"""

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("信息脱敏", "自动打码或占位替换手机号/身份证/邮箱/IP/API Key/JWT/数据库密码，安全发给 AI 或同事", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="脱敏方式",
            value="mask",
            width=215,
            dense=True,
            options=[
                ft.dropdown.Option(key="mask", text="星号局部掩码 (***)"),
                ft.dropdown.Option(key="placeholder", text="语义占位符 ([PHONE])"),
            ],
            on_select=lambda e: self._redact(),
        )
        self.summary_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.input_field = workspace_text_field(
            label="原始文本 / 日志",
            value="",
            hint_text="粘贴包含手机号、邮箱、身份证、IP、API Key 等待脱敏文本...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._redact(),
        )
        self.output_field = workspace_text_field(label="脱敏后安全文本", multiline=True, min_lines=14, read_only=True, expand=True)

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.mode_dropdown,
                    ft.OutlinedButton("导入文本", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                    ft.FilledButton("一键脱敏", icon=ft.Icons.PRIVACY_TIP, on_click=lambda e: self._redact()),
                    ft.OutlinedButton("复制安全文本", icon=ft.Icons.COPY, on_click=self._on_copy),
                    build_handoff_menu(
                        self._page,
                        lambda: self.output_field.value or "",
                        [
                            ("dev.llm_token", "发送到 Token 工具"),
                            ("dev.log_analyzer", "发送到 日志分析"),
                            ("dev.text_diff", "发送到 文本对比"),
                            ("others.snippet_vault", "发送到 代码片段"),
                        ],
                    ),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.summary_text,
                ResizableSplitRow(
                    workspace_panel(self.input_field, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _redact(self) -> None:
        raw = self.input_field.value or ""
        if not raw.strip():
            self.output_field.value = ""
            self.summary_text.value = ""
            self._safe_update()
            return
        res = OthersProService.redact_pii(raw, mode=self.mode_dropdown.value or "mask")
        self.output_field.value = res["redacted"]
        detail = "  ".join(f"{k}:{v}" for k, v in res["counts"].items()) or "未检出敏感项"
        self.summary_text.value = f"共脱敏 {res['total_redacted']} 处  |  分类: {detail}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")[:300_000]
            self._redact()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择文本或日志文件")
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("脱敏文本已复制"), duration=2000))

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
