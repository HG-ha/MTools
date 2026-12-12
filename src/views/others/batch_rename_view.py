# -*- coding: utf-8 -*-
"""批量重命名视图模块（支持文件与文件夹单位、保留/修改后缀名、按目录独立编号与导出 Excel 对应关系表）。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    pinned_action_bar,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.file_tools_service import FileToolsService
from utils import logger
from utils.file_utils import get_directory_path, pick_files, reveal_in_file_manager, save_file


class BatchRenameView(ft.Container):
    """批量文件与文件夹重命名视图类（支持后缀名保护/修改、按文件夹导入/重命名、冲突检测、撤销及导出 Excel 对应表）。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        self.file_service = FileToolsService()
        self.selected_files: list[Path] = []
        self.preview_plan: list[dict[str, Any]] = []
        self.last_history: list[tuple[Path, Path]] = []
        self.last_executed_records: list[dict[str, Any]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("批量重命名", "", self._on_back_click)

        self.unit_dropdown = workspace_dropdown(
            label="重命名单位",
            value="files",
            width=185,
            dense=True,
            options=[
                ft.dropdown.Option(key="files", text="以文件为单位"),
                ft.dropdown.Option(key="folders", text="以文件夹为单位"),
            ],
            on_select=lambda e: self._on_unit_change(),
        )
        self.recursive_sw = workspace_switch(label="含子目录", value=False)

        self.pick_files_btn = ft.OutlinedButton("选择文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files)
        self.pick_folder_files_btn = ft.OutlinedButton("导入文件夹内文件", icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED, on_click=self._on_import_folder_files)
        self.pick_subfolders_btn = ft.OutlinedButton("导入目录下子文件夹", icon=ft.Icons.ACCOUNT_TREE_OUTLINED, visible=False, on_click=self._on_import_subfolders)
        self.pick_single_folder_btn = ft.OutlinedButton("添加单个文件夹", icon=ft.Icons.FOLDER_OPEN, visible=False, on_click=self._on_add_single_folder)

        self.preview_column = ft.Column(
            controls=[self._build_empty_box()],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.count_text = ft.Text("未添加项目", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.unit_dropdown,
                        self.pick_files_btn,
                        self.pick_folder_files_btn,
                        self.recursive_sw,
                        self.pick_subfolders_btn,
                        self.pick_single_folder_btn,
                        ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                    ],
                    spacing=PADDING_SMALL,
                    run_spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                workspace_panel(self.preview_column, expand=True),
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.find_input = workspace_text_field(label="查找文本 / 正则", dense=True, on_change=lambda e: self._on_rule_change())
        self.replace_input = workspace_text_field(label="替换为", dense=True, on_change=lambda e: self._on_rule_change())
        self.regex_cb = ft.Checkbox(label="使用正则表达式", value=False, on_change=lambda e: self._on_rule_change())
        self.prefix_input = workspace_text_field(label="添加前缀", dense=True, on_change=lambda e: self._on_rule_change())
        self.suffix_input = workspace_text_field(label="添加后缀", dense=True, on_change=lambda e: self._on_rule_change())

        self.ext_mode_dropdown = workspace_dropdown(
            label="后缀名设置",
            value="keep",
            dense=True,
            options=[
                ft.dropdown.Option(key="keep", text="保留原后缀名"),
                ft.dropdown.Option(key="lower_ext", text="保留后缀并转小写 (.jpg)"),
                ft.dropdown.Option(key="upper_ext", text="保留后缀并转大写 (.JPG)"),
                ft.dropdown.Option(key="custom", text="统一修改后缀名"),
                ft.dropdown.Option(key="include", text="后缀名一并参与查找替换"),
            ],
            on_select=lambda e: self._on_ext_mode_change(),
        )
        self.custom_ext_input = workspace_text_field(
            label="新后缀名",
            hint_text="如 .jpg（留空则移除后缀）",
            value="",
            dense=True,
            visible=False,
            on_change=lambda e: self._on_rule_change(),
        )

        self.case_dropdown = workspace_dropdown(
            label="名称大小写",
            value="keep",
            dense=True,
            options=[
                ft.dropdown.Option(key="keep", text="保持不变"),
                ft.dropdown.Option(key="lower", text="全部小写"),
                ft.dropdown.Option(key="upper", text="全部大写"),
                ft.dropdown.Option(key="title", text="首字母大写"),
            ],
            on_select=lambda e: self._on_rule_change(),
        )
        self.date_dropdown = workspace_dropdown(
            label="前置日期时间",
            value="none",
            dense=True,
            options=[
                ft.dropdown.Option(key="none", text="不添加"),
                ft.dropdown.Option(key="mtime", text="修改时间"),
                ft.dropdown.Option(key="exif", text="照片 EXIF 拍摄时间"),
            ],
            on_select=lambda e: self._on_rule_change(),
        )
        self.numbering_cb = ft.Checkbox(label="追加递增序号", value=False, on_change=lambda e: self._on_rule_change())
        self.per_folder_num_cb = ft.Checkbox(label="按所属文件夹独立重新编号", value=False, on_change=lambda e: self._on_rule_change())
        self.start_input = workspace_text_field(label="起始号", value="1", width=95, dense=True, on_change=lambda e: self._on_rule_change())
        self.pad_input = workspace_text_field(label="补零位数", value="3", width=98, dense=True, on_change=lambda e: self._on_rule_change())

        self.export_excel_btn = ft.OutlinedButton(
            "导出 Excel 对应表",
            icon=ft.Icons.TABLE_VIEW_OUTLINED,
            on_click=self._on_export_excel,
            disabled=True,
        )
        self.undo_btn = ft.OutlinedButton(
            "撤销上次重命名",
            icon=ft.Icons.UNDO,
            on_click=self._on_undo,
            disabled=True,
        )
        self.apply_btn = ft.FilledButton(
            "执行重命名",
            icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
            on_click=self._on_execute,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.find_input,
                    self.replace_input,
                    self.regex_cb,
                    self.prefix_input,
                    self.suffix_input,
                    self.ext_mode_dropdown,
                    self.custom_ext_input,
                    self.case_dropdown,
                    self.date_dropdown,
                    self.numbering_cb,
                    self.per_folder_num_cb,
                    ft.Row([self.start_input, self.pad_input], spacing=8),
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=340,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.63,
                    min_ratio=0.36,
                    max_ratio=0.78,
                ),
                pinned_action_bar(self.count_text, [self.export_excel_btn, self.undo_btn, self.apply_btn]),
            ],
            expand=True,
            spacing=10,
        )

    def _is_folder_mode(self) -> bool:
        return (self.unit_dropdown.value or "files") == "folders"

    def _build_empty_box(self) -> ft.Control:
        if self._is_folder_mode():
            return empty_state_box(
                ft.Icons.FOLDER_COPY_OUTLINED,
                "选择或拖入需要批量重命名的文件夹",
                "支持导入父目录下的全部子文件夹或直接拖入多个文件夹",
                on_click=self._on_import_subfolders,
            )
        return empty_state_box(
            ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
            "选择或拖入需要批量重命名的文件",
            "也可点击上方「导入文件夹内文件」按目录批量载入",
            on_click=self._on_select_files,
        )

    def _on_unit_change(self) -> None:
        is_folders = self._is_folder_mode()
        self.pick_files_btn.visible = not is_folders
        self.pick_folder_files_btn.visible = not is_folders
        self.recursive_sw.visible = not is_folders
        self.pick_subfolders_btn.visible = is_folders
        self.pick_single_folder_btn.visible = is_folders
        self.ext_mode_dropdown.visible = not is_folders
        self.custom_ext_input.visible = (not is_folders) and (self.ext_mode_dropdown.value == "custom")
        self.selected_files.clear()
        self.preview_plan.clear()
        self.last_executed_records.clear()
        self._refresh_preview()

    def _on_ext_mode_change(self) -> None:
        self.custom_ext_input.visible = (not self._is_folder_mode()) and (self.ext_mode_dropdown.value == "custom")
        self._on_rule_change()

    def _on_rule_change(self) -> None:
        self.last_executed_records.clear()
        self._refresh_preview()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _append_unique_paths(self, items: list[Path]) -> None:
        if not items:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in items:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self.last_executed_records.clear()
        self._refresh_preview()

    def add_files(self, files: list[Path]) -> None:
        raw_paths = [Path(f) for f in files]
        if self._is_folder_mode():
            dirs = [p for p in raw_paths if p.is_dir()]
            if dirs:
                self._append_unique_paths(dirs)
            return

        collected: list[Path] = []
        recursive = bool(self.recursive_sw.value)
        for p in raw_paths:
            if p.is_file():
                collected.append(p)
            elif p.is_dir():
                it = p.rglob("*") if recursive else p.iterdir()
                collected.extend(sorted(c for c in it if c.is_file() and not c.name.startswith(".")))
        self._append_unique_paths(collected)

    async def _on_select_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要重命名的文件", allow_multiple=True)
        if picked:
            self.add_files([Path(f["path"] if isinstance(f, dict) else f.path) for f in picked if (f.get("path") if isinstance(f, dict) else getattr(f, "path", None))])

    async def _on_import_folder_files(self, e=None) -> None:
        chosen = await get_directory_path(self._page, dialog_title="选择文件夹以批量导入其中的文件")
        if chosen:
            folder = Path(chosen)
            recursive = bool(self.recursive_sw.value)
            it = folder.rglob("*") if recursive else folder.iterdir()
            files = sorted(c for c in it if c.is_file() and not c.name.startswith("."))
            if not files:
                self._show_snackbar("所选文件夹内没有找到文件", ft.Colors.AMBER)
                return
            self._append_unique_paths(files)

    async def _on_import_subfolders(self, e=None) -> None:
        chosen = await get_directory_path(self._page, dialog_title="选择父目录以加载其下全部子文件夹")
        if chosen:
            parent = Path(chosen)
            subdirs = sorted(c for c in parent.iterdir() if c.is_dir() and not c.name.startswith("."))
            if not subdirs:
                self._show_snackbar("该目录下没有子文件夹，可点击「添加单个文件夹」添加目录本身", ft.Colors.AMBER)
                return
            self._append_unique_paths(subdirs)

    async def _on_add_single_folder(self, e=None) -> None:
        chosen = await get_directory_path(self._page, dialog_title="选择要重命名的文件夹")
        if chosen:
            p = Path(chosen)
            if p.is_dir():
                self._append_unique_paths([p])

    def _remove_item(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self.last_executed_records.clear()
            self._refresh_preview()

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self.preview_plan.clear()
        self.last_executed_records.clear()
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        try:
            start_idx = int((self.start_input.value or "1").strip() or "1")
        except ValueError:
            start_idx = 1
        try:
            pad_w = int((self.pad_input.value or "3").strip() or "3")
        except ValueError:
            pad_w = 3

        is_folders = self._is_folder_mode()
        self.preview_plan = self.file_service.preview_batch_rename(
            self.selected_files,
            find_text=self.find_input.value or "",
            replace_text=self.replace_input.value or "",
            use_regex=bool(self.regex_cb.value),
            prefix=self.prefix_input.value or "",
            suffix=self.suffix_input.value or "",
            case_mode=self.case_dropdown.value or "keep",
            numbering=bool(self.numbering_cb.value),
            start_index=start_idx,
            pad_width=pad_w,
            date_mode=self.date_dropdown.value or "none",
            ext_mode="keep" if is_folders else (self.ext_mode_dropdown.value or "keep"),
            custom_ext=self.custom_ext_input.value or "",
            per_folder_numbering=bool(self.per_folder_num_cb.value),
            treat_as_folders=is_folders,
        )

        rows: list[ft.Control] = []
        has_conflict = False
        has_change = False
        for i, item in enumerate(self.preview_plan):
            src: Path = item["src"]
            dst: Path = item["dst"]
            conflict = item["conflict"]
            err = item["error"]
            changed = item["changed"]
            if conflict or err:
                has_conflict = True
            if changed:
                has_change = True

            status_color = ft.Colors.ERROR if (conflict or err) else (ft.Colors.PRIMARY if changed else ft.Colors.ON_SURFACE_VARIANT)
            tone = "error" if (conflict or err) else ("info" if changed else "neutral")
            status_label = err or ("冲突" if conflict else ("待修改" if changed else "不变"))
            lead_icon = ft.Icons.FOLDER_OUTLINED if item.get("is_dir") else ft.Icons.INSERT_DRIVE_FILE_OUTLINED
            rows.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    content=ft.Row(
                        controls=[
                            ft.Icon(lead_icon, size=15, color=ft.Colors.AMBER if item.get("is_dir") else ft.Colors.ON_SURFACE_VARIANT),
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(src.name, size=12, expand=1, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                            ft.Icon(ft.Icons.ARROW_FORWARD, size=13, color=status_color),
                                            ft.Text(dst.name, size=12, expand=1, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, color=status_color, weight=ft.FontWeight.W_500 if changed else None),
                                        ],
                                        spacing=6,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(str(src.parent), size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                ],
                                spacing=1,
                                tight=True,
                                expand=True,
                            ),
                            status_pill(status_label, tone=tone),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE_ROUNDED,
                                icon_size=14,
                                width=24,
                                height=24,
                                padding=0,
                                tooltip="移除此项",
                                on_click=lambda _, idx=i: self._remove_item(idx),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=7,
                )
            )
        if rows:
            self.preview_column.scroll = ft.ScrollMode.AUTO
            self.preview_column.controls = rows
        else:
            self.preview_column.scroll = None
            self.preview_column.controls = [self._build_empty_box()]

        unit_label = "个文件夹" if is_folders else "个文件"
        if self.last_executed_records:
            renamed_n = sum(1 for r in self.last_executed_records if r.get("status") == "已重命名")
            self.count_text.value = f"已完成重命名 {renamed_n} {unit_label}（可点击右侧「导出 Excel 对应表」保存对照记录）"
        else:
            self.count_text.value = f"共 {len(self.selected_files)} {unit_label}" if self.selected_files else f"未选择{unit_label[1:]}"
        self.apply_btn.disabled = (not has_change) or has_conflict
        self.export_excel_btn.disabled = not (self.last_executed_records or self.preview_plan)
        self._safe_update()

    def _on_execute(self, e=None) -> None:
        try:
            res = self.file_service.execute_batch_rename(self.preview_plan)
            self.last_history = res["renamed"]
            executed_records = res.get("records") or []
            renamed_lookup = {str(orig): dst for orig, dst in self.last_history}
            self.selected_files = [renamed_lookup.get(str(p), p) for p in self.selected_files]
            self.undo_btn.disabled = not self.last_history
            self._refresh_preview()
            self.last_executed_records = executed_records
            self.export_excel_btn.disabled = not (self.last_executed_records or self.preview_plan)
            unit_label = "个文件夹" if self._is_folder_mode() else "个文件"
            self.count_text.value = f"已重命名 {res['count']} {unit_label}（可点击「导出 Excel 对应表」保存原名↔新名记录）"
            self._safe_update()
            self._show_snackbar(f"已重命名 {res['count']} {unit_label}", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"批量重命名失败: {exc}")
            self._show_snackbar(f"重命名失败: {exc}", ft.Colors.ERROR)

    def _on_undo(self, e=None) -> None:
        if not self.last_history:
            return
        try:
            res = self.file_service.undo_batch_rename(self.last_history)
            undo_lookup = {str(cur): orig for orig, cur in self.last_history}
            self.selected_files = [undo_lookup.get(str(p), p) for p in self.selected_files]
            self.last_history = []
            self.last_executed_records.clear()
            self.undo_btn.disabled = True
            self._refresh_preview()
            unit_label = "个文件夹" if self._is_folder_mode() else "个文件"
            self._show_snackbar(f"已撤销恢复 {res['restored']} {unit_label}", ft.Colors.GREEN)
        except Exception as exc:
            self._show_snackbar(f"撤销失败: {exc}", ft.Colors.ERROR)

    async def _on_export_excel(self, e=None) -> None:
        records = self.last_executed_records if self.last_executed_records else self.preview_plan
        if not records:
            self._show_snackbar("当前没有可导出的重命名对应关系", ft.Colors.AMBER)
            return
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"批量重命名对应表_{ts}.xlsx"
        init_dir = str(self.config_service.get_output_dir()) if self.config_service else None
        save_path = await save_file(
            self._page,
            dialog_title="导出重命名对应关系 Excel",
            file_name=default_name,
            initial_directory=init_dir,
            allowed_extensions=["xlsx"],
        )
        if not save_path:
            return
        try:
            out = await asyncio.to_thread(
                self.file_service.export_rename_mapping_to_excel,
                records,
                Path(save_path),
            )
            reveal_in_file_manager(out["output_path"])
            self._show_snackbar(f"已导出 {out['row_count']} 条对应关系至 {Path(out['output_path']).name}", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"导出重命名 Excel 失败: {exc}")
            self._show_snackbar(f"导出失败: {exc}", ft.Colors.ERROR)

    def _show_snackbar(self, message: str, color: str = None) -> None:
        self._page.show_dialog(
            ft.SnackBar(content=ft.Text(message, color=ft.Colors.WHITE if color else None), bgcolor=color, duration=2500)
        )

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.preview_plan.clear()
        self.last_history.clear()
        self.last_executed_records.clear()
        self.on_back = None
        self.content = None
