# -*- coding: utf-8 -*-
"""本机端口占用与系统进程监测视图模块。"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
    empty_state_box,
    metric_card,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_sys_service import DevSysService
from utils.lifecycle import close_dialog


class PortProcessView(ft.Container):
    """查看本机监听端口与占用进程，实时监测 CPU/内存/磁盘/网络状态。"""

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
        self._disposed = False
        self._auto_loop_running = False
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "端口进程",
            "快速定位被占用的本地开发端口（PID/进程名/命令行）并查看系统资源快照",
            self._on_back_click,
        )

        self.metrics_row = ft.Row(spacing=8, run_spacing=8, wrap=True)
        self.filter_input = workspace_text_field(
            label="过滤端口或进程名",
            hint_text="如 8080 / python / node",
            value="",
            width=240,
            dense=True,
            on_change=lambda e: self._refresh_sync(),
        )
        self.proto_dropdown = workspace_dropdown(
            label="协议",
            value="all",
            width=110,
            dense=True,
            options=[
                ft.dropdown.Option(key="all", text="全部"),
                ft.dropdown.Option(key="tcp", text="TCP"),
                ft.dropdown.Option(key="udp", text="UDP"),
            ],
            on_select=lambda e: self._refresh_sync(),
        )
        self.listen_switch = workspace_switch(
            label="仅 LISTEN 端口",
            value=True,
            on_change=lambda e: self._refresh_sync(),
        )
        self.auto_refresh_switch = workspace_switch(
            label="自动刷新 (2s)",
            value=False,
            on_change=self._on_toggle_auto_refresh,
        )
        self.count_label = ft.Text("0 条记录", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.rows_column = ft.Column(spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)

        toolbar = ft.Row(
            controls=[
                self.filter_input,
                self.proto_dropdown,
                ft.Row([self.listen_switch], tight=True),
                ft.Row([self.auto_refresh_switch], tight=True),
                ft.FilledButton("刷新", icon=ft.Icons.REFRESH, on_click=self._on_refresh_click),
                self.count_label,
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        table_header = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border_radius=8,
            content=ft.Row(
                controls=[
                    ft.Text("端口", width=60, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("协议", width=42, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("本地地址", width=118, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("状态", width=62, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("PID", width=56, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("进程名", width=115, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                    ft.Text("命令 / 路径", expand=True, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text("操作", width=36, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                ],
                spacing=6,
            ),
        )

        self.content = ft.Column(
            controls=[
                header,
                self.metrics_row,
                toolbar,
                workspace_panel(
                    ft.Column(
                        controls=[table_header, self.rows_column],
                        expand=True,
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    expand=True,
                ),
            ],
            expand=True,
            spacing=10,
        )
        self._refresh_sync()

    def _on_refresh_click(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._refresh_async)
        else:
            self._refresh_sync()

    async def _refresh_async(self) -> None:
        snap, items = await asyncio.to_thread(self._collect_data)
        self._render_data(snap, items)

    def _collect_data(self):
        snap = self.service.get_system_snapshot()
        items = self.service.list_listening_ports(
            filter_text=self.filter_input.value or "",
            listen_only=bool(self.listen_switch.value),
            protocol=self.proto_dropdown.value or "all",
        )
        return snap, items

    def _refresh_sync(self) -> None:
        try:
            snap, items = self._collect_data()
            self._render_data(snap, items)
        except Exception as exc:
            self.count_label.value = f"读取系统状态失败: {exc}"
            self._safe_update()

    def _render_data(self, snap: dict, items: list[dict]) -> None:
        self.metrics_row.controls = [
            metric_card("CPU", f"{snap['cpu_percent']}%", subtitle=f"{snap['cpu_count_logical']} 逻辑核", min_width=145),
            metric_card("内存", f"{snap['memory_percent']}%", subtitle=f"{snap['memory_used_gb']}/{snap['memory_total_gb']} GB", min_width=165),
            metric_card("磁盘", f"{snap['disk_percent']}%", subtitle=f"{snap['disk_used_gb']}/{snap['disk_total_gb']} GB", min_width=165),
            metric_card("网络收发", f"{snap['net_recv_mb']} MB", subtitle=f"发送 {snap['net_sent_mb']} MB", min_width=165),
        ]
        if sys.platform == "darwin" and hasattr(os, "geteuid") and os.geteuid() != 0:
            self.count_label.value = f"共 {len(items)} 条端口记录（非 root 模式仅展示当前用户进程）"
        else:
            self.count_label.value = f"共 {len(items)} 条端口记录"
        self.rows_column.controls.clear()
        if not items:
            self.rows_column.scroll = None
            self.rows_column.controls.append(
                empty_state_box(ft.Icons.LAN_OUTLINED, "无匹配端口记录", "请放宽过滤关键字或关闭「仅 LISTEN 端口」")
            )
            self._safe_update()
            return
        self.rows_column.scroll = ft.ScrollMode.AUTO

        for item in items[:200]:
            pid = item.get("pid")
            name = item.get("name") or "-"
            cmd = item.get("cmdline") or ""
            card = ft.Container(
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                border_radius=8,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
                content=ft.Row(
                    controls=[
                        ft.Text(f":{item['port']}", width=60, weight=ft.FontWeight.BOLD, selectable=True, font_family=MONO_FONT_FAMILY, no_wrap=True),
                        ft.Text(item["protocol"], width=42, size=12, no_wrap=True),
                        ft.Text(item["local_addr"], width=118, size=12, selectable=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(item["status"], width=62, size=12, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(str(pid or "-"), width=56, size=12, selectable=True, no_wrap=True),
                        ft.Text(name, width=115, weight=ft.FontWeight.W_500, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(cmd, expand=True, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.IconButton(
                            icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                            icon_size=18,
                            tooltip="结束进程",
                            disabled=pid is None,
                            on_click=lambda e, p=pid, n=name: self._confirm_kill(p, n),
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            self.rows_column.controls.append(card)
        self._safe_update()

    def _confirm_kill(self, pid: Optional[int], name: str) -> None:
        if pid is None:
            return

        def _close(e=None):
            close_dialog(self._page)

        def _do_kill(e=None):
            close_dialog(self._page)
            ok, msg = self.service.terminate_process(int(pid), force=False)
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2500))
            if ok:
                self._on_refresh_click()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("确认结束进程"),
            content=ft.Text(f"确定向进程 {name} (PID={pid}) 发送终止信号吗？"),
            actions=[
                ft.TextButton("取消", on_click=_close),
                ft.FilledButton("确认结束", on_click=_do_kill),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._page.show_dialog(dlg)

    def _on_toggle_auto_refresh(self, e=None) -> None:
        if bool(self.auto_refresh_switch.value) and not self._auto_loop_running and not self._disposed:
            if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
                self._auto_loop_running = True
                self._page.run_task(self._auto_refresh_loop)

    async def _auto_refresh_loop(self) -> None:
        from utils.lifecycle import is_control_mounted

        try:
            while not self._disposed and self.content is not None and bool(self.auto_refresh_switch.value):
                await asyncio.sleep(2.0)
                if self._disposed or self.content is None or not bool(self.auto_refresh_switch.value):
                    break
                if is_control_mounted(self):
                    await self._refresh_async()
        finally:
            self._auto_loop_running = False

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
