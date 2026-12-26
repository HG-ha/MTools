# -*- coding: utf-8 -*-
"""目录对比与单向增量同步视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService
from utils.file_utils import get_directory_path


class DirSyncView(ft.Container):
    """对比两个本地目录的新增/修改/多余文件，支持 Dry-Run 预览与一键增量同步。"""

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
        header = tool_header("目录同步", "按大小/时间或 SHA-256 精确对比双目录差异，支持干跑预览与安全单向增量同步", self._on_back_click)
        self.src_input = workspace_text_field(label="源目录 (Source)", expand=True, dense=True)
        self.dst_input = workspace_text_field(label="目标目录 (Target)", expand=True, dense=True)
        self.hash_cb = ft.Checkbox(label="SHA-256 内容比对", value=False)
        self.del_cb = ft.Checkbox(label="同步时删除目标多余文件", value=False)
        self.result_panel = StructuredResultPanel(
            "目录差异与同步报告",
            empty_icon=ft.Icons.SYNC_ALT,
            empty_title="选择源目录和目标目录",
            empty_hint="建议先点击「预览差异 (Dry Run)」核对新增/更新/多余文件清单，再执行同步",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.src_input,
                    ft.OutlinedButton("选源目录", icon=ft.Icons.FOLDER_OPEN, on_click=lambda e: self._page.run_task(self._pick, True)),
                    self.dst_input,
                    ft.OutlinedButton("选目标目录", icon=ft.Icons.DRIVE_FILE_MOVE, on_click=lambda e: self._page.run_task(self._pick, False)),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    ft.Container(self.hash_cb, width=165),
                    ft.Container(self.del_cb, width=210),
                    ft.OutlinedButton("预览差异 (Dry Run)", icon=ft.Icons.COMPARE, on_click=lambda e: self._run(True)),
                    ft.FilledButton("执行增量同步", icon=ft.Icons.SYNC, on_click=lambda e: self._run(False)),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def add_files(self, files: list[Path]) -> None:
        dirs = [Path(f) if Path(f).is_dir() else Path(f).parent for f in files]
        if len(dirs) >= 2:
            self.src_input.value = str(dirs[0])
            self.dst_input.value = str(dirs[1])
        elif dirs:
            if not (self.src_input.value or "").strip():
                self.src_input.value = str(dirs[0])
            else:
                self.dst_input.value = str(dirs[0])
        self._safe_update()

    async def _pick(self, is_src: bool) -> None:
        d = await get_directory_path(self._page, dialog_title="选择目录")
        if d:
            (self.src_input if is_src else self.dst_input).value = d
            self._safe_update()

    def _run(self, dry_run: bool) -> None:
        if not dry_run and bool(self.del_cb.value) and self._page and hasattr(self._page, "show_dialog"):
            from utils.lifecycle import close_dialog

            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text("确认执行同步并删除多余文件"),
                content=ft.Text("已勾选「同步时删除目标多余文件」，目标目录中源目录不存在的文件将被永久删除且不可恢复。是否继续？"),
                actions=[
                    ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                    ft.FilledButton(
                        "确认同步",
                        on_click=lambda _: (close_dialog(self._page, dlg), self._page.run_task(self._run_async, False)),
                    ),
                ],
            )
            self._page.show_dialog(dlg)
            return
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async, dry_run)

    async def _run_async(self, dry_run: bool) -> None:
        raw_src = (self.src_input.value or "").strip()
        raw_dst = (self.dst_input.value or "").strip()
        if not raw_src or not raw_dst:
            self.result_panel.set_message("请先选择源目录和目标目录", tone="info")
            self._safe_update()
            return
        src = Path(raw_src)
        dst = Path(raw_dst)
        if not src.is_dir():
            self.result_panel.set_message(f"源目录不存在: {src}", tone="error")
            self._safe_update()
            return
        self.result_panel.set_message("正在扫描对比目录...", tone="info")
        self._safe_update()
        try:
            res = await asyncio.to_thread(
                OthersProService.sync_directories,
                src,
                dst,
                dry_run=dry_run,
                delete_extra=bool(self.del_cb.value),
                use_hash=bool(self.hash_cb.value),
            )
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            diff = res.get("diff") or {}
            added = diff.get("only_in_src") or res.get("added") or []
            updated = diff.get("modified") or res.get("updated") or []
            extra = diff.get("only_in_dst") or res.get("extra") or []
            unchanged = diff.get("same_count", res.get("unchanged_count", 0))
            kpis = ft.Row(
                [
                    metric_card("新增文件", str(len(added)), accent_color=ft.Colors.GREEN, min_width=115),
                    metric_card("需更新", str(len(updated)), accent_color=ft.Colors.PRIMARY, min_width=115),
                    metric_card("相同跳过", str(unchanged), min_width=115),
                    metric_card("目标多余", str(len(extra)), accent_color=ft.Colors.AMBER, min_width=115),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            rows: list[ft.Control] = []
            if isinstance(added, list):
                for p in added[:60]:
                    rows.append(kv_row("新增", str(p), label_width=70))
            if isinstance(updated, list):
                for p in updated[:60]:
                    rows.append(kv_row("更新", str(p), label_width=70))
            if isinstance(extra, list):
                for p in extra[:60]:
                    rows.append(kv_row("多余", str(p), label_width=70))
            if not rows:
                rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections(
                [ft.Row([status_pill("干跑预览 (未写入磁盘)" if dry_run else "同步执行完成", tone="info" if dry_run else "ok")]), kpis, ft.Column(rows, spacing=0)],
                raw_text=raw_json,
            )
        except Exception as exc:
            self.result_panel.set_message(f"执行失败: {exc}", tone="error")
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
