# -*- coding: utf-8 -*-
"""OpenAPI / Swagger 离线阅读器、客户端代码生成与本地 Mock Server 视图模块。"""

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
from services.dev_advanced_service import DevAdvancedService, OpenApiMockServer
from utils.file_utils import pick_files


class OpenApiMockView(ft.Container):
    """解析 OpenAPI/Swagger 规范，生成 TS/Python 请求客户端并一键启动本地 Mock API 服务。"""

    SUPPORTED_EXTENSIONS = {".yaml", ".yml", ".json"}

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
        self.mock_server = OpenApiMockServer()
        self.mock_server.on_event = self._on_mock_event
        self._mock_url = ""
        self._route_count = 0
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "OpenAPI Mock",
            "解析 OpenAPI 3 / Swagger 2 文档、生成 TS/Python 客户端代码，并一键起本地 Mock API 服务",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="输出视图",
            value="endpoints",
            width=175,
            dense=True,
            options=[
                ft.dropdown.Option(key="endpoints", text="接口清单与 Mock 示例"),
                ft.dropdown.Option(key="typescript", text="生成 TypeScript 客户端"),
                ft.dropdown.Option(key="python", text="生成 Python httpx 客户端"),
                ft.dropdown.Option(key="logs", text="实时请求日志"),
            ],
            on_select=lambda e: self._run(),
        )
        self.port_input = workspace_text_field(label="端口 (0=随机)", value="8787", width=115, dense=True)
        self.start_btn = ft.FilledButton("启动 Mock", icon=ft.Icons.PLAY_ARROW, on_click=self._on_start_mock)
        self.stop_btn = ft.OutlinedButton("停止 Mock", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop_mock)
        self.status_text = ft.Text("Mock 状态：未启动", size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)

        self.spec_input = workspace_text_field(
            label="OpenAPI / Swagger 源码 (YAML 或 JSON)",
            value="",
            hint_text="粘贴 OpenAPI / Swagger 规范，或点击「导入规范」打开文件...",
            multiline=True,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.output_field = workspace_text_field(
            label="解析结果 / 客户端代码",
            multiline=True,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                ft.OutlinedButton("导入规范", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                self.port_input,
                self.start_btn,
                self.stop_btn,
                ft.OutlinedButton("复制输出", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                self.status_text,
                ResizableSplitRow(
                    workspace_panel(self.spec_input, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mock_event(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_mock_event_async)
                return
            except Exception:
                pass
        self._refresh_mock_status()

    async def _sync_mock_event_async(self) -> None:
        self._refresh_mock_status()

    def _refresh_mock_status(self) -> None:
        if self.mock_server.is_running:
            logs = self.mock_server.get_access_logs()
            last_hit = f" · 最近 {logs[0]['method']} {logs[0]['path']} [{logs[0]['status']}]" if logs else ""
            self.status_text.value = f"Mock 运行中: {self._mock_url} （挂载 {self._route_count} 个接口 · 已响应 {len(logs)} 次{last_hit}）"
            if (self.mode_dropdown.value or "endpoints") == "logs":
                self.output_field.value = "\n".join(
                    f"[{x['time']}] {x['status']}  {x['method']:6s} {x['path']}  ({x['client_ip']})"
                    for x in logs
                ) or "// 等待客户端请求 Mock 接口..."
        self._safe_update()

    def _run(self) -> None:
        mode = self.mode_dropdown.value or "endpoints"
        raw = self.spec_input.value or ""
        if mode == "logs":
            logs = self.mock_server.get_access_logs()
            self.output_field.value = "\n".join(
                f"[{x['time']}] {x['status']}  {x['method']:6s} {x['path']}  ({x['client_ip']})"
                for x in logs
            ) or "// 等待客户端请求 Mock 接口..."
            self._safe_update()
            return
        if not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if self.mock_server.is_running:
                self._route_count = self.mock_server.reload_routes(raw)
                self._refresh_mock_status()
            if mode == "endpoints":
                parsed = DevAdvancedService.parse_openapi_spec(raw)
                self.output_field.value = json.dumps(parsed, ensure_ascii=False, indent=2)
            else:
                self.output_field.value = DevAdvancedService.generate_openapi_client(raw, language=mode)
        except Exception as exc:
            self.output_field.value = f"// 解析失败: {exc}"
        self._safe_update()

    def _on_start_mock(self, e=None) -> None:
        try:
            port = int((self.port_input.value or "0").strip() or "0")
            info = self.mock_server.start(self.spec_input.value or "", port=port)
            self._mock_url = info["url"]
            self._route_count = info["route_count"]
            self.status_text.value = f"Mock 运行中: {info['url']} （已挂载 {info['route_count']} 个接口，编辑左侧文档自动热重载）"
            self.start_btn.disabled = True
            self.stop_btn.disabled = False
        except Exception as exc:
            self.status_text.value = f"启动 Mock 失败: {exc}"
        self._safe_update()

    def _on_stop_mock(self, e=None) -> None:
        self.mock_server.stop()
        self.status_text.value = "Mock 状态：已停止"
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.spec_input.value = valid[0].read_text(encoding="utf-8", errors="replace")
            self._run()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 OpenAPI/Swagger 文件", allowed_extensions=["yaml", "yml", "json"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

    def get_keepalive_status(self) -> dict:
        running = bool(getattr(self.mock_server, "is_running", False))
        detail = getattr(self, "_mock_url", "") or ""
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": f"Mock 服务 {detail}".strip() if running else "",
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
        self.mock_server.stop()
        self.on_back = None
        self.content = None
