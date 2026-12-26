# -*- coding: utf-8 -*-
"""局域网静态文件服务器与扫码共享视图模块。"""

from __future__ import annotations

import base64
import webbrowser
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_pro_service import DevProService, LocalStaticServer
from utils.file_utils import get_directory_path


class LocalServerView(ft.Container):
    """一键将本地目录托管为局域网 HTTP 静态服务，自动生成扫码直达二维码。"""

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
        self.server = LocalStaticServer()
        self.server.on_event = self._on_server_event
        self._server_info: Optional[dict] = None
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "静态服务器",
            "一键启动本地/局域网 HTTP 静态托管，支持 CORS 跨域与手机扫码下载文件",
            self._on_back_click,
        )

        self.dir_input = workspace_text_field(
            label="共享目录路径",
            value="",
            hint_text="选择或拖入要托管共享的目录",
            expand=True,
            dense=True,
        )
        self.port_input = workspace_text_field(label="端口 (0=随机)", value="8080", width=120, dense=True)
        self.cors_switch = workspace_switch(label="启用 CORS", value=False)
        self.lan_switch = workspace_switch(label="允许局域网访问", value=False)
        self.info_panel = StructuredResultPanel(
            "服务状态与访问地址",
            empty_icon=ft.Icons.DNS_OUTLINED,
            empty_title="静态服务尚未启动",
            empty_hint="选择要共享的目录并点击「启动服务」，自动生成本机与局域网访问链接",
            expand=2,
        )
        self.qr_panel = WorkspacePreviewPanel(
            "手机扫码访问（同一局域网）",
            empty_icon=ft.Icons.QR_CODE_2,
            empty_title="等待服务启动",
            empty_hint="启动后自动生成局域网直达二维码",
            expand=1,
        )

        self.start_btn = ft.FilledButton("启动服务", icon=ft.Icons.PLAY_ARROW, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止服务", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop)

        path_row = ft.Row(
            controls=[
                self.dir_input,
                ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.END,
        )
        toolbar = ft.Row(
            controls=[
                self.port_input,
                ft.Row([self.cors_switch], tight=True),
                ft.Row([self.lan_switch], tight=True),
                self.start_btn,
                self.stop_btn,
                ft.OutlinedButton("浏览器打开", icon=ft.Icons.OPEN_IN_BROWSER, on_click=self._on_open_browser),
                ft.OutlinedButton("复制局域网地址", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.END,
        )

        body_row = ResizableSplitRow(
                       self.info_panel,
                       self.qr_panel,
                       page=self._page,
                       initial_ratio=0.64,
                   )

        self.content = ft.Column([header, path_row, toolbar, body_row], expand=True, spacing=10)
        self._last_lan_url = ""

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        p = Path(files[0])
        self.dir_input.value = str(p if p.is_dir() else p.parent)
        self._safe_update()

    async def _on_pick_dir(self, e=None) -> None:
        picked = await get_directory_path(self._page, dialog_title="选择要共享的目录")
        if picked:
            self.dir_input.value = picked
            self._safe_update()

    def _on_server_event(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_access_logs_async)
                return
            except Exception:
                pass
        self._render_running_panel()

    async def _sync_access_logs_async(self) -> None:
        self._render_running_panel()

    def _on_open_browser(self, e=None) -> None:
        if self._server_info and self._server_info.get("local_url"):
            webbrowser.open(self._server_info["local_url"])

    def _render_running_panel(self) -> None:
        info = self._server_info
        if not info or not self.server.is_running:
            return
        logs = self.server.get_access_logs()
        raw_txt = (
            f"本机访问: {info['local_url']}\n"
            f"局域网访问: {info['lan_url']}\n"
            f"托管目录: {info['root_dir']}"
        )
        log_controls: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(f"实时访问日志 ({len(logs)})", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Container(expand=True),
                    ft.TextButton("清空日志", on_click=lambda _: (self.server.clear_access_logs(), self._render_running_panel())),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        if not logs:
            log_controls.append(ft.Text("等待客户端访问…（手机扫码或浏览器打开后将在此实时滚出请求记录）", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        else:
            for item in logs[:30]:
                sc = int(item.get("status", 200))
                tone_color = ft.Colors.GREEN if 200 <= sc < 300 else (ft.Colors.AMBER if 300 <= sc < 500 else ft.Colors.ERROR)
                log_controls.append(
                    ft.Row(
                        [
                            ft.Text(item["time"], size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(str(sc), size=11, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, color=tone_color),
                            ft.Text(item["method"], size=11, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY),
                            ft.Text(item["path"], size=12, font_family=MONO_FONT_FAMILY, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(item["client_ip"], size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                    )
                )

        self.info_panel.set_sections(
            [
                ft.Row(
                    [
                        status_pill(f"运行中 · 端口 {info['port']}", tone="ok"),
                        status_pill("CORS 已开启" if self.cors_switch.value else "CORS 已关闭", tone="info" if self.cors_switch.value else "neutral"),
                        status_pill(f"已响应 {len(logs)} 次请求", tone="info"),
                    ],
                    spacing=8,
                    wrap=True,
                ),
                ft.Column(
                    [
                        kv_row("本机访问", info["local_url"], on_copy=lambda _, u=info["local_url"]: self._page.run_task(self._copy_text, u)),
                        kv_row("局域网访问", info["lan_url"], on_copy=lambda _, u=info["lan_url"]: self._page.run_task(self._copy_text, u)),
                        kv_row("托管目录", str(info["root_dir"])),
                    ],
                    spacing=0,
                ),
                ft.Divider(height=1),
                ft.Column(log_controls, spacing=4),
            ],
            raw_text=raw_txt,
        )
        self._safe_update()

    def _on_start(self, e=None) -> None:
        raw_dir = (self.dir_input.value or "").strip()
        if not raw_dir:
            self.info_panel.set_message("请先选择或输入要共享的目录路径", tone="info")
            self._safe_update()
            return
        try:
            port = int((self.port_input.value or "0").strip() or "0")
            host = "0.0.0.0" if self.lan_switch.value else "127.0.0.1"
            info = self.server.start(Path(raw_dir), host=host, port=port, cors=bool(self.cors_switch.value))
            self._server_info = info
            self._last_lan_url = info["lan_url"]
            qr_b64 = DevProService.qr_base64(info["lan_url"])
            self.qr_panel.set_image(base64.b64decode(qr_b64), meta=f":{info['port']}")
            self.start_btn.disabled = True
            self.stop_btn.disabled = False
            self._render_running_panel()
        except Exception as exc:
            self.info_panel.set_message(f"启动失败: {exc}", tone="error")
            self._safe_update()

    def _on_stop(self, e=None) -> None:
        self.server.stop()
        self._server_info = None
        self.info_panel.set_empty()
        self.qr_panel.clear()
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self._safe_update()

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("链接已复制"), duration=2000))

    async def _on_copy(self, e=None) -> None:
        if self._last_lan_url:
            await ft.Clipboard().set(self._last_lan_url)
            self._page.show_dialog(ft.SnackBar(ft.Text("局域网链接已复制"), duration=2000))

    def get_keepalive_status(self) -> dict:
        running = bool(getattr(self.server, "is_running", False))
        detail = self._last_lan_url or (f":{getattr(self.server, 'port', '')}" if running and getattr(self.server, "port", None) else "")
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": f"服务运行中 {detail}".strip() if running else "",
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
        self.server.stop()
        self.on_back = None
        self.content = None
