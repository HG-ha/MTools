# -*- coding: utf-8 -*-
"""Excel (.xlsx) 多表预览、格式互转、多表合并与按列拆分视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    metric_card,
    pinned_action_bar,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.excel_service import ExcelService
from utils.file_utils import get_directory_path, pick_files, save_file
from utils.tool_handoff import send_to_tool


class ExcelToolView(ft.Container):
    """免装 Office 预览多工作表 .xlsx，支持与 CSV/JSON/SQL/MD 互转及多表合并拆分。"""

    SUPPORTED_EXTENSIONS = {".xlsx", ".xlsm", ".csv", ".tsv", ".json"}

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

        self._active_tab = "preview"
        self._batch_files: list[Path] = []
        self._preview_headers: list[str] = []
        self._preview_rows: list[list[Any]] = []
        self._sheet_count: int = 0

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "Excel 工具",
            "免装 Office 预览多工作表 .xlsx，支持与 CSV/JSON/SQL/MD 互转及多表合并拆分",
            self._on_back_click,
        )

        tab_bar, self._set_tab = segmented_tabs(
            [
                ("preview", "多表预览与导出", ft.Icons.TABLE_VIEW_OUTLINED),
                ("to_xlsx", "生成 Excel (.xlsx)", ft.Icons.POST_ADD),
                ("merge_split", "多表合并与拆分", ft.Icons.CALL_SPLIT),
            ],
            "preview",
            self._on_tab_change,
        )

        # ================= Tab 1: 多表预览与导出 =================
        self.xlsx_path_tf = workspace_text_field(
            label="Excel 文件路径（支持拖入 .xlsx）",
            value="",
            expand=True,
            dense=True,
        )
        self.sheet_dd = workspace_dropdown(
            label="工作表 (Sheet)",
            value="",
            width=155,
            dense=True,
            options=[],
            on_select=lambda _: self._load_sheet(),
        )

        export_menu = ft.PopupMenuButton(
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=12, vertical=7),
                border_radius=8,
                bgcolor=ft.Colors.PRIMARY,
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.DOWNLOAD_OUTLINED, size=16, color=ft.Colors.ON_PRIMARY),
                        ft.Text("导出为", size=13, weight=ft.FontWeight.W_500, color=ft.Colors.ON_PRIMARY),
                        ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=18, color=ft.Colors.ON_PRIMARY),
                    ],
                    spacing=4,
                    tight=True,
                ),
            ),
            items=[
                ft.PopupMenuItem(content=ft.Text("导出为 CSV (.csv)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_preview, "csv")),
                ft.PopupMenuItem(content=ft.Text("导出为 TSV (.tsv)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_preview, "tsv")),
                ft.PopupMenuItem(content=ft.Text("导出为 JSON (.json)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_preview, "json")),
                ft.PopupMenuItem(content=ft.Text("导出为 Markdown 表格 (.md)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_preview, "md")),
                ft.PopupMenuItem(content=ft.Text("导出为 SQL INSERT (.sql)"), height=40, padding=ft.Padding.symmetric(horizontal=16, vertical=8), on_click=lambda _: self._page.run_task(self._export_preview, "sql")),
            ],
        )

        self.preview_badges = ft.Row(spacing=6, wrap=True)
        self.preview_grid_host = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.GRID_ON_OUTLINED,
                    "选择或拖入 .xlsx 文件开始预览",
                    "自动解析全部 Sheet 工作表，支持一键转为 CSV / JSON / Markdown / SQL INSERT",
                )
            ],
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.preview_section = ft.Column(
            controls=[
                ft.Row(
                    [
                        self.xlsx_path_tf,
                        ft.OutlinedButton("选择 Excel", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_preview),
                        self.sheet_dd,
                        export_menu,
                        ft.IconButton(
                            icon=ft.Icons.BAR_CHART,
                            tooltip="将当前工作表发送到「数据图表」统计出图",
                            on_click=self._send_to_chart,
                        ),
                    ],
                    spacing=PADDING_SMALL,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.preview_badges,
                workspace_panel(self.preview_grid_host, expand=True),
            ],
            expand=True,
            spacing=8,
        )

        # ================= Tab 2: 文本转 Excel (.xlsx) =================
        self.src_fmt_dd = workspace_dropdown(
            label="源数据格式",
            value="auto",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option("auto", "自动识别"),
                ft.dropdown.Option("csv", "CSV (逗号分隔)"),
                ft.dropdown.Option("tsv", "TSV (制表符分隔)"),
                ft.dropdown.Option("json", "JSON 对象数组"),
                ft.dropdown.Option("md", "Markdown 表格"),
            ],
        )
        self.target_sheet_tf = workspace_text_field(label="Sheet 名称", value="Sheet1", width=140, dense=True)
        self.tabular_input = workspace_text_field(
            label="粘贴表格文本（CSV / TSV / JSON 数组 / Markdown 表格）",
            value="",
            hint_text="例如:\nname,department,amount\n张三,研发部,1280\n李四,市场部,960",
            multiline=True,
            expand=True,
        )
        self.to_xlsx_section = ft.Column(
            controls=[
                ft.Row(
                    [
                        self.src_fmt_dd,
                        self.target_sheet_tf,
                        ft.OutlinedButton("导入文本文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_tabular),
                        ft.FilledButton("生成并保存 .xlsx", icon=ft.Icons.SAVE_ALT, on_click=self._on_save_xlsx),
                    ],
                    spacing=PADDING_SMALL,
                    run_spacing=PADDING_SMALL,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                workspace_panel(self.tabular_input, expand=True),
            ],
            expand=True,
            spacing=8,
            visible=False,
        )

        # ================= Tab 3: 多表合并与按列拆分 =================
        self.file_list = FileWorkspaceColumn(
            empty_icon=ft.Icons.TABLE_CHART_OUTLINED,
            empty_title="选择需要合并或拆分的表格文件",
            empty_hint="点击此处选择或直接拖入多个 .xlsx / .csv / .json 文件",
            on_empty_click=lambda _: self._page.run_task(self._on_pick_batch),
        )
        left_batch = ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.OutlinedButton("添加文件", icon=ft.Icons.ADD, on_click=self._on_pick_batch),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_batch),
                    ],
                    spacing=6,
                ),
                workspace_panel(self.file_list, expand=True),
            ],
            expand=True,
            spacing=8,
        )

        self.batch_mode_dd = workspace_dropdown(
            label="批处理模式",
            value="append_rows",
            dense=True,
            options=[
                ft.dropdown.Option("append_rows", "纵向追加合并为单张汇总表"),
                ft.dropdown.Option("separate_sheets", "合并为同一 Excel 的多个 Sheet"),
                ft.dropdown.Option("split_col", "按指定列将首个 Excel 拆为多文件"),
            ],
            on_select=lambda _: self._on_batch_mode_change(),
        )
        self.split_col_tf = workspace_text_field(
            label="拆分依据列名（须与首行表头一致）",
            value="",
            dense=True,
            visible=False,
        )
        default_out = str(self.config_service.get_output_dir()) if self.config_service else str(Path.cwd())
        self.out_dir_tf = workspace_text_field(label="输出目录", value=default_out, expand=True, dense=True)
        self.batch_result_panel = StructuredResultPanel(
            "执行报告",
            empty_icon=ft.Icons.ANALYTICS_OUTLINED,
            empty_title="等待执行",
            empty_hint="添加文件后点击右下角「开始执行」",
            expand=True,
        )
        self.batch_status_txt = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.run_batch_btn = ft.FilledButton("开始执行", icon=ft.Icons.PLAY_ARROW, disabled=True, on_click=self._on_run_batch)

        right_batch = workspace_panel(
            ft.Column(
                controls=[
                    self.batch_mode_dd,
                    self.split_col_tf,
                    ft.Row(
                        [
                            self.out_dir_tf,
                            ft.IconButton(icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_out_dir),
                        ],
                        spacing=4,
                    ),
                    self.batch_result_panel,
                ],
                expand=True,
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            width=335,
        )

        self.merge_split_section = ft.Column(
            controls=[
                ResizableSplitRow(
                    left_batch,
                    right_batch,
                    page=self._page,
                    initial_ratio=0.56,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.batch_status_txt, [self.run_batch_btn]),
            ],
            expand=True,
            spacing=8,
            visible=False,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([tab_bar]),
                self.preview_section,
                self.to_xlsx_section,
                self.merge_split_section,
            ],
            expand=True,
            spacing=10,
        )

    # ── Tab 切换与拖放分发 ──

    def _on_tab_change(self, tab: str) -> None:
        self._active_tab = tab
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.preview_section.visible = tab == "preview"
        self.to_xlsx_section.visible = tab == "to_xlsx"
        self.merge_split_section.visible = tab == "merge_split"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        if self._active_tab == "merge_split" or len(valid) > 1:
            if self._active_tab != "merge_split" and len(valid) > 1:
                self._on_tab_change("merge_split")
            existing = {p.resolve() for p in self._batch_files}
            for p in valid:
                if p.resolve() not in existing:
                    self._batch_files.append(p.resolve())
                    existing.add(p.resolve())
            self._refresh_batch_list()
            return

        first = valid[0]
        if first.suffix.lower() in (".xlsx", ".xlsm"):
            self.xlsx_path_tf.value = str(first)
            self._on_tab_change("preview")
            if self._page and hasattr(self._page, "run_task"):
                self._page.run_task(self._open_workbook_async, first)
        else:
            self.tabular_input.value = first.read_text(encoding="utf-8-sig", errors="replace")
            self._on_tab_change("to_xlsx")

    # ── Tab 1: 预览与导出 ──

    async def _on_pick_preview(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择 Excel 文件",
            allowed_extensions=["xlsx", "xlsm"],
            allow_multiple=False,
        )
        if picked:
            raw_p = picked[0]["path"] if isinstance(picked[0], dict) else getattr(picked[0], "path", None)
            if raw_p:
                p = Path(raw_p)
                self.xlsx_path_tf.value = str(p)
                await self._open_workbook_async(p)

    async def _open_workbook_async(self, path: Path) -> None:
        try:
            meta = await asyncio.to_thread(ExcelService.inspect_workbook, path)
            names = meta["sheet_names"]
            self._sheet_count = meta["sheet_count"]
            self.sheet_dd.options = [ft.dropdown.Option(n, n) for n in names]
            self.sheet_dd.value = names[0] if names else ""
            await self._load_sheet_async()
        except Exception as exc:
            self.preview_grid_host.scroll = None
            self.preview_grid_host.controls = [empty_state_box(ft.Icons.ERROR_OUTLINE, "读取 Excel 失败", str(exc))]
            self._safe_update()

    def _load_sheet(self) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._load_sheet_async)

    async def _load_sheet_async(self) -> None:
        raw_p = (self.xlsx_path_tf.value or "").strip()
        if not raw_p:
            return
        try:
            res = await asyncio.to_thread(
                ExcelService.read_sheet,
                Path(raw_p),
                self.sheet_dd.value or None,
                max_rows=300,
            )
            headers = res["headers"]
            rows = res["rows"]
            self._preview_headers = headers
            self._preview_rows = rows

            trunc = f" (预览前 {len(rows)} 行)" if res["total_rows"] > len(rows) else ""
            self.preview_badges.controls = [
                status_pill(f"共 {self._sheet_count} 个工作表", tone="info"),
                status_pill(f"{res['total_rows']} 行 × {res['col_count']} 列{trunc}", tone="ok"),
            ]

            if not headers:
                self.preview_grid_host.scroll = None
                self.preview_grid_host.controls = [empty_state_box(ft.Icons.INBOX_OUTLINED, "当前工作表为空", "可切换上方其他 Sheet 查看")]
            else:
                dt = ft.DataTable(
                    columns=[ft.DataColumn(ft.Text(h, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY)) for h in headers],
                    rows=[
                        ft.DataRow(
                            cells=[
                                ft.DataCell(
                                    ft.Text(
                                        "" if v is None else (str(v)[:48] + "…" if len(str(v)) > 48 else str(v)),
                                        size=12,
                                    )
                                )
                                for v in r
                            ]
                        )
                        for r in rows
                    ],
                    heading_row_height=34,
                    data_row_min_height=30,
                    data_row_max_height=36,
                    column_spacing=18,
                    heading_row_color=ft.Colors.SURFACE_CONTAINER_HIGH,
                )
                self.preview_grid_host.scroll = ft.ScrollMode.AUTO
                self.preview_grid_host.controls = [ft.Row([dt], scroll=ft.ScrollMode.AUTO)]
        except Exception as exc:
            self.preview_grid_host.scroll = None
            self.preview_grid_host.controls = [empty_state_box(ft.Icons.ERROR_OUTLINE, "解析工作表失败", str(exc))]
        self._safe_update()

    async def _export_preview(self, fmt: str) -> None:
        raw_p = (self.xlsx_path_tf.value or "").strip()
        if not raw_p or not Path(raw_p).is_file():
            self._snack("请先选择一个 .xlsx 文件")
            return
        try:
            content = await asyncio.to_thread(
                ExcelService.export_sheet,
                Path(raw_p),
                fmt,
                sheet_name=self.sheet_dd.value or None,
            )
            stem = f"{Path(raw_p).stem}_{self.sheet_dd.value or 'sheet'}"
            out_file = await save_file(self._page, dialog_title="导出工作表", file_name=f"{stem}.{fmt}")
            if out_file:
                Path(out_file).write_text(content, encoding="utf-8-sig" if fmt == "csv" else "utf-8")
                self._snack(f"已导出至 {out_file}")
        except Exception as exc:
            self._snack(f"导出失败: {exc}")

    def _send_to_chart(self, e=None) -> None:
        raw_p = (self.xlsx_path_tf.value or "").strip()
        if not raw_p or not Path(raw_p).is_file():
            self._snack("请先选择并预览一个 .xlsx 文件")
            return
        try:
            csv_txt = ExcelService.export_sheet(Path(raw_p), "csv", sheet_name=self.sheet_dd.value or None, max_rows=5000)
            send_to_tool(self._page, "others.data_chart", text=csv_txt)
        except Exception as exc:
            self._snack(f"发送失败: {exc}")

    # ── Tab 2: 文本转 Excel ──

    async def _on_pick_tabular(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="导入 CSV / TSV / JSON / Markdown 文件",
            allowed_extensions=["csv", "tsv", "json", "md", "txt"],
            allow_multiple=False,
        )
        if picked:
            raw_p = picked[0]["path"] if isinstance(picked[0], dict) else getattr(picked[0], "path", None)
            if raw_p:
                p = Path(raw_p)
                self.tabular_input.value = p.read_text(encoding="utf-8-sig", errors="replace")
                self.target_sheet_tf.value = p.stem[:28] or "Sheet1"
                self._safe_update()

    async def _on_save_xlsx(self, e=None) -> None:
        raw = (self.tabular_input.value or "").strip()
        if not raw:
            self._snack("请先粘贴或导入表格内容")
            return
        out_p = await save_file(self._page, dialog_title="保存为 Excel (.xlsx)", file_name=f"{self.target_sheet_tf.value or 'export'}.xlsx")
        if not out_p:
            return
        try:
            res = await asyncio.to_thread(
                ExcelService.tabular_to_xlsx,
                raw,
                Path(out_p),
                src_format=self.src_fmt_dd.value or "auto",
                sheet_name=self.target_sheet_tf.value or "Sheet1",
            )
            self._snack(f"已生成 Excel：{res['row_count']} 行 × {res['col_count']} 列 → {res['output_path']}")
        except Exception as exc:
            self._snack(f"生成失败: {exc}")

    # ── Tab 3: 多表合并与拆分 ──

    def _on_batch_mode_change(self) -> None:
        self.split_col_tf.visible = (self.batch_mode_dd.value or "append_rows") == "split_col"
        self._safe_update()

    async def _on_pick_batch(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择多个表格文件 (.xlsx / .csv / .json)",
            allowed_extensions=["xlsx", "xlsm", "csv", "tsv", "json"],
            allow_multiple=True,
        )
        if picked:
            existing = {p.resolve() for p in self._batch_files}
            for it in picked:
                raw_p = it["path"] if isinstance(it, dict) else getattr(it, "path", None)
                if not raw_p:
                    continue
                p = Path(raw_p).resolve()
                if p not in existing:
                    self._batch_files.append(p)
                    existing.add(p)
            self._refresh_batch_list()

    def _on_clear_batch(self, e=None) -> None:
        self._batch_files.clear()
        self._refresh_batch_list()

    def _remove_batch_file(self, path: Path) -> None:
        self._batch_files = [p for p in self._batch_files if p != path]
        self._refresh_batch_list()

    def _refresh_batch_list(self) -> None:
        rows = [
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                border_radius=8,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.DESCRIPTION_OUTLINED, size=16, color=ft.Colors.PRIMARY),
                        ft.Text(p.name, size=12, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.IconButton(icon=ft.Icons.CLOSE, icon_size=15, on_click=lambda _, fp=p: self._remove_batch_file(fp)),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            for p in self._batch_files
        ]
        self.file_list.set_items(rows)
        self.batch_status_txt.value = f"已选择 {len(self._batch_files)} 个文件" if self._batch_files else "未选择文件"
        self.run_batch_btn.disabled = len(self._batch_files) == 0
        self._safe_update()

    async def _on_pick_out_dir(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择输出目录")
        if d:
            self.out_dir_tf.value = d
            self._safe_update()

    def _on_run_batch(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_batch_async)

    async def _run_batch_async(self) -> None:
        if not self._batch_files:
            return
        mode = self.batch_mode_dd.value or "append_rows"
        out_dir = Path((self.out_dir_tf.value or "").strip() or ".")
        out_dir.mkdir(parents=True, exist_ok=True)
        self.run_batch_btn.disabled = True
        self.batch_status_txt.value = "正在处理..."
        self._safe_update()

        try:
            if mode == "split_col":
                col = (self.split_col_tf.value or "").strip()
                if not col:
                    raise ValueError("请输入拆分依据的列名")
                res = await asyncio.to_thread(
                    ExcelService.split_xlsx_by_column,
                    self._batch_files[0],
                    col,
                    out_dir / f"{self._batch_files[0].stem}_拆分结果",
                )
                kpis = ft.Row(
                    [
                        metric_card("拆分文件数", str(res["group_count"]), accent_color=ft.Colors.GREEN, min_width=110),
                        metric_card("总行数", str(res["total_rows"]), min_width=100),
                    ],
                    spacing=8,
                    wrap=True,
                )
                rows = [kv_row(f"#{i}", Path(fp).name, label_width=45) for i, fp in enumerate(res["files"][:50], 1)]
                self.batch_result_panel.set_sections([kpis, ft.Column(rows, spacing=0)])
                self.batch_status_txt.value = f"拆分完成：共生成 {res['group_count']} 个 Excel 文件"
            else:
                out_file = out_dir / f"merged_{len(self._batch_files)}files.xlsx"
                res = await asyncio.to_thread(
                    ExcelService.merge_files_to_xlsx,
                    self._batch_files,
                    out_file,
                    mode=mode,
                )
                kpis = ft.Row(
                    [
                        metric_card("合并文件", str(res["file_count"]), accent_color=ft.Colors.PRIMARY, min_width=100),
                        metric_card("总行数", str(res["total_rows"]), min_width=100),
                    ],
                    spacing=8,
                    wrap=True,
                )
                self.batch_result_panel.set_sections([kpis, kv_row("输出文件", res["output_path"], label_width=70)])
                self.batch_status_txt.value = f"合并完成：{out_file.name}"
        except Exception as exc:
            self.batch_result_panel.set_message(f"处理失败: {exc}", tone="error")
            self.batch_status_txt.value = f"失败: {exc}"
        finally:
            self.run_batch_btn.disabled = len(self._batch_files) == 0
            self._safe_update()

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
