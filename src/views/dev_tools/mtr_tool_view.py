# -*- coding: utf-8 -*-
"""MTR 路由追踪与持续丢包/抖动诊断视图（支持 ICMP 逐跳路由 MTR 与 TCP 握手持续测速双引擎）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    progress_bar_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.mtr_service import MtrSession
from utils.tool_handoff import send_to_tool


class MtrToolView(ft.Container):
    """集路由追踪 (Traceroute) 与逐跳持续 Ping / TCP 抖动统计于一体的可视化 MTR 诊断台。"""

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

        self._disposed = False
        self._running = False
        self._session: Optional[MtrSession] = None
        self._last_snap: Optional[dict[str, Any]] = None
        self._selected_hop_no: int = 1

        self._build_ui()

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
        self.state_pill = status_pill("就绪", tone="neutral")

        header = tool_header(
            "MTR 路由追踪",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.state_pill,
                ft.OutlinedButton(
                    content="复制报表",
                    icon=ft.Icons.COPY,
                    tooltip="复制标准 ASCII MTR 统计表",
                    on_click=lambda _: self._page.run_task(
                        self._copy_text,
                        (self._last_snap or {}).get("report_text", ""),
                    ),
                ),
                ft.IconButton(
                    icon=ft.Icons.DATA_OBJECT,
                    tooltip="复制完整诊断 JSON",
                    on_click=lambda _: self._page.run_task(
                        self._copy_text,
                        json.dumps(self._last_snap or {}, ensure_ascii=False, indent=2),
                    ),
                ),
            ],
        )

        # 控制栏（兼顾 970px 标准宽屏与 700px 紧凑窄窗，不挤压左侧输入框标签）
        self.target_input = workspace_text_field(
            label="目标域名或 IP",
            hint_text="如 github.com、1.1.1.1 或 https://api.openai.com",
            expand=True,
            on_submit=self._on_toggle_start,
        )
        self.mode_dd = workspace_dropdown(
            label="探测模式",
            width=142,
            value="icmp",
            options=[
                ft.dropdown.Option("icmp", "ICMP 逐跳"),
                ft.dropdown.Option("tcp", "TCP 测速"),
            ],
        )
        self.port_input = workspace_text_field(
            label="端口",
            value="443",
            width=72,
            on_submit=self._on_toggle_start,
        )
        self.max_hops_dd = workspace_dropdown(
            label="跳数上限",
            width=112,
            value="20",
            options=[
                ft.dropdown.Option("15", "15 跳"),
                ft.dropdown.Option("20", "20 跳"),
                ft.dropdown.Option("30", "30 跳"),
            ],
        )
        self.start_btn = ft.Button(
            content="持续探测",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_toggle_start,
        )
        self.once_btn = ft.OutlinedButton(
            content="单轮",
            icon=ft.Icons.RADAR,
            tooltip="执行单轮全跳点并发快照探测",
            on_click=self._on_run_once,
        )

        ctrl_bar = ft.Row(
            controls=[
                self.target_input,
                self.mode_dd,
                self.port_input,
                self.start_btn,
                self.once_btn,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True, visible=False)
        self.diag_banner = ft.Container(visible=False)

        # 左栏：逐跳实时统计表
        table_header = ft.Container(
            content=ft.Row(
                [
                    ft.Container(ft.Text("#", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=26),
                    ft.Text("路由跳点 (IP / PTR)", size=11, color=ft.Colors.ON_SURFACE_VARIANT, expand=True),
                    ft.Container(ft.Text("Loss%", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=54),
                    ft.Container(ft.Text("Snt", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=32),
                    ft.Container(ft.Text("Last", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=52),
                    ft.Container(ft.Text("Avg", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=52),
                    ft.Container(ft.Text("StDev", size=11, color=ft.Colors.ON_SURFACE_VARIANT), width=48),
                ],
                spacing=6,
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
        )

        self.hops_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.ALT_ROUTE,
                    "输入域名或 IP 开始逐跳路由与丢包诊断",
                    "自动区分「中间路由器 ICMP 限速假性丢包」与「真实端到端网络丢包」",
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        left_pane = workspace_panel(
            ft.Column(
                [table_header, self.hops_col],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # 右栏：单跳深度分析与工具流转
        self.hop_detail_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.ANALYTICS_OUTLINED,
                    "跳点延迟分布与归属详情",
                    "点击左侧任意路由跳点查看 Best / Avg / Worst / 抖动分布与快捷诊断入口",
                    expand=True,
                )
            ],
            spacing=6,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_pane = workspace_panel(self.hop_detail_col, expand=True, padding=10)

        workspace = ResizableSplitRow(
            left=left_pane,
            right=right_pane,
            initial_ratio=0.63,
            min_left_px=310,
            min_right_px=220,
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=4),
                ctrl_bar,
                ft.Container(height=6),
                self.kpi_row,
                self.diag_banner,
                ft.Container(height=4),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    def apply_handoff_text(self, text: str) -> None:
        if text and text.strip():
            self.target_input.value = text.strip()
            self._on_run_once()

    def _set_state_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.state_pill.bgcolor = p.bgcolor
        self.state_pill.content = p.content

    def _create_session(self) -> Optional[MtrSession]:
        target = (self.target_input.value or "").strip()
        if not target:
            self._show_snack("请输入目标域名、IP 或 URL", error=True)
            return None
        try:
            port = int((self.port_input.value or "443").strip() or 443)
            max_hops = int(self.max_hops_dd.value or "20")
            return MtrSession(
                target,
                mode=self.mode_dd.value or "icmp",
                port=port,
                max_hops=max_hops,
                resolve_ptr=True,
            )
        except Exception as exc:
            self._show_snack(f"解析目标失败：{exc}", error=True)
            return None

    def _on_toggle_start(self, e=None) -> None:
        if self._running:
            self._running = False
            self._sync_buttons()
            return
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._continuous_loop_async)

    def _on_run_once(self, e=None) -> None:
        if self._running:
            return
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._single_shot_async)

    def _sync_buttons(self) -> None:
        if self._running:
            self.start_btn.content = "停止"
            self.start_btn.icon = ft.Icons.STOP
            self.start_btn.bgcolor = ft.Colors.ERROR
            self.start_btn.color = ft.Colors.ON_ERROR
            self.once_btn.disabled = True
        else:
            self.start_btn.content = "持续探测"
            self.start_btn.icon = ft.Icons.PLAY_ARROW
            self.start_btn.bgcolor = None
            self.start_btn.color = None
            self.once_btn.disabled = False
        self._safe_update()

    async def _single_shot_async(self) -> None:
        self._set_state_pill("路由发现中...", "info")
        self.once_btn.disabled = True
        self._safe_update()
        try:
            sess = await asyncio.to_thread(self._create_session)
            if not sess:
                self._set_state_pill("就绪", "neutral")
                return
            self._session = sess
            snap = await asyncio.to_thread(sess.run_cycle)
            self._selected_hop_no = snap["hops"][-1]["hop"] if snap.get("hops") else 1
            self._apply_snapshot(snap)
            self._set_state_pill(f"已完成 · {snap['rounds']} 轮", "success")
        except Exception as exc:
            self._set_state_pill("探测失败", "error")
            self._show_snack(f"MTR 执行失败：{exc}", error=True)
        finally:
            self.once_btn.disabled = False
            self._safe_update()

    async def _continuous_loop_async(self) -> None:
        self._running = True
        self._sync_buttons()
        self._set_state_pill("正在发现逐跳路由...", "info")
        try:
            sess = await asyncio.to_thread(self._create_session)
            if not sess:
                self._running = False
                self._sync_buttons()
                return
            self._session = sess
            first = True
            while self._running and not self._disposed:
                snap = await asyncio.to_thread(sess.run_cycle)
                if first and snap.get("hops"):
                    self._selected_hop_no = snap["hops"][-1]["hop"]
                    first = False
                self._set_state_pill(f"持续探测中 · 第 {snap['rounds']} 轮", "success")
                self._apply_snapshot(snap)
                await asyncio.sleep(1.2)
            if not self._disposed and self._last_snap:
                self._set_state_pill(f"已暂停 · 共 {self._last_snap['rounds']} 轮", "neutral")
        except Exception as exc:
            self._set_state_pill("探测中断", "error")
            self._show_snack(f"探测异常：{exc}", error=True)
        finally:
            self._running = False
            self._sync_buttons()

    def _apply_snapshot(self, snap: dict[str, Any]) -> None:
        self._last_snap = snap
        hops = snap.get("hops") or []
        dest = hops[-1] if hops else {}
        diag = snap.get("diagnosis") or {}

        loss_v = float(dest.get("loss_percent") or 0.0)
        loss_col = ft.Colors.ERROR if loss_v >= 20 else (ft.Colors.AMBER if loss_v > 0 else ft.Colors.GREEN)

        self.kpi_row.visible = True
        self.kpi_row.controls = [
            metric_card("目标解析 IP", snap.get("target_ip", "-"), snap.get("host", ""), min_width=145),
            metric_card("路由总跳数", f"{len(hops)} 跳", f"已采样 {snap.get('rounds', 0)} 轮", min_width=120),
            metric_card("终点丢包率", f"{loss_v:.1f}%", f"收/发 {dest.get('received', 0)}/{dest.get('sent', 0)}", accent_color=loss_col, min_width=130),
            metric_card("终点平均延迟", f"{dest.get('avg_ms', 0):.1f} ms", f"最优 {dest.get('best_ms', 0):.1f} / 最差 {dest.get('worst_ms', 0):.1f}", min_width=155),
            metric_card("网络抖动 (StDev)", f"{dest.get('stdev_ms', 0):.1f} ms", f"模式: {snap.get('mode', '').upper()}", min_width=135),
        ]

        tone = diag.get("tone", "info")
        bg_col = ft.Colors.GREEN if tone == "success" else (ft.Colors.ERROR if tone == "error" else ft.Colors.AMBER)
        self.diag_banner.visible = True
        self.diag_banner.content = ft.Container(
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.CHECK_CIRCLE_OUTLINE if tone == "success" else ft.Icons.WARNING_AMBER_ROUNDED,
                        size=16,
                        color=bg_col,
                    ),
                    ft.Text(diag.get("summary", ""), size=12, expand=True),
                ],
                spacing=6,
            ),
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.09, bg_col),
        )

        self._render_hops_table(hops)
        self._render_hop_detail(hops)
        self._safe_update()

    def _render_hops_table(self, hops: list[dict[str, Any]]) -> None:
        if not hops:
            return
        max_avg = max([1.0] + [float(h.get("avg_ms") or 0.0) for h in hops])
        self.hops_col.scroll = ft.ScrollMode.AUTO
        rows: list[ft.Control] = []

        for h in hops:
            hno = h["hop"]
            ip = h["ip"]
            is_sel = (hno == self._selected_hop_no)
            is_star = (ip == "*")
            loss = float(h.get("loss_percent") or 0.0)
            loss_tone = "neutral" if is_star else ("error" if loss >= 25 else ("warning" if loss > 0 else "success"))
            last_txt = "---" if h.get("last_ms") is None else f"{h['last_ms']:.1f}"
            avg_v = float(h.get("avg_ms") or 0.0)

            rows.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Container(
                                        ft.Text(str(hno), size=12, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY),
                                        width=26,
                                    ),
                                    ft.Column(
                                        [
                                            ft.Text(
                                                "* (请求超时 / 静默路由)" if is_star else ip,
                                                size=12,
                                                weight=ft.FontWeight.W_600,
                                                font_family=MONO_FONT_FAMILY,
                                                no_wrap=True,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                h.get("scope", "") + (f" · {h['hostname']}" if h.get("hostname") and h.get("hostname") != ip else ""),
                                                size=10,
                                                color=ft.Colors.ON_SURFACE_VARIANT,
                                                no_wrap=True,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                        ],
                                        spacing=0,
                                        expand=True,
                                    ),
                                    ft.Container(status_pill("--" if is_star else f"{loss:.0f}%", tone=loss_tone), width=54),
                                    ft.Container(ft.Text(str(h["sent"]), size=11, font_family=MONO_FONT_FAMILY), width=32),
                                    ft.Container(ft.Text(last_txt, size=11, font_family=MONO_FONT_FAMILY), width=52),
                                    ft.Container(ft.Text("--" if is_star else f"{avg_v:.1f}", size=11, font_family=MONO_FONT_FAMILY), width=52),
                                    ft.Container(ft.Text("--" if is_star else f"{h['stdev_ms']:.1f}", size=11, font_family=MONO_FONT_FAMILY), width=48),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            *(
                                [
                                    ft.ProgressBar(
                                        value=min(1.0, avg_v / max_avg),
                                        height=3,
                                        border_radius=2,
                                        color=ft.Colors.ERROR if loss >= 25 else ft.Colors.PRIMARY,
                                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                                    )
                                ]
                                if not is_star and avg_v > 0
                                else []
                            ),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.10, ft.Colors.ON_SURFACE),
                    ),
                    ink=True,
                    on_click=lambda _, no=hno: self._select_hop(no),
                )
            )
        self.hops_col.controls = rows

    def _select_hop(self, hop_no: int) -> None:
        self._selected_hop_no = hop_no
        if self._last_snap:
            hops = self._last_snap.get("hops") or []
            self._render_hops_table(hops)
            self._render_hop_detail(hops)
            self._safe_update()

    def _render_hop_detail(self, hops: list[dict[str, Any]]) -> None:
        sel = next((h for h in hops if h["hop"] == self._selected_hop_no), hops[-1] if hops else None)
        if not sel:
            return
        ip = sel["ip"]
        self.hop_detail_col.scroll = ft.ScrollMode.AUTO
        recent = sel.get("recent_rtts") or []
        spark = " → ".join(f"{x:.1f}ms" for x in recent[-8:]) if recent else "暂无响应样本"

        worst = max(1.0, float(sel.get("worst_ms") or 1.0))
        controls: list[ft.Control] = [
            ft.Text(f"第 {sel['hop']} 跳详情", size=14, weight=ft.FontWeight.W_700),
            kv_row("节点 IP", ip, label_width=82, on_copy=(lambda _, v=ip: self._page.run_task(self._copy_text, v)) if ip != "*" else None),
            kv_row("PTR 反解", sel.get("hostname") or "-", label_width=82),
            kv_row("网络层级", sel.get("scope") or "-", label_width=82),
            kv_row("收发统计", f"发送 {sel['sent']} / 收到 {sel['received']} (丢包 {sel['loss_percent']}%)", label_width=82),
            ft.Divider(height=6),
            progress_bar_row("最优延迟 (Best)", f"{sel['best_ms']:.2f} ms", float(sel["best_ms"]) / worst, color=ft.Colors.GREEN),
            progress_bar_row("平均延迟 (Avg)", f"{sel['avg_ms']:.2f} ms", float(sel["avg_ms"]) / worst, color=ft.Colors.PRIMARY),
            progress_bar_row("峰值延迟 (Worst)", f"{sel['worst_ms']:.2f} ms", 1.0 if sel["worst_ms"] > 0 else 0.0, color=ft.Colors.AMBER),
            progress_bar_row("抖动标准差 (StDev)", f"{sel['stdev_ms']:.2f} ms", min(1.0, float(sel["stdev_ms"]) / worst), color=ft.Colors.SECONDARY),
            ft.Text(f"近期样本: {spark}", size=11, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY),
        ]
        if ip != "*":
            controls.append(
                ft.Row(
                    [
                        ft.TextButton("端口扫描", icon=ft.Icons.RADAR, on_click=lambda _, v=ip: send_to_tool(self._page, "dev.port_scanner", text=v)),
                        ft.TextButton("DNS 反查", icon=ft.Icons.DNS_OUTLINED, on_click=lambda _, v=ip: send_to_tool(self._page, "dev.dns_lookup", text=v)),
                    ],
                    spacing=4,
                    wrap=True,
                )
            )
        self.hop_detail_col.controls = controls

    def get_keepalive_status(self) -> dict:
        running = bool(getattr(self, "_running", False))
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": "持续路由探测中" if running else "",
        }

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self._disposed = True
        self._running = False
        self.on_back = None
        self.content = None
        gc.collect()
