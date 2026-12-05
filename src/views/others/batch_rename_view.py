# -*- coding: utf-8 -*-
"""批量文件重命名视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.file_tools_service import FileToolsService
from utils import logger
from utils.file_utils import pick_files


class BatchRenameView(ft.Container):
    """批量文件重命名视图类（支持正则替换、编号、日期/EXIF 命名、冲突检测与撤销）。"""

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
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.file_service = FileToolsService()
        self.selected_files: list[Path] = []
        self.preview_plan: list[dict] = []
        self.last_history: list[tuple[Path, Path]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("批量重命名", "支持正则替换、递增编号、修改时间 / EXIF 拍摄时间与一键撤销", self._on_back_click)

        self.preview_column = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
                    "选择或拖入需要批量重命名的文件",
                    "右侧调整规则后，此处实时预览改名前后对照与冲突检查",
                    on_click=self._on_select_files,
                )
            ],
            spacing=4,
            expand=True,
        )
        self.count_text = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.preview_column,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=PADDING_SMALL,
                ),
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.find_input = workspace_text_field(label="查找文本 / 正则", dense=True, on_change=lambda e: self._refresh_preview())
        self.replace_input = workspace_text_field(label="替换为", dense=True, on_change=lambda e: self._refresh_preview())
        self.regex_cb = ft.Checkbox(label="使用正则表达式", value=False, on_change=lambda e: self._refresh_preview())
        self.prefix_input = workspace_text_field(label="添加前缀", dense=True, on_change=lambda e: self._refresh_preview())
        self.suffix_input = workspace_text_field(label="添加后缀", dense=True, on_change=lambda e: self._refresh_preview())
        self.case_dropdown = workspace_dropdown(
            label="大小写转换",
            value="keep",
            dense=True,
            options=[
                ft.dropdown.Option(key="keep", text="保持不变"),
                ft.dropdown.Option(key="lower", text="全部小写"),
                ft.dropdown.Option(key="upper", text="全部大写"),
                ft.dropdown.Option(key="title", text="首字母大写"),
            ],
            on_select=lambda e: self._refresh_preview(),
        )
        self.date_dropdown = workspace_dropdown(
            label="前置日期时间",
            value="none",
            dense=True,
            options=[
                ft.dropdown.Option(key="none", text="不添加"),
                ft.dropdown.Option(key="mtime", text="文件修改时间"),
                ft.dropdown.Option(key="exif", text="照片 EXIF 拍摄时间（无则回退修改时间）"),
            ],
            on_select=lambda e: self._refresh_preview(),
        )
        self.numbering_cb = ft.Checkbox(label="追加递增序号", value=False, on_change=lambda e: self._refresh_preview())
        self.start_input = workspace_text_field(label="起始号", value="1", width=90, dense=True, on_change=lambda e: self._refresh_preview())
        self.pad_input = workspace_text_field(label="补零位数", value="3", width=90, dense=True, on_change=lambda e: self._refresh_preview())

        self.apply_btn = ft.FilledButton(
            "执行重命名",
            icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
            on_click=self._on_execute,
            disabled=True,
        )
        self.undo_btn = ft.OutlinedButton(
            "撤销上次重命名",
            icon=ft.Icons.UNDO,
            on_click=self._on_undo,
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
                    self.case_dropdown,
                    self.date_dropdown,
                    self.numbering_cb,
                    ft.Row([self.start_input, self.pad_input], spacing=8),
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=330,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.62,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.count_text, [self.undo_btn, self.apply_btn]),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_preview()

    async def _on_select_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要重命名的文件", allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self.preview_plan.clear()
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
        )

        rows: list[ft.Control] = []
        has_conflict = False
        has_change = False
        for item in self.preview_plan:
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
            status_label = err or ("冲突" if conflict else ("将修改" if changed else "不变"))
            rows.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Text(src.name, size=12, expand=1, no_wrap=True),
                            ft.Icon(ft.Icons.ARROW_FORWARD, size=14, color=status_color),
                            ft.Text(dst.name, size=12, expand=1, no_wrap=True, color=status_color),
                            ft.Text(status_label, size=11, color=status_color),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=6,
                )
            )
        if rows:
            self.preview_column.scroll = ft.ScrollMode.AUTO
            self.preview_column.controls = rows
        else:
            self.preview_column.scroll = None
            self.preview_column.controls = [
                empty_state_box(
                    ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
                    "选择或拖入需要批量重命名的文件",
                    "右侧调整规则后，此处实时预览改名前后对照与冲突检查",
                    on_click=self._on_select_files,
                )
            ]
        self.count_text.value = f"共 {len(self.selected_files)} 个文件" if self.selected_files else "未选择文件"
        self.apply_btn.disabled = (not has_change) or has_conflict
        self._safe_update()

    def _on_execute(self, e=None) -> None:
        try:
            res = self.file_service.execute_batch_rename(self.preview_plan)
            self.last_history = res["renamed"]
            self.selected_files = [dst for _, dst in self.last_history] + [
                item["src"] for item in self.preview_plan if not item["changed"]
            ]
            self.undo_btn.disabled = not self.last_history
            self._refresh_preview()
            self._show_snackbar(f"已重命名 {res['count']} 个文件", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"批量重命名失败: {exc}")
            self._show_snackbar(f"重命名失败: {exc}", ft.Colors.ERROR)

    def _on_undo(self, e=None) -> None:
        if not self.last_history:
            return
        try:
            res = self.file_service.undo_batch_rename(self.last_history)
            self.selected_files = [orig for orig, _ in self.last_history]
            self.last_history = []
            self.undo_btn.disabled = True
            self._refresh_preview()
            self._show_snackbar(f"已撤销恢复 {res['restored']} 个文件", ft.Colors.GREEN)
        except Exception as exc:
            self._show_snackbar(f"撤销失败: {exc}", ft.Colors.ERROR)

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
        self.on_back = None
        self.content = None
