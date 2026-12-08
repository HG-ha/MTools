# -*- coding: utf-8 -*-
"""本地 HTTP 反向代理与抓包重放视图模块。"""

from __future__ import annotations

import asyncio
import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import ResizableSplitRow, empty_state_box, tool_header, workspace_panel, workspace_text_field
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_advanced_service import LocalReverseProxyServer
from utils.tool_handoff import send_to_tool


class ReverseProxyView(ft.Container):
    """本地代理转发到上游 API，实时记录请求/响应、导出 cURL 并支持一键重放。"""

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
        self.proxy = LocalReverseProxyServer()
        self.proxy.on_event = self._on_proxy_event
        self._selected: Optional[dict] = None
        self._proxy_url = ""
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "HTTP 代理",
            "把本地端口转发到真实后端接口，实时抓取每次请求/响应、导出 cURL 并支持一键重放",
            self._on_back_click,
        )

        self.target_input = workspace_text_field(
            label="上游目标基地址",
            value="",
            hint_text="如 https://api.example.com（回车即启动代理）",
            expand=True,
            dense=True,
            on_submit=self._on_start,
        )
        self.port_input = workspace_text_field(label="本地端口 (0=随机)", value="8888", width=140, dense=True, on_submit=self._on_start)
        self.filter_input = workspace_text_field(
            label="实时过滤路径 / 状态码",
            value="",
            hint_text="如 /v1/users 或 500",
            width=190,
            dense=True,
            on_change=lambda _: self._refresh_list(),
        )
        self.start_btn = ft.FilledButton("启动代理", icon=ft.Icons.PLAY_ARROW, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止代理", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop)
        self.status_text = ft.Text("状态：未启动（将前端请求指向本地代理地址即可实时抓包）", size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)

        self.list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.SWAP_HORIZ,
                    "暂无抓包请求",
                    "填写上游目标地址并启动代理后，流量将实时显示在此",
                )
            ],
            spacing=6,
            expand=True,
        )
        self.detail_output = workspace_text_field(
            label="请求与响应完整详情",
            multiline=True,
            read_only=True,
            expand=True,
        )

        top_row = ft.Row(
            controls=[self.target_input, self.port_input, self.start_btn, self.stop_btn],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        action_row = ft.Row(
            controls=[
                self.filter_input,
                ft.OutlinedButton("重放选中请求", icon=ft.Icons.REPLAY, on_click=self._on_replay),
                ft.OutlinedButton("转 HTTP 客户端", icon=ft.Icons.OPEN_IN_NEW, on_click=self._on_send_http_client),
                ft.OutlinedButton("复制 cURL", icon=ft.Icons.TERMINAL, on_click=self._on_copy_curl),
                ft.OutlinedButton("转代码", icon=ft.Icons.CODE, on_click=self._on_send_curl),
                ft.OutlinedButton("清空", icon=ft.Icons.DELETE_SWEEP, on_click=self._on_clear),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                top_row,
                action_row,
                self.status_text,
                ResizableSplitRow(
                    workspace_panel(self.list_col, expand=1),
                    workspace_panel(self.detail_output, expand=2),
                    page=self._page,
                    initial_ratio=0.35,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_start(self, e=None) -> None:
        try:
            port = int((self.port_input.value or "0").strip() or "0")
            info = self.proxy.start(self.target_input.value or "", port=port)
            self._proxy_url = info["proxy_url"]
            self.status_text.value = f"代理运行中: {info['proxy_url']}  →  {info['target_base']}"
            self.start_btn.disabled = True
            self.stop_btn.disabled = False
        except Exception as exc:
            self.status_text.value = f"启动失败: {exc}"
        self._safe_update()

    def _on_stop(self, e=None) -> None:
        self.proxy.stop()
        self.status_text.value = "状态：已停止"
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self._safe_update()

    def _on_clear(self, e=None) -> None:
        self.proxy.clear_records()
        self._selected = None
        self.detail_output.value = ""
        self._refresh_list()

    def _on_proxy_event(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_proxy_async)
                return
            except Exception:
                pass
        self._refresh_list(auto_select_latest=True)

    async def _sync_proxy_async(self) -> None:
        self._refresh_list(auto_select_latest=True)

    def _on_send_http_client(self, e=None) -> None:
        if self._selected and self._selected.get("curl"):
            send_to_tool(self._page, "dev.http_client", text=self._selected["curl"])

    def _refresh_list(self, auto_select_latest: bool = False) -> None:
        all_recs = self.proxy.get_records()
        q = (self.filter_input.value or "").strip().lower()
        recs = [
            r for r in all_recs
            if not q or q in str(r.get("path", "")).lower() or q in str(r.get("status_code", "")) or q in str(r.get("method", "")).lower()
        ]
        self.list_col.controls.clear()
        if not recs:
            self.list_col.scroll = None
            self.list_col.controls.append(
                empty_state_box(
                    ft.Icons.SWAP_HORIZ,
                    "暂无匹配流量" if all_recs else "暂无抓包请求",
                    "请调整过滤词" if all_recs else "启动代理并将请求指向本地代理地址后，抓包流量将实时自动显示",
                )
            )
            self._safe_update()
            return
        if (auto_select_latest and self._selected is None) or (recs and self._selected is None):
            self._selected = recs[0]
            self.detail_output.value = json.dumps(recs[0], ensure_ascii=False, indent=2)
        self.list_col.scroll = ft.ScrollMode.AUTO
        for r in recs:
            sc = int(r.get("status_code") or 0)
            sc_color = ft.Colors.GREEN if 200 <= sc < 300 else (ft.Colors.AMBER if 300 <= sc < 500 else ft.Colors.ERROR)
            selected = self._selected is r or (self._selected and self._selected.get("id") == r.get("id") and r.get("id") is not None)
            self.list_col.controls.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    ink=True,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if selected else ft.Colors.TRANSPARENT,
                    border=ft.Border.all(1, ft.Colors.PRIMARY if selected else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                    on_click=lambda e, rec=r: self._select(rec),
                    content=ft.Row(
                        controls=[
                            ft.Text(r["method"], width=52, size=12, weight=ft.FontWeight.BOLD),
                            ft.Text(str(sc), width=38, size=12, weight=ft.FontWeight.W_600, color=sc_color),
                            ft.Text(r["path"], expand=True, size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(f"{r['elapsed_ms']}ms", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                    ),
                )
            )
        self._safe_update()

    def _select(self, rec: dict) -> None:
        self._selected = rec
        self.detail_output.value = json.dumps(rec, ensure_ascii=False, indent=2)
        self._refresh_list()

    def _on_replay(self, e=None) -> None:
        if not self._selected:
            return
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._replay_async)

    async def _replay_async(self) -> None:
        if not self._selected:
            return
        try:
            res = await asyncio.to_thread(self.proxy.replay_record, self._selected)
            self.detail_output.value = "=== 重放最新响应 ===\n" + json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.detail_output.value = f"// 重放失败: {exc}"
        self._safe_update()

    async def _on_copy_curl(self, e=None) -> None:
        if self._selected and self._selected.get("curl"):
            await ft.Clipboard().set(self._selected["curl"])
            self._page.show_dialog(ft.SnackBar(ft.Text("cURL 命令已复制"), duration=2000))

    def _on_send_curl(self, e=None) -> None:
        if self._selected and self._selected.get("curl"):
            send_to_tool(self._page, "dev.curl_convert", text=self._selected["curl"])

    def get_keepalive_status(self) -> dict:
        running = bool(
            getattr(self.proxy, "is_running", False)
            or getattr(self.proxy, "_server", None) is not None
        )
        detail = getattr(self, "_proxy_url", "") or ""
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": f"反向代理 {detail}".strip() if running else "",
        }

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
        self.proxy.stop()
        self.on_back = None
        self.content = None
