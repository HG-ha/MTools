# -*- coding: utf-8 -*-
"""HTTP 接口压测器视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_pro_service import DevProService


class HttpBenchView(ft.Container):
    """并发 HTTP 压测，统计 QPS、P50/P90/P95/P99 延迟与状态码分布。"""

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
            "HTTP 压测",
            "异步并发基准测试，实时输出 QPS、P50/P90/P95/P99 延迟分布与状态码统计",
            self._on_back_click,
        )

        self.method_dropdown = workspace_dropdown(
            label="方法",
            value="GET",
            width=110,
            dense=True,
            options=[ft.dropdown.Option(key=m, text=m) for m in ("GET", "POST", "PUT", "DELETE", "HEAD")],
            on_select=lambda e: self._on_method_change(),
        )
        self.url_input = workspace_text_field(
            label="目标 URL",
            value="",
            hint_text="https://api.example.com/health",
            expand=True,
            dense=True,
        )
        self.total_input = workspace_text_field(label="总请求数", value="20", width=105, dense=True)
        self.conc_input = workspace_text_field(label="并发数", value="5", width=95, dense=True)
        self.headers_input = workspace_text_field(
            label="自定义 Headers (JSON)",
            value="",
            hint_text='{"Accept": "application/json"}',
            multiline=True,
            min_lines=4,
            expand=True,
        )
        self.body_input = workspace_text_field(
            label="请求体 Body (可选)",
            value="",
            hint_text='{"key": "value"}',
            multiline=True,
            min_lines=4,
            expand=True,
            visible=False,
        )
        self.result_panel = StructuredResultPanel(
            "压测性能报告",
            empty_icon=ft.Icons.SPEED,
            empty_title="配置目标 URL 并开始并发压测",
            empty_hint="将统计 QPS、P50/P90/P95/P99 延迟分位、成功率与状态码分布",
            expand=2,
        )
        self.run_btn = ft.FilledButton("开始压测", icon=ft.Icons.SPEED, on_click=self._on_run_click)

        url_row = ft.Row(
            controls=[
                self.method_dropdown,
                self.url_input,
                self.run_btn,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        opts_row = ft.Row(
            controls=[
                self.total_input,
                self.conc_input,
                ft.OutlinedButton("复制报告", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                url_row,
                opts_row,
                ResizableSplitRow(
                    workspace_panel(ft.Column([self.headers_input, self.body_input], spacing=8, expand=True), expand=1),
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.38,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_method_change(self) -> None:
        self.body_input.visible = (self.method_dropdown.value or "GET") in ("POST", "PUT", "DELETE")
        self._safe_update()

    def _on_run_click(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        url = (self.url_input.value or "").strip()
        if not url:
            self.result_panel.set_message("请先输入要压测的目标 URL", tone="info")
            self._safe_update()
            return
        self.run_btn.disabled = True
        self.result_panel.set_message("正在并发压测中，请稍候...", tone="info")
        self._safe_update()
        try:
            headers = json.loads(self.headers_input.value or "{}") if (self.headers_input.value or "").strip() else {}
            method = self.method_dropdown.value or "GET"
            res = await DevProService.http_benchmark_async(
                url=url,
                method=method,
                headers=headers,
                body=((self.body_input.value or "") or None) if method not in ("GET", "HEAD") else None,
                total_requests=int((self.total_input.value or "20").strip() or "20"),
                concurrency=int((self.conc_input.value or "5").strip() or "5"),
            )
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            total = res.get("total_requests", 0)
            ok = res.get("succeeded", res.get("success", 0))
            rate = f"{(ok / total * 100):.1f}%" if total else "-"
            lat = res.get("latency_ms") or {}
            kpis = ft.Row(
                [
                    metric_card("QPS", f"{res.get('qps', 0):.1f}" if isinstance(res.get("qps"), (int, float)) else str(res.get("qps", "-")), accent_color=ft.Colors.PRIMARY, min_width=115),
                    metric_card("成功率", rate, accent_color=ft.Colors.GREEN if ok == total else ft.Colors.AMBER, min_width=115),
                    metric_card("平均耗时", f"{lat.get('avg', res.get('avg_ms', '-'))} ms", min_width=125),
                    metric_card("P95 延迟", f"{lat.get('p95', res.get('p95_ms', '-'))} ms", min_width=125),
                    metric_card("P99 延迟", f"{lat.get('p99', res.get('p99_ms', '-'))} ms", min_width=125),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            codes = res.get("status_codes") or {}
            pills = [
                status_pill(f"HTTP {k}: {v}", tone="ok" if str(k).startswith("2") else ("warn" if str(k).startswith("3") else "error"))
                for k, v in codes.items()
            ]
            rows = [
                kv_row("总请求 / 成功 / 失败", f"{total} / {ok} / {res.get('failed', total - ok)}"),
                kv_row("总耗时", f"{res.get('elapsed_s', res.get('elapsed_seconds', '-'))} s"),
                kv_row("最小 / P50 / 最大", f"{lat.get('min', '-')} / {lat.get('p50', '-')} / {lat.get('max', '-')} ms"),
            ]
            sections: list[ft.Control] = [kpis]
            if pills:
                sections.append(ft.Row(pills, spacing=6, run_spacing=6, wrap=True))
            sections.append(ft.Column(rows, spacing=0))
            self.result_panel.set_sections(sections, raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"压测失败: {exc}", tone="error")
        finally:
            self.run_btn.disabled = False
            self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._page.show_dialog(ft.SnackBar(ft.Text("压测报告已复制"), duration=2000))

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
