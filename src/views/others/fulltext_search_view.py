# -*- coding: utf-8 -*-
"""本地全文检索与批量预览替换（含 PDF / DOCX / 代码）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import tool_header, workspace_panel, workspace_text_field
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_advanced_service import OthersAdvancedService
from utils.file_utils import get_directory_path


class FulltextSearchView(ft.Container):
    """桌面版高速全文检索（代码/文本/PDF/DOCX 混合检索）与 Dry-Run 安全批量替换。"""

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
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "全文检索",
            "高速搜索目录内代码/文本/PDF/DOCX 内容（支持正则与扩展名过滤），并支持 Dry-Run 批量替换",
            self._on_back_click,
        )

        self.dir_input = workspace_text_field(label="搜索根目录", value="", hint_text="选择或拖入要搜索的目录", expand=True, dense=True)
        self.query_input = workspace_text_field(label="搜索关键字 / 正则", value="", width=220, dense=True, on_submit=self._on_search)
        self.replace_input = workspace_text_field(label="替换为（仅文本文件）", value="", width=190, dense=True)
        self.ext_input = workspace_text_field(label="扩展名过滤", hint_text="如 py,md,pdf,docx", value="", width=165, dense=True)
        self.regex_cb = ft.Checkbox(label="正则", value=False)
        self.case_cb = ft.Checkbox(label="区分大小写", value=False)
        self.docs_cb = ft.Checkbox(label="含 PDF/DOCX", value=True)
        self.summary_text = ft.Text("请输入关键字并点击「全文检索」", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.output_field = workspace_text_field(label="检索命中清单 / 替换报告", multiline=True, read_only=True, expand=True)

        row_dir = ft.Row(
            controls=[
                self.dir_input,
                ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir),
                ft.FilledButton("全文检索", icon=ft.Icons.MANAGE_SEARCH, on_click=self._on_search),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        row_opts = ft.Row(
            controls=[
                self.query_input,
                self.replace_input,
                self.ext_input,
                ft.Container(self.regex_cb, width=82),
                ft.Container(self.case_cb, width=116),
                ft.Container(self.docs_cb, width=132),
                ft.OutlinedButton("预览替换 (Dry Run)", icon=ft.Icons.FIND_REPLACE, on_click=lambda e: self._on_replace(True)),
                ft.OutlinedButton("执行批量替换", icon=ft.Icons.DONE_ALL, on_click=lambda e: self._on_replace(False)),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                row_dir,
                row_opts,
                self.summary_text,
                workspace_panel(self.output_field, expand=True),
            ],
            expand=True,
            spacing=8,
        )

    def add_files(self, files: list[Path]) -> None:
        if files:
            p = Path(files[0])
            self.dir_input.value = str(p if p.is_dir() else p.parent)
            self._safe_update()

    async def _on_pick_dir(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择检索目录")
        if d:
            self.dir_input.value = d
            self._safe_update()

    def _on_search(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._search_async)

    async def _search_async(self) -> None:
        raw_dir = (self.dir_input.value or "").strip()
        if not raw_dir:
            self.summary_text.value = "请先选择要搜索的根目录"
            self._safe_update()
            return
        self.summary_text.value = "正在高速扫描..."
        self._safe_update()
        try:
            exts = [x.strip() for x in (self.ext_input.value or "").split(",") if x.strip()]
            res = await asyncio.to_thread(
                OthersAdvancedService.search_files_content,
                Path(raw_dir),
                self.query_input.value or "",
                use_regex=bool(self.regex_cb.value),
                case_sensitive=bool(self.case_cb.value),
                extensions=exts or None,
                include_docs=bool(self.docs_cb.value),
            )
            self.summary_text.value = (
                f"已扫描 {res['files_scanned']} 个文件  |  命中 {res['matched_file_count']} 个文件 / {res['match_count']} 处"
                + (" (已截断前 300 条)" if res["truncated"] else "")
            )
            lines = [f"{m['file']}:{m['location']}  |  {m['snippet']}" for m in res["matches"]]
            self.output_field.value = "\n".join(lines) or "(未找到匹配项)"
        except Exception as exc:
            self.summary_text.value = f"检索失败: {exc}"
            self.output_field.value = f"// 错误: {exc}"
        self._safe_update()

    def _on_replace(self, dry_run: bool) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._replace_async, dry_run)

    async def _replace_async(self, dry_run: bool) -> None:
        raw_dir = (self.dir_input.value or "").strip()
        if not raw_dir:
            self.summary_text.value = "请先选择要搜索替换的根目录"
            self._safe_update()
            return
        try:
            exts = [x.strip() for x in (self.ext_input.value or "").split(",") if x.strip()]
            res = await asyncio.to_thread(
                OthersAdvancedService.replace_in_files,
                Path(raw_dir),
                self.query_input.value or "",
                self.replace_input.value or "",
                use_regex=bool(self.regex_cb.value),
                case_sensitive=bool(self.case_cb.value),
                extensions=exts or None,
                dry_run=dry_run,
            )
            tag = "预览 (未写盘)" if dry_run else "已写入磁盘"
            self.summary_text.value = f"批量替换 [{tag}]：影响 {res['changed_files']} 个文件，共 {res['total_replacements']} 处"
            self.output_field.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.output_field.value = f"// 替换失败: {exc}"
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
