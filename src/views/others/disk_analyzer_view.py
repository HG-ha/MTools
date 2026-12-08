# -*- coding: utf-8 -*-
"""磁盘空间占用分析器视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    metric_card,
    progress_bar_row,
    tool_header,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService
from utils.file_utils import get_directory_path


class DiskAnalyzerView(ft.Container):
    """快速扫描目录体积分布，列出最大子目录、扩展名占比、Top 大文件与空目录。"""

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("磁盘分析", "统计任意目录体积排行、按扩展名汇总空间占比并定位大文件与空目录", self._on_back_click)
        self.dir_input = workspace_text_field(label="待扫描目录路径", value="", hint_text="选择或拖入待分析目录", expand=True, dense=True)
        self.top_input = workspace_text_field(label="显示 Top N", value="20", width=110, dense=True)
        self.result_panel = StructuredResultPanel(
            "空间占用分析报告",
            empty_icon=ft.Icons.PIE_CHART_OUTLINE,
            empty_title="选择目录点击「开始分析」",
            empty_hint="可视化展示子目录体积占比条、扩展名分布、Top 大文件与空目录",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.dir_input,
                    self.top_input,
                    ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick),
                    ft.FilledButton("开始分析", icon=ft.Icons.PIE_CHART, on_click=self._on_scan),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def add_files(self, files: list[Path]) -> None:
        if files:
            p = Path(files[0])
            self.dir_input.value = str(p if p.is_dir() else p.parent)
            self._safe_update()

    async def _on_pick(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择待分析目录")
        if d:
            self.dir_input.value = d
            self._safe_update()

    def _on_scan(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._scan_async)

    async def _scan_async(self) -> None:
        raw_dir = (self.dir_input.value or "").strip()
        if not raw_dir:
            self.result_panel.set_message("请先选择或输入要扫描的目录路径", tone="info")
            self._safe_update()
            return
        target = Path(raw_dir)
        if not target.is_dir():
            self.result_panel.set_message(f"目录不存在: {target}", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在扫描磁盘空间，请稍候...", tone="info")
        self._safe_update()
        try:
            res = await asyncio.to_thread(
                OthersProService.analyze_disk_usage,
                target,
                int((self.top_input.value or "20").strip() or "20"),
            )
            total_mb = max(0.001, float(res.get("total_mb") or 0.001))
            kpis = ft.Row(
                [
                    metric_card("总占用空间", f"{res['total_mb']} MB", accent_color=ft.Colors.PRIMARY, min_width=145),
                    metric_card("文件总数", str(res["total_files"]), min_width=115),
                    metric_card("目录总数", str(res["total_dirs"]), min_width=115),
                    metric_card("空目录数", str(len(res["empty_dirs"])), min_width=115),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            sections: list[ft.Control] = [kpis]
            if res["top_subdirs"]:
                sections.append(ft.Text("一级子目录体积排行", size=13, weight=ft.FontWeight.W_600))
                sections.append(
                    ft.Column(
                        [progress_bar_row(d["name"], f"{d['mb']:.2f} MB", d["mb"] / total_mb) for d in res["top_subdirs"][:15]],
                        spacing=2,
                    )
                )
            if res["by_extension"]:
                sections.append(ft.Text("扩展名空间分布", size=13, weight=ft.FontWeight.W_600))
                sections.append(
                    ft.Column(
                        [
                            progress_bar_row(f"{ex['ext']} ({ex['count']} 个)", f"{ex['mb']:.2f} MB", ex["mb"] / total_mb, color=ft.Colors.CYAN)
                            for ex in res["by_extension"][:12]
                        ],
                        spacing=2,
                    )
                )
            if res["largest_files"]:
                sections.append(ft.Text("最大文件 Top", size=13, weight=ft.FontWeight.W_600))
                sections.append(
                    ft.Column(
                        [kv_row(f"{f['mb']:.2f} MB", f["path"], label_width=105) for f in res["largest_files"][:15]],
                        spacing=0,
                    )
                )
            self.result_panel.set_sections(sections, raw_text=str(res["root"]), subtitle=str(res["root"]))
        except PermissionError as exc:
            if sys.platform == "darwin":
                self.result_panel.set_message(
                    f"无权限访问该目录（{exc}）。如需扫描 macOS 受保护目录，请在「设置 -> 通用 -> macOS 系统权限」中开启「完全磁盘访问 / 文件与文件夹」。",
                    tone="error",
                )
            else:
                self.result_panel.set_message(f"无权限访问该目录: {exc}", tone="error")
        except Exception as exc:
            self.result_panel.set_message(f"分析失败: {exc}", tone="error")
        self._safe_update()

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
