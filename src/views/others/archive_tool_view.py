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
    metric_card,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService
from utils import format_file_size
from utils.file_utils import get_directory_path, get_unique_path, pick_files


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
        header = tool_header("压缩包工具", "", self._on_back_click)
        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="list",
            width=195,
            dense=True,
            options=[
                ft.dropdown.Option(key="list", text="免解压预览目录"),
                ft.dropdown.Option(key="extract", text="解压文件"),
                ft.dropdown.Option(key="fix_zip", text="修复乱码 ZIP"),
                ft.dropdown.Option(key="pack_zip", text="打包为 ZIP"),
                ft.dropdown.Option(key="pack_7z", text="打包为 7Z"),
                ft.dropdown.Option(key="pack_tgz", text="打包为 TAR.GZ"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.path_input = workspace_text_field(label="文件路径", hint_text="压缩包路径，或待打包文件/目录（多路径用逗号分隔）", expand=True, dense=True)
        self.pattern_input = workspace_text_field(label="过滤规则", hint_text="可选，如 *.pdf", value="", width=165, dense=True, visible=False)
        self.password_input = workspace_text_field(
            label="解压密码",
            hint_text="无密码留空",
            password=True,
            can_reveal_password=True,
            width=165,
            dense=True,
            visible=False,
        )
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.output_bar.visible = False
        self.result_panel = StructuredResultPanel(
            "压缩包内容",
            empty_icon=ft.Icons.FOLDER_ZIP_OUTLINED,
            empty_title="选择压缩包或待打包文件",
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
                    self.password_input,
                    ft.FilledButton("执行", icon=ft.Icons.FOLDER_ZIP, on_click=self._on_run),
                ], spacing=PADDING_SMALL, run_spacing=PADDING_SMALL, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                self.output_bar,
                self.result_panel,
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        mode = self.mode_dropdown.value or "list"
        self.pattern_input.visible = mode == "extract"
        self.password_input.visible = mode in ("list", "extract")
        self.output_bar.visible = mode != "list"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        self._selected_paths = [Path(f) for f in files]
        if len(self._selected_paths) == 1:
            self.path_input.value = str(self._selected_paths[0])
        else:
            self.path_input.value = " | ".join(str(p) for p in self._selected_paths)
        if len(self._selected_paths) == 1 and self._selected_paths[0].suffix.lower() in (".zip", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"):
            self.mode_dropdown.value = "list"
            self._on_mode_change()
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
            self._on_mode_change()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        mode = self.mode_dropdown.value or "list"
        raw = (self.path_input.value or "").strip()
        stored = getattr(self, "_selected_paths", None)
        if stored and (
            (len(stored) == 1 and raw == str(stored[0]))
            or (len(stored) > 1 and raw == " | ".join(str(p) for p in stored))
        ):
            paths = list(stored)
        elif " | " in raw:
            paths = [Path(p.strip()) for p in raw.split(" | ") if p.strip()]
        elif raw:
            paths = [Path(raw)]
        else:
            paths = []
        pwd = self.password_input.value or ""
        try:
            if not paths:
                raise ValueError("请先选择文件或目录")
            out_root = self.output_bar.resolve_dir(paths[0])
            if mode == "list":
                res = await asyncio.to_thread(OthersProService.list_archive, paths[0], "auto", pwd)
            elif mode == "extract":
                target_dir = out_root / f"{paths[0].stem}_extracted"
                res = await asyncio.to_thread(
                    OthersProService.extract_archive,
                    paths[0],
                    target_dir,
                    self.pattern_input.value or "",
                    True,
                    "auto",
                    pwd,
                )
                self.output_bar.set_last_output(target_dir)
            elif mode == "fix_zip":
                dst_zip = get_unique_path(out_root / f"{paths[0].stem}_utf8.zip")
                res = await asyncio.to_thread(OthersProService.fix_zip_encoding, paths[0], dst_zip, "auto")
                self.output_bar.set_last_output(dst_zip)
            elif mode == "pack_7z":
                dst_7z = get_unique_path(out_root / f"{paths[0].stem}.7z")
                res = await asyncio.to_thread(OthersProService.pack_archive, paths, dst_7z, "7z")
                self.output_bar.set_last_output(dst_7z)
            elif mode == "pack_tgz":
                dst_tgz = get_unique_path(out_root / f"{paths[0].stem}.tar.gz")
                res = await asyncio.to_thread(OthersProService.pack_archive, paths, dst_tgz, "tar.gz")
                self.output_bar.set_last_output(dst_tgz)
            else:
                dst_zip = get_unique_path(out_root / f"{paths[0].stem}.zip")
                res = await asyncio.to_thread(OthersProService.pack_archive, paths, dst_zip, "zip")
                self.output_bar.set_last_output(dst_zip)

            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            entries = res.get("entries") or res.get("files")
            if mode == "list" and isinstance(entries, list):
                total_bytes = res.get("total_uncompressed_bytes") or res.get("total_size") or 0
                garbled_cnt = int(res.get("garbled_count") or 0)
                det_enc = str(res.get("detected_encoding") or "UTF-8")
                kpis = ft.Row(
                    [
                        metric_card("条目数", str(res.get("entry_count", len(entries))), accent_color=ft.Colors.PRIMARY, min_width=100),
                        metric_card("格式", str(res.get("kind") or "-").upper(), min_width=95),
                        metric_card("总大小", format_file_size(int(total_bytes)), min_width=115),
                        *(
                            [metric_card("自动修复编码", f"{det_enc} ({garbled_cnt}项)", accent_color=ft.Colors.GREEN, min_width=135)]
                            if garbled_cnt > 0
                            else []
                        ),
                    ],
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                )
                tiles: list[ft.Control] = []
                for idx, it in enumerate(entries[:200], 1):
                    if isinstance(it, dict):
                        is_dir = bool(it.get("is_dir"))
                        sz = int(it.get("size") or 0)
                        icon = ft.Icon(
                            ft.Icons.FOLDER_OUTLINED if is_dir else ft.Icons.INSERT_DRIVE_FILE_OUTLINED,
                            size=15,
                            color=ft.Colors.AMBER if is_dir else ft.Colors.ON_SURFACE_VARIANT,
                        )
                        tiles.append(
                            result_list_tile(
                                str(it.get("name", "")),
                                leading=icon,
                                meta="目录" if is_dir else format_file_size(sz),
                                badge="已转 UTF-8" if it.get("garbled") else "",
                                badge_tone="ok",
                                copy_value=str(it.get("name", "")),
                            )
                        )
                    else:
                        tiles.append(result_list_tile(str(it), index=idx, copy_value=str(it)))
                self.result_panel.set_sections(
                    [kpis, ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                    raw_text=raw_json,
                    badge=f"共 {res.get('entry_count', len(entries))} 项",
                )
            else:
                self.result_panel.set_dict_result(
                    res,
                    badge="执行完成",
                    label_map={"extracted": "解压文件清单"},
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
