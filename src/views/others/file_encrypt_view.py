# -*- coding: utf-8 -*-
"""文件口令加密保险箱（PBKDF2 + AES-256-GCM）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService
from utils.file_utils import pick_files


class FileEncryptView(ft.Container):
    """基于 PBKDF2-SHA256 与 AES-256-GCM 的防篡改本地文件加密与解密保险箱。"""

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
        header = tool_header("文件加密", "采用 PBKDF2-SHA256 + AES-256-GCM 认证加密任意文件 (.mtenc)，防篡改防泄露", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="encrypt",
            width=205,
            dense=True,
            options=[
                ft.dropdown.Option(key="encrypt", text="加密文件 (.mtenc)"),
                ft.dropdown.Option(key="decrypt", text="解密还原文件"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.file_input = workspace_text_field(label="文件路径（支持拖入任意文件）", expand=True, dense=True)
        self.password_input = workspace_text_field(label="加密 / 解密口令", password=True, can_reveal_password=True, width=260, dense=True)
        self.run_btn = ft.FilledButton("开始加密", icon=ft.Icons.ENHANCED_ENCRYPTION, on_click=self._on_run)
        self.result_panel = StructuredResultPanel(
            "加解密结果",
            empty_icon=ft.Icons.ENHANCED_ENCRYPTION_OUTLINED,
            empty_title="选择文件并输入口令开始加解密",
            empty_hint="采用 PBKDF2-SHA256 + AES-256-GCM 本地认证加密，文件全程不上传网络",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.file_input,
                    ft.OutlinedButton("选择文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.mode_dropdown,
                    self.password_input,
                    self.run_btn,
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_enc = (self.mode_dropdown.value or "encrypt") == "encrypt"
        self.run_btn.content = "开始加密" if is_enc else "开始解密"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.file_input.value = str(valid[0])
            self.mode_dropdown.value = "decrypt" if valid[0].suffix.lower() == ".mtenc" else "encrypt"
            self._on_mode_change()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要加解密的文件")
        if picked:
            self.add_files([Path(picked[0].path)])

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        raw_f = (self.file_input.value or "").strip()
        if not raw_f:
            self.result_panel.set_message("请先选择或拖入要加解密的文件", tone="info")
            self._safe_update()
            return
        src = Path(raw_f)
        if not src.is_file():
            self.result_panel.set_message(f"文件不存在: {src}", tone="error")
            self._safe_update()
            return
        pwd = self.password_input.value or ""
        if not pwd:
            self.result_panel.set_message("请输入加密 / 解密口令", tone="info")
            self._safe_update()
            return
        try:
            out_dir = Path(self.config_service.get_output_dir()) if self.config_service else src.parent
            mode = self.mode_dropdown.value or "encrypt"
            if mode == "encrypt":
                dst = out_dir / f"{src.name}.mtenc"
                res = await asyncio.to_thread(OthersProService.encrypt_file, src, dst, pwd)
            else:
                orig_name = src.name[:-6] if src.name.endswith(".mtenc") else f"{src.stem}_decrypted{src.suffix}"
                dst = out_dir / orig_name
                res = await asyncio.to_thread(OthersProService.decrypt_file, src, dst, pwd)
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections(
                [ft.Row([status_pill("加密完成 (AES-256-GCM)" if mode == "encrypt" else "解密还原完成", tone="ok")]), ft.Column(rows, spacing=0)],
                raw_text=raw_json,
            )
        except Exception as exc:
            self.result_panel.set_message(f"操作失败: {exc}", tone="error")
        self._safe_update()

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
