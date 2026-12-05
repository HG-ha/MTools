# -*- coding: utf-8 -*-
"""URL 解析与可视化 QueryString 构造器视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_data_service import DevDataService


class UrlParserView(ft.Container):
    """URL 拆解解析、可视化编辑 Query 参数并实时重组 URL。"""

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
        self._param_rows: list[tuple[ft.TextField, ft.TextField]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "URL 解析",
            "拆解协议/主机/端口/路径/锚点与 Query 参数，支持可视化增删参数重组 URL",
            self._on_back_click,
        )

        self.url_input = workspace_text_field(
            label="输入完整 URL",
            value="",
            hint_text="粘贴完整 URL，例如 https://api.example.com/v1/search?q=test",
            expand=True,
            on_submit=lambda e: self._parse_from_url(),
        )
        self.scheme_field = workspace_text_field(label="协议 (Scheme)", width=120, dense=True, on_change=lambda e: self._rebuild_url())
        self.host_field = workspace_text_field(label="主机 (Host)", expand=True, dense=True, on_change=lambda e: self._rebuild_url())
        self.port_field = workspace_text_field(label="端口 (Port)", width=110, dense=True, on_change=lambda e: self._rebuild_url())
        self.path_field = workspace_text_field(label="路径 (Path)", expand=True, dense=True, on_change=lambda e: self._rebuild_url())
        self.fragment_field = workspace_text_field(label="锚点 (Fragment)", width=160, dense=True, on_change=lambda e: self._rebuild_url())
        self.user_field = workspace_text_field(label="用户名", width=150, dense=True, on_change=lambda e: self._rebuild_url())
        self.pass_field = workspace_text_field(label="密码", width=150, dense=True, on_change=lambda e: self._rebuild_url())

        self.params_column = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.TUNE,
                    "暂无 Query 参数",
                    "输入 URL 点击「解析 URL」，或点击右上角「新增参数」",
                )
            ],
            spacing=6,
            expand=True,
        )
        self.detail_panel = StructuredResultPanel(
            "URL 结构拆解",
            empty_icon=ft.Icons.LINK,
            empty_title="粘贴 URL 进行拆解",
            empty_hint="支持拆解协议、域名、端口、路径、认证信息、Query 参数与锚点",
            expand=True,
        )

        top_bar = ft.Row(
            controls=[
                self.url_input,
                ft.FilledButton("解析 URL", icon=ft.Icons.LINK, on_click=lambda e: self._parse_from_url()),
                ft.OutlinedButton("复制 URL", icon=ft.Icons.COPY, on_click=self._on_copy_url),
            ],
            spacing=PADDING_SMALL,
        )

        comp_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row([self.scheme_field, self.host_field, self.port_field], spacing=8),
                    ft.Row([self.path_field, self.fragment_field, self.user_field, self.pass_field], spacing=8),
                ],
                spacing=8,
            )
        )

        params_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("Query 参数编辑器", weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            ft.OutlinedButton("新增参数", icon=ft.Icons.ADD, on_click=lambda e: self._add_param_row("", "")),
                        ]
                    ),
                    ft.Container(content=self.params_column, expand=True),
                ],
                expand=True,
                spacing=8,
            ),
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                top_bar,
                comp_panel,
                ResizableSplitRow(
                    params_panel,
                    self.detail_panel,
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _render_param_rows(self, pairs: list[tuple[str, str]]) -> None:
        self._param_rows.clear()
        self.params_column.controls.clear()
        if not pairs:
            self.params_column.scroll = None
            self.params_column.controls.append(
                empty_state_box(
                    ft.Icons.TUNE,
                    "暂无 Query 参数",
                    "点击右上角「新增参数」可向当前 URL 追加查询参数",
                )
            )
            return
        self.params_column.scroll = ft.ScrollMode.AUTO
        for k, v in pairs:
            self._append_param_control(k, v)

    def _append_param_control(self, key: str, value: str) -> None:
        if not self._param_rows:
            self.params_column.controls.clear()
            self.params_column.scroll = ft.ScrollMode.AUTO
        kf = workspace_text_field(label="Key", value=key, expand=1, dense=True, on_change=lambda e: self._rebuild_url())
        vf = workspace_text_field(label="Value", value=value, expand=2, dense=True, on_change=lambda e: self._rebuild_url())
        pair = (kf, vf)
        self._param_rows.append(pair)

        def _remove(e=None) -> None:
            if pair in self._param_rows:
                idx = self._param_rows.index(pair)
                self._param_rows.pop(idx)
                self.params_column.controls.pop(idx)
                if not self._param_rows:
                    self._render_param_rows([])
                self._rebuild_url()

        row = ft.Row(
            controls=[
                kf,
                vf,
                ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, tooltip="删除", on_click=_remove),
            ],
            spacing=6,
        )
        self.params_column.controls.append(row)

    def _add_param_row(self, key: str, value: str) -> None:
        self._append_param_control(key, value)
        self._safe_update()

    def _render_detail(self, info: dict) -> None:
        raw_json = json.dumps(info, ensure_ascii=False, indent=2)
        rows = [
            kv_row("协议 (Scheme)", info.get("scheme") or "-"),
            kv_row("主机 (Host)", info.get("hostname") or "-", on_copy=lambda _, v=info.get("hostname", ""): self._page.run_task(self._copy_text, v) if v else None),
            kv_row("端口 (Port)", str(info.get("port") or "默认")),
            kv_row("路径 (Path)", info.get("path") or "/"),
            kv_row("锚点 (Fragment)", info.get("fragment") or "-"),
            kv_row("Query 参数", f"{len(info.get('params') or [])} 个"),
        ]
        if info.get("username"):
            rows.append(kv_row("认证用户", info["username"]))
        self.detail_panel.set_sections([ft.Column(rows, spacing=0)], raw_text=raw_json)

    def _parse_from_url(self) -> None:
        raw = (self.url_input.value or "").strip()
        if not raw:
            self.detail_panel.set_empty()
            self._render_param_rows([])
            self._safe_update()
            return
        try:
            info = self.service.parse_url(raw)
            self.scheme_field.value = info["scheme"]
            self.host_field.value = info["hostname"]
            self.port_field.value = str(info["port"]) if info["port"] else ""
            self.path_field.value = info["path"]
            self.fragment_field.value = info["fragment"]
            self.user_field.value = info["username"]
            self.pass_field.value = info["password"]
            pairs = [(p["key"], p["value"]) for p in info["params"]]
            self._render_param_rows(pairs)
            self._render_detail(info)
        except Exception as exc:
            self.detail_panel.set_message(f"解析失败: {exc}", tone="error")
        self._safe_update()

    def _rebuild_url(self) -> None:
        try:
            pairs = [(kf.value or "", vf.value or "") for kf, vf in self._param_rows]
            rebuilt = self.service.build_url(
                scheme=self.scheme_field.value or "https",
                host=self.host_field.value or "",
                port=self.port_field.value or "",
                path=self.path_field.value or "",
                params=pairs,
                fragment=self.fragment_field.value or "",
                username=self.user_field.value or "",
                password=self.pass_field.value or "",
            )
            self.url_input.value = rebuilt
            info = self.service.parse_url(rebuilt)
            self._render_detail(info)
        except Exception as exc:
            self.detail_panel.set_message(f"组装失败: {exc}", tone="error")
        self._safe_update()

    async def _copy_text(self, text: str) -> None:
        if text:
            await ft.Clipboard().set(text)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    async def _on_copy_url(self, e=None) -> None:
        if self.url_input.value:
            await ft.Clipboard().set(self.url_input.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("URL 已复制到剪贴板"), duration=2000))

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
