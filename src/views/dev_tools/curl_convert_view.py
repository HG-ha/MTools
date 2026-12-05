# -*- coding: utf-8 -*-
"""cURL ↔ 代码互转工具视图模块。"""

from __future__ import annotations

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
from services.dev_extra_service import DevExtraService


class CurlConvertView(ft.Container):
    """cURL 命令转各语言 HTTP 客户端代码视图类。"""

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
        self.dev_service = DevExtraService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("cURL 转代码", "将浏览器/接口文档复制的 cURL 一键转为 Python / JS / Go 代码", self._on_back_click)

        self.target_dropdown = workspace_dropdown(
            label="目标代码",
            value="python_httpx",
            width=220,
            dense=True,
            options=[
                ft.dropdown.Option(key="python_httpx", text="Python (httpx)"),
                ft.dropdown.Option(key="python_requests", text="Python (requests)"),
                ft.dropdown.Option(key="js_fetch", text="JavaScript (fetch)"),
                ft.dropdown.Option(key="js_axios", text="JavaScript (axios)"),
                ft.dropdown.Option(key="go_http", text="Go (net/http)"),
                ft.dropdown.Option(key="curl", text="规范化 cURL"),
            ],
            on_select=lambda e: self._convert(),
        )
        self.curl_input = workspace_text_field(
            label="cURL 命令输入",
            value="",
            hint_text='粘贴 cURL 命令，例如 curl -X POST "https://api.example.com/v1/items" ...',
            multiline=True,
            min_lines=16,
            expand=True,
            on_change=lambda e: self._convert(),
        )
        self.code_output = workspace_text_field(
            label="转换结果",
            multiline=True,
            min_lines=16,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.target_dropdown,
                ft.FilledButton("立即转换", icon=ft.Icons.SWAP_HORIZ, on_click=lambda e: self._convert()),
                ft.OutlinedButton("复制代码", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                    workspace_panel(self.curl_input, expand=True),
                    workspace_panel(self.code_output, expand=True),
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _convert(self) -> None:
        raw = self.curl_input.value or ""
        if not raw.strip():
            self.code_output.value = ""
            self._safe_update()
            return
        try:
            self.code_output.value = self.dev_service.curl_to_code(
                raw,
                target=self.target_dropdown.value or "python_httpx",
            )
        except Exception as exc:
            self.code_output.value = f"# 转换失败: {exc}"
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.code_output.value:
            await ft.Clipboard().set(self.code_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
