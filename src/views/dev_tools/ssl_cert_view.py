# -*- coding: utf-8 -*-
"""SSL/TLS 证书检测与 PEM 解析视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_extra_service import DevExtraService
from utils import logger
from utils.file_utils import pick_files


class SslCertView(ft.Container):
    """SSL/TLS 证书查看与解析视图类。"""

    SUPPORTED_EXTENSIONS = {".pem", ".crt", ".cer"}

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
        header = tool_header("SSL 证书", "在线探测域名 TLS 证书或解析本地 PEM/CRT 证书详情", self._on_back_click)

        self.host_input = workspace_text_field(
            label="域名 / 主机",
            hint_text="例如 github.com 或 api.example.com:8443",
            expand=True,
            dense=True,
            on_submit=self._on_inspect_remote,
        )
        self.port_input = workspace_text_field(label="端口", value="443", width=90, dense=True)
        self.inspect_btn = ft.FilledButton("在线检测", icon=ft.Icons.HTTPS, on_click=self._on_inspect_remote)

        self.pem_input = workspace_text_field(
            label="PEM 证书内容（可粘贴或拖入 .pem/.crt/.cer）",
            hint_text="-----BEGIN CERTIFICATE-----\n...",
            multiline=True,
            min_lines=10,
            expand=True,
        )
        self.parse_pem_btn = ft.FilledButton("解析 PEM 证书", icon=ft.Icons.VERIFIED_USER, on_click=self._on_parse_pem)
        self.pick_pem_btn = ft.OutlinedButton("导入证书文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file)

        self.remote_bar = ft.Row(
            [self.host_input, self.port_input, self.inspect_btn, ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy)],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.pem_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row([self.pick_pem_btn, self.parse_pem_btn, ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy)], spacing=PADDING_SMALL, wrap=True),
                    self.pem_input,
                ],
                expand=True,
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=1,
            visible=False,
        )

        self.result_panel = StructuredResultPanel(
            "证书解析详情",
            empty_icon=ft.Icons.HTTPS_OUTLINED,
            empty_title="输入域名在线检测，或切换至离线 PEM 解析",
            empty_hint="自动提取证书有效期倒计时、颁发机构、SAN 域名与 SHA-256 指纹",
            expand=1,
        )

        tab_bar, self._set_tab = segmented_tabs(
            [
                ("remote", "在线域名检测", ft.Icons.HTTPS),
                ("pem", "离线 PEM 解析", ft.Icons.DESCRIPTION_OUTLINED),
            ],
            "remote",
            self._on_tab_change,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([tab_bar]),
                self.remote_bar,
                ResizableSplitRow(
                    self.pem_panel,
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.42,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_tab_change(self, tab: str) -> None:
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.remote_bar.visible = tab == "remote"
        self.pem_panel.visible = tab == "pem"
        self._safe_update()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        try:
            self.pem_input.value = valid[0].read_text(encoding="utf-8", errors="replace")
            self._set_tab("pem")
            self._on_tab_change("pem")
            self._on_parse_pem(None)
        except Exception as exc:
            self._show_snackbar(f"读取证书失败: {exc}", ft.Colors.ERROR)

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择证书文件", allowed_extensions=["pem", "crt", "cer"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_inspect_remote(self, e=None) -> None:
        host = (self.host_input.value or "").strip()
        if not host:
            self.result_panel.set_message("请输入域名或主机名（如 github.com）", tone="info")
            self._safe_update()
            return
        self.inspect_btn.disabled = True
        self.result_panel.set_message(f"正在与 {host} 建立 TLS 握手获取证书...", tone="info")
        self._safe_update()
        try:
            port = int((self.port_input.value or "443").strip() or "443")
            info = await asyncio.to_thread(self.dev_service.inspect_remote_certificate, host, port)
            if info.get("pem"):
                self.pem_input.value = info["pem"]
            self._show_cert_info(info)
        except Exception as exc:
            logger.error(f"在线检测证书失败: {exc}")
            self.result_panel.set_message(f"检测失败: {exc}", tone="error")
        finally:
            self.inspect_btn.disabled = False
            self._safe_update()

    def _on_parse_pem(self, e=None) -> None:
        raw = (self.pem_input.value or "").strip()
        if not raw:
            self.result_panel.set_message("请先粘贴 PEM 证书内容或导入证书文件", tone="info")
            self._safe_update()
            return
        try:
            info = self.dev_service.parse_pem_certificate(raw)
            self._show_cert_info(info)
        except Exception as exc:
            self.result_panel.set_message(f"解析失败: {exc}", tone="error")
        self._safe_update()

    def _show_cert_info(self, info: dict) -> None:
        days = info.get("days_remaining", 0)
        expired = info.get("is_expired", False)
        tone = "error" if expired else ("warn" if isinstance(days, (int, float)) and days < 30 else "ok")
        status_txt = "证书已过期" if expired else f"证书有效 · 剩余 {days} 天"
        display = {k: v for k, v in info.items() if k != "pem"}
        raw_json = json.dumps(display, ensure_ascii=False, indent=2)

        subj = info.get("subject") or {}
        issuer = info.get("issuer") or {}
        cn = subj.get("commonName", subj.get("CN", str(subj))) if isinstance(subj, dict) else str(subj)
        iss = issuer.get("organizationName", issuer.get("commonName", str(issuer))) if isinstance(issuer, dict) else str(issuer)
        sans = info.get("san") or info.get("sans") or []

        kpis = ft.Row(
            [
                metric_card("状态", "已过期" if expired else "有效", accent_color=ft.Colors.ERROR if expired else ft.Colors.GREEN, min_width=115),
                metric_card("剩余天数", f"{days} 天", min_width=125),
                metric_card("SAN 域名数", str(len(sans) if isinstance(sans, list) else 0), min_width=125),
            ],
            spacing=8,
            run_spacing=8,
            wrap=True,
        )
        rows = [
            kv_row("主题 (CN)", str(cn)),
            kv_row("颁发机构", str(iss)),
            kv_row("生效时间", str(info.get("not_before", "-"))),
            kv_row("过期时间", str(info.get("not_after", "-"))),
            kv_row("签名算法 / 版本", str(info.get("signature_algorithm") or info.get("version") or "-")),
            kv_row("SHA-256 指纹", str(info.get("sha256_fingerprint") or info.get("fingerprint_sha256") or "-")),
        ]
        if sans:
            rows.append(kv_row("SAN 列表", ", ".join(str(s) for s in sans[:20])))
        self.result_panel.set_sections(
            [ft.Row([status_pill(status_txt, tone=tone)]), kpis, ft.Column(rows, spacing=0)],
            raw_text=raw_json,
        )

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)

    def _show_snackbar(self, message: str, color: str = None) -> None:
        self._page.show_dialog(
            ft.SnackBar(content=ft.Text(message, color=ft.Colors.WHITE if color else None), bgcolor=color, duration=2500)
        )

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
