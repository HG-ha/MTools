# -*- coding: utf-8 -*-
"""系统实时监控台视图（零新增依赖，基于 psutil 展示分核热力、实时网速/磁盘速率、本机 IP 与 Top 进程）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    progress_bar_row,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.system_monitor_service import SystemMonitorService


class SystemMonitorView(ft.Container):
    """本机 CPU / 内存 / 实时吞吐速率 / 网卡 IP / 实时进程排行一体视图。"""

    def __init__(
        self,
        page: ft.Page,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(
            expand=True,
            padding=ft.Padding.only(
                left=PADDING_MEDIUM,
                right=PADDING_MEDIUM,
                top=PADDING_MEDIUM,
                bottom=PADDING_MEDIUM,
            ),
        )
        self._page = page
        self.on_back = on_back
        self.service = SystemMonitorService()

        self._disposed = False
        self._auto_refresh = True
        self._left_tab = "cpu"
        self._sort_by = "cpu"
        self._last_snapshot: dict[str, Any] = {}

        self._build_ui()
        self._refresh_sync()

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._auto_loop)

    def _safe_update(self) -> None:
        try:
            if not self._disposed and getattr(self, "_page", None) is not None and type(self._page).__name__ != "MagicMock":
                self.update()
        except Exception:
            pass

    def _show_snack(self, text: str, *, error: bool = False) -> None:
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2000,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack("已复制到剪贴板")

    def _build_ui(self) -> None:
        self.auto_switch = workspace_switch(
            value=True,
            scale=0.85,
            on_change=self._on_toggle_auto,
        )
        self.host_pill = status_pill("采集中...", tone="info")

        header = tool_header(
            "系统监控",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.host_pill,
                ft.Row(
                    [ft.Text("自动 (1.5s)", size=12, color=ft.Colors.ON_SURFACE_VARIANT), self.auto_switch],
                    spacing=4,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.OutlinedButton(
                    content="刷新",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _: self._refresh_sync(),
                ),
                ft.IconButton(
                    icon=ft.Icons.COPY_ALL_OUTLINED,
                    tooltip="复制当前系统监控快照 JSON",
                    on_click=lambda _: self._page.run_task(
                        self._copy_text,
                        json.dumps(self._last_snapshot, ensure_ascii=False, indent=2),
                    ),
                ),
            ],
        )

        # 顶部实时 KPI 指标卡组
        self.kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True)

        # 左栏：CPU 核心热力 / 网卡与本机 IP / 存储与交换分区
        self.left_tabs, self._set_left_tab = segmented_tabs(
            [
                ("cpu", "CPU 分核", ft.Icons.MEMORY),
                ("net", "网卡与 IP", ft.Icons.LAN_OUTLINED),
                ("storage", "内存与存储", ft.Icons.STORAGE_OUTLINED),
            ],
            "cpu",
            self._on_switch_left_tab,
        )
        self.left_body_col = ft.Column(
            spacing=4,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row([self.left_tabs], scroll=ft.ScrollMode.AUTO),
                    self.left_body_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # 右栏：实时 Top 进程排行 + 搜索过滤 + 排序切换 + 安全结束进程
        self.proc_search = workspace_text_field(
            hint_text="搜索进程名 / PID / 用户...",
            prefix_icon=ft.Icons.SEARCH,
            expand=True,
            on_change=lambda _: self._refresh_sync(),
        )
        self.sort_tabs, self._set_sort_tab = segmented_tabs(
            [
                ("cpu", "按 CPU", ft.Icons.SPEED),
                ("memory", "按内存", ft.Icons.PIE_CHART_OUTLINE),
            ],
            "cpu",
            self._on_switch_sort,
        )
        self.proc_list_col = ft.Column(
            spacing=3,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        proc_header = ft.Container(
            content=ft.Row(
                [
                    ft.Container(ft.Text("PID", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=58),
                    ft.Text("进程名称", size=11, color=ft.Colors.ON_SURFACE_VARIANT, expand=True),
                    ft.Container(ft.Text("CPU", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=62),
                    ft.Container(ft.Text("内存", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=76),
                    ft.Container(ft.Text("操作", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=36),
                ],
                spacing=6,
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
        )

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [self.proc_search, self.sort_tabs],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    proc_header,
                    self.proc_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        workspace = ResizableSplitRow(
            left=left_pane,
            right=right_pane,
            initial_ratio=0.41,
            min_left_px=230,
            min_right_px=280,
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                self.kpi_row,
                ft.Container(height=8),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    def _on_toggle_auto(self, e) -> None:
        self._auto_refresh = bool(self.auto_switch.value)

    def _on_switch_left_tab(self, key: str) -> None:
        self._left_tab = key
        self._render_left_pane()
        self._safe_update()

    def _on_switch_sort(self, key: str) -> None:
        self._sort_by = key
        self._refresh_sync()

    async def _auto_loop(self) -> None:
        from utils.lifecycle import is_control_mounted

        while not self._disposed:
            await asyncio.sleep(1.5)
            if self._disposed:
                break
            if self._auto_refresh and is_control_mounted(self):
                try:
                    snap = await asyncio.to_thread(
                        self.service.sample_snapshot,
                        top_n=30,
                        sort_by=self._sort_by,
                        query=self.proc_search.value or "",
                    )
                    self._apply_snapshot(snap)
                    self._safe_update()
                except Exception:
                    pass

    def _refresh_sync(self) -> None:
        try:
            snap = self.service.sample_snapshot(
                top_n=30,
                sort_by=self._sort_by,
                query=self.proc_search.value or "",
            )
            self._apply_snapshot(snap)
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"采集失败：{exc}", error=True)

    def _apply_snapshot(self, snap: dict[str, Any]) -> None:
        self._last_snapshot = snap
        cpu = snap.get("cpu") or {}
        mem = snap.get("memory") or {}
        net = snap.get("network") or {}
        disk = snap.get("disk") or {}
        bat = snap.get("battery")

        pill = status_pill(f"运行 {snap.get('uptime_human', '-')}", tone="info")
        self.host_pill.bgcolor = pill.bgcolor
        self.host_pill.content = pill.content

        load_sub = f"{cpu.get('physical_cores', 1)}核/{cpu.get('logical_cores', 1)}线程"
        if cpu.get("load_avg"):
            la = cpu["load_avg"]
            load_sub += f" · Load {la[0]}"

        cpu_pct = float(cpu.get("total_percent") or 0.0)
        cpu_color = ft.Colors.ERROR if cpu_pct >= 85 else (ft.Colors.AMBER if cpu_pct >= 60 else ft.Colors.PRIMARY)

        mem_pct = float(mem.get("percent") or 0.0)
        mem_color = ft.Colors.ERROR if mem_pct >= 88 else (ft.Colors.AMBER if mem_pct >= 72 else ft.Colors.PRIMARY)

        bat_val = f"{bat['percent']:.0f}% ({'充电中' if bat.get('power_plugged') else '电池供电'})" if bat else "AC 电源"

        self.kpi_row.controls = [
            metric_card("CPU 总负载", f"{cpu_pct:.1f}%", load_sub, accent_color=cpu_color, min_width=145),
            metric_card(
                "物理内存",
                f"{mem_pct:.1f}%",
                f"{mem.get('used_human', '-')} / {mem.get('total_human', '-')}",
                accent_color=mem_color,
                min_width=155,
            ),
            metric_card(
                "实时网速",
                f"↓ {net.get('down_rate', '0 B/s')}",
                f"↑ {net.get('up_rate', '0 B/s')}",
                accent_color=ft.Colors.TEAL,
                min_width=150,
            ),
            metric_card(
                "磁盘吞吐 / 余量",
                f"余 {disk.get('free_human', '-')}",
                f"R {disk.get('read_rate', '0 B/s')} · W {disk.get('write_rate', '0 B/s')}",
                min_width=165,
            ),
            metric_card("供电与续航", bat_val, snap.get("platform", ""), min_width=145),
        ]

        self._render_left_pane()
        self._render_processes(snap.get("processes") or [])

    def _render_left_pane(self) -> None:
        snap = self._last_snapshot
        if not snap:
            return
        if self._left_tab == "cpu":
            cores = (snap.get("cpu") or {}).get("per_core_percent") or []
            bars: list[ft.Control] = []
            for idx, pct in enumerate(cores):
                col = ft.Colors.ERROR if pct >= 85 else (ft.Colors.AMBER if pct >= 60 else ft.Colors.PRIMARY)
                bars.append(progress_bar_row(f"Core {idx + 1:02d}", f"{pct:5.1f}%", pct / 100.0, color=col))
            self.left_body_col.controls = bars or [empty_state_box(ft.Icons.MEMORY, "暂无分核数据", "", expand=True)]
        elif self._left_tab == "net":
            ifaces = snap.get("interfaces") or []
            cards: list[ft.Control] = []
            for iface in ifaces:
                v4 = ", ".join(iface.get("ipv4") or []) or "-"
                v6 = (iface.get("ipv6") or [""])[0]
                cards.append(
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text(iface["name"], size=13, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY),
                                        status_pill("UP" if iface.get("is_up") else "DOWN", tone="success" if iface.get("is_up") else "neutral"),
                                        ft.Container(expand=True),
                                        *(
                                            [
                                                ft.IconButton(
                                                    icon=ft.Icons.COPY,
                                                    icon_size=14,
                                                    tooltip="复制 IPv4 地址",
                                                    on_click=lambda _, ip=v4: self._page.run_task(self._copy_text, ip),
                                                )
                                            ]
                                            if v4 != "-"
                                            else []
                                        ),
                                    ],
                                    spacing=6,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(f"IPv4: {v4}", size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                                *([ft.Text(f"IPv6: {v6}", size=11, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY, selectable=True)] if v6 else []),
                                *([ft.Text(f"MAC:  {iface['mac']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY)] if iface.get("mac") else []),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                        padding=8,
                        border_radius=8,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                    )
                )
            self.left_body_col.controls = cards or [empty_state_box(ft.Icons.LAN_OUTLINED, "未检测到活动网卡", "", expand=True)]
        else:
            mem = snap.get("memory") or {}
            swap = snap.get("swap") or {}
            disk = snap.get("disk") or {}
            net = snap.get("network") or {}
            self.left_body_col.controls = [
                progress_bar_row(
                    "物理内存 (RAM)",
                    f"{mem.get('used_human', '-')} / {mem.get('total_human', '-')} ({mem.get('percent', 0)}%)",
                    float(mem.get("percent") or 0) / 100.0,
                ),
                progress_bar_row(
                    "交换分区 (Swap)",
                    f"{swap.get('used_human', '-')} / {swap.get('total_human', '-')} ({swap.get('percent', 0)}%)",
                    float(swap.get("percent") or 0) / 100.0,
                    color=ft.Colors.SECONDARY,
                ),
                progress_bar_row(
                    "系统主盘 (/)",
                    f"{disk.get('used_human', '-')} / {disk.get('total_human', '-')} ({disk.get('percent', 0)}%)",
                    float(disk.get("percent") or 0) / 100.0,
                    color=ft.Colors.TERTIARY,
                ),
                ft.Divider(height=8),
                kv_row("可用内存", str(mem.get("available_human", "-")), label_width=95),
                kv_row("磁盘剩余", str(disk.get("free_human", "-")), label_width=95),
                kv_row("累计发送流量", str(net.get("sent_human", "-")), label_width=95),
                kv_row("累计接收流量", str(net.get("recv_human", "-")), label_width=95),
            ]

    def _render_processes(self, procs: list[dict[str, Any]]) -> None:
        if not procs:
            self.proc_list_col.controls = [
                empty_state_box(ft.Icons.SEARCH_OFF, "无匹配进程", "请尝试修改搜索关键词", expand=True)
            ]
            return
        rows: list[ft.Control] = []
        for p in procs:
            pid = p["pid"]
            cpu_v = float(p.get("cpu_percent") or 0.0)
            cpu_col = ft.Colors.ERROR if cpu_v >= 80 else (ft.Colors.PRIMARY if cpu_v >= 15 else ft.Colors.ON_SURFACE)
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Container(
                                ft.Text(str(pid), size=12, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                                width=58,
                            ),
                            ft.Column(
                                [
                                    ft.Text(p["name"], size=12, weight=ft.FontWeight.W_500, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(p.get("username") or "-", size=10, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                                ],
                                spacing=0,
                                expand=True,
                            ),
                            ft.Container(
                                ft.Text(f"{cpu_v:5.1f}%", size=12, font_family=MONO_FONT_FAMILY, color=cpu_col, weight=ft.FontWeight.W_600 if cpu_v >= 15 else None),
                                width=62,
                            ),
                            ft.Container(
                                ft.Text(f"{p['rss_mb']:.1f}M", size=12, font_family=MONO_FONT_FAMILY),
                                width=76,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                                icon_size=16,
                                icon_color=ft.Colors.ERROR,
                                tooltip=f"结束进程 {p['name']} (PID {pid})",
                                on_click=lambda _, item=p: self._confirm_kill(item),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                    border_radius=6,
                    bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.ON_SURFACE),
                )
            )
        self.proc_list_col.controls = rows

    def _confirm_kill(self, proc_item: dict[str, Any]) -> None:
        pid = proc_item["pid"]
        name = proc_item["name"]

        def _do(force: bool) -> None:
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg)
            try:
                res = self.service.terminate_process(pid, force=force)
                self._show_snack(f"已向 {res['name']} (PID {pid}) 发送 {res['action']}")
                self._refresh_sync()
            except Exception as exc:
                self._show_snack(f"结束进程失败：{exc}", error=True)

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("确认结束进程"),
            content=ft.Text(f"确定要结束进程「{name}」(PID: {pid}) 吗？"),
            actions=[
                ft.TextButton("取消", on_click=lambda _: __import__("utils.lifecycle", fromlist=["close_dialog"]).close_dialog(self._page, dlg)),
                ft.OutlinedButton("温和退出 (SIGTERM)", on_click=lambda _: _do(False)),
                ft.Button("强制杀死 (SIGKILL)", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=lambda _: _do(True)),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_back_click(self) -> None:
        self._disposed = True
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self._disposed = True
        self.on_back = None
        self.content = None
        gc.collect()
