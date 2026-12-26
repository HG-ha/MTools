# -*- coding: utf-8 -*-
"""图像增强视图模块。

提供图像超分辨率增强功能的用户界面。
"""

from concurrent.futures import ThreadPoolExecutor
import gc
import time
import webbrowser
from pathlib import Path
from typing import Callable, List, Optional, Dict, Union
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
    DEFAULT_ENHANCE_MODEL_KEY,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_XLARGE,
)
from constants.model_config import ImageEnhanceModelInfo
from services import ConfigService, ImageService
from services.anime4k_service import Anime4KEnhancer
from services.image_service import ImageEnhancer
from utils import format_file_size, get_unique_path
from utils.file_utils import pick_files, get_directory_path

ANIME4K_IMAGE_MODEL_INFO = ImageEnhanceModelInfo(
    name="anime4k_fast",
    display_name="Anime4K 实时边缘锐化超分",
    url="",
    size_mb=0,
    quality="边缘抗锯齿与防振铃自适应锐化",
    performance="免下载 · 毫秒级极速超分",
    filename="",
    version="anime4k",
    scale=2,
    min_scale=1.0,
    max_scale=4.0,
    support_custom_scale=True,
)


def _get_image_enhance_model_info(key: str) -> ImageEnhanceModelInfo:
    if key == "anime4k_fast":
        return ANIME4K_IMAGE_MODEL_INFO
    return IMAGE_ENHANCE_MODELS[key]

class ImageEnhanceView(ModelToolView):
    """图像增强视图类。
    
    提供图像超分辨率增强功能，包括：
    - 单文件和批量处理
    - Real-ESRGAN x4 放大
    - 自动下载ONNX模型
    - 处理进度显示
    - 支持多种图片格式
    """
    
    # 支持的图片格式
    SUPPORTED_EXTENSIONS = {
        '.jpg', '.jpeg', '.jfif', '.png', '.bmp', '.webp', '.tiff'
    }

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化图像增强视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            image_service: 图片服务实例
            on_back: 返回按钮回调函数
        """
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.image_service: ImageService = image_service
        self.on_back: Optional[Callable] = on_back
        
        self.selected_files: List[Path] = []
        self.enhancer: Optional[Union[ImageEnhancer, Anime4KEnhancer]] = None
        self.is_processing: bool = False
        self.should_cancel: bool = False
        self.is_destroyed: bool = False
        
        # 当前选择的模型
        saved_model_key = self.config_service.get_config_value("enhance_model_key", DEFAULT_ENHANCE_MODEL_KEY)
        if saved_model_key != "anime4k_fast" and saved_model_key not in IMAGE_ENHANCE_MODELS:
            saved_model_key = DEFAULT_ENHANCE_MODEL_KEY
        self.current_model_key: str = saved_model_key
        self.current_model: ImageEnhanceModelInfo = _get_image_enhance_model_info(self.current_model_key)
        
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
            self._model_selectors.extend([
                self.scale_slider, self.denoise_slider, self.sharpen_slider,
                self.quality_slider, self.output_mode_radio,
                self.custom_output_dir, self.browse_output_button,
            ])
    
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
        # 顶部：标题和返回按钮
        header: ft.Row = tool_header('图像增强', "", self._on_back_click)
        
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
                        ft.Text("选择图片:", size=14, weight=ft.FontWeight.W_500),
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
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "支持 JPG、PNG、WebP、BMP 和 TIFF",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ],
                        spacing=8,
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
        
        # 模型选择下拉框（覆盖高清照片精修、轻量快速与 Anime4K 毫秒级超分）
        model_options = []
        for key, model in IMAGE_ENHANCE_MODELS.items():
            model_options.append(
                ft.dropdown.Option(key=key, text=f"{model.display_name} ({model.size_mb}MB)")
            )
        model_options.append(
            ft.dropdown.Option(key="anime4k_fast", text="实时引擎 · Anime4K 边缘锐化超分 (免下载)")
        )
        
        self.model_selector: ft.Dropdown = workspace_dropdown(
            options=model_options,
            value=self.current_model_key,
            label="选择增强引擎 / 模型",
            hint_text="选择图像增强模型",
            on_select=self._on_model_select_change,
            dense=True,
            text_size=13,
        )
        
        # 模型信息显示
        self.model_info_text: ft.Text = ft.Text(
            f"放大: {self.current_model.scale}x | {self.current_model.quality} | {self.current_model.performance}",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 模型状态显示

        # 下载按钮
        
        # 加载模型按钮
        
        # 卸载模型按钮
        
        # 删除模型按钮

        # 放大倍率设置
        saved_scale = self.config_service.get_config_value("enhance_scale", self.current_model.scale)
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
        
        # 图像增强参数
        saved_denoise = self.config_service.get_config_value("enhance_denoise_strength", 0)
        self.denoise_slider: ft.Slider = ft.Slider(
            min=0,
            max=100,
            divisions=10,
            value=saved_denoise,
            label="{value}%",
            on_change=self._on_denoise_change,
        )
        
        saved_sharpen = self.config_service.get_config_value("enhance_sharpen_strength", 0)
        self.sharpen_slider: ft.Slider = ft.Slider(
            min=0,
            max=100,
            divisions=10,
            value=saved_sharpen,
            label="{value}%",
            on_change=self._on_sharpen_change,
        )
        
        saved_quality = self.config_service.get_config_value("enhance_output_quality", 95)
        self.quality_slider: ft.Slider = ft.Slider(
            min=60,
            max=100,
            divisions=8,
            value=saved_quality,
            label="{value}%",
            on_change=self._on_quality_change,
        )
        
        enhance_params: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("增强参数:", size=13, weight=ft.FontWeight.W_500),
                    ft.Container(height=PADDING_SMALL // 2),
                    
                    # 降噪强度
                    ft.Text("降噪强度:", size=12),
                    self.denoise_slider,
                    ft.Text("减少图像噪点（0=关闭，推荐20-40）", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                    
                    ft.Container(height=PADDING_SMALL),
                    
                    # 锐化强度
                    ft.Text("锐化强度:", size=12),
                    self.sharpen_slider,
                    ft.Text("增强细节清晰度（0=关闭，推荐10-30）", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                    
                    ft.Container(height=PADDING_SMALL),
                    
                    # 输出质量
                    ft.Text("输出质量:", size=12),
                    self.quality_slider,
                    ft.Text("保存质量（推荐90-95，100=无损）", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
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
            value=str(self.config_service.get_data_dir() / "image_enhanced"),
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
                    enhance_params,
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
                scroll=ft.ScrollMode.AUTO,  # 添加滚动支持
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
                    height=380,  # 保持高度，内部Column可滚动
                ),
            ],
            spacing=PADDING_LARGE,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        
        # 进度显示与取消按钮
        self.progress_bar: ft.ProgressBar = ft.ProgressBar(value=0, visible=False)
        self.progress_text: ft.Text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, visible=False)
        self.cancel_button: ft.Container = ft.Container(
            content=ft.OutlinedButton(
                "取消处理",
                icon=ft.Icons.CANCEL_OUTLINED,
                on_click=self._on_cancel,
            ),
            visible=False,
        )
        
        progress_container: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.progress_bar,
                    ft.Row(
                        controls=[
                            ft.Container(content=self.progress_text, expand=True),
                            self.cancel_button,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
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
        
        # 可滚动内容区域
        self.content = batch_file_workspace(
            header, file_select_area, self.file_list_view, [process_options],
            self.process_button, status=progress_container, options_width=440,
        )
        
        # 初始化文件列表
        self._update_file_list()
        
    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。"""
        if self.is_processing:
            self._on_cancel(e)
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
        self.current_model = _get_image_enhance_model_info(new_model_key)
        self.config_service.set_config_value("enhance_model_key", new_model_key)
        
        self.model_info_text.value = f"放大: {self.current_model.scale}x | {self.current_model.quality} | {self.current_model.performance}"
        
        # 更新倍率滑块范围
        self.scale_slider.min = self.current_model.min_scale
        self.scale_slider.max = self.current_model.max_scale
        self.scale_slider.divisions = int((self.current_model.max_scale - self.current_model.min_scale) * 10)
        # 重置为模型默认倍率
        self.scale_slider.value = self.current_model.scale
        self.scale_value_text.value = f"{self.current_model.scale:.1f}x"
        self.config_service.set_config_value("enhance_scale", self.current_model.scale)
        self.scale_slider.update()
        self.scale_value_text.update()
        
        self._update_process_button()
        self._update_file_list()  # 更新文件列表以显示新的放大倍率
        self._show_snackbar(f"已切换到: {self.current_model.display_name}", ft.Colors.GREEN)

    def _on_scale_change(self, e: ft.ControlEvent) -> None:
        """放大倍率滑块变化事件。"""
        scale = self.scale_slider.value
        self.scale_value_text.value = f"{scale:.1f}x"
        self.scale_value_text.update()
        
        # 保存到配置
        self.config_service.set_config_value("enhance_scale", scale)
        
        # 如果模型已加载，更新增强器的倍率
        if self.enhancer:
            self.enhancer.set_scale(scale)
        
        # 更新文件列表显示（刷新预览尺寸）
        self._update_file_list()
    
    def _on_denoise_change(self, e: ft.ControlEvent) -> None:
        """降噪强度滑块变化事件。"""
        strength = self.denoise_slider.value
        self.config_service.set_config_value("enhance_denoise_strength", strength)
    
    def _on_sharpen_change(self, e: ft.ControlEvent) -> None:
        """锐化强度滑块变化事件。"""
        strength = self.sharpen_slider.value
        self.config_service.set_config_value("enhance_sharpen_strength", strength)
    
    def _on_quality_change(self, e: ft.ControlEvent) -> None:
        """输出质量滑块变化事件。"""
        quality = self.quality_slider.value
        self.config_service.set_config_value("enhance_output_quality", quality)

    async def _on_select_files(self, e: ft.ControlEvent) -> None:
        """选择文件按钮点击事件。"""
        result = await pick_files(self._page,
            dialog_title="选择图片文件",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "bmp", "webp", "tiff"],
            allow_multiple=True,
        )
        
        if result:
            for file in result:
                file_path = Path(file.path)
                if file_path not in self.selected_files:
                    self.selected_files.append(file_path)
            
            self._update_file_list()
            self._update_process_button()
    
    async def _on_select_folder(self, e: ft.ControlEvent) -> None:
        """选择文件夹按钮点击事件。"""
        result = await get_directory_path(self._page, dialog_title="选择包含图片的文件夹")
        
        if result:
            folder_path = Path(result)
            image_extensions = {".jpg", ".jpeg", ".jfif", ".png", ".bmp", ".webp", ".tiff", ".tif"}
            for file_path in folder_path.rglob("*"):
                if file_path.is_file() and file_path.suffix.lower() in image_extensions:
                    if file_path not in self.selected_files:
                        self.selected_files.append(file_path)
            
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
        self.file_list_view.controls.clear()
        
        if not self.selected_files:
            self.file_list_view.controls.append(
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Icon(ft.Icons.IMAGE_OUTLINED, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("未选择文件", color=ft.Colors.ON_SURFACE_VARIANT, size=14),
                            ft.Text("点击选择按钮或点击此处选择图片", color=ft.Colors.ON_SURFACE_VARIANT, size=12),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=PADDING_MEDIUM // 2,
                    ),
                    height=280,
                    alignment=ft.Alignment.CENTER,
                    on_click=self._on_select_files,
                    tooltip="点击选择图片",
                )
            )
        else:
            for i, file_path in enumerate(self.selected_files):
                file_info = self.image_service.get_image_info(file_path)
                
                if 'error' in file_info:
                    info_text = f"错误: {file_info['error']}"
                    icon_color = ft.Colors.RED
                else:
                    size_str = format_file_size(file_info['file_size'])
                    # 计算增强后的大小（使用当前倍率）
                    current_scale = self.scale_slider.value
                    enhanced_width = int(file_info['width'] * current_scale)
                    enhanced_height = int(file_info['height'] * current_scale)
                    info_text = f"{file_info['width']}×{file_info['height']} → {enhanced_width}×{enhanced_height} ({current_scale:.1f}x) · {size_str}"
                    icon_color = ft.Colors.PRIMARY
                
                file_item: ft.Container = ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.IMAGE, size=20, color=icon_color),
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
            return
        button = self.process_button.content
        button.disabled = not self.selected_files or self.is_processing or self._model_task_active
        try:
            self.process_button.update()
        except Exception:
            pass

    def _on_cancel(self, e: ft.ControlEvent) -> None:
        """取消图像增强任务。"""
        self.should_cancel = True
        enhancer = self.enhancer
        if enhancer is not None and hasattr(enhancer, "request_cancel"):
            enhancer.request_cancel()
        self.cancel_button.content.disabled = True
        self.progress_text.value = "正在取消，等待当前图片推理安全退出…"
        try:
            self.cancel_button.update()
            self.progress_text.update()
        except Exception:
            pass
    
    @model_action
    async def _on_process(self, e: ft.ControlEvent) -> None:
        """开始处理按钮点击事件。"""
        if not self.selected_files:
            self._show_snackbar("请先选择图片文件", ft.Colors.ORANGE)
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
            output_dir = self.config_service.get_data_dir() / "image_enhanced"
        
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
        
        # 保存参数供异步任务使用
        self._process_output_dir = output_dir
        self._process_output_mode = self.output_mode_radio.value
        self._process_denoise = int(self.denoise_slider.value)
        self._process_sharpen = int(self.sharpen_slider.value)
        self._process_quality = int(self.quality_slider.value)
        self._process_files = list(self.selected_files)
        
        await self._process_images_task()
    
    async def _process_images_task(self) -> None:
        """异步处理图像增强任务（GPU 推理与后台多线程落盘流水线并行）。"""
        import asyncio
        
        output_dir = self._process_output_dir
        output_mode = self._process_output_mode
        denoise_strength = self._process_denoise
        sharpen_strength = self._process_sharpen
        quality = self._process_quality
        files = self._process_files
        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        
        self._process_finished = False
        self._pending_progress = None
        
        async def _poll_progress():
            while not self._process_finished:
                if self._pending_progress and not self.is_destroyed:
                    vals = self._pending_progress
                    self._pending_progress = None
                    self.progress_bar.value = vals[0]
                    self.progress_text.value = vals[1]
                    self.safe_update_controls(self.progress_bar, self.progress_text)
                await asyncio.sleep(0.25)

        def _cancelled() -> bool:
            return self.should_cancel or self._left_tool

        def _postprocess_and_save(result_img, file_path: Path) -> None:
            from PIL import Image
            import cv2
            import numpy as np

            if denoise_strength > 0 or sharpen_strength > 0:
                has_a = result_img.mode == "RGBA"
                if has_a:
                    rgba_arr = np.array(result_img)
                    alpha_ch = rgba_arr[:, :, 3]
                    bgr_arr = np.ascontiguousarray(rgba_arr[:, :, 2::-1])
                else:
                    bgr_arr = np.ascontiguousarray(np.array(result_img.convert("RGB"))[:, :, ::-1])
                    alpha_ch = None
                if denoise_strength > 0:
                    bgr_arr = self.image_service.apply_denoise(bgr_arr, denoise_strength)
                if sharpen_strength > 0:
                    bgr_arr = self.image_service.apply_sharpen(bgr_arr, sharpen_strength)
                if alpha_ch is not None:
                    result_img = Image.fromarray(np.dstack((bgr_arr[:, :, ::-1], alpha_ch)), mode="RGBA")
                else:
                    result_img = Image.fromarray(np.ascontiguousarray(bgr_arr[:, :, ::-1]))

            output_filename = f"{file_path.stem}_enhanced{file_path.suffix}"
            base_out = (file_path.parent if output_mode == "new" else output_dir) / output_filename
            output_path = get_unique_path(base_out, add_sequence=add_sequence)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            ext = output_path.suffix.lower()

            if ext in (".jpg", ".jpeg", ".jfif"):
                if result_img.mode in ("RGBA", "LA", "PA", "P"):
                    rgba = result_img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    result_img = bg
                elif result_img.mode != "RGB":
                    result_img = result_img.convert("RGB")
                result_img.save(output_path, format="JPEG", quality=quality, subsampling=0 if quality >= 92 else -1)
            elif ext == ".png":
                # compress_level=3 无损保存较 level=9 + optimize 提速 15~30 倍，避免大图保存阻塞数秒
                result_img.save(output_path, compress_level=3)
            elif ext == ".webp":
                result_img.save(output_path, quality=quality, method=4)
            elif ext in (".tif", ".tiff"):
                result_img.save(output_path, format="TIFF")
            elif ext == ".bmp":
                if result_img.mode not in ("RGB", "L"):
                    result_img = result_img.convert("RGB")
                result_img.save(output_path)
            else:
                result_img.save(output_path, quality=quality)

        def _load_pil_fully(p: Path):
            from PIL import Image
            with Image.open(p) as im:
                im.load()
                return im.copy()
        
        def _do_process():
            total_files = len(files)
            success_count = 0
            oom_error_count = 0
            enhancer = self.enhancer
            t_batch_start = time.perf_counter()

            if hasattr(enhancer, "begin_video_task"):
                enhancer.begin_video_task()
            try:
                with ThreadPoolExecutor(max_workers=2, thread_name_prefix="img-sr-io") as io_pool:
                    pending_saves = []
                    next_img_future = io_pool.submit(_load_pil_fully, files[0]) if files else None

                    for i, file_path in enumerate(files):
                        if _cancelled():
                            break
                        try:
                            elapsed = time.perf_counter() - t_batch_start
                            eta_txt = ""
                            if i > 0 and elapsed > 0.05:
                                avg_s = elapsed / i
                                rem_s = max(1, int(round(avg_s * (total_files - i))))
                                eta_txt = f" · 平均 {avg_s:.2f}s/张 · 剩余约 {rem_s}s"
                            self._pending_progress = (
                                i / total_files,
                                f"正在增强: {file_path.name} ({i+1}/{total_files}){eta_txt}",
                            )

                            image = next_img_future.result() if next_img_future is not None else _load_pil_fully(file_path)
                            if i + 1 < total_files and not _cancelled():
                                next_img_future = io_pool.submit(_load_pil_fully, files[i + 1])
                            else:
                                next_img_future = None

                            # 控制待写盘队列上限为 2 张，避免超大图堆积过多内存；单张落盘失败不中断整批
                            while len(pending_saves) >= 2:
                                done_fut = pending_saves.pop(0)
                                try:
                                    done_fut.result()
                                    success_count += 1
                                except Exception as save_ex:
                                    logger.error(f"保存增强图片失败: {save_ex}")

                            result = enhancer.enhance_image(image, cancelled=_cancelled)
                            pending_saves.append(io_pool.submit(_postprocess_and_save, result, file_path))

                        except InterruptedError:
                            break
                        except Exception as ex:
                            error_msg = str(ex)
                            logger.error(f"处理失败 {file_path.name}: {error_msg}")
                            if any(keyword in error_msg.lower() for keyword in [
                                "available memory", "out of memory", "显存不足"
                            ]):
                                oom_error_count += 1
                                self._pending_progress = (
                                    i / total_files,
                                    f"GPU 显存不足: {file_path.name}",
                                )

                    for fut in pending_saves:
                        if _cancelled():
                            break
                        try:
                            fut.result()
                            success_count += 1
                        except Exception as save_ex:
                            logger.error(f"保存增强图片失败: {save_ex}")
            finally:
                if hasattr(enhancer, "finish_video_task"):
                    enhancer.finish_video_task()
            
            return success_count, total_files, oom_error_count
        
        poll_task = asyncio.create_task(_poll_progress())
        try:
            success_count, total_files, oom_error_count = await asyncio.to_thread(_do_process)
            self._process_finished = True
            await poll_task
            self._on_process_complete(success_count, total_files, output_dir, oom_error_count)
        except Exception as e:
            self._process_finished = True
            self.is_processing = False
            self.cancel_button.visible = False
            await poll_task
            self.progress_bar.visible = False
            self.progress_text.visible = False
            button = self.process_button.content
            button.disabled = False
            try:
                self._page.update()
            except Exception:
                pass
            self._show_snackbar(f"处理失败: {e}", ft.Colors.RED)
    
    def _on_process_complete(self, success_count: int, total: int, output_dir: Path, oom_error_count: int = 0) -> None:
        """处理完成回调。"""
        self.is_processing = False
        if self.is_destroyed or self._left_tool:
            return
        self.cancel_button.visible = False
        if not self.should_cancel:
            self.progress_bar.value = 1.0
            self.progress_text.value = f"处理完成! 成功: {success_count}/{total}"
        else:
            self.progress_text.value = f"处理已取消! 已完成: {success_count}/{total}"
        button = self.process_button.content
        button.disabled = self._model_task_active
        
        if self._attached:
            try:
                self._page.update()
            except Exception:
                pass
        
        if self.should_cancel:
            self._show_snackbar(f"已取消处理，已完成 {success_count} 张图片", ft.Colors.ORANGE)
        elif oom_error_count > 0:
            self._show_snackbar(
                f"{oom_error_count} 个文件因显存不足处理失败，建议切换轻量 General V3 模型或降低放大倍率",
                ft.Colors.ORANGE
            )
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
        snackbar: ft.SnackBar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=color,
            duration=3000,
        )
        self._page.show_dialog(snackbar)
    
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
            self._update_process_button()
            self._show_snackbar(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        elif skipped_count > 0:
            self._show_snackbar("图像增强工具不支持该格式", ft.Colors.ORANGE)
        
        self._page.update()
    
    def _process_pending_files(self) -> None:
        """处理UI构建完成前收到的待处理文件。"""
        if not self._pending_files:
            return
        
        pending = self._pending_files.copy()
        self._pending_files.clear()
        
        added_count = 0
        skipped_count = 0
        
        all_files = []
        for path in pending:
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
            self._show_snackbar("图像增强工具不支持该格式", ft.Colors.ORANGE)
        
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
            self.enhancer = await asyncio.to_thread(make_image_enhancer, self.config_service, self._get_model_path(), self.current_model)
            self.enhancer.set_scale(self.scale_slider.value)

    def _dispose_tool(self) -> None:
        """清理视图资源，释放内存。"""
        import gc
        self.is_destroyed = True
        self.should_cancel = True
        
        try:
            # 1. 卸载图像增强模型（使用 unload_model 更彻底地释放内存）
            if self.enhancer:
                if hasattr(self.enhancer, 'unload_model'):
                    self.enhancer.unload_model()
                del self.enhancer
                self.enhancer = None
            
            # 2. 清空文件列表
            if self.selected_files:
                self.selected_files.clear()
            
            # 3. 清除回调引用，打破循环引用
            self.on_back = None
            
            # 4. 清除 UI 内容
            self.content = None
            
            # 5. 强制垃圾回收
            gc.collect()
            
            logger.info("图像增强视图资源已清理")
        except Exception as e:
            logger.warning(f"清理图像增强视图资源时出错: {e}")