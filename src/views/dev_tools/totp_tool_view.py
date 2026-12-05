# -*- coding: utf-8 -*-
"""2FA / TOTP 动态验证码与 otpauth 二维码视图模块。"""

from __future__ import annotations

import asyncio
import base64
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_pro_service import DevProService


class TotpToolView(ft.Container):
    """RFC 6238 TOTP 动态验证码生成、otpauth:// 解析与扫码二维码生成视图。"""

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
            "TOTP 验证码",
            "根据 Base32 密钥或 otpauth:// 链接实时生成 6/8 位动态码，并支持生成绑定二维码",
            self._on_back_click,
        )

        self.secret_input = workspace_text_field(
            label="Base32 密钥 或 otpauth:// URI",
            value="",
            hint_text="粘贴 Base32 密钥、otpauth:// URI，或点击「随机密钥」",
            expand=True,
            dense=True,
            on_change=lambda e: self._refresh(),
        )
        self.issuer_input = workspace_text_field(label="签发者 (Issuer)", value="", hint_text="如 MTools", width=140, dense=True, on_change=lambda e: self._refresh())
        self.account_input = workspace_text_field(label="账号名", value="", hint_text="如 user@example.com", width=180, dense=True, on_change=lambda e: self._refresh())
        self.digits_dropdown = workspace_dropdown(
            label="位数",
            value="6",
            width=110,
            dense=True,
            options=[ft.dropdown.Option(key="6", text="6 位"), ft.dropdown.Option(key="8", text="8 位")],
            on_select=lambda e: self._refresh(),
        )
        self.period_input = workspace_text_field(label="周期(秒)", value="30", width=95, dense=True, on_change=lambda e: self._refresh())
        self.algo_dropdown = workspace_dropdown(
            label="算法",
            value="sha1",
            width=110,
            dense=True,
            options=[
                ft.dropdown.Option(key="sha1", text="SHA1"),
                ft.dropdown.Option(key="sha256", text="SHA256"),
                ft.dropdown.Option(key="sha512", text="SHA512"),
            ],
            on_select=lambda e: self._refresh(),
        )

        self.code_text = ft.Text("--- ---", size=42, weight=ft.FontWeight.BOLD, selectable=True)
        self.code_box = ft.Container(
            content=self.code_text,
            ink=True,
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
            tooltip="点击直接复制动态验证码",
            on_click=self._on_copy_code,
        )
        self.remain_bar = ft.ProgressBar(
            value=0,
            width=260,
            height=6,
            border_radius=3,
            color=ft.Colors.PRIMARY,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
            visible=False,
        )
        self.remain_text = ft.Text("输入密钥或点击「随机密钥」生成动态验证码（每秒自动刷新）", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.uri_output = workspace_text_field(label="otpauth:// URI", read_only=True, multiline=True, min_lines=3)
        self.qr_image = ft.Image(src=b"", width=200, height=200, fit=ft.BoxFit.CONTAIN, visible=False)
        self.qr_placeholder = ft.Container(
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.QR_CODE_2, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text("输入密钥后显示二维码", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=6,
            ),
            width=200,
            height=200,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            alignment=ft.Alignment.CENTER,
        )

        toolbar = ft.Row(
            controls=[
                self.secret_input,
                ft.OutlinedButton("随机密钥", icon=ft.Icons.CASINO, on_click=self._on_random_secret),
                ft.FilledButton("刷新验证码", icon=ft.Icons.REFRESH, on_click=lambda e: self._refresh()),
                ft.OutlinedButton("复制验证码", icon=ft.Icons.COPY, on_click=self._on_copy_code),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        opts_bar = ft.Row(
            controls=[self.issuer_input, self.account_input, self.digits_dropdown, self.period_input, self.algo_dropdown],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        body = workspace_panel(
            ft.Row(
                controls=[
                    ft.Column(
                        controls=[
                            ft.Text("当前动态验证码（点击数字一键复制）", size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                            self.code_box,
                            self.remain_bar,
                            self.remain_text,
                            ft.Divider(height=16),
                            self.uri_output,
                        ],
                        expand=True,
                        spacing=8,
                    ),
                    ft.Container(
                        content=ft.Column(
                            [ft.Text("Authenticator 绑定二维码", size=12, color=ft.Colors.ON_SURFACE_VARIANT), self.qr_placeholder, self.qr_image],
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=8,
                        ),
                        padding=10,
                    ),
                ],
                spacing=20,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            expand=True,
        )

        self.content = ft.Column([header, toolbar, opts_bar, body], expand=True, spacing=10)
        self._last_code = ""
        self._last_uri = ""
        self._disposed = False
        self._timer_running = False

    def _ensure_timer(self) -> None:
        if self._timer_running or self._disposed:
            return
        if self._page and hasattr(self._page, "run_task") and not isinstance(getattr(self._page, "run_task", None), type(None)):
            if type(self._page).__name__ == "MagicMock":
                return
            self._timer_running = True
            self._page.run_task(self._tick_loop)

    async def _tick_loop(self) -> None:
        from utils.lifecycle import is_control_mounted

        try:
            while not self._disposed and self.content is not None:
                await asyncio.sleep(1.0)
                if self._disposed or self.content is None:
                    break
                if not is_control_mounted(self):
                    continue
                if (self.secret_input.value or "").strip():
                    self._refresh(from_timer=True)
                else:
                    self._timer_running = False
                    break
        finally:
            self._timer_running = False

    def _on_random_secret(self, e=None) -> None:
        self.secret_input.value = DevProService.generate_totp_secret(32)
        self._refresh()

    def _refresh(self, from_timer: bool = False) -> None:
        raw = (self.secret_input.value or "").strip()
        if not raw:
            self._last_code = ""
            self._last_uri = ""
            self.code_text.value = "--- ---"
            self.remain_bar.visible = False
            self.remain_text.value = "输入密钥或点击「随机密钥」生成动态验证码（每秒自动刷新）"
            self.uri_output.value = ""
            self.qr_image.visible = False
            self.qr_placeholder.visible = True
            self._safe_update()
            return
        try:
            if raw.lower().startswith("otpauth://") and not from_timer:
                parsed = DevProService.parse_otpauth_uri(raw)
                secret = parsed["secret"]
                self.issuer_input.value = parsed["issuer"] or "MTools"
                self.account_input.value = parsed["account"] or "user"
                self.digits_dropdown.value = str(parsed["digits"])
                self.period_input.value = str(parsed["period"])
                self.algo_dropdown.value = parsed["algorithm"]
            elif raw.lower().startswith("otpauth://"):
                secret = DevProService.parse_otpauth_uri(raw)["secret"]
            else:
                secret = raw

            digits = int(self.digits_dropdown.value or "6")
            period = max(5, int((self.period_input.value or "30").strip() or "30"))
            algo = self.algo_dropdown.value or "sha1"
            res = DevProService.totp_generate(secret, digits=digits, period=period, algorithm=algo)
            self._last_code = res["code"]
            half = len(self._last_code) // 2
            rem = int(res["remaining_seconds"])
            self.code_text.value = f"{self._last_code[:half]} {self._last_code[half:]}"
            self.code_text.color = ft.Colors.ERROR if rem <= 5 else ft.Colors.ON_SURFACE
            self.remain_bar.visible = True
            self.remain_bar.value = max(0.0, min(1.0, rem / float(period)))
            self.remain_bar.color = ft.Colors.ERROR if rem <= 5 else ft.Colors.PRIMARY
            self.remain_text.value = f"剩余有效时间: {rem} 秒（周期 {res['period']}s · {res['algorithm']}，到期自动轮换）"
            uri = DevProService.build_otpauth_uri(
                secret,
                account=self.account_input.value or "user",
                issuer=self.issuer_input.value or "MTools",
                digits=digits,
                period=period,
                algorithm=algo,
            )
            if uri != self._last_uri:
                self._last_uri = uri
                self.uri_output.value = uri
                self.qr_image.src = base64.b64decode(DevProService.qr_base64(uri))
            self.qr_image.visible = True
            self.qr_placeholder.visible = False
            self._ensure_timer()
        except Exception as exc:
            self.code_text.value = "------"
            self.remain_bar.visible = False
            self.remain_text.value = f"解析失败: {exc}"
            self.qr_image.visible = False
            self.qr_placeholder.visible = True
        self._safe_update()

    async def _on_copy_code(self, e=None) -> None:
        if self._last_code:
            await ft.Clipboard().set(self._last_code)
            self._page.show_dialog(ft.SnackBar(ft.Text(f"验证码 {self._last_code} 已复制"), duration=2000))

    def _on_back_click(self, e=None) -> None:
        self._disposed = True
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self._disposed = True
        self.on_back = None
        self.content = None
