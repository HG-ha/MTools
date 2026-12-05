# -*- coding: utf-8 -*-
"""JSON → 代码模型生成器视图模块。"""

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
from services.dev_extra_service import DevExtraService
from utils.file_utils import pick_files


class JsonToCodeView(ft.Container):
    """JSON 转 TypeScript / Python / Go / Java 数据模型视图类。"""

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
        self.dev_service = DevExtraService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("JSON 转代码", "粘贴 JSON 一键生成 TypeScript / Python / Go / Java 类型定义", self._on_back_click)

        self.target_dropdown = workspace_dropdown(
            label="目标语言",
            value="typescript",
            width=220,
            dense=True,
            options=[
                ft.dropdown.Option(key="typescript", text="TypeScript Interface"),
                ft.dropdown.Option(key="python_pydantic", text="Python Pydantic v2"),
                ft.dropdown.Option(key="python_dataclass", text="Python Dataclass"),
                ft.dropdown.Option(key="go", text="Go Struct"),
                ft.dropdown.Option(key="java", text="Java POJO"),
            ],
            on_select=lambda e: self._generate(),
        )
        self.root_name_input = workspace_text_field(
            label="根类名", value="", hint_text="Root", width=150, dense=True, on_change=lambda e: self._generate(),
        )

        self.json_input = workspace_text_field(
            label="JSON 输入（支持拖入 .json）",
            value="",
            hint_text="粘贴 JSON 内容或拖入 .json 文件...",
            multiline=True,
            min_lines=16,
            expand=True,
            on_change=lambda e: self._generate(),
        )
        self.code_output = workspace_text_field(
            label="生成的模型代码",
            multiline=True,
            min_lines=16,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.target_dropdown,
                self.root_name_input,
                ft.OutlinedButton("打开 JSON", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("生成代码", icon=ft.Icons.CODE, on_click=lambda e: self._generate()),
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
                    workspace_panel(self.json_input, expand=True),
                    workspace_panel(self.code_output, expand=True),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.json_input.value = valid[0].read_text(encoding="utf-8", errors="replace")
        self._generate()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 JSON 文件", allowed_extensions=["json"])
        if picked:
            self.add_files([Path(picked[0].path)])

    def _generate(self) -> None:
        raw = self.json_input.value or ""
        if not raw.strip():
            self.code_output.value = ""
            self._safe_update()
            return
        try:
            self.code_output.value = self.dev_service.json_to_code(
                raw,
                target=self.target_dropdown.value or "typescript",
                root_name=(self.root_name_input.value or "").strip() or "Root",
            )
        except Exception as exc:
            self.code_output.value = f"// 解析失败: {exc}"
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.code_output.value:
            await ft.Clipboard().set(self.code_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("代码已复制到剪贴板"), duration=2000))

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
