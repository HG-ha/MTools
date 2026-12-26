# -*- coding: utf-8 -*-
"""视频插帧视图模块。

提供视频帧率提升（插帧）功能的用户界面。
"""

import gc
import time
from pathlib import Path
from typing import Callable, List, Optional

import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import compact_choices, segmented_tabs, workspace_switch
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import FileWorkspaceColumn
from components.workspace_ui import workspace_dropdown, workspace_text_field

from components.workspace_ui import tool_header, batch_file_workspace

from constants import (
    FRAME_INTERPOLATION_MODELS,
    BORDER_RADIUS_MEDIUM,
    DEFAULT_INTERPOLATION_MODEL_KEY,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from constants.model_config import FrameInterpolationModelInfo
from services import ConfigService, FFmpegService
from services.frame_interpolation_service import FrameInterpolationService
from services.video_frames import process_video_frames
from utils import format_file_size, logger, get_unique_path
from utils.file_utils import pick_files, get_directory_path
from utils.lifecycle import close_dialog
from views.media.ffmpeg_install_view import FFmpegInstallView

class VideoInterpolationView(ModelToolView):
    
    SUPPORTED_EXTENSIONS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v'}
    """视频插帧视图类。
    
    提供视频帧率提升功能，包括：
    - RIFE 模型插帧
    - 多种插帧倍率（2x, 3x, 4x）
    - GPU加速支持
    - 批量处理
    """
    
    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化视频插帧视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            ffmpeg_service: FFmpeg服务实例
            on_back: 返回按钮回调函数
        """
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.ffmpeg_service: FFmpegService = ffmpeg_service
        self.on_back: Optional[Callable] = on_back
        
        self.selected_files: List[Path] = []
        self._file_fps_map: dict[Path, float] = {}
        self.interpolator: Optional[FrameInterpolationService] = None
        self.is_processing: bool = False
        self.should_cancel: bool = False
        self.is_destroyed: bool = False
        
        # 当前选择的模型
        saved_model_key = self.config_service.get_config_value(
            "video_interpolation_model_key",
            DEFAULT_INTERPOLATION_MODEL_KEY
        )
        if saved_model_key not in FRAME_INTERPOLATION_MODELS:
            saved_model_key = DEFAULT_INTERPOLATION_MODEL_KEY
        self.current_model_key: str = saved_model_key
        self.current_model: FrameInterpolationModelInfo = FRAME_INTERPOLATION_MODELS[self.current_model_key]
        
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 构建界面
        self._cached_device_hint: Optional[str] = None
        self._build_ui()
        self._refresh_device_hint_async()
        attach_model_management(self, "interpolation")
        if hasattr(self, "_model_selectors"):
            self._model_selectors.extend([
                self.target_fps_radio, self.custom_target_fps_field,
                self.fps_multiplier_radio, self.custom_multiplier_field, self.scene_detect_switch,
                self.quality_slider, self.output_format_dropdown, self.output_mode_radio, self.output_dir_field,
            ])
    
    def _get_model_path(self) -> Path:
        """获取模型文件路径。"""
        model_dir = self.config_service.get_data_dir() / "models" / "rife"
        model_dir.mkdir(parents=True, exist_ok=True)
        return model_dir / self.current_model.filename
    
    def _init_empty_state(self) -> None:
        """初始化空文件列表状态。"""
        self.file_list_view.controls.clear()
        self.file_list_view.controls.append(
            ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Icon(ft.Icons.VIDEO_LIBRARY, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text("尚未选择文件", size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text("点击此处选择视频文件", size=12, color=ft.Colors.PRIMARY),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_SMALL,
                ),
                alignment=ft.Alignment.CENTER,
                height=188,  # 220(父容器高度) - 32(padding) = 188
                on_click=self._on_select_files,
                ink=True,
            )
        )
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 检查 FFmpeg 是否可用
        is_ffmpeg_available, _ = self.ffmpeg_service.is_ffmpeg_available()
        if not is_ffmpeg_available:
            # 显示 FFmpeg 安装视图
            self.padding = ft.Padding.all(0)
            self.content = FFmpegInstallView(
                self._page,
                self.ffmpeg_service,
                on_installed=self._on_ffmpeg_installed,
                on_back=self._on_back_click,
                tool_name="视频插帧"
            )
            return
        
        # 顶部：标题和返回按钮
        header = tool_header('视频插帧', "", self._on_back_click)
        
        # 文件选择区域
        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            spacing=PADDING_SMALL,
            scroll=ft.ScrollMode.ADAPTIVE,
            expand=True,
        )
        
        # 初始化空状态
        self._init_empty_state()
        
        file_select_area = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("选择视频:", size=14, weight=ft.FontWeight.W_500),
                        ft.Button(
                            "选择文件",
                            icon=ft.Icons.FILE_UPLOAD,
                            on_click=lambda _: self._page.run_task(self._on_select_files),
                        ),
                        ft.Button(
                            "选择文件夹",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda _: self._page.run_task(self._on_select_folder),
                        ),
                        ft.TextButton(
                            "清空列表",
                            icon=ft.Icons.CLEAR_ALL,
                            on_click=self._on_clear_files,
                        ),
                    ],
                    spacing=PADDING_MEDIUM,
                ),
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(
                                        "支持格式: MP4, MKV, MOV, AVI, WebM 等 | 提升帧率，让视频更流畅",
                                        size=12,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                ],
                                spacing=8,
                            ),
                        ],
                        spacing=4,
                    ),
                    margin=ft.Margin.only(left=4, bottom=4),
                ),
                SurfaceContainer(
                    content=self.file_list_view,
                    height=220,
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=BORDER_RADIUS_MEDIUM,
                    padding=PADDING_MEDIUM,
                ),
            ],
            spacing=PADDING_MEDIUM,
        )
        
        # 模型选择器
        model_options = [
            ft.dropdown.Option(
                key=key,
                text=f"{model.display_name}  |  {model.size_mb}MB"
            )
            for key, model in FRAME_INTERPOLATION_MODELS.items()
        ]
        
        self.model_selector = workspace_dropdown(
            options=model_options,
            value=self.current_model_key,
            label="选择RIFE模型",
            hint_text="选择插帧模型",
            on_select=self._on_model_select,
            width=480,
            dense=True,
            text_size=13,
        )
        
        # 模型信息
        self.model_info_text = ft.Text(
            self._get_model_info_text(),
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 模型状态显示

        # 下载模型按钮
        
        # 加载模型按钮
        
        # 卸载模型按钮（与背景移除一致）
        
        # 删除模型按钮

        model_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("模型设置", size=14, weight=ft.FontWeight.W_500),
                    self.model_selector,
                    self.model_info_text,
                    ft.Container(height=PADDING_SMALL),

                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 初始化模型状态（异步检查）
        
        # 插帧模式：指定目标帧率 / 按倍率
        saved_rate_mode = str(self.config_service.get_config_value("video_interpolation_rate_mode", "target_fps") or "target_fps")
        if saved_rate_mode not in ("target_fps", "multiplier"):
            saved_rate_mode = "target_fps"
        self._rate_mode: str = saved_rate_mode

        saved_target_fps = float(self.config_service.get_config_value("video_interpolation_target_fps", 60.0) or 60.0)
        saved_target_fps_mode = str(self.config_service.get_config_value("video_interpolation_target_fps_mode", "") or "")
        preset_fps_values = (30.0, 60.0, 90.0, 120.0)
        if saved_target_fps_mode in ("30", "60", "90", "120", "custom"):
            target_radio_value = saved_target_fps_mode
        elif saved_target_fps in preset_fps_values:
            target_radio_value = str(int(saved_target_fps))
        else:
            target_radio_value = "custom"

        self.target_fps_radio = ft.RadioGroup(
            content=compact_choices([
                ft.Radio(value="30", label="30 fps"),
                ft.Radio(value="60", label="60 fps"),
                ft.Radio(value="90", label="90 fps"),
                ft.Radio(value="120", label="120 fps"),
                ft.Radio(value="custom", label="自定义"),
            ]),
            value=target_radio_value,
            on_change=self._on_target_fps_mode_change,
        )

        self.custom_target_fps_field = workspace_text_field(
            label="自定义目标帧率 (1 - 240，如 48、59.94、144)",
            value=self._format_fps_value(saved_target_fps) if target_radio_value == "custom" else "60",
            width=280,
            disabled=target_radio_value != "custom",
            on_change=self._on_custom_target_fps_change,
            keyboard_type=ft.KeyboardType.NUMBER,
            dense=True,
            text_size=13,
        )

        self.target_fps_panel = ft.Column(
            controls=[
                self.target_fps_radio,
                self.custom_target_fps_field,
            ],
            spacing=PADDING_SMALL,
            visible=(self._rate_mode == "target_fps"),
            tight=True,
        )

        # 插帧倍率选择
        saved_multiplier = self.config_service.get_config_value("video_interpolation_multiplier", 2.0)
        saved_mode = self.config_service.get_config_value("video_interpolation_mode", "preset")
        
        # 检查saved_multiplier是否是预设值
        if saved_multiplier in [2.0, 3.0, 4.0]:
            radio_value = str(int(saved_multiplier))
        else:
            radio_value = "custom"
        
        self.fps_multiplier_radio = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="2", label="2倍帧率 (24fps→48fps, 30fps→60fps)"),
                    ft.Radio(value="3", label="3倍帧率 (24fps→72fps, 30fps→90fps)"),
                    ft.Radio(value="4", label="4倍帧率 (24fps→96fps, 30fps→120fps)"),
                    ft.Radio(value="custom", label="自定义倍数"),
                ],
                spacing=PADDING_SMALL // 2,
            ),
            value=radio_value,
            on_change=self._on_multiplier_mode_change,
        )
        
        # 自定义倍数输入
        self.custom_multiplier_field = workspace_text_field(
            label="自定义倍数 (例如: 1.5, 2.5, 5)",
            value=str(saved_multiplier) if radio_value == "custom" else "2.0",
            width=280,
            disabled=radio_value != "custom",
            on_change=self._on_custom_multiplier_change,
            keyboard_type=ft.KeyboardType.NUMBER,
            dense=True,
            text_size=13,
        )

        self.multiplier_panel = ft.Column(
            controls=[
                self.fps_multiplier_radio,
                self.custom_multiplier_field,
            ],
            spacing=PADDING_SMALL,
            visible=(self._rate_mode == "multiplier"),
            tight=True,
        )

        self._rate_mode_tabs, self._set_rate_mode_tab = segmented_tabs(
            [
                ("target_fps", "指定帧率", ft.Icons.SPEED_ROUNDED),
                ("multiplier", "按倍率", ft.Icons.TRENDING_UP_ROUNDED),
            ],
            active_key=self._rate_mode,
            on_change=self._on_rate_mode_change,
        )
        
        self.multiplier_hint_text = ft.Text(
            self._build_rate_hint_text(),
            size=11,
            color=ft.Colors.PRIMARY,
            weight=ft.FontWeight.W_500,
        )
        
        saved_scdet = bool(self.config_service.get_config_value("video_interpolation_scdet", True))
        self.scene_detect_switch = workspace_switch(
            label="智能转场保护（跳过切镜防伪影）",
            value=saved_scdet,
            on_change=lambda e: self.config_service.set_config_value("video_interpolation_scdet", bool(e.control.value)),
        )

        # 插帧设置区域
        interpolation_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("插帧设置", size=14, weight=ft.FontWeight.W_500),
                            ft.Container(expand=True),
                            self._rate_mode_tabs,
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.target_fps_panel,
                    self.multiplier_panel,
                    self.multiplier_hint_text,
                    self.scene_detect_switch,
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "支持任意原帧率精准插帧至目标帧率，开启智能转场保护可避免切镜果冻残影",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 视频输出设置
        saved_quality = self.config_service.get_config_value("video_interpolation_quality", 20)
        self.quality_slider = ft.Slider(
            min=18,
            max=28,
            divisions=10,
            value=saved_quality,
            label="CRF: {value}",
            on_change=self._on_quality_change,
        )
        
        self.quality_value_text = ft.Text(
            f"CRF: {saved_quality} (推荐18-23，数值越小质量越好)",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 输出格式
        self.output_format_dropdown = workspace_dropdown(
            label="输出格式",
            options=[
                ft.dropdown.Option(key="same", text="保持原格式"),
                ft.dropdown.Option(key="mp4", text="MP4 (H.264)"),
                ft.dropdown.Option(key="mkv", text="MKV (H.264)"),
            ],
            value="same",
            width=300,
            dense=True,
            text_size=13,
        )
        
        # 输出模式
        self.output_mode_radio = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="source", label="保存到源文件目录"),
                    ft.Radio(value="custom", label="保存到自定义目录"),
                ],
                spacing=PADDING_SMALL // 2,
            ),
            value="source",
            on_change=self._on_output_mode_change,
        )
        
        # 输出目录设置
        default_output = self.config_service.get_output_dir() / "video_interpolation"
        
        self.output_dir_field = workspace_text_field(
            label="输出目录",
            value=str(default_output),
            read_only=True,
            dense=True,
            expand=True,
            disabled=True,
        )
        
        self.browse_output_button = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=lambda _: self._page.run_task(self._on_browse_output),
            disabled=True,
        )
        
        output_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("输出设置", size=14, weight=ft.FontWeight.W_500),
                    ft.Text("输出质量 (CRF):", size=13),
                    self.quality_slider,
                    self.quality_value_text,
                    ft.Container(height=PADDING_SMALL // 2),
                    self.output_format_dropdown,
                    ft.Container(height=PADDING_SMALL // 2),
                    self.output_mode_radio,
                    ft.Row(
                        controls=[
                            self.output_dir_field,
                            self.browse_output_button,
                        ],
                        spacing=PADDING_SMALL,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 进度显示区域
        self.progress_bar = ft.ProgressBar(
            value=0,
            visible=False,
            bar_height=8,
        )
        
        self.progress_text = ft.Text(
            "",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
            visible=False,
        )
        
        self.current_file_text = ft.Text(
            "",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            visible=False,
        )
        
        self.stage_text = ft.Text(
            "",
            size=12,
            color=ft.Colors.PRIMARY,
            visible=False,
        )
        
        progress_section = ft.Column(
            controls=[
                self.progress_text,
                self.progress_bar,
                self.current_file_text,
                self.stage_text,
            ],
            spacing=PADDING_SMALL,
        )
        
        # 底部大按钮
        self.process_button = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.VIDEO_SETTINGS, size=24),
                        ft.Text("开始插帧", size=18, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_SMALL,
                ),
                on_click=self._on_process,
                height=60,
                disabled=True,
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            margin=ft.Margin.only(top=PADDING_MEDIUM, bottom=PADDING_SMALL),
        )
        
        self.cancel_button = ft.OutlinedButton(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CANCEL),
                    ft.Text("取消处理"),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=PADDING_SMALL,
            ),
            on_click=self._on_cancel,
            visible=False,
        )
        
        self.model_selector.width = None
        for radio in self.fps_multiplier_radio.content.controls:
            radio.tooltip = radio.label
            radio.label = radio.label.split(' (')[0]
        self.fps_multiplier_radio.content = compact_choices(self.fps_multiplier_radio.content.controls)
        self.content = batch_file_workspace(
            header, file_select_area, self.file_list_view,
            [model_section, interpolation_section, output_section], self.process_button,
            status=ft.Column([progress_section, self.cancel_button], spacing=4),
            options_width=420,
        )

    def _on_ffmpeg_installed(self) -> None:
        """FFmpeg安装成功回调。"""
        # 重新构建UI并补齐模型管理绑定
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        self._build_ui()
        attach_model_management(self, "interpolation")
        if hasattr(self, "_model_selectors"):
            self._model_selectors.extend([
                self.target_fps_radio, self.custom_target_fps_field,
                self.fps_multiplier_radio, self.custom_multiplier_field, self.scene_detect_switch,
                self.quality_slider, self.output_format_dropdown, self.output_mode_radio, self.output_dir_field,
            ])
        self._refresh_device_hint_async()
        try:
            self._page.update()
        except Exception:
            pass
    
    def _get_model_info_text(self) -> str:
        """获取模型信息文本（不在首屏 UI 线程同步导入 onnxruntime 或调用 WMI，避免 Windows 首次进入卡顿）。"""
        base = (
            f"{self.current_model.quality} | {self.current_model.performance}\n"
            f"优化场景: {self.current_model.optimized_for} | "
            f"精度: {self.current_model.precision.upper()} | "
            f"显存: {self.current_model.vram_usage}"
        )
        hint = getattr(self, "_cached_device_hint", None)
        return f"{base}\n{hint}" if hint else base

    async def _probe_device_hint_task(self) -> None:
        """在 Flet 事件循环中调度后台设备探测，避免在原始线程里跨线程操作 UI 控件。"""
        import asyncio

        def _resolve_hint() -> str:
            from utils.onnx_helper import get_device_display_name, get_primary_provider
            use_gpu = bool(self.config_service.get_config_value("gpu_acceleration", True))
            gpu_id = int(self.config_service.get_config_value("gpu_device_id", 0))
            dev_label = get_device_display_name(gpu_device_id=gpu_id, use_gpu=use_gpu)
            provider = get_primary_provider() if use_gpu else "CPU"
            dml_tip = "（DirectML 占用显示在任务管理器 GPU 的 Compute/Copy 图表而非 3D）" if provider == "DirectML" else ""
            return f"推理设备: {dev_label}{dml_tip}"

        try:
            hint = await asyncio.to_thread(_resolve_hint)
            if self.is_destroyed:
                return
            self._cached_device_hint = hint
            if hasattr(self, "model_info_text"):
                self.model_info_text.value = self._get_model_info_text()
                try:
                    self.model_info_text.update()
                except Exception:
                    pass
        except Exception:
            pass

    def _refresh_device_hint_async(self) -> None:
        """后台解析当前推理设备提示，避免在 Windows 首屏同步加载 ONNX / DirectML DLL。"""
        if self.is_destroyed or not hasattr(self, "model_info_text"):
            return
        run_task = getattr(self._page, "run_task", None)
        if callable(run_task):
            try:
                run_task(self._probe_device_hint_task)
            except Exception:
                pass

    def _on_model_select(self, e: ft.ControlEvent) -> None:
        """模型选择变化事件。"""
        new_model_key = e.control.value
        if new_model_key != self.current_model_key:
            # 卸载当前模型
            if self.interpolator:
                self.interpolator.unload_model()
                self.interpolator = None
            
            # 更新当前模型
            self.current_model_key = new_model_key
            self.current_model = FRAME_INTERPOLATION_MODELS[new_model_key]
            self.config_service.set_config_value("video_interpolation_model_key", new_model_key)
            
            # 更新模型路径和UI
            self.model_info_text.value = self._get_model_info_text()
            self._update_process_button()

    async def _on_select_files(self, e: Optional[ft.ControlEvent] = None) -> None:
        """选择文件按钮点击事件。"""
        files = await pick_files(
            self._page,
            dialog_title="选择视频文件",
            allowed_extensions=["mp4", "mkv", "mov", "avi", "wmv", "flv", "webm"],
            allow_multiple=True,
        )
        if files:
            import asyncio
            new_paths = []
            for file in files:
                file_path = Path(file.path)
                if file_path not in self.selected_files:
                    self.selected_files.append(file_path)
                    new_paths.append(file_path)
            if new_paths:
                await asyncio.to_thread(lambda: [self.ffmpeg_service.safe_probe(str(p)) for p in new_paths])
            
            self._update_file_list()
            self._update_process_button()
    
    async def _on_select_folder(self, e: Optional[ft.ControlEvent] = None) -> None:
        """选择文件夹按钮点击事件。"""
        folder_path = await get_directory_path(self._page, dialog_title="选择包含视频文件的文件夹")
        if folder_path:
            import asyncio
            folder = Path(folder_path)
            video_extensions = {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm"}
            new_paths = []
            # 查找所有视频文件
            for ext in video_extensions:
                for video_file in folder.glob(f"*{ext}"):
                    if video_file.is_file() and video_file not in self.selected_files:
                        self.selected_files.append(video_file)
                        new_paths.append(video_file)
            if new_paths:
                await asyncio.to_thread(lambda: [self.ffmpeg_service.safe_probe(str(p)) for p in new_paths])
            
            self._update_file_list()
            self._update_process_button()
            
            if not self.selected_files:
                self._show_snackbar("文件夹中没有找到支持的视频文件", ft.Colors.ORANGE)
    
    def _on_clear_files(self, e: ft.ControlEvent) -> None:
        """清空文件列表。"""
        self.selected_files.clear()
        self._update_file_list()
        self._update_process_button()
    
    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self._update_process_button()
        if self.is_destroyed:
            return
        
        self.file_list_view.controls.clear()
        
        if not self.selected_files:
            self._init_empty_state()
        else:
            for file_path in self.selected_files:
                try:
                    file_size = file_path.stat().st_size
                    size_str = format_file_size(file_size)
                    
                    # 获取视频信息
                    video_info = self.ffmpeg_service.safe_probe(str(file_path))
                    info_parts = [f"大小: {size_str}"]
                    
                    if video_info:
                        # 获取视频流信息
                        video_stream = next((s for s in video_info['streams'] if s['codec_type'] == 'video'), None)
                        if video_stream:
                            width = video_stream.get('width', '?')
                            height = video_stream.get('height', '?')
                            fps_str = next(
                                (
                                    video_stream.get(k)
                                    for k in ('avg_frame_rate', 'r_frame_rate')
                                    if video_stream.get(k) not in (None, 'N/A', '0/0', '0/1', '0')
                                ),
                                '?/1',
                            )
                            try:
                                fps_parts = str(fps_str).split('/')
                                fps = int(fps_parts[0]) / int(fps_parts[1]) if len(fps_parts) == 2 else float(fps_parts[0])
                                self._file_fps_map[file_path] = fps
                                info_parts.append(f"{width}x{height}")
                                info_parts.append(f"{fps:.2f}fps")
                            except Exception:
                                info_parts.append(f"{width}x{height}")
                        
                        # 获取时长
                        duration = video_info.get('format', {}).get('duration')
                        if duration:
                            duration_sec = int(float(duration))
                            mins = duration_sec // 60
                            secs = duration_sec % 60
                            info_parts.append(f"{mins}:{secs:02d}")
                    
                    info_text = " | ".join(info_parts)
                    
                    self.file_list_view.controls.append(
                        ft.Container(
                            content=ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.VIDEO_FILE, size=20, color=ft.Colors.PRIMARY),
                                    ft.Column(
                                        controls=[
                                            ft.Text(
                                                file_path.name,
                                                size=13,
                                                weight=ft.FontWeight.W_500,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                            ),
                                            ft.Text(
                                                info_text,
                                                size=11,
                                                color=ft.Colors.ON_SURFACE_VARIANT,
                                            ),
                                        ],
                                        spacing=2,
                                        expand=True,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.CLOSE,
                                        icon_size=18,
                                        tooltip="移除",
                                        on_click=lambda e, f=file_path: self._remove_file(f),
                                    ),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                            padding=ft.Padding.symmetric(vertical=4, horizontal=4),
                            border_radius=BORDER_RADIUS_MEDIUM,
                            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.PRIMARY),
                        )
                    )
                except Exception as e:
                    logger.error(f"获取文件信息失败 {file_path.name}: {e}")
                    # 出错时仍然显示文件
                    self.file_list_view.controls.append(
                        ft.Container(
                            content=ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.VIDEO_FILE, size=20),
                                    ft.Column(
                                        controls=[
                                            ft.Text(file_path.name, size=13),
                                            ft.Text(
                                                str(file_path.parent),
                                                size=11,
                                                color=ft.Colors.ON_SURFACE_VARIANT,
                                            ),
                                        ],
                                        spacing=2,
                                        expand=True,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.CLOSE,
                                        icon_size=18,
                                        tooltip="移除",
                                        on_click=lambda e, f=file_path: self._remove_file(f),
                                    ),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                            padding=ft.Padding.symmetric(vertical=4, horizontal=4),
                        )
                    )
        
        selected_set = set(self.selected_files)
        for stale in [k for k in list(self._file_fps_map) if k not in selected_set]:
            self._file_fps_map.pop(stale, None)
        if hasattr(self, "multiplier_hint_text"):
            self.multiplier_hint_text.value = self._build_rate_hint_text()
            self.multiplier_hint_text.color = ft.Colors.PRIMARY

        try:
            self._page.update()
        except Exception:
            pass
    
    def _remove_file(self, file_path: Path) -> None:
        """从列表中移除文件。"""
        if file_path in self.selected_files:
            self.selected_files.remove(file_path)
            self._update_file_list()
            self._update_process_button()
    
    def _update_process_button(self) -> None:
        """更新处理按钮状态。"""
        if self.is_destroyed:
            return
        
        try:
            button = self.process_button.content
            button.disabled = not self.selected_files or self.is_processing or self._model_task_active
            self._page.update()
        except Exception:
            pass
    
    def _on_output_mode_change(self, e: ft.ControlEvent) -> None:
        """输出模式变化事件。"""
        is_custom = e.control.value == "custom"
        self.output_dir_field.disabled = not is_custom
        self.browse_output_button.disabled = not is_custom
        try:
            self._page.update()
        except Exception:
            pass
    
    async def _on_browse_output(self, e: Optional[ft.ControlEvent] = None) -> None:
        """浏览输出目录。"""
        folder_path = await get_directory_path(self._page, dialog_title="选择输出目录")
        if folder_path:
            self.output_dir_field.value = folder_path
            self._page.update()
    
    @staticmethod
    def _format_fps_value(fps_val: float) -> str:
        val = float(fps_val)
        return str(int(round(val))) if abs(val - round(val)) < 1e-4 else f"{val:g}"

    def _get_current_target_fps(self) -> float:
        """获取当前指定的目标帧率 (fps)。"""
        mode = self.target_fps_radio.value
        if mode == "custom":
            try:
                return float(self.custom_target_fps_field.value)
            except Exception:
                return 60.0
        return float(mode or 60.0)

    def _get_target_fps_hint(self, target_fps: float) -> str:
        """生成指定帧率模式下的智能预览提示（已选视频时展示实际原帧率与换算倍率）。"""
        fps_label = self._format_fps_value(target_fps)
        detected = [self._file_fps_map[p] for p in self.selected_files if p in self._file_fps_map and self._file_fps_map[p] > 0]
        if len(detected) == 1:
            src_fps = detected[0]
            if abs(src_fps - target_fps) <= 0.05:
                return f"目标 {fps_label} fps · 当前视频已是 {src_fps:.2f} fps（将无损保留原帧）"
            ratio = target_fps / src_fps
            if ratio > 1.0:
                return f"目标 {fps_label} fps · 当前视频 {src_fps:.2f} fps → {fps_label} fps（约 {ratio:.2f}x 插帧）"
            return f"目标 {fps_label} fps · 当前视频 {src_fps:.2f} fps → {fps_label} fps（降帧转换，保持原时长）"
        if len(detected) > 1:
            lo, hi = min(detected), max(detected)
            rng = f"{lo:.2f}" if abs(hi - lo) < 0.05 else f"{lo:.2f}~{hi:.2f}"
            return f"目标 {fps_label} fps · 已选 {len(detected)} 个视频（{rng} fps）将统一转换至 {fps_label} fps"
        return f"目标 {fps_label} fps · 任意原帧率（如 23.976 / 24 / 25 / 30 fps）均可精准直达 {fps_label} fps"

    def _get_multiplier_hint(self, multiplier: float) -> str:
        """获取倍数提示文本。"""
        detected = [self._file_fps_map[p] for p in self.selected_files if p in self._file_fps_map and self._file_fps_map[p] > 0]
        if len(detected) == 1:
            src_fps = detected[0]
            return f"{multiplier:g}x 倍率 · 当前视频 {src_fps:.2f} fps → {src_fps * multiplier:.2f} fps"
        examples = []
        for fps in [24, 25, 30, 60]:
            target = int(fps * multiplier)
            examples.append(f"{fps}→{target}")
        return f"{multiplier:g}x 倍率示例: {', '.join(examples)} fps"

    def _build_rate_hint_text(self) -> str:
        if getattr(self, "_rate_mode", "target_fps") == "target_fps":
            return self._get_target_fps_hint(self._get_current_target_fps())
        return self._get_multiplier_hint(self._get_current_multiplier())

    def _on_rate_mode_change(self, new_mode: str) -> None:
        """切换『指定帧率』与『按倍率』模式。"""
        if new_mode not in ("target_fps", "multiplier") or new_mode == self._rate_mode:
            return
        self._rate_mode = new_mode
        self._set_rate_mode_tab(new_mode)
        self.target_fps_panel.visible = (new_mode == "target_fps")
        self.multiplier_panel.visible = (new_mode == "multiplier")
        self.multiplier_hint_text.value = self._build_rate_hint_text()
        self.multiplier_hint_text.color = ft.Colors.PRIMARY
        self.config_service.set_config_value("video_interpolation_rate_mode", new_mode)
        try:
            self._page.update()
        except Exception:
            pass

    def _on_target_fps_mode_change(self, e: ft.ControlEvent) -> None:
        """指定目标帧率选项变化事件。"""
        mode = e.control.value
        if mode == "custom":
            self.custom_target_fps_field.disabled = False
            target_fps = self._get_current_target_fps()
        else:
            self.custom_target_fps_field.disabled = True
            target_fps = float(mode)
        self.multiplier_hint_text.value = self._get_target_fps_hint(target_fps)
        self.multiplier_hint_text.color = ft.Colors.PRIMARY
        self.config_service.set_config_value("video_interpolation_target_fps", target_fps)
        self.config_service.set_config_value("video_interpolation_target_fps_mode", mode)
        try:
            self._page.update()
        except Exception:
            pass

    def _on_custom_target_fps_change(self, e: ft.ControlEvent) -> None:
        """自定义目标帧率输入变化事件。"""
        raw = (e.control.value or "").strip()
        try:
            target_fps = float(raw)
            if not (1.0 <= target_fps <= 240.0):
                raise ValueError("out of range")
            self.multiplier_hint_text.value = self._get_target_fps_hint(target_fps)
            self.multiplier_hint_text.color = ft.Colors.PRIMARY
            self.config_service.set_config_value("video_interpolation_target_fps", target_fps)
            self.config_service.set_config_value("video_interpolation_target_fps_mode", "custom")
        except ValueError:
            self.multiplier_hint_text.value = "请输入有效的目标帧率 (1 - 240 fps，如 48、59.94、60、120)"
            self.multiplier_hint_text.color = ft.Colors.ERROR
        try:
            self._page.update()
        except Exception:
            pass
    
    def _get_current_multiplier(self) -> float:
        """获取当前选择的倍数。"""
        mode = self.fps_multiplier_radio.value
        if mode == "custom":
            try:
                return float(self.custom_multiplier_field.value)
            except Exception:
                return 2.0
        else:
            return float(mode)
    
    def _on_multiplier_mode_change(self, e: ft.ControlEvent) -> None:
        """插帧倍率模式变化事件。"""
        mode = e.control.value
        
        if mode == "custom":
            # 启用自定义输入
            self.custom_multiplier_field.disabled = False
            multiplier = self._get_current_multiplier()
        else:
            # 禁用自定义输入，使用预设值
            self.custom_multiplier_field.disabled = True
            multiplier = float(mode)
        
        # 更新提示文本
        self.multiplier_hint_text.value = self._get_multiplier_hint(multiplier)
        self.multiplier_hint_text.color = ft.Colors.PRIMARY
        
        # 保存配置
        self.config_service.set_config_value("video_interpolation_multiplier", multiplier)
        self.config_service.set_config_value("video_interpolation_mode", mode)
        
        try:
            self._page.update()
        except Exception:
            pass
    
    def _on_custom_multiplier_change(self, e: ft.ControlEvent) -> None:
        """自定义倍数输入变化事件。"""
        try:
            multiplier = float(e.control.value)
            
            # 验证范围
            if multiplier < 1.0:
                multiplier = 1.0
                self.custom_multiplier_field.value = "1.0"
            elif multiplier > 10.0:
                multiplier = 10.0
                self.custom_multiplier_field.value = "10.0"
            
            # 更新提示文本
            self.multiplier_hint_text.value = self._get_multiplier_hint(multiplier)
            self.multiplier_hint_text.color = ft.Colors.PRIMARY
            
            # 保存配置
            self.config_service.set_config_value("video_interpolation_multiplier", multiplier)
            
            try:
                self._page.update()
            except Exception:
                pass
        except ValueError:
            # 输入无效，显示错误
            self.multiplier_hint_text.value = "请输入有效的数字 (1.0 - 10.0)"
            self.multiplier_hint_text.color = ft.Colors.ERROR
            try:
                self._page.update()
            except Exception:
                pass
    
    def _on_quality_change(self, e: ft.ControlEvent) -> None:
        """输出质量变化事件。"""
        quality = int(e.control.value)
        self.quality_value_text.value = f"CRF: {quality} (推荐18-23，数值越小质量越好)"
        self.config_service.set_config_value("video_interpolation_quality", quality)
        try:
            self._page.update()
        except Exception:
            pass
    
    @model_action
    async def _on_process(self, e: ft.ControlEvent) -> None:
        """开始处理按钮点击事件。"""
        if not self.selected_files:
            self._show_snackbar("请先选择视频文件", ft.Colors.ORANGE)
            return
        
        if not self.interpolator:
            self._show_snackbar("模型未加载", ft.Colors.RED)
            return

        if self._rate_mode == "target_fps":
            if self.target_fps_radio.value == "custom":
                try:
                    tf = float((self.custom_target_fps_field.value or "").strip())
                    if not (1.0 <= tf <= 240.0):
                        raise ValueError
                except ValueError:
                    self._show_snackbar("请输入有效的目标帧率 (1 - 240 fps)", ft.Colors.ORANGE)
                    return
        else:
            if self.fps_multiplier_radio.value == "custom":
                try:
                    mul = float((self.custom_multiplier_field.value or "").strip())
                    if not (1.0 <= mul <= 10.0):
                        raise ValueError
                except ValueError:
                    self._show_snackbar("请输入有效的插帧倍率 (1.0 - 10.0)", ft.Colors.ORANGE)
                    return
        
        # 确定输出目录
        if self.output_mode_radio.value == "custom":
            output_dir = Path(self.output_dir_field.value)
        else:
            output_dir = None  # 保存到源文件目录
        
        if output_dir:
            output_dir.mkdir(parents=True, exist_ok=True)
        
        # 开始处理
        self.is_processing = True
        self.should_cancel = False
        
        button = self.process_button.content
        button.disabled = True
        self.cancel_button.visible = True
        self.progress_bar.visible = True
        self.progress_text.visible = True
        self.current_file_text.visible = True
        self.stage_text.visible = True
        
        try:
            self._page.update()
        except Exception:
            pass
        
        # 在事件循环中处理
        async def _task():
            await self._process_task(self.selected_files[:], output_dir)
        await _task()
    
    def _on_cancel(self, e: ft.ControlEvent) -> None:
        """取消处理。"""
        self.should_cancel = True
        self._show_snackbar("正在取消...", ft.Colors.ORANGE)
    
    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。"""
        if self.is_processing:
            dialog = None

            # 显示确认对话框
            def confirm_exit(confirm_e: ft.ControlEvent) -> None:
                close_dialog(self._page, dialog)
                self.cleanup()
                if self.on_back:
                    self.on_back()
            
            def cancel_exit(cancel_e: ft.ControlEvent) -> None:
                close_dialog(self._page, dialog)
            
            dialog = ft.AlertDialog(
                title=ft.Text("确认退出"),
                content=ft.Text("任务正在进行中，确定要退出吗？这将取消当前任务。"),
                actions=[
                    ft.TextButton("取消", on_click=cancel_exit),
                    ft.TextButton("确定退出", on_click=confirm_exit),
                ],
            )
            
            self._page.show_dialog(dialog)
        else:
            if self.on_back:
                self.on_back()
    
    async def _process_task(self, files: List[Path], output_dir: Optional[Path]) -> None:
        """处理任务。"""
        import asyncio
        success_count = 0
        total_files = len(files)
        self._resource_error = None
        self._task_finished = False
        self._pending_task_progress = None
        self._pending_snackbars: list = []
        
        async def _poll_task():
            while not self._task_finished:
                if self._pending_task_progress is not None:
                    value, text, current_file, stage = self._pending_task_progress
                    self._pending_task_progress = None
                    if not self.is_destroyed:
                        self.progress_bar.value = value
                        self.progress_text.value = text
                        if current_file:
                            self.current_file_text.value = f"当前文件: {current_file}"
                        if stage:
                            self.stage_text.value = stage
                        self.safe_update_controls(
                            self.progress_bar, self.progress_text, self.current_file_text, self.stage_text
                        )
                while self._pending_snackbars:
                    msg, color = self._pending_snackbars.pop(0)
                    self._show_snackbar(msg, color)
                await asyncio.sleep(0.3)
            # Final drain
            if self._pending_task_progress is not None:
                value, text, current_file, stage = self._pending_task_progress
                self._pending_task_progress = None
                if not self.is_destroyed:
                    self.progress_bar.value = value
                    self.progress_text.value = text
                    if current_file:
                        self.current_file_text.value = f"当前文件: {current_file}"
                    if stage:
                        self.stage_text.value = stage
                    self.safe_update_controls(
                        self.progress_bar, self.progress_text, self.current_file_text, self.stage_text
                    )
            while self._pending_snackbars:
                msg, color = self._pending_snackbars.pop(0)
                self._show_snackbar(msg, color)
        
        def _do_process():
            nonlocal success_count
            use_target_fps = (self._rate_mode == "target_fps")
            target_fps_val = self._get_current_target_fps() if use_target_fps else None
            multiplier = self._get_current_multiplier()
            quality = int(self.quality_slider.value)
            output_format = self.output_format_dropdown.value
            
            for idx, input_path in enumerate(files, 1):
                if self.should_cancel or self._left_tool:
                    break
                
                try:
                    progress = (idx - 1) / total_files
                    self._update_progress(
                        progress,
                        f"正在处理 ({idx}/{total_files})",
                        input_path.name,
                        "准备中..."
                    )
                    
                    self._process_single_video(
                        input_path,
                        output_dir,
                        multiplier,
                        quality,
                        output_format,
                        idx,
                        total_files,
                        target_fps=target_fps_val,
                    )
                    
                    success_count += 1
                    
                except InterruptedError:
                    break
                except MemoryError as e:
                    self._resource_error = str(e)
                    self._pending_snackbars.append((str(e), ft.Colors.RED))
                    self._release_sessions()
                    break
                except Exception as e:
                    logger.error(f"处理视频失败 {input_path.name}: {e}")
                    self._pending_snackbars.append((f"处理失败: {input_path.name} · {e}", ft.Colors.RED))
        
        try:
            poll_task = asyncio.create_task(_poll_task())
            await asyncio.to_thread(_do_process)
        finally:
            self._task_finished = True
            await poll_task
            self._on_process_complete(success_count, total_files, output_dir)
    
    def _process_single_video(
        self,
        input_path: Path,
        output_dir: Optional[Path],
        multiplier: float,
        quality: int,
        output_format: str,
        current_idx: int = 1,
        total_count: int = 1,
        target_fps: Optional[float] = None,
    ) -> None:
        """处理单个视频。
        
        Args:
            input_path: 输入视频路径
            output_dir: 输出目录（None表示保存到源文件目录）
            multiplier: 插帧倍率（target_fps 为 None 时生效）
            quality: 输出质量(CRF)
            output_format: 输出格式
            current_idx: 当前文件索引
            total_count: 总文件数
            target_fps: 目标帧率（设置后按目标帧率直接插帧/转换）
        """
        suffix = input_path.suffix if output_format == "same" else f".{output_format}"
        directory = output_dir if output_dir is not None else input_path.parent
        name_tag = f"_{self._format_fps_value(target_fps)}fps" if target_fps is not None else "_interpolated"
        output_path = get_unique_path(
            directory / f"{input_path.stem}{name_tag}{suffix}",
            add_sequence=self.config_service.get_config_value("output_add_sequence", False),
        )

        use_scdet = bool(self.scene_detect_switch.value)
        t_clip_start = time.perf_counter()

        def cancelled():
            return self.should_cancel or self._left_tool

        def transform(frames, output_fps):
            if target_fps is None and multiplier == 1:
                yield from frames
            else:
                yield from self.interpolator.interpolate_video_frames(
                    frames, output_fps, cancelled=cancelled, scene_detect=use_scdet
                )

        def progress(count, total):
            fraction = min(count / total, .99) if total else 0
            elapsed = max(1e-3, time.perf_counter() - t_clip_start)
            fps_now = count / elapsed
            eta_part = ""
            if total and count < total and fps_now > 0.1:
                eta_s = int(round((total - count) / fps_now))
                eta_part = f" · 剩余约 {eta_s}s"
            self._update_progress(
                (current_idx - 1 + fraction) / total_count,
                f"正在处理 ({current_idx}/{total_count})",
                input_path.name,
                f"已输出 {count}/{total or '…'} 帧 · {fps_now:.1f} FPS{eta_part}",
            )

        self._update_progress((current_idx - 1) / total_count,
                              f"正在处理 ({current_idx}/{total_count})", input_path.name, "准备视频解码和编码…")
        process_video_frames(
            self.ffmpeg_service, input_path, output_path, transform,
            fps_multiplier=multiplier,
            target_fps=target_fps,
            crf=quality,
            deinterlace=True,
            use_gpu=self.config_service.get_config_value("gpu_acceleration", True),
            progress=progress, cancelled=cancelled,
        )

    def _update_progress(self, value: float, text: str, current_file: str = "", stage: str = "") -> None:
        """更新进度显示（线程安全：仅设置待更新数据，由轮询协程应用到UI）。
        
        Args:
            value: 进度值 (0.0-1.0)
            text: 进度文本
            current_file: 当前处理的文件名
            stage: 当前阶段描述
        """
        if self.is_destroyed:
            return
        
        self._pending_task_progress = (value, text, current_file, stage)
    
    def _on_process_complete(self, success_count: int, total: int, output_dir: Optional[Path]) -> None:
        """处理完成回调。"""
        self.is_processing = False
        if self.is_destroyed or self._left_tool:
            return
        self.progress_bar.value = 1.0
        
        if self.should_cancel:
            self.progress_text.value = f"处理已取消 - 已完成: {success_count}/{total}"
            self.stage_text.value = ""
        elif self._resource_error:
            self.progress_text.value = self._resource_error
            self.stage_text.value = f"已停止任务 · 已完成 {success_count}/{total}"
        elif success_count < total:
            self.progress_text.value = f"插帧完成 · 成功 {success_count}/{total}，失败 {total - success_count}"
            self.stage_text.value = "请查看失败提示"
        else:
            self.progress_text.value = f"处理完成 - 成功: {success_count}/{total}"
            self.stage_text.value = "所有文件处理完成"
        
        button = self.process_button.content
        button.disabled = False
        self.cancel_button.visible = False
        
        if self._attached:
            try:
                self._page.update()
            except Exception:
                pass
        
        if self.should_cancel:
            self._show_snackbar(f"处理已取消，已完成 {success_count} 个文件", ft.Colors.ORANGE)
        elif success_count < total:
            self._show_snackbar(self.progress_text.value, ft.Colors.ERROR)
        elif output_dir is None:
            self._show_snackbar(
                f"插帧完成! 成功处理 {success_count} 个文件，保存在源文件目录",
                ft.Colors.GREEN
            )
        else:
            self._show_snackbar(
                f"插帧完成! 成功处理 {success_count} 个文件，保存到: {output_dir}",
                ft.Colors.GREEN
            )
    
    def _show_snackbar(self, message: str, color: str) -> None:
        """显示提示消息。"""
        if self.is_destroyed or not self._page:
            return
        
        try:
            snackbar = ft.SnackBar(
                content=ft.Text(message),
                bgcolor=color,
                duration=3000,
            )
            self._page.show_dialog(snackbar)
        except Exception:
            pass
    
    def add_files(self, files: list) -> None:
        """从拖放添加文件。"""
        added_count = 0
        skipped_count = 0
        all_files = []
        for path in files:
            if path.is_dir():
                for item in path.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(path)
        
        for path in all_files:
            if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
                skipped_count += 1
                continue
            if path not in self.selected_files:
                self.selected_files.append(path)
                added_count += 1
        
        if added_count > 0:
            self._update_file_list()
            self._update_process_button()
            self._show_snackbar(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        elif skipped_count > 0:
            self._show_snackbar("视频插帧不支持该格式", ft.Colors.ORANGE)
        self._page.update()
    
    def _release_sessions(self):
        if self.interpolator is not None:
            self.interpolator.unload_model()
            self.interpolator = None

    async def prepare_models(self):
        import asyncio
        if self.interpolator is None:
            self.show_model_progress("正在加载模型与初始化显卡加速（首次运行需编译着色器，请稍候）…")
            self.interpolator = FrameInterpolationService(model_name=self.current_model_key, config_service=self.config_service)
            await asyncio.to_thread(self.interpolator.load_model, self._get_model_path())
            await asyncio.to_thread(self.interpolator.warmup)

    def _dispose_tool(self) -> None:
        """清理资源。"""
        logger.info("清理视频插帧视图...")
        self.is_destroyed = True
        
        if self.is_processing:
            self.should_cancel = True
        
        # 清理文件列表
        if hasattr(self, 'selected_files'):
            self.selected_files.clear()
        
        if self.interpolator:
            self.interpolator.unload_model()
            self.interpolator = None
        
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        
        gc.collect()
        logger.info("✓ 视频插帧视图已清理")
