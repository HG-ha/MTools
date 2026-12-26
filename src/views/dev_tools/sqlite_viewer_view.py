# -*- coding: utf-8 -*-
"""统一数据库管理视图模块（MySQL / MariaDB / PostgreSQL / SQLite）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitColumn,
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services import ConfigService
from utils.lifecycle import close_dialog
from services.database_manager_service import (
    DatabaseManagerService,
    ENGINE_META,
    coerce_input_value,
)
from utils.file_utils import pick_files, save_file
from utils.tool_handoff import send_to_tool


_COMMON_COLUMN_TYPES: dict[str, list[str]] = {
    "sqlite": ["INTEGER", "TEXT", "REAL", "NUMERIC", "BLOB", "BOOLEAN", "DATETIME"],
    "mysql": ["INT", "BIGINT", "VARCHAR(100)", "VARCHAR(255)", "TEXT", "DECIMAL(10,2)", "TINYINT(1)", "DATETIME", "JSON"],
    "postgres": ["INTEGER", "BIGINT", "VARCHAR(100)", "TEXT", "NUMERIC(10,2)", "BOOLEAN", "TIMESTAMPTZ", "JSONB"],
}


class DatabaseManagerView(ft.Container):
    """统一连接管理 MySQL / PostgreSQL / SQLite：双击编辑数据、可视化建表改字段、内省 DDL、执行 SQL 与多格式导出。"""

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
        self._schema_columns: list[dict[str, Any]] = []
        self._column_meta_map: dict[str, dict[str, Any]] = {}
        self._pk_columns: list[str] = []
        self._active_tab: str = "data"
        self._sql_history: list[dict[str, Any]] = []
        self._sql_hist_idx: int = 0

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "数据库管理",
            "连接 MySQL / PostgreSQL / SQLite，支持双击单元格改数据、可视化建表改字段与交互式 SQL",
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
        self.readonly_sw = workspace_switch(
            label="只读保护",
            value=False,
            tooltip="开启后禁止修改表数据或执行写入 / DDL 语句（连接生产库时建议开启）",
        )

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
        self.table_count_txt = ft.Text("未连接数据库", size=11, color=ft.Colors.ON_SURFACE_VARIANT, expand=True)
        self.new_table_btn = ft.IconButton(
            icon=ft.Icons.ADD_BOX_OUTLINED,
            icon_size=17,
            width=28,
            height=28,
            padding=0,
            tooltip="新建数据表",
            on_click=lambda _: self._open_create_table_dialog(),
        )
        self.tables_col = ft.Column(spacing=5, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

        left_sidebar = workspace_panel(
            ft.Column(
                controls=[
                    self.table_filter_tf,
                    ft.Row(
                        [self.table_count_txt, self.new_table_btn],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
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
                ("data", "数据表操作", ft.Icons.TABLE_ROWS_OUTLINED),
                ("schema", "表结构与字段", ft.Icons.SCHEMA_OUTLINED),
                ("sql", "SQL 控制台", ft.Icons.TERMINAL),
            ],
            "data",
            self._on_tab_change,
        )

        export_menu = ft.PopupMenuButton(
            content=SurfaceContainer(
                surface_role="input",
                padding=ft.Padding.symmetric(horizontal=12, vertical=7),
                border_radius=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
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
                ft.PopupMenuItem(content=ft.Text("导出为 CSV (.csv)"), height=38, padding=ft.Padding.symmetric(horizontal=16, vertical=6), on_click=lambda _: self._page.run_task(self._export_current, "csv")),
                ft.PopupMenuItem(content=ft.Text("导出为 JSON (.json)"), height=38, padding=ft.Padding.symmetric(horizontal=16, vertical=6), on_click=lambda _: self._page.run_task(self._export_current, "json")),
                ft.PopupMenuItem(content=ft.Text("导出为 Markdown 表格 (.md)"), height=38, padding=ft.Padding.symmetric(horizontal=16, vertical=6), on_click=lambda _: self._page.run_task(self._export_current, "md")),
                ft.PopupMenuItem(content=ft.Text("导出为 SQL INSERT (.sql)"), height=38, padding=ft.Padding.symmetric(horizontal=16, vertical=6), on_click=lambda _: self._page.run_task(self._export_current, "sql")),
            ],
        )

        right_header = ft.Row(
            controls=[tab_bar, export_menu],
            spacing=8,
            run_spacing=6,
            wrap=True,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # Tab 1: 数据浏览与增删改
        self.where_tf = workspace_text_field(
            label="WHERE 条件",
            value="",
            hint_text="如 status = 'PAID' AND amount > 100",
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
        self.add_row_btn = ft.FilledButton(
            "新增记录",
            icon=ft.Icons.ADD,
            on_click=lambda _: self._open_row_form_dialog(mode="insert"),
        )
        self.prev_btn = ft.IconButton(icon=ft.Icons.CHEVRON_LEFT, icon_size=18, visual_density=ft.VisualDensity.COMPACT, tooltip="上一页", disabled=True, on_click=self._on_prev_page)
        self.next_btn = ft.IconButton(icon=ft.Icons.CHEVRON_RIGHT, icon_size=18, visual_density=ft.VisualDensity.COMPACT, tooltip="下一页", disabled=True, on_click=self._on_next_page)
        self.page_info_txt = ft.Text("未加载数据", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        filter_row = ft.Row(
            controls=[
                self.where_tf,
                self.order_dd,
                ft.Row([self.desc_cb], tight=True),
                ft.FilledTonalButton("筛选", icon=ft.Icons.FILTER_ALT_OUTLINED, on_click=lambda _: self._reset_and_browse()),
                self.add_row_btn,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        pager_row = ft.Row(
            controls=[
                self.page_info_txt,
                ft.Text("双击任意单元格可直接修改数据", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Container(expand=True),
                self.prev_btn,
                self.next_btn,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.data_grid_host = ft.Column(expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.data_section = ft.Column(
            controls=[filter_row, workspace_panel(self.data_grid_host, expand=True), pager_row],
            expand=True,
            spacing=6,
        )

        # Tab 2: 表结构与可视化改字段
        self.schema_body = ft.Column(expand=True, spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.schema_section = workspace_panel(self.schema_body, expand=True, visible=False)

        # Tab 3: 交互式 SQL 控制台
        self.sql_input = workspace_text_field(
            label="SQL 语句",
            value="",
            hint_text="支持分号分隔多条 SQL（SELECT / INSERT / UPDATE / ALTER / CREATE 等）及 USE <库名> 切库",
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
        self._set_data_empty("尚未选择数据表", "新建数据库连接或打开 .db 文件后，点击左侧表名浏览与编辑数据")
        self._set_schema_empty("尚未选择数据表", "选择左侧数据表后，可在此查看并可视化修改字段、主键索引与 DDL")
        self._set_sql_empty("输入 SQL 开始执行", "支持查询、写入、建表与多语句脚本执行")

    # ── 空态与表格渲染 ──

    def _is_selected_view(self) -> bool:
        for t in self._tables:
            if t.get("name") == self._selected_table:
                return str(t.get("kind") or "TABLE").upper() != "TABLE"
        return False

    def _ensure_writable_or_warn(self) -> bool:
        if not self._current_conn():
            self._snack("请先连接数据库")
            return False
        if bool(self.readonly_sw.value):
            self._snack("当前已开启「只读保护」，请先关闭顶部只读开关再修改数据或表结构")
            return False
        return True

    def _set_data_empty(self, title: str, hint: str) -> None:
        self.data_grid_host.scroll = None
        self.data_grid_host.controls = [empty_state_box(ft.Icons.TABLE_CHART_OUTLINED, title, hint)]

    def _set_schema_empty(self, title: str, hint: str) -> None:
        self.schema_body.scroll = None
        self.schema_body.controls = [empty_state_box(ft.Icons.SCHEMA_OUTLINED, title, hint)]

    def _set_sql_empty(self, title: str, hint: str) -> None:
        self.sql_grid_host.scroll = None
        self.sql_grid_host.controls = [empty_state_box(ft.Icons.TERMINAL, title, hint)]

    def _build_column_header(self, col_name: str, *, show_schema_meta: bool) -> ft.Control:
        meta = self._column_meta_map.get(col_name) if show_schema_meta else None
        if not meta:
            return ft.Text(col_name, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY)

        is_pk = bool(meta.get("pk"))
        col_type = str(meta.get("type") or "ANY").upper()
        nullable = bool(meta.get("nullable", True))
        top_items: list[ft.Control] = []
        if is_pk:
            top_items.append(ft.Icon(ft.Icons.VPN_KEY_ROUNDED, size=11, color=ft.Colors.AMBER))
        top_items.append(ft.Text(col_name, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY))
        if not nullable and not is_pk:
            top_items.append(ft.Text("*", size=11, weight=ft.FontWeight.W_700, color=ft.Colors.ERROR))

        return ft.Column(
            controls=[
                ft.Row(top_items, spacing=3, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Text(col_type, size=9.5, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=1,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
        )

    def _build_datatable(
        self,
        columns: list[str],
        rows: list[list[Any]],
        *,
        editable: bool = False,
        show_schema_meta: bool = False,
    ) -> ft.Control:
        if not columns:
            return empty_state_box(ft.Icons.INFO_OUTLINE, "无返回列", "语句已成功执行，无结果集返回")
        if not rows:
            hint = "点击右上方「新增记录」可直接向此表插入数据" if editable else "当前表暂无记录，或筛选条件未命中任何数据"
            return empty_state_box(ft.Icons.INBOX_OUTLINED, "暂无数据记录 (0 行)", hint)

        has_meta = show_schema_meta and bool(self._column_meta_map)
        dt_cols = [
            ft.DataColumn(self._build_column_header(col, show_schema_meta=has_meta))
            for col in columns
        ]
        if editable:
            dt_cols.append(
                ft.DataColumn(ft.Text("操作", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT))
            )

        dt_rows = []
        for row_vals in rows:
            row_dict = dict(zip(columns, row_vals))
            cells: list[ft.DataCell] = []
            for col_name, v in zip(columns, row_vals):
                if v is None:
                    txt = ft.Text("NULL", size=12, italic=True, color=ft.Colors.ON_SURFACE_VARIANT)
                else:
                    s = str(v).replace("\n", " ↵ ")
                    if len(s) > 48:
                        s = s[:48] + "…"
                    txt = ft.Text(s, size=12, font_family=MONO_FONT_FAMILY)

                if editable:
                    cells.append(
                        ft.DataCell(
                            txt,
                            tooltip="双击修改此单元格",
                            on_double_tap=lambda _, cn=col_name, cv=v, rd=dict(row_dict): self._open_edit_cell_dialog(cn, cv, rd),
                        )
                    )
                else:
                    cells.append(ft.DataCell(txt))

            if editable:
                action_row = ft.Row(
                    controls=[
                        ft.IconButton(
                            icon=ft.Icons.VISIBILITY_OUTLINED,
                            icon_size=14,
                            width=24,
                            height=24,
                            padding=0,
                            tooltip="查看整行详情",
                            on_click=lambda _, c=list(columns), r=list(row_vals): self._open_row_detail_dialog(c, r),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.EDIT_OUTLINED,
                            icon_size=14,
                            width=24,
                            height=24,
                            padding=0,
                            tooltip="编辑整行",
                            on_click=lambda _, rd=dict(row_dict): self._open_row_form_dialog(mode="edit", original_row=rd),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_OUTLINE,
                            icon_size=14,
                            icon_color=ft.Colors.ERROR,
                            width=24,
                            height=24,
                            padding=0,
                            tooltip="删除该行",
                            on_click=lambda _, rd=dict(row_dict): self._open_delete_row_dialog(rd),
                        ),
                    ],
                    spacing=2,
                    tight=True,
                )
                cells.append(ft.DataCell(action_row))
                dt_rows.append(ft.DataRow(cells=cells))
            else:
                dt_rows.append(
                    ft.DataRow(
                        cells=cells,
                        on_select_change=lambda _, r=list(row_vals), c=list(columns): self._open_row_detail_dialog(c, r),
                    )
                )

        table = ft.DataTable(
            columns=dt_cols,
            rows=dt_rows,
            heading_row_height=44 if has_meta else 34,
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
            meta = self._column_meta_map.get(col)
            col_label = f"{col} ({meta['type']})" if meta and meta.get("type") else col
            disp = "NULL" if val is None else str(val)
            if isinstance(val, str) and val.strip().startswith(("{", "[")):
                try:
                    disp = json.dumps(json.loads(val), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            items.append(
                kv_row(
                    col_label,
                    disp,
                    label_width=155,
                    on_copy=lambda _, t=("" if val is None else str(val)): self._page.run_task(self._copy_text, t),
                )
            )
        dlg = workspace_dialog(
            self._page,
            title="单行记录完整详情",
            icon=ft.Icons.ARTICLE_OUTLINED,
            width=580,
            height=390,
            content=ft.Column(items, scroll=ft.ScrollMode.AUTO, spacing=0),
            actions=[
                ft.OutlinedButton("复制 JSON", icon=ft.Icons.COPY, on_click=lambda _: self._page.run_task(self._copy_text, raw_json)),
                ft.FilledTonalButton("关闭", on_click=lambda _: close_dialog(self._page)),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 可视化数据行增删改（双击单元格、新增记录、编辑整行、删除行） ──

    def _open_edit_cell_dialog(self, col_name: str, current_val: Any, original_row: dict[str, Any]) -> None:
        if not self._ensure_writable_or_warn():
            return
        if self._is_selected_view():
            self._snack("视图不支持直接修改单元格，请编辑底层数据表")
            return

        meta = self._column_meta_map.get(col_name, {})
        col_type = str(meta.get("type") or "TEXT")
        is_nullable = bool(meta.get("nullable", True)) and not bool(meta.get("pk"))
        str_val = "" if current_val is None else str(current_val)
        is_multiline = ("\n" in str_val) or len(str_val) > 80 or any(k in col_type.upper() for k in ("TEXT", "JSON", "CLOB"))

        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)
        null_sw = workspace_switch(label="置为 NULL", value=(current_val is None), disabled=not is_nullable and current_val is not None)
        val_tf = workspace_text_field(
            label=f"字段值 ({col_name})",
            value=str_val,
            multiline=is_multiline,
            min_lines=3 if is_multiline else 1,
            max_lines=8 if is_multiline else 1,
            autofocus=True,
            disabled=(current_val is None),
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=13),
        )

        def _on_null_toggle(_e=None) -> None:
            val_tf.disabled = bool(null_sw.value)
            self._safe_update()

        null_sw.on_change = _on_null_toggle

        async def _commit_cell_async() -> None:
            conn = self._current_conn()
            if not conn or not self._selected_table:
                return
            try:
                coerced = coerce_input_value(val_tf.value, col_type, is_null=bool(null_sw.value))
                await asyncio.to_thread(
                    DatabaseManagerService.update_cell,
                    conn,
                    self._selected_table,
                    column=col_name,
                    new_value=coerced,
                    original_row=original_row,
                    pk_columns=self._pk_columns,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                await self._browse_table_async(False)
                self._snack(f"已更新 {self._selected_table}.{col_name}")
            except Exception as exc:
                err_txt.value = f"保存失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        if not is_multiline:
            val_tf.on_submit = lambda _: self._page.run_task(_commit_cell_async)

        pk_hint = ""
        if self._pk_columns:
            pk_pairs = [f"{k}={original_row.get(k)!r}" for k in self._pk_columns if k in original_row]
            if pk_pairs:
                pk_hint = "定位主键: " + ", ".join(pk_pairs)

        dlg = workspace_dialog(
            self._page,
            title=f"修改单元格 · {col_name}",
            icon=ft.Icons.EDIT_NOTE_ROUNDED,
            header_trailing=status_pill(col_type, tone="info"),
            width=480,
            content=ft.Column(
                controls=[
                    *([ft.Text(pk_hint, size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT)] if pk_hint else []),
                    val_tf,
                    ft.Row(
                        [
                            null_sw,
                            ft.Text(
                                "允许 NULL" if is_nullable else "NOT NULL 约束字段",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    err_txt,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("保存修改", icon=ft.Icons.CHECK, on_click=lambda _: self._page.run_task(_commit_cell_async)),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_row_form_dialog(self, *, mode: str = "insert", original_row: Optional[dict[str, Any]] = None) -> None:
        if not self._ensure_writable_or_warn():
            return
        if not self._selected_table:
            self._snack("请先在左侧选择一张数据表")
            return
        if self._is_selected_view():
            self._snack("视图不支持直接新增或编辑记录")
            return

        cols_meta = self._schema_columns or [
            {"name": c, "type": "TEXT", "nullable": True, "default": "", "pk": False, "extra": ""}
            for c in self._last_columns
        ]
        if not cols_meta:
            self._snack("未能读取当前表字段列表")
            return

        is_insert = mode == "insert"
        field_bindings: list[dict[str, Any]] = []
        form_rows: list[ft.Control] = []

        for cm in cols_meta:
            cname = cm["name"]
            ctype = str(cm.get("type") or "TEXT")
            is_pk = bool(cm.get("pk"))
            is_nullable = bool(cm.get("nullable", True)) and not is_pk
            dflt = str(cm.get("default") or "")
            is_auto = is_pk and ("auto_increment" in str(cm.get("extra") or "").lower() or "INT" in ctype.upper() or "SERIAL" in ctype.upper())

            orig_v = (original_row or {}).get(cname)
            use_default_init = is_insert and (is_auto or bool(dflt))
            is_null_init = (not is_insert) and (orig_v is None)

            tf = workspace_text_field(
                label=f"{cname}  ({ctype}{' · PK' if is_pk else ''})",
                value="" if (is_insert or orig_v is None) else str(orig_v),
                hint_text=f"默认: {dflt}" if dflt else ("自增 / 默认" if is_auto else ""),
                dense=True,
                expand=True,
                disabled=(use_default_init or is_null_init),
                text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12.5),
            )
            default_cb = ft.Checkbox(
                label="默认/自增",
                value=use_default_init,
                visible=is_insert,
            )
            null_cb = ft.Checkbox(
                label="NULL",
                value=is_null_init,
                disabled=not is_nullable and not is_null_init,
            )

            def _sync_field_state(_e=None, _tf=tf, _dcb=default_cb, _ncb=null_cb) -> None:
                if _dcb.visible and _dcb.value:
                    _ncb.value = False
                    _tf.disabled = True
                elif _ncb.value:
                    _tf.disabled = True
                else:
                    _tf.disabled = False
                self._safe_update()

            default_cb.on_change = _sync_field_state
            null_cb.on_change = _sync_field_state

            field_bindings.append({
                "name": cname,
                "type": ctype,
                "tf": tf,
                "default_cb": default_cb,
                "null_cb": null_cb,
            })
            right_toggles = [c for c in (default_cb, null_cb) if c.visible]
            form_rows.append(
                ft.Row(
                    [tf, *right_toggles],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )

        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _submit_row_async() -> None:
            conn = self._current_conn()
            if not conn or not self._selected_table:
                return
            try:
                payload: dict[str, Any] = {}
                for fb in field_bindings:
                    if is_insert and fb["default_cb"].value:
                        continue
                    payload[fb["name"]] = coerce_input_value(
                        fb["tf"].value,
                        fb["type"],
                        is_null=bool(fb["null_cb"].value),
                    )
                if is_insert:
                    await asyncio.to_thread(
                        DatabaseManagerService.insert_row,
                        conn,
                        self._selected_table,
                        values=payload,
                        database=self._current_db(),
                        read_only=bool(self.readonly_sw.value),
                    )
                    msg = f"已向 {self._selected_table} 新增 1 条记录"
                else:
                    await asyncio.to_thread(
                        DatabaseManagerService.update_row,
                        conn,
                        self._selected_table,
                        new_values=payload,
                        original_row=original_row or {},
                        pk_columns=self._pk_columns,
                        database=self._current_db(),
                        read_only=bool(self.readonly_sw.value),
                    )
                    msg = f"已更新 {self._selected_table} 记录"
                close_dialog(self._page)
                await self._refresh_tables_and_current_async()
                self._snack(msg)
            except Exception as exc:
                err_txt.value = f"提交失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title=f"{'新增记录' if is_insert else '编辑记录'} · {self._selected_table}",
            icon=ft.Icons.ADD_CIRCLE_OUTLINE if is_insert else ft.Icons.EDIT_OUTLINED,
            width=580,
            height=min(440, 80 + len(form_rows) * 56),
            content=ft.Column(
                controls=[
                    ft.Column(form_rows, spacing=8, scroll=ft.ScrollMode.AUTO, expand=True),
                    err_txt,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(
                    "插入记录" if is_insert else "保存修改",
                    icon=ft.Icons.CHECK,
                    on_click=lambda _: self._page.run_task(_submit_row_async),
                ),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_delete_row_dialog(self, original_row: dict[str, Any]) -> None:
        if not self._ensure_writable_or_warn():
            return
        preview_pairs = (
            [f"{k} = {original_row.get(k)!r}" for k in self._pk_columns if k in original_row]
            if self._pk_columns
            else [f"{k} = {v!r}" for k, v in list(original_row.items())[:4]]
        )
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _confirm_del_async() -> None:
            conn = self._current_conn()
            if not conn or not self._selected_table:
                return
            try:
                await asyncio.to_thread(
                    DatabaseManagerService.delete_row,
                    conn,
                    self._selected_table,
                    original_row=original_row,
                    pk_columns=self._pk_columns,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                await self._refresh_tables_and_current_async()
                self._snack(f"已从 {self._selected_table} 删除该行")
            except Exception as exc:
                err_txt.value = f"删除失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title=f"删除记录 · {self._selected_table}",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=440,
            content=ft.Column(
                controls=[
                    ft.Text("确认永久删除以下数据行吗？此操作不可撤销：", size=12.5),
                    SurfaceContainer(
                        surface_role="card",
                        padding=10,
                        border_radius=7,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Text(", ".join(preview_pairs), size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    ),
                    err_txt,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(
                    "确认删除",
                    icon=ft.Icons.DELETE_FOREVER,
                    style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                    on_click=lambda _: self._page.run_task(_confirm_del_async),
                ),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 可视化建表、加字段、改字段、重命名表与删表弹窗 ──

    def _open_create_table_dialog(self) -> None:
        if not self._ensure_writable_or_warn():
            return
        conn = self._current_conn()
        engine = str((conn or {}).get("engine") or "sqlite").lower()
        type_presets = _COMMON_COLUMN_TYPES.get(engine, _COMMON_COLUMN_TYPES["sqlite"])

        tbl_name_tf = workspace_text_field(label="新数据表名", value="", hint_text="如 users / orders", dense=True, autofocus=True)
        rows_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        ddl_preview = ft.Text("", size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)
        col_specs: list[dict[str, Any]] = []

        def _refresh_ddl_preview() -> None:
            tname = (tbl_name_tf.value or "").strip() or "new_table"
            try:
                cols_payload = [
                    {
                        "name": (sp["name_tf"].value or "").strip(),
                        "type": (sp["type_tf"].value or "TEXT").strip(),
                        "pk": bool(sp["pk_cb"].value),
                        "auto_increment": bool(sp["auto_cb"].value),
                        "nullable": not bool(sp["nn_cb"].value) and not bool(sp["pk_cb"].value),
                        "default": (sp["dflt_tf"].value or "").strip() or None,
                    }
                    for sp in col_specs
                    if (sp["name_tf"].value or "").strip()
                ]
                ddl_preview.value = DatabaseManagerService.build_create_table_sql(engine, tname, cols_payload) if cols_payload else ""
            except Exception as exc:
                ddl_preview.value = f"-- 预览提示: {exc}"
            self._safe_update()

        tbl_name_tf.on_change = lambda _: _refresh_ddl_preview()

        def _add_col_spec(name: str = "", ctype: str = "", pk: bool = False, auto_inc: bool = False, not_null: bool = False) -> None:
            init_type = ctype or (type_presets[0] if pk else ("VARCHAR(100)" if engine != "sqlite" else "TEXT"))
            name_tf = workspace_text_field(label="字段名", value=name, expand=2, dense=True, on_change=lambda _: _refresh_ddl_preview())
            type_dd = workspace_dropdown(
                label="常用类型",
                value=init_type if init_type in type_presets else type_presets[0],
                width=128,
                dense=True,
                options=[ft.dropdown.Option(t, t) for t in type_presets],
            )
            type_tf = workspace_text_field(label="类型定义", value=init_type, width=125, dense=True, on_change=lambda _: _refresh_ddl_preview())
            dflt_tf = workspace_text_field(label="默认值", value="", width=95, dense=True, on_change=lambda _: _refresh_ddl_preview())
            pk_cb = ft.Checkbox(label="主键", value=pk)
            auto_cb = ft.Checkbox(label="自增", value=auto_inc, disabled=not pk)
            nn_cb = ft.Checkbox(label="非空", value=not_null or pk, disabled=pk)

            def _on_preset(_e=None) -> None:
                if type_dd.value:
                    type_tf.value = type_dd.value
                    _refresh_ddl_preview()

            def _on_pk(_e=None) -> None:
                is_p = bool(pk_cb.value)
                auto_cb.disabled = not is_p
                if not is_p:
                    auto_cb.value = False
                nn_cb.disabled = is_p
                if is_p:
                    nn_cb.value = True
                _refresh_ddl_preview()

            type_dd.on_select = _on_preset
            pk_cb.on_change = _on_pk
            auto_cb.on_change = lambda _: _refresh_ddl_preview()
            nn_cb.on_change = lambda _: _refresh_ddl_preview()

            spec: dict[str, Any] = {
                "name_tf": name_tf,
                "type_tf": type_tf,
                "dflt_tf": dflt_tf,
                "pk_cb": pk_cb,
                "auto_cb": auto_cb,
                "nn_cb": nn_cb,
            }

            def _remove_row(_e=None) -> None:
                if len(col_specs) <= 1:
                    return
                col_specs.remove(spec)
                rows_col.controls.remove(row_card)
                _refresh_ddl_preview()

            del_btn = ft.IconButton(icon=ft.Icons.CLOSE_ROUNDED, icon_size=15, width=26, height=26, padding=0, tooltip="移除此字段", on_click=_remove_row)
            row_card = SurfaceContainer(
                surface_role="card",
                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                border_radius=7,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                content=ft.Row(
                    [name_tf, type_dd, type_tf, dflt_tf, pk_cb, auto_cb, nn_cb, del_btn],
                    spacing=5,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            spec["card"] = row_card
            col_specs.append(spec)
            rows_col.controls.append(row_card)
            _refresh_ddl_preview()

        _add_col_spec("id", "INTEGER" if engine != "mysql" else "BIGINT", pk=True, auto_inc=True, not_null=True)
        _add_col_spec("name", "TEXT" if engine == "sqlite" else "VARCHAR(100)", pk=False, auto_inc=False, not_null=True)

        async def _submit_create_table() -> None:
            cur_conn = self._current_conn()
            if not cur_conn:
                return
            tname = (tbl_name_tf.value or "").strip()
            if not tname:
                err_txt.value = "请输入新数据表名"
                err_txt.visible = True
                self._safe_update()
                return
            try:
                cols_payload = [
                    {
                        "name": (sp["name_tf"].value or "").strip(),
                        "type": (sp["type_tf"].value or "TEXT").strip(),
                        "pk": bool(sp["pk_cb"].value),
                        "auto_increment": bool(sp["auto_cb"].value),
                        "nullable": not bool(sp["nn_cb"].value) and not bool(sp["pk_cb"].value),
                        "default": (sp["dflt_tf"].value or "").strip() or None,
                    }
                    for sp in col_specs
                ]
                await asyncio.to_thread(
                    DatabaseManagerService.create_table,
                    cur_conn,
                    tname,
                    cols_payload,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                self._selected_table = tname
                await self._refresh_tables_and_current_async(select_table=tname)
                self._snack(f"已创建数据表 {tname}")
            except Exception as exc:
                err_txt.value = f"建表失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="新建数据表",
            icon=ft.Icons.ADD_BOX_OUTLINED,
            width=790,
            height=470,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            tbl_name_tf,
                            ft.FilledTonalButton("添加字段", icon=ft.Icons.ADD, on_click=lambda _: _add_col_spec()),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    rows_col,
                    SurfaceContainer(
                        surface_role="card",
                        padding=8,
                        border_radius=7,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ddl_preview,
                    ),
                    err_txt,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("创建数据表", icon=ft.Icons.CHECK, on_click=lambda _: self._page.run_task(_submit_create_table)),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_column_dialog(self, *, mode: str = "add", col_meta: Optional[dict[str, Any]] = None) -> None:
        if not self._ensure_writable_or_warn():
            return
        if not self._selected_table:
            self._snack("请先选择数据表")
            return
        conn = self._current_conn()
        engine = str((conn or {}).get("engine") or "sqlite").lower()
        presets = _COMMON_COLUMN_TYPES.get(engine, _COMMON_COLUMN_TYPES["sqlite"])
        is_add = mode == "add"
        cur = col_meta or {}

        init_type = str(cur.get("type") or presets[1])
        name_tf = workspace_text_field(label="字段名称", value=str(cur.get("name") or ""), dense=True, autofocus=True)
        preset_dd = workspace_dropdown(
            label="常用类型速选",
            value=init_type.upper() if init_type.upper() in presets else presets[0],
            width=155,
            dense=True,
            options=[ft.dropdown.Option(t, t) for t in presets],
        )
        type_tf = workspace_text_field(
            label="数据类型（可自定义长度/精度）",
            value=init_type,
            expand=True,
            dense=True,
        )

        def _on_preset_pick(_e=None) -> None:
            if preset_dd.value:
                type_tf.value = preset_dd.value
                self._safe_update()

        preset_dd.on_select = _on_preset_pick

        is_pk = bool(cur.get("pk"))
        nullable_sw = workspace_switch(
            label="允许为空 (NULL)",
            value=True if is_add else bool(cur.get("nullable", True)),
            disabled=is_pk,
        )
        dflt_tf = workspace_text_field(
            label="默认值（可选，如 0 / active / CURRENT_TIMESTAMP）",
            value=str(cur.get("default") or ""),
            dense=True,
        )
        comment_tf = workspace_text_field(
            label="字段注释（MySQL / PostgreSQL 支持）",
            value=str(cur.get("comment") or ""),
            dense=True,
            visible=(engine != "sqlite"),
        )
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _submit_col_async() -> None:
            cur_conn = self._current_conn()
            if not cur_conn or not self._selected_table:
                return
            cname = (name_tf.value or "").strip()
            ctype = (type_tf.value or "").strip()
            if not cname or not ctype:
                err_txt.value = "字段名称与数据类型均不能为空"
                err_txt.visible = True
                self._safe_update()
                return
            try:
                dflt_raw = (dflt_tf.value or "").strip()
                if is_add:
                    await asyncio.to_thread(
                        DatabaseManagerService.add_column,
                        cur_conn,
                        self._selected_table,
                        col_name=cname,
                        col_type=ctype,
                        nullable=bool(nullable_sw.value),
                        default=dflt_raw if dflt_raw else None,
                        comment=(comment_tf.value or "").strip(),
                        database=self._current_db(),
                        read_only=bool(self.readonly_sw.value),
                    )
                    msg = f"已新增字段 {cname} ({ctype})"
                else:
                    await asyncio.to_thread(
                        DatabaseManagerService.alter_column,
                        cur_conn,
                        self._selected_table,
                        old_name=str(cur["name"]),
                        new_name=cname,
                        col_type=ctype,
                        nullable=bool(nullable_sw.value),
                        default=dflt_raw,
                        comment=(comment_tf.value or "").strip(),
                        database=self._current_db(),
                        read_only=bool(self.readonly_sw.value),
                    )
                    msg = f"已修改字段 {cname}"
                close_dialog(self._page)
                await self._load_selected_table_async()
                self._snack(msg)
            except Exception as exc:
                err_txt.value = f"操作失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title=f"{'新增字段' if is_add else '修改字段'} · {self._selected_table}",
            icon=ft.Icons.VIEW_COLUMN_OUTLINED,
            width=500,
            content=ft.Column(
                controls=[
                    name_tf,
                    ft.Row([preset_dd, type_tf], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    nullable_sw,
                    dflt_tf,
                    comment_tf,
                    err_txt,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(
                    "添加字段" if is_add else "保存变更",
                    icon=ft.Icons.CHECK,
                    on_click=lambda _: self._page.run_task(_submit_col_async),
                ),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_drop_column_dialog(self, col_name: str) -> None:
        if not self._ensure_writable_or_warn():
            return
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _confirm_drop_col() -> None:
            conn = self._current_conn()
            if not conn or not self._selected_table:
                return
            try:
                await asyncio.to_thread(
                    DatabaseManagerService.drop_column,
                    conn,
                    self._selected_table,
                    col_name=col_name,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                await self._load_selected_table_async()
                self._snack(f"已删除字段 {col_name}")
            except Exception as exc:
                err_txt.value = f"删除字段失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title=f"删除字段 · {col_name}",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=430,
            content=ft.Column(
                [
                    ft.Text(f"确定要从表「{self._selected_table}」中永久删除字段「{col_name}」及其全部数据吗？", size=12.5),
                    err_txt,
                ],
                spacing=8,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(
                    "确认删除字段",
                    icon=ft.Icons.DELETE_OUTLINE,
                    style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                    on_click=lambda _: self._page.run_task(_confirm_drop_col),
                ),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_rename_table_dialog(self) -> None:
        if not self._ensure_writable_or_warn() or not self._selected_table:
            return
        old_tbl = self._selected_table
        new_tf = workspace_text_field(label="新表名", value=old_tbl, dense=True, autofocus=True)
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _submit_rename() -> None:
            conn = self._current_conn()
            new_name = (new_tf.value or "").strip()
            if not conn or not new_name:
                return
            try:
                await asyncio.to_thread(
                    DatabaseManagerService.rename_table,
                    conn,
                    old_tbl,
                    new_name,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                await self._refresh_tables_and_current_async(select_table=new_name)
                self._snack(f"已将表 {old_tbl} 重命名为 {new_name}")
            except Exception as exc:
                err_txt.value = f"重命名失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        new_tf.on_submit = lambda _: self._page.run_task(_submit_rename)
        dlg = workspace_dialog(
            self._page,
            title=f"重命名数据表 · {old_tbl}",
            icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
            width=420,
            content=ft.Column([new_tf, err_txt], spacing=10, tight=True),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("确认重命名", icon=ft.Icons.CHECK, on_click=lambda _: self._page.run_task(_submit_rename)),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_drop_table_dialog(self) -> None:
        if not self._ensure_writable_or_warn() or not self._selected_table:
            return
        target_tbl = self._selected_table
        is_v = self._is_selected_view()
        err_txt = ft.Text("", size=11.5, color=ft.Colors.ERROR, visible=False)

        async def _confirm_drop_tbl() -> None:
            conn = self._current_conn()
            if not conn:
                return
            try:
                await asyncio.to_thread(
                    DatabaseManagerService.drop_table,
                    conn,
                    target_tbl,
                    is_view=is_v,
                    database=self._current_db(),
                    read_only=bool(self.readonly_sw.value),
                )
                close_dialog(self._page)
                await self._reload_tables_for_db_async()
                self._snack(f"已删除{'视图' if is_v else '数据表'} {target_tbl}")
            except Exception as exc:
                err_txt.value = f"删除失败：{exc}"
                err_txt.visible = True
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title=f"删除{'视图' if is_v else '数据表'} · {target_tbl}",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=430,
            content=ft.Column(
                [
                    ft.Text(f"确定要永久删除{'视图' if is_v else '数据表'}「{target_tbl}」吗？该操作不可恢复！", size=12.5),
                    err_txt,
                ],
                spacing=8,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(
                    "永久删除",
                    icon=ft.Icons.DELETE_FOREVER,
                    style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                    on_click=lambda _: self._page.run_task(_confirm_drop_tbl),
                ),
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
            raw_p = picked[0]["path"] if isinstance(picked[0], dict) else getattr(picked[0], "path", None)
            if raw_p:
                self.add_files([Path(raw_p)])

    def _on_delete_conn(self, e=None) -> None:
        conn = self._current_conn()
        if not conn:
            self._snack("请先选择一个连接")
            return
        self.service.delete_connection(conn["id"])
        self._tables = []
        self._selected_table = ""
        self._schema_columns = []
        self._column_meta_map = {}
        self._pk_columns = []
        self._refresh_conn_dropdown(select_id="")
        self.db_dd.visible = False
        self.table_count_txt.value = "未连接数据库"
        self._render_table_list()
        self._set_data_empty("尚未选择数据表", "新建连接或拖入 .db 文件开始操作数据表")
        self._set_schema_empty("尚未选择数据表", "选择左侧数据表后查看并修改字段与 DDL")
        self._safe_update()

    def _on_conn_selected(self) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._load_conn_async)

    async def _refresh_tables_and_current_async(self, *, select_table: Optional[str] = None) -> None:
        conn = self._current_conn()
        if not conn:
            return
        self._tables = await asyncio.to_thread(DatabaseManagerService.list_tables, conn, self._current_db())
        self.table_count_txt.value = f"共 {len(self._tables)} 张表 / 视图"
        names = {t["name"] for t in self._tables}
        if select_table and select_table in names:
            self._selected_table = select_table
        elif self._selected_table not in names:
            self._selected_table = self._tables[0]["name"] if self._tables else ""
        self._render_table_list()
        if self._selected_table:
            await self._load_selected_table_async()
        else:
            self._set_data_empty("当前库暂无数据表", "点击左侧「+」按钮即可可视化新建数据表")
            self._set_schema_empty("当前库暂无数据表", "点击左侧「+」按钮即可可视化新建数据表")
        self._safe_update()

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
                self._set_data_empty("当前库暂无数据表", "点击左侧「+」按钮可可视化新建数据表，或在「SQL 控制台」执行建表")
                self._set_schema_empty("当前库暂无数据表", "点击左侧「+」按钮可可视化新建数据表")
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
            names = {t["name"] for t in self._tables}
            if self._selected_table not in names:
                self._selected_table = self._tables[0]["name"] if self._tables else ""
            self._render_table_list()
            if self._selected_table:
                await self._load_selected_table_async()
            else:
                self._set_data_empty("当前库暂无数据表", "点击左侧「+」按钮即可新建数据表")
                self._set_schema_empty("当前库暂无数据表", "点击左侧「+」按钮即可新建数据表")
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
            hint = "请调整过滤词" if self._tables else "连接数据库后点击上方「+」新建数据表"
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
            inner_col = ft.Column(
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
                                width=22,
                                height=22,
                                padding=0,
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
            )
            if selected:
                card: ft.Control = ft.Container(
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    border_radius=8,
                    ink=True,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER,
                    border=ft.Border.all(1, ft.Colors.PRIMARY),
                    on_click=lambda _, n=tname: self._select_table(n),
                    content=inner_col,
                )
            else:
                card = SurfaceContainer(
                    surface_role="card",
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    border_radius=8,
                    ink=True,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    on_click=lambda _, n=tname: self._select_table(n),
                    content=inner_col,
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
        # 先内省表结构（获取字段真实数据类型与主键），再渲染带类型表头与可双击编辑的数据表
        await self._inspect_schema_async()
        await self._browse_table_async(update_order_options=True)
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

            editable = not self._is_selected_view()
            grid = self._build_datatable(cols, rows, editable=editable, show_schema_meta=True)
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
            self._schema_columns = cols
            self._column_meta_map = {c["name"]: c for c in cols}
            pks = [c["name"] for c in cols if c.get("pk")]
            self._pk_columns = pks
            is_view = self._is_selected_view()

            kpis = ft.Row(
                [
                    metric_card("当前表", info["table"], accent_color=ft.Colors.PRIMARY, min_width=140),
                    metric_card("字段总数", str(len(cols)), min_width=100),
                    metric_card("主键", ", ".join(pks) if pks else "无", min_width=120),
                    metric_card("索引 / 外键", f"{len(idxs)} / {len(fks)}", min_width=110),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )

            actions = ft.Row(
                [
                    *([
                        ft.FilledButton(
                            "新增字段",
                            icon=ft.Icons.ADD,
                            on_click=lambda _: self._open_column_dialog(mode="add"),
                        ),
                        ft.FilledTonalButton(
                            "重命名表",
                            icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
                            on_click=lambda _: self._open_rename_table_dialog(),
                        ),
                    ] if not is_view else []),
                    ft.OutlinedButton(
                        "复制 DDL",
                        icon=ft.Icons.COPY,
                        on_click=lambda _: self._page.run_task(self._copy_text, self._last_ddl),
                    ),
                    ft.OutlinedButton(
                        "生成 ER 图",
                        icon=ft.Icons.SCHEMA_OUTLINED,
                        on_click=lambda _: send_to_tool(self._page, "dev.mermaid_table", text=self._last_ddl) if self._last_ddl else None,
                    ),
                    ft.OutlinedButton(
                        "删除当前表" if not is_view else "删除视图",
                        icon=ft.Icons.DELETE_OUTLINE,
                        style=ft.ButtonStyle(color=ft.Colors.ERROR),
                        on_click=lambda _: self._open_drop_table_dialog(),
                    ),
                ],
                spacing=8,
                run_spacing=6,
                wrap=True,
            )

            col_rows: list[ft.Control] = [
                SurfaceContainer(
                    surface_role="card",
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border_radius=6,
                    content=ft.Row(
                        [
                            ft.Text("字段名", width=155, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("数据类型", width=135, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("约束属性", width=120, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("默认值", width=105, size=12, weight=ft.FontWeight.W_600),
                            ft.Text("字段注释", expand=True, size=12, weight=ft.FontWeight.W_600),
                            *([ft.Text("操作", width=56, size=12, weight=ft.FontWeight.W_600)] if not is_view else []),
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
                if "auto_increment" in str(c.get("extra") or "").lower():
                    badges.append("AUTO")

                row_items: list[ft.Control] = [
                    ft.Row(
                        [
                            *([ft.Icon(ft.Icons.VPN_KEY_ROUNDED, size=12, color=ft.Colors.AMBER)] if c.get("pk") else []),
                            ft.Text(c["name"], size=12, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, selectable=True, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        width=155,
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(c["type"], width=135, size=12, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
                    ft.Text(" · ".join(badges) or "NULL", width=120, size=11, color=ft.Colors.AMBER if c.get("pk") else ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(c["default"] or "-", width=105, size=11, font_family=MONO_FONT_FAMILY, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(c.get("comment") or "-", expand=True, size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                ]
                if not is_view:
                    row_items.append(
                        ft.Row(
                            [
                                ft.IconButton(
                                    icon=ft.Icons.EDIT_OUTLINED,
                                    icon_size=14,
                                    width=24,
                                    height=24,
                                    padding=0,
                                    tooltip="修改 / 重命名字段",
                                    on_click=lambda _, cm=dict(c): self._open_column_dialog(mode="edit", col_meta=cm),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE,
                                    icon_size=14,
                                    icon_color=ft.Colors.ERROR,
                                    width=24,
                                    height=24,
                                    padding=0,
                                    disabled=len(cols) <= 1,
                                    tooltip="删除字段",
                                    on_click=lambda _, cn=c["name"]: self._open_drop_column_dialog(cn),
                                ),
                            ],
                            width=56,
                            spacing=2,
                            tight=True,
                        )
                    )
                col_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                        border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))),
                        content=ft.Row(row_items, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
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
                    SurfaceContainer(
                        surface_role="card",
                        padding=10,
                        border_radius=8,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Text(ddl, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    )
                )

            self.schema_body.scroll = ft.ScrollMode.AUTO
            self.schema_body.controls = sections
        except Exception as exc:
            self._schema_columns = []
            self._column_meta_map = {}
            self._pk_columns = []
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
                SurfaceContainer(
                    surface_role="card",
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
        self._set_sql_empty("输入 SQL 开始执行", "支持多语句连续执行与 USE <库名> 切库，点击任意行可查看完整字段详情")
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
                grid = self._build_datatable(res["columns"], res["rows"], editable=False)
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
                raw_p = picked[0]["path"] if isinstance(picked[0], dict) else getattr(picked[0], "path", None)
                if raw_p:
                    file_tf.value = raw_p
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
                close_dialog(self._page)
                self._refresh_conn_dropdown(select_id=saved["id"])
                self._on_conn_selected()
            except Exception as exc:
                test_status.value = f"保存失败：{exc}"
                test_status.color = ft.Colors.ERROR
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="编辑数据库连接" if cur else "新建数据库连接",
            icon=ft.Icons.STORAGE_ROUNDED,
            width=490,
            content=ft.Column(
                controls=[eng_dd, name_tf, net_group, sqlite_group, test_status],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.OutlinedButton("测试连接", icon=ft.Icons.BOLT, on_click=lambda _: self._page.run_task(_test_conn_async)),
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("保存并连接", icon=ft.Icons.CHECK, on_click=_save_conn),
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
