# -*- coding: utf-8 -*-
"""Hex 十六进制浏览器与文件魔数剖析器视图模块。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_binary_git_service import DevBinaryGitService
from utils.file_utils import pick_files


class HexInspectorView(ft.Container):
    """三栏 Hex/ASCII 二进制视图、Magic Bytes 真实格式识别、字节搜索与偏移数值解码。"""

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
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._data: bytes = b""
        self._filename: str = ""
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "Hex 查看器",
            "Offset | Hex | ASCII 视图查看任意二进制文件、识别真实文件头魔数、搜索字节与解码数值",
            self._on_back_click,
        )

        self.file_input = workspace_text_field(label="二进制文件路径（支持拖入任意文件）", value="", expand=True, dense=True)
        self.offset_input = workspace_text_field(label="起始偏移 (十进制/0x)", value="0", width=155, dense=True, on_change=lambda e: self._refresh())
        self.length_input = workspace_text_field(label="显示字节数", value="2048", width=115, dense=True, on_change=lambda e: self._refresh())
        self.search_input = workspace_text_field(label="搜索 Hex / ASCII", hint_text="如 89 50 4E 47 或 IHDR", width=210, dense=True)
        self.search_mode = workspace_dropdown(
            label="搜索模式",
            value="ascii",
            width=160,
            dense=True,
            options=[
                ft.dropdown.Option(key="hex", text="Hex 字节"),
                ft.dropdown.Option(key="ascii", text="ASCII/UTF8"),
            ],
        )

        self.magic_text = ft.Text("", size=13, weight=ft.FontWeight.W_600)
        self.hex_output = workspace_text_field(
            label="Hex / ASCII 十六进制视图",
            multiline=True,
            read_only=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        self.inspector_output = workspace_text_field(
            label="魔数识别 / 偏移数值解码 / 搜索命中",
            multiline=True,
            read_only=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )

        path_row = ft.Row(
            controls=[
                self.file_input,
                ft.OutlinedButton("打开文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ft.FilledButton("重新读取", icon=ft.Icons.REFRESH, on_click=lambda e: self._load_from_input()),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        ctrl_row = ft.Row(
            controls=[
                self.offset_input,
                self.length_input,
                self.search_input,
                self.search_mode,
                ft.OutlinedButton("搜索字节", icon=ft.Icons.SEARCH, on_click=lambda e: self._do_search()),
                ft.OutlinedButton("复制 Hex", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                path_row,
                ctrl_row,
                self.magic_text,
                ResizableSplitRow(
                    workspace_panel(self.hex_output, expand=2),
                    workspace_panel(self.inspector_output, expand=1),
                    page=self._page,
                    initial_ratio=0.64,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _parse_int(self, text: str, default: int = 0) -> int:
        s = (text or "").strip()
        if not s:
            return default
        return int(s, 16) if s.lower().startswith("0x") else int(s)

    def _load_from_input(self) -> None:
        raw_p = (self.file_input.value or "").strip()
        if not raw_p:
            return
        fp = Path(raw_p)
        if not fp.is_file():
            self.magic_text.value = f"文件不存在: {fp}"
            self._safe_update()
            return
        # 最大预读 16 MB 防止超大文件撑爆内存
        with fp.open("rb") as f:
            self._data = f.read(16 * 1024 * 1024)
        self._filename = fp.name
        self.offset_input.value = "0"
        self._refresh()

    def _refresh(self, search_hits: Optional[list[int]] = None) -> None:
        if not self._data:
            self.magic_text.value = ""
            self.hex_output.value = ""
            self.inspector_output.value = ""
            self._safe_update()
            return
        try:
            off = self._parse_int(self.offset_input.value or "0", 0)
            length = self._parse_int(self.length_input.value or "2048", 2048)
            magic = DevBinaryGitService.detect_magic_bytes(self._data, self._filename)
            warn = " [注意：扩展名与真实魔数不匹配]" if magic["extension_mismatch"] else ""
            self.magic_text.value = (
                f"文件: {self._filename} ({magic['size_bytes']} B)  |  "
                f"识别类型: {magic['detected_type']}{warn}"
            )
            self.hex_output.value = DevBinaryGitService.hex_dump(self._data, offset=off, length=length)
            detail: dict = {"magic": magic}
            if off < len(self._data):
                detail["decode_at_offset"] = DevBinaryGitService.decode_at_offset(self._data, off)
            if search_hits is not None:
                detail["search_hits_count"] = len(search_hits)
                detail["search_offsets_hex"] = [f"0x{h:08X} ({h})" for h in search_hits[:50]]
            self.inspector_output.value = json.dumps(detail, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.inspector_output.value = f"// 解析失败: {exc}"
        self._safe_update()

    def _do_search(self) -> None:
        try:
            hits = DevBinaryGitService.search_hex_pattern(
                self._data, self.search_input.value or "", mode=self.search_mode.value or "ascii"
            )
            if hits:
                self.offset_input.value = f"0x{hits[0]:X}"
            self._refresh(search_hits=hits)
        except Exception as exc:
            self.inspector_output.value = f"// 搜索失败: {exc}"
            self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.file_input.value = str(valid[0])
            self._load_from_input()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要剖析的文件")
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.hex_output.value:
            await ft.Clipboard().set(self.hex_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("Hex 内容已复制"), duration=2000))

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
