# -*- coding: utf-8 -*-
"""相似 / 重复图片检测清理视图模块（dHash 感知哈希 + SHA-256）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import ResizableSplitRow, empty_state_box, pinned_action_bar, tool_header, workspace_panel
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_extra_service import ImageExtraService
from utils import format_file_size, logger
from utils.file_utils import get_directory_path, pick_files


class ImageDedupView(ft.Container):
    """相似/重复图片扫描与清理视图类。"""

    SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.image_service: ImageService = image_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.extra_service = ImageExtraService()
        self.selected_files: list[Path] = []
        self.groups: list[dict] = []
        self.selected_for_delete: set[str] = set()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("相似图清理", "基于感知哈希 (dHash) 发现重复或高度相似的图片并安全清理", self._on_back_click)

        self.groups_list = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.PHOTO_LIBRARY_OUTLINED,
                    "选择图片目录或拖入图片开始查重",
                    "基于 dHash 感知哈希识别完全重复与视觉高度相似的图片",
                    on_click=self._on_select_folder,
                )
            ],
            spacing=10,
            expand=True,
        )
        self.summary_text = ft.Text("选择图片或文件夹开始扫描", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择文件夹", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_select_folder),
                        ft.OutlinedButton("选择图片", icon=ft.Icons.IMAGE, on_click=self._on_select_files),
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.groups_list,
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                    padding=PADDING_SMALL,
                ),
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.distance_slider = ft.Slider(
            min=0, max=16, divisions=16, value=6, label="{value}",
            on_change=self._on_distance_change,
        )
        self.distance_label = ft.Text("相似度阈值（汉明距离 ≤ 6，0 表示完全一致）", size=12)
        self.scan_button = ft.FilledButton(
            "扫描相似图片",
            icon=ft.Icons.SEARCH,
            on_click=self._on_scan_click,
            disabled=True,
        )
        self.delete_button = ft.OutlinedButton(
            "删除选中冗余图片",
            icon=ft.Icons.DELETE_OUTLINE,
            on_click=self._on_delete_selected,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.distance_label,
                    self.distance_slider,
                    ft.Text(
                        "每组默认保留分辨率最高的第一张，勾选其余副本后可一键清理。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=310,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.62,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.summary_text, [self.delete_button, self.scan_button]),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_distance_change(self, e) -> None:
        val = int(round(self.distance_slider.value))
        self.distance_label.value = f"相似度阈值（汉明距离 ≤ {val}，0 表示完全一致）"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        collected: list[Path] = []
        for item in files:
            p = Path(item)
            if p.is_dir():
                for child in p.rglob("*"):
                    if child.is_file() and child.suffix.lower() in self.SUPPORTED_EXTENSIONS:
                        collected.append(child)
            elif p.is_file() and p.suffix.lower() in self.SUPPORTED_EXTENSIONS:
                collected.append(p)
        if not collected:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in collected:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self.summary_text.value = f"待扫描 {len(self.selected_files)} 张图片"
        self.scan_button.disabled = False
        self._safe_update()

    async def _on_select_folder(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择要扫描的文件夹")
        if directory:
            self.selected_files.clear()
            self.add_files([Path(directory)])

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择图片文件", allowed_extensions=exts, allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    async def _on_scan_click(self, e=None) -> None:
        if not self.selected_files:
            return
        self.scan_button.disabled = True
        self.summary_text.value = "正在计算感知哈希..."
        self._safe_update()
        try:
            max_dist = int(round(self.distance_slider.value))
            self.groups = await asyncio.to_thread(
                self.extra_service.find_similar_images,
                self.selected_files,
                max_distance=max_dist,
            )
            self.selected_for_delete.clear()
            for g in self.groups:
                for item in g["items"][1:]:
                    self.selected_for_delete.add(item["path"])
            self._render_groups()
        except Exception as exc:
            logger.error(f"相似图片扫描失败: {exc}")
            self._show_snackbar(f"扫描失败: {exc}", ft.Colors.ERROR)
        finally:
            self.scan_button.disabled = not self.selected_files
            self._safe_update()

    def _render_groups(self) -> None:
        if not self.groups:
            self.groups_list.scroll = None
            self.groups_list.controls = [
                empty_state_box(
                    ft.Icons.CHECK_CIRCLE_OUTLINE,
                    "未发现相似或重复图片",
                    f"共扫描 {len(self.selected_files)} 张图片，可调大汉明距离阈值重新扫描",
                )
            ]
            self.summary_text.value = f"已扫描 {len(self.selected_files)} 张图片，0 组相似"
            self.delete_button.disabled = True
            return

        self.groups_list.scroll = ft.ScrollMode.AUTO

        cards: list[ft.Control] = []
        for idx, group in enumerate(self.groups, start=1):
            tag = "完全相同" if group["exact"] else "视觉相似"
            rows: list[ft.Control] = []
            for pos, item in enumerate(group["items"]):
                p_str = item["path"]
                cb = ft.Checkbox(
                    label=f"{item['name']}  ({item['width']}×{item['height']}, {format_file_size(item['size_bytes'])})"
                    + ("  [推荐保留]" if pos == 0 else ""),
                    value=p_str in self.selected_for_delete,
                    on_change=lambda e, path_key=p_str: self._toggle_delete(path_key, e.control.value),
                )
                rows.append(cb)
            cards.append(
                ft.Container(
                    content=ft.Column(
                        controls=[ft.Text(f"第 {idx} 组 · {tag} ({group['count']} 张)", weight=ft.FontWeight.W_600), *rows],
                        spacing=4,
                    ),
                    padding=10,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.groups_list.controls = cards
        self.summary_text.value = f"发现 {len(self.groups)} 组相似图片，已预选 {len(self.selected_for_delete)} 个副本"
        self.delete_button.disabled = not self.selected_for_delete

    def _toggle_delete(self, path_key: str, checked: bool) -> None:
        if checked:
            self.selected_for_delete.add(path_key)
        else:
            self.selected_for_delete.discard(path_key)
        self.delete_button.disabled = not self.selected_for_delete
        self._safe_update()

    async def _on_delete_selected(self, e=None) -> None:
        if not self.selected_for_delete:
            return
        count = len(self.selected_for_delete)

        dlg: Optional[ft.AlertDialog] = None

        async def _confirm(_):
            from utils.lifecycle import close_dialog as _close_dlg
            _close_dlg(self._page, dlg)
            await self._execute_delete_selected()

        def _cancel(_):
            from utils.lifecycle import close_dialog as _close_dlg
            _close_dlg(self._page, dlg)

        dlg = ft.AlertDialog(
            title=ft.Text("确认删除"),
            content=ft.Text(f"确定永久删除选中的 {count} 张冗余图片吗？此操作不可撤销。"),
            actions=[
                ft.TextButton("取消", on_click=_cancel),
                ft.FilledButton("确认删除", on_click=_confirm),
            ],
        )
        self._page.show_dialog(dlg)

    async def _execute_delete_selected(self) -> int:
        deleted = 0
        for p_str in list(self.selected_for_delete):
            try:
                Path(p_str).unlink(missing_ok=True)
                deleted += 1
            except Exception as exc:
                logger.warning(f"删除文件失败 {p_str}: {exc}")
        self.selected_files = [p for p in self.selected_files if p.exists()]
        self.selected_for_delete.clear()
        self._show_snackbar(f"已删除 {deleted} 张重复图片", ft.Colors.GREEN)
        await self._on_scan_click()
        return deleted

    def _show_snackbar(self, message: str, color: str = None) -> None:
        self._page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=ft.Colors.WHITE if color else None),
                bgcolor=color,
                duration=2500,
            )
        )

    def _safe_update(self) -> None:
        try:
            from utils.lifecycle import is_control_mounted
            if self._page and is_control_mounted(self):
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.groups.clear()
        self.selected_for_delete.clear()
        self.on_back = None
        self.content = None
