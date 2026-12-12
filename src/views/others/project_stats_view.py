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
    StructuredResultPanel,
    metric_card,
    progress_bar_row,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.project_svg_service import ProjectStatsService
from utils import format_file_size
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
        self.stats_panel = StructuredResultPanel(
            "代码行数与语言分布",
            empty_icon=ft.Icons.ANALYTICS_OUTLINED,
            empty_title="选择项目目录并点击「开始扫描」",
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
                ft.OutlinedButton("复制统计", icon=ft.Icons.COPY_ALL, on_click=lambda e: self._page.run_task(self._copy_text, self.stats_panel.raw_text)),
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
                    self.stats_panel,
                    page=self._page,
                    initial_ratio=0.44,
                ),
            ],
            expand=True,
            spacing=8,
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
        self.stats_panel.set_message("正在统计代码行数...", tone="info")
        self._safe_update()
        tree_text, loc_res, err = await asyncio.to_thread(self._execute_scan)
        self._apply_scan_result(tree_text, loc_res, err)

    def _run_scan_sync(self) -> None:
        tree_text, loc_res, err = self._execute_scan()
        self._apply_scan_result(tree_text, loc_res, err)

    def _apply_scan_result(self, tree_text: str, loc_res: Optional[dict], err: str) -> None:
        self.tree_output.value = tree_text
        if err:
            self.stats_panel.set_message(f"扫描失败: {err}", tone="error")
        elif loc_res is None:
            self.stats_panel.set_empty()
        else:
            t = loc_res["totals"]
            root_path = Path(loc_res["root"])
            kpis = ft.Row(
                [
                    metric_card("文件数", f"{t['files']:,}", accent_color=ft.Colors.PRIMARY, min_width=95),
                    metric_card("代码行", f"{t['code_lines']:,}", min_width=105),
                    metric_card("注释行", f"{t['comment_lines']:,}", min_width=95),
                    metric_card("总行数", f"{t['total_lines']:,}", min_width=105),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            total_code = max(1, int(t["code_lines"]))
            lang_bars = [
                progress_bar_row(
                    f"{row['language']} ({row['files']} 文件)",
                    f"{row['code_lines']:,} 行 ({row['code_lines'] * 100 / total_code:.1f}%)",
                    row["code_lines"] / total_code,
                    subtitle=f"注释 {row['comment_lines']:,} · 空行 {row['blank_lines']:,}",
                )
                for row in loc_res["languages"]
            ]
            top_files = [
                result_list_tile(
                    str(f["path"]),
                    index=idx,
                    meta=f"{f['lines']:,} 行 · {format_file_size(int(f['bytes']))}",
                    copy_value=str(f["path"]),
                    reveal_path=(root_path / f["path"]) if (root_path / f["path"]).exists() else None,
                )
                for idx, f in enumerate(loc_res["largest_files"], 1)
            ]
            sections: list[ft.Control] = [kpis]
            if lang_bars:
                sections.append(ft.Text("按语言分布", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT))
                sections.append(ft.Column(lang_bars, spacing=2, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
            if top_files:
                sections.append(ft.Text("最大文件 Top 10", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT))
                sections.append(ft.Column(top_files, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
            self.stats_panel.set_sections(
                sections,
                raw_text=json.dumps(loc_res, ensure_ascii=False, indent=2),
                badge=f"{len(loc_res['languages'])} 种语言",
            )
        self._safe_update()

    def _execute_scan(self) -> tuple[str, Optional[dict], str]:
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

            loc_res = None
            if mode in ("both", "loc"):
                loc_res = self.service.analyze_code(root, ignore_patterns=ignores)

            return tree_str, loc_res, ""
        except Exception as exc:
            return f"// 扫描失败: {exc}", None, str(exc)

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
