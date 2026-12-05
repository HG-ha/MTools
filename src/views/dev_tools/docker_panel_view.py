# -*- coding: utf-8 -*-
"""Docker 容器与镜像管理面板视图（零新增依赖，自动探测本机 Docker / OrbStack / Colima）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitColumn,
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.docker_panel_service import DockerPanelService


class DockerPanelView(ft.Container):
    """本地容器启停、CPU/内存状态查看、环境变量/端口映射透视与实时日志流面板。"""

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
        self.service = DockerPanelService()

        self._disposed = False
        self._left_tab = "containers"
        self._detail_tab = "overview"
        self._auto_log = False
        self._engine_available = False
        self._containers: list[dict[str, Any]] = []
        self._images: list[dict[str, Any]] = []
        self._selected_id: Optional[str] = None
        self._selected_inspect: Optional[dict[str, Any]] = None
        self._raw_logs: str = ""

        self._build_ui()
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._refresh_all_async)
            self._page.run_task(self._auto_log_loop)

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
        self.engine_pill = status_pill("探测守护进程...", tone="neutral")
        self.auto_log_switch = ft.Switch(
            value=False,
            scale=0.85,
            on_change=lambda _: setattr(self, "_auto_log", bool(self.auto_log_switch.value)),
        )

        header = tool_header(
            "Docker 面板",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.engine_pill,
                ft.Row(
                    [ft.Text("日志流 (2s)", size=12, color=ft.Colors.ON_SURFACE_VARIANT), self.auto_log_switch],
                    spacing=4,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.OutlinedButton(
                    content="刷新",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _: self._trigger_refresh(),
                ),
                ft.OutlinedButton(
                    content="清理镜像",
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    tooltip="清理悬空镜像 (docker image prune)",
                    on_click=self._on_prune_images,
                ),
            ],
        )

        # ── 左栏：容器 / 镜像列表 ──
        self.left_tabs, self._set_left_tab = segmented_tabs(
            [
                ("containers", "容器 (0)", ft.Icons.VIEW_IN_AR_OUTLINED),
                ("images", "镜像 (0)", ft.Icons.LAYERS_OUTLINED),
            ],
            "containers",
            self._on_switch_left_tab,
        )
        self.search_input = workspace_text_field(
            hint_text="搜索容器名、镜像或端口...",
            prefix_icon=ft.Icons.SEARCH,
            on_change=lambda _: self._render_left_list_and_update(),
        )
        self.left_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.DIRECTIONS_BOAT_OUTLINED,
                    "正在检测本机 Docker 守护进程",
                    "自动支持 Docker Desktop、OrbStack、Colima 与 /var/run/docker.sock",
                    expand=True,
                )
            ],
            spacing=5,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row([self.left_tabs], scroll=ft.ScrollMode.AUTO),
                    self.search_input,
                    self.left_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右上栏：容器详情与资源占用 ──
        self.detail_title = ft.Text("未选择容器", size=14, weight=ft.FontWeight.W_600, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True)
        self.detail_tabs, self._set_detail_tab = segmented_tabs(
            [
                ("overview", "概览", ft.Icons.DASHBOARD_OUTLINED),
                ("env", "环境变量", ft.Icons.TUNE),
                ("json", "JSON", ft.Icons.DATA_OBJECT),
            ],
            "overview",
            self._on_switch_detail_tab,
        )
        self.detail_body_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.INFO_OUTLINE,
                    "选择左侧容器查看详情",
                    "可实时查看 CPU / 内存占用、端口绑定、挂载卷与环境变量",
                    expand=True,
                )
            ],
            spacing=6,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        detail_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [self.detail_title, self.detail_tabs],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.detail_body_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右下栏：容器实时日志控制台 ──
        self.tail_dd = workspace_dropdown(
            label="尾部行数",
            width=118,
            value="200",
            options=[
                ft.dropdown.Option("100", "100 行"),
                ft.dropdown.Option("200", "200 行"),
                ft.dropdown.Option("500", "500 行"),
                ft.dropdown.Option("1000", "1000 行"),
            ],
            on_select=lambda _: self._trigger_logs_reload(),
        )
        self.log_filter_input = workspace_text_field(
            hint_text="过滤日志关键词（如 ERROR / WARN）...",
            prefix_icon=ft.Icons.FILTER_ALT_OUTLINED,
            expand=True,
            on_change=lambda _: self._apply_log_filter(),
        )
        self.log_output = ft.Text(
            "选择容器后在此显示 stdout / stderr 日志流",
            size=12,
            font_family="Menlo,Consolas,monospace",
            selectable=True,
        )
        self.log_scroll_col = ft.Column(
            controls=[self.log_output],
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=True,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        log_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.TERMINAL, size=16, color=ft.Colors.PRIMARY),
                            ft.Text("容器日志", size=13, weight=ft.FontWeight.W_600),
                            self.log_filter_input,
                            self.tail_dd,
                            ft.IconButton(
                                icon=ft.Icons.COPY,
                                icon_size=16,
                                tooltip="复制当前日志",
                                on_click=lambda _: self._page.run_task(self._copy_text, self.log_output.value or ""),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=self.log_scroll_col,
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                        border_radius=8,
                        padding=10,
                        expand=True,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        right_split = ResizableSplitColumn(
            top=detail_panel,
            bottom=log_panel,
            initial_ratio=0.48,
            min_top_px=145,
            min_bottom_px=135,
            expand=True,
        )

        workspace = ResizableSplitRow(
            left=left_pane,
            right=right_split,
            initial_ratio=0.38,
            min_left_px=230,
            min_right_px=300,
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    def _set_engine_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.engine_pill.bgcolor = p.bgcolor
        self.engine_pill.content = p.content

    def _trigger_refresh(self) -> None:
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._refresh_all_async)

    def _trigger_logs_reload(self) -> None:
        if self._selected_id and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._load_selected_container_async, self._selected_id)

    async def _auto_log_loop(self) -> None:
        from utils.lifecycle import is_control_mounted

        while not self._disposed:
            await asyncio.sleep(2.0)
            if self._disposed:
                break
            if self._auto_log and self._engine_available and self._selected_id and is_control_mounted(self):
                try:
                    tail_n = int(self.tail_dd.value or "200")
                    logs = await asyncio.to_thread(self.service.get_container_logs, self._selected_id, tail=tail_n)
                    self._raw_logs = logs
                    self._apply_log_filter(update_ui=True)
                except Exception:
                    pass

    async def _refresh_all_async(self) -> None:
        status = await asyncio.to_thread(self.service.probe_status)
        if not status.get("available"):
            self._engine_available = False
            self._containers = []
            self._images = []
            self._set_engine_pill("守护进程未运行", "warning")
            self._update_left_tab_labels()
            self.left_list_col.scroll = None
            self.left_list_col.controls = [
                empty_state_box(
                    ft.Icons.CLOUD_OFF_OUTLINED,
                    "未检测到运行中的 Docker 守护进程",
                    f"{status.get('reason') or ''}\n启动 Docker Desktop / OrbStack / Colima 后点击右上角「刷新」即可连接",
                    expand=True,
                )
            ]
            self._safe_update()
            return

        self._engine_available = True
        try:
            containers, images = await asyncio.gather(
                asyncio.to_thread(self.service.list_containers, all_containers=True),
                asyncio.to_thread(self.service.list_images),
            )
            self._containers = containers
            self._images = images
            running_cnt = sum(1 for c in containers if c.get("state") == "running")
            ver = status.get("version") or "Engine"
            self._set_engine_pill(f"v{ver} · {running_cnt}/{len(containers)} 运行中", "success")
            self._update_left_tab_labels()
            self._render_left_list()
            if self._containers and not self._selected_id:
                await self._load_selected_container_async(self._containers[0]["id"])
            elif self._selected_id:
                await self._load_selected_container_async(self._selected_id)
        except Exception as exc:
            self._set_engine_pill("读取失败", "error")
            self._show_snack(f"读取 Docker 信息失败：{exc}", error=True)
        self._safe_update()

    def _update_left_tab_labels(self) -> None:
        row = self.left_tabs.content
        labels = [f"容器 ({len(self._containers)})", f"镜像 ({len(self._images)})"]
        for idx, ctrl in enumerate(row.controls):
            if idx < len(labels) and isinstance(ctrl, ft.Container) and isinstance(ctrl.content, ft.Row):
                for sub in ctrl.content.controls:
                    if isinstance(sub, ft.Text):
                        sub.value = labels[idx]

    def _on_switch_left_tab(self, key: str) -> None:
        self._left_tab = key
        self._render_left_list_and_update()

    def _on_switch_detail_tab(self, key: str) -> None:
        self._detail_tab = key
        self._render_detail_pane()
        self._safe_update()

    def _render_left_list_and_update(self) -> None:
        self._render_left_list()
        self._safe_update()

    def _render_left_list(self) -> None:
        if not self._engine_available:
            return
        kw = (self.search_input.value or "").strip().lower()
        if self._left_tab == "containers":
            items = [
                c
                for c in self._containers
                if not kw
                or kw in c["name"].lower()
                or kw in c["image"].lower()
                or kw in c["ports"].lower()
                or kw in c["id"].lower()
            ]
            if not items:
                self.left_list_col.scroll = None
                self.left_list_col.controls = [
                    empty_state_box(ft.Icons.INBOX_OUTLINED, "暂无容器", "本机暂无容器或无匹配搜索项", expand=True)
                ]
                return
            self.left_list_col.scroll = ft.ScrollMode.AUTO
            cards: list[ft.Control] = []
            for c in items:
                cid = c["id"]
                is_sel = (cid == self._selected_id)
                is_run = (c.get("state") == "running")
                tone = "success" if is_run else ("warning" if c.get("state") == "paused" else "neutral")
                act_buttons: list[ft.Control] = []
                if is_run:
                    act_buttons.extend(
                        [
                            ft.IconButton(
                                icon=ft.Icons.RESTART_ALT,
                                icon_size=15,
                                tooltip="重启容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "restart"),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                                icon_size=15,
                                icon_color=ft.Colors.ERROR,
                                tooltip="停止容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "stop"),
                            ),
                        ]
                    )
                else:
                    act_buttons.append(
                        ft.IconButton(
                            icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
                            icon_size=16,
                            icon_color=ft.Colors.GREEN,
                            tooltip="启动容器",
                            on_click=lambda _, i=cid: self._on_container_action(i, "start"),
                        )
                    )

                cards.append(
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        status_pill(c.get("state", ""), tone=tone),
                                        ft.Text(
                                            c["name"],
                                            size=13,
                                            weight=ft.FontWeight.W_600,
                                            expand=True,
                                            no_wrap=True,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        *act_buttons,
                                    ],
                                    spacing=4,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    f"{c['image']}" + (f"  ·  {c['ports']}" if c.get("ports") else ""),
                                    size=11,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    font_family="Menlo,Consolas,monospace",
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        border_radius=8,
                        bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(
                            1,
                            ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                        ),
                        ink=True,
                        on_click=lambda _, i=cid: self._page.run_task(self._load_selected_container_async, i),
                    )
                )
            self.left_list_col.controls = cards
        else:
            items = [
                im
                for im in self._images
                if not kw or kw in im["repo_tag"].lower() or kw in im["id"].lower()
            ]
            if not items:
                self.left_list_col.scroll = None
                self.left_list_col.controls = [
                    empty_state_box(ft.Icons.LAYERS_CLEAR_OUTLINED, "暂无镜像", "本机暂无镜像或无匹配搜索项", expand=True)
                ]
                return
            self.left_list_col.scroll = ft.ScrollMode.AUTO
            self.left_list_col.controls = [
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(
                                        im["repo_tag"],
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        font_family="Menlo,Consolas,monospace",
                                        expand=True,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    status_pill(im["size_human"], tone="info"),
                                ],
                                spacing=6,
                            ),
                            ft.Text(
                                f"ID: {im['id']}  ·  创建: {im['created']}",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                font_family="Menlo,Consolas,monospace",
                            ),
                        ],
                        spacing=2,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                )
                for im in items
            ]

    async def _load_selected_container_async(self, container_id: str) -> None:
        self._selected_id = container_id
        self._render_left_list()
        try:
            tail_n = int(self.tail_dd.value or "200")
            detail, logs = await asyncio.gather(
                asyncio.to_thread(self.service.inspect_container, container_id, include_stats=True),
                asyncio.to_thread(self.service.get_container_logs, container_id, tail=tail_n),
            )
            self._selected_inspect = detail
            self._raw_logs = logs
            self.detail_title.value = f"{detail['name']} ({detail['id']})"
            self._render_detail_pane()
            self._apply_log_filter(update_ui=False)
        except Exception as exc:
            self._show_snack(f"加载容器详情失败：{exc}", error=True)
        self._safe_update()

    def _render_detail_pane(self) -> None:
        ins = self._selected_inspect
        if not ins:
            return
        st = ins.get("stats") or {}
        if self._detail_tab == "overview":
            kpis = ft.Row(
                [
                    metric_card("运行状态", ins.get("state", "-"), f"重启 {ins.get('restart_count', 0)} 次", min_width=120),
                    metric_card("CPU 占用", f"{st.get('cpu_percent', 0.0):.2f}%", ins.get("image", ""), min_width=130),
                    metric_card(
                        "内存占用",
                        str(st.get("mem_used_human", "-")),
                        f"限额 {st.get('mem_limit_human', '-')}",
                        min_width=135,
                    ),
                    metric_card("容器 IP", str(ins.get("ip_address", "-")), "Bridge / Overlay", min_width=125),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            rows: list[ft.Control] = [
                kpis,
                kv_row("镜像", ins.get("image", "-"), label_width=85),
                kv_row("端口映射", ", ".join(ins.get("ports") or []) or "无", label_width=85),
            ]
            for idx, m in enumerate(ins.get("mounts") or [], 1):
                rows.append(kv_row(f"挂载 #{idx}", m, label_width=85))
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = rows
        elif self._detail_tab == "env":
            envs = ins.get("env") or []
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = [
                kv_row(
                    e.split("=", 1)[0],
                    e.split("=", 1)[1] if "=" in e else "",
                    label_width=150,
                    on_copy=lambda _, val=e: self._page.run_task(self._copy_text, val),
                )
                for e in envs
            ] or [empty_state_box(ft.Icons.TUNE, "无环境变量", "", expand=True)]
        else:
            raw_str = json.dumps(ins.get("raw") or {}, ensure_ascii=False, indent=2)
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = [
                ft.Row(
                    [
                        ft.Container(expand=True),
                        ft.TextButton(
                            content="复制完整 JSON",
                            icon=ft.Icons.COPY,
                            on_click=lambda _, s=raw_str: self._page.run_task(self._copy_text, s),
                        ),
                    ]
                ),
                ft.Text(raw_str[:25000], size=11, font_family="Menlo,Consolas,monospace", selectable=True),
            ]

    def _apply_log_filter(self, *, update_ui: bool = True) -> None:
        kw = (self.log_filter_input.value or "").strip().lower()
        if not self._raw_logs:
            self.log_output.value = "(当前容器暂无日志输出)"
        elif not kw:
            self.log_output.value = self._raw_logs
        else:
            matched = [ln for ln in self._raw_logs.splitlines() if kw in ln.lower()]
            self.log_output.value = "\n".join(matched) if matched else f"(未匹配到包含 '{kw}' 的日志行)"
        if update_ui:
            self._safe_update()

    def _on_container_action(self, container_id: str, action: str) -> None:
        async def _do() -> None:
            try:
                await asyncio.to_thread(self.service.container_action, container_id, action)
                self._show_snack(f"容器 {container_id} 已执行 {action}")
                await self._refresh_all_async()
            except Exception as exc:
                self._show_snack(f"操作失败：{exc}", error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    def _on_prune_images(self, e=None) -> None:
        if not self._engine_available:
            self._show_snack("Docker 守护进程未运行", error=True)
            return

        async def _do() -> None:
            try:
                res = await asyncio.to_thread(self.service.prune_dangling_images)
                self._show_snack(f"已清理悬空镜像，释放空间：{res.get('reclaimed_human')}")
                await self._refresh_all_async()
            except Exception as exc:
                self._show_snack(f"清理失败：{exc}", error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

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
