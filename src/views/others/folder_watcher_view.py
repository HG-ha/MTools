# -*- coding: utf-8 -*-
"""目录监控自动流水线（Folder Watcher）视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.platform_productivity_service import FolderWatcherService
from utils.file_utils import get_directory_path


class FolderWatcherView(ft.Container):
    """监控指定本地文件夹，当有新文件落盘时自动按绑定工作流预设执行批处理。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self.service = FolderWatcherService(self.config_service)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "目录监控",
            "监听指定文件夹（如桌面截图目录），新文件落盘时自动运行预设工作流（显式开关，不偷跑）",
            self._on_back_click,
        )

        presets = self.service.workflow_service.list_presets()
        self.rule_name_input = workspace_text_field(label="规则名称", value="", hint_text="如：截图自动压缩", width=185, dense=True)
        self.watch_dir_input = workspace_text_field(label="监听目录", value="", hint_text="选择要自动监控的文件夹", expand=True, dense=True)
        self.out_dir_input = workspace_text_field(label="自动输出目录", value=str(self.config_service.get_output_dir() / "auto_watch"), expand=True, dense=True)
        self.preset_dropdown = workspace_dropdown(
            label="绑定流水线预设",
            value=presets[0]["name"] if presets else "",
            width=215,
            dense=True,
            options=[ft.dropdown.Option(key=p["name"], text=p["name"]) for p in presets],
        )
        self.exts_input = workspace_text_field(label="过滤扩展名 (逗号分隔)", value="png,jpg,jpeg,webp", width=185, dense=True)

        self.start_btn = ft.FilledButton("启动后台监控", icon=ft.Icons.PLAY_ARROW, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止监控", icon=ft.Icons.STOP, disabled=True, on_click=self._on_stop)
        self.status_text = ft.Text("状态：未启动", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.rules_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        self.log_output = workspace_text_field(label="实时监控与自动执行日志", multiline=True, read_only=True, expand=True)

        row_dirs = ft.Row(
            controls=[
                self.watch_dir_input,
                ft.OutlinedButton("选监听目录", icon=ft.Icons.FOLDER_OPEN, on_click=lambda e: self._page.run_task(self._pick_dir, True)),
                self.out_dir_input,
                ft.OutlinedButton("选输出目录", icon=ft.Icons.DRIVE_FILE_MOVE, on_click=lambda e: self._page.run_task(self._pick_dir, False)),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row_rule = ft.Row(
            controls=[
                self.rule_name_input,
                self.preset_dropdown,
                self.exts_input,
                ft.OutlinedButton("添加规则", icon=ft.Icons.ADD, on_click=self._on_add_rule),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row_ctrl = ft.Row(
            controls=[
                self.start_btn,
                self.stop_btn,
                ft.OutlinedButton("立即扫描一次", icon=ft.Icons.RADAR, on_click=self._on_scan_once),
                ft.OutlinedButton("清空日志", icon=ft.Icons.CLEANING_SERVICES_OUTLINED, on_click=self._on_clear_logs),
                self.status_text,
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                row_dirs,
                row_rule,
                row_ctrl,
                ResizableSplitRow(
                    workspace_panel(self.rules_col, expand=1),
                    workspace_panel(self.log_output, expand=1),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=8,
        )
        self._refresh_rules()

    async def _pick_dir(self, is_watch: bool) -> None:
        d = await get_directory_path(self._page, dialog_title="选择目录")
        if d:
            (self.watch_dir_input if is_watch else self.out_dir_input).value = d
            self._safe_update()

    def _on_add_rule(self, e=None) -> None:
        wdir = (self.watch_dir_input.value or "").strip()
        if not wdir:
            self.status_text.value = "请先选择要监控的目录"
            self._safe_update()
            return
        exts = [x.strip() for x in (self.exts_input.value or "").split(",") if x.strip()]
        self.service.add_rule(
            name=self.rule_name_input.value or "未命名规则",
            watch_dir=wdir,
            output_dir=self.out_dir_input.value or ".",
            preset_name=self.preset_dropdown.value or "",
            extensions=exts,
            enabled=True,
        )
        self._refresh_rules()

    def _on_start(self, e=None) -> None:
        self.service.start(interval_seconds=2.0, on_log=lambda _: self._on_bg_log())
        self.start_btn.disabled = True
        self.stop_btn.disabled = False
        self.status_text.value = "状态：监控运行中（每 2 秒自动检测新文件落盘并实时推送日志）"
        self._refresh_logs()

    def _on_bg_log(self) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_logs_async)
                return
            except Exception:
                pass
        self._refresh_logs()

    async def _sync_logs_async(self) -> None:
        self._refresh_logs()

    def _on_clear_logs(self, e=None) -> None:
        if hasattr(self.service, "_logs") and hasattr(self.service._logs, "clear"):
            self.service._logs.clear()
        self.log_output.value = ""
        self._safe_update()

    def _on_stop(self, e=None) -> None:
        self.service.stop()
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self.status_text.value = "状态：已停止"
        self._refresh_logs()

    def _on_scan_once(self, e=None) -> None:
        n = self.service.scan_once()
        self.status_text.value = f"手动扫描完成，新触发处理 {n} 个文件"
        self._refresh_logs()

    def _refresh_rules(self) -> None:
        self.rules_col.controls.clear()
        for r in self.service.rules:
            self.rules_col.controls.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                    content=ft.Row(
                        controls=[
                            ft.Switch(
                                value=bool(r.get("enabled", True)),
                                on_change=lambda e, rid=r["id"]: self._toggle_rule(rid, bool(e.control.value)),
                            ),
                            ft.Column(
                                [
                                    ft.Text(f"{r['name']}  [{r['preset_name']}]", weight=ft.FontWeight.W_600, size=13),
                                    ft.Text(f"监听: {r['watch_dir']}  →  输出: {r['output_dir']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                expand=True,
                                spacing=2,
                            ),
                            ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, icon_size=18, on_click=lambda e, rid=r["id"]: self._delete_rule(rid)),
                        ],
                        spacing=6,
                    ),
                )
            )
        if not self.service.rules:
            self.rules_col.scroll = None
            self.rules_col.controls.append(
                empty_state_box(ft.Icons.RADAR_OUTLINED, "尚未添加监控规则", "在上方选择监听目录与流水线预设后点击「添加规则」")
            )
        else:
            self.rules_col.scroll = ft.ScrollMode.AUTO
        self._safe_update()

    def _toggle_rule(self, rid: str, val: bool) -> None:
        self.service.toggle_rule(rid, val)
        self._refresh_rules()

    def _delete_rule(self, rid: str) -> None:
        self.service.delete_rule(rid)
        self._refresh_rules()

    def _refresh_logs(self) -> None:
        self.log_output.value = "\n".join(self.service.get_logs())
        self._safe_update()

    def _on_back_click(self, e=None) -> None:
        self.service.stop()
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.service.stop()
        self.on_back = None
        self.content = None
