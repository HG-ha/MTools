# -*- coding: utf-8 -*-
"""SSH / RSA / ECDSA 密钥对生成、指纹解析、HMAC 签名与自签名证书视图模块。"""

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
from services.dev_sys_service import DevSysService
from utils.file_utils import pick_files


class KeygenView(ft.Container):
    """密钥对生成、公钥指纹解析、HMAC 计算与自签名本地 HTTPS 证书生成视图。"""

    SUPPORTED_EXTENSIONS = {".pem", ".pub", ".key", ".crt"}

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
            "密钥生成",
            "本地生成 Ed25519/RSA/ECDSA 密钥对、提取 SSH 指纹、计算 HMAC 与开发用自签名证书",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="generate",
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="generate", text="生成非对称密钥对"),
                ft.dropdown.Option(key="inspect", text="解析密钥与指纹"),
                ft.dropdown.Option(key="hmac", text="HMAC 签名"),
                ft.dropdown.Option(key="self_signed", text="自签名开发证书"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.algo_dropdown = workspace_dropdown(
            label="算法",
            value="ed25519",
            width=160,
            dense=True,
            options=[
                ft.dropdown.Option(key="ed25519", text="Ed25519"),
                ft.dropdown.Option(key="rsa2048", text="RSA 2048"),
                ft.dropdown.Option(key="rsa4096", text="RSA 4096"),
                ft.dropdown.Option(key="ecdsa_p256", text="ECDSA P-256"),
                ft.dropdown.Option(key="ecdsa_p384", text="ECDSA P-384"),
            ],
        )
        self.param1_input = workspace_text_field(
            label="SSH 公钥注释",
            value="",
            hint_text="如 user@host",
            width=200,
            dense=True,
        )
        self.param2_input = workspace_text_field(
            label="私钥口令 (可选)",
            value="",
            width=165,
            dense=True,
        )

        self.input_field = workspace_text_field(
            label="输入密钥文本或待签名消息（可不填直接生成）",
            multiline=True,
            min_lines=10,
            expand=True,
        )
        self.input_panel = workspace_panel(self.input_field, expand=True)
        self.input_panel.visible = False

        self.pub_output = workspace_text_field(
            label="公钥 / 证书 / 指纹结果",
            multiline=True,
            min_lines=12,
            read_only=True,
            expand=True,
        )
        self.priv_output = workspace_text_field(
            label="私钥 / 详情 PEM",
            multiline=True,
            min_lines=12,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.algo_dropdown,
                self.param1_input,
                self.param2_input,
                ft.OutlinedButton("读取密钥", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("执行", icon=ft.Icons.VPN_KEY, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制公钥/结果", icon=ft.Icons.COPY, on_click=lambda e: self._page.run_task(self._copy_text, self.pub_output.value)),
                ft.OutlinedButton("复制私钥", icon=ft.Icons.COPY_ALL, on_click=lambda e: self._page.run_task(self._copy_text, self.priv_output.value)),
            ],
            spacing=PADDING_SMALL,
            wrap=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                ResizableSplitRow(
                    self.input_panel,
                    ResizableSplitRow(
                        workspace_panel(self.pub_output, expand=True),
                        workspace_panel(self.priv_output, expand=True),
                        page=self._page,
                        initial_ratio=0.5,
                    ),
                    page=self._page,
                    initial_ratio=0.34,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "generate"
        self.input_panel.visible = mode in ("inspect", "hmac")
        if mode == "generate":
            self.algo_dropdown.visible = True
            self.param1_input.visible = True
            self.param2_input.visible = True
            self.algo_dropdown.options = [
                ft.dropdown.Option(key="ed25519", text="Ed25519"),
                ft.dropdown.Option(key="rsa2048", text="RSA 2048"),
                ft.dropdown.Option(key="rsa4096", text="RSA 4096"),
                ft.dropdown.Option(key="ecdsa_p256", text="ECDSA P-256"),
                ft.dropdown.Option(key="ecdsa_p384", text="ECDSA P-384"),
            ]
            self.algo_dropdown.value = "ed25519"
            self.param1_input.label = "SSH 公钥注释"
            self.param1_input.hint_text = "如 user@host"
            self.param1_input.value = ""
            self.param2_input.label = "私钥口令 (可选)"
            self.param2_input.value = ""
        elif mode == "inspect":
            self.algo_dropdown.visible = False
            self.param1_input.visible = False
            self.param2_input.visible = False
        elif mode == "hmac":
            self.algo_dropdown.visible = True
            self.param1_input.visible = True
            self.param2_input.visible = False
            self.algo_dropdown.options = [
                ft.dropdown.Option(key="sha256", text="HMAC-SHA256"),
                ft.dropdown.Option(key="sha512", text="HMAC-SHA512"),
                ft.dropdown.Option(key="sha1", text="HMAC-SHA1"),
                ft.dropdown.Option(key="md5", text="HMAC-MD5"),
            ]
            self.algo_dropdown.value = "sha256"
            self.param1_input.label = "HMAC 密钥"
            self.param1_input.hint_text = "输入 HMAC Secret"
            self.param1_input.value = ""
        elif mode == "self_signed":
            self.algo_dropdown.visible = False
            self.param1_input.visible = True
            self.param2_input.visible = True
            self.param1_input.label = "Common Name (域名)"
            self.param1_input.hint_text = "如 localhost"
            self.param1_input.value = ""
            self.param2_input.label = "SAN 域名/IP (逗号分隔)"
            self.param2_input.value = "localhost,127.0.0.1"
        self._safe_update()

    def _run(self) -> None:
        mode = self.mode_dropdown.value or "generate"
        try:
            if mode == "generate":
                res = self.service.generate_keypair(
                    algorithm=self.algo_dropdown.value or "ed25519",
                    comment=self.param1_input.value or "mtools@local",
                    passphrase=self.param2_input.value or "",
                )
                self.pub_output.value = (
                    f"# 指纹: {res['fingerprint_sha256']}  |  {res['fingerprint_md5']}\n\n"
                    f"--- OpenSSH Public Key ---\n{res['openssh_public']}\n\n"
                    f"--- PEM Public Key ---\n{res['pem_public']}"
                )
                self.priv_output.value = res["pem_private"]
            elif mode == "inspect":
                res = self.service.inspect_key(self.input_field.value or "")
                self.pub_output.value = json.dumps(res, ensure_ascii=False, indent=2)
                self.priv_output.value = res.get("openssh_public", "")
            elif mode == "hmac":
                res = self.service.compute_hmac(
                    self.input_field.value or "",
                    secret=self.param1_input.value or "",
                    algorithm=self.algo_dropdown.value or "sha256",
                )
                self.pub_output.value = json.dumps(res, ensure_ascii=False, indent=2)
                self.priv_output.value = res["hex"]
            elif mode == "self_signed":
                sans = [s.strip() for s in (self.param2_input.value or "").split(",") if s.strip()]
                res = self.service.generate_self_signed_cert(
                    common_name=self.param1_input.value or "localhost",
                    san_list=sans or None,
                    days=365,
                )
                self.pub_output.value = (
                    f"# SHA256: {res['sha256_fingerprint']} (有效期 {res['valid_days']} 天)\n\n"
                    f"{res['cert_pem']}"
                )
                self.priv_output.value = res["private_key_pem"]
        except Exception as exc:
            self.pub_output.value = f"// 执行失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")
        self.mode_dropdown.value = "inspect"
        self.input_panel.visible = True
        self._run()

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择密钥文件", allowed_extensions=["pem", "pub", "key", "crt"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _copy_text(self, value: Optional[str]) -> None:
        if value:
            await ft.Clipboard().set(value)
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
