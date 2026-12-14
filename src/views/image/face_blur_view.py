# -*- coding: utf-8 -*-
"""AI 人脸自动打码 / 隐私涂抹视图模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.model_controls import ModelToolView, attach_model_management, model_action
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
from constants import (
    DEFAULT_FACE_DETECTION_MODEL_KEY,
    FACE_DETECTION_MODELS,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services import ConfigService, FaceDetector, ImageService
from services.image_extra_service import ImageExtraService
from utils import format_file_size, get_unique_path, logger
from utils.file_utils import get_directory_path, pick_files


class ImageFaceBlurView(ModelToolView):
    """AI 自动人脸打码与区域隐私涂抹视图类。"""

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
        self.face_detector: Optional[FaceDetector] = None
        self.selected_files: list[Path] = []
        self.is_processing: bool = False
        self.detect_mode: str = "ai"
        self.model_dropdown = ft.Dropdown(value=DEFAULT_FACE_DETECTION_MODEL_KEY, visible=False)
        self._default_output_dir = self.config_service.get_output_dir() / "face_blur"

        self._build_ui()
        attach_model_management(self, "face")

    def _build_ui(self) -> None:
        header = tool_header("人脸打码", "自动识别图片人脸或指定矩形区域进行高斯模糊/马赛克/Emoji遮挡", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="选择需要打码的图片",
            empty_hint="点击此处选择或直接拖入照片（支持批量识别打码）",
            empty_icon=ft.Icons.FACE_RETOUCHING_OFF,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择图片", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_col = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Button("选择图片", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=self._on_select_files),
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

        self.detect_mode_dropdown = workspace_dropdown(
            label="检测模式",
            value="ai",
            options=[
                ft.dropdown.Option(key="ai", text="AI 自动检测人脸（RetinaFace ONNX）"),
                ft.dropdown.Option(key="manual", text="手动指定区域（无需模型）"),
            ],
            dense=True,
            on_select=self._on_detect_mode_select,
        )
        self.style_dropdown = workspace_dropdown(
            label="打码样式",
            value="gaussian",
            options=[
                ft.dropdown.Option(key="gaussian", text="高斯模糊"),
                ft.dropdown.Option(key="mosaic", text="像素马赛克"),
                ft.dropdown.Option(key="emoji", text="笑脸 Emoji 遮挡"),
                ft.dropdown.Option(key="solid", text="纯色隐私块"),
            ],
            dense=True,
        )
        self.strength_slider = ft.Slider(
            min=8, max=50, divisions=21, value=25, label="{value}",
            on_change=self._on_slider_change,
        )
        self.strength_label = ft.Text("强度: 25", size=12)
        self.expand_slider = ft.Slider(
            min=0.0, max=0.5, divisions=10, value=0.15, label="{value}",
            on_change=self._on_slider_change,
        )
        self.expand_label = ft.Text("区域外扩比例: 0.15", size=12)
        self.manual_boxes_input = workspace_text_field(
            label="手动区域 x,y,w,h（每行一个）",
            hint_text="例如 100,80,160,160",
            multiline=True,
            min_lines=3,
            visible=False,
        )

        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
        )
        self.output_dir_input = self.output_options.path_input
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.progress_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.process_button = ft.FilledButton(
            "开始打码",
            icon=ft.Icons.FACE_RETOUCHING_OFF,
            on_click=self._on_process_click,
            disabled=True,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.detect_mode_dropdown,
                    self.style_dropdown,
                    self.strength_label,
                    self.strength_slider,
                    self.expand_label,
                    self.expand_slider,
                    self.manual_boxes_input,
                    ft.Divider(),
                    self.output_options,
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            width=340,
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
                pinned_action_bar(self.progress_text, [self.process_button], self.progress_bar),
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _on_detect_mode_select(self, e) -> None:
        self.detect_mode = self.detect_mode_dropdown.value or "ai"
        self.manual_boxes_input.visible = self.detect_mode == "manual"
        self._safe_update()

    def _on_slider_change(self, e) -> None:
        self.strength_label.value = f"强度: {int(round(self.strength_slider.value))}"
        self.expand_label.value = f"区域外扩比例: {self.expand_slider.value:.2f}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file() and Path(f).suffix.lower() in self.SUPPORTED_EXTENSIONS]
        if not valid:
            return
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in valid:
            rp = str(p.resolve())
            if rp not in existing:
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_file_list()
        self._safe_update()

    async def _on_select_files(self, e=None) -> None:
        exts = sorted(x.lstrip(".") for x in self.SUPPORTED_EXTENSIONS)
        picked = await pick_files(self._page, dialog_title="选择图片文件", allowed_extensions=exts, allow_multiple=True)
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self._refresh_file_list()
        self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._refresh_file_list()
            self._safe_update()

    def _refresh_file_list(self) -> None:
        controls: list[ft.Control] = []
        for idx, p in enumerate(self.selected_files):
            sz = format_file_size(p.stat().st_size) if p.exists() else "-"
            controls.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.IMAGE, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                controls=[
                                    ft.Text(p.name, size=13, weight=ft.FontWeight.W_500, no_wrap=True),
                                    ft.Text(sz, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=16, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                )
            )
        self.file_list_view.set_items(controls)
        self.file_count_text.value = f"已选择 {len(self.selected_files)} 张图片" if self.selected_files else "未选择图片"
        self.process_button.disabled = (not self.selected_files) or self.is_processing

    async def _on_browse_dir(self, e=None) -> None:
        directory = await get_directory_path(self._page, dialog_title="选择输出目录")
        if directory:
            self.output_dir_input.value = directory
            self._safe_update()

    async def prepare_models(self):
        if self.detect_mode != "ai":
            return
        if self.face_detector is None:
            from services.model_store import get_model_store

            info = FACE_DETECTION_MODELS[DEFAULT_FACE_DETECTION_MODEL_KEY]
            store = get_model_store(self.config_service)
            spec = store.catalog.get(f"face:{DEFAULT_FACE_DETECTION_MODEL_KEY}")
            if spec and spec.resources:
                model_path = spec.resources[0].existing() or spec.resources[0].path
            else:
                model_path = self.config_service.get_data_dir() / "models" / "face_detection" / info.version / info.filename
            self.face_detector = await asyncio.to_thread(FaceDetector, model_path, self.config_service, 0.5, 0.2)

    def _release_sessions(self):
        self.face_detector = None

    @staticmethod
    def _parse_manual_boxes(text: str) -> list[tuple[int, int, int, int]]:
        boxes: list[tuple[int, int, int, int]] = []
        for line in (text or "").splitlines():
            parts = [p.strip() for p in line.replace("，", ",").split(",") if p.strip()]
            if len(parts) == 4:
                boxes.append((int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])))
        return boxes

    @model_action
    async def _on_process_click(self, e=None) -> None:
        if self.is_processing or not self.selected_files:
            return
        self.is_processing = True
        self.process_button.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "正在处理..."
        self._safe_update()

        try:
            add_seq = self.config_service.get_config_value("output_add_sequence", False)
            style = self.style_dropdown.value or "gaussian"
            strength = int(round(self.strength_slider.value))
            expand_ratio = float(self.expand_slider.value)
            total_faces = 0
            last_out: Optional[Path] = None

            for idx, src in enumerate(self.selected_files):
                out_dir = self.output_options.resolve_dir(src)
                out = get_unique_path(out_dir / f"{src.stem}_blur{src.suffix}", add_sequence=add_seq)
                last_out = out
                self.progress_bar.value = idx / len(self.selected_files)
                self.progress_text.value = f"处理中 ({idx + 1}/{len(self.selected_files)}): {src.name}"
                self._safe_update()

                if self.detect_mode == "manual":
                    boxes = self._parse_manual_boxes(self.manual_boxes_input.value or "")
                    await asyncio.to_thread(
                        self.extra_service.blur_regions,
                        src, out, boxes, style=style, strength=strength, expand_ratio=expand_ratio,
                    )
                    total_faces += len(boxes)
                else:
                    res = await asyncio.to_thread(
                        self.extra_service.detect_and_blur_faces,
                        src, out, self.face_detector, style=style, strength=strength, expand_ratio=expand_ratio,
                    )
                    total_faces += res["faces_found"]

            if last_out is not None:
                self.output_options.set_last_output(last_out)
            self.progress_bar.value = 1.0
            self.progress_text.value = f"完成：共处理 {len(self.selected_files)} 张图片，遮挡 {total_faces} 处"
            self._show_snackbar("人脸打码完成", ft.Colors.GREEN)
        except Exception as exc:
            logger.error(f"人脸打码失败: {exc}")
            self.progress_text.value = f"失败: {exc}"
            self._show_snackbar(f"处理失败: {exc}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self.process_button.disabled = not self.selected_files
            self._safe_update()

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

    def _dispose_tool(self) -> None:
        self.selected_files.clear()
        self.face_detector = None
        self.on_back = None
        self.content = None
