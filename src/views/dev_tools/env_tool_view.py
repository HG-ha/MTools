# -*- coding: utf-8 -*-
""".env / Properties 配置转换、对比与脱敏工具视图模块。"""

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


class EnvToolView(ft.Container):
    """.env / .properties / JSON / YAML 互转、差异对比与敏感变量脱敏视图。"""

    SUPPORTED_EXTENSIONS = {".env", ".properties", ".json", ".yaml", ".yml", ".ini", ".txt"}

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
            ".env 工具",
            ".env / Java .properties / JSON / YAML 互转、环境差异对比与敏感值脱敏生成 .env.example",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="convert",
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="convert", text="格式互转"),
                ft.dropdown.Option(key="diff", text="双环境 .env 对比"),
                ft.dropdown.Option(key="mask", text="敏感字段掩码脱敏"),
                ft.dropdown.Option(key="template", text="生成 .env.example"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.src_dropdown = workspace_dropdown(
            label="源格式",
            value="env",
            width=140,
            dense=True,
            options=[
                ft.dropdown.Option(key="env", text=".env"),
                ft.dropdown.Option(key="properties", text=".properties"),
                ft.dropdown.Option(key="json", text="JSON"),
                ft.dropdown.Option(key="yaml", text="YAML"),
            ],
            on_select=lambda e: self._run(),
        )
        self.dst_dropdown = workspace_dropdown(
            label="目标格式",
            value="json",
            width=140,
            dense=True,
            options=[
                ft.dropdown.Option(key="json", text="JSON"),
                ft.dropdown.Option(key="yaml", text="YAML"),
                ft.dropdown.Option(key="env", text=".env"),
                ft.dropdown.Option(key="properties", text=".properties"),
            ],
            on_select=lambda e: self._run(),
        )

        self.left_input = workspace_text_field(
            label="配置输入（或 .env 左侧）",
            value="",
            hint_text="粘贴 .env / .properties / JSON / YAML 或拖入配置文件...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.right_input = workspace_text_field(
            label="对比右侧 .env",
            value="",
            hint_text="粘贴另一份 .env 内容用于差异对比...",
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
                self.src_dropdown,
                self.dst_dropdown,
                ft.OutlinedButton("打开配置", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("执行", icon=ft.Icons.PLAY_ARROW, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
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
        mode = self.mode_dropdown.value or "convert"
        self.src_dropdown.visible = mode == "convert"
        self.dst_dropdown.visible = mode == "convert"
        is_diff = mode == "diff"
        self.right_panel.visible = is_diff
        self.main_split.initial_ratio = 0.34 if is_diff else 0.5
        self.main_split.set_ratio(self.main_split.initial_ratio, notify=False)
        self._run()

    def _run(self) -> None:
        mode = self.mode_dropdown.value or "convert"
        raw = self.left_input.value or ""
        if not raw.strip() and (mode != "diff" or not (self.right_input.value or "").strip()):
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if mode == "convert":
                self.output_field.value = self.service.env_convert(
                    raw,
                    source_format=self.src_dropdown.value or "env",
                    target_format=self.dst_dropdown.value or "json",
                )
            elif mode == "diff":
                res = self.service.env_diff(raw, self.right_input.value or "")
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            elif mode == "mask":
                self.output_field.value = self.service.env_redact(raw, mode="mask")
            elif mode == "template":
                self.output_field.value = self.service.env_redact(raw, mode="template")
        except Exception as exc:
            self.output_field.value = f"// 处理失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        fp = valid[0]
        self.left_input.value = fp.read_text(encoding="utf-8", errors="replace")
        ext = fp.suffix.lower()
        if ext == ".properties":
            self.src_dropdown.value = "properties"
        elif ext == ".json":
            self.src_dropdown.value = "json"
        elif ext in (".yaml", ".yml"):
            self.src_dropdown.value = "yaml"
        else:
            self.src_dropdown.value = "env"
        if len(valid) > 1:
            self.right_input.value = valid[1].read_text(encoding="utf-8", errors="replace")
            self.mode_dropdown.value = "diff"
            self._on_mode_change()
            return
        self._run()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择配置文件")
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
