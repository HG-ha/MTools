# -*- coding: utf-8 -*-
"""PDF 工具箱视图模块。

基于纯 Python pypdf + Pillow，提供合并、拆分、删页、旋转、加密/解密、加水印、
文本/图片提取与多图转 PDF 等常用功能。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    FileWorkspaceColumn,
    pinned_action_bar,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.pdf_service import PdfService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class PdfToolView(ft.Container):
    """PDF 工具箱视图类。"""

    PDF_EXTENSIONS = {".pdf"}
    IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
    SUPPORTED_EXTENSIONS = PDF_EXTENSIONS | IMAGE_EXTENSIONS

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

        self.pdf_service = PdfService()
        self.selected_files: list[Path] = []
        self.is_processing: bool = False
        self._default_output_dir = self.config_service.get_output_dir() / "pdf_output"

        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("PDF 工具", "合并、拆分、加密、水印、提取文本图片与多图转 PDF", self._on_back_click)

        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="merge",
            options=[
                ft.dropdown.Option(key="merge", text="合并多个 PDF"),
                ft.dropdown.Option(key="split", text="拆分 / 提取页面"),
                ft.dropdown.Option(key="delete", text="删除指定页面"),
                ft.dropdown.Option(key="rotate", text="旋转页面"),
                ft.dropdown.Option(key="encrypt", text="PDF 加密 (AES-256)"),
                ft.dropdown.Option(key="decrypt", text="PDF 解密"),
                ft.dropdown.Option(key="watermark", text="添加文字水印"),
                ft.dropdown.Option(key="extract_text", text="提取纯文本"),
                ft.dropdown.Option(key="extract_images", text="提取内嵌图片"),
                ft.dropdown.Option(key="images_to_pdf", text="多图合成为 PDF"),
            ],
            dense=True,
            on_select=self._on_mode_change,
        )

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择 PDF 或图片文件",
            empty_hint="点击此处选择或直接拖入多个 PDF / 图片（支持上下排序）",
            empty_icon=ft.Icons.PICTURE_AS_PDF_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                        ft.TextButton("清空列表", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                        ft.Container(expand=True),
                        self.file_count_text,
                    ],
                    spacing=PADDING_SMALL,
                ),
                ft.Container(
                    content=self.file_list_view,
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

        # Mode-specific fields
        self.page_ranges_input = workspace_text_field(
            label="页码范围（如 1-3, 5）",
            hint_text="留空表示全部页（删页模式必填）",
            dense=True,
        )
        self.every_n_input = workspace_text_field(
            label="每 N 页拆分为 1 份",
            value="1",
            hint_text="当页码范围为空时生效",
            dense=True,
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        self.angle_dropdown = workspace_dropdown(
            label="顺时针旋转角度",
            value="90",
            options=[
                ft.dropdown.Option(key="90", text="90°"),
                ft.dropdown.Option(key="180", text="180°"),
                ft.dropdown.Option(key="270", text="270°"),
            ],
            dense=True,
        )
        self.password_input = workspace_text_field(
            label="密码",
            password=True,
            can_reveal_password=True,
            dense=True,
        )
        self.watermark_text_input = workspace_text_field(
            label="水印文字",
            value="",
            hint_text="如：内部资料 请勿外传",
            dense=True,
        )
        self.watermark_opacity_slider = ft.Slider(
            min=0.05, max=0.8, divisions=15, value=0.25, label="{value}",
        )
        self.watermark_opacity_label = ft.Text("水印透明度: 0.25", size=12)
        self.watermark_opacity_slider.on_change = self._on_opacity_change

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

        self.preview_text = workspace_text_field(
            label="提取结果 / 处理详情",
            multiline=True,
            min_lines=5,
            max_lines=10,
            read_only=True,
        )
        self.copy_result_btn = ft.OutlinedButton(
            "复制提取文本",
            icon=ft.Icons.COPY,
            on_click=self._on_copy_result,
            visible=False,
        )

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
                    ft.Divider(),
                    self.page_ranges_input,
                    self.every_n_input,
                    self.angle_dropdown,
                    self.password_input,
                    self.watermark_text_input,
                    self.watermark_opacity_label,
                    self.watermark_opacity_slider,
                    ft.Divider(),
                    ft.Row([self.output_dir_input, self.browse_dir_btn], spacing=4),
                    self.preview_text,
                    self.copy_result_btn,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=360,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_col,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.58,
                    min_ratio=0.36,
                    max_ratio=0.76,
                ),
                pinned_action_bar(self.status_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )
        self._update_mode_controls()
        self._refresh_file_list()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_opacity_change(self, e) -> None:
        self.watermark_opacity_label.value = f"水印透明度: {self.watermark_opacity_slider.value:.2f}"
        self._safe_update()

    def _on_mode_change(self, e) -> None:
        self._update_mode_controls()
        self._refresh_button_state()
        self._safe_update()

    def _update_mode_controls(self) -> None:
        mode = self.mode_dropdown.value or "merge"
        self.page_ranges_input.visible = mode in ("split", "delete", "rotate", "extract_text")
        self.every_n_input.visible = mode == "split"
        self.angle_dropdown.visible = mode == "rotate"
        self.password_input.visible = mode in ("encrypt", "decrypt")
        self.watermark_text_input.visible = mode == "watermark"
        self.watermark_opacity_label.visible = mode == "watermark"
        self.watermark_opacity_slider.visible = mode == "watermark"
        self.copy_result_btn.visible = mode == "extract_text" and bool(self.preview_text.value)

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        has_images = any(p.suffix.lower() in self.IMAGE_EXTENSIONS for p in valid)
        has_pdfs = any(p.suffix.lower() in self.PDF_EXTENSIONS for p in valid)
        if has_images and not has_pdfs:
            self.mode_dropdown.value = "images_to_pdf"
            self._update_mode_controls()
        elif has_pdfs and self.mode_dropdown.value == "images_to_pdf":
            self.mode_dropdown.value = "merge" if len(valid) > 1 else "split"
            self._update_mode_controls()

        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_file_list()
        self._refresh_button_state()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        mode = self.mode_dropdown.value or "merge"
        exts = sorted(e.lstrip(".") for e in (self.IMAGE_EXTENSIONS if mode == "images_to_pdf" else self.SUPPORTED_EXTENSIONS))
        picked = await pick_files(
            self._page,
            dialog_title="选择 PDF 或图片文件",
            allowed_extensions=exts,
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._refresh_button_state()
        self._safe_update()

    def _move_file(self, idx: int, delta: int) -> None:
        target = idx + delta
        if 0 <= target < len(self.selected_files):
            self.selected_files[idx], self.selected_files[target] = (
                self.selected_files[target],
                self.selected_files[idx],
            )
            self._refresh_file_list()
            self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._refresh_file_list()
            self._refresh_button_state()
            self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, path in enumerate(self.selected_files):
            size_str = format_file_size(path.stat().st_size) if path.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.PICTURE_AS_PDF if path.suffix.lower() == ".pdf" else ft.Icons.IMAGE,
                                size=18,
                                color=ft.Colors.PRIMARY,
                            ),
                            ft.Column(
                                controls=[
                                    ft.Text(path.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(size_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.ARROW_UPWARD,
                                icon_size=16,
                                tooltip="上移",
                                on_click=lambda e, i=idx: self._move_file(i, -1),
                                disabled=idx == 0,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.ARROW_DOWNWARD,
                                icon_size=16,
                                tooltip="下移",
                                on_click=lambda e, i=idx: self._move_file(i, 1),
                                disabled=idx == len(self.selected_files) - 1,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=16,
                                tooltip="移除",
                                on_click=lambda e, i=idx: self._remove_file(i),
                            ),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 个文件" if self.selected_files else "未选择文件"

    def _refresh_button_state(self) -> None:
        mode = self.mode_dropdown.value or "merge"
        if mode == "merge":
            ready = len(self.selected_files) >= 2
        else:
            ready = len(self.selected_files) >= 1
        self.process_button.disabled = (not ready) or self.is_processing

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def _on_copy_result(self, e=None) -> None:
        text = self.preview_text.value or ""
        if not text:
            return
        try:
            await ft.Clipboard().set(text)
            self._show_snackbar("已复制到剪贴板", ft.Colors.GREEN)
        except Exception as exc:
            self._show_snackbar(f"复制失败: {exc}", ft.Colors.ERROR)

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
            mode = self.mode_dropdown.value or "merge"
            out_dir = Path(self.output_dir_input.value or str(self._default_output_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            add_seq = self.config_service.get_config_value("output_add_sequence", False)

            summary = await asyncio.to_thread(self._run_pdf_task, mode, out_dir, add_seq)
            self.preview_text.value = summary
            self._update_mode_controls()
            self.status_text.value = "处理完成"
            self._show_snackbar("PDF 处理完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"PDF 处理失败: {exc}")
            self.status_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.progress_bar.visible = False
            self._refresh_button_state()
            self._safe_update()

    def _run_pdf_task(self, mode: str, out_dir: Path, add_seq: bool) -> str:
        first = self.selected_files[0]
        if mode == "merge":
            out = get_unique_path(out_dir / f"{first.stem}_merged.pdf", add_sequence=add_seq)
            self.pdf_service.merge(self.selected_files, out)
            return f"已合并 {len(self.selected_files)} 个 PDF：\n{out}"

        if mode == "images_to_pdf":
            out = get_unique_path(out_dir / f"{first.stem}_images.pdf", add_sequence=add_seq)
            self.pdf_service.images_to_pdf(self.selected_files, out)
            return f"已将 {len(self.selected_files)} 张图片合成为 PDF：\n{out}"

        if mode == "split":
            every_n = int((self.every_n_input.value or "1").strip() or "1")
            outputs = self.pdf_service.split(
                first,
                out_dir,
                page_ranges=self.page_ranges_input.value or "",
                every_n=every_n,
            )
            return f"已生成 {len(outputs)} 个拆分文件：\n" + "\n".join(str(p) for p in outputs)

        if mode == "delete":
            out = get_unique_path(out_dir / f"{first.stem}_trimmed.pdf", add_sequence=add_seq)
            self.pdf_service.delete_pages(first, out, self.page_ranges_input.value or "")
            return f"删页完成：\n{out}"

        if mode == "rotate":
            angle = int(self.angle_dropdown.value or "90")
            out = get_unique_path(out_dir / f"{first.stem}_rotated.pdf", add_sequence=add_seq)
            self.pdf_service.rotate_pages(
                first, out, angle=angle, page_ranges=self.page_ranges_input.value or "",
            )
            return f"已顺时针旋转 {angle}°：\n{out}"

        if mode == "encrypt":
            out = get_unique_path(out_dir / f"{first.stem}_encrypted.pdf", add_sequence=add_seq)
            self.pdf_service.encrypt(first, out, self.password_input.value or "")
            return f"已加密 (AES-256)：\n{out}"

        if mode == "decrypt":
            out = get_unique_path(out_dir / f"{first.stem}_decrypted.pdf", add_sequence=add_seq)
            self.pdf_service.decrypt(first, out, self.password_input.value or "")
            return f"已解密：\n{out}"

        if mode == "watermark":
            out = get_unique_path(out_dir / f"{first.stem}_watermarked.pdf", add_sequence=add_seq)
            self.pdf_service.add_watermark(
                first,
                out,
                self.watermark_text_input.value or "",
                opacity=float(self.watermark_opacity_slider.value),
            )
            return f"已添加水印：\n{out}"

        if mode == "extract_text":
            res = self.pdf_service.extract_text(first, page_ranges=self.page_ranges_input.value or "")
            txt_path = get_unique_path(out_dir / f"{first.stem}.txt", add_sequence=add_seq)
            txt_path.write_text(res["text"], encoding="utf-8")
            return res["text"]

        if mode == "extract_images":
            imgs = self.pdf_service.extract_images(first, out_dir)
            if not imgs:
                return "未在 PDF 中检测到可提取的内嵌图片。"
            return f"已提取 {len(imgs)} 张图片到：\n{out_dir}\n" + "\n".join(p.name for p in imgs)

        raise ValueError(f"未知操作模式: {mode}")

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
