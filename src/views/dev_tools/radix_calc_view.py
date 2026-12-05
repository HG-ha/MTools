# -*- coding: utf-8 -*-
"""进制转换、位运算、IEEE-754 浮点与字节速率换算视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    tool_header,
    workspace_dropdown,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_sys_service import DevSysService


class RadixCalcView(ft.Container):
    """程序员进制转换（2/8/10/16/32/58/62）、位运算、IEEE-754 与存储单位换算视图。"""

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
        self.service = DevSysService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "进制转换",
            "2/8/10/16/Base32/Base58/Base62 互转、补码查看、位运算、IEEE-754 与存储换算",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="计算模式",
            value="radix",
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="radix", text="整数进制 / 补码"),
                ft.dropdown.Option(key="bitwise", text="位运算计算器"),
                ft.dropdown.Option(key="ieee754", text="IEEE-754 浮点内存"),
                ft.dropdown.Option(key="bytes", text="字节与速率换算"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.base_dropdown = workspace_dropdown(
            label="输入进制",
            value="10",
            width=150,
            dense=True,
            options=[
                ft.dropdown.Option(key="2", text="二进制 (2)"),
                ft.dropdown.Option(key="8", text="八进制 (8)"),
                ft.dropdown.Option(key="10", text="十进制 (10)"),
                ft.dropdown.Option(key="16", text="十六进制 (16)"),
                ft.dropdown.Option(key="32", text="Base32"),
                ft.dropdown.Option(key="58", text="Base58"),
                ft.dropdown.Option(key="62", text="Base62"),
            ],
            on_select=lambda e: self._compute(),
        )
        self.bit_op_dropdown = workspace_dropdown(
            label="位操作符",
            value="xor",
            width=140,
            dense=True,
            options=[
                ft.dropdown.Option(key="and", text="AND (&)"),
                ft.dropdown.Option(key="or", text="OR (|)"),
                ft.dropdown.Option(key="xor", text="XOR (^)"),
                ft.dropdown.Option(key="not", text="NOT (~A)"),
                ft.dropdown.Option(key="shl", text="左移 (<<)"),
                ft.dropdown.Option(key="shr", text="右移 (>>)"),
            ],
            on_select=lambda e: self._compute(),
        )
        self.bit_op_dropdown.visible = False

        self.unit_dropdown = workspace_dropdown(
            label="源单位",
            value="GiB",
            width=120,
            dense=True,
            options=[
                ft.dropdown.Option(key=u, text=u)
                for u in ("bit", "B", "KB", "MB", "GB", "TB", "KiB", "MiB", "GiB", "TiB", "Kbps", "Mbps", "Gbps")
            ],
            on_select=lambda e: self._compute(),
        )
        self.unit_dropdown.visible = False

        self.val_a_input = workspace_text_field(
            label="数值 A",
            value="",
            hint_text="如 255 / 0xFF",
            width=260,
            dense=True,
            on_change=lambda e: self._compute(),
        )
        self.val_b_input = workspace_text_field(
            label="数值 B / 位移位数",
            value="",
            hint_text="如 15",
            width=180,
            dense=True,
            on_change=lambda e: self._compute(),
        )
        self.val_b_input.visible = False

        self.result_panel = StructuredResultPanel(
            "实时转换结果",
            empty_icon=ft.Icons.MEMORY,
            empty_title="输入数值实时查看全进制 / 补码 / IEEE-754",
            empty_hint="每一项结果均支持一键复制，支持 2/8/10/16/Base32/58/62 与字节速率换算",
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.base_dropdown,
                self.bit_op_dropdown,
                self.unit_dropdown,
                self.val_a_input,
                self.val_b_input,
                ft.FilledButton("计算", icon=ft.Icons.CALCULATE, on_click=lambda e: self._compute()),
                ft.OutlinedButton("复制全部", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "radix"
        self.base_dropdown.visible = mode in ("radix", "bitwise")
        self.bit_op_dropdown.visible = mode == "bitwise"
        self.val_b_input.visible = mode == "bitwise"
        self.unit_dropdown.visible = mode == "bytes"
        self.val_a_input.hint_text = "如 3.1415926" if mode == "ieee754" else "如 255 / 0xFF"
        self._compute()

    def _compute(self) -> None:
        mode = self.mode_dropdown.value or "radix"
        a_str = (self.val_a_input.value or "").strip()
        if not a_str:
            self.result_panel.set_empty()
            self._safe_update()
            return
        try:
            if mode == "radix":
                res = self.service.convert_radix(a_str, source_base=int(self.base_dropdown.value or "10"))
            elif mode == "bitwise":
                res = self.service.bitwise_op(
                    a_str,
                    (self.val_b_input.value or "0").strip(),
                    op=self.bit_op_dropdown.value or "and",
                    base=int(self.base_dropdown.value or "10"),
                )
            elif mode == "ieee754":
                res = self.service.float_to_ieee754(float(a_str))
            else:
                res = self.service.convert_byte_size(float(a_str), unit=self.unit_dropdown.value or "B")
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows: list[ft.Control] = []
            for k, v in res.items():
                if isinstance(v, dict):
                    for sk, sv in v.items():
                        sv_s = str(sv)
                        rows.append(kv_row(f"{k}.{sk}", sv_s, label_width=155, on_copy=lambda _, txt=sv_s: self._page.run_task(self._copy_text, txt)))
                else:
                    v_s = str(v)
                    rows.append(kv_row(str(k), v_s, label_width=155, on_copy=lambda _, txt=v_s: self._page.run_task(self._copy_text, txt)))
            self.result_panel.set_sections([ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"计算错误: {exc}", tone="error")
        self._safe_update()

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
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
