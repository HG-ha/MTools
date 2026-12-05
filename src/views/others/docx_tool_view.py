# -*- coding: utf-8 -*-
"""Word (.docx) 文档工具视图模块。

基于纯 Python mammoth + 标准库 zipfile/xml，支持 DOCX 转 Markdown/HTML/纯文本、
批量提取内嵌原图、查看统计信息及清理文档隐私元数据。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.docx_service import DocxService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class DocxToolView(ft.Container):
    """Word 文档工具视图类。"""

    SUPPORTED_EXTENSIONS = {".docx"}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.docx_service = DocxService()
        self.selected_files: list[Path] = []
        self.is_processing: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "docx_output"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("Word 工具", "DOCX 转 Markdown/HTML/文本、提取原图与清理隐私元数据", self._on_back_click)

        self.mode_dropdown = workspace_dropdown(
            label="处理模式",
            value="to_markdown",
            options=[
                ft.dropdown.Option(key="to_markdown", text="转换为 Markdown (.md)"),
                ft.dropdown.Option(key="to_html", text="转换为 HTML (.html)"),
                ft.dropdown.Option(key="to_text", text="提取纯文本 (.txt)"),
                ft.dropdown.Option(key="extract_images", text="提取内嵌高清原图"),
                ft.dropdown.Option(key="strip_metadata", text="清理作者/公司等隐私元数据"),
                ft.dropdown.Option(key="info", text="查看文档统计与元数据"),
            ],
            dense=True,
            on_select=lambda e: self._refresh_button_state(),
        )

        self.file_info_text = ft.Text("尚未选择 .docx 文件（支持直接拖入）", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.preview_field = workspace_text_field(
            label="结果预览",
            hint_text="点击「选择 DOCX」或直接拖入 Word 文档，点击右下角「开始处理」即可在此查看转换结果...",
            multiline=True,
            min_lines=14,
            expand=True,
            read_only=True,
        )

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择 DOCX", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                        ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy_preview),
                        ft.Container(expand=True),
                        self.file_info_text,
                    ],
                    spacing=PADDING_SMALL,
                ),
                self.preview_field,
            ],
            expand=True,
            spacing=PADDING_SMALL,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.output_dir_input = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            expand=True,
            dense=True,
        )
        self.browse_dir_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="选择输出目录",
            on_click=self._on_browse_dir,
        )
        self.save_file_checkbox = ft.Checkbox(label="同时保存结果文件到输出目录", value=True)
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始处理",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.mode_dropdown,
                    self.save_file_checkbox,
                    ft.Row([self.output_dir_input, self.browse_dir_btn], spacing=4),
                    ft.Text(
                        "纯 Python 解析 OOXML（零 C 扩展，支持批量转换与隐私元数据擦除）。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=330,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.60,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        self.selected_files = valid
        first = valid[0]
        size_str = format_file_size(first.stat().st_size)
        if len(valid) == 1:
            self.file_info_text.value = f"{first.name} ({size_str})"
        else:
            self.file_info_text.value = f"已选择 {len(valid)} 个 .docx 文件（首个: {first.name}）"
        self._refresh_button_state()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择 Word (.docx) 文件",
            allowed_extensions=["docx"],
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_copy_preview(self, e=None) -> None:
        text = self.preview_field.value or ""
        if not text:
            return
        try:
            await ft.Clipboard().set(text)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)
        except Exception as exc:
            self._show_snackbar(f"复制失败: {exc}", ft.Colors.ERROR)

    def _refresh_button_state(self) -> None:
        self.process_button.disabled = (not self.selected_files) or self.is_processing

    async def _on_process_click(self, e=None) -> None:
        if self.is_processing or not self.selected_files:
            return
        self.is_processing = True
        self.process_button.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = None
        self.status_text.value = "正在处理..."
        self._safe_update()

        try:
            mode = self.mode_dropdown.value or "to_markdown"
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
            save_file_flag = bool(self.save_file_checkbox.value)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            preview = await asyncio.to_thread(self._run_docx_task, mode, out_dir, save_file_flag, add_seq)
            self.preview_field.value = preview
            self.status_text.value = "处理完成"
            self._show_snackbar("DOCX 处理完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"DOCX 处理失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.progress_bar.visible = False
            self._refresh_button_state()
            self._safe_update()

    def _run_docx_task(self, mode: str, out_dir: Path, save_to_disk: bool, add_seq: bool) -> str:
        import json

        if save_to_disk:
            out_dir.mkdir(parents=True, exist_ok=True)
        outputs: list[str] = []
        for path in self.selected_files:
            if mode == "to_markdown":
                out = get_unique_path(out_dir / f"{path.stem}.md", add_sequence=add_seq) if save_to_disk else None
                content = self.docx_service.to_markdown(path, out)
                outputs.append(content if len(self.selected_files) == 1 else f"=== {path.name} ===\n{content}")
            elif mode == "to_html":
                out = get_unique_path(out_dir / f"{path.stem}.html", add_sequence=add_seq) if save_to_disk else None
                content = self.docx_service.to_html(path, out)
                outputs.append(content if len(self.selected_files) == 1 else f"=== {path.name} -> {out} ===")
            elif mode == "to_text":
                out = get_unique_path(out_dir / f"{path.stem}.txt", add_sequence=add_seq) if save_to_disk else None
                content = self.docx_service.to_text(path, out)
                outputs.append(content if len(self.selected_files) == 1 else f"=== {path.name} ===\n{content}")
            elif mode == "extract_images":
                out_dir.mkdir(parents=True, exist_ok=True)
                imgs = self.docx_service.extract_images(path, out_dir)
                outputs.append(f"{path.name}: 提取 {len(imgs)} 张图片 -> {out_dir}")
            elif mode == "strip_metadata":
                out_dir.mkdir(parents=True, exist_ok=True)
                out = get_unique_path(out_dir / f"{path.stem}_clean.docx", add_sequence=add_seq)
                res = self.docx_service.strip_metadata(path, out)
                outputs.append(f"{path.name}: 已清理 {', '.join(res['cleaned_entries']) or '元数据'} -> {out}")
            elif mode == "info":
                info = self.docx_service.get_info(path)
                outputs.append(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                raise ValueError(f"未知模式: {mode}")
        return "\n\n".join(outputs)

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
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.on_back = None
        self.content = None
