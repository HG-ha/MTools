# -*- coding: utf-8 -*-
"""图片背景移除视图模块。

提供图片背景移除功能的用户界面。
"""

import gc
import webbrowser
from pathlib import Path
from typing import Callable, List, Optional, Dict
from utils import logger

import flet as ft
from components.surface import SurfaceContainer
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import FileWorkspaceColumn
from components.workspace_ui import workspace_dropdown, workspace_text_field

from components.workspace_ui import batch_file_workspace, tool_header

from constants import (
    BACKGROUND_REMOVAL_MODELS,
    BORDER_RADIUS_MEDIUM,
    DEFAULT_MODEL_KEY,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_XLARGE,
    ModelInfo,
)
from services import ConfigService, ImageService
from services.image_service import BackgroundRemover
from utils import format_file_size, GifUtils, get_unique_path
from utils.file_utils import pick_files, get_directory_path

class ImageBackgroundView(ModelToolView):
    """图片背景移除视图类。
    
    提供图片背景移除功能，包括：
    - 单文件和批量处理
    - 多模型选择
    - 自动下载ONNX模型
    - 处理进度显示
    - 导出为PNG格式（保留透明通道）
    """
    
    # 支持的图片格式
    SUPPORTED_EXTENSIONS = {
        '.jpg', '.jpeg', '.jfif', '.png', '.bmp', '.webp', '.tiff', '.gif'
    }

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化图片背景移除视图。
        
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
        self.bg_remover: Optional[BackgroundRemover] = None
        
        # GIF 文件的帧选择映射：{文件路径: 帧索引}
        self.gif_frame_selection: Dict[str, int] = {}
        
        # 当前选择的模型
        saved_model_key = self.config_service.get_config_value("background_model_key", DEFAULT_MODEL_KEY)
        if saved_model_key not in BACKGROUND_REMOVAL_MODELS:
            saved_model_key = DEFAULT_MODEL_KEY
        self.current_model_key: str = saved_model_key
        self.current_model: ModelInfo = BACKGROUND_REMOVAL_MODELS[self.current_model_key]
        
        self.expand: bool = True
        # 右侧多留一些空间给滚动条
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
        
        # 直接构建UI（只创建控件对象，不涉及耗时操作）
        self._build_ui()
        self._ui_built = True
        attach_model_management(self, "background")
    
    def _get_model_path(self) -> Path:
        """获取当前选择的模型文件路径。
        
        Returns:
            模型文件路径
        """
        # 使用数据目录（可以是用户自定义的）
        data_dir = self.config_service.get_data_dir()
        
        # 模型存储在 models/background_removal/版本号 子目录
        models_dir = data_dir / "models" / "background_removal" / self.current_model.version
        # 不在初始化时创建目录，避免阻塞界面
        # 目录会在需要时（下载/加载模型）自动创建
        
        return models_dir / self.current_model.filename

    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 顶部：标题和返回按钮
        header: ft.Row = tool_header('背景移除', "", self._on_back_click)
        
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
                                "支持格式: JPG, PNG, WebP, BMP, TIFF, GIF 等 | 处理结果将保存为PNG格式（保留透明背景）",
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
        
        # 模型选择下拉框
        model_options = []
        for key, model in BACKGROUND_REMOVAL_MODELS.items():
            # 格式化大小显示，统一宽度
            if model.size_mb < 100:
                size_text = f"{model.size_mb}MB  "
            elif model.size_mb < 1000:
                size_text = f"{model.size_mb}MB "
            else:
                size_text = f"{model.size_mb}MB"
            
            # 构建选项文本，使用更清晰的格式
            option_text = f"{model.display_name}  |  {size_text}"
            
            model_options.append(
                ft.dropdown.Option(
                    key=key,
                    text=option_text
                )
            )
        
        self.model_selector: ft.Dropdown = workspace_dropdown(
            options=model_options,
            value=self.current_model_key,
            label="选择模型",
            hint_text="选择背景移除模型",
            on_select=self._on_model_select_change,
            width=320,
            dense=True,
            text_size=13,
        )
        
        # 模型信息显示
        self.model_info_text: ft.Text = ft.Text(
            f"质量: {self.current_model.quality} | 性能: {self.current_model.performance}",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 模型状态显示

        # 下载按钮（初始隐藏）
        
        # 加载模型按钮（初始隐藏）
        
        # 卸载模型按钮（初始隐藏）
        
        # 删除模型按钮（初始隐藏）

        # 处理选项（右侧区域）
        self.output_mode_radio: ft.RadioGroup = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="new", label="保存为新文件（添加后缀 _no_bg）"),
                    ft.Radio(value="custom", label="自定义输出目录"),
                ],
                spacing=PADDING_MEDIUM // 2,
            ),
            value="new",
            on_change=self._on_output_mode_change,
        )
        
        self.custom_output_dir: ft.TextField = workspace_text_field(
            label="输出目录",
            value=str(self.config_service.get_data_dir() / "background_removed"),
            disabled=True,
            expand=True,
        )
        
        self.browse_output_button: ft.IconButton = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=self._on_browse_output,
            disabled=True,
        )
        
        # GIF 选项（初始隐藏）
        self.gif_files_list: ft.Column = ft.Column(
            spacing=PADDING_SMALL,
            scroll=ft.ScrollMode.AUTO,
        )
        
        self.gif_options: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.WARNING_AMBER, size=20, color=ft.Colors.ORANGE),
                            ft.Text("GIF 文件检测", size=14, weight=ft.FontWeight.W_500),
                        ],
                        spacing=8,
                    ),
                    ft.Container(
                        content=ft.Text(
                            "⚠️ 背景移除对 GIF 处理较慢且消耗大量资源，仅支持单帧处理",
                            size=12,
                            color=ft.Colors.ORANGE,
                        ),
                        margin=ft.Margin.only(left=4, bottom=PADDING_SMALL),
                    ),
                    self.gif_files_list,
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.ORANGE),
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ORANGE),
            visible=False,
        )
        
        process_options: ft.Container = ft.Container(
            content=ft.Column(
                controls=[
                    self.model_selector,
                    self.model_info_text,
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
        
        # 底部大按钮 - 与图片压缩页面样式一致
        self.process_button: ft.Container = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.AUTO_FIX_HIGH, size=24),
                        ft.Text("开始移除背景", size=18, weight=ft.FontWeight.W_600),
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
            self.process_button, status=ft.Column([self.gif_options, progress_container], spacing=4),
            options_width=440,
        )
        
        # 初始化文件列表空状态
        self._update_file_list()
        
        # 延迟检查模型状态，避免阻塞界面初始化

    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        if self.on_back:
            self.on_back()
    
    def _on_model_select_change(self, e: ft.ControlEvent) -> None:
        key = e.control.value
        if key != self.current_model_key:
            self.release_models()
            self._switch_model(key)

    def _switch_model(self, new_model_key: str) -> None:
        """切换到新模型。
        
        Args:
            new_model_key: 新模型的键
        """
        # 卸载旧模型
        if self.bg_remover:
            self.bg_remover = None
            gc.collect()
        
        # 更新当前模型
        self.current_model_key = new_model_key
        self.current_model = BACKGROUND_REMOVAL_MODELS[new_model_key]
        
        # 保存到配置
        self.config_service.set_config_value("background_model_key", new_model_key)
        
        # 更新模型信息显示
        self.model_info_text.value = f"质量: {self.current_model.quality} | 性能: {self.current_model.performance}"
        
        # 检查新模型状态
        
        # 更新处理按钮状态
        self._update_process_button()
        
        self._show_snackbar(f"已切换到: {self.current_model.display_name}", ft.Colors.GREEN)

    async def _on_select_files(self, e: ft.ControlEvent) -> None:
        """选择文件按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        result = await pick_files(
            self._page,
            dialog_title="选择图片文件",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "bmp", "webp", "tiff", "gif"],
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
        """选择文件夹按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        folder_path = await get_directory_path(self._page, dialog_title="选择包含图片的文件夹")
        if folder_path:
            folder = Path(folder_path)
            # 遍历文件夹中的所有图片文件
            image_extensions = {".jpg", ".jpeg", ".jfif", ".png", ".bmp", ".webp", ".tiff", ".tif", ".gif"}
            for file_path in folder.rglob("*"):
                if file_path.is_file() and file_path.suffix.lower() in image_extensions:
                    if file_path not in self.selected_files:
                        self.selected_files.append(file_path)
            
            self._update_file_list()
            self._update_process_button()
            
            if self.selected_files:
                self._show_snackbar(f"已添加 {len(self.selected_files)} 个文件", ft.Colors.GREEN)
    
    def _on_clear_files(self, e: ft.ControlEvent) -> None:
        """清空文件列表按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        self.selected_files.clear()
        self._update_file_list()
        self._update_process_button()
    
    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self.file_list_view.controls.clear()
        
        if not self.selected_files:
            # 空状态提示（固定高度以实现居中）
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
                    height=280,  # 380(父容器) - 52(标题行) - 48(padding) = 280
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
                    info_text = f"{file_info['width']}×{file_info['height']} · {size_str}"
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
        
        # 更新 GIF 选项
        self._update_gif_options()
    
    def _on_remove_file(self, index: int) -> None:
        """移除文件列表中的文件。
        
        Args:
            index: 文件索引
        """
        if 0 <= index < len(self.selected_files):
            removed_file = self.selected_files.pop(index)
            # 清理 GIF 帧选择记录
            if str(removed_file) in self.gif_frame_selection:
                del self.gif_frame_selection[str(removed_file)]
            self._update_file_list()
            self._update_process_button()
    
    def _update_gif_options(self) -> None:
        """更新 GIF 选项区域。"""
        # 检测动态 GIF 文件
        gif_files = [f for f in self.selected_files if GifUtils.is_animated_gif(f)]
        
        if gif_files:
            # 显示 GIF 选项
            self.gif_options.visible = True
            self.gif_files_list.controls.clear()
            
            for gif_file in gif_files:
                frame_count = GifUtils.get_frame_count(gif_file)
                # 默认选择第一帧（索引 0）
                if str(gif_file) not in self.gif_frame_selection:
                    self.gif_frame_selection[str(gif_file)] = 0
                
                # 创建帧选择控件
                frame_input = workspace_text_field(
                    value=str(self.gif_frame_selection[str(gif_file)] + 1),
                    width=50,
                    text_align=ft.TextAlign.CENTER,
                    dense=True,
                    on_submit=lambda e, gf=gif_file, fc=frame_count: self._on_gif_frame_submit(e, gf, fc),
                )
                
                self.gif_files_list.controls.append(
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.GIF, size=18, color=ft.Colors.ORANGE),
                                ft.Column(
                                    controls=[
                                        ft.Text(gif_file.name, size=12, weight=ft.FontWeight.W_500),
                                        ft.Text(f"{frame_count} 帧", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.SKIP_PREVIOUS,
                                    icon_size=16,
                                    on_click=lambda e, gf=gif_file, fc=frame_count: self._on_gif_prev_frame(gf, fc),
                                    tooltip="上一帧",
                                ),
                                ft.Text("帧:", size=11),
                                frame_input,
                                ft.Text(f"/{frame_count}", size=11),
                                ft.IconButton(
                                    icon=ft.Icons.SKIP_NEXT,
                                    icon_size=16,
                                    on_click=lambda e, gf=gif_file, fc=frame_count: self._on_gif_next_frame(gf, fc),
                                    tooltip="下一帧",
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        padding=PADDING_SMALL,
                        border_radius=BORDER_RADIUS_MEDIUM,
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ORANGE),
                    )
                )
            
            try:
                self.gif_files_list.update()
            except Exception:
                pass
        else:
            # 隐藏 GIF 选项
            self.gif_options.visible = False
        
        try:
            self.gif_options.update()
        except Exception:
            pass
    
    def _on_gif_prev_frame(self, gif_file: Path, frame_count: int) -> None:
        """GIF 上一帧按钮点击事件。"""
        if frame_count <= 0:
            return
        key = str(gif_file)
        current = self.gif_frame_selection.get(key, 0)
        self.gif_frame_selection[key] = (current - 1) % frame_count
        self._update_gif_options()
    
    def _on_gif_next_frame(self, gif_file: Path, frame_count: int) -> None:
        """GIF 下一帧按钮点击事件。"""
        if frame_count <= 0:
            return
        key = str(gif_file)
        current = self.gif_frame_selection.get(key, 0)
        self.gif_frame_selection[key] = (current + 1) % frame_count
        self._update_gif_options()
    
    def _on_gif_frame_submit(self, e: ft.ControlEvent, gif_file: Path, frame_count: int) -> None:
        """GIF 帧输入框提交事件。"""
        try:
            frame_num = int(e.control.value)
            if 1 <= frame_num <= frame_count:
                self.gif_frame_selection[str(gif_file)] = frame_num - 1
                self._update_gif_options()
            else:
                self._show_snackbar(f"帧号必须在 1 到 {frame_count} 之间", ft.Colors.ORANGE)
                self._update_gif_options()
        except ValueError:
            self._show_snackbar("请输入有效的数字", ft.Colors.ORANGE)
            self._update_gif_options()
    
    def _on_output_mode_change(self, e: ft.ControlEvent) -> None:
        """输出模式改变事件。
        
        Args:
            e: 控件事件对象
        """
        is_custom = self.output_mode_radio.value == "custom"
        self.custom_output_dir.disabled = not is_custom
        self.browse_output_button.disabled = not is_custom
        self.custom_output_dir.update()
        self.browse_output_button.update()
    
    async def _on_browse_output(self, e: ft.ControlEvent) -> None:
        """浏览输出目录按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        folder_path = await get_directory_path(self._page, dialog_title="选择输出目录")
        if folder_path:
            self.custom_output_dir.value = folder_path
            self.custom_output_dir.update()
    
    def _update_process_button(self) -> None:
        """更新处理按钮状态。"""
        # 只有当有文件且模型已加载时才启用按钮
        button = self.process_button.content
        button.disabled = not (self.selected_files)
        self.process_button.update()
    
    @model_action
    async def _on_process(self, e: ft.ControlEvent) -> None:
        """开始处理按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        if not self.selected_files:
            self._show_snackbar("请先选择图片文件", ft.Colors.ORANGE)
            return
        
        if not self.bg_remover:
            self._show_snackbar("模型未加载，请稍候", ft.Colors.RED)
            return
        
        # 确定输出目录
        if self.output_mode_radio.value == "custom":
            output_dir = Path(self.custom_output_dir.value)
        else:
            output_dir = self.config_service.get_data_dir() / "background_removed"
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # 禁用处理按钮并显示进度（一次性更新所有UI，减少刷新次数）
        button = self.process_button.content
        button.disabled = True
        self.progress_bar.visible = True
        self.progress_text.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "准备处理..."
        
        # 一次性更新页面，减少UI刷新次数，避免卡顿
        try:
            self._page.update()
        except Exception:
            pass
        
        # 保存处理参数供异步方法使用
        self._process_output_dir = output_dir
        await self._process_images_task()
    
    async def _process_images_task(self) -> None:
        """异步处理图片任务，使用 asyncio.to_thread 和进度轮询。"""
        import asyncio

        output_dir = self._process_output_dir
        self._process_finished = False
        self._pending_process_progress = None

        async def _poll_progress():
            while not self._process_finished:
                if self._pending_process_progress:
                    progress_val, progress_text_val = self._pending_process_progress
                    self._pending_process_progress = None
                    self.progress_bar.value = progress_val
                    self.progress_text.value = progress_text_val
                    try:
                        self._page.update()
                    except Exception:
                        pass
                await asyncio.sleep(0.3)

        output_mode = self.output_mode_radio.value
        files_snapshot = list(self.selected_files)
        gif_sel_snapshot = dict(self.gif_frame_selection)

        def _do_process():
            total_files = len(files_snapshot)
            success_count = 0
            oom_error_count = 0  # 记录显存不足错误次数
            
            for i, file_path in enumerate(files_snapshot):
                try:
                    # 检查是否是 GIF，如果是则显示帧信息
                    is_gif = GifUtils.is_animated_gif(file_path)
                    if is_gif:
                        frame_index = gif_sel_snapshot.get(str(file_path), 0)
                        progress = i / total_files
                        self._pending_process_progress = (
                            progress,
                            f"正在处理 GIF (帧 {frame_index + 1}): {file_path.name} ({i+1}/{total_files})",
                        )
                    else:
                        # 更新进度
                        progress = i / total_files
                        self._pending_process_progress = (
                            progress,
                            f"正在处理: {file_path.name} ({i+1}/{total_files})",
                        )
                    
                    # 读取图片
                    from PIL import Image
                    
                    # 检查是否是 GIF，如果是则提取指定帧
                    if is_gif:
                        image = GifUtils.extract_frame(file_path, frame_index)
                        if image is None:
                            logger.error(f"提取 GIF 帧失败: {file_path.name}")
                            continue
                        result = self.bg_remover.remove_background(image)
                    else:
                        with Image.open(file_path) as image:
                            result = self.bg_remover.remove_background(image)
                    
                    # 生成输出文件名
                    if output_mode == "new":
                        output_filename = f"{file_path.stem}_no_bg.png"
                        output_path = file_path.parent / output_filename
                    else:
                        output_filename = f"{file_path.stem}_no_bg.png"
                        output_path = output_dir / output_filename
                    
                    # 根据全局设置决定是否添加序号
                    add_sequence = self.config_service.get_config_value("output_add_sequence", False)
                    output_path = get_unique_path(output_path, add_sequence=add_sequence)
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    
                    # 保存为PNG格式（保留透明通道）
                    result.save(output_path, "PNG", optimize=True)
                    
                    success_count += 1
                    
                except Exception as ex:
                    error_msg = str(ex)
                    logger.error(f"处理失败 {file_path.name}: {error_msg}")
                    
                    # 检测显存不足错误
                    if any(keyword in error_msg.lower() for keyword in [
                        "available memory", "out of memory", "显存不足"
                    ]):
                        oom_error_count += 1
                        self._pending_process_progress = (
                            i / total_files,
                            f"⚠️ GPU 显存不足: {file_path.name}",
                        )
            
            return success_count, total_files, oom_error_count

        poll_task = asyncio.create_task(_poll_progress())
        try:
            success_count, total_files, oom_error_count = await asyncio.to_thread(_do_process)
        finally:
            self._process_finished = True
            await poll_task
        
        # 处理完成
        self._on_process_complete(success_count, total_files, output_dir, oom_error_count)
    
    def _update_progress(self, value: float, text: str) -> None:
        """更新进度显示。
        
        Args:
            value: 进度值 (0-1)
            text: 进度文本
        """
        self.progress_bar.value = value
        self.progress_text.value = text
        try:
            # 一次性更新整个页面，而不是分别更新两个控件
            self._page.update()
        except Exception:
            pass
    
    def _on_process_complete(self, success_count: int, total: int, output_dir: Path, oom_error_count: int = 0) -> None:
        """处理完成回调。
        
        Args:
            success_count: 成功处理的数量
            total: 总数量
            output_dir: 输出目录
            oom_error_count: 显存不足错误次数
        """
        # 更新进度和按钮状态（一次性更新）
        self.progress_bar.value = 1.0
        self.progress_text.value = f"处理完成! 成功: {success_count}/{total}"
        button = self.process_button.content
        button.disabled = False
         
        try:
            # 一次性更新页面，提高响应速度
            self._page.update()
        except Exception:
            pass
        
        # 如果有显存不足错误，优先显示警告
        if oom_error_count > 0:
            self._show_snackbar(
                f"⚠️ {oom_error_count} 个文件因 GPU 显存不足处理失败！建议：降低显存限制、处理较小图片或关闭 GPU 加速",
                ft.Colors.ORANGE
            )
        # 显示成功消息
        elif self.output_mode_radio.value == "new":
            self._show_snackbar(
                f"处理完成! 成功处理 {success_count} 个文件，保存在原文件旁边",
                ft.Colors.GREEN
            )
        else:
            self._show_snackbar(
                f"处理完成! 成功处理 {success_count} 个文件，保存到: {output_dir}",
                ft.Colors.GREEN
            )
    
    def _show_snackbar(self, message: str, color: str) -> None:
        """显示提示消息。
        
        Args:
            message: 消息内容
            color: 消息颜色
        """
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
            self._show_snackbar("背景移除工具不支持该格式", ft.Colors.ORANGE)
        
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
            self._show_snackbar("背景移除工具不支持该格式", ft.Colors.ORANGE)
        
        try:
            self._page.update()
        except Exception:
            pass
    
    def _release_sessions(self):
        if self.bg_remover is not None:
            self.bg_remover.unload_model()
            self.bg_remover = None

    async def prepare_models(self):
        import asyncio
        if self.bg_remover is None:
            self.bg_remover = await asyncio.to_thread(BackgroundRemover, self._get_model_path(), config_service=self.config_service)

    def _dispose_tool(self) -> None:
        """清理视图资源，释放内存。
        
        在视图被销毁时调用，确保所有资源被正确释放。
        """
        import gc
        
        try:
            # 1. 卸载背景移除模型（使用 unload_model 更彻底地释放内存）
            if self.bg_remover:
                if hasattr(self.bg_remover, 'unload_model'):
                    self.bg_remover.unload_model()
                del self.bg_remover
                self.bg_remover = None
            
            # 2. 清空文件列表
            if self.selected_files:
                self.selected_files.clear()
            
            # 3. 清空 GIF 帧选择
            if self.gif_frame_selection:
                self.gif_frame_selection.clear()
            
            # 4. 清除回调引用，打破循环引用
            self.on_back = None
            
            # 5. 清除 UI 内容
            self.content = None
            
            # 6. 强制垃圾回收
            gc.collect()
            
            logger.info("背景移除视图资源已清理")
        except Exception as e:
            logger.warning(f"清理背景移除视图资源时出错: {e}")