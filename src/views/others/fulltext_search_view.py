# -*- coding: utf-8 -*-
"""本地全文检索与批量预览替换（含 PDF / DOCX / 代码）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    metric_card,
    result_list_tile,
    tool_header,
    workspace_text_field,
)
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
        self.summary_text = ft.Text("输入关键字并点击「全文检索」", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.result_panel = StructuredResultPanel(
            "检索命中清单",
            empty_icon=ft.Icons.MANAGE_SEARCH_ROUNDED,
            empty_title="选择目录并输入关键字开始检索",
            expand=True,
        )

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
                self.result_panel,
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
                + (" (前 300 条)" if res["truncated"] else "")
            )
            matches = res.get("matches") or []
            root_path = Path(raw_dir).expanduser().resolve()
            if not matches:
                self.result_panel.set_message("未找到匹配内容", tone="info")
            else:
                tiles: list[ft.Control] = []
                lines: list[str] = []
                for idx, m in enumerate(matches, 1):
                    f_rel = str(m.get("file", ""))
                    loc = str(m.get("location", ""))
                    snip = str(m.get("snippet", ""))
                    full_p = root_path / f_rel
                    line_txt = f"{f_rel}:{loc}  |  {snip}"
                    lines.append(line_txt)
                    tiles.append(
                        result_list_tile(
                            snip or "(空行)",
                            index=idx,
                            subtitle=f"{f_rel} · {loc}",
                            copy_value=snip or line_txt,
                            reveal_path=full_p if full_p.exists() else None,
                        )
                    )
                self.result_panel.set_sections(
                    [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                    raw_text="\n".join(lines),
                    badge=f"命中 {res['match_count']} 处",
                )
        except Exception as exc:
            self.summary_text.value = f"检索失败: {exc}"
            self.result_panel.set_message(f"检索失败: {exc}", tone="error")
        self._safe_update()

    def _on_replace(self, dry_run: bool) -> None:
        if not dry_run and self._page and hasattr(self._page, "show_dialog"):
            from utils.lifecycle import close_dialog

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text("确认执行批量替换"),
                content=ft.Text("该操作将直接改写磁盘上匹配的文件内容，建议先点击「预览替换 (Dry Run)」核对变更。确定继续写入吗？"),
                actions=[
                    ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                    ft.FilledButton(
                        "确认替换",
                        on_click=lambda _: (close_dialog(self._page, dlg), self._page.run_task(self._replace_async, False)),
                    ),
                ],
            )
            self._page.show_dialog(dlg)
            return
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
            kpis = ft.Row(
                [
                    metric_card("扫描文件", str(res.get("files_scanned", "-")), min_width=105),
                    metric_card("影响文件", str(res.get("changed_files", 0)), accent_color=ft.Colors.PRIMARY, min_width=105),
                    metric_card("替换总处数", str(res.get("total_replacements", 0)), min_width=110),
                ],
                spacing=8,
                wrap=True,
            )
            details = res.get("details") or res.get("files") or []
            root_path = Path(raw_dir).expanduser().resolve()
            tiles = []
            for idx, item in enumerate(details[:200], 1):
                if isinstance(item, dict):
                    f_rel = str(item.get("file") or item.get("path") or "")
                    cnt = item.get("replacements", item.get("count", ""))
                    fp = root_path / f_rel
                    tiles.append(
                        result_list_tile(
                            f_rel,
                            index=idx,
                            badge=f"{cnt} 处" if cnt != "" else tag,
                            badge_tone="info" if dry_run else "ok",
                            copy_value=f_rel,
                            reveal_path=fp if fp.exists() else None,
                        )
                    )
                else:
                    tiles.append(result_list_tile(str(item), index=idx, copy_value=str(item)))
            sections: list[ft.Control] = [kpis]
            if tiles:
                sections.append(ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
            self.result_panel.set_sections(
                sections,
                raw_text=json.dumps(res, ensure_ascii=False, indent=2),
                badge=tag,
                badge_tone="info" if dry_run else "ok",
            )
        except Exception as exc:
            self.result_panel.set_message(f"替换失败: {exc}", tone="error")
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
