# -*- coding: utf-8 -*-
"""Nginx / .gitignore / .editorconfig / LICENSE 配置生成器视图模块。"""

from __future__ import annotations

from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    compact_choices,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_ops_service import DevOpsService


class ConfigGenView(ft.Container):
    """按场景可视化生成 Nginx 反代配置、.gitignore、.editorconfig 与开源 LICENSE。"""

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
            "配置生成",
            "按需勾选生成 Nginx 反代/SSL/CORS/WS 配置、多语言 .gitignore、.editorconfig 与 LICENSE",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="配置类型",
            value="nginx",
            width=185,
            dense=True,
            options=[
                ft.dropdown.Option(key="nginx", text="Nginx 反向代理"),
                ft.dropdown.Option(key="gitignore", text=".gitignore 模板"),
                ft.dropdown.Option(key="editorconfig", text=".editorconfig"),
                ft.dropdown.Option(key="license", text="开源 LICENSE"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )

        # Nginx controls
        self.domain_input = workspace_text_field(label="域名", value="", hint_text="api.example.com", width=185, dense=True, on_change=lambda e: self._generate())
        self.upstream_input = workspace_text_field(label="上游地址", value="", hint_text="http://127.0.0.1:8000", width=210, dense=True, on_change=lambda e: self._generate())
        self.ssl_cb = ft.Checkbox(label="HTTPS/TLS", value=True, on_change=lambda e: self._generate())
        self.gzip_cb = ft.Checkbox(label="Gzip", value=True, on_change=lambda e: self._generate())
        self.cors_cb = ft.Checkbox(label="CORS", value=False, on_change=lambda e: self._generate())
        self.ws_cb = ft.Checkbox(label="WebSocket", value=True, on_change=lambda e: self._generate())
        self.spa_cb = ft.Checkbox(label="SPA 路由回退", value=False, on_change=lambda e: self._generate())
        self.nginx_opts = compact_choices(
            [self.ssl_cb, self.gzip_cb, self.cors_cb, self.ws_cb, self.spa_cb],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # gitignore controls
        self.stack_cbs: dict[str, ft.Checkbox] = {
            s: ft.Checkbox(label=s.upper(), value=False, on_change=lambda e: self._generate())
            for s in ("python", "node", "go", "rust", "java", "macos", "windows", "ide", "docker")
        }
        self.gitignore_opts = compact_choices(list(self.stack_cbs.values()), visible=False)

        # license / editorconfig controls
        self.author_input = workspace_text_field(label="作者 / 组织名", value="", hint_text="Your Name", width=200, dense=True, visible=False, on_change=lambda e: self._generate())
        self.lic_dropdown = workspace_dropdown(
            label="协议类型",
            value="MIT",
            width=150,
            dense=True,
            visible=False,
            options=[ft.dropdown.Option(key="MIT", text="MIT"), ft.dropdown.Option(key="APACHE-2.0", text="Apache-2.0")],
            on_select=lambda e: self._generate(),
        )

        self.output_field = workspace_text_field(
            label="生成的配置文件内容",
            hint_text="配置上方参数后点击「生成配置」",
            multiline=True,
            min_lines=16,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.domain_input,
                self.upstream_input,
                self.lic_dropdown,
                self.author_input,
                ft.FilledButton("生成配置", icon=ft.Icons.BUILD, on_click=lambda e: self._generate()),
                ft.OutlinedButton("复制配置", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                self.nginx_opts,
                self.gitignore_opts,
                workspace_panel(self.output_field, expand=True),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        m = self.mode_dropdown.value or "nginx"
        self.domain_input.visible = m == "nginx"
        self.upstream_input.visible = m == "nginx"
        self.nginx_opts.visible = m == "nginx"
        self.gitignore_opts.visible = m == "gitignore"
        self.lic_dropdown.visible = m == "license"
        self.author_input.visible = m == "license"
        self.output_field.value = ""
        self._safe_update()

    def _generate(self) -> None:
        m = self.mode_dropdown.value or "nginx"
        if m == "nginx":
            self.output_field.value = DevOpsService.generate_nginx_config(
                domain=self.domain_input.value or "example.com",
                upstream=self.upstream_input.value or "http://127.0.0.1:8000",
                enable_ssl=bool(self.ssl_cb.value),
                enable_gzip=bool(self.gzip_cb.value),
                enable_cors=bool(self.cors_cb.value),
                enable_ws=bool(self.ws_cb.value),
                spa_fallback=bool(self.spa_cb.value),
            )
        elif m == "gitignore":
            selected = [k for k, cb in self.stack_cbs.items() if cb.value]
            self.output_field.value = DevOpsService.generate_gitignore(selected)
        elif m == "editorconfig":
            self.output_field.value = DevOpsService.generate_editorconfig()
        else:
            self.output_field.value = DevOpsService.generate_license(
                license_type=self.lic_dropdown.value or "MIT",
                author=self.author_input.value or "MTools Developer",
            )
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("配置已复制到剪贴板"), duration=2000))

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
