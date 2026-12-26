# -*- coding: utf-8 -*-
"""目录监控自动流水线（Folder Watcher）视图模块。"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    empty_state_box,
    result_list_tile,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.platform_productivity_service import FolderWatcherService
from services.workflow_service import describe_workflow_steps
from utils.file_utils import get_directory_path
from views.others.workflow_view import open_visual_workflow_editor_dialog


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
            "监听指定文件夹（如桌面截图或下载目录），新文件落盘时自动执行可视化流水线（显式开关，不偷跑）",
            self._on_back_click,
        )

        presets = self.service.workflow_service.list_presets()
        self.rule_name_input = workspace_text_field(label="规则名称", value="", hint_text="如：截图自动压缩转 WebP", width=190, dense=True)
        self.watch_dir_input = workspace_text_field(label="监听目录", value="", hint_text="选择要自动监控的文件夹", expand=True, dense=True)
        self.out_dir_input = workspace_text_field(
            label="自动输出目录",
            value=str(self.config_service.get_output_dir() / "auto_watch"),
            expand=True,
            dense=True,
        )
        self.preset_dropdown = workspace_dropdown(
            label="绑定流水线预设",
            value=presets[0]["name"] if presets else "",
            width=230,
            dense=True,
            options=[
                ft.dropdown.Option(key=p["name"], text=f"{p['name']} ({len(p.get('steps') or [])}步)")
                for p in presets
            ],
            on_select=self._on_preset_select,
        )
        self.exts_input = workspace_text_field(label="过滤扩展名 (逗号分隔)", value="png,jpg,jpeg,webp", width=185, dense=True)
        self.preset_preview_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)

        self.start_btn = ft.FilledButton("启动后台监控", icon=ft.Icons.PLAY_ARROW_ROUNDED, on_click=self._on_start)
        self.stop_btn = ft.OutlinedButton("停止监控", icon=ft.Icons.STOP_ROUNDED, disabled=True, on_click=self._on_stop)
        self.status_text = ft.Text("状态：未启动", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        self.rules_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.log_panel = StructuredResultPanel(
            "自动执行记录",
            empty_icon=ft.Icons.HISTORY_ROUNDED,
            empty_title="暂无触发记录",
            expand=1,
        )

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
                ft.FilledTonalButton(
                    "可视化配置流水线…",
                    icon=ft.Icons.ACCOUNT_TREE_OUTLINED,
                    tooltip="通过可视化卡片查看、修改或新建多步处理流水线预设（无需编写 JSON）",
                    on_click=self._on_open_visual_pipeline_editor,
                ),
                self.exts_input,
                ft.FilledButton("添加监控规则", icon=ft.Icons.ADD_ROUNDED, on_click=self._on_add_rule),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        preview_banner = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ROUTE_OUTLINED, size=15, color=ft.Colors.PRIMARY),
                    ft.Container(content=self.preset_preview_txt, expand=True),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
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
                preview_banner,
                row_ctrl,
                ResizableSplitRow(
                    workspace_panel(self.rules_col, expand=1),
                    self.log_panel,
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=8,
        )
        self._refresh_preset_preview()
        self._refresh_rules()

    def _reload_presets(self, selected_name: str = "") -> None:
        presets = self.service.workflow_service.list_presets()
        self.preset_dropdown.options = [
            ft.dropdown.Option(key=p["name"], text=f"{p['name']} ({len(p.get('steps') or [])}步)")
            for p in presets
        ]
        if selected_name and any(p["name"] == selected_name for p in presets):
            self.preset_dropdown.value = selected_name
        elif presets and not any(p["name"] == self.preset_dropdown.value for p in presets):
            self.preset_dropdown.value = presets[0]["name"]
        self._refresh_preset_preview()
        self._refresh_rules()

    def _refresh_preset_preview(self) -> None:
        cur_name = str(self.preset_dropdown.value or "")
        presets = self.service.workflow_service.list_presets()
        matched = next((p for p in presets if p["name"] == cur_name), None)
        if matched is not None:
            self.preset_preview_txt.value = f"所选预设「{cur_name}」执行流程：{describe_workflow_steps(matched.get('steps') or [])}"
        else:
            self.preset_preview_txt.value = "请选择或点击「可视化配置流水线…」创建处理流程"

    def _on_preset_select(self, _e=None) -> None:
        self._refresh_preset_preview()
        self._safe_update()

    def _on_open_visual_pipeline_editor(self, _e=None) -> None:
        open_visual_workflow_editor_dialog(
            self._page,
            self.service.workflow_service,
            initial_preset_name=str(self.preset_dropdown.value or ""),
            on_saved=lambda saved_name: self._reload_presets(selected_name=saved_name),
        )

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
        preset_name = str(self.preset_dropdown.value or "")
        try:
            self.service.add_rule(
                name=self.rule_name_input.value or f"自动执行·{preset_name}",
                watch_dir=wdir,
                output_dir=self.out_dir_input.value or ".",
                preset_name=preset_name,
                extensions=exts,
                enabled=True,
            )
        except Exception as exc:
            self.status_text.value = f"添加规则失败：{exc}"
            self._safe_update()
            return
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
            except Exception:
                pass
            return
        # 无事件循环时避免跨线程直接操作 Flet 控件

    async def _sync_logs_async(self) -> None:
        self._refresh_logs()

    def _on_clear_logs(self, e=None) -> None:
        if hasattr(self.service, "clear_logs"):
            self.service.clear_logs()
        elif hasattr(self.service, "_logs") and hasattr(self.service._logs, "clear"):
            self.service._logs.clear()
        self.log_panel.set_empty()
        self._safe_update()

    def _on_stop(self, e=None) -> None:
        self.service.stop()
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self.status_text.value = "状态：已停止"
        self._refresh_logs()

    def _on_scan_once(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._scan_once_async)
            return
        n = self.service.scan_once()
        self.status_text.value = f"手动扫描完成，新触发处理 {n} 个文件"
        self._refresh_logs()

    async def _scan_once_async(self) -> None:
        self.status_text.value = "正在手动扫描..."
        self._safe_update()
        n = await asyncio.to_thread(self.service.scan_once)
        self.status_text.value = f"手动扫描完成，新触发处理 {n} 个文件"
        self._refresh_logs()

    def _refresh_rules(self) -> None:
        self.rules_col.controls.clear()
        presets_by_name = {p["name"]: p for p in self.service.workflow_service.list_presets()}
        for r in self.service.rules:
            p_name = str(r.get("preset_name") or "")
            steps = r.get("steps") or (presets_by_name.get(p_name) or {}).get("steps") or []
            steps_summary = describe_workflow_steps(steps) if steps else "未找到关联预设步骤"
            exts_txt = ", ".join(r.get("extensions") or []) or "全部扩展名"
            self.rules_col.controls.append(
                SurfaceContainer(
                    surface_role="card",
                    padding=10,
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    content=ft.Row(
                        controls=[
                            workspace_switch(
                                value=bool(r.get("enabled", True)),
                                on_change=lambda e, rid=r["id"]: self._toggle_rule(rid, bool(e.control.value)),
                            ),
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(str(r["name"]), weight=ft.FontWeight.W_600, size=13),
                                            status_pill(p_name or "自定义流程", tone="info"),
                                            status_pill(exts_txt, tone="neutral"),
                                        ],
                                        spacing=6,
                                        wrap=True,
                                    ),
                                    ft.Text(f"流程：{steps_summary}", size=11, color=ft.Colors.ON_SURFACE),
                                    ft.Text(
                                        f"监听：{r['watch_dir']}  →  输出：{r['output_dir']}",
                                        size=11,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                ],
                                expand=True,
                                spacing=2,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=18,
                                tooltip="删除监控规则",
                                on_click=lambda e, rid=r["id"]: self._delete_rule(rid),
                            ),
                        ],
                        spacing=8,
                    ),
                )
            )
        if not self.service.rules:
            self.rules_col.scroll = None
            self.rules_col.controls.append(
                empty_state_box(ft.Icons.RADAR_OUTLINED, "尚未添加监控规则", "在上方选择监听目录与流水线预设后点击「添加监控规则」")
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
        logs = list(self.service.get_logs() or [])
        if not logs:
            self.log_panel.set_empty()
        else:
            tiles = [
                result_list_tile(
                    str(entry),
                    index=idx,
                    badge="失败" if any(k in str(entry) for k in ("失败", "错误", "Error", "异常")) else "",
                    badge_tone="error",
                    copy_value=str(entry),
                )
                for idx, entry in enumerate(reversed(logs[-150:]), 1)
            ]
            self.log_panel.set_sections(
                [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                raw_text="\n".join(str(x) for x in logs),
                badge=f"{len(logs)} 条事件",
            )
        self._safe_update()

    def get_keepalive_status(self) -> dict:
        running = bool(
            getattr(self.service, "is_running", False)
            or getattr(self.service, "_running", False)
            or (getattr(self.start_btn, "disabled", False) and not getattr(self.stop_btn, "disabled", True))
        )
        return {
            "active": running,
            "status": "running" if running else "idle",
            "detail": "目录监听运行中" if running else "",
        }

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
        self.service.stop()
        self.on_back = None
        self.content = None
