# -*- coding: utf-8 -*-
"""HTTP 链路耗时剖析、安全响应头审计与批量 URL 巡检视图模块。"""

from __future__ import annotations

import asyncio
import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    kv_row,
    metric_card,
    progress_bar_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_advanced_service import DevAdvancedService


class HttpProbeView(ft.Container):
    """拆解 DNS/TCP/TLS/TTFB 瀑布耗时、审计安全响应头评级，或并发巡检批量 URL。"""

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
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "HTTP 诊断",
            "拆解 DNS/TCP/TLS/TTFB/下载各阶段毫秒耗时、评分安全响应头，并支持批量 URL 存活巡检",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="检测模式",
            value="timing",
            width=210,
            dense=True,
            options=[
                ft.dropdown.Option(key="timing", text="链路耗时瀑布剖析"),
                ft.dropdown.Option(key="security", text="安全响应头评级审计"),
                ft.dropdown.Option(key="batch", text="批量 URL 并发巡检"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.url_input = workspace_text_field(
            label="目标 URL",
            value="",
            hint_text="https://example.com",
            expand=True,
            dense=True,
            on_submit=self._on_run_click,
        )
        self.batch_input = workspace_text_field(
            label="批量 URL 列表（每行一个）",
            value="",
            hint_text="每行输入一个待巡检 URL...",
            multiline=True,
            expand=True,
        )
        self.batch_panel = workspace_panel(self.batch_input, expand=1)
        self.batch_panel.visible = False

        self.result_panel = StructuredResultPanel(
            "检测与审计报告",
            empty_icon=ft.Icons.NETWORK_CHECK,
            empty_title="输入 URL 开始链路耗时与安全审计",
            empty_hint="可拆解 DNS / TCP / TLS / TTFB / 下载瀑布耗时、安全头评分或批量 URL 巡检",
            expand=2,
        )
        self.run_btn = ft.FilledButton("开始检测", icon=ft.Icons.NETWORK_CHECK, on_click=self._on_run_click)

        top_row = ft.Row(
            controls=[
                self.mode_dropdown,
                self.url_input,
                self.run_btn,
                ft.OutlinedButton("复制报告", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                top_row,
                ResizableSplitRow(
                    self.batch_panel,
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.38,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_batch = (self.mode_dropdown.value or "timing") == "batch"
        self.batch_panel.visible = is_batch
        self.url_input.visible = not is_batch
        self._safe_update()

    def _on_run_click(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        mode = self.mode_dropdown.value or "timing"
        if mode == "batch" and not (self.batch_input.value or "").strip():
            self.result_panel.set_message("请先在左侧输入至少一个待巡检 URL", tone="info")
            self._safe_update()
            return
        if mode != "batch" and not (self.url_input.value or "").strip():
            self.result_panel.set_message("请先输入要检测的目标 URL", tone="info")
            self._safe_update()
            return

        self.run_btn.disabled = True
        self.result_panel.set_message("正在探测网络链路，请稍候...", tone="info")
        self._safe_update()
        try:
            if mode == "timing":
                res = await asyncio.to_thread(DevAdvancedService.probe_http_timing, self.url_input.value or "")
                tm = res["timings_ms"]
                total = max(0.1, float(tm.get("total", 1.0)))
                raw_json = json.dumps(res, ensure_ascii=False, indent=2)
                code = res.get("status_code", 0)
                kpis = ft.Row(
                    [
                        metric_card("HTTP 状态码", str(code), accent_color=ft.Colors.GREEN if 200 <= code < 400 else ft.Colors.ERROR, min_width=115),
                        metric_card("总耗时", f"{tm['total']:.1f} ms", accent_color=ft.Colors.PRIMARY, min_width=125),
                        metric_card("TTFB 首字节", f"{tm['ttfb']:.1f} ms", min_width=125),
                        metric_card("TLS 协议", str(res.get("tls_version") or "Plain HTTP"), min_width=130),
                        metric_card("响应体大小", f"{res.get('response_bytes', 0)} B", min_width=125),
                    ],
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                )
                bars = ft.Column(
                    [
                        progress_bar_row("DNS 解析", f"{tm['dns']:.2f} ms", tm["dns"] / total, color=ft.Colors.CYAN),
                        progress_bar_row("TCP 握手", f"{tm['tcp']:.2f} ms", tm["tcp"] / total, color=ft.Colors.BLUE),
                        progress_bar_row("TLS 握手", f"{tm['tls']:.2f} ms", tm["tls"] / total, color=ft.Colors.PURPLE),
                        progress_bar_row("TTFB 等待", f"{tm['ttfb']:.2f} ms", tm["ttfb"] / total, color=ft.Colors.GREEN),
                        progress_bar_row("内容下载", f"{tm['download']:.2f} ms", tm["download"] / total, color=ft.Colors.AMBER),
                    ],
                    spacing=4,
                )
                meta = ft.Column(
                    [
                        kv_row("目标 URL", str(res.get("url", ""))),
                        kv_row("远端 IP:Port", f"{res.get('ip', '-')}:{res.get('port', '-')}"),
                        kv_row("加密套件", str(res.get("tls_cipher") or "-")),
                    ],
                    spacing=0,
                )
                self.result_panel.set_sections([kpis, bars, meta], raw_text=raw_json)
            elif mode == "security":
                res = await asyncio.to_thread(DevAdvancedService.audit_security_headers, self.url_input.value or "")
                raw_json = json.dumps(res, ensure_ascii=False, indent=2)
                grade = str(res.get("grade", "-"))
                score = res.get("score", 0)
                kpis = ft.Row(
                    [
                        metric_card("安全评级", grade, accent_color=ft.Colors.GREEN if grade in ("A+", "A", "B") else ft.Colors.AMBER, min_width=115),
                        metric_card("综合得分", f"{score} / 100", min_width=125),
                        metric_card("HTTP 状态码", str(res.get("status_code", "-")), min_width=120),
                    ],
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                )
                checks = res.get("checks") or res.get("headers") or []
                rows: list[ft.Control] = []
                if isinstance(checks, list):
                    for ch in checks:
                        ok = bool(ch.get("present") or ch.get("ok"))
                        rows.append(
                            ft.Container(
                                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))),
                                content=ft.Row(
                                    [
                                        status_pill("通过" if ok else "缺失", tone="ok" if ok else "warn"),
                                        ft.Text(str(ch.get("header") or ch.get("name") or ""), width=210, size=12, weight=ft.FontWeight.W_600),
                                        ft.Text(str(ch.get("value") or ch.get("advice") or "-"), expand=True, size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True),
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            )
                        )
                elif isinstance(checks, dict):
                    rows = [kv_row(str(k), str(v)) for k, v in checks.items()]
                self.result_panel.set_sections([kpis, ft.Column(rows, spacing=0)], raw_text=raw_json)
            else:
                urls = [u.strip() for u in (self.batch_input.value or "").splitlines() if u.strip()]
                res = await DevAdvancedService.batch_check_urls_async(urls)
                raw_json = json.dumps(res, ensure_ascii=False, indent=2)
                items = res.get("results") or (res if isinstance(res, list) else [])
                ok_cnt = sum(1 for it in items if isinstance(it, dict) and (it.get("ok") or (200 <= int(it.get("status_code", 0) or 0) < 400)))
                kpis = ft.Row(
                    [
                        metric_card("检测总数", str(len(items)), min_width=115),
                        metric_card("正常可达", str(ok_cnt), accent_color=ft.Colors.GREEN, min_width=115),
                        metric_card("异常/失败", str(len(items) - ok_cnt), accent_color=ft.Colors.ERROR if len(items) - ok_cnt > 0 else ft.Colors.ON_SURFACE, min_width=115),
                    ],
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                )
                rows = []
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    code = it.get("status_code")
                    is_ok = bool(it.get("ok") or (isinstance(code, int) and 200 <= code < 400))
                    rows.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))),
                            content=ft.Row(
                                [
                                    status_pill(str(code or "ERR"), tone="ok" if is_ok else "error"),
                                    ft.Text(str(it.get("url", "")), expand=True, size=12, selectable=True),
                                    ft.Text(f"{it.get('elapsed_ms', '-')} ms", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        )
                    )
                self.result_panel.set_sections([kpis, ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"检测失败: {exc}", tone="error")
        finally:
            self.run_btn.disabled = False
            self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._page.show_dialog(ft.SnackBar(ft.Text("报告已复制"), duration=2000))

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
