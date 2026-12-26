# -*- coding: utf-8 -*-
"""视频增强视图模块。

提供视频超分辨率增强功能的用户界面。
"""

import gc
import time
from pathlib import Path
from typing import Callable, List, Optional, Union
from utils import logger

import flet as ft
from components.surface import SurfaceContainer
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import FileWorkspaceColumn
from components.workspace_ui import workspace_dropdown, workspace_text_field

from components.workspace_ui import batch_file_workspace, tool_header

from constants import (
    IMAGE_ENHANCE_MODELS,
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from constants.model_config import ImageEnhanceModelInfo
from services import ConfigService, FFmpegService
from services.anime4k_service import Anime4KEnhancer
from services.image_service import ImageEnhancer
from services.video_frames import process_video_frames
from utils import format_file_size, get_unique_path
from utils.file_utils import pick_files, get_directory_path
from utils.lifecycle import close_dialog
from views.media.ffmpeg_install_view import FFmpegInstallView

DEFAULT_VIDEO_ENHANCE_MODEL_KEY = "realesr-general-x4v3"

ANIME4K_MODEL_INFO = ImageEnhanceModelInfo(
    name="anime4k_fast",
    display_name="Anime4K 实时边缘锐化超分",
    url="",
    size_mb=0,
    quality="边缘抗锯齿与防振铃自适应锐化",
    performance="免下载 · 实时帧率高速输出",
    filename="",
    version="anime4k",
    scale=2,
    min_scale=1.0,
    max_scale=4.0,
    support_custom_scale=True,
)


def _get_video_enhance_model_info(key: str) -> ImageEnhanceModelInfo:
    if key == "anime4k_fast":
        return ANIME4K_MODEL_INFO
    return IMAGE_ENHANCE_MODELS[key]

class VideoEnhanceView(ModelToolView):
    """视频增强视图类。
    
    提供视频超分辨率增强功能，包括："""
    
    SUPPORTED_EXTENSIONS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v', '.mpeg', '.mpg'}
    
    """
    - 单文件和批量处理
    - Real-ESRGAN 模型增强
    - 自动下载ONNX模型
    - 处理进度显示
    - GPU加速支持
    - 支持多种视频格式
    """

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化视频增强视图。
        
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
        self.enhancer: Optional[Union[ImageEnhancer, Anime4KEnhancer]] = None
        self.is_processing: bool = False
        self.should_cancel: bool = False
        self.is_destroyed: bool = False  # 视图是否已被销毁
        
        # 当前选择的模型（视频场景默认优先轻量高速 V3 模型）
        saved_model_key = self.config_service.get_config_value("video_enhance_model_key", DEFAULT_VIDEO_ENHANCE_MODEL_KEY)
        if saved_model_key != "anime4k_fast" and saved_model_key not in IMAGE_ENHANCE_MODELS:
            saved_model_key = DEFAULT_VIDEO_ENHANCE_MODEL_KEY
        self.current_model_key: str = saved_model_key
        self.current_model: ImageEnhanceModelInfo = _get_video_enhance_model_info(self.current_model_key)
        
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 标记UI是否已构建
        self._ui_built: bool = False
        
        # 待处理的拖放文件（UI构建完成前收到的文件）
        self._pending_files: List[Path] = []
        
        # 直接构建UI
        self._build_ui()
        self._ui_built = True
        attach_model_management(self, "enhance")
        if hasattr(self, "_model_selectors"):
            self._model_selectors.extend([self.scale_slider, self.quality_slider, self.output_format_dropdown,
                                          self.output_mode_radio, self.custom_output_dir, self.browse_output_button])
    
    def _get_model_path(self) -> Path:
        """获取当前选择的模型文件路径。
        
        Returns:
            模型文件路径
        """
        data_dir = self.config_service.get_data_dir()
        models_dir = data_dir / "models" / "image_enhance" / self.current_model.version
        return models_dir / self.current_model.filename
    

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
                tool_name="视频增强"
            )
            return
        
        # 顶部：标题和返回按钮
        header: ft.Row = tool_header('视频增强', "", self._on_back_click)
        
        # 文件选择区域
        self.file_list_view: ft.Column = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            spacing=PADDING_MEDIUM // 2,
            scroll=ft.ScrollMode.ADAPTIVE,
        )
        
        file_select_area: ft.Column = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("选择视频:", size=14, weight=ft.FontWeight.W_500),
                        ft.Button(
                            "选择文件",
                            icon=ft.Icons.FILE_UPLOAD,
                            on_click=self._on_select_files,
                        ),
                        ft.Button(
                            "选择文件夹",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=self._on_select_folder,
                        ),
                        ft.TextButton(
                            "清空列表",
                            icon=ft.Icons.CLEAR_ALL,
                            on_click=self._on_clear_files,
                        ),
                    ],
                    spacing=PADDING_MEDIUM,
                ),
                # 支持格式说明
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(
                                        f"支持格式: MP4, MKV, MOV, AVI, WebM 等 | 将放大 {self.current_model.scale}x | 适合提升视频画质",
                                        size=12,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                ],
                                spacing=8,
                            ),
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=ft.Colors.ORANGE),
                                    ft.Text(
                                        "GPU编码器限制：输出分辨率超过4096x4096时将自动使用CPU编码（较慢）。建议调低放大倍率",
                                        size=11,
                                        color=ft.Colors.ORANGE,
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
                    expand=True,
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=BORDER_RADIUS_MEDIUM,
                    padding=PADDING_MEDIUM,
                ),
            ],
            spacing=PADDING_MEDIUM,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        
        # 模型选择下拉框（优先展示针对视频流高速优化的引擎与模型）
        video_priority_options = [
            ("realesr-general-x4v3", f"均衡高速 · General V3 ({IMAGE_ENHANCE_MODELS['realesr-general-x4v3'].size_mb}MB)"),
            ("realesr-animevideov3", f"极速视频 · Video V3 ({IMAGE_ENHANCE_MODELS['realesr-animevideov3'].size_mb}MB)"),
            ("anime4k_fast", "实时引擎 · Anime4K 超分 (免下载)"),
            ("RealESRGAN_x4plus", f"精修画质 · Real-ESRGAN x4plus ({IMAGE_ENHANCE_MODELS['RealESRGAN_x4plus'].size_mb}MB)"),
        ]
        seen_keys = {k for k, _ in video_priority_options}
        model_options = [
            ft.dropdown.Option(key=key, text=label)
            for key, label in video_priority_options
        ]
        model_options.extend(
            ft.dropdown.Option(key=key, text=f"{model.display_name} ({model.size_mb}MB)")
            for key, model in IMAGE_ENHANCE_MODELS.items() if key not in seen_keys
        )

        self.model_selector: ft.Dropdown = workspace_dropdown(
            options=model_options,
            value=self.current_model_key,
            label="选择增强引擎 / 模型",
            hint_text="选择视频增强模型",
            on_select=self._on_model_select_change,
            dense=True,
            text_size=13,
        )
        
        # 模型信息显示
        self.model_info_text: ft.Text = ft.Text(
            f"默认倍率: {self.current_model.scale}x | {self.current_model.quality} | {self.current_model.performance}",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 放大倍率设置（视频默认 2.0x 兼顾清晰度与硬件编码吞吐）
        default_vid_scale = 2.0 if self.current_model.max_scale >= 2.0 else float(self.current_model.scale)
        saved_scale = float(self.config_service.get_config_value("video_enhance_scale", default_vid_scale))
        saved_scale = max(self.current_model.min_scale, min(self.current_model.max_scale, saved_scale))
        self.scale_slider: ft.Slider = ft.Slider(
            min=self.current_model.min_scale,
            max=self.current_model.max_scale,
            divisions=int((self.current_model.max_scale - self.current_model.min_scale) * 10),
            value=saved_scale,
            label="{value}x",
            on_change=self._on_scale_change,
        )
        
        self.scale_value_text: ft.Text = ft.Text(
            f"{saved_scale:.1f}x",
            size=13,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.PRIMARY,
        )
        
        scale_control: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("放大倍率:", size=13, weight=ft.FontWeight.W_500),
                            self.scale_value_text,
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    self.scale_slider,

                ],
                spacing=PADDING_SMALL // 2,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.PRIMARY),
        )
        
        # 视频输出设置
        saved_quality = self.config_service.get_config_value("video_enhance_output_quality", 23)
        self.quality_slider: ft.Slider = ft.Slider(
            min=18,
            max=30,
            divisions=12,
            value=saved_quality,
            label="CRF: {value}",
            on_change=self._on_quality_change,
        )
        
        self.quality_value_text: ft.Text = ft.Text(
            f"CRF: {saved_quality} (数值越小质量越好)",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 输出格式选择
        self.output_format_dropdown: ft.Dropdown = workspace_dropdown(
            options=[
                ft.dropdown.Option("same", "保持原格式"),
                ft.dropdown.Option("mp4", "MP4 (H.264)"),
                ft.dropdown.Option("mkv", "MKV (H.264)"),
                ft.dropdown.Option("webm", "WebM (VP9)"),
            ],
            value="same",
            label="输出格式",
            width=200,
        )
        
        video_params: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("视频输出参数:", size=13, weight=ft.FontWeight.W_500),
                    ft.Container(height=PADDING_SMALL // 2),
                    
                    # 输出质量
                    ft.Text("输出质量 (CRF):", size=12),
                    self.quality_slider,
                    self.quality_value_text,
                    
                    ft.Container(height=PADDING_SMALL),
                    
                    # 输出格式
                    self.output_format_dropdown,
                ],
                spacing=PADDING_SMALL // 2,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 处理选项
        self.output_mode_radio: ft.RadioGroup = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="new", label="保存为新文件（添加后缀 _enhanced）"),
                    ft.Radio(value="custom", label="自定义输出目录"),
                ],
                spacing=PADDING_MEDIUM // 2,
            ),
            value="new",
            on_change=self._on_output_mode_change,
        )
        
        self.custom_output_dir: ft.TextField = workspace_text_field(
            label="输出目录",
            value=str(self.config_service.get_data_dir() / "video_enhanced"),
            disabled=True,
            expand=True,
        )
        
        self.browse_output_button: ft.IconButton = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=self._on_browse_output,
            disabled=True,
        )
        
        process_options: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.model_selector,
                    ft.Container(height=PADDING_SMALL),
                    scale_control,
                    ft.Container(height=PADDING_SMALL),
                    video_params,
                    ft.Container(height=PADDING_SMALL),
                    self.output_mode_radio,
                    ft.Row(
                        controls=[
                            self.custom_output_dir,
                            self.browse_output_button,
                        ],
                        spacing=PADDING_MEDIUM // 2,
                    ),
                ],
                spacing=PADDING_MEDIUM // 2,
                scroll=ft.ScrollMode.AUTO,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 左右分栏布局
        main_content: ft.Row = ft.Row(
            controls=[
                ft.Container(
                    content=file_select_area,
                    expand=3,
                    height=380,
                ),
                ft.Container(
                    content=process_options,
                    expand=2,
                    height=380,
                ),
            ],
            spacing=PADDING_LARGE,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        
        # 进度显示
        self.progress_bar: ft.ProgressBar = ft.ProgressBar(value=0, visible=False)
        self.progress_text: ft.Text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, visible=False)
        
        progress_container: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.progress_bar,
                    self.progress_text,
                ],
                spacing=PADDING_MEDIUM // 2,
            ),
        )
        
        # 底部大按钮
        self.process_button: ft.Container = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.AUTO_AWESOME, size=24),
                        ft.Text("开始增强", size=18, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_MEDIUM,
                ),
                on_click=self._on_process,
                disabled=True,
                style=ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=PADDING_LARGE * 2, vertical=PADDING_LARGE),
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            alignment=ft.Alignment.CENTER,
        )
        
        # 取消按钮
        self.cancel_button: ft.Container = ft.Container(
            content=ft.OutlinedButton(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.CANCEL, size=20),
                        ft.Text("取消处理", size=14),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_SMALL,
                ),
                on_click=self._on_cancel,
                style=ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=PADDING_LARGE, vertical=PADDING_MEDIUM),
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            alignment=ft.Alignment.CENTER,
            visible=False,
        )
        
        # 可滚动内容区域
        self.content = batch_file_workspace(
            header, file_select_area, self.file_list_view, [process_options],
            self.process_button, status=ft.Column([progress_container, self.cancel_button], spacing=4),
            options_width=440,
        )
        
        # 初始化文件列表
        self._update_file_list()

    def _on_ffmpeg_installed(self) -> None:
        """FFmpeg 安装完成回调：重建视频增强主界面并绑定模型管理。"""
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self._build_ui()
        attach_model_management(self, "enhance")
        if hasattr(self, "_model_selectors"):
            self._model_selectors.extend([
                self.scale_slider, self.quality_slider, self.output_format_dropdown,
                self.output_mode_radio, self.custom_output_dir, self.browse_output_button,
            ])
        self._process_pending_files()
        try:
            self._page.update()
        except Exception:
            pass
        
    def _on_back_click(self, e: ft.ControlEvent = None) -> None:
        """返回按钮点击事件。"""
        # 检查是否有任务正在运行
        if self.is_processing:
            dialog = None

            # 显示确认对话框
            def confirm_exit(confirm_e: ft.ControlEvent) -> None:
                close_dialog(self._page, dialog)
                
                # 清理资源并取消任务
                self.cleanup()
                
                # 返回
                if self.on_back:
                    self.on_back()
            
            def cancel_exit(cancel_e: ft.ControlEvent) -> None:
                close_dialog(self._page, dialog)
            
            dialog = ft.AlertDialog(
                modal=True,
                title=ft.Text("确认退出"),
                content=ft.Text(
                    "视频增强任务正在进行中，退出将取消任务。是否确认退出？",
                    size=14
                ),
                actions=[
                    ft.TextButton("继续处理", on_click=cancel_exit),
                    ft.Button(
                        "退出并取消",
                        icon=ft.Icons.EXIT_TO_APP,
                        on_click=confirm_exit
                    ),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            
            self._page.show_dialog(dialog)
        else:
            # 没有任务在运行，直接返回
            if self.on_back:
                self.on_back()
    
    def _on_model_select_change(self, e: ft.ControlEvent) -> None:
        key = e.control.value
        if key != self.current_model_key:
            self.release_models()
            self._switch_model(key)

    def _switch_model(self, new_model_key: str) -> None:
        """切换到新模型。"""
        if self.enhancer:
            self.enhancer.unload_model()
            self.enhancer = None
            gc.collect()
        
        self.current_model_key = new_model_key
        self.current_model = _get_video_enhance_model_info(new_model_key)
        self.config_service.set_config_value("video_enhance_model_key", new_model_key)
        
        self.model_info_text.value = f"默认倍率: {self.current_model.scale}x | {self.current_model.quality} | {self.current_model.performance}"
        
        # 更新倍率滑块范围（保留当前合理视频倍率，默认推荐 2.0x）
        self.scale_slider.min = self.current_model.min_scale
        self.scale_slider.max = self.current_model.max_scale
        self.scale_slider.divisions = int((self.current_model.max_scale - self.current_model.min_scale) * 10)
        cur_val = float(self.scale_slider.value or 2.0)
        next_scale = max(self.current_model.min_scale, min(self.current_model.max_scale, cur_val))
        self.scale_slider.value = next_scale
        self.scale_value_text.value = f"{next_scale:.1f}x"
        self.config_service.set_config_value("video_enhance_scale", next_scale)
        self.scale_slider.update()
        self.scale_value_text.update()
        
        self._update_process_button()
        self._update_file_list()
        self._show_snackbar(f"已切换到: {self.current_model.display_name}", ft.Colors.GREEN)

    def _on_scale_change(self, e: ft.ControlEvent) -> None:
        """放大倍率滑块变化事件。"""
        scale = self.scale_slider.value
        self.scale_value_text.value = f"{scale:.1f}x"
        self.scale_value_text.update()
        
        # 保存到配置
        self.config_service.set_config_value("video_enhance_scale", scale)
        
        # 如果模型已加载，更新增强器的倍率
        if self.enhancer:
            self.enhancer.set_scale(scale)
        
        # 更新文件列表显示
        self._update_file_list()
    
    def _on_quality_change(self, e: ft.ControlEvent) -> None:
        """输出质量滑块变化事件。"""
        quality = int(self.quality_slider.value)
        self.quality_value_text.value = f"CRF: {quality} (数值越小质量越好)"
        self.quality_value_text.update()
        self.config_service.set_config_value("video_enhance_output_quality", quality)

    async def _on_select_files(self, e: ft.ControlEvent) -> None:
        """选择文件按钮点击事件。"""
        result = await pick_files(
            self._page,
            dialog_title="选择视频文件",
            allowed_extensions=["mp4", "mkv", "mov", "avi", "wmv", "flv", "webm", "m4v", "3gp", "ts", "m2ts"],
            allow_multiple=True,
        )
        if result:
            import asyncio
            new_paths = []
            for file in result:
                file_path = Path(file.path)
                if file_path not in self.selected_files:
                    self.selected_files.append(file_path)
                    new_paths.append(file_path)
            if new_paths:
                await asyncio.to_thread(lambda: [self.ffmpeg_service.safe_probe(str(p)) for p in new_paths])
            
            self._update_file_list()
            self._update_process_button()
    
    async def _on_select_folder(self, e: ft.ControlEvent) -> None:
        """选择文件夹按钮点击事件。"""
        result = await get_directory_path(self._page, dialog_title="选择包含视频的文件夹")
        if result:
            import asyncio
            folder_path = Path(result)
            video_extensions = {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm", ".m4v", ".3gp", ".ts", ".m2ts"}
            new_paths = []
            for file_path in folder_path.rglob("*"):
                if file_path.is_file() and file_path.suffix.lower() in video_extensions:
                    if file_path not in self.selected_files:
                        self.selected_files.append(file_path)
                        new_paths.append(file_path)
            if new_paths:
                await asyncio.to_thread(lambda: [self.ffmpeg_service.safe_probe(str(p)) for p in new_paths])
            
            self._update_file_list()
            self._update_process_button()
            
            if self.selected_files:
                self._show_snackbar(f"已添加 {len(self.selected_files)} 个文件", ft.Colors.GREEN)
    
    def _on_clear_files(self, e: ft.ControlEvent) -> None:
        """清空文件列表按钮点击事件。"""
        self.selected_files.clear()
        self._update_file_list()
        self._update_process_button()
    
    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self._update_process_button()
        if self.is_destroyed:
            return  # 视图已销毁，不更新UI
        
        self.file_list_view.controls.clear()
        
        if not self.selected_files:
            self.file_list_view.controls.append(
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Icon(ft.Icons.MOVIE_OUTLINED, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("未选择文件", color=ft.Colors.ON_SURFACE_VARIANT, size=14),
                            ft.Text("点击选择按钮或点击此处选择视频", color=ft.Colors.ON_SURFACE_VARIANT, size=12),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=PADDING_MEDIUM // 2,
                    ),
                    height=280,
                    alignment=ft.Alignment.CENTER,
                    on_click=self._on_select_files,
                    tooltip="点击选择视频",
                )
            )
        else:
            for i, file_path in enumerate(self.selected_files):
                try:
                    file_size = file_path.stat().st_size
                    size_str = format_file_size(file_size)
                    
                    # 获取视频信息
                    video_info = self.ffmpeg_service.safe_probe(str(file_path))
                    info_text = f"大小: {size_str}"
                    
                    if video_info:
                        # 获取视频流信息
                        video_stream = None
                        for stream in video_info.get('streams', []):
                            if stream.get('codec_type') == 'video':
                                video_stream = stream
                                break
                        
                        if video_stream:
                            width = video_stream.get('width', 0)
                            height = video_stream.get('height', 0)
                            current_scale = self.scale_slider.value
                            enhanced_width = int(width * current_scale)
                            enhanced_height = int(height * current_scale)
                            info_text = f"{width}×{height} → {enhanced_width}×{enhanced_height} ({current_scale:.1f}x) · {size_str}"
                    
                    icon_color = ft.Colors.PRIMARY
                except Exception:
                    info_text = "无法读取文件信息"
                    icon_color = ft.Colors.RED
                
                file_item: ft.Container = ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.MOVIE, size=20, color=icon_color),
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        file_path.name,
                                        size=13,
                                        weight=ft.FontWeight.W_500,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Text(info_text, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=16,
                                tooltip="移除",
                                on_click=lambda e, idx=i: self._on_remove_file(idx),
                            ),
                        ],
                        spacing=PADDING_MEDIUM // 2,
                    ),
                    padding=PADDING_MEDIUM // 2,
                    border_radius=BORDER_RADIUS_MEDIUM,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER,
                )
                
                self.file_list_view.controls.append(file_item)
        
        try:
            self.file_list_view.update()
        except Exception:
            pass
    
    def _on_remove_file(self, index: int) -> None:
        """移除文件列表中的文件。"""
        if 0 <= index < len(self.selected_files):
            self.selected_files.pop(index)
            self._update_file_list()
            self._update_process_button()
    
    def _on_output_mode_change(self, e: ft.ControlEvent) -> None:
        """输出模式改变事件。"""
        is_custom = self.output_mode_radio.value == "custom"
        self.custom_output_dir.disabled = not is_custom
        self.browse_output_button.disabled = not is_custom
        self.custom_output_dir.update()
        self.browse_output_button.update()
    
    async def _on_browse_output(self, e: ft.ControlEvent) -> None:
        """浏览输出目录按钮点击事件。"""
        result = await get_directory_path(self._page, dialog_title="选择输出目录")
        if result:
            self.custom_output_dir.value = result
            self.custom_output_dir.update()
    
    def _update_process_button(self) -> None:
        """更新处理按钮状态。"""
        if self.is_destroyed:
            return  # 视图已销毁，不更新UI
        
        try:
            button = self.process_button.content
            button.disabled = not self.selected_files or self.is_processing or self._model_task_active
            self.process_button.update()
        except Exception:
            pass
    
    def _on_cancel(self, e: ft.ControlEvent) -> None:
        """取消处理按钮点击事件。"""
        self.should_cancel = True
        enhancer = self.enhancer
        if enhancer is not None:
            enhancer.request_cancel()
        self._pending_progress = None
        
        # 立即更新UI状态
        self.cancel_button.content.disabled = True  # 禁用取消按钮防止重复点击
        self.progress_text.value = "正在取消，等待推理和编解码安全退出…"
        try:
            self.cancel_button.update()
            self.progress_text.update()
        except Exception:
            pass
        
        self._show_snackbar("正在取消处理，请稍候…", ft.Colors.ORANGE)
    
    @model_action
    async def _on_process(self, e: ft.ControlEvent) -> None:
        """开始处理按钮点击事件。"""
        if not self.selected_files:
            self._show_snackbar("请先选择视频文件", ft.Colors.ORANGE)
            return
        
        if self.current_model_key == "anime4k_fast" and not isinstance(self.enhancer, Anime4KEnhancer):
            self.enhancer = Anime4KEnhancer(scale=self.scale_slider.value)
        elif self.enhancer is not None:
            self.enhancer.set_scale(self.scale_slider.value)

        if not self.enhancer:
            self._show_snackbar("模型未加载，请稍候", ft.Colors.RED)
            return
        
        # 确定输出目录
        if self.output_mode_radio.value == "custom":
            output_dir = Path(self.custom_output_dir.value)
        else:
            output_dir = self.config_service.get_data_dir() / "video_enhanced"
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # 禁用处理按钮并显示进度
        self.is_processing = True
        self.should_cancel = False
        button = self.process_button.content
        button.disabled = True
        self.cancel_button.content.disabled = False
        self.cancel_button.visible = True
        self.progress_bar.visible = True
        self.progress_text.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "准备处理..."
        
        try:
            self._page.update()
        except Exception:
            pass
        
        self._current_output_dir = output_dir
        await self._process_task_async()
    
    async def _process_task_async(self) -> None:
        """异步处理视频任务。"""
        import asyncio
        
        output_dir = self._current_output_dir
        self._pending_progress = None
        self._resource_error = None
        self._last_file_error = None
        total_files = len(self.selected_files)
        files_snapshot = list(self.selected_files)
        
        def _do_process():
            enhancer = self.enhancer
            enhancer.begin_video_task()
            try:
                return _process_files()
            finally:
                enhancer.finish_video_task()

        def _process_files():
            success_count = 0
            
            for file_idx, file_path in enumerate(files_snapshot):
                if self.should_cancel or self._left_tool:
                    self._update_progress(0, "处理已取消")
                    break
                
                try:
                    self._update_progress(
                        file_idx / total_files,
                        f"正在处理: {file_path.name} ({file_idx+1}/{total_files})"
                    )
                    
                    # 处理单个视频
                    success = self._process_single_video(file_path, output_dir, file_idx, total_files)
                    
                    if success:
                        success_count += 1
                    
                except MemoryError as ex:
                    self._resource_error = str(ex)
                    self._release_sessions()
                    break
                except Exception as ex:
                    self._last_file_error = str(ex)
                    logger.error(f"处理失败 {file_path.name}: {ex}")
            
            return success_count
        
        process_future = asyncio.ensure_future(asyncio.to_thread(_do_process))
        
        # 轮询进度并更新UI
        last_progress = None
        while not process_future.done():
            await asyncio.sleep(0.3)
            if self._pending_progress and self._pending_progress != last_progress and not self._left_tool and not self.should_cancel:
                value, text = self._pending_progress
                last_progress = (value, text)
                self.progress_bar.value = value
                self.progress_text.value = text
                self.safe_update_controls(self.progress_bar, self.progress_text)
        
        try:
            success_count = await process_future
        except Exception as ex:
            logger.error(f"处理任务异常: {ex}")
            success_count = 0
        
        # 处理完成
        self._on_process_complete(success_count, total_files, output_dir)
    
    def _process_single_video(self, input_path: Path, output_dir: Path, file_idx: int, total_files: int) -> bool:
        """流式解码、超分和编码，保留源文件的音轨。"""
        output_format = self.output_format_dropdown.value
        suffix = input_path.suffix if output_format == "same" else f".{output_format}"
        directory = input_path.parent if self.output_mode_radio.value == "new" else output_dir
        destination = get_unique_path(directory / f"{input_path.stem}_enhanced{suffix}",
                                      add_sequence=self.config_service.get_config_value("output_add_sequence", False))

        t_clip_start = time.perf_counter()

        def cancelled():
            return self.should_cancel or self._left_tool

        def progress(count, total):
            if cancelled():
                raise InterruptedError("已取消视频增强")
            if count == 1 or count % 4 == 0 or (total and count == total):
                fraction = min(count / total, 1) if total else 0
                elapsed = max(1e-3, time.perf_counter() - t_clip_start)
                fps_now = count / elapsed
                eta_part = ""
                if total and count < total and fps_now > 0.05:
                    eta_s = int(round((total - count) / fps_now))
                    eta_part = f" · 剩余约 {eta_s}s"
                self._update_progress(
                    (file_idx + fraction) / total_files,
                    f"[{file_idx+1}/{total_files}] 帧 {count}/{total or '…'} · {fps_now:.1f} FPS{eta_part}",
                )

        try:
            process_video_frames(
                self.ffmpeg_service, input_path, destination,
                lambda frames, fps: self.enhancer.enhance_video_frames(frames, cancelled=cancelled),
                scale=self.enhancer.get_scale(), crf=int(self.quality_slider.value),
                use_gpu=self.config_service.get_config_value("gpu_acceleration", True), progress=progress,
                cancelled=cancelled,
            )
            return True
        except InterruptedError:
            return False
        except Exception as exc:
            from utils import parse_onnx_error
            parsed = parse_onnx_error(exc)
            if isinstance(exc, MemoryError) or parsed["type"] == "gpu_memory":
                raise MemoryError("超分内存或显存不足，已释放模型并停止任务，请降低输入分辨率后重试。") from exc
            if parsed["type"] in ("cuda_not_available", "gpu_not_supported"):
                self._last_file_error = f"{parsed['message']}（若为 V100/P40 等 TCC 计算卡请安装 CUDA_FULL 版本）"
            else:
                self._last_file_error = str(exc)
            logger.error(f"增强失败 {input_path.name}: {exc}")
            return False

    def _update_progress(self, value: float, text: str) -> None:
        """存储进度数据，由轮询协程负责更新UI。"""
        if self.is_destroyed:
            return  # 视图已销毁，不更新UI
        
        self._pending_progress = (value, text)
    
    def _on_process_complete(self, success_count: int, total: int, output_dir: Path) -> None:
        """处理完成回调。"""
        self.is_processing = False
        if self.is_destroyed or self._left_tool:
            logger.info(f"视图已销毁，跳过完成回调（成功: {success_count}/{total}）")
            return  # 视图已销毁，不更新UI
        
        if not self.should_cancel and not self._resource_error and success_count == total:
            self.progress_bar.value = 1.0
        
        if self.should_cancel:
            self.progress_text.value = f"处理已取消! 已完成: {success_count}/{total}"
        elif self._resource_error:
            self.progress_text.value = self._resource_error
        elif success_count < total:
            detail = f"：{self._last_file_error}" if getattr(self, "_last_file_error", None) else ""
            self.progress_text.value = f"增强完成 {success_count}/{total}，失败 {total - success_count} 个文件{detail}"
        else:
            self.progress_text.value = f"处理完成! 成功: {success_count}/{total}"
        
        button = self.process_button.content
        button.disabled = self._model_task_active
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
        elif self.output_mode_radio.value == "new":
            self._show_snackbar(
                f"处理完成! 成功增强 {success_count} 个文件，保存在原文件旁边",
                ft.Colors.GREEN
            )
        else:
            self._show_snackbar(
                f"处理完成! 成功增强 {success_count} 个文件，保存到: {output_dir}",
                ft.Colors.GREEN
            )
    
    def _show_snackbar(self, message: str, color: str) -> None:
        """显示提示消息。"""
        if self.is_destroyed or not self._page:
            logger.debug(f"视图已销毁，跳过snackbar: {message}")
            return  # 视图已销毁或page不存在，不显示消息
        
        try:
            snackbar: ft.SnackBar = ft.SnackBar(
                content=ft.Text(message),
                bgcolor=color,
                duration=3000,
            )
            self._page.show_dialog(snackbar)
        except Exception as e:
            logger.debug(f"显示snackbar失败（可能视图已销毁）: {e}")
    
    def add_files(self, files: list) -> None:
        """从拖放添加文件。"""
        # 如果UI尚未构建完成，保存文件待后续处理
        if not self._ui_built or not hasattr(self, 'file_list_view'):
            self._pending_files.extend(files)
            return
        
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
            self._show_snackbar(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        elif skipped_count > 0:
            self._show_snackbar("视频增强不支持该格式", ft.Colors.ORANGE)
        self._page.update()
    
    def _process_pending_files(self) -> None:
        """处理UI构建完成前收到的待处理文件。"""
        if not self._pending_files:
            return
        
        pending = self._pending_files.copy()
        self._pending_files.clear()
        
        added_count = 0
        all_files = []
        for path in pending:
            if path.is_dir():
                for item in path.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(path)
        
        for path in all_files:
            if path.suffix.lower() in self.SUPPORTED_EXTENSIONS:
                if path not in self.selected_files:
                    self.selected_files.append(path)
                    added_count += 1
        
        if added_count > 0:
            self._update_file_list()
            self._show_snackbar(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        try:
            self._page.update()
        except Exception:
            pass
    
    def _request_active_cancel(self):
        enhancer = self.enhancer
        if enhancer is not None and hasattr(enhancer, "request_cancel"):
            enhancer.request_cancel()

    def _release_sessions(self):
        if self.enhancer is not None:
            self.enhancer.unload_model()
            self.enhancer = None

    async def prepare_models(self):
        import asyncio
        if self.current_model_key == "anime4k_fast":
            if not isinstance(self.enhancer, Anime4KEnhancer):
                self.enhancer = Anime4KEnhancer(scale=self.scale_slider.value)
            else:
                self.enhancer.set_scale(self.scale_slider.value)
            return
        if self.enhancer is None or isinstance(self.enhancer, Anime4KEnhancer):
            from services.image_service import make_image_enhancer
            self.show_model_progress("正在加载模型与初始化显卡加速（首次运行需编译着色器，请稍候）…")
            self.enhancer = await asyncio.to_thread(make_image_enhancer, self.config_service, self._get_model_path(), self.current_model)
            self.enhancer.set_scale(self.scale_slider.value)
            if hasattr(self.enhancer, "warmup"):
                await asyncio.to_thread(self.enhancer.warmup)

    def _dispose_tool(self) -> None:
        """清理资源，停止所有后台任务。"""
        logger.info("开始清理视频增强视图...")
        
        # 标记视图已销毁，防止后台线程更新UI
        self.is_destroyed = True
        
        # 清理文件列表
        if hasattr(self, 'selected_files'):
            self.selected_files.clear()
        
        # 卸载增强模型（使用 unload_model 更彻底地释放内存）
        if hasattr(self, 'enhancer') and self.enhancer:
            if hasattr(self.enhancer, 'unload_model'):
                self.enhancer.unload_model()
            self.enhancer = None
        
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        
        gc.collect()
        logger.info("✓ 视频增强视图已清理")
