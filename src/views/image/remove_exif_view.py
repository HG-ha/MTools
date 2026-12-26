# -*- coding: utf-8 -*-
"""图片去除EXIF视图模块。

提供图片EXIF元数据删除功能。
"""

from pathlib import Path
from typing import Callable, Dict, List, Optional

import flet as ft

from components.workspace_ui import tool_header, workspace_output_options_panel, workspace_panel
from PIL import Image
from PIL.ExifTags import TAGS

from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_XLARGE,
)
from services import ConfigService, ImageService
from utils import get_unique_path
from utils.file_utils import pick_files


class ImageRemoveExifView(ft.Container):
    """图片去除EXIF视图类。
    
    提供图片EXIF元数据删除功能，包括：
    - 查看EXIF信息
    - 批量删除EXIF
    - 保护隐私
    - 减小文件大小
    """
    
    # 支持的图片格式
    SUPPORTED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.tiff'}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: ImageService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化图片去除EXIF视图。
        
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
        self.expand: bool = True
        
        self.selected_files: List[Path] = []
        self.current_exif_data: Dict = {}
        
        # 创建UI组件
        self._build_ui()
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 标题栏
        header: ft.Row = tool_header('去除EXIF元数据', "", self._on_back_click)
        
        # 说明文字
        info_text = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text(
                        "📌 什么是EXIF？",
                        size=14,
                        weight=ft.FontWeight.BOLD,
                    ),
                    ft.Text(
                        "EXIF（可交换图像文件格式）包含拍摄时间、地理位置、相机型号等信息。\n"
                        "删除EXIF可以保护隐私，并减小文件大小。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.BLUE),
            border_radius=8,
        )
        
        # 文件选择区域
        self.file_list_text = ft.Text(
            "未选择文件",
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        select_button = ft.Button(
            content="选择图片",
            icon=ft.Icons.IMAGE_OUTLINED,
            on_click=self._on_select_files,
        )
        
        view_exif_button = ft.OutlinedButton(
            content="查看EXIF",
            icon=ft.Icons.INFO_OUTLINE,
            on_click=self._on_view_exif,
            visible=False,
        )
        
        self.view_exif_button = view_exif_button
        
        file_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("选择图片文件", size=16, weight=ft.FontWeight.BOLD),
                    ft.Container(height=PADDING_SMALL),
                    ft.Row(
                        controls=[
                            select_button,
                            view_exif_button,
                            self.file_list_text,
                        ],
                        spacing=PADDING_MEDIUM,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_LARGE,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=8,
        )
        
        # EXIF信息显示区域
        self.exif_info_text = ft.Text(
            "",
            size=12,
            selectable=True,
        )
        
        exif_info_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("EXIF信息预览", size=16, weight=ft.FontWeight.BOLD),
                    ft.Container(height=PADDING_SMALL),
                    ft.Container(
                        content=self.exif_info_text,
                        padding=PADDING_MEDIUM,
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.BLACK),
                        border_radius=8,
                        height=200,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_LARGE,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=8,
            visible=False,
        )
        
        self.exif_info_section = exif_info_section
        
        # 输出设置（支持保存到原目录、覆盖原文件、自定义输出目录）
        self.output_options = workspace_output_options_panel(
            self._page,
            self.config_service,
            subdir="no_exif",
            allow_same_as_source=True,
            allow_overwrite=True,
            default_mode="same",
            same_label="保存到原目录（添加 _no_exif 后缀）",
            overwrite_label="覆盖原文件",
            custom_label="自定义输出目录",
        )
        self.overwrite_checkbox = ft.Checkbox(label="覆盖原文件", value=False, visible=False)

        output_section = ft.Container(
            content=ft.Column(
                controls=[
                    self.output_options,
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_LARGE,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=8,
        )
        
        # 处理按钮
        self.process_button = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.DELETE_SWEEP, size=24),
                        ft.Text("删除EXIF", size=18, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_MEDIUM,
                ),
                on_click=self._on_process,
                style=ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=PADDING_LARGE * 2, vertical=PADDING_LARGE),
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            alignment=ft.Alignment.CENTER,
        )
        
        # 进度显示
        self.progress_text = ft.Text(
            "",
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            visible=False,
        )
        
        self.progress_bar = ft.ProgressBar(
            visible=False,
        )
        
        # 可滚动内容区域
        for section in (file_section, exif_info_section, output_section):
            section.border = None
            section.padding = 0
        self.file_list_text.expand = True
        self.process_button.alignment = ft.Alignment.CENTER_RIGHT
        self.process_button.content.content.tight = True
        self.process_button.content.style = ft.ButtonStyle(
            color=ft.Colors.ON_PRIMARY, bgcolor=ft.Colors.PRIMARY,
            shape=ft.RoundedRectangleBorder(radius=8),
            padding=ft.Padding.symmetric(horizontal=16, vertical=10),
        )
        self.process_button.content.disabled = True
        self.content = ft.Column([
            header,
            ft.Column([file_section, info_text, output_section, exif_info_section],
                      expand=True, spacing=16, scroll=ft.ScrollMode.AUTO,
                      horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            self.progress_text, self.progress_bar, self.process_button,
        ], expand=True, spacing=10)

        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
    
    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。"""
        if self.on_back:
            self.on_back()
    
    async def _on_select_files(self, e: ft.ControlEvent) -> None:
        """选择文件按钮点击事件。"""
        result = await pick_files(self._page,
            dialog_title="选择图片",
            allowed_extensions=["jpg", "jpeg", "png", "tiff", "tif"],
            allow_multiple=True,
        )
        if result and len(result) > 0:
            self.selected_files = [Path(f.path) for f in result]
            self.process_button.content.disabled = False
            count = len(self.selected_files)
            if count == 1:
                self.file_list_text.value = self.selected_files[0].name
                self.view_exif_button.visible = True
            else:
                self.file_list_text.value = f"已选择 {count} 个文件"
                self.view_exif_button.visible = False
            
            self.file_list_text.update()
            self.view_exif_button.update()
            
            # 隐藏EXIF信息区域
            self.exif_info_section.visible = False
            self.exif_info_section.update()
    
    def _on_view_exif(self, e: ft.ControlEvent) -> None:
        """查看EXIF按钮点击事件。"""
        if not self.selected_files or len(self.selected_files) != 1:
            return
        
        file_path = self.selected_files[0]
        
        try:
            img = Image.open(file_path)
            exif_data = img._getexif()
            
            if exif_data:
                exif_info_lines = []
                for tag_id, value in exif_data.items():
                    tag_name = TAGS.get(tag_id, tag_id)
                    # 转换value为字符串，处理bytes类型
                    if isinstance(value, bytes):
                        try:
                            value_str = value.decode('utf-8', errors='ignore')
                        except Exception:
                            value_str = str(value)
                    else:
                        value_str = str(value)
                    
                    # 限制长度
                    if len(value_str) > 100:
                        value_str = value_str[:100] + "..."
                    
                    exif_info_lines.append(f"{tag_name}: {value_str}")
                
                self.exif_info_text.value = "\n".join(exif_info_lines)
                self.exif_info_section.visible = True
                self.exif_info_section.update()
                self._show_message("EXIF信息加载成功", ft.Colors.GREEN)
            else:
                self.exif_info_text.value = "此图片没有EXIF信息"
                self.exif_info_section.visible = True
                self.exif_info_section.update()
        
        except Exception as ex:
            self._show_message(f"读取EXIF失败: {str(ex)}", ft.Colors.ERROR)
    
    def _on_process(self, e: ft.ControlEvent) -> None:
        """处理按钮点击事件。"""
        if not self.selected_files:
            self._show_message("请先选择图片文件", ft.Colors.ERROR)
            return
        
        # 显示进度
        self.progress_text.visible = True
        self.progress_bar.visible = True
        self.progress_text.value = "准备处理..."
        self.progress_bar.value = 0
        self._page.update()
        
        try:
            from PIL import ImageOps
            from utils import logger

            files_snapshot = list(self.selected_files)
            success_count = 0
            fail_count = 0
            total = len(files_snapshot)
            
            for idx, file_path in enumerate(files_snapshot):
                if not file_path.exists():
                    fail_count += 1
                    continue
                
                # 更新进度
                self.progress_text.value = f"正在删除EXIF: {file_path.name} ({idx + 1}/{total})"
                self.progress_bar.value = idx / max(1, total)
                self._page.update()
                
                try:
                    # 读取图片并保留调色板/透明度和方向信息，同时剥离 EXIF 等元数据
                    with Image.open(file_path) as raw_img:
                        img_format = raw_img.format
                        img = ImageOps.exif_transpose(raw_img)
                        # 保存副本并仅保留必要参数（调色板/透明度），去掉 exif/icc 等元数据
                        image_without_exif = img.copy()
                        save_kwargs = {}
                        if img_format:
                            save_kwargs["format"] = img_format
                        if image_without_exif.mode == "P":
                            transparency = raw_img.info.get("transparency")
                            if transparency is not None:
                                save_kwargs["transparency"] = transparency
                        # 明确剥离 info 中的元数据字典键，防止 Pillow 透传 EXIF
                        for meta_key in ("exif", "xmp", "iptc", "photoshop", "icc_profile", "comment", "dpi"):
                            image_without_exif.info.pop(meta_key, None)
                    
                    # 确定输出路径
                    do_overwrite = bool(self.output_options.is_overwrite or self.overwrite_checkbox.value)
                    if do_overwrite:
                        output_path = file_path
                    else:
                        ext = file_path.suffix
                        out_dir = self.output_options.resolve_dir(file_path)
                        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
                        output_path = get_unique_path(out_dir / f"{file_path.stem}_no_exif{ext}", add_sequence=add_sequence)
                    
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    ext_upper = output_path.suffix.lower().lstrip(".").upper()
                    fmt_map = {"JPG": "JPEG", "JFIF": "JPEG", "TIF": "TIFF"}
                    if ext_upper in fmt_map:
                        save_kwargs["format"] = fmt_map[ext_upper]
                    if save_kwargs.get("format") == "JPEG" and image_without_exif.mode in ("RGBA", "LA", "PA", "P"):
                        rgba = image_without_exif.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[-1])
                        image_without_exif = bg
                    # 保存（不包含EXIF）
                    image_without_exif.save(output_path, **save_kwargs)
                    self.output_options.set_last_output(output_path)
                    success_count += 1
                
                except Exception as ex:
                    fail_count += 1
                    logger.error(f"删除 EXIF 失败 {file_path.name}: {ex}")
                    continue
            
            # 完成进度显示
            self.progress_text.value = (
                f"处理完成：成功 {success_count}/{total} 个文件"
                + (f"，失败 {fail_count} 个" if fail_count else "")
            )
            self.progress_bar.value = 1.0
            self.progress_bar.visible = False
            self._page.update()
            
            self._show_message(
                f"处理完成！成功处理 {success_count}/{total} 个文件"
                + (f"（失败 {fail_count} 个）" if fail_count else ""),
                ft.Colors.GREEN if fail_count == 0 and success_count == total else ft.Colors.ORANGE,
            )
        
        except Exception as ex:
            self.progress_text.visible = False
            self.progress_bar.visible = False
            self._page.update()
            self._show_message(f"处理失败: {str(ex)}", ft.Colors.ERROR)
    
    def _show_message(self, message: str, color: str) -> None:
        """显示消息提示。
        
        Args:
            message: 消息内容
            color: 消息颜色
        """
        snackbar: ft.SnackBar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=color,
            duration=2000,
        )
        self._page.show_dialog(snackbar)
    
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
            # 更新文件列表显示
            self.process_button.content.disabled = False
            count = len(self.selected_files)
            if count == 1:
                self.file_list_text.value = self.selected_files[0].name
                self.view_exif_button.visible = True
            else:
                self.file_list_text.value = f"已选择 {count} 个文件"
                self.view_exif_button.visible = False
            self._show_message(f"已添加 {added_count} 个文件", ft.Colors.GREEN)
        elif skipped_count > 0:
            self._show_message("去除EXIF工具不支持该格式", ft.Colors.ORANGE)
        
        self._page.update()
    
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
