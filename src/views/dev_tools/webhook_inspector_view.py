# -*- coding: utf-8 -*-
"""本地 Webhook 抓包器（RequestBin）视图模块。"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import ResizableSplitRow, empty_state_box, status_pill, tool_header, workspace_panel, workspace_text_field
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_pro_service import WebhookCaptureServer
from utils.tool_handoff import send_to_tool


class WebhookInspectorView(ft.Container):
    """本地临时 HTTP Webhook 监听抓包与自定义 Mock 响应视图。"""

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
        self.capture = WebhookCaptureServer()
        self.capture.on_event = self._on_capture_event
        self._endpoint_url = ""
        self._selected_id: Optional[int] = None
        self._selected_rec: Optional[dict] = None
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "Webhook 抓包",
            "监听本地 HTTP 回调，实时查看 Method / Headers / Query / Body，并支持自定义 Mock 响应",
            self._on_back_click,
        )

        self.port_input = workspace_text_field(label="监听端口 (0=随机)", value="9090", width=130, dense=True, on_submit=self._on_start)
        self.status_code_input = workspace_text_field(label="Mock 状态码", value="200", width=110, dense=True, on_change=lambda _: self._hot_update_mock())
        self.mock_body_input = workspace_text_field(
            label="Mock 响应体 JSON（运行中修改即时热生效）",
            value='{"ok": true, "received": true}',
            expand=True,
            dense=True,
            on_change=lambda _: self._hot_update_mock(),
        )
        self.endpoint_text = ft.Text("状态：未监听", size=13, weight=ft.FontWeight.W_600, selectable=True)
        self.start_btn = ft.FilledButton("开始监听", icon=ft.Icons.CELL_TOWER, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop)

        self.list_column = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.CELL_TOWER,
                    "等待 Webhook 回调",
                    "点击「开始监听」后，发送到本机/局域网回调 URL 的请求将显示在此",
                )
            ],
            spacing=6,
            expand=True,
        )
        self.detail_output = workspace_text_field(
            label="选中请求完整详情 (Headers + Query + Body)",
            multiline=True,
            min_lines=16,
            read_only=True,
            expand=True,
        )

        config_bar = ft.Row(
            controls=[
                self.port_input,
                self.status_code_input,
                self.mock_body_input,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        toolbar = ft.Row(
            controls=[
                self.start_btn,
                self.stop_btn,
                ft.OutlinedButton("发测试请求", icon=ft.Icons.SEND, on_click=self._on_send_test),
                ft.OutlinedButton("复制回调 URL", icon=ft.Icons.COPY, on_click=self._on_copy_url),
                ft.OutlinedButton("转 HTTP 客户端", icon=ft.Icons.OPEN_IN_NEW, on_click=self._on_send_to_http_client),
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
                config_bar,
                toolbar,
                self.endpoint_text,
                ResizableSplitRow(
                    workspace_panel(self.list_column, expand=1),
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
            self.capture.set_mock_response(
                status_code=int((self.status_code_input.value or "200").strip()),
                body=self.mock_body_input.value or '{"ok": true}',
            )
            port = int((self.port_input.value or "0").strip() or "0")
            info = self.capture.start(host="0.0.0.0", port=port)
            self._endpoint_url = f"http://127.0.0.1:{info['port']}/webhook"
            self.endpoint_text.value = f"监听中 → 本机: {self._endpoint_url}  |  局域网: {info['lan_url']}"
            self.start_btn.disabled = True
            self.stop_btn.disabled = False
        except Exception as exc:
            self.endpoint_text.value = f"启动失败: {exc}"
        self._safe_update()

    def _on_stop(self, e=None) -> None:
        self.capture.stop()
        self.endpoint_text.value = "状态：已停止监听"
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self._safe_update()

    def _hot_update_mock(self) -> None:
        try:
            code = int((self.status_code_input.value or "200").strip() or "200")
            self.capture.set_mock_response(status_code=code, body=self.mock_body_input.value or '{"ok": true}')
        except Exception:
            pass

    def _on_capture_event(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_records_async)
                return
            except Exception:
                pass
        self._refresh_records(auto_select_latest=True)

    async def _sync_records_async(self) -> None:
        self._refresh_records(auto_select_latest=True)

    def _on_send_test(self, e=None) -> None:
        if not self.capture.is_running or not self._endpoint_url:
            self._page.show_dialog(ft.SnackBar(ft.Text("请先点击「开始监听」"), duration=1800))
            return
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._send_test_async)

    async def _send_test_async(self) -> None:
        url = f"{self._endpoint_url}?source=mtools_self_test"
        payload = json.dumps({"event": "webhook.ping", "message": "MTools 实时回调自测"}).encode("utf-8")

        def _post():
            req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json", "X-Webhook-Test": "1"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                resp.read()

        try:
            await asyncio.to_thread(_post)
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"测试请求失败: {exc}"), duration=2000))

    def _on_send_to_http_client(self, e=None) -> None:
        rec = self._selected_rec
        if not rec:
            return
        url = f"http://127.0.0.1:{self.capture.port or 9090}{rec.get('path', '/webhook')}"
        curl_parts = [f"curl -X {rec['method']} '{url}'"]
        for k, v in (rec.get("headers") or {}).items():
            if k.lower() not in ("host", "content-length"):
                curl_parts.append(f"-H '{k}: {v}'")
        if rec.get("body"):
            body_esc = str(rec["body"]).replace("'", "'\\''")
            curl_parts.append(f"-d '{body_esc}'")
        send_to_tool(self._page, "dev.http_client", text=" ".join(curl_parts))

    def _on_clear(self, e=None) -> None:
        self.capture.clear_records()
        self._selected_id = None
        self._selected_rec = None
        self.detail_output.value = ""
        self._refresh_records()

    def _refresh_records(self, auto_select_latest: bool = False) -> None:
        recs = self.capture.get_records()
        self.list_column.controls.clear()
        if not recs:
            self.list_column.scroll = None
            self.list_column.controls.append(
                empty_state_box(
                    ft.Icons.CELL_TOWER,
                    "等待 Webhook 回调",
                    "监听后收到请求将实时自动上屏，也可点击上方「发测试请求」立刻验证",
                )
            )
            self._safe_update()
            return
        if auto_select_latest or self._selected_id is None:
            self._selected_id = recs[0]["id"]
            self._selected_rec = recs[0]
            self.detail_output.value = json.dumps(recs[0], ensure_ascii=False, indent=2)
        self.list_column.scroll = ft.ScrollMode.AUTO
        for r in recs:
            selected = r["id"] == self._selected_id
            m_color = ft.Colors.GREEN if r["method"] == "GET" else (ft.Colors.PRIMARY if r["method"] == "POST" else ft.Colors.AMBER)
            btn = ft.Container(
                padding=8,
                border_radius=8,
                ink=True,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if selected else ft.Colors.TRANSPARENT,
                border=ft.Border.all(1, ft.Colors.PRIMARY if selected else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                on_click=lambda e, rec=r: self._select_record(rec),
                content=ft.Row(
                    [
                        ft.Text(r["method"], weight=ft.FontWeight.BOLD, width=54, size=12, color=m_color),
                        ft.Text(r["path"], expand=True, size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(r["time"], size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=6,
                ),
            )
            self.list_column.controls.append(btn)
        self._safe_update()

    def _select_record(self, rec: dict) -> None:
        self._selected_id = rec.get("id")
        self._selected_rec = rec
        self.detail_output.value = json.dumps(rec, ensure_ascii=False, indent=2)
        self._refresh_records(auto_select_latest=False)

    async def _on_copy_url(self, e=None) -> None:
        if self._endpoint_url:
            await ft.Clipboard().set(self._endpoint_url)
            self._page.show_dialog(ft.SnackBar(ft.Text("Webhook 地址已复制"), duration=2000))

    def get_keepalive_status(self) -> dict:
        running = bool(getattr(self.capture, "is_running", False))
        detail = getattr(self, "_endpoint_url", "") or ""
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": f"Webhook 监听 {detail}".strip() if running else "",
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
        self.capture.stop()
        self.on_back = None
        self.content = None
