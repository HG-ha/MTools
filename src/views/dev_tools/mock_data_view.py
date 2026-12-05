# -*- coding: utf-8 -*-
"""Mock 测试数据批量生成器视图模块。"""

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
from utils.file_utils import save_file


class MockDataView(ft.Container):
    """按预设或自定义字段规则批量生成 Mock 测试数据（JSON / CSV / SQL INSERT）。"""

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
            "Mock 数据",
            "按规则批量生成仿真用户/订单/日志数据，支持 JSON / CSV / SQL INSERT 导出",
            self._on_back_click,
        )

        self.template_dropdown = workspace_dropdown(
            label="内置模板",
            value="users",
            width=170,
            dense=True,
            options=[
                ft.dropdown.Option(key="users", text="用户表 (users)"),
                ft.dropdown.Option(key="orders", text="订单表 (orders)"),
                ft.dropdown.Option(key="products", text="商品表 (products)"),
                ft.dropdown.Option(key="access_logs", text="接口日志 (logs)"),
            ],
            on_select=lambda e: self._apply_template(),
        )
        self.format_dropdown = workspace_dropdown(
            label="输出格式",
            value="json",
            width=130,
            dense=True,
            options=[
                ft.dropdown.Option(key="json", text="JSON"),
                ft.dropdown.Option(key="csv", text="CSV"),
                ft.dropdown.Option(key="sql", text="SQL INSERT"),
            ],
            on_select=lambda e: self._on_format_change(),
        )
        self.count_input = workspace_text_field(label="条数", value="10", width=85, dense=True)
        self.seed_input = workspace_text_field(label="种子(可选)", value="", width=105, dense=True)
        self.table_input = workspace_text_field(label="SQL 表名", value="users", width=115, dense=True, visible=False)

        self.schema_input = workspace_text_field(
            label="字段 Schema (JSON)",
            value=json.dumps(self.service.MOCK_TEMPLATES["users"], ensure_ascii=False, indent=2),
            hint_text="支持 seq / uuid / name_zh / email / phone_cn / int(a,b) / choice(a|b) 等",
            multiline=True,
            min_lines=14,
            expand=True,
        )
        self.output_field = workspace_text_field(
            label="生成结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.template_dropdown,
                self.format_dropdown,
                self.count_input,
                self.seed_input,
                self.table_input,
                ft.FilledButton("生成数据", icon=ft.Icons.AUTO_AWESOME, on_click=lambda e: self._generate()),
                ft.OutlinedButton("导出文件", icon=ft.Icons.SAVE_ALT, on_click=self._on_save),
                ft.OutlinedButton("复制", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            wrap=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.schema_input, expand=1),
                    workspace_panel(self.output_field, expand=2),
                    page=self._page,
                    initial_ratio=0.36,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_format_change(self) -> None:
        self.table_input.visible = (self.format_dropdown.value or "json") == "sql"
        self._generate()

    def _apply_template(self) -> None:
        key = self.template_dropdown.value or "users"
        tpl = self.service.MOCK_TEMPLATES.get(key, self.service.MOCK_TEMPLATES["users"])
        self.schema_input.value = json.dumps(tpl, ensure_ascii=False, indent=2)
        self.table_input.value = key
        self._generate()

    def _generate(self) -> None:
        try:
            schema = json.loads(self.schema_input.value or "{}")
            cnt = int((self.count_input.value or "10").strip())
            seed_raw = (self.seed_input.value or "").strip()
            seed = int(seed_raw) if seed_raw else None
            self.output_field.value = self.service.generate_mock_data(
                schema=schema,
                count=cnt,
                output_format=self.format_dropdown.value or "json",
                table_name=self.table_input.value or "mock_data",
                seed=seed,
            )
        except Exception as exc:
            self.output_field.value = f"// 生成失败: {exc}"
        self._safe_update()

    async def _on_save(self, e=None) -> None:
        if not self.output_field.value:
            return
        ext = self.format_dropdown.value or "json"
        path = await save_file(self._page, dialog_title="保存 Mock 数据", file_name=f"mock.{ext}", allowed_extensions=[ext])
        if path:
            Path(path).write_text(self.output_field.value, encoding="utf-8")
            self._page.show_dialog(ft.SnackBar(ft.Text(f"已保存到 {path}"), duration=2000))

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("数据已复制到剪贴板"), duration=2000))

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
