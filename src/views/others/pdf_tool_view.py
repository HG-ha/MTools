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
    workspace_output_options_panel,
    workspace_panel,
    workspace_text_field,
)
from utils.tool_handoff import build_result_handoff_bar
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
        header = tool_header("PDF 工具", "合并、拆分、压缩、OCR 双层文字、签章、逐页对比、加密与水印", self._on_back_click)

        self.mode_dropdown = workspace_dropdown(
            label="操作模式",
            value="merge",
            options=[
                ft.dropdown.Option(key="merge", text="合并多个 PDF"),
                ft.dropdown.Option(key="split", text="拆分 / 提取页面"),
                ft.dropdown.Option(key="delete", text="删除指定页面"),
                ft.dropdown.Option(key="rotate", text="旋转页面"),
                ft.dropdown.Option(key="compress", text="PDF 体积压缩"),
                ft.dropdown.Option(key="ocr_pdf", text="扫描件 OCR 转可搜索 PDF"),
                ft.dropdown.Option(key="stamp_sign", text="手写签名 / 电子印章落位"),
                ft.dropdown.Option(key="compare", text="PDF 逐页对比"),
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

        # Compress mode fields
        self.compress_level_dropdown = workspace_dropdown(
            label="压缩强度",
            value="balanced",
            options=[
                ft.dropdown.Option(key="lossless", text="无损流压缩（保留原始画质）"),
                ft.dropdown.Option(key="balanced", text="均衡瘦身（推荐，轻度降采样）"),
                ft.dropdown.Option(key="compact", text="极限体积（适合邮件/归档）"),
            ],
            dense=True,
        )

        # OCR mode fields
        self.ocr_dpi_input = workspace_text_field(
            label="渲染 DPI（扫描件推荐 150）",
            value="144",
            dense=True,
            keyboard_type=ft.KeyboardType.NUMBER,
        )

        # Signature / seal stamp fields
        self.sig_style_dropdown = workspace_dropdown(
            label="签章来源",
            value="seal",
            options=[
                ft.dropdown.Option(key="seal", text="生成圆形红章"),
                ft.dropdown.Option(key="chop", text="生成方形私章"),
                ft.dropdown.Option(key="signature", text="生成手写签名"),
                ft.dropdown.Option(key="image", text="导入透明签名/印章 PNG"),
            ],
            dense=True,
        )
        self.sig_text_input = workspace_text_field(
            label="印章 / 签名文字",
            value="MTools 审阅专用",
            dense=True,
        )
        self.sig_image_input = workspace_text_field(
            label="签名图片路径（导入模式）",
            hint_text="留空或点击右侧图标选择 PNG",
            dense=True,
            expand=True,
        )
        self.sig_pick_btn = ft.IconButton(
            icon=ft.Icons.UPLOAD_FILE,
            tooltip="选择签名/印章 PNG",
            on_click=self._on_pick_sig_image,
        )
        self.sig_image_row = ft.Row([self.sig_image_input, self.sig_pick_btn], spacing=4)
        self.sig_x_input = workspace_text_field(label="水平位置 X (0~1)", value="0.72", dense=True, expand=True)
        self.sig_y_input = workspace_text_field(label="垂直位置 Y (0~1，底=0)", value="0.12", dense=True, expand=True)
        self.sig_xy_row = ft.Row([self.sig_x_input, self.sig_y_input], spacing=6)
        self.sig_width_input = workspace_text_field(label="宽度占比 (0.05~0.6)", value="0.22", dense=True)
        self.sig_x_input.on_change = self._on_sig_param_change
        self.sig_y_input.on_change = self._on_sig_param_change
        self.sig_width_input.on_change = self._on_sig_param_change
        self.sig_text_input.on_submit = self._on_sig_param_change
        self.sig_style_dropdown.on_select = self._on_sig_param_change
        self.sig_preview_img = ft.Image(src="", fit=ft.BoxFit.CONTAIN, height=190, visible=False)
        self.sig_preview_hint = ft.Text("选择 PDF 后可在此实时预览红章/签名落位", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.sig_preview_btn = ft.TextButton("刷新签章预览", icon=ft.Icons.PREVIEW_OUTLINED, on_click=self._on_sig_param_change)
        self.sig_preview_box = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("落位预览", size=12, weight=ft.FontWeight.W_600, expand=True),
                            self.sig_preview_btn,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=ft.Stack(
                            [
                                ft.Container(content=self.sig_preview_hint, alignment=ft.Alignment.CENTER),
                                ft.Container(content=self.sig_preview_img, alignment=ft.Alignment.CENTER),
                            ],
                        ),
                        height=196,
                        border_radius=8,
                        border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                        padding=4,
                    ),
                ],
                spacing=4,
                tight=True,
            ),
            visible=False,
        )

        self._last_output_files: list[Path] = []
        self.handoff_bar = build_result_handoff_bar(
            self._page,
            source_tool_id="others.pdf_tool",
            get_files=lambda: list(self._last_output_files),
            get_text=lambda: self.preview_text.value or "",
        )

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input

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
                    self.compress_level_dropdown,
                    self.ocr_dpi_input,
                    self.sig_style_dropdown,
                    self.sig_text_input,
                    self.sig_image_row,
                    self.sig_xy_row,
                    self.sig_width_input,
                    self.sig_preview_box,
                    ft.Divider(),
                    self.output_options,
                    self.preview_text,
                    self.copy_result_btn,
                    self.handoff_bar,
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
        self.page_ranges_input.visible = mode in ("split", "delete", "rotate", "extract_text", "stamp_sign")
        self.every_n_input.visible = mode == "split"
        self.angle_dropdown.visible = mode == "rotate"
        self.password_input.visible = mode in ("encrypt", "decrypt")
        self.watermark_text_input.visible = mode == "watermark"
        self.watermark_opacity_label.visible = mode == "watermark"
        self.watermark_opacity_slider.visible = mode == "watermark"
        self.compress_level_dropdown.visible = mode == "compress"
        self.ocr_dpi_input.visible = mode == "ocr_pdf"
        is_sig = mode == "stamp_sign"
        self.sig_style_dropdown.visible = is_sig
        self.sig_text_input.visible = is_sig
        self.sig_image_row.visible = is_sig
        self.sig_xy_row.visible = is_sig
        self.sig_width_input.visible = is_sig
        self.sig_preview_box.visible = is_sig
        self.copy_result_btn.visible = mode in ("extract_text", "compare", "ocr_pdf") and bool(self.preview_text.value)
        if is_sig:
            self._refresh_sig_preview()

    def _on_sig_param_change(self, e=None) -> None:
        self._refresh_sig_preview()
        self._safe_update()

    def _refresh_sig_preview(self) -> None:
        if (self.mode_dropdown.value or "") != "stamp_sign":
            return
        pdfs = [p for p in self.selected_files if p.suffix.lower() == ".pdf" and p.is_file()]
        if not pdfs:
            self.sig_preview_img.visible = False
            self.sig_preview_hint.value = "选择 PDF 后可在此实时预览红章/签名落位"
            self.sig_preview_hint.visible = True
            return
        try:
            from PIL import Image as _PILImage
            from services.pdf_service import parse_page_ranges

            first = pdfs[0]
            info = self.pdf_service.get_info(first)
            total = max(1, int(info.get("page_count") or 1))
            range_str = (self.page_ranges_input.value or "").strip()
            p_indices = parse_page_ranges(range_str, total) if range_str else [total - 1]
            target_idx = p_indices[0] if p_indices else total - 1
            rendered_pages = self.pdf_service.render_pages_to_images(first, page_indices=[target_idx], dpi=72)
            if not rendered_pages:
                raise RuntimeError("当前环境无法渲染 PDF 缩略图")
            base = rendered_pages[0].convert("RGBA")

            style = self.sig_style_dropdown.value or "seal"
            sig_tmp = self.config_service.get_temp_dir() / "pdf_signatures"
            sig_tmp.mkdir(parents=True, exist_ok=True)
            if style == "image" and (self.sig_image_input.value or "").strip() and Path(self.sig_image_input.value.strip()).is_file():
                sig_img = _PILImage.open(self.sig_image_input.value.strip()).convert("RGBA")
            else:
                sig_file = sig_tmp / f"preview_sig_{style}.png"
                self.pdf_service.generate_signature_image(
                    self.sig_text_input.value or "MTools 审阅专用",
                    sig_file,
                    style=("seal" if style == "image" else style),
                )
                sig_img = _PILImage.open(sig_file).convert("RGBA")

            x_r = max(0.0, min(0.95, float(self.sig_x_input.value or 0.72)))
            y_r = max(0.0, min(0.95, float(self.sig_y_input.value or 0.12)))
            w_r = max(0.05, min(0.65, float(self.sig_width_input.value or 0.22)))
            sw = max(12, int(base.width * w_r))
            sh = max(12, int(sig_img.height * (sw / max(1, sig_img.width))))
            sig_resized = sig_img.resize((sw, sh))
            px = max(0, min(base.width - sw, int(base.width * x_r)))
            # PDF 坐标系 y_r=0 为页面底部
            py = max(0, min(base.height - sh, int(base.height * (1.0 - y_r) - sh)))
            base.alpha_composite(sig_resized, (px, py))

            out_prev = sig_tmp / f"stamp_preview_{int(target_idx)}_{int(px)}_{int(py)}_{int(sw)}.png"
            for old in sig_tmp.glob("stamp_preview_*.png"):
                if old != out_prev:
                    try:
                        old.unlink()
                    except Exception:
                        pass
            base.save(out_prev, format="PNG")
            self.sig_preview_img.src = str(out_prev)
            self.sig_preview_img.visible = True
            self.sig_preview_hint.visible = False
        except Exception as exc:
            self.sig_preview_img.visible = False
            self.sig_preview_hint.value = f"预览暂不可用：{exc}"
            self.sig_preview_hint.visible = True

    async def _on_pick_sig_image(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择透明背景签名或印章图片",
            allowed_extensions=["png", "webp", "jpg", "jpeg"],
            allow_multiple=False,
        )
        if picked and getattr(picked[0], "path", None):
            self.sig_image_input.value = str(picked[0].path)
            self.sig_style_dropdown.value = "image"
            self._safe_update()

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
        if (self.mode_dropdown.value or "") == "stamp_sign":
            self._refresh_sig_preview()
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
        if (self.mode_dropdown.value or "") == "stamp_sign":
            self._refresh_sig_preview()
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
        if mode in ("merge", "compare"):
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
            out_dir = self.output_options.resolve_dir(self.selected_files[0])
            add_seq = self.config_service.get_config_value("output_add_sequence", False)

            summary = await asyncio.to_thread(self._run_pdf_task, mode, out_dir, add_seq)
            self.output_options.set_last_output(out_dir)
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

        if mode == "compress":
            level = self.compress_level_dropdown.value or "balanced"
            out = get_unique_path(out_dir / f"{first.stem}_compressed.pdf", add_sequence=add_seq)
            res = self.pdf_service.compress_pdf(first, out, level=level)
            self._last_output_files = [Path(res["output_path"])]
            return (
                f"压缩完成 ({level})：\n{res['output_path']}\n"
                f"原始大小：{format_file_size(res['original_bytes'])}\n"
                f"压缩后：{format_file_size(res['compressed_bytes'])}\n"
                f"节省比例：{res['saved_ratio'] * 100:.1f}%"
            )

        if mode == "ocr_pdf":
            import cv2
            import numpy as np
            from constants import DEFAULT_OCR_MODEL_KEY
            from services.ocr_service import OCRService

            dpi = max(72, min(300, int((self.ocr_dpi_input.value or "144").strip() or "144")))
            out = get_unique_path(out_dir / f"{first.stem}_searchable.pdf", add_sequence=add_seq)
            ocr_svc = OCRService(self.config_service)
            ok_load, msg = ocr_svc.load_model(DEFAULT_OCR_MODEL_KEY)
            if not ok_load:
                raise RuntimeError(f"OCR 模型加载失败: {msg}")
            try:
                def _ocr_pil(pil_img):
                    bgr = cv2.cvtColor(np.asarray(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
                    ok_rec, results = ocr_svc.ocr_image(bgr)
                    return results if ok_rec else []

                res = self.pdf_service.ocr_to_searchable_pdf(
                    first,
                    out,
                    ocr_fn=_ocr_pil,
                    dpi=dpi,
                )
            finally:
                try:
                    ocr_svc.unload_model()
                except Exception:
                    pass
            self._last_output_files = [Path(res["output_path"])]
            return (
                f"双层可搜索 PDF 已生成：\n{res['output_path']}\n"
                f"识别页数：{res.get('pages', 0)} · 文本行：{res.get('line_count', 0)}\n"
                f"伴生文本：{res.get('text_path', '')}"
            )

        if mode == "stamp_sign":
            from services.pdf_service import parse_page_ranges

            style = self.sig_style_dropdown.value or "seal"
            if style == "image" and (self.sig_image_input.value or "").strip():
                sig_path = Path(self.sig_image_input.value.strip())
            else:
                sig_tmp = self.config_service.get_temp_dir() / "pdf_signatures"
                sig_tmp.mkdir(parents=True, exist_ok=True)
                sig_path = sig_tmp / f"sig_{style}.png"
                self.pdf_service.generate_signature_image(
                    self.sig_text_input.value or "MTools",
                    sig_path,
                    style=("seal" if style == "image" else style),
                )
            info = self.pdf_service.get_info(first)
            range_str = (self.page_ranges_input.value or "").strip()
            p_indices = parse_page_ranges(range_str, info["page_count"]) if range_str else [info["page_count"] - 1]
            x_r = max(0.0, min(0.95, float(self.sig_x_input.value or 0.72)))
            y_r = max(0.0, min(0.95, float(self.sig_y_input.value or 0.12)))
            w_r = max(0.05, min(0.65, float(self.sig_width_input.value or 0.22)))
            out = get_unique_path(out_dir / f"{first.stem}_signed.pdf", add_sequence=add_seq)
            self.pdf_service.stamp_signature_or_seal(
                first,
                sig_path,
                out,
                page_indices=p_indices,
                x_ratio=x_r,
                y_ratio=y_r,
                width_ratio=w_r,
            )
            self._last_output_files = [out]
            return f"签章已完成（共 {len(p_indices)} 页）：\n{out}"

        if mode == "compare":
            if len(self.selected_files) < 2:
                raise ValueError("逐页对比需要至少选择 2 个 PDF 文件")
            diff_dir = out_dir / f"{first.stem}_vs_{self.selected_files[1].stem}_diff"
            res = self.pdf_service.compare_pdfs(
                first,
                self.selected_files[1],
                diff_output_dir=diff_dir,
            )
            diff_imgs = [Path(pd["diff_image_path"]) for pd in (res.get("pages") or []) if pd.get("diff_image_path")]
            self._last_output_files = diff_imgs[:5]
            summary = res.get("summary") or {}
            lines = [
                f"对比完成：{first.name} vs {self.selected_files[1].name}",
                f"页数：{res.get('pages_a', 0)} / {res.get('pages_b', 0)} · 差异页数：{summary.get('changed_pages', 0)}",
                f"平均视觉差异：{summary.get('avg_visual_diff_ratio', 0) * 100:.2f}% · 最大差异：{summary.get('max_visual_diff_ratio', 0) * 100:.2f}%",
            ]
            diffs_joined: list[str] = []
            for pd in (res.get("pages") or [])[:15]:
                if pd.get("text_changed") or (pd.get("visual_diff_ratio", 0) or 0) > 0.0001:
                    lines.append(
                        f"- 第 {pd['page']} 页：文本变化={pd.get('text_changed')} · 视觉差异={pd.get('visual_diff_ratio', 0)*100:.2f}%"
                    )
                if pd.get("text_diff"):
                    diffs_joined.append(f"--- 第 {pd['page']} 页 ---\n{pd['text_diff']}")
            if diffs_joined:
                lines.append("\n" + "\n\n".join(diffs_joined)[:4000])
            return "\n".join(lines)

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
