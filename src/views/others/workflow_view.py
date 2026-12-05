# -*- coding: utf-8 -*-
"""工具流水线 (Workflow 批处理预设) 视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.workflow_service import WorkflowService
from utils import format_file_size, logger
from utils.file_utils import get_directory_path, pick_files


class WorkflowView(ft.Container):
    """可视化工具流水线批处理视图类。"""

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

        self.workflow_service = WorkflowService(config_service)
        self.selected_files: list[Path] = []
        self.steps: list[dict] = []
        self.is_running: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "workflow"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("工具流水线", "串联多个 MTools 工具保存为批处理预设，一键执行多步工作流", self._on_back_click)

        presets = self.workflow_service.list_presets()
        self.preset_dropdown = workspace_dropdown(
            label="选择工作流预设",
            value=presets[0]["name"] if presets else "",
            options=[ft.dropdown.Option(key=p["name"], text=p["name"]) for p in presets],
            dense=True,
            expand=True,
            on_select=self._on_preset_change,
        )
        self.preset_desc_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择流水线输入文件",
            empty_hint="点击此处选择或直接拖入要批处理的文件",
            empty_icon=ft.Icons.ACCOUNT_TREE_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择输入文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row([
                    ft.Button("选择输入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                    ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                ], spacing=PADDING_SMALL),
                ft.Container(
                    content=self.file_list_view,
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

        self.steps_json_field = workspace_text_field(
            label="步骤定义 JSON（tool_id + params）",
            multiline=True,
            min_lines=5,
            max_lines=7,
        )
        self.new_preset_name = workspace_text_field(label="另存预设名称", hint_text="如：我的压缩水印流", dense=True)
        self.output_dir_input = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            expand=True,
            dense=True,
        )
        self.log_field = workspace_text_field(
            label="执行日志",
            multiline=True,
            min_lines=3,
            max_lines=4,
            read_only=True,
        )
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.run_btn = ft.FilledButton(
            "运行流水线",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_run_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row([
                        self.preset_dropdown,
                        ft.OutlinedButton("保存预设", icon=ft.Icons.SAVE, on_click=self._on_save_preset),
                    ], spacing=6),
                    self.preset_desc_text,
                    self.new_preset_name,
                    self.steps_json_field,
                    ft.Row([
                        self.output_dir_input,
                        ft.IconButton(icon=ft.Icons.FOLDER_OPEN, on_click=self._on_browse_dir),
                    ], spacing=4),
                    self.log_field,
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=370,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.58,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.file_count_text, [self.run_btn], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )
        self._load_selected_preset()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _load_selected_preset(self) -> None:
        name = self.preset_dropdown.value
        for p in self.workflow_service.list_presets():
            if p["name"] == name:
                self.steps = list(p["steps"])
                self.preset_desc_text.value = p.get("description", "")
                self.steps_json_field.value = json.dumps(self.steps, ensure_ascii=False, indent=2)
                break

    def _on_preset_change(self, e) -> None:
        self._load_selected_preset()
        self._safe_update()

    def _on_save_preset(self, e=None) -> None:
        try:
            steps = json.loads(self.steps_json_field.value or "[]")
            name = (self.new_preset_name.value or "").strip() or (self.preset_dropdown.value or "自定义流水线")
            self.workflow_service.save_preset(name, "用户自定义流水线", steps)
            presets = self.workflow_service.list_presets()
            self.preset_dropdown.options = [ft.dropdown.Option(key=p["name"], text=p["name"]) for p in presets]
            self.preset_dropdown.value = name
            self._show_snackbar(f"已保存预设: {name}", ft.Colors.GREEN)
        except Exception as exc:
            self._show_snackbar(f"保存失败: {exc}", ft.Colors.ERROR)
        self._safe_update()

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
        self._refresh_file_list()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择流水线输入文件", allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row([
                        ft.Icon(ft.Icons.INSERT_DRIVE_FILE, size=18, color=ft.Colors.PRIMARY),
                        ft.Column([
                            ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                            ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ], spacing=1, expand=True),
                        ft.IconButton(
                            icon=ft.Icons.CLOSE, icon_size=16,
                            on_click=lambda e, i=idx: (self.selected_files.pop(i), self._refresh_file_list(), self._safe_update()),
                        ),
                    ], spacing=6),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个文件" if self.selected_files else "未选择输入文件"
        self.run_btn.disabled = (not self.selected_files) or self.is_running

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_run_click(self, e=None) -> None:
        if self.is_running or not self.selected_files:
            return
        self.is_running = True
        self.run_btn.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0
        self._safe_update()
        try:
            steps = json.loads(self.steps_json_field.value or "[]")
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))

            def on_prog(pct: float, msg: str):
                self.progress_bar.value = pct
                self.log_field.value = msg
                self._safe_update()

            res = await asyncio.to_thread(
                self.workflow_service.run_workflow,
                steps,
                self.selected_files,
                output_dir=out_dir,
                progress_callback=on_prog,
            )
            self.progress_bar.value = 1.0
            self.log_field.value = json.dumps(res, ensure_ascii=False, indent=2)
            self._show_snackbar("流水线执行完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"流水线执行失败: {exc}")
            self.log_field.value = f"执行失败: {exc}"
            self._show_snackbar(f"执行失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_running = False
            self.run_btn.disabled = not self.selected_files
            self._safe_update()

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
        self.steps.clear()
        self.on_back = None
        self.content = None
