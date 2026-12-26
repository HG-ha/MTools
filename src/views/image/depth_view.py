# -*- coding: utf-8 -*-
"""深度估计视图。

图片、动态图和视频共用，图片工具与媒体工具都会打开这个界面。
"""

import base64
from pathlib import Path
from typing import Callable, List, Optional

import flet as ft
from components.surface import SurfaceContainer
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import ResizableSplitRow, FileWorkspaceColumn, workspace_switch
from components.workspace_ui import workspace_dropdown, workspace_text_field

from components.workspace_ui import tool_header, workspace_panel

from constants import (
    BORDER_RADIUS_MEDIUM,
    DEFAULT_DEPTH_MODEL_KEY,
    DEPTH_MODELS,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services import ConfigService, ImageService
from services.depth_service import VIDEO_EXTENSIONS, DepthEstimator, is_animated_image, is_video_path
from utils import get_unique_path, logger
from utils.file_utils import format_file_size, get_directory_path, pick_files

class ImageDepthView(ModelToolView):
    """用 Depth Anything V2 估计图片、动态图和视频的深度。"""

    SUPPORTED_EXTENSIONS = {
        ".jpg", ".jpeg", ".jfif", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".apng",
        *VIDEO_EXTENSIONS,
    }

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.image_service = image_service
        self.on_back = on_back
        self.selected_files: List[Path] = []
        self.estimator: Optional[DepthEstimator] = None
        self.is_model_loading = False
        self.should_cancel = False
        self._job_preview = None
        self._completed = 0
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        saved = self.config_service.get_config_value("depth_model_key", DEFAULT_DEPTH_MODEL_KEY)
        if saved not in DEPTH_MODELS:
            saved = DEFAULT_DEPTH_MODEL_KEY
        self.current_model_key = saved
        self._job_progress = (0, 1, "")
        self._build_ui()
        attach_model_management(self, "depth")
        self._model_selectors.extend([self.color_switch, self.output_mode_radio,
                                      self.custom_output_dir, self.browse_output_button])

    def _model(self):
        return DEPTH_MODELS[self.current_model_key]

    def _model_path(self) -> Path:
        model = self._model()
        return (
            self.config_service.get_data_dir()
            / "models"
            / "depth_anything"
            / model.version
            / model.filename
        )

    def _build_ui(self) -> None:
        header = tool_header('深度估计', "", self._on_back)

        self.file_list_view = FileWorkspaceColumn(on_empty_click=self._on_select_files, spacing=PADDING_MEDIUM // 2, scroll=ft.ScrollMode.ADAPTIVE)
        self.select_files_button = ft.OutlinedButton("添加文件", icon=ft.Icons.ADD, on_click=self._on_select_files)
        self.select_folder_button = ft.TextButton("添加文件夹", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_select_folder)
        self.clear_files_button = ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear)

        self.model_selector = workspace_dropdown(
            options=[
                ft.dropdown.Option(key=key, text=f"{model.display_name}  |  {model.size_mb}MB")
                for key, model in DEPTH_MODELS.items()
            ],
            value=self.current_model_key,
            label="选择模型",
            hint_text="选择深度模型",
            on_select=self._on_model_change,
            width=320,
            dense=True,
            text_size=13,
        )
        self.model_selector.tooltip = self._model_info_label()
        self.model_info_text = ft.Text(
            self._model_info_label(),
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.model_status_icon = ft.Icon(ft.Icons.HOURGLASS_EMPTY, size=20, color=ft.Colors.ON_SURFACE_VARIANT)
        self.model_status_text = ft.Text("正在检查模型...", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        saved_color = bool(self.config_service.get_config_value("depth_colorize", False))
        self.color_switch = workspace_switch(
            label="彩色深度图",
            value=saved_color,
            on_change=self._on_color_change,
        )
        self.output_mode_radio = workspace_dropdown(
            options=[ft.dropdown.Option("new", "源文件旁"), ft.dropdown.Option("custom", "指定目录")],
            label="保存位置", value="new", width=180, on_select=self._on_output_mode_change,
        )
        self.custom_output_dir = workspace_text_field(
            label="输出目录",
            value=str(self.config_service.get_data_dir() / "depth"),
            disabled=True,
            expand=True,
        )
        self.browse_output_button = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=self._on_browse_output,
            disabled=True,
        )

        self.output_directory_row = ft.Row([self.custom_output_dir, self.browse_output_button], visible=False)
        self.progress_bar = ft.ProgressBar(value=0, visible=False)
        self.progress_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, visible=False, expand=True)
        self.process_button = ft.Container(content=ft.FilledButton("开始估计", icon=ft.Icons.LAYERS,
                                                                 on_click=self._on_process, disabled=True))
        self.cancel_button = ft.TextButton("取消", on_click=self._on_cancel, visible=False)
        self.preview_image = ft.Image(src="", fit=ft.BoxFit.CONTAIN, visible=False)
        self.preview_label = ft.Text("深度图预览", size=13, weight=ft.FontWeight.W_500)
        self.preview_placeholder = ft.Container(content=ft.Text("处理后显示深度图", color=ft.Colors.ON_SURFACE_VARIANT),
                                                alignment=ft.Alignment.CENTER, expand=True)

        def _open_depth_preview(_=None) -> None:
            if not self.preview_image.visible or not self.preview_image.src:
                return
            from components.media_previewer import open_image_preview
            open_image_preview(self._page, self.preview_image.src, title="深度图预览")

        self.preview_image_box = ft.Container(
            content=self.preview_image,
            alignment=ft.Alignment.CENTER,
            expand=True,
            visible=False,
            ink=True,
            border_radius=8,
            tooltip="点击全屏查看深度图（支持缩放与旋转）",
            on_click=_open_depth_preview,
        )
        self.preview_panel = workspace_panel(ft.Column([
            ft.Row(
                [
                    self.preview_label,
                    ft.Container(expand=True),
                    ft.IconButton(
                        icon=ft.Icons.ZOOM_IN_ROUNDED,
                        icon_size=16,
                        width=28,
                        height=28,
                        padding=0,
                        tooltip="全屏查看深度图",
                        on_click=_open_depth_preview,
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            self.preview_placeholder,
            self.preview_image_box,
        ], expand=True, spacing=8), expand=3)
        self.preview_panel.visible = False
        file_panel = workspace_panel(ft.Column([
            ft.Row([self.select_files_button, self.select_folder_button, self.clear_files_button], wrap=True, spacing=8),
            self.file_list_view,
        ], expand=True, spacing=8), expand=2)
        self.file_list_view.expand = True
        self.content = ft.Column([
            header,
            ft.Row([self.model_selector, self.output_mode_radio, self.color_switch], spacing=16, wrap=True),
            self.output_directory_row,
            ft.Text("支持图片、动态图与视频。默认灰度显示，输出文件添加 _depth 后缀。", size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT),
            ResizableSplitRow(
                file_panel,
                self.preview_panel,
                page=self._page,
                initial_ratio=0.52,
            ),
            self.progress_bar,
            ft.Row([self.progress_text, self.cancel_button, self.process_button],
                   alignment=ft.MainAxisAlignment.END, spacing=8),
        ], expand=True, spacing=10)
        self._update_file_list()
        self._page.run_task(self._check_model_status_async)

    def _model_info_label(self) -> str:
        model = self._model()
        return f"{model.quality} | {model.performance} | {model.license}"

    def _output_path(self, src: Path, suffix: str) -> Path:
        """与图像增强一致：默认放在源文件旁边，自定义时才写入指定目录。"""
        filename = f"{src.stem}_depth{suffix}"
        if self.output_mode_radio.value == "custom" and self.custom_output_dir.value:
            directory = Path(self.custom_output_dir.value)
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / filename
        else:
            target = src.parent / filename
        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        return get_unique_path(target, add_sequence=add_sequence)

    def _on_output_mode_change(self, e) -> None:
        custom = self.output_mode_radio.value == "custom"
        self.output_directory_row.visible = custom
        self.custom_output_dir.disabled = not custom
        self.browse_output_button.disabled = not custom
        self.update()

    def _on_browse_output(self, e) -> None:
        self._page.run_task(self._browse_output_task)

    async def _browse_output_task(self) -> None:
        result = await get_directory_path(self._page, dialog_title="选择输出目录")
        if result:
            self.custom_output_dir.value = result
            self.update()

    def _on_color_change(self, e) -> None:
        self.config_service.set_config_value("depth_colorize", bool(self.color_switch.value))

    def _update_model_status(self, state: str, message: str) -> None:
        icons = {
            "need_download": (ft.Icons.CLOUD_DOWNLOAD, ft.Colors.ORANGE),
            "unloaded": (ft.Icons.DOWNLOAD_DONE, ft.Colors.PRIMARY),
            "loading": (ft.Icons.HOURGLASS_EMPTY, ft.Colors.ON_SURFACE_VARIANT),
            "loaded": (ft.Icons.CHECK_CIRCLE, ft.Colors.GREEN),
            "error": (ft.Icons.ERROR_OUTLINE, ft.Colors.ERROR),
        }
        icon, color = icons.get(state, icons["loading"])
        self.model_status_icon.icon = icon
        self.model_status_icon.color = color
        self.model_status_text.value = message
        loaded = state == "loaded"
        self._update_process_button()
        try:
            from utils.lifecycle import is_control_mounted
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _update_process_button(self) -> None:
        ready = bool(self.selected_files) and not self.is_model_loading and not self._model_task_active
        self.process_button.content.disabled = not ready

    async def _check_model_status_async(self) -> None:
        import asyncio
        await asyncio.sleep(0.3)
        if self._model_path().exists():
            self._update_model_status("unloaded", "模型已下载，处理时自动加载")
        else:
            self._update_model_status("need_download", f"需要下载 {self._model().filename}")

    def _on_model_change(self, e) -> None:
        key = e.control.value
        if key not in DEPTH_MODELS:
            return
        self.current_model_key = key
        self.config_service.set_config_value("depth_model_key", key)
        self.model_info_text.value = self._model_info_label()
        self.model_selector.tooltip = self._model_info_label()
        if self.estimator:
            self.estimator.unload_model()
            self.estimator = None
        self._page.run_task(self._check_model_status_async)

    def _on_back(self, e) -> None:
        if self.on_back:
            self.on_back(e)

    def add_files(self, files: List[Path]) -> None:
        if self._model_task_active:
            return
        for path in files:
            if path.is_dir():
                for child in path.rglob("*"):
                    if child.suffix.lower() in self.SUPPORTED_EXTENSIONS and child not in self.selected_files:
                        self.selected_files.append(child)
            elif path.suffix.lower() in self.SUPPORTED_EXTENSIONS and path not in self.selected_files:
                self.selected_files.append(path)
        self._update_file_list()

    def _update_file_list(self) -> None:
        self.preview_panel.visible = bool(self.selected_files) and self.preview_image.visible
        self.file_list_view.controls.clear()
        if not self.selected_files:
            self.file_list_view.controls.append(
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Icon(ft.Icons.PERM_MEDIA_OUTLINED, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("未选择文件", color=ft.Colors.ON_SURFACE_VARIANT, size=14),
                            ft.Text("点击选择按钮或点击此处选择图片、动态图或视频", color=ft.Colors.ON_SURFACE_VARIANT, size=12),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=PADDING_MEDIUM // 2,
                    ),
                    height=280,
                    alignment=ft.Alignment.CENTER,
                    on_click=self._on_select_files,
                )
            )
        else:
            for index, file_path in enumerate(self.selected_files):
                try:
                    size_text = format_file_size(file_path.stat().st_size)
                except Exception:
                    size_text = "未知大小"
                if is_video_path(file_path):
                    kind = "视频"
                    icon = ft.Icons.MOVIE
                elif file_path.suffix.lower() in {".gif", ".webp", ".png", ".apng"}:
                    kind = "图片/动态图"
                    icon = ft.Icons.GIF_BOX
                else:
                    kind = "图片"
                    icon = ft.Icons.IMAGE
                self.file_list_view.controls.append(
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                ft.Icon(icon, size=20, color=ft.Colors.PRIMARY),
                                ft.Column(
                                    controls=[
                                        ft.Text(file_path.name, size=13, weight=ft.FontWeight.W_500, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(f"{kind} · {size_text}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.CLOSE,
                                    icon_size=16,
                                    tooltip="移除",
                                    on_click=lambda e, i=index: self._remove_file(i),
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                        border_radius=BORDER_RADIUS_MEDIUM,
                    )
                )
        self._update_process_button()
        try:
            from utils.lifecycle import is_control_mounted
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _remove_file(self, index: int) -> None:
        if not self._model_task_active and 0 <= index < len(self.selected_files):
            self.selected_files.pop(index)
            self._update_file_list()

    def _on_select_files(self, e=None) -> None:
        self._page.run_task(self._select_files_task)

    async def _select_files_task(self) -> None:
        result = await pick_files(
            self._page,
            allowed_extensions=["jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "apng", "mp4", "mov", "mkv", "avi", "webm", "m4v"],
            allow_multiple=True,
            dialog_title="选择图片、动态图或视频",
        )
        if result:
            self.add_files([Path(file.path) for file in result if getattr(file, "path", None)])

    def _on_select_folder(self, e) -> None:
        self._page.run_task(self._select_folder_task)

    async def _select_folder_task(self) -> None:
        result = await get_directory_path(self._page, dialog_title="选择包含图片或视频的文件夹")
        if result:
            self.add_files([Path(result)])

    def _on_clear(self, e) -> None:
        if self._model_task_active:
            return
        self.selected_files.clear()
        self.progress_bar.visible = self.progress_text.visible = False
        self.preview_image.visible = False
        self.preview_image_box.visible = False
        self._job_preview = None
        self._update_file_list()

    async def _load_model_task(self) -> None:
        import asyncio

        if not self._model_path().exists():
            self._update_model_status("need_download", "请先下载模型")
            return
        self._update_model_status("loading", "正在加载模型...")

        def _load() -> None:
            if self.estimator:
                self.estimator.unload_model()
            use_gpu = self.config_service.get_config_value("gpu_acceleration", True)
            device_id = int(self.config_service.get_config_value("gpu_device_id", 0) or 0)
            self.estimator = DepthEstimator(self._model_path(), use_gpu=use_gpu, gpu_device_id=device_id, config_service=self.config_service)

        try:
            await asyncio.to_thread(_load)
            device = getattr(self.estimator, "device_info", "ONNX Runtime")
            self._update_model_status("loaded", f"模型已加载 · {device}")
        except Exception as exc:
            self.estimator = None
            self._update_model_status("error", f"加载失败: {exc}")
            raise

    @model_action
    async def _on_process(self, e) -> None:
        self.should_cancel = False
        await self._process_task()

    async def _process_task(self) -> None:
        import asyncio

        if not self.selected_files:
            return
        if self.estimator is None:
            await self._load_model_task()
            if self.estimator is None:
                return

        if self._left_tool:
            return
        files = self.selected_files[:]
        estimator = self.estimator
        self._completed = 0
        self.cancel_button.visible = True
        self.cancel_button.disabled = False
        for control in [self.select_files_button, self.select_folder_button, self.clear_files_button]:
            control.disabled = True
        self.progress_bar.visible = True
        self.progress_bar.value = 0
        self.progress_text.visible = True
        self._job_progress = (0, 1, "准备中...")
        self.process_button.content.disabled = True
        self.update()
        grayscale = not bool(self.color_switch.value)
        finished = False

        def _report(done: int, total: int, label: str) -> None:
            self._job_progress = (done, total, label)

        def cancelled():
            return self.should_cancel or self._left_tool

        def preview(vis, src):
            import cv2
            h, w = vis.shape[:2]
            scale = min(1, 800 / max(h, w))
            thumbnail = cv2.resize(vis, (max(1, int(w * scale)), max(1, int(h * scale))))
            ok, encoded = cv2.imencode(".jpg", thumbnail, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                self._job_preview = ("data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii"), src.name)

        def _run() -> int:
            count = len(files)
            for index, src in enumerate(files, start=1):
                estimator._check_cancelled(cancelled)
                if is_video_path(src):
                    out = self._output_path(src, ".mp4")

                    def _on_frames(frame_index: int, frame_total: int, src=src, index=index) -> None:
                        total = frame_total or frame_index
                        _report(frame_index, total, f"视频 {index}/{count}：{src.name} {frame_index}/{total} 帧")

                    estimator.estimate_video(
                        src, out, grayscale=grayscale, config_service=self.config_service, progress=_on_frames,
                        cancelled=cancelled, preview=lambda vis, src=src: preview(vis, src),
                    )
                elif is_animated_image(src):
                    out = self._output_path(src, src.suffix.lower())

                    def _on_anim(frame_index: int, frame_total: int, src=src, index=index) -> None:
                        total = frame_total or frame_index
                        _report(frame_index, total, f"动态图 {index}/{count}：{src.name} {frame_index}/{total} 帧")

                    estimator.estimate_animation(src, out, grayscale=grayscale, progress=_on_anim,
                                                 cancelled=cancelled, preview=lambda vis, src=src: preview(vis, src))
                else:
                    out = self._output_path(src, ".png")
                    _report(index, count, f"图片 {index}/{count}：{src.name}")
                    estimator.estimate_file(src, out, grayscale=grayscale, cancelled=cancelled,
                                            preview=lambda vis, src=src: preview(vis, src))
                self._completed += 1
            return count

        async def _poll() -> None:
            previous = None
            while not finished:
                if self._left_tool:
                    await asyncio.sleep(0.1)
                    continue
                state = self._job_progress
                if state != previous:
                    done, total, label = state
                    self.progress_bar.value = done / total if total else None
                    self.progress_text.value = label
                    previous = state
                    self.safe_update_controls(self.progress_bar, self.progress_text)
                if self._job_preview is not None:
                    self.preview_image.src, self.preview_label.value = self._job_preview
                    self._job_preview = None
                    self.preview_image.visible = self.preview_image_box.visible = self.preview_panel.visible = True
                    self.preview_placeholder.visible = False
                    self.safe_update_controls(self.preview_panel)
                await asyncio.sleep(0.3)

        poll_task = asyncio.create_task(_poll())
        try:
            count = await asyncio.to_thread(_run)
            if self.output_mode_radio.value == "custom":
                where = self.custom_output_dir.value
            else:
                where = "原文件所在目录"
            self.progress_text.value = f"完成 {count} 个文件，已保存到{where}"
            self.progress_bar.value = 1
        except InterruptedError:
            self.progress_text.value = f"已取消，已完成 {self._completed}/{len(files)} 个文件"
        except Exception as exc:
            if isinstance(exc, MemoryError):
                self._release_sessions()
            logger.exception("深度估计失败")
            self.progress_text.value = f"处理失败: {exc}"
        finally:
            finished = True
            await poll_task
            self.cancel_button.visible = False
            for control in [self.select_files_button, self.select_folder_button, self.clear_files_button]:
                control.disabled = False
            if not self._left_tool:
                if self._job_preview is not None:
                    self.preview_image.src, self.preview_label.value = self._job_preview
                    self._job_preview = None
                    self.preview_image.visible = self.preview_image_box.visible = self.preview_panel.visible = True
                    self.preview_placeholder.visible = False
                self._update_process_button()
                self.safe_update_controls()

    def _on_cancel(self, e=None):
        self.should_cancel = True
        self.cancel_button.disabled = True
        try:
            from utils.lifecycle import is_control_mounted
            if is_control_mounted(self.cancel_button):
                self.cancel_button.update()
        except Exception:
            pass

    def _release_sessions(self):
        if self.estimator is not None:
            self.estimator.unload_model()
            self.estimator = None

    def _dispose_tool(self) -> None:
        if self.estimator:
            self.estimator.unload_model()
            self.estimator = None
