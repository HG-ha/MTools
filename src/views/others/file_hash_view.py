# -*- coding: utf-8 -*-
"""文件哈希批量校验与重复文件扫描视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.file_tools_service import FileToolsService
from utils import format_file_size, logger
from utils.file_utils import get_directory_path, pick_files


class FileHashView(ft.Container):
    """文件哈希校验与重复文件扫描视图类。"""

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
        self.selected_paths: list[Path] = []
        self.duplicate_groups: list[dict] = []
        self.selected_for_delete: set[str] = set()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("文件哈希", "计算 MD5/SHA-1/SHA-256/SHA-512 校验和，并支持大目录重复文件清理", self._on_back_click)

        self.path_summary = ft.Text("尚未选择文件或目录", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.expected_hash_input = workspace_text_field(
            label="预期校验和比对（可选，自动匹配 MD5/SHA1/SHA256/SHA512）",
            dense=True,
            on_change=lambda e: self._update_compare_badge(),
        )
        self.compare_badge = ft.Text("", size=12)
        self.hash_result_panel = StructuredResultPanel(
            "哈希计算结果",
            empty_icon=ft.Icons.TAG,
            empty_title="选择或拖入文件计算哈希",
            empty_hint="自动生成 MD5 / SHA-1 / SHA-256 / SHA-512，支持粘贴预期校验和自动比对",
            expand=True,
        )
        self._last_hash_records: list[dict] = []

        hash_tab = ft.Column(
            controls=[
                ft.Row([
                    ft.Button("选择文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_files),
                    ft.FilledButton("计算哈希", icon=ft.Icons.TAG, on_click=self._on_compute_hashes),
                    ft.OutlinedButton("复制全部", icon=ft.Icons.COPY, on_click=self._on_copy_hash),
                ], spacing=PADDING_SMALL),
                self.expected_hash_input,
                self.compare_badge,
                self.hash_result_panel,
            ],
            expand=True,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.dup_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.FIND_IN_PAGE_OUTLINED,
                    "选择文件夹扫描完全重复文件",
                    "按文件大小 + SHA-256 精确识别重复副本，勾选后一键释放空间",
                    on_click=self._on_pick_folder,
                )
            ],
            spacing=8,
            expand=True,
        )
        self.dup_summary = ft.Text("选择文件夹开始扫描完全重复的文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.delete_dup_btn = ft.OutlinedButton(
            "删除选中重复文件",
            icon=ft.Icons.DELETE_OUTLINE,
            on_click=self._on_delete_duplicates,
            disabled=True,
        )

        dup_tab = ft.Column(
            controls=[
                ft.Row([
                    ft.Button("选择文件夹", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_folder),
                    ft.FilledButton("扫描重复文件", icon=ft.Icons.FIND_IN_PAGE, on_click=self._on_scan_dups),
                    self.delete_dup_btn,
                    ft.Container(expand=True),
                    self.dup_summary,
                ], spacing=PADDING_SMALL),
                ft.Container(
                    content=self.dup_list_col,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=PADDING_SMALL,
                ),
            ],
            expand=True,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        tabs = ft.Tabs(
            selected_index=0,
            length=2,
            expand=True,
            content=ft.Column(
                expand=True,
                controls=[
                    ft.TabBar(tabs=[ft.Tab(label="哈希计算与比对"), ft.Tab(label="重复文件扫描")]),
                    ft.TabBarView(expand=True, controls=[hash_tab, dup_tab]),
                ],
            ),
        )

        self.content = ft.Column(
            controls=[
                header,
                self.path_summary,
                workspace_panel(tabs, expand=True),
            ],
            expand=True,
            spacing=8,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).exists()]
        if not valid:
            return
        self.selected_paths = valid
        self.path_summary.value = f"已选 {len(valid)} 个项目（首个: {valid[0].name}）"
        self._safe_update()

    async def _on_pick_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择要计算哈希的文件", allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])
            await self._on_compute_hashes()

    async def _on_pick_folder(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择要查重的文件夹")
        if directory:
            self.add_files([Path(directory)])

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)

    async def _on_compute_hashes(self, e=None) -> None:
        file_targets = [p for p in self.selected_paths if p.is_file()]
        if not file_targets:
            self.hash_result_panel.set_message("请先选择或拖入要计算哈希的文件", tone="info")
            self._safe_update()
            return
        try:
            records = []
            for p in file_targets:
                records.append(await asyncio.to_thread(self.file_service.compute_file_hashes, p))
            self._last_hash_records = records
            raw_json = json.dumps(records, ensure_ascii=False, indent=2)
            sections: list[ft.Control] = []
            for rec in records:
                hdr = ft.Row(
                    [
                        ft.Text(rec.get("name", ""), weight=ft.FontWeight.W_600, size=13, expand=True),
                        status_pill(format_file_size(rec.get("size_bytes", 0)), tone="neutral"),
                    ],
                    spacing=8,
                )
                rows = [
                    kv_row(algo.upper(), val, label_width=85, on_copy=lambda _, v=val: self._page.run_task(self._copy_text, v))
                    for algo, val in (rec.get("hashes") or {}).items()
                ]
                sections.append(
                    ft.Container(
                        content=ft.Column([hdr, *rows], spacing=2),
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=10,
                    )
                )
            self.hash_result_panel.set_sections(sections, raw_text=raw_json)
            self._update_compare_badge()
        except Exception as exc:
            self.hash_result_panel.set_message(f"计算失败: {exc}", tone="error")
        self._safe_update()

    def _update_compare_badge(self) -> None:
        expected = (self.expected_hash_input.value or "").strip().lower()
        if not expected or not self._last_hash_records:
            self.compare_badge.value = ""
            return
        matched = []
        for rec in self._last_hash_records:
            for algo, val in rec.get("hashes", {}).items():
                if val.lower() == expected:
                    matched.append(f"{rec['name']} ({algo.upper()})")
        if matched:
            self.compare_badge.value = f"校验一致: {', '.join(matched)}"
            self.compare_badge.color = ft.Colors.GREEN
        else:
            self.compare_badge.value = "校验不一致：未匹配到给定哈希值"
            self.compare_badge.color = ft.Colors.ERROR
        self._safe_update()

    async def _on_copy_hash(self, e=None) -> None:
        if self.hash_result_panel.raw_text:
            await ft.Clipboard().set(self.hash_result_panel.raw_text)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)

    async def _on_scan_dups(self, e=None) -> None:
        if not self.selected_paths:
            self._show_snackbar("请先选择文件夹或文件", ft.Colors.ERROR)
            return
        try:
            res = await asyncio.to_thread(self.file_service.find_duplicate_files, self.selected_paths)
            self.duplicate_groups = res["groups"]
            self.selected_for_delete.clear()
            for g in self.duplicate_groups:
                for p in g["files"][1:]:
                    self.selected_for_delete.add(p)

            cards: list[ft.Control] = []
            for idx, g in enumerate(self.duplicate_groups, start=1):
                cbs = []
                for pos, fp in enumerate(g["files"]):
                    cbs.append(
                        ft.Checkbox(
                            label=f"{fp}" + ("  [保留]" if pos == 0 else ""),
                            value=fp in self.selected_for_delete,
                            on_change=lambda e, p_key=fp: self._toggle_dup(p_key, e.control.value),
                        )
                    )
                cards.append(
                    ft.Container(
                        content=ft.Column([
                            ft.Text(f"组 #{idx} · {g['count']} 份 · 单份 {format_file_size(g['size_bytes'])}", weight=ft.FontWeight.W_600),
                            *cbs,
                        ], spacing=4),
                        padding=8,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                    )
                )
            if cards:
                self.dup_list_col.scroll = ft.ScrollMode.AUTO
                self.dup_list_col.controls = cards
            else:
                self.dup_list_col.scroll = None
                self.dup_list_col.controls = [
                    empty_state_box(ft.Icons.CHECK_CIRCLE_OUTLINE, "未发现完全重复文件", f"共扫描 {res['scanned_files']} 个文件，无冗余副本")
                ]
            self.dup_summary.value = (
                f"扫描 {res['scanned_files']} 文件，发现 {res['duplicate_groups']} 组重复，"
                f"可释放 {format_file_size(res['wasted_bytes'])}"
            )
            self.delete_dup_btn.disabled = not self.selected_for_delete
        except Exception as exc:
            logger.error(f"重复文件扫描失败: {exc}")
            self._show_snackbar(f"扫描失败: {exc}", ft.Colors.ERROR)
        self._safe_update()

    def _toggle_dup(self, p_key: str, checked: bool) -> None:
        if checked:
            self.selected_for_delete.add(p_key)
        else:
            self.selected_for_delete.discard(p_key)
        self.delete_dup_btn.disabled = not self.selected_for_delete
        self._safe_update()

    async def _on_delete_duplicates(self, e=None) -> None:
        if not self.selected_for_delete:
            return
        count = len(self.selected_for_delete)

        async def _confirm(_):
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg)
            await self._execute_delete_duplicates()

        dlg = ft.AlertDialog(
            title=ft.Text("确认删除重复文件"),
            content=ft.Text(f"确定删除选中的 {count} 个重复文件吗？此操作不可撤销。"),
            actions=[
                ft.TextButton("取消", on_click=lambda _: __import__("utils.lifecycle", fromlist=["close_dialog"]).close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", on_click=_confirm),
            ],
        )
        self._page.show_dialog(dlg)

    async def _execute_delete_duplicates(self) -> int:
        deleted = 0
        for fp in list(self.selected_for_delete):
            try:
                Path(fp).unlink(missing_ok=True)
                deleted += 1
            except Exception as exc:
                logger.warning(f"删除失败 {fp}: {exc}")
        self.selected_for_delete.clear()
        self._show_snackbar(f"已删除 {deleted} 个重复文件", ft.Colors.GREEN)
        await self._on_scan_dups()
        return deleted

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
        self.selected_paths.clear()
        self.duplicate_groups.clear()
        self.selected_for_delete.clear()
        self.on_back = None
        self.content = None
