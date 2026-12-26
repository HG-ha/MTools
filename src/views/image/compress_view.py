# -*- coding: utf-8 -*-
"""图片压缩视图模块。

提供图片压缩功能的用户界面。
"""

from pathlib import Path
from typing import List, Optional, Dict

import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import ResizableSplitRow, FileWorkspaceColumn

from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_XLARGE,
)
from services import ConfigService, ImageService
from utils import format_file_size, GifUtils, get_unique_path
from utils.file_utils import pick_files, get_directory_path
from components.workspace_ui import input_borders, tool_header, workspace_dropdown, workspace_panel, workspace_text_field


class ImageCompressView(ft.Container):
    """图片压缩视图类。
    
    提供图片压缩功能，包括：
    - 单文件和批量压缩
    - 压缩模式选择
    - 质量调整
    - 实时预览
    """
    
    # 支持的图片格式
    SUPPORTED_EXTENSIONS = {
        '.jpg', '.jpeg', '.jfif', '.png', '.webp', '.bmp', 
        '.gif', '.tiff', '.tif', '.ico', '.avif', '.heic', '.heif'
    }

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[callable] = None
    ) -> None:
        """初始化图片压缩视图。
        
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
        self.on_back: Optional[callable] = on_back
        
        self.selected_files: List[Path] = []
        # GIF 文件集合
        self.gif_files: set = set()
        
        self.expand: bool = True
        # 右侧多留一些空间给滚动条
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,  # 右侧多留16px给滚动条
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 构建界面
        self._build_ui()
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        header = tool_header("图片压缩", "选择图片，调整质量并保存压缩结果", self._on_back_click)

        self.file_list_view = FileWorkspaceColumn(on_empty_click=self._on_select_files, spacing=8, scroll=ft.ScrollMode.AUTO, expand=True, visible=False)
        self._init_empty_state()
        file_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(controls=[
                        ft.Column(controls=[
                            ft.Text("图片", size=16, weight=ft.FontWeight.BOLD),
                            ft.Text("支持批量选择；动态 GIF 将跳过", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ], spacing=3, expand=True),
                        ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                    ]),
                    ft.Row(controls=[
                        ft.OutlinedButton("选择图片", icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, on_click=self._on_select_files),
                        ft.OutlinedButton("添加文件夹", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_select_folder),
                    ], wrap=True, spacing=8),
                    SurfaceContainer(content=ft.Stack(controls=[self.file_list_view, self.empty_state],
                                                       fit=ft.StackFit.EXPAND, expand=True),
                                 surface_role="card",
                                 expand=True, padding=8,
                                 bgcolor=ft.Colors.TRANSPARENT, border_radius=8),
                    ft.Text("支持 JPG、PNG、WebP、GIF、TIFF、HEIC 等", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ], spacing=12, expand=True,
            ), expand=True,
        )

        self.mode_radio = workspace_dropdown(
            value="balanced", dense=True, width=316, filled=True, fill_color=ft.Colors.SURFACE_CONTAINER_HIGH,
            options=[ft.DropdownOption(key="fast", text="快速（Pillow）"),
                     ft.DropdownOption(key="balanced", text="标准（推荐）"),
                     ft.DropdownOption(key="max", text="极限压缩")],
        )
        self.quality_slider = ft.Slider(min=50, max=100, value=85, divisions=50,
                                        label="{value}", on_change=self._on_quality_change)
        self.quality_text = ft.Text("质量: 85", size=13, weight=ft.FontWeight.W_500)
        self.output_mode_radio = workspace_dropdown(
            value="new", dense=True, width=316, filled=True, fill_color=ft.Colors.SURFACE_CONTAINER_HIGH,
            on_select=self._on_output_mode_change,
            options=[ft.DropdownOption(key="new", text="保存为新文件"),
                     ft.DropdownOption(key="custom", text="保存到其他文件夹"),
                     ft.DropdownOption(key="overwrite", text="覆盖原文件")],
        )
        self.file_suffix = workspace_text_field(value="_compressed", dense=True,
                                        filled=True, fill_color=ft.Colors.SURFACE_CONTAINER_HIGH,
                                        border=input_borders())
        self.custom_output_dir = workspace_text_field(value=str(self.config_service.get_output_dir()),
                                              disabled=True, visible=False, expand=True, dense=True,
                                              filled=True, fill_color=ft.Colors.SURFACE_CONTAINER_HIGH,
                                              border=input_borders())
        self.suffix_label = ft.Text("文件后缀", size=12, weight=ft.FontWeight.W_500)
        self.output_dir_label = ft.Text("输出目录", size=12, weight=ft.FontWeight.W_500, visible=False)
        self.browse_output_button = ft.IconButton(icon=ft.Icons.FOLDER_OPEN, tooltip="选择输出目录",
                                                  on_click=self._on_browse_output, disabled=True, visible=False)
        self.compress_options = workspace_panel(ft.Column(controls=[
            ft.Text("压缩设置", size=16, weight=ft.FontWeight.BOLD),
            ft.Text("压缩模式", size=12, weight=ft.FontWeight.W_500), self.mode_radio,
            ft.Row([ft.Text("快速模式无需安装扩展", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.TextButton("扩展管理", on_click=self._open_extension_manager)], wrap=True),
            self.quality_text, self.quality_slider,
            ft.Divider(height=1),
            ft.Text("保存方式", size=12, weight=ft.FontWeight.W_500), self.output_mode_radio,
            self.suffix_label, self.file_suffix,
            self.output_dir_label,
            ft.Row(controls=[self.custom_output_dir, self.browse_output_button], spacing=4),
        ], spacing=8,
           horizontal_alignment=ft.CrossAxisAlignment.STRETCH), scroll=ft.ScrollMode.AUTO, width=340)
        self.progress_bar = ft.ProgressBar(visible=False)
        self.progress_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                                     expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)
        self.compress_button = ft.FilledButton("开始压缩", icon=ft.Icons.COMPRESS, on_click=self._on_compress)
        self.content = ft.Column(controls=[
            header,
            ft.Container(height=8),
            ResizableSplitRow(
                file_panel,
                self.compress_options,
                page=self._page,
                initial_ratio=0.60,
            ),
            self.progress_bar,
            ft.Row(controls=[self.progress_text, self.compress_button], alignment=ft.MainAxisAlignment.END),
        ], spacing=8, expand=True)

    def _init_empty_state(self) -> None:
        """创建随列表区域伸展的空状态。"""
        self.empty_state = ft.Container(
            content=ft.Column(controls=[
                ft.Icon(ft.Icons.IMAGE_OUTLINED, size=36, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text("选择要压缩的图片", size=14, weight=ft.FontWeight.W_500),
                ft.Text("支持批量选择", color=ft.Colors.ON_SURFACE_VARIANT, size=12),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER,
               alignment=ft.MainAxisAlignment.CENTER, spacing=8),
            alignment=ft.Alignment.CENTER,
            on_click=self._on_empty_area_click,
            tooltip="选择图片",
        )

    async def _on_empty_area_click(self, e: ft.ControlEvent) -> None:
        """点击空白区域，触发选择文件。"""
        await self._on_select_files(e)
    
    async def _on_select_files(self, e: ft.ControlEvent) -> None:
        """选择文件按钮点击事件。"""
        files = await pick_files(self._page,
            dialog_title="选择图片文件",
            allowed_extensions=["jpg", "jpeg", "jfif", "png", "webp", "bmp", "gif", "tiff", "tif", "ico", "avif", "heic", "heif"],
            allow_multiple=True,
        )
        if files:
            for f in files:
                if f.path:
                    new_file = Path(f.path)
                    if new_file not in self.selected_files:
                        self.selected_files.append(new_file)
            self._update_file_list()
    
    async def _on_select_folder(self, e: ft.ControlEvent) -> None:
        """选择文件夹按钮点击事件。"""
        folder_path = await get_directory_path(self._page, dialog_title="选择图片文件夹")
        if folder_path:
            folder = Path(folder_path)
            extensions = [".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tiff", ".tif", ".ico", ".avif", ".heic", ".heif"]
            existing = set(self.selected_files)
            for ext in extensions:
                for path in (*folder.glob(f"*{ext}"), *folder.glob(f"*{ext.upper()}")):
                    if path not in existing:
                        self.selected_files.append(path)
                        existing.add(path)
            self._update_file_list()
    
    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self.file_list_view.controls.clear()
        self.gif_files.clear()  # 清除 GIF 文件记录
        
        self.empty_state.visible = not bool(self.selected_files)
        self.file_list_view.visible = bool(self.selected_files)
        if self.selected_files:
            for idx, file_path in enumerate(self.selected_files):
                # 获取文件信息
                file_size = file_path.stat().st_size
                size_str = format_file_size(file_size)
                
                # 获取图片信息
                img_info = self.image_service.get_image_info(file_path)
                
                # 构建详细信息
                if 'error' not in img_info:
                    format_str = img_info.get('format', '未知')
                    width = img_info.get('width', 0)
                    height = img_info.get('height', 0)
                    dimension_str = f"{width} × {height}"
                else:
                    format_str = file_path.suffix.upper().lstrip('.')
                    dimension_str = "无法读取"
                
                self.file_list_view.controls.append(
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                # 序号
                                ft.Container(
                                    content=ft.Text(
                                        str(idx + 1),
                                        size=14,
                                        weight=ft.FontWeight.W_500,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                    width=30,
                                    alignment=ft.Alignment.CENTER,
                                ),
                                # 文件图标
                                ft.Icon(ft.Icons.IMAGE, size=20, color=ft.Colors.PRIMARY),
                                # 文件详细信息
                                ft.Column(
                                    controls=[
                                        ft.Text(
                                            file_path.name,
                                            size=13,
                                            weight=ft.FontWeight.W_500,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        ft.Row(
                                            controls=[
                                                ft.Icon(ft.Icons.PHOTO_SIZE_SELECT_ACTUAL, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Text(dimension_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Text("•", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Icon(ft.Icons.INSERT_DRIVE_FILE, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Text(size_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Text("•", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                                ft.Text(format_str, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                            ],
                                            spacing=4,
                                        ),
                                    ],
                                    spacing=4,
                                    expand=True,
                                ),
                                # 删除按钮
                                ft.IconButton(
                                    icon=ft.Icons.CLOSE,
                                    icon_size=18,
                                    tooltip="移除",
                                    on_click=lambda e, i=idx: self._on_remove_file(i),
                                ),
                            ],
                            spacing=PADDING_MEDIUM // 2,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        padding=PADDING_MEDIUM,
                        border_radius=BORDER_RADIUS_MEDIUM,
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE) if idx % 2 == 0 else None,
                        border=None,
                    )
                )
        
        self.file_list_view.update()
        self.empty_state.update()
    
    def _on_remove_file(self, index: int) -> None:
        """移除单个文件。
        
        Args:
            index: 文件索引
        """
        if 0 <= index < len(self.selected_files):
            self.selected_files.pop(index)
            self._update_file_list()
    
    def _on_clear_files(self, e: ft.ControlEvent) -> None:
        """清空文件列表。"""
        self.selected_files.clear()
        self._update_file_list()
    
    def add_files(self, files: list) -> None:
        """从拖放添加文件（供外部调用）。
        
        支持文件和文件夹拖放，文件夹只识别顶级目录下的文件。
        
        Args:
            files: Path 对象列表（可包含文件和文件夹）
        """
        added_count = 0
        skipped_count = 0
        
        # 收集所有待处理的文件
        all_files = []
        for path in files:
            if path.is_dir():
                # 文件夹：只获取顶级目录下的文件（不递归）
                for item in path.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(path)
        
        # 处理所有文件
        for path in all_files:
            # 检查格式是否支持
            if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
                skipped_count += 1
                continue
            if path not in self.selected_files:
                self.selected_files.append(path)
                added_count += 1
        
        if added_count > 0:
            self._update_file_list()
            self._show_message(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        elif skipped_count > 0:
            self._show_message("图片压缩工具不支持该格式", ft.Colors.ORANGE)
        
        self._page.update()
    
    def _on_quality_change(self, e: ft.ControlEvent) -> None:
        """质量滑块变化事件。"""
        quality = int(e.control.value)
        self.quality_text.value = f"质量: {quality}"
        self.quality_text.update()
    
    def _on_output_mode_change(self, e: ft.ControlEvent) -> None:
        """输出模式变化事件。"""
        mode = e.control.value
        is_custom = mode == "custom"
        is_new = mode == "new"
        
        self.suffix_label.visible = is_new
        self.output_dir_label.visible = is_custom
        self.file_suffix.disabled = not is_new
        self.file_suffix.visible = is_new
        self.custom_output_dir.disabled = not is_custom
        self.custom_output_dir.visible = is_custom
        self.browse_output_button.disabled = not is_custom
        self.browse_output_button.visible = is_custom
        
        self.suffix_label.update()
        self.output_dir_label.update()
        self.file_suffix.update()
        self.custom_output_dir.update()
        self.browse_output_button.update()
    
    async def _on_browse_output(self, e: ft.ControlEvent) -> None:
        """浏览输出目录按钮点击事件。"""
        folder_path = await get_directory_path(self._page, dialog_title="选择输出目录")
        if folder_path:
            self.custom_output_dir.value = folder_path
            self.custom_output_dir.update()
    
    
    def _on_compress(self, e: ft.ControlEvent) -> None:
        """开始压缩按钮点击事件。"""
        if not self.selected_files:
            self._show_message("请先选择要压缩的图片", ft.Colors.ORANGE)
            return
        
        # 获取参数
        mode = self.mode_radio.value
        
        # 如果选择标准模式，检查工具是否已安装
        if mode == "balanced":
            import platform
            needs_png = any(p.suffix.lower() == '.png' for p in self.selected_files)
            needs_jpeg = platform.system() == 'Windows' and any(
                p.suffix.lower() in {'.jpg', '.jpeg', '.jfif'} for p in self.selected_files)
            if ((needs_png and not self.image_service._is_tool_available('pngquant')) or
                    (needs_jpeg and not self.image_service._is_tool_available('mozjpeg'))):
                # 显示提示消息
                self._open_extension_manager()
                return
        
        # 显示进度
        self.progress_bar.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "准备压缩..."
        self.progress_bar.update()
        self.progress_text.update()
        
        quality = int(self.quality_slider.value)
        output_mode = self.output_mode_radio.value
        suffix = self.file_suffix.value if self.file_suffix.value else "_compressed"
        custom_dir_val = self.custom_output_dir.value
        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        files_snapshot = list(self.selected_files)

        async def _compress_async() -> None:
            import asyncio
            from utils import logger

            total = len(files_snapshot)
            success_count = 0
            total_original = 0
            total_compressed = 0
            skipped_gifs = 0
            last_error = ""

            try:
                for i, input_path in enumerate(files_snapshot):
                    self.progress_text.value = f"正在压缩 ({i+1}/{total}): {input_path.name}"
                    self.progress_bar.value = i / max(1, total)
                    try:
                        self.progress_text.update()
                        self.progress_bar.update()
                    except Exception:
                        pass

                    if GifUtils.is_animated_gif(input_path):
                        skipped_gifs += 1
                        continue

                    if output_mode == "overwrite":
                        output_path = input_path
                    elif output_mode == "new":
                        output_path = input_path.parent / f"{input_path.stem}{suffix}{input_path.suffix}"
                    else:  # custom
                        output_dir = Path(custom_dir_val)
                        output_dir.mkdir(parents=True, exist_ok=True)
                        output_path = output_dir / input_path.name

                    if output_mode != "overwrite":
                        output_path = get_unique_path(output_path, add_sequence=add_sequence)

                    # 覆盖模式下必须在调用 compress_image 前记录原始文件大小
                    try:
                        orig_size = input_path.stat().st_size
                    except OSError as exc:
                        last_error = str(exc)
                        logger.error(f"读取文件大小失败 {input_path.name}: {exc}")
                        continue

                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    success, message = await asyncio.to_thread(
                        self.image_service.compress_image,
                        input_path,
                        output_path,
                        mode=mode,
                        quality=quality,
                    )

                    if success:
                        success_count += 1
                        total_original += orig_size
                        if output_path.exists():
                            total_compressed += output_path.stat().st_size
                    else:
                        last_error = message
                        logger.error(f"压缩失败 {input_path.name}: {message}")
            except Exception as ex:
                last_error = str(ex)
                logger.error(f"批量压缩异常: {ex}")
            finally:
                self.progress_bar.visible = False
                if total_original > 0:
                    total_ratio = (1 - total_compressed / total_original) * 100
                    result_message = (
                        f"完成 {success_count}/{total} · "
                        f"{format_file_size(total_original)} → {format_file_size(total_compressed)} · "
                        f"减小 {total_ratio:.1f}%"
                    )
                else:
                    result_message = f"完成 {success_count}/{total}"
                if skipped_gifs:
                    result_message += f" · 跳过动态 GIF {skipped_gifs} 个"
                self.progress_text.value = result_message
                try:
                    self.progress_bar.update()
                    self.progress_text.update()
                except Exception:
                    pass

                if success_count == total - skipped_gifs and success_count > 0:
                    self._show_message("压缩完成！", ft.Colors.GREEN)
                elif success_count > 0:
                    hint = f"（部分失败：{last_error}）" if last_error else ""
                    self._show_message(f"部分压缩完成 {success_count}/{total}{hint}", ft.Colors.ORANGE)
                else:
                    hint = f": {last_error}" if last_error else "，请检查文件和压缩设置"
                    self._show_message(f"没有图片被成功压缩{hint}", ft.Colors.ORANGE)

        self._page.run_task(_compress_async)
    
    
    def _open_extension_manager(self, _=None):
        from components.extension_manager import show_extension_manager
        show_extension_manager(self._page, self.config_service)

    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。"""
        if self.on_back:
            self.on_back()
    
    def _show_message(self, message: str, color: str) -> None:
        """显示消息提示。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=color,
            duration=2000,
        )
        self._page.show_dialog(snackbar)
    
    def cleanup(self) -> None:
        """清理视图资源，释放内存。"""
        import gc
        if hasattr(self, 'selected_files'):
            self.selected_files.clear()
        # 清除回调引用，打破循环引用
        self.on_back = None
        # 清除 UI 内容
        self.content = None
        gc.collect()
