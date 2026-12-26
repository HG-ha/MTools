# -*- coding: utf-8 -*-
"""HAR 抓包瀑布流分析器视图（零新增依赖，支持慢请求定位、Timing 分解、cURL 还原、HTTP 工具流转与脱敏导出）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    progress_bar_row,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.har_analyzer_service import HarAnalyzerService
from utils.file_utils import pick_files, save_file
from utils.lifecycle import close_dialog
from utils.tool_handoff import send_to_tool


class HarAnalyzerView(ft.Container):
    """浏览器/代理 .har 抓包离线分析、耗时瀑布图与安全脱敏视图。"""

    SUPPORTED_EXTENSIONS = {".har", ".json"}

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
        self.service = HarAnalyzerService()

        self._raw_doc: Optional[dict[str, Any]] = None
        self._analysis: Optional[dict[str, Any]] = None
        self._status_filter = "all"
        self._inspector_tab = "timings"
        self._selected_entry: Optional[dict[str, Any]] = None

        self._build_ui()

    def _safe_update(self) -> None:
        try:
            if getattr(self, "_page", None) is not None and type(self._page).__name__ != "MagicMock":
                self.update()
        except Exception:
            pass

    def _show_snack(self, text: str, *, error: bool = False) -> None:
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2200,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack("已复制到剪贴板")

    def _build_ui(self) -> None:
        header = tool_header(
            "HAR 分析",
            "",
            lambda _: self._on_back_click(),
            actions=[
                ft.Button(
                    content="打开 HAR",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda _: self._page.run_task(self._on_pick_har_file),
                ),
                ft.OutlinedButton(
                    content="粘贴 JSON",
                    icon=ft.Icons.CONTENT_PASTE,
                    on_click=self._on_open_paste_dialog,
                ),
                ft.OutlinedButton(
                    content="脱敏导出",
                    icon=ft.Icons.SHIELD_OUTLINED,
                    tooltip="自动抹除 Cookie / Authorization / API Key / Token 后另存为干净 HAR",
                    on_click=lambda _: self._page.run_task(self._on_export_sanitized),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                    tooltip="清空当前抓包记录",
                    on_click=self._on_clear,
                ),
            ],
        )

        self.kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True, visible=False)

        # 筛选控制栏
        self.keyword_input = workspace_text_field(
            hint_text="搜索 URL / 路径 / 状态码 / MIME...",
            prefix_icon=ft.Icons.SEARCH,
            expand=True,
            on_change=lambda _: self._render_waterfall(),
        )
        self.domain_dd = workspace_dropdown(
            label="域名",
            width=185,
            value="ALL",
            options=[ft.dropdown.Option("ALL", "全部域名")],
            on_select=lambda _: self._render_waterfall(),
        )
        self.filter_tabs, self._set_filter_tab = segmented_tabs(
            [
                ("all", "全部", None),
                ("slow", "慢请求", ft.Icons.TIMELAPSE),
                ("error", "4xx/5xx", ft.Icons.ERROR_OUTLINE),
                ("2xx", "2xx", None),
            ],
            "all",
            self._on_switch_status_filter,
        )

        filter_bar = ft.Row(
            controls=[self.keyword_input, self.domain_dd, self.filter_tabs],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 左栏：请求瀑布流列表
        self.entries_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.WATERFALL_CHART,
                    "打开或拖入浏览器导出的 .har 文件",
                    "Chrome / Edge / Safari DevTools 网络面板右键「Save all as HAR with content」即可导出",
                    on_click=lambda _: self._page.run_task(self._on_pick_har_file),
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_pane = workspace_panel(self.entries_col, expand=True, padding=10)

        # 右栏：单条请求深度检视（Timings / Request / Response）+ 一键流转
        self.req_title = ft.Text("未选择请求", size=13, weight=ft.FontWeight.W_600, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True)
        self.inspector_tabs, self._set_inspector_tab = segmented_tabs(
            [
                ("timings", "瀑布耗时", ft.Icons.SPEED),
                ("request", "请求报文", ft.Icons.UPLOAD_OUTLINED),
                ("response", "响应报文", ft.Icons.DOWNLOAD_OUTLINED),
            ],
            "timings",
            self._on_switch_inspector_tab,
        )

        self.inspector_body = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.ADS_CLICK,
                    "点击左侧任意请求查看详情",
                    "支持 DNS/TLS/TTFB 阶段耗时拆解、一键复制 cURL、一键发送到 HTTP 客户端重放或压测",
                    expand=True,
                )
            ],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        action_row = ft.Row(
            [
                ft.TextButton(
                    content="复制 cURL",
                    icon=ft.Icons.TERMINAL,
                    on_click=self._on_copy_curl,
                ),
                ft.TextButton(
                    content="转 HTTP 客户端",
                    icon=ft.Icons.SEND_OUTLINED,
                    on_click=self._on_handoff_http_client,
                ),
                ft.TextButton(
                    content="转 HTTP 压测",
                    icon=ft.Icons.BOLT_OUTLINED,
                    on_click=self._on_handoff_http_bench,
                ),
            ],
            spacing=4,
            wrap=True,
        )

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row([self.req_title], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    ft.Row([self.inspector_tabs], scroll=ft.ScrollMode.AUTO),
                    action_row,
                    ft.Divider(height=1),
                    self.inspector_body,
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        workspace = ResizableSplitRow(
            left=left_pane,
            right=right_pane,
            initial_ratio=0.45,
            min_left_px=250,
            min_right_px=280,
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                self.kpi_row,
                filter_bar,
                ft.Container(height=6),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    # ── 文件加载、拖拽与跨工具流转接入 ──

    def add_files(self, paths: list[Path]) -> None:
        for p in paths:
            if p.is_file():
                self._load_har_from_source(p)
                break

    def apply_handoff_text(self, text: str) -> None:
        if text and text.strip():
            self._load_har_from_source(text)

    async def _on_pick_har_file(self) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择浏览器导出的 .har 文件",
            allowed_extensions=["har", "json"],
        )
        if picked:
            p = getattr(picked[0], "path", None)
            if p:
                self._load_har_from_source(Path(p))

    def _on_open_paste_dialog(self, e=None) -> None:
        tf = workspace_text_field(
            label="粘贴 HAR JSON 内容",
            hint_text='{"log": {"version": "1.2", "entries": [...]}}',
            multiline=True,
            min_lines=10,
            max_lines=14,
            fit_parent_size=False,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=11),
        )

        def _confirm(_e=None) -> None:
            val = (tf.value or "").strip()
            close_dialog(self._page)
            if val:
                self._load_har_from_source(val)

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("粘贴 HAR JSON"),
            content=ft.Container(content=tf, width=520),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.Button("解析", on_click=_confirm),
            ],
        )
        self._page.show_dialog(dlg)

    def _load_har_from_source(self, source: str | Path) -> None:
        try:
            doc = self.service.load_har_source(source)
            analysis = self.service.analyze_har(doc)
            self._raw_doc = doc
            self._analysis = analysis

            dom_opts = [ft.dropdown.Option("ALL", f"全部域名 ({len(analysis['domains'])})")]
            for d in analysis["domains"]:
                dom_opts.append(ft.dropdown.Option(d["domain"], f"{d['domain']} ({d['count']})"))
            self.domain_dd.options = dom_opts
            self.domain_dd.value = "ALL"

            s = analysis["summary"]
            self.kpi_row.visible = True
            self.kpi_row.controls = [
                metric_card("请求总数", str(s["total_requests"]), f"共 {len(analysis['domains'])} 个域名", min_width=130),
                metric_card("传输总体积", s["total_size_human"], f"总跨度 {s['total_span_ms']:.0f} ms", min_width=140),
                metric_card(
                    "慢请求 (>=500ms)",
                    str(s["slow_count"]),
                    f"最慢 {s['max_time_ms']:.0f} ms",
                    accent_color=ft.Colors.AMBER if s["slow_count"] > 0 else ft.Colors.PRIMARY,
                    min_width=145,
                ),
                metric_card(
                    "异常状态 (4xx/5xx)",
                    str(s["error_count"]),
                    "HTTP 错误或中断",
                    accent_color=ft.Colors.ERROR if s["error_count"] > 0 else ft.Colors.GREEN,
                    min_width=145,
                ),
            ]
            entries = analysis.get("entries") or []
            self._selected_entry = entries[0] if entries else None
            self._render_waterfall(update_ui=False)
            self._render_inspector(update_ui=False)
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"解析 HAR 失败：{exc}", error=True)

    async def _on_export_sanitized(self) -> None:
        if not self._raw_doc:
            self._show_snack("请先加载 HAR 文件后再执行脱敏导出", error=True)
            return
        target = await save_file(
            self._page,
            dialog_title="导出脱敏后的 HAR 文件",
            file_name="sanitized.har",
            allowed_extensions=["har", "json"],
        )
        if not target:
            return
        try:
            clean_json = self.service.sanitize_har(self._raw_doc)
            Path(target).write_text(clean_json, encoding="utf-8")
            self._show_snack(f"已导出脱敏 HAR：{Path(target).name}")
        except Exception as exc:
            self._show_snack(f"导出失败：{exc}", error=True)

    def _on_clear(self, e=None) -> None:
        self._raw_doc = None
        self._analysis = None
        self._selected_entry = None
        self.kpi_row.visible = False
        self.entries_col.scroll = None
        self.entries_col.controls = [
            empty_state_box(
                ft.Icons.WATERFALL_CHART,
                "打开或拖入浏览器导出的 .har 文件",
                "Chrome / Edge / Safari DevTools 网络面板右键「Save all as HAR with content」即可导出",
                on_click=lambda _: self._page.run_task(self._on_pick_har_file),
                expand=True,
            )
        ]
        self.req_title.value = "未选择请求"
        self.inspector_body.scroll = None
        self.inspector_body.controls = [
            empty_state_box(ft.Icons.ADS_CLICK, "点击左侧任意请求查看详情", "", expand=True)
        ]
        self._safe_update()

    def _on_switch_status_filter(self, key: str) -> None:
        self._status_filter = key
        self._render_waterfall()

    def _on_switch_inspector_tab(self, key: str) -> None:
        self._inspector_tab = key
        self._render_inspector()

    def _render_waterfall(self, *, update_ui: bool = True) -> None:
        if not self._analysis:
            return
        filtered = self.service.filter_entries(
            self._analysis.get("entries") or [],
            status_filter=self._status_filter,
            domain=self.domain_dd.value or "ALL",
            keyword=self.keyword_input.value or "",
        )
        if not filtered:
            self.entries_col.scroll = None
            self.entries_col.controls = [
                empty_state_box(ft.Icons.FILTER_ALT_OFF_OUTLINED, "无匹配请求", "请尝试放宽状态筛选或搜索关键词", expand=True)
            ]
            if update_ui:
                self._safe_update()
            return

        max_dur = max(1.0, float((self._analysis.get("summary") or {}).get("max_time_ms") or 1.0))
        sel_idx = self._selected_entry["index"] if self._selected_entry else -1

        self.entries_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        for e in filtered[:300]:
            st = int(e.get("status") or 0)
            tone = "error" if (st >= 400 or st == 0) else ("warning" if st >= 300 else "success")
            dur = float(e.get("time_ms") or 0.0)
            bar_color = ft.Colors.ERROR if e.get("is_error") else (ft.Colors.AMBER if e.get("is_slow") else ft.Colors.PRIMARY)
            is_sel = (e["index"] == sel_idx)

            cards.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    status_pill(str(st or "ERR"), tone=tone),
                                    ft.Text(e["method"], size=11, weight=ft.FontWeight.W_700, font_family=MONO_FONT_FAMILY),
                                    ft.Text(
                                        e["path"],
                                        size=12,
                                        expand=True,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                        font_family=MONO_FONT_FAMILY,
                                    ),
                                    ft.Text(e["transfer_human"], size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(
                                        f"{dur:.0f}ms",
                                        size=11,
                                        weight=ft.FontWeight.W_600 if e.get("is_slow") else None,
                                        color=ft.Colors.AMBER if e.get("is_slow") else ft.Colors.ON_SURFACE,
                                        font_family=MONO_FONT_FAMILY,
                                    ),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(
                                [
                                    ft.Text(e["domain"], size=10, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                                    ft.Container(
                                        content=ft.ProgressBar(
                                            value=min(1.0, dur / max_dur),
                                            height=4,
                                            border_radius=2,
                                            color=bar_color,
                                            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                                        ),
                                        expand=True,
                                    ),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                    ),
                    ink=True,
                    on_click=lambda _, item=e: self._select_entry(item),
                )
            )
        self.entries_col.controls = cards
        if update_ui:
            self._safe_update()

    def _select_entry(self, entry: dict[str, Any]) -> None:
        self._selected_entry = entry
        self._render_waterfall(update_ui=False)
        self._render_inspector(update_ui=False)
        self._safe_update()

    def _render_inspector(self, *, update_ui: bool = True) -> None:
        e = self._selected_entry
        if not e:
            return
        self.req_title.value = f"[{e['status']}] {e['method']} {e['url']}"
        self.inspector_body.scroll = ft.ScrollMode.AUTO

        if self._inspector_tab == "timings":
            tm = e.get("timings") or {}
            total = max(1.0, float(e.get("time_ms") or 1.0))
            phase_labels = [
                ("blocked", "队列阻塞 (Blocked)", ft.Colors.OUTLINE),
                ("dns", "DNS 解析 (DNS)", ft.Colors.TEAL),
                ("connect", "TCP 建连 (Connect)", ft.Colors.AMBER),
                ("ssl", "TLS 握手 (SSL)", ft.Colors.PURPLE),
                ("send", "发送请求 (Send)", ft.Colors.BLUE),
                ("wait", "首字节等待 (TTFB)", ft.Colors.PRIMARY),
                ("receive", "内容下载 (Receive)", ft.Colors.GREEN),
            ]
            rows: list[ft.Control] = [
                kv_row("完整 URL", e["url"], label_width=95, on_copy=lambda _, u=e["url"]: self._page.run_task(self._copy_text, u)),
                kv_row("服务端 IP", e.get("server_ip") or "-", label_width=95),
                kv_row("MIME / 体积", f"{e.get('mime_type', '-')}  ({e.get('transfer_human', '-')})", label_width=95),
                kv_row("起始偏移 / 总耗时", f"+{e.get('start_offset_ms', 0):.1f} ms  /  {e.get('time_ms', 0):.1f} ms", label_width=95),
                ft.Divider(height=8),
            ]
            for key, label, col in phase_labels:
                val = float(tm.get(key) or 0.0)
                rows.append(progress_bar_row(label, f"{val:.2f} ms", val / total, color=col))
            self.inspector_body.controls = rows
        elif self._inspector_tab == "request":
            rows = [ft.Text("请求头 (Request Headers)", size=12, weight=ft.FontWeight.W_600)]
            for h in e.get("request_headers") or []:
                rows.append(kv_row(h["name"], h["value"], label_width=140))
            if e.get("query_params"):
                rows.append(ft.Text("Query 参数", size=12, weight=ft.FontWeight.W_600))
                for q in e["query_params"]:
                    rows.append(kv_row(q["name"], q["value"], label_width=140))
            if e.get("request_body"):
                rows.append(ft.Text(f"请求体 ({e.get('request_mime') or 'raw'})", size=12, weight=ft.FontWeight.W_600))
                rows.append(
                    ft.Container(
                        content=ft.Text(e["request_body"][:15000], size=11, font_family=MONO_FONT_FAMILY, selectable=True),
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                        border_radius=8,
                        padding=8,
                    )
                )
            self.inspector_body.controls = rows
        else:
            rows = [ft.Text("响应头 (Response Headers)", size=12, weight=ft.FontWeight.W_600)]
            for h in e.get("response_headers") or []:
                rows.append(kv_row(h["name"], h["value"], label_width=140))
            body = str(e.get("response_body") or "")
            if body:
                pretty = body
                if body.lstrip().startswith(("{", "[")):
                    try:
                        pretty = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
                    except Exception:
                        pass
                rows.append(
                    ft.Row(
                        [
                            ft.Text("响应体预览", size=12, weight=ft.FontWeight.W_600, expand=True),
                            ft.TextButton(
                                content="复制响应体",
                                icon=ft.Icons.COPY,
                                on_click=lambda _, b=pretty: self._page.run_task(self._copy_text, b),
                            ),
                        ]
                    )
                )
                rows.append(
                    ft.Container(
                        content=ft.Text(pretty[:20000], size=11, font_family=MONO_FONT_FAMILY, selectable=True),
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                        border_radius=8,
                        padding=8,
                    )
                )
            else:
                rows.append(ft.Text("(HAR 中未包含该响应正文内容)", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
            self.inspector_body.controls = rows

        if update_ui:
            self._safe_update()

    def _on_copy_curl(self, e=None) -> None:
        if not self._selected_entry:
            self._show_snack("请先选择一条请求", error=True)
            return
        curl_cmd = self.service.entry_to_curl(self._selected_entry)
        self._page.run_task(self._copy_text, curl_cmd)

    def _on_handoff_http_client(self, e=None) -> None:
        if not self._selected_entry:
            self._show_snack("请先选择一条请求", error=True)
            return
        payload = json.dumps(self.service.entry_to_http_handoff(self._selected_entry), ensure_ascii=False)
        send_to_tool(self._page, "dev.http_client", text=payload)

    def _on_handoff_http_bench(self, e=None) -> None:
        if not self._selected_entry:
            self._show_snack("请先选择一条请求", error=True)
            return
        send_to_tool(self._page, "dev.http_bench", text=self._selected_entry["url"])

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self.on_back = None
        self.content = None
        gc.collect()
