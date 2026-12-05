# -*- coding: utf-8 -*-
"""压缩包工具箱（免解压预览 / 打包 / 解压 / ZIP 中文乱码修复）视图模块。"""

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
    workspace_dropdown,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService
from utils.file_utils import get_directory_path, pick_files


class ArchiveToolView(ft.Container):
    """ZIP / TAR 压缩包免解压预览、按通配符解压、打包及 Windows GBK 乱码 ZIP 一键修复。"""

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
        header = tool_header("压缩包工具", "免解压预览 ZIP/TAR 列表、通配符过滤解压、批量打包与 ZIP 中文文件名乱码修复", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="list",
            width=195,
            dense=True,
            options=[
                ft.dropdown.Option(key="list", text="免解压预览目录"),
                ft.dropdown.Option(key="extract", text="解压（自动修乱码）"),
                ft.dropdown.Option(key="fix_zip", text="重写修复乱码 ZIP"),
                ft.dropdown.Option(key="pack_zip", text="打包为 ZIP"),
                ft.dropdown.Option(key="pack_tgz", text="打包为 TAR.GZ"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.path_input = workspace_text_field(label="压缩包路径或待打包文件/目录（多路径逗号分隔）", expand=True, dense=True)
        self.pattern_input = workspace_text_field(label="解压过滤通配符 (如 *.pdf)", value="", width=190, dense=True, visible=False)
        self.enc_dropdown = workspace_dropdown(
            label="乱码源编码",
            value="gbk",
            width=125,
            dense=True,
            options=[ft.dropdown.Option(key=e, text=e.upper()) for e in ("gbk", "gb18030", "big5", "shift_jis")],
        )
        self.result_panel = StructuredResultPanel(
            "压缩包内容与处理结果",
            empty_icon=ft.Icons.FOLDER_ZIP_OUTLINED,
            empty_title="选择压缩包或待打包文件",
            empty_hint="支持免解压预览目录、按通配符解压、打包 ZIP/TAR.GZ 与修复 Windows GBK 中文乱码",
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([
                    self.path_input,
                    ft.OutlinedButton("选文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_files),
                    ft.OutlinedButton("选目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir),
                ], spacing=PADDING_SMALL, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([
                    self.mode_dropdown,
                    self.pattern_input,
                    self.enc_dropdown,
                    ft.FilledButton("执行", icon=ft.Icons.FOLDER_ZIP, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "list"
        self.pattern_input.visible = mode == "extract"
        self.enc_dropdown.visible = mode in ("list", "extract", "fix_zip")
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        self.path_input.value = ",".join(str(Path(f)) for f in files)
        if len(files) == 1 and Path(files[0]).suffix.lower() in (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz"):
            self.mode_dropdown.value = "list"
        self._safe_update()

    async def _on_pick_files(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择压缩包或待打包文件", allow_multiple=True)
        if picked:
            self.add_files([Path(p.path) for p in picked])

    async def _on_pick_dir(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择目录")
        if d:
            self.path_input.value = d
            self.mode_dropdown.value = "pack_zip"
            self._safe_update()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        mode = self.mode_dropdown.value or "list"
        raw = (self.path_input.value or "").strip()
        paths = [Path(p.strip()) for p in raw.split(",") if p.strip()]
        out_root = Path(self.config_service.get_output_dir()) if self.config_service else Path.cwd()
        enc = self.enc_dropdown.value or "gbk"
        try:
            if not paths:
                raise ValueError("请先选择文件或目录")
            if mode == "list":
                res = await asyncio.to_thread(OthersProService.list_archive, paths[0], enc)
            elif mode == "extract":
                res = await asyncio.to_thread(
                    OthersProService.extract_archive, paths[0], out_root / f"{paths[0].stem}_extracted", self.pattern_input.value or "", True, enc
                )
            elif mode == "fix_zip":
                res = await asyncio.to_thread(
                    OthersProService.fix_zip_encoding, paths[0], out_root / f"{paths[0].stem}_utf8.zip", enc
                )
            elif mode == "pack_tgz":
                res = await asyncio.to_thread(OthersProService.pack_archive, paths, out_root / f"{paths[0].stem}.tar.gz", "tar.gz")
            else:
                res = await asyncio.to_thread(OthersProService.pack_archive, paths, out_root / f"{paths[0].stem}.zip", "zip")
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            entries = res.get("entries") or res.get("files")
            if mode == "list" and isinstance(entries, list):
                total_bytes = res.get("total_uncompressed_bytes") or res.get("total_size") or 0
                kpis = ft.Row(
                    [
                        metric_card("条目数", str(res.get("entry_count", res.get("count", len(entries)))), accent_color=ft.Colors.PRIMARY, min_width=110),
                        metric_card("归档格式", str(res.get("kind") or res.get("format") or "-").upper(), min_width=110),
                        metric_card("原始总大小", f"{round(total_bytes / 1024, 1)} KB" if total_bytes >= 1024 else f"{total_bytes} B", min_width=130),
                        *([metric_card("疑似乱码", str(res.get("garbled_count", 0)), accent_color=ft.Colors.AMBER, min_width=110)] if res.get("garbled_count") else []),
                    ],
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                )
                rows = []
                for it in entries[:200]:
                    if isinstance(it, dict):
                        sz = it.get("size", 0)
                        rows.append(kv_row(f"{sz} B", str(it.get("name", "")), label_width=95))
                    else:
                        rows.append(kv_row("文件", str(it), label_width=65))
                self.result_panel.set_sections([kpis, ft.Column(rows, spacing=0)], raw_text=raw_json)
            else:
                rows = [kv_row(str(k), str(v)) for k, v in res.items()]
                self.result_panel.set_sections([ft.Row([status_pill("执行完成", tone="ok")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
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
