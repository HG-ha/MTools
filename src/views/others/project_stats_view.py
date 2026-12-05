# -*- coding: utf-8 -*-
"""目录树生成与代码行数统计工具视图模块。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.project_svg_service import ProjectStatsService
from utils.file_utils import get_directory_path


class ProjectStatsView(ft.Container):
    """扫描项目目录生成 ASCII/Markdown 目录树，并按语言统计代码/注释/空行数。"""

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
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self.service = ProjectStatsService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "代码统计",
            "自动过滤 .git / node_modules / .venv，生成项目结构树并统计各语言代码行",
            self._on_back_click,
        )

        self.dir_input = workspace_text_field(
            label="项目目录路径（点击右侧选择文件夹或拖入文件）",
            value="",
            expand=True,
            dense=True,
        )
        self.mode_dropdown = workspace_dropdown(
            label="分析模式",
            value="both",
            width=200,
            dense=True,
            options=[
                ft.dropdown.Option(key="both", text="目录树 + 代码统计"),
                ft.dropdown.Option(key="tree", text="仅生成目录树"),
                ft.dropdown.Option(key="loc", text="仅统计代码行数"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.depth_input = workspace_text_field(label="最大深度", value="4", width=95, dense=True)
        self.ignore_input = workspace_text_field(
            label="额外忽略模式 (逗号分隔)",
            value="*.log,*.tmp",
            width=190,
            dense=True,
        )

        self.tree_output = workspace_text_field(
            label="目录树 (Markdown / ASCII)",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )
        self.stats_output = workspace_text_field(
            label="代码行数与体积报告",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        path_bar = ft.Row(
            controls=[
                self.dir_input,
                ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir),
                ft.FilledButton("开始扫描", icon=ft.Icons.ANALYTICS, on_click=self._on_scan_click),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.depth_input,
                self.ignore_input,
                ft.OutlinedButton("复制目录树", icon=ft.Icons.COPY, on_click=lambda e: self._page.run_task(self._copy_text, self.tree_output.value)),
                ft.OutlinedButton("复制统计", icon=ft.Icons.COPY_ALL, on_click=lambda e: self._page.run_task(self._copy_text, self.stats_output.value)),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                path_bar,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.tree_output, expand=True),
                    workspace_panel(self.stats_output, expand=True),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        self.depth_input.visible = (self.mode_dropdown.value or "both") != "loc"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        paths = [Path(f) for f in files]
        dirs = [p for p in paths if p.is_dir()]
        if dirs:
            self.dir_input.value = str(dirs[0])
        else:
            parents = [str(p.parent) for p in paths]
            self.dir_input.value = os.path.commonpath(parents) if len(parents) > 1 else parents[0]
        self._safe_update()

    async def _on_pick_dir(self, e=None) -> None:
        picked = await get_directory_path(self._page, dialog_title="选择要分析的项目目录")
        if picked:
            self.dir_input.value = picked
            self._safe_update()

    def _on_scan_click(self, e=None) -> None:
        if not (self.dir_input.value or "").strip():
            self._page.show_dialog(ft.SnackBar(ft.Text("请先选择或输入目录路径"), duration=2000))
            return
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._scan_async)
        else:
            self._run_scan_sync()

    async def _scan_async(self) -> None:
        self.tree_output.value = "正在扫描..."
        self._safe_update()
        tree_text, stats_text = await asyncio.to_thread(self._execute_scan)
        self.tree_output.value = tree_text
        self.stats_output.value = stats_text
        self._safe_update()

    def _run_scan_sync(self) -> None:
        tree_text, stats_text = self._execute_scan()
        self.tree_output.value = tree_text
        self.stats_output.value = stats_text
        self._safe_update()

    def _execute_scan(self) -> tuple[str, str]:
        try:
            root = Path((self.dir_input.value or "").strip())
            depth = max(1, min(int((self.depth_input.value or "4").strip()), 12))
            ignores = [p.strip() for p in (self.ignore_input.value or "").split(",") if p.strip()]
            mode = self.mode_dropdown.value or "both"

            tree_str = ""
            if mode in ("both", "tree"):
                tree_res = self.service.generate_tree(root, max_depth=depth, ignore_patterns=ignores)
                tree_str = (
                    f"# 目录: {tree_res['dir_count']} 个，文件: {tree_res['file_count']} 个\n\n"
                    f"{tree_res['markdown']}"
                )

            stats_str = ""
            if mode in ("both", "loc"):
                loc_res = self.service.analyze_code(root, ignore_patterns=ignores)
                t = loc_res["totals"]
                lines = [
                    f"=== 总览 ({loc_res['root']}) ===",
                    f"文件总数: {t['files']}  |  总行数: {t['total_lines']}  |  "
                    f"代码行: {t['code_lines']}  |  注释行: {t['comment_lines']}  |  空行: {t['blank_lines']}",
                    "",
                    "=== 按语言统计 ===",
                ]
                for row in loc_res["languages"]:
                    lines.append(
                        f"- {row['language']:<18} 文件:{row['files']:>4}  "
                        f"代码:{row['code_lines']:>7}  注释:{row['comment_lines']:>6}  空行:{row['blank_lines']:>5}"
                    )
                lines.append("")
                lines.append("=== 最大文件 Top 10 ===")
                for f in loc_res["largest_files"]:
                    lines.append(f"- {f['path']} ({f['lines']} 行, {f['bytes']} B)")
                stats_str = "\n".join(lines)

            return tree_str, stats_str
        except Exception as exc:
            return f"// 扫描失败: {exc}", json.dumps({"error": str(exc)}, ensure_ascii=False)

    async def _copy_text(self, value: Optional[str]) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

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
