# -*- coding: utf-8 -*-
"""Redis 可视化管理视图模块（SCAN 前缀树、五大数据结构读写、命令终端与实例监控）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.surface import SurfaceContainer
from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from utils.lifecycle import close_dialog
from services.redis_manager_service import (
    RedisManagerService,
    _READONLY_REDIS_CMDS as _READONLY_SKIP_RESCAN,
)


_TYPE_COLORS = {
    "string": ft.Colors.BLUE,
    "hash": ft.Colors.GREEN,
    "list": ft.Colors.AMBER,
    "set": ft.Colors.PURPLE,
    "zset": ft.Colors.CYAN,
    "stream": ft.Colors.PINK,
}


class RedisManagerView(ft.Container):
    """可视化浏览 Redis Key 前缀树、读写常见数据结构、执行命令与监控实例指标。"""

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
        self.service = RedisManagerService(config_service)

        self._keys: list[dict[str, Any]] = []
        self._prefixes: dict[str, int] = {}
        self._selected_prefix: str = ""
        self._selected_key: str = ""
        self._db_key_counts: dict[int, int] = {}
        self._db_total: int = 16
        self._cli_history: list[str] = []
        self._cli_hist_idx: int = 0
        self._cli_transcript: list[str] = []

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "Redis 管理",
            "非阻塞 SCAN 浏览 Key 前缀树与 TTL，可视化读写 String/Hash/List/Set/ZSet 及命令终端",
            self._on_back_click,
        )

        # --- 顶部连接栏 ---
        self.conn_dd = workspace_dropdown(
            label="Redis 连接",
            value="",
            width=195,
            dense=True,
            options=[],
            on_select=lambda _: self._on_conn_selected(),
        )
        self.db_dd = workspace_dropdown(
            label="分库",
            value="0",
            width=144,
            dense=True,
            options=[ft.dropdown.Option(str(i), f"DB {i}") for i in range(16)],
            on_select=lambda _: self._on_db_changed(),
        )
        self.readonly_sw = workspace_switch(label="只读保护", value=True, tooltip="开启时禁止写入、删除或危险命令")

        top_bar = ft.Row(
            controls=[
                self.conn_dd,
                ft.IconButton(
                    icon=ft.Icons.EDIT_OUTLINED,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="编辑当前连接",
                    on_click=lambda _: self._open_conn_dialog(edit_current=True),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="删除当前连接",
                    on_click=self._on_delete_conn,
                ),
                ft.FilledButton("新建连接", icon=ft.Icons.ADD_LINK, on_click=lambda _: self._open_conn_dialog(edit_current=False)),
                self.db_dd,
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="重新 SCAN 并刷新监控",
                    on_click=lambda _: self._on_conn_selected(),
                ),
                self.readonly_sw,
            ],
            spacing=6,
            run_spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # --- 左侧 Key 列表与前缀过滤 ---
        self.pattern_tf = workspace_text_field(
            label="SCAN 匹配 (如 user:*)",
            value="*",
            expand=True,
            dense=True,
            on_submit=lambda _: self._on_scan(),
        )
        self.prefix_row = ft.Row(spacing=4, run_spacing=4, wrap=True)
        self.key_count_txt = ft.Text("未连接实例", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.keys_col = ft.Column(spacing=5, expand=True)

        left_sidebar = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            self.pattern_tf,
                            ft.IconButton(icon=ft.Icons.SEARCH, icon_size=18, tooltip="执行 SCAN", on_click=lambda _: self._on_scan()),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.prefix_row,
                    self.key_count_txt,
                    ft.Divider(height=1),
                    self.keys_col,
                ],
                expand=True,
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            width=245,
        )

        # --- 右侧主工作区 ---
        tab_bar, self._set_tab = segmented_tabs(
            [
                ("kv", "键值详情", ft.Icons.DATA_OBJECT),
                ("cli", "命令控制台", ft.Icons.TERMINAL),
                ("info", "实例监控", ft.Icons.MONITOR_HEART_OUTLINED),
            ],
            "kv",
            self._on_tab_change,
        )

        right_header = ft.Row(
            controls=[
                tab_bar,
                ft.OutlinedButton("新增 Key", icon=ft.Icons.ADD, on_click=self._on_prepare_new_key),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # Tab 1: 键值详情与编辑
        self.key_name_tf = workspace_text_field(label="Key 名称", value="", expand=True, dense=True)
        self.key_type_dd = workspace_dropdown(
            label="类型",
            value="string",
            width=110,
            dense=True,
            options=[
                ft.dropdown.Option("string", "String"),
                ft.dropdown.Option("hash", "Hash"),
                ft.dropdown.Option("list", "List"),
                ft.dropdown.Option("set", "Set"),
                ft.dropdown.Option("zset", "ZSet"),
            ],
        )
        self.ttl_tf = workspace_text_field(label="TTL 秒 (-1永不)", value="-1", width=125, dense=True)
        self.val_editor = workspace_text_field(
            label="键值内容（JSON 自动格式化）",
            value="",
            multiline=True,
            expand=True,
        )
        self.kv_empty = empty_state_box(
            ft.Icons.KEY_OUTLINED,
            "尚未选择 Key",
            "连接 Redis 后点击左侧 Key 查看详情与 TTL，或点击右上角「新增 Key」创建",
        )
        self.kv_editor_col = ft.Column(
            controls=[
                ft.Row(
                    [
                        self.key_name_tf,
                        self.key_type_dd,
                        self.ttl_tf,
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        ft.FilledButton("保存修改", icon=ft.Icons.SAVE_OUTLINED, on_click=self._on_save_key),
                        ft.OutlinedButton("删除 Key", icon=ft.Icons.DELETE_OUTLINE, on_click=self._on_delete_key),
                        ft.OutlinedButton("复制内容", icon=ft.Icons.COPY, on_click=lambda _: self._page.run_task(self._copy_text, self.val_editor.value or "")),
                    ],
                    spacing=6,
                    run_spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.val_editor,
            ],
            expand=True,
            spacing=8,
            visible=False,
        )
        self.kv_section = workspace_panel(
            ft.Column([self.kv_empty, self.kv_editor_col], expand=True),
            expand=True,
        )

        # Tab 2: 交互式 redis-cli 命令终端
        self.cli_prompt_txt = ft.Text(
            "redis[0]>",
            size=12,
            weight=ft.FontWeight.W_700,
            font_family=MONO_FONT_FAMILY,
            color=ft.Colors.PRIMARY,
            no_wrap=True,
        )
        self.cmd_tf = workspace_text_field(
            hint_text="输入 Redis 命令回车执行（支持 SELECT 2 切库 / clear 清屏）",
            value="",
            expand=True,
            dense=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=13),
            on_submit=lambda _: self._on_exec_cmd(),
        )
        self.cli_log_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=True,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._reset_cli_welcome()

        quick_cmds = ["PING", "DBSIZE", "INFO memory", "SCAN 0 COUNT 20", "CLIENT LIST"]
        cli_toolbar = ft.Row(
            controls=[
                ft.Row(
                    controls=[
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                            border_radius=10,
                            ink=True,
                            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            tooltip=f"点击立即执行 {c}",
                            on_click=lambda _, cmd=c: self._run_quick_cli(cmd),
                            content=ft.Text(c, size=11, font_family=MONO_FONT_FAMILY),
                        )
                        for c in quick_cmds
                    ],
                    spacing=6,
                    run_spacing=4,
                    wrap=True,
                    expand=True,
                ),
                ft.IconButton(
                    icon=ft.Icons.COPY_ALL_OUTLINED,
                    icon_size=16,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="复制完整终端会话",
                    on_click=lambda _: self._page.run_task(self._copy_text, "\n".join(self._cli_transcript)),
                ),
                ft.IconButton(
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    icon_size=16,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="清屏 (clear)",
                    on_click=lambda _: self._clear_cli(),
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        cli_input_bar = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Row(
                controls=[
                    self.cli_prompt_txt,
                    self.cmd_tf,
                    ft.IconButton(
                        icon=ft.Icons.KEYBOARD_ARROW_UP,
                        icon_size=18,
                        visual_density=ft.VisualDensity.COMPACT,
                        tooltip="上一条历史命令",
                        on_click=lambda _: self._navigate_cli_history(-1),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.KEYBOARD_ARROW_DOWN,
                        icon_size=18,
                        visual_density=ft.VisualDensity.COMPACT,
                        tooltip="下一条历史命令",
                        on_click=lambda _: self._navigate_cli_history(1),
                    ),
                    ft.FilledButton("发送", icon=ft.Icons.KEYBOARD_RETURN, on_click=self._on_exec_cmd),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.cli_section = ft.Column(
            controls=[
                cli_toolbar,
                workspace_panel(self.cli_log_col, expand=True),
                cli_input_bar,
            ],
            expand=True,
            spacing=8,
            visible=False,
        )

        # Tab 3: 实例监控
        self.info_panel = StructuredResultPanel(
            "Redis 实例状态 (INFO)",
            empty_icon=ft.Icons.MONITOR_HEART_OUTLINED,
            empty_title="连接实例后自动展示监控指标",
            empty_hint="实时统计内存占用、连接客户端数、命中率、OPS 与当前库 Key 规模",
            expand=True,
            visible=False,
        )

        right_main = ft.Column(
            controls=[
                right_header,
                self.kv_section,
                self.cli_section,
                self.info_panel,
            ],
            expand=True,
            spacing=8,
        )

        self.content = ft.Column(
            controls=[
                header,
                top_bar,
                ResizableSplitRow(
                    left_sidebar,
                    right_main,
                    page=self._page,
                    initial_ratio=0.28,
                    min_ratio=0.18,
                    max_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

        self._refresh_conn_dropdown(select_id="")
        self._render_keys()

    # ── 连接管理与加载 ──

    def _current_conn(self) -> Optional[dict[str, Any]]:
        cid = self.conn_dd.value or ""
        return self.service.get_connection(cid) if cid else None

    def _current_db(self) -> int:
        try:
            return int(self.db_dd.value or "0")
        except ValueError:
            return 0

    def _refresh_conn_dropdown(self, select_id: Optional[str] = None) -> None:
        conns = self.service.list_connections()
        self.conn_dd.options = [ft.dropdown.Option(c["id"], c["name"]) for c in conns]
        if select_id and any(c["id"] == select_id for c in conns):
            self.conn_dd.value = select_id
        elif not conns:
            self.conn_dd.value = ""

    def _on_delete_conn(self, e=None) -> None:
        conn = self._current_conn()
        if not conn:
            self._snack("请先选择一个 Redis 连接")
            return
        from utils.lifecycle import close_dialog

        def _do_delete(_=None) -> None:
            close_dialog(self._page, dlg)
            self.service.delete_connection(conn["id"])
            self._keys = []
            self._prefixes = {}
            self._selected_key = ""
            self._refresh_conn_dropdown(select_id="")
            self.key_count_txt.value = "未连接实例"
            self.prefix_row.controls.clear()
            self.kv_empty.visible = True
            self.kv_editor_col.visible = False
            self.info_panel.set_empty()
            self._render_keys()
            self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="确认删除连接",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=380,
            content=ft.Text(f"确定要删除 Redis 连接「{conn['name']}」吗？", size=13),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_delete),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_conn_selected(self) -> None:
        conn = self._current_conn()
        if not conn:
            self._update_cli_prompt()
            return
        self.db_dd.value = str(conn.get("db", 0))
        self._update_cli_prompt()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._load_all_async)

    def _on_db_changed(self) -> None:
        self._update_cli_prompt()
        self._on_scan()

    def _refresh_db_dropdown_labels(self) -> None:
        cur = str(self._current_db())
        total = max(16, self._db_total)
        self.db_dd.options = [
            ft.dropdown.Option(
                str(i),
                f"DB {i} ({self._db_key_counts[i]})" if self._db_key_counts.get(i, 0) > 0 else f"DB {i}",
            )
            for i in range(total)
        ]
        self.db_dd.value = cur

    def _update_cli_prompt(self) -> None:
        conn = self._current_conn()
        db = self._current_db()
        if conn:
            self.cli_prompt_txt.value = f"{conn.get('host', '127.0.0.1')}:{conn.get('port', 6379)}[{db}]>"
        else:
            self.cli_prompt_txt.value = f"redis[{db}]>"

    def _on_scan(self) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._scan_async)

    async def _load_all_async(self) -> None:
        await self._scan_async()
        await self._load_info_async()

    async def _scan_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            return
        self.key_count_txt.value = "正在 SCAN..."
        self._safe_update()
        try:
            res = await asyncio.to_thread(
                RedisManagerService.scan_keys,
                conn,
                db_override=self._current_db(),
                pattern=self.pattern_tf.value or "*",
                limit=300,
            )
            self._keys = res["keys"]
            self._prefixes = res["prefixes"]
            self._selected_prefix = ""
            trunc = " (前 300 条)" if res.get("truncated") else ""
            self.key_count_txt.value = f"扫描到 {res['count']} 个 Key{trunc}"
            self._render_prefix_pills()
            self._render_keys()
        except Exception as exc:
            self._keys = []
            self._prefixes = {}
            self.key_count_txt.value = "SCAN 失败"
            self.prefix_row.controls.clear()
            self._render_keys()
            self._snack(f"Redis 连接/扫描失败: {exc}")
        self._safe_update()

    async def _load_info_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            return
        try:
            info = await asyncio.to_thread(RedisManagerService.get_server_info, conn, self._current_db())
            self._db_key_counts = dict(info.get("db_key_counts") or {})
            self._db_total = int(info.get("db_count") or 16)
            self._refresh_db_dropdown_labels()
            self._update_cli_prompt()
            raw_json = json.dumps(info, ensure_ascii=False, indent=2)
            kpis = ft.Row(
                [
                    metric_card("Redis 版本", info["redis_version"], accent_color=ft.Colors.PRIMARY, min_width=120),
                    metric_card("内存占用", info["used_memory_human"], subtitle=f"峰值 {info['used_memory_peak_human']}", min_width=135),
                    metric_card("当前库 Key", str(info["total_keys_in_db"]), min_width=115),
                    metric_card("连接数", str(info["connected_clients"]), min_width=105),
                    metric_card("缓存命中率", info["hit_rate"], accent_color=ft.Colors.GREEN, min_width=115),
                    metric_card("吞吐 OPS/s", str(info["instantaneous_ops_per_sec"]), min_width=110),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            rows = [
                kv_row("运行模式", info["mode"]),
                kv_row("宿主系统", info["os"]),
                kv_row("PING 延迟", f"{info['latency_ms']} ms"),
                kv_row("连续运行天数", f"{info['uptime_days']} 天"),
            ]
            self.info_panel.set_sections([kpis, ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.info_panel.set_message(f"读取 INFO 失败: {exc}", tone="error")
        self._safe_update()

    def _render_prefix_pills(self) -> None:
        self.prefix_row.controls.clear()
        if len(self._prefixes) <= 1:
            return
        top_items = [("", f"全部 ({len(self._keys)})")] + [
            (p, f"{p}:* ({cnt})") if p != "(根级)" else (p, f"根级 ({cnt})")
            for p, cnt in list(self._prefixes.items())[:8]
        ]
        for p_key, lbl in top_items:
            active = p_key == self._selected_prefix
            self.prefix_row.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=7, vertical=3),
                    border_radius=12,
                    ink=True,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if active else ft.Colors.SURFACE_CONTAINER_HIGH,
                    on_click=lambda _, pk=p_key: self._filter_by_prefix(pk),
                    content=ft.Text(
                        lbl,
                        size=10,
                        weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_400,
                        color=ft.Colors.ON_PRIMARY_CONTAINER if active else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                )
            )

    def _filter_by_prefix(self, prefix: str) -> None:
        self._selected_prefix = prefix
        self._render_prefix_pills()
        self._render_keys()
        self._safe_update()

    def _render_keys(self) -> None:
        self.keys_col.controls.clear()
        filtered = self._keys
        if self._selected_prefix:
            if self._selected_prefix == "(根级)":
                filtered = [k for k in self._keys if ":" not in k["key"]]
            else:
                filtered = [k for k in self._keys if k["key"].startswith(f"{self._selected_prefix}:")]

        if not filtered:
            self.keys_col.scroll = None
            title = "暂无匹配 Key" if self._current_conn() else "尚未连接 Redis"
            hint = "请修改 SCAN 模式或点击右上角「新增 Key」" if self._current_conn() else "点击顶部「新建连接」添加本地或远端 Redis 实例"
            self.keys_col.controls.append(empty_state_box(ft.Icons.STORAGE_OUTLINED, title, hint))
            return

        self.keys_col.scroll = ft.ScrollMode.AUTO
        for item in filtered:
            k_name = item["key"]
            k_type = item["type"]
            k_ttl = item["ttl"]
            selected = k_name == self._selected_key
            t_color = _TYPE_COLORS.get(k_type, ft.Colors.OUTLINE)
            ttl_txt = f"{k_ttl}s" if k_ttl >= 0 else "永久"

            self.keys_col.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=8,
                    ink=True,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if selected else ft.Colors.TRANSPARENT,
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if selected else ft.Colors.with_opacity(0.10, ft.Colors.ON_SURFACE),
                    ),
                    on_click=lambda _, kn=k_name: self._select_key(kn),
                    content=ft.Row(
                        [
                            ft.Container(
                                padding=ft.Padding.symmetric(horizontal=5, vertical=1),
                                border_radius=4,
                                bgcolor=ft.Colors.with_opacity(0.16, t_color),
                                content=ft.Text(k_type.upper()[:4], size=9, weight=ft.FontWeight.W_700, color=t_color),
                            ),
                            ft.Text(
                                k_name,
                                size=12,
                                font_family=MONO_FONT_FAMILY,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                            ft.Text(ttl_txt, size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def _select_key(self, key_name: str) -> None:
        self._selected_key = key_name
        self._render_keys()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._inspect_key_async, key_name)

    async def _inspect_key_async(self, key_name: str) -> None:
        conn = self._current_conn()
        if not conn:
            return
        try:
            detail = await asyncio.to_thread(
                RedisManagerService.inspect_key,
                conn,
                key_name,
                db_override=self._current_db(),
            )
            self.key_name_tf.value = detail["key"]
            if detail["type"] in {"string", "hash", "list", "set", "zset"}:
                self.key_type_dd.value = detail["type"]
            self.ttl_tf.value = str(detail["ttl"])
            self.val_editor.value = detail["formatted"]
            self.kv_empty.visible = False
            self.kv_editor_col.visible = True
            if self._active_tab_name() != "kv":
                self._on_tab_change("kv")
        except Exception as exc:
            self._snack(f"读取 Key 失败: {exc}")
        self._safe_update()

    def _active_tab_name(self) -> str:
        if self.cli_section.visible:
            return "cli"
        if self.info_panel.visible:
            return "info"
        return "kv"

    def _on_tab_change(self, tab: str) -> None:
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.kv_section.visible = tab == "kv"
        self.cli_section.visible = tab == "cli"
        self.info_panel.visible = tab == "info"
        self._safe_update()

    def _on_prepare_new_key(self, e=None) -> None:
        if not self._current_conn():
            self._snack("请先连接一个 Redis 实例")
            return
        self._selected_key = ""
        self.key_name_tf.value = ""
        self.key_type_dd.value = "string"
        self.ttl_tf.value = "-1"
        self.val_editor.value = ""
        self.kv_empty.visible = False
        self.kv_editor_col.visible = True
        self._on_tab_change("kv")

    def _on_save_key(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._save_key_async)

    async def _save_key_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            return
        try:
            ttl_val = int((self.ttl_tf.value or "-1").strip() or "-1")
            res = await asyncio.to_thread(
                RedisManagerService.save_key,
                conn,
                self.key_name_tf.value or "",
                self.key_type_dd.value or "string",
                self.val_editor.value or "",
                ttl=ttl_val,
                db_override=self._current_db(),
                read_only=bool(self.readonly_sw.value),
            )
            self._selected_key = res["key"]
            self._snack(f"已保存 Key: {res['key']}")
            await self._scan_async()
        except Exception as exc:
            self._snack(f"保存失败: {exc}")

    def _on_delete_key(self, e=None) -> None:
        conn = self._current_conn()
        k = (self.key_name_tf.value or "").strip()
        if not conn or not k:
            return
        from utils.lifecycle import close_dialog

        def _do_delete(_=None) -> None:
            close_dialog(self._page, dlg)
            if self._page and hasattr(self._page, "run_task"):
                self._page.run_task(self._delete_key_async)

        dlg = workspace_dialog(
            self._page,
            title="确认删除 Key",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=380,
            content=ft.Text(f"确定要删除 Key「{k}」吗？此操作不可撤销。", size=13),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_delete),
            ],
        )
        self._page.show_dialog(dlg)

    async def _delete_key_async(self) -> None:
        conn = self._current_conn()
        k = (self.key_name_tf.value or "").strip()
        if not conn or not k:
            return
        try:
            await asyncio.to_thread(
                RedisManagerService.delete_key,
                conn,
                k,
                db_override=self._current_db(),
                read_only=bool(self.readonly_sw.value),
            )
            self._selected_key = ""
            self.kv_empty.visible = True
            self.kv_editor_col.visible = False
            self._snack(f"已删除 Key: {k}")
            await self._scan_async()
        except Exception as exc:
            self._snack(f"删除失败: {exc}")

    def _reset_cli_welcome(self) -> None:
        self._cli_transcript.clear()
        self.cli_log_col.controls = [
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                border_radius=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.TERMINAL, size=16, color=ft.Colors.PRIMARY),
                        ft.Text(
                            "交互式 Redis 终端 · 回车即发并自动连续输入，支持 SELECT <db> 双向切库、多行批量执行、↑/↓ 历史命令与 clear 清屏",
                            size=12,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            expand=True,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
        ]

    def _clear_cli(self) -> None:
        self._reset_cli_welcome()
        self._safe_update()

    def _navigate_cli_history(self, delta: int) -> None:
        if not self._cli_history:
            return
        self._cli_hist_idx = max(0, min(len(self._cli_history), self._cli_hist_idx + delta))
        if self._cli_hist_idx < len(self._cli_history):
            self.cmd_tf.value = self._cli_history[self._cli_hist_idx]
        else:
            self.cmd_tf.value = ""
        self._safe_update()

    def _refill_cli_cmd(self, cmd: str) -> None:
        self.cmd_tf.value = cmd
        self._safe_update()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._focus_cmd_tf)

    async def _focus_cmd_tf(self) -> None:
        try:
            await self.cmd_tf.focus()
        except Exception:
            pass

    def _run_quick_cli(self, cmd: str) -> None:
        self.cmd_tf.value = cmd
        self._on_exec_cmd()

    def _append_cli_entry(self, prompt: str, command: str, output: str, *, ok: bool = True, elapsed_ms: float = 0.0) -> None:
        self._cli_transcript.append(f"{prompt} {command}\n{output}")
        out_color = (
            ft.Colors.ERROR
            if not ok
            else (ft.Colors.GREEN if output in ("OK", "PONG") else ft.Colors.ON_SURFACE)
        )
        self.cli_log_col.controls.append(
            SurfaceContainer(
                surface_role="card",
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                border_radius=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.35, ft.Colors.ERROR)
                    if not ok
                    else ft.Colors.OUTLINE_VARIANT,
                ),
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(
                                    prompt,
                                    size=12,
                                    weight=ft.FontWeight.W_700,
                                    font_family=MONO_FONT_FAMILY,
                                    color=ft.Colors.PRIMARY,
                                ),
                                ft.Text(
                                    command,
                                    size=12,
                                    weight=ft.FontWeight.W_600,
                                    font_family=MONO_FONT_FAMILY,
                                    selectable=True,
                                    expand=True,
                                ),
                                ft.Text(
                                    f"{elapsed_ms} ms",
                                    size=10,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    font_family=MONO_FONT_FAMILY,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.NORTH_WEST,
                                    icon_size=13,
                                    visual_density=ft.VisualDensity.COMPACT,
                                    tooltip="回填此命令",
                                    on_click=lambda _, c=command: self._refill_cli_cmd(c),
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            output,
                            size=12,
                            font_family=MONO_FONT_FAMILY,
                            color=out_color,
                            selectable=True,
                        ),
                    ],
                    spacing=4,
                    tight=True,
                ),
            )
        )

    def _on_exec_cmd(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._exec_cmd_async)

    async def _exec_cmd_async(self) -> None:
        raw = (self.cmd_tf.value or "").strip()
        if not raw:
            return
        if raw.lower() in ("clear", "cls"):
            self.cmd_tf.value = ""
            self._reset_cli_welcome()
            self._safe_update()
            await self._focus_cmd_tf()
            return

        for ln in [x.strip() for x in raw.splitlines() if x.strip()]:
            if not self._cli_history or self._cli_history[-1] != ln:
                self._cli_history.append(ln)
        self._cli_hist_idx = len(self._cli_history)

        conn = self._current_conn()
        if not conn:
            self._append_cli_entry(self.cli_prompt_txt.value or "redis[0]>", raw, "(error) 请先在顶部选择或新建一个 Redis 连接", ok=False)
            self.cmd_tf.value = ""
            self._safe_update()
            await self._focus_cmd_tf()
            return

        self.cmd_tf.value = ""
        self._safe_update()
        await self._focus_cmd_tf()

        host_port = f"{conn.get('host', '127.0.0.1')}:{conn.get('port', 6379)}"
        try:
            res = await asyncio.to_thread(
                RedisManagerService.execute_session_commands,
                conn,
                raw,
                current_db=self._current_db(),
                read_only=bool(self.readonly_sw.value),
            )
            for item in res["entries"]:
                prompt = f"{host_port}[{item['db']}]>"
                self._append_cli_entry(
                    prompt,
                    item["command"],
                    item["formatted"],
                    ok=item["ok"],
                    elapsed_ms=item["elapsed_ms"],
                )
            if res.get("switched_db") is not None:
                new_db = int(res["switched_db"])
                if new_db >= self._db_total:
                    self._db_total = new_db + 1
                self.db_dd.value = str(new_db)
                self._refresh_db_dropdown_labels()
                self._update_cli_prompt()
                await self._scan_async()
            elif any(it["ok"] and it["command"].split()[0].upper() not in _READONLY_SKIP_RESCAN for it in res["entries"]):
                await self._load_all_async()
        except Exception as exc:
            self._append_cli_entry(f"{host_port}[{self._current_db()}]>", raw, f"(error) {exc}", ok=False)
        self._safe_update()
        await self._focus_cmd_tf()

    # ── 新建 / 编辑连接弹窗 ──

    def _open_conn_dialog(self, *, edit_current: bool = False) -> None:
        cur = self._current_conn() if edit_current else None
        if edit_current and not cur:
            self._snack("请先选择要编辑的连接")
            return

        name_tf = workspace_text_field(label="连接名称（可选）", value=(cur or {}).get("name", ""), dense=True)
        host_tf = workspace_text_field(label="主机地址", value=(cur or {}).get("host", "127.0.0.1"), expand=3, dense=True)
        port_tf = workspace_text_field(label="端口", value=str((cur or {}).get("port", 6379)), expand=1, dense=True)
        user_tf = workspace_text_field(label="ACL 用户名（可选）", value=(cur or {}).get("username", ""), expand=1, dense=True)
        pwd_tf = workspace_text_field(
            label="密码（本地加密存储）",
            value=(cur or {}).get("password", ""),
            password=True,
            can_reveal_password=True,
            expand=1,
            dense=True,
        )
        db_tf = workspace_text_field(label="默认 DB (0-15)", value=str((cur or {}).get("db", 0)), width=140, dense=True)
        ssl_cb = ft.Checkbox(label="启用 TLS/SSL", value=bool((cur or {}).get("ssl", False)))
        test_status = ft.Text("", size=12)

        def _payload() -> dict[str, Any]:
            return {
                "id": (cur or {}).get("id", ""),
                "name": name_tf.value or "",
                "host": host_tf.value or "127.0.0.1",
                "port": int((port_tf.value or "6379").strip() or "6379"),
                "username": user_tf.value or "",
                "password": pwd_tf.value or "",
                "db": int((db_tf.value or "0").strip() or "0"),
                "ssl": bool(ssl_cb.value),
            }

        async def _test_async():
            test_status.value = "正在 PING..."
            test_status.color = ft.Colors.ON_SURFACE_VARIANT
            self._safe_update()
            try:
                info = await asyncio.to_thread(RedisManagerService.get_server_info, _payload())
                test_status.value = f"连接成功：Redis {info['redis_version']} · {info['total_keys_in_db']} Keys ({info['latency_ms']} ms)"
                test_status.color = ft.Colors.GREEN
            except Exception as exc:
                test_status.value = f"连接失败：{exc}"
                test_status.color = ft.Colors.ERROR
            self._safe_update()

        def _save(_e=None):
            try:
                saved = self.service.upsert_connection(_payload())
                close_dialog(self._page)
                self._refresh_conn_dropdown(select_id=saved["id"])
                self._on_conn_selected()
            except Exception as exc:
                test_status.value = f"保存失败：{exc}"
                test_status.color = ft.Colors.ERROR
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="编辑 Redis 连接" if cur else "新建 Redis 连接",
            icon=ft.Icons.MEMORY_ROUNDED,
            width=480,
            content=ft.Column(
                controls=[
                    name_tf,
                    ft.Row([host_tf, port_tf], spacing=8),
                    ft.Row([user_tf, pwd_tf], spacing=8),
                    ft.Row([db_tf, ft.Row([ssl_cb], tight=True)], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    test_status,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.OutlinedButton("测试连接", icon=ft.Icons.BOLT, on_click=lambda _: self._page.run_task(_test_async)),
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("保存并连接", icon=ft.Icons.CHECK, on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    async def _copy_text(self, text: str) -> None:
        if text:
            await ft.Clipboard().set(text)
            self._snack("已复制到剪贴板")

    def _snack(self, msg: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2200))
        except Exception:
            pass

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
