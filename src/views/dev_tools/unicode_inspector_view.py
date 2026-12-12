# -*- coding: utf-8 -*-
"""Unicode 与隐形字符检测清理视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitColumn,
    ResizableSplitRow,
    StructuredResultPanel,
    result_list_tile,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_ops_service import DevOpsService


class UnicodeInspectorView(ft.Container):
    """逐字符检视 Unicode 码点与 UTF-8/16 字节，一键揪出并清除零宽字符/BOM/非法控制符。"""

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
            "Unicode 检测",
            "逐字符查看码点、Unicode 名称与 UTF-8/UTF-16 字节，自动清理零宽字符与全角标点",
            self._on_back_click,
        )

        self.input_field = workspace_text_field(
            label="待检测文本",
            value="",
            hint_text="粘贴待检测文本（可识别零宽字符、BOM 与全角标点）...",
            multiline=True,
            min_lines=6,
            expand=True,
            on_change=lambda e: self._inspect(),
        )
        self.cleaned_field = workspace_text_field(
            label="清理后纯净文本",
            multiline=True,
            min_lines=6,
            read_only=True,
            expand=True,
        )
        self.detail_panel = StructuredResultPanel(
            "逐字符码点与字节明细",
            empty_icon=ft.Icons.TRANSLATE_ROUNDED,
            empty_title="粘贴文本后展示逐字符 Unicode 明细",
            expand=2,
        )
        self.nfkc_cb = ft.Checkbox(label="同时执行全角→半角规范化 (NFKC)", value=False, on_change=lambda e: self._inspect())
        self.summary_text = ft.Text("", size=13, weight=ft.FontWeight.W_500)

        toolbar = ft.Row(
            controls=[
                ft.Container(self.nfkc_cb, width=290),
                ft.FilledButton("分析与清理", icon=ft.Icons.FIND_IN_PAGE, on_click=lambda e: self._inspect()),
                ft.OutlinedButton("复制纯净文本", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                ResizableSplitColumn(
                    ResizableSplitRow(
                        workspace_panel(self.input_field, expand=1),
                        workspace_panel(self.cleaned_field, expand=1),
                        page=self._page,
                        initial_ratio=0.5,
                    ),
                    self.detail_panel,
                    page=self._page,
                    initial_ratio=0.38,
                    min_ratio=0.20,
                    max_ratio=0.72,
                    chrome_height=180.0,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _inspect(self) -> None:
        raw = self.input_field.value or ""
        if not raw:
            self.summary_text.value = ""
            self.cleaned_field.value = ""
            self.detail_panel.set_empty()
            self._safe_update()
            return
        info = DevOpsService.inspect_unicode(raw)
        clean = DevOpsService.clean_invisible_chars(raw, normalize_width=bool(self.nfkc_cb.value))
        self.summary_text.value = (
            f"字符数: {info['length']}  |  UTF-8 字节: {info['utf8_bytes']}  |  "
            f"隐形/控制字符: {info['invisible_count']} 个（已移除 {clean['removed_count']} 个）"
        )
        self.cleaned_field.value = clean["cleaned"]
        tiles: list[ft.Control] = []
        lines: list[str] = []
        for c in info["chars"][:300]:
            inv = bool(c.get("invisible"))
            line_s = f"[{c['index']}] {c['codepoint']} {c['char']} {c['category']} UTF8={c['utf8_hex']} {c['name']}"
            lines.append(line_s)
            tiles.append(
                result_list_tile(
                    f"{c['char']}   {c['codepoint']}",
                    index=int(c["index"]) + 1,
                    subtitle=str(c.get("name") or ""),
                    meta=f"UTF-8: {c['utf8_hex']} · {c['category']}",
                    badge="隐形字符" if inv else "",
                    badge_tone="error" if inv else "neutral",
                    copy_value=str(c["codepoint"]),
                )
            )
        self.detail_panel.set_sections(
            [ft.Column(tiles, spacing=3, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
            raw_text="\n".join(lines),
            badge=f"检出 {info['invisible_count']} 处隐形字符" if info["invisible_count"] else f"共 {info['length']} 字符",
            badge_tone="warn" if info["invisible_count"] else "ok",
        )
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.cleaned_field.value:
            await ft.Clipboard().set(self.cleaned_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("纯净文本已复制"), duration=2000))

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
