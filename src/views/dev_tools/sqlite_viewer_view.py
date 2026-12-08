# -*- coding: utf-8 -*-
"""统一数据库管理视图模块（MySQL / MariaDB / PostgreSQL / SQLite）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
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
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.database_manager_service import DatabaseManagerService, ENGINE_META
from utils.file_utils import pick_files, save_file
from utils.tool_handoff import send_to_tool


class DatabaseManagerView(ft.Container):
    """统一连接管理 MySQL / PostgreSQL / SQLite：浏览表数据、内省结构索引 DDL、执行 SQL 与多格式导出。"""

    SUPPORTED_EXTENSIONS = {".db", ".sqlite", ".sqlite3"}
    PAGE_SIZE = 100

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
        self.service = DatabaseManagerService(config_service)

        self._tables: list[dict[str, Any]] = []
        self._selected_table: str = ""
        self._page_offset: int = 0
        self._total_rows: int = 0
        self._last_columns: list[str] = []
        self._last_rows: list[list[Any]] = []
        self._last_ddl: str = ""
        self._active_tab: str = "data"
        self._sql_history: list[dict[str, Any]] = []
        self._sql_hist_idx: int = 0

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "数据库管理",
            "统一连接 MySQL / PostgreSQL / SQLite，分页看表查数、查看字段索引 DDL 与导出 CSV/JSON/SQL",
            self._on_back_click,
        )

        # --- 顶部连接控制栏 ---
        self.conn_dd = workspace_dropdown(
            label="数据库连接",
            value="",
            width=190,
            dense=True,
            options=[],
            on_select=lambda _: self._on_conn_selected(),
        )
        self.db_dd = workspace_dropdown(
            label="切换库",
            value="",
            width=135,
            dense=True,
            options=[],
            visible=False,
            on_select=lambda _: self._on_db_selected(),
        )
        self.readonly_sw = workspace_switch(label="只读保护", value=True, tooltip="开启时禁止执行写操作或 DDL 变更")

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
                ft.OutlinedButton("打开 .db", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_sqlite),
                self.db_dd,
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="刷新数据库与表列表",
                    on_click=lambda _: self._on_conn_selected(),
                ),
                self.readonly_sw,
            ],
            spacing=6,
            run_spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # --- 左侧表清单侧栏 ---
        self.table_filter_tf = workspace_text_field(
            label="过滤表名 / 注释",
            value="",
            dense=True,
            on_change=lambda _: self._render_table_list(),
        )
        self.table_count_txt = ft.Text("未连接数据库", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.tables_col = ft.Column(spacing=5, expand=True)

        left_sidebar = workspace_panel(
            ft.Column(
                controls=[
                    self.table_filter_tf,
                    self.table_count_txt,
                    ft.Divider(height=1),
                    self.tables_col,
                ],
                expand=True,
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            width=225,
        )

        # --- 右侧主工作区 ---
        tab_bar, self._set_tab = segmented_tabs(
            [
                ("data", "数据浏览", ft.Icons.TABLE_ROWS_OUTLINED),
                ("schema", "表结构与 DDL", ft.Icons.SCHEMA_OUTLINED),
                ("sql", "SQL 查询", ft.Icons.TERMINAL),
            ],
            "data",
            self._on_tab_change,
        )

        export_menu = ft.PopupMenuButton(
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=12, vertical=7),
                border_radius=8,
                border=ft.Border.all(1, ft.Colors.OUTLINE),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.DOWNLOAD_OUTLINED, size=16),
                        ft.Text("导出结果", size=13),
                        ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=18),
                    ],
                    spacing=4,
                    tight=True,
                ),
            ),
            items=[
                ft.PopupMenuItem(content=ft.Text("导出为 CSV (.csv)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_current, "csv")),
                ft.PopupMenuItem(content=ft.Text("导出为 JSON (.json)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_current, "json")),
                ft.PopupMenuItem(content=ft.Text("导出为 Markdown 表格 (.md)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_current, "md")),
                ft.PopupMenuItem(content=ft.Text("导出为 SQL INSERT (.sql)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_current, "sql")),
            ],
        )

        right_header = ft.Row(
            controls=[tab_bar, export_menu],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # Tab 1: 数据浏览
        self.where_tf = workspace_text_field(
            label="WHERE 条件",
            value="",
            hint_text="不含 WHERE，如 status = 'PAID' AND amount > 100",
            expand=True,
            dense=True,
            on_submit=lambda _: self._reset_and_browse(),
        )
        self.order_dd = workspace_dropdown(
            label="排序字段",
            value="",
            width=125,
            dense=True,
            options=[ft.dropdown.Option("", "默认顺序")],
            on_select=lambda _: self._reset_and_browse(),
        )
        self.desc_cb = ft.Checkbox(label="降序", value=False, on_change=lambda _: self._reset_and_browse())
        self.prev_btn = ft.IconButton(icon=ft.Icons.CHEVRON_LEFT, icon_size=18, visual_density=ft.VisualDensity.COMPACT, tooltip="上一页", disabled=True, on_click=self._on_prev_page)
        self.next_btn = ft.IconButton(icon=ft.Icons.CHEVRON_RIGHT, icon_size=18, visual_density=ft.VisualDensity.COMPACT, tooltip="下一页", disabled=True, on_click=self._on_next_page)
        self.page_info_txt = ft.Text("未加载数据", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        filter_row = ft.Row(
            controls=[
                self.where_tf,
                self.order_dd,
                ft.Row([self.desc_cb], tight=True),
                ft.FilledTonalButton("筛选", icon=ft.Icons.FILTER_ALT_OUTLINED, on_click=lambda _: self._reset_and_browse()),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        pager_row = ft.Row(
            controls=[
                self.page_info_txt,
                ft.Container(expand=True),
                self.prev_btn,
                self.next_btn,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.data_grid_host = ft.Column(expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.data_section = ft.Column(
            controls=[filter_row, workspace_panel(self.data_grid_host, expand=True), pager_row],
            expand=True,
            spacing=6,
        )

        # Tab 2: 表结构与 DDL
        self.schema_body = ft.Column(expand=True, spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.schema_section = workspace_panel(self.schema_body, expand=True, visible=False)

        # Tab 3: 交互式 SQL 控制台（支持多语句连续执行、USE 切库与历史回溯）
        self.sql_input = workspace_text_field(
            label="SQL 语句",
            value="",
            hint_text="支持分号分隔多条 SQL、USE <库名> 切库；只读保护开启时自动拦截写操作",
            multiline=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=13),
        )
        self.sql_meta_row = ft.Row(spacing=8, wrap=True)
        self.sql_history_row = ft.Row(spacing=5, run_spacing=4, wrap=True, visible=False)
        self.sql_grid_host = ft.Column(expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        sql_editor_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.sql_input,
                    ft.Row(
                        [
                            ft.FilledButton("执行 SQL", icon=ft.Icons.PLAY_ARROW, on_click=self._on_exec_sql),
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_ARROW_UP,
                                icon_size=18,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="上一条历史 SQL",
                                on_click=lambda _: self._navigate_sql_history(-1),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_ARROW_DOWN,
                                icon_size=18,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="下一条历史 SQL",
                                on_click=lambda _: self._navigate_sql_history(1),
                            ),
                            ft.OutlinedButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_sql),
                            self.sql_meta_row,
                        ],
                        spacing=6,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.sql_history_row,
                ],
                spacing=6,
                expand=True,
            ),
            expand=True,
        )
        self.sql_section = ResizableSplitColumn(
            sql_editor_panel,
            workspace_panel(self.sql_grid_host, expand=True),
            page=self._page,
            initial_ratio=0.35,
            min_ratio=0.20,
            max_ratio=0.72,
            chrome_height=220.0,
        )
        self.sql_section.visible = False

        right_main = ft.Column(
            controls=[
                right_header,
                self.data_section,
                self.schema_section,
                self.sql_section,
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
                    initial_ratio=0.25,
                    min_ratio=0.17,
                    max_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=10,
        )

        self._refresh_conn_dropdown(select_id="")
        self._render_table_list()
        self._set_data_empty("尚未选择数据表", "新建 MySQL / PostgreSQL 连接或拖入 .db 文件后，点击左侧表名浏览数据")
        self._set_schema_empty("尚未选择数据表", "选择左侧数据表后，在此查看字段类型、主键外键、索引及 CREATE TABLE 语句")
        self._set_sql_empty("输入 SQL 开始查询", "结果将以表格呈现，支持点击任意行查看完整字段详情并导出 CSV / JSON / SQL")

    # ── 空态与表格渲染辅助 ──

    def _set_data_empty(self, title: str, hint: str) -> None:
        self.data_grid_host.scroll = None
        self.data_grid_host.controls = [empty_state_box(ft.Icons.TABLE_CHART_OUTLINED, title, hint)]

    def _set_schema_empty(self, title: str, hint: str) -> None:
        self.schema_body.scroll = None
        self.schema_body.controls = [empty_state_box(ft.Icons.SCHEMA_OUTLINED, title, hint)]

    def _set_sql_empty(self, title: str, hint: str) -> None:
        self.sql_grid_host.scroll = None
        self.sql_grid_host.controls = [empty_state_box(ft.Icons.TERMINAL, title, hint)]

    def _build_datatable(self, columns: list[str], rows: list[list[Any]]) -> ft.Control:
        if not columns:
            return empty_state_box(ft.Icons.INFO_OUTLINE, "无返回列", "语句已成功执行，无结果集返回")
        if not rows:
            return empty_state_box(ft.Icons.INBOX_OUTLINED, "查询结果为空 (0 行)", "当前表暂无记录，或 WHERE 条件未命中任何数据")

        dt_cols = [
            ft.DataColumn(ft.Text(col, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY))
            for col in columns
        ]
        dt_rows = []
        for row_vals in rows:
            cells = []
            for v in row_vals:
                if v is None:
                    txt = ft.Text("NULL", size=12, italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
                else:
                    s = str(v).replace("\n", " ↵ ")
                    if len(s) > 48:
                        s = s[:48] + "…"
                    txt = ft.Text(s, size=12, font_family=MONO_FONT_FAMILY)
                cells.append(ft.DataCell(txt))
            dt_rows.append(
                ft.DataRow(
                    cells=cells,
                    on_select_change=lambda _, r=list(row_vals), c=list(columns): self._open_row_detail_dialog(c, r),
                )
            )
        table = ft.DataTable(
            columns=dt_cols,
            rows=dt_rows,
            heading_row_height=34,
            data_row_min_height=32,
            data_row_max_height=36,
            column_spacing=18,
            show_checkbox_column=False,
            heading_row_color=ft.Colors.SURFACE_CONTAINER_HIGH,
        )
        return ft.Row([table], scroll=ft.ScrollMode.AUTO)

    def _open_row_detail_dialog(self, columns: list[str], row_vals: list[Any]) -> None:
        record = dict(zip(columns, row_vals))
        raw_json = json.dumps(record, ensure_ascii=False, indent=2)
        items: list[ft.Control] = []
        for col, val in zip(columns, row_vals):
            disp = "NULL" if val is None else str(val)
            if isinstance(val, str) and val.strip().startswith(("{", "[")):
                try:
                    disp = json.dumps(json.loads(val), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            items.append(
                kv_row(
                    col,
                    disp,
                    label_width=135,
                    on_copy=lambda _, t=("" if val is None else str(val)): self._page.run_task(self._copy_text, t),
                )
            )
        dlg = ft.AlertDialog(
            title=ft.Text("单行记录完整详情", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=560,
                height=380,
                content=ft.Column(items, scroll=ft.ScrollMode.AUTO, spacing=0),
            ),
            actions=[
                ft.OutlinedButton("复制整行 JSON", icon=ft.Icons.COPY, on_click=lambda _: self._page.run_task(self._copy_text, raw_json)),
                ft.TextButton("关闭", on_click=lambda _: self._page.pop_dialog()),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 连接管理与切换 ──

    def _current_conn(self) -> Optional[dict[str, Any]]:
        cid = self.conn_dd.value or ""
        return self.service.get_connection(cid) if cid else None

    def _current_db(self) -> Optional[str]:
        conn = self._current_conn()
        if not conn or conn.get("engine") == "sqlite":
            return None
        return (self.db_dd.value or conn.get("database") or "").strip() or None

    def _refresh_conn_dropdown(self, select_id: Optional[str] = None) -> None:
        conns = self.service.list_connections()
        self.conn_dd.options = [
            ft.dropdown.Option(key=c["id"], text=c["name"]) for c in conns
        ]
        if select_id and any(c["id"] == select_id for c in conns):
            self.conn_dd.value = select_id
        elif conns and (self.conn_dd.value not in {c["id"] for c in conns}) and select_id is None:
            self.conn_dd.value = conns[0]["id"]
        elif not conns:
            self.conn_dd.value = ""

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        rec = self.service.register_quick_sqlite(valid[0])
        self._refresh_conn_dropdown(select_id=rec["id"])
        self._on_conn_selected()

    async def _on_pick_sqlite(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择 SQLite 数据库文件",
            allowed_extensions=["db", "sqlite", "sqlite3"],
            allow_multiple=False,
        )
        if picked:
            self.add_files([Path(picked[0]["path"])])

    def _on_delete_conn(self, e=None) -> None:
        conn = self._current_conn()
        if not conn:
            self._snack("请先选择一个连接")
            return
        self.service.delete_connection(conn["id"])
        self._tables = []
        self._selected_table = ""
        self._refresh_conn_dropdown(select_id="")
        self.db_dd.visible = False
        self.table_count_txt.value = "未连接数据库"
        self._render_table_list()
        self._set_data_empty("尚未选择数据表", "新建连接或拖入 .db 文件开始查看数据")
        self._set_schema_empty("尚未选择数据表", "选择左侧数据表后查看字段与 DDL")
        self._safe_update()

    def _on_conn_selected(self) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._load_conn_async)

    async def _load_conn_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            return
        self.table_count_txt.value = "正在连接..."
        self._safe_update()
        try:
            is_sqlite = conn.get("engine") == "sqlite"
            self.db_dd.visible = not is_sqlite
            target_db: Optional[str] = None
            if not is_sqlite:
                dbs = await asyncio.to_thread(DatabaseManagerService.list_databases, conn)
                self.db_dd.options = [ft.dropdown.Option(key=d, text=d) for d in dbs]
                pref = conn.get("database") or ""
                if pref and pref in dbs:
                    self.db_dd.value = pref
                elif dbs:
                    non_sys = [d for d in dbs if d not in ("information_schema", "performance_schema", "mysql", "sys")]
                    self.db_dd.value = non_sys[0] if non_sys else dbs[0]
                target_db = self.db_dd.value or None

            self._tables = await asyncio.to_thread(DatabaseManagerService.list_tables, conn, target_db)
            self.table_count_txt.value = f"共 {len(self._tables)} 张表 / 视图"
            self._selected_table = self._tables[0]["name"] if self._tables else ""
            self._render_table_list()
            if self._selected_table:
                await self._load_selected_table_async()
            else:
                self._set_data_empty("当前库暂无数据表", "可在「SQL 查询」标签页执行建表或切换其他库")
                self._set_schema_empty("当前库暂无数据表", "可在「SQL 查询」标签页执行建表或切换其他库")
        except Exception as exc:
            self._tables = []
            self._selected_table = ""
            self.table_count_txt.value = "连接失败"
            self._render_table_list()
            self._set_data_empty("数据库连接失败", str(exc))
            self._snack(f"连接失败: {exc}")
        self._safe_update()

    def _on_db_selected(self) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._reload_tables_for_db_async)

    async def _reload_tables_for_db_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            return
        try:
            self._tables = await asyncio.to_thread(DatabaseManagerService.list_tables, conn, self._current_db())
            self.table_count_txt.value = f"共 {len(self._tables)} 张表 / 视图"
            self._selected_table = self._tables[0]["name"] if self._tables else ""
            self._render_table_list()
            if self._selected_table:
                await self._load_selected_table_async()
            else:
                self._set_data_empty("当前库暂无数据表", "请切换其他数据库")
                self._set_schema_empty("当前库暂无数据表", "请切换其他数据库")
        except Exception as exc:
            self._snack(f"读取表列表失败: {exc}")
        self._safe_update()

    def _render_table_list(self) -> None:
        self.tables_col.controls.clear()
        q = (self.table_filter_tf.value or "").strip().lower()
        filtered = [
            t for t in self._tables
            if not q or q in t["name"].lower() or q in str(t.get("comment") or "").lower()
        ]
        if not filtered:
            self.tables_col.scroll = None
            msg = "无匹配表名" if self._tables else "暂无数据表"
            hint = "请调整过滤词" if self._tables else "新建连接或点击「打开 .db」导入数据库"
            self.tables_col.controls.append(empty_state_box(ft.Icons.STORAGE_OUTLINED, msg, hint))
            return

        self.tables_col.scroll = ft.ScrollMode.AUTO
        for tbl in filtered:
            tname = tbl["name"]
            selected = tname == self._selected_table
            is_view = tbl.get("kind") != "TABLE"
            sub_parts = [f"{tbl.get('rows', 0)} 行"]
            if tbl.get("comment"):
                sub_parts.append(str(tbl["comment"]))
            card = ft.Container(
                padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                border_radius=8,
                ink=True,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if selected else ft.Colors.TRANSPARENT,
                border=ft.Border.all(
                    1,
                    ft.Colors.PRIMARY if selected else ft.Colors.with_opacity(0.10, ft.Colors.ON_SURFACE),
                ),
                on_click=lambda _, n=tname: self._select_table(n),
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.VISIBILITY_OUTLINED if is_view else ft.Icons.TABLE_CHART_OUTLINED,
                                    size=15,
                                    color=ft.Colors.ON_PRIMARY_CONTAINER if selected else ft.Colors.PRIMARY,
                                ),
                                ft.Text(
                                    tname,
                                    size=12,
                                    weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_500,
                                    color=ft.Colors.ON_PRIMARY_CONTAINER if selected else ft.Colors.ON_SURFACE,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.TERMINAL,
                                    icon_size=13,
                                    visual_density=ft.VisualDensity.COMPACT,
                                    tooltip=f"在 SQL 控制台查询 {tname}",
                                    on_click=lambda _, n=tname: self._open_table_in_sql_console(n),
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(
                            " · ".join(sub_parts),
                            size=10,
                            color=ft.Colors.ON_PRIMARY_CONTAINER if selected else ft.Colors.ON_SURFACE_VARIANT,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=2,
                    tight=True,
                ),
            )
            self.tables_col.controls.append(card)

    def _select_table(self, table_name: str) -> None:
        self._selected_table = table_name
        self._page_offset = 0
        self.where_tf.value = ""
        self.order_dd.value = ""
        self._render_table_list()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._load_selected_table_async)

    async def _load_selected_table_async(self) -> None:
        await self._browse_table_async(update_order_options=True)
        await self._inspect_schema_async()
        self._safe_update()

    # ── Tab 切换、数据分页与结构内省 ──

    def _on_tab_change(self, tab: str) -> None:
        self._active_tab = tab
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.data_section.visible = tab == "data"
        self.schema_section.visible = tab == "schema"
        self.sql_section.visible = tab == "sql"
        self._safe_update()

    def _reset_and_browse(self) -> None:
        self._page_offset = 0
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._browse_table_async, False)

    def _on_prev_page(self, e=None) -> None:
        self._page_offset = max(0, self._page_offset - self.PAGE_SIZE)
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._browse_table_async, False)

    def _on_next_page(self, e=None) -> None:
        self._page_offset += self.PAGE_SIZE
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._browse_table_async, False)

    async def _browse_table_async(self, update_order_options: bool = False) -> None:
        conn = self._current_conn()
        if not conn or not self._selected_table:
            return
        try:
            res = await asyncio.to_thread(
                DatabaseManagerService.browse_table,
                conn,
                self._selected_table,
                database=self._current_db(),
                where=self.where_tf.value or "",
                order_by=self.order_dd.value or "",
                order_desc=bool(self.desc_cb.value),
                limit=self.PAGE_SIZE,
                offset=self._page_offset,
            )
            cols = res["columns"]
            rows = res["rows"]
            self._last_columns = cols
            self._last_rows = rows
            self._total_rows = res["total_count"]

            if update_order_options:
                self.order_dd.options = [ft.dropdown.Option("", "默认顺序")] + [
                    ft.dropdown.Option(c, c) for c in cols
                ]

            page_no = (self._page_offset // self.PAGE_SIZE) + 1
            total_str = f"共 {self._total_rows} 行" if self._total_rows >= 0 else f"本页 {len(rows)} 行"
            self.page_info_txt.value = f"第 {page_no} 页 · {total_str} ({res['elapsed_ms']}ms)"
            self.prev_btn.disabled = self._page_offset <= 0
            self.next_btn.disabled = (
                (self._page_offset + len(rows) >= self._total_rows)
                if self._total_rows >= 0
                else (len(rows) < self.PAGE_SIZE)
            )

            grid = self._build_datatable(cols, rows)
            self.data_grid_host.scroll = ft.ScrollMode.AUTO if rows else None
            self.data_grid_host.controls = [grid]
        except Exception as exc:
            self._set_data_empty("读取表数据失败", str(exc))
        self._safe_update()

    async def _inspect_schema_async(self) -> None:
        conn = self._current_conn()
        if not conn or not self._selected_table:
            return
        try:
            info = await asyncio.to_thread(
                DatabaseManagerService.inspect_table,
                conn,
                self._selected_table,
                database=self._current_db(),
            )
            cols = info["columns"]
            idxs = info["indexes"]
            fks = info["foreign_keys"]
            ddl = info["ddl"]
            self._last_ddl = ddl
            pks = [c["name"] for c in cols if c.get("pk")]

            kpis = ft.Row(
                [
                    metric_card("当前表", info["table"], accent_color=ft.Colors.PRIMARY, min_width=140),
                    metric_card("字段总数", str(len(cols)), min_width=105),
                    metric_card("主键", ", ".join(pks) if pks else "无", min_width=120),
                    metric_card("索引 / 外键", f"{len(idxs)} / {len(fks)}", min_width=115),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            actions = ft.Row(
                [
                    ft.OutlinedButton(
                        "复制 CREATE TABLE",
                        icon=ft.Icons.COPY,
                        on_click=lambda _: self._page.run_task(self._copy_text, self._last_ddl),
                    ),
                    ft.FilledTonalButton(
                        "发送到 Mermaid 生成 ER 图",
                        icon=ft.Icons.SCHEMA_OUTLINED,
                        on_click=lambda _: send_to_tool(self._page, "dev.mermaid_table", text=self._last_ddl) if self._last_ddl else None,
                    ),
                ],
                spacing=8,
                run_spacing=6,
                wrap=True,
            )

            col_rows: list[ft.Control] = [
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border_radius=6,
                    content=ft.Row(
                        [
                            ft.Text("字段名", width=150, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("数据类型", width=135, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("属性", width=115, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("默认值", width=110, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("字段注释", expand=True, size=12, weight=ft.FontWeight.W_600),
                        ],
                        spacing=6,
                    ),
                )
            ]
            for c in cols:
                badges = []
                if c.get("pk"):
                    badges.append("PK")
                if not c.get("nullable"):
                    badges.append("NOT NULL")
                col_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                        border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))),
                        content=ft.Row(
                            [
                                ft.Text(c["name"], width=150, size=12, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, selectable=True),
                                ft.Text(c["type"], width=135, size=12, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
                                ft.Text(" · ".join(badges) or "NULL", width=115, size=11, color=ft.Colors.AMBER if c.get("pk") else ft.Colors.ON_SURFACE_VARIANT),
                                ft.Text(c["default"] or "-", width=110, size=11, font_family=MONO_FONT_FAMILY, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(c.get("comment") or "-", expand=True, size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=6,
                        ),
                    )
                )

            sections: list[ft.Control] = [kpis, actions, ft.Column(col_rows, spacing=0)]
            if idxs:
                idx_controls = [
                    kv_row(
                        f"{'UNIQUE ' if idx['unique'] else ''}{idx['name']}",
                        ", ".join(idx["columns"]),
                        label_width=180,
                    )
                    for idx in idxs
                ]
                sections.append(ft.Text("索引清单", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT))
                sections.append(ft.Column(idx_controls, spacing=0))
            if ddl:
                sections.append(ft.Text("建表 DDL", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT))
                sections.append(
                    ft.Container(
                        padding=10,
                        border_radius=8,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        content=ft.Text(ddl, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    )
                )

            self.schema_body.scroll = ft.ScrollMode.AUTO
            self.schema_body.controls = sections
        except Exception as exc:
            self._set_schema_empty("获取表结构失败", str(exc))

    # ── SQL 查询与多格式导出 ──

    def _open_table_in_sql_console(self, table_name: str) -> None:
        conn = self._current_conn()
        engine = (conn or {}).get("engine", "sqlite")
        q_name = f"`{table_name}`" if engine == "mysql" else f'"{table_name}"'
        self.sql_input.value = f"SELECT * FROM {q_name} LIMIT 50;"
        self._on_tab_change("sql")
        self._on_exec_sql()

    def _navigate_sql_history(self, delta: int) -> None:
        if not self._sql_history:
            return
        self._sql_hist_idx = max(0, min(len(self._sql_history), self._sql_hist_idx + delta))
        if self._sql_hist_idx < len(self._sql_history):
            self.sql_input.value = self._sql_history[self._sql_hist_idx]["sql"]
        else:
            self.sql_input.value = ""
        self._safe_update()

    def _record_sql_history(self, sql: str, summary: str, ok: bool) -> None:
        if self._sql_history and self._sql_history[-1]["sql"] == sql:
            self._sql_history[-1]["summary"] = summary
            self._sql_history[-1]["ok"] = ok
        else:
            self._sql_history.append({"sql": sql, "summary": summary, "ok": ok})
            if len(self._sql_history) > 20:
                self._sql_history = self._sql_history[-20:]
        self._sql_hist_idx = len(self._sql_history)
        self._render_sql_history_pills()

    def _render_sql_history_pills(self) -> None:
        self.sql_history_row.controls.clear()
        if not self._sql_history:
            self.sql_history_row.visible = False
            return
        self.sql_history_row.visible = True
        self.sql_history_row.controls.append(
            ft.Text("历史:", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        )
        for item in reversed(self._sql_history[-6:]):
            short_sql = " ".join(item["sql"].split())
            if len(short_sql) > 28:
                short_sql = short_sql[:26] + "…"
            self.sql_history_row.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                    border_radius=10,
                    ink=True,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(
                        1,
                        ft.Colors.OUTLINE_VARIANT if item["ok"] else ft.Colors.with_opacity(0.4, ft.Colors.ERROR),
                    ),
                    tooltip=f"{item['sql']}\n({item['summary']}) · 点击回填",
                    on_click=lambda _, s=item["sql"]: self._refill_sql(s),
                    content=ft.Text(short_sql, size=10, font_family=MONO_FONT_FAMILY),
                )
            )

    def _refill_sql(self, sql: str) -> None:
        self.sql_input.value = sql
        self._safe_update()

    def _on_exec_sql(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._exec_sql_async)

    def _on_clear_sql(self, e=None) -> None:
        self.sql_input.value = ""
        self.sql_meta_row.controls.clear()
        self._set_sql_empty("输入 SQL 开始查询", "支持多语句连续执行与 USE <库名> 切库，点击任意行可查看完整字段详情")
        self._safe_update()

    async def _exec_sql_async(self) -> None:
        conn = self._current_conn()
        if not conn:
            self._snack("请先选择或新建一个数据库连接")
            return
        sql = (self.sql_input.value or "").strip()
        if not sql:
            self._snack("请输入要执行的 SQL 语句")
            return
        try:
            res = await asyncio.to_thread(
                DatabaseManagerService.execute_sql,
                conn,
                sql,
                database=self._current_db(),
                read_only=bool(self.readonly_sw.value),
            )
            stmt_cnt = int(res.get("statement_count") or 1)
            stmt_prefix = f"{stmt_cnt} 条语句 · " if stmt_cnt > 1 else ""
            switched_db = res.get("switched_database")
            if switched_db:
                if self.db_dd.visible and any(o.key == switched_db for o in self.db_dd.options):
                    self.db_dd.value = switched_db
                await self._reload_tables_for_db_async()

            if res["is_query"]:
                self._last_columns = res["columns"]
                self._last_rows = res["rows"]
                summary = f"{stmt_prefix}返回 {res['row_count']} 行 · {res['elapsed_ms']} ms"
                self.sql_meta_row.controls = [status_pill(summary, tone="ok")]
                self._record_sql_history(sql, summary, True)
                grid = self._build_datatable(res["columns"], res["rows"])
                self.sql_grid_host.scroll = ft.ScrollMode.AUTO if res["rows"] else None
                self.sql_grid_host.controls = [grid]
            else:
                if switched_db and stmt_cnt == 1:
                    summary = f"已切换至数据库 {switched_db} ({res['elapsed_ms']} ms)"
                    self.sql_meta_row.controls = [status_pill(summary, tone="ok")]
                    self._set_sql_empty("已切换目标数据库", f"当前会话已切换至 {switched_db}")
                else:
                    summary = f"{stmt_prefix}执行成功 · 影响 {res['affected_rows']} 行 ({res['elapsed_ms']} ms)"
                    self.sql_meta_row.controls = [status_pill(summary, tone="ok")]
                    self._set_sql_empty("语句执行完成", f"{stmt_prefix}受影响行数: {res['affected_rows']}，耗时 {res['elapsed_ms']} ms")
                    await self._reload_tables_for_db_async()
                self._record_sql_history(sql, summary, True)
        except Exception as exc:
            self.sql_meta_row.controls = [status_pill("执行失败", tone="error")]
            self._record_sql_history(sql, f"报错: {exc}", False)
            self._set_sql_empty("SQL 执行报错", str(exc))
        self._safe_update()

    async def _export_current(self, fmt: str) -> None:
        if not self._last_columns or not self._last_rows:
            self._snack("当前没有可导出的表格结果，请先浏览数据表或执行查询")
            return
        tbl = self._selected_table or "query_result"
        ext = "md" if fmt == "md" else fmt
        text = DatabaseManagerService.export_rows(self._last_columns, self._last_rows, fmt=fmt, table_name=tbl)
        out_path = await save_file(self._page, dialog_title="导出查询结果", file_name=f"{tbl}.{ext}")
        if out_path:
            Path(out_path).write_text(text, encoding="utf-8-sig" if fmt == "csv" else "utf-8")
            self._snack(f"已导出 {len(self._last_rows)} 行至 {out_path}")

    # ── 新建 / 编辑连接弹窗 ──

    def _open_conn_dialog(self, *, edit_current: bool = False) -> None:
        cur = self._current_conn() if edit_current else None
        if edit_current and not cur:
            self._snack("请先选择要编辑的连接")
            return

        init_eng = (cur or {}).get("engine", "mysql")
        eng_dd = workspace_dropdown(
            label="数据库引擎",
            value=init_eng,
            options=[ft.dropdown.Option(k, v["label"]) for k, v in ENGINE_META.items()],
        )
        name_tf = workspace_text_field(label="连接显示名称（可选）", value=(cur or {}).get("name", ""), dense=True)
        host_tf = workspace_text_field(label="主机地址", value=(cur or {}).get("host", "127.0.0.1"), expand=3, dense=True)
        port_tf = workspace_text_field(
            label="端口",
            value=str((cur or {}).get("port") or ENGINE_META.get(init_eng, {}).get("default_port", 3306)),
            expand=1,
            dense=True,
        )
        user_tf = workspace_text_field(
            label="用户名",
            value=(cur or {}).get("user", "root" if init_eng == "mysql" else "postgres"),
            expand=1,
            dense=True,
        )
        pwd_tf = workspace_text_field(
            label="密码（本地加密存储）",
            value=(cur or {}).get("password", ""),
            password=True,
            can_reveal_password=True,
            expand=1,
            dense=True,
        )
        db_tf = workspace_text_field(label="默认数据库（可选）", value=(cur or {}).get("database", ""), expand=2, dense=True)
        ssl_cb = ft.Checkbox(label="启用 SSL/TLS", value=bool((cur or {}).get("ssl", False)))

        file_tf = workspace_text_field(label="SQLite 文件路径", value=(cur or {}).get("file_path", ""), expand=True, dense=True)

        async def _pick_db_in_dlg(_e=None):
            picked = await pick_files(self._page, dialog_title="选择 SQLite 文件", allowed_extensions=["db", "sqlite", "sqlite3"])
            if picked:
                file_tf.value = picked[0]["path"]
                self._safe_update()

        net_group = ft.Column(
            controls=[
                ft.Row([host_tf, port_tf], spacing=8),
                ft.Row([user_tf, pwd_tf], spacing=8),
                ft.Row([db_tf, ft.Row([ssl_cb], tight=True)], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ],
            spacing=8,
            visible=init_eng != "sqlite",
        )
        sqlite_group = ft.Row(
            controls=[file_tf, ft.OutlinedButton("浏览", icon=ft.Icons.FOLDER_OPEN, on_click=_pick_db_in_dlg)],
            spacing=8,
            visible=init_eng == "sqlite",
        )
        test_status = ft.Text("", size=12)

        def _on_eng_change(_e=None):
            eng = eng_dd.value or "mysql"
            is_sq = eng == "sqlite"
            net_group.visible = not is_sq
            sqlite_group.visible = is_sq
            if not is_sq and not cur:
                port_tf.value = str(ENGINE_META[eng]["default_port"])
                user_tf.value = "root" if eng == "mysql" else "postgres"
            self._safe_update()

        eng_dd.on_select = _on_eng_change

        def _collect_payload() -> dict[str, Any]:
            return {
                "id": (cur or {}).get("id", ""),
                "name": name_tf.value or "",
                "engine": eng_dd.value or "mysql",
                "host": host_tf.value or "127.0.0.1",
                "port": int((port_tf.value or "0").strip() or "0"),
                "user": user_tf.value or "",
                "password": pwd_tf.value or "",
                "database": db_tf.value or "",
                "file_path": file_tf.value or "",
                "ssl": bool(ssl_cb.value),
            }

        async def _test_conn_async():
            test_status.value = "正在测试连接..."
            test_status.color = ft.Colors.ON_SURFACE_VARIANT
            self._safe_update()
            try:
                info = await asyncio.to_thread(DatabaseManagerService.test_connection, _collect_payload())
                test_status.value = f"连接成功：{info['version']} · {info['table_count']} 张表 ({info['latency_ms']} ms)"
                test_status.color = ft.Colors.GREEN
            except Exception as exc:
                test_status.value = f"连接失败：{exc}"
                test_status.color = ft.Colors.ERROR
            self._safe_update()

        def _save_conn(_e=None):
            try:
                saved = self.service.upsert_connection(_collect_payload())
                self._page.pop_dialog()
                self._refresh_conn_dropdown(select_id=saved["id"])
                self._on_conn_selected()
            except Exception as exc:
                test_status.value = f"保存失败：{exc}"
                test_status.color = ft.Colors.ERROR
                self._safe_update()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("编辑数据库连接" if cur else "新建数据库连接", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=480,
                content=ft.Column(
                    controls=[eng_dd, name_tf, net_group, sqlite_group, test_status],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.OutlinedButton("测试连接", icon=ft.Icons.BOLT, on_click=lambda _: self._page.run_task(_test_conn_async)),
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton("保存并连接", on_click=_save_conn),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 通用辅助 ──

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


# 兼容旧引用别名
SqliteViewerView = DatabaseManagerView
