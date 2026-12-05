# -*- coding: utf-8 -*-
"""Shamir 密钥分片（M-of-N 纸质应急卡）与口令强度体检视图模块。"""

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
from services.others_advanced_service import OthersAdvancedService


class ShamirSecretView(ft.Container):
    """GF(256) Shamir 门限密钥分片拆分/还原、导出可打印二维码应急恢复卡及批量口令强度体检。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._last_shares: list[str] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "密钥分片",
            "按密码学 M-of-N 门限将重要密钥/助记词拆分为多份（支持打印二维码应急卡），附带口令熵值体检",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="split",
            width=245,
            dense=True,
            options=[
                ft.dropdown.Option(key="split", text="Shamir 密钥拆分 (M-of-N)"),
                ft.dropdown.Option(key="combine", text="收集 K 份分片还原密钥"),
                ft.dropdown.Option(key="audit", text="批量口令强度与熵值体检"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.total_input = workspace_text_field(label="总份数 N", value="5", width=85, dense=True)
        self.thresh_input = workspace_text_field(label="门限 K", value="3", width=85, dense=True)
        self.card_title_input = workspace_text_field(label="应急卡标题", value="", hint_text="Backup Key", width=135, dense=True)
        self.export_cards_btn = ft.OutlinedButton("导出二维码卡", icon=ft.Icons.QR_CODE_2, on_click=self._on_export_cards)

        self.input_field = workspace_text_field(
            label="原始密钥 / 助记词 / 恢复码",
            value="",
            hint_text="输入要拆分的密钥、助记词或待体检口令（全程本地离线计算）...",
            multiline=True,
            expand=True,
        )
        self.output_field = workspace_text_field(
            label="分片输出 / 还原结果 / 口令报告",
            multiline=True,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.total_input,
                self.thresh_input,
                self.card_title_input,
                ft.FilledButton("执行", icon=ft.Icons.SECURITY, on_click=lambda e: self._run()),
                self.export_cards_btn,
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
                    workspace_panel(self.input_field, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        m = self.mode_dropdown.value or "split"
        is_split = m == "split"
        self.total_input.visible = is_split
        self.thresh_input.visible = is_split
        self.card_title_input.visible = is_split
        self.export_cards_btn.visible = is_split
        if m == "split":
            self.input_field.label = "原始密钥 / 助记词 / 恢复码"
            self.input_field.hint_text = "输入要拆分的密钥或助记词..."
        elif m == "combine":
            self.input_field.label = "粘贴至少 K 行 MTOOLS-SSS-v1:... 分片"
            self.input_field.hint_text = "每行粘贴一条分片..."
            if self._last_shares:
                k = int((self.thresh_input.value or "3").strip() or "3")
                self.input_field.value = "\n".join(self._last_shares[:k])
        else:
            self.input_field.label = "待体检口令（每行一个，仅本地离线计算）"
            self.input_field.hint_text = "每行输入一个待评估强度的口令..."
        self._safe_update()

    def _run(self) -> None:
        m = self.mode_dropdown.value or "split"
        raw = self.input_field.value or ""
        if not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if m == "split":
                shares = OthersAdvancedService.shamir_split(
                    raw.strip(),
                    total_shares=int((self.total_input.value or "5").strip()),
                    threshold=int((self.thresh_input.value or "3").strip()),
                )
                self._last_shares = shares
                self.output_field.value = "\n".join(shares)
            elif m == "combine":
                recovered = OthersAdvancedService.shamir_combine(raw.splitlines())
                self.output_field.value = f"=== 还原成功 ===\n\n{recovered}"
            else:
                res = OthersAdvancedService.audit_passwords(raw)
                self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.output_field.value = f"// 执行失败: {exc}"
        self._safe_update()

    def _on_export_cards(self, e=None) -> None:
        if not self._last_shares:
            self._run()
        if not self._last_shares:
            return
        try:
            out_dir = Path(self.config_service.get_output_dir()) / "shamir_cards"
            files = OthersAdvancedService.render_shamir_cards(
                self._last_shares,
                out_dir,
                title=self.card_title_input.value or "MTools Backup Key",
            )
            self.output_field.value = f"已导出 {len(files)} 张二维码应急恢复卡:\n" + "\n".join(files) + "\n\n" + "\n".join(self._last_shares)
        except Exception as exc:
            self.output_field.value = f"// 导出失败: {exc}"
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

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
