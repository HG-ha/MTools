# -*- coding: utf-8 -*-
"""视频人声分离视图模块。

提供视频人声/背景音处理功能的用户界面。
"""

import tempfile
from pathlib import Path
from typing import Callable, List, Optional

import flet as ft
from components.surface import SurfaceContainer
from services.model_store import vocal_model_path
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import FileWorkspaceColumn
from components.workspace_ui import workspace_dropdown, workspace_text_field

from components.workspace_ui import batch_file_workspace, tool_header

from constants import (
    BORDER_RADIUS_MEDIUM,
    DEFAULT_VOCAL_MODEL_KEY,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_LARGE,
    VOCAL_SEPARATION_MODELS,
)
from services import ConfigService, VocalSeparationService, FFmpegService
from views.media.ffmpeg_install_view import FFmpegInstallView
from utils import format_file_size, logger, get_unique_path
from utils.file_utils import pick_files, get_directory_path

class VideoVocalSeparationView(ModelToolView):
    
    SUPPORTED_EXTENSIONS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v'}
    """视频人声分离视图类。
    
    提供视频人声/背景音处理功能，包括：
    - 单文件处理
    - 批量处理
    - 保留人声/保留背景音
    - 实时进度显示
    """

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化视频人声分离视图。
        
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
        self.is_processing: bool = False
        # 缓存：文件路径 -> 是否有音频流
        self._audio_stream_cache: dict = {}
        
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 初始化服务
        model_dir = self.config_service.get_data_dir() / "models" / "vocal_separation"
        self.vocal_service: VocalSeparationService = VocalSeparationService(
            model_dir,
            ffmpeg_service,
            config_service
        )
        
        # 模型管理状态
        self.model_loading: bool = False
        self.model_loaded: bool = False
        
        # 构建界面
        self._build_ui()
        attach_model_management(self, "vocal")
    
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
                on_back=self._on_back_click,
                tool_name="视频人声分离"
            )
            return
        
        # 顶部：标题和返回按钮
        header = tool_header('视频人声分离', "", self._on_back_click)
        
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
                            on_click=lambda _: self._clear_files(),
                        ),
                    ],
                    spacing=PADDING_MEDIUM,
                ),
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "支持格式: MP4, AVI, MKV, MOV, FLV, WMV, WEBM 等",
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
                    height=220,
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=BORDER_RADIUS_MEDIUM,
                    padding=PADDING_MEDIUM,
                ),
            ],
            spacing=PADDING_MEDIUM,
        )
        
        # 模型选择区域
        model_options = []
        for model_key, model_info in VOCAL_SEPARATION_MODELS.items():
            # 添加模型类型标识
            prefix = "[伴奏]" if model_info.invert_output else "[人声]"
            option_text = f"{prefix} {model_info.display_name}  |  {model_info.size_mb}MB"
            
            model_options.append(
                ft.dropdown.Option(key=model_key, text=option_text)
            )
        
        self.model_dropdown = workspace_dropdown(
            options=model_options,
            value=DEFAULT_VOCAL_MODEL_KEY,
            label="选择模型",
            hint_text="选择分离模型",
            on_select=self._on_model_change,
            width=480,
            dense=True,
            text_size=13,
        )
        
        # 模型信息显示
        self.model_info_text = ft.Text(
            "",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 模型状态显示
        self.model_status_icon = ft.Icon(
            ft.Icons.CLOUD_DOWNLOAD,
            size=20,
            color=ft.Colors.ORANGE,
        )
        
        self.model_status_text = ft.Text(
            "未下载",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 下载模型按钮
        
        # 加载模型按钮
        
        # 卸载模型按钮
        
        # 删除模型按钮
        
        model_status_row = ft.Row(
            controls=[
                self.model_status_icon,
                self.model_status_text,
            ],
            spacing=PADDING_SMALL,
        )
        
        model_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("模型设置", size=14, weight=ft.FontWeight.W_500),
                    self.model_dropdown,
                    self.model_info_text,
                    ft.Container(height=PADDING_SMALL),

                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 初始化模型状态
        self._init_model_status()
        
        # 输出设置区域
        # 音频模式选择
        self.audio_mode_radio = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="vocals", label="仅保留人声"),
                    ft.Radio(value="instrumental", label="仅保留背景音"),
                    ft.Radio(value="both", label="输出两个版本（人声+背景音）"),
                ],
                spacing=PADDING_SMALL // 2,
            ),
            value="vocals",
        )
        
        # 视频编码设置
        self.video_codec_dropdown = workspace_dropdown(
            label="视频编码",
            options=[
                ft.dropdown.Option(key="copy", text="复制视频流 (最快，推荐)"),
                ft.dropdown.Option(key="h264", text="H.264 (兼容性最好)"),
                ft.dropdown.Option(key="h265", text="H.265/HEVC (体积更小)"),
            ],
            value="copy",
            width=300,
            dense=True,
            text_size=13,
        )
        
        # 音频格式设置
        self.audio_codec_dropdown = workspace_dropdown(
            label="音频编码",
            options=[
                ft.dropdown.Option(key="aac", text="AAC (推荐)"),
                ft.dropdown.Option(key="mp3", text="MP3"),
                ft.dropdown.Option(key="opus", text="Opus (高质量)"),
            ],
            value="aac",
            width=300,
            dense=True,
            text_size=13,
        )
        
        # 输出模式选择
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
        default_output = self.config_service.get_output_dir() / "video_vocal_separation"
        
        self.output_dir_field = workspace_text_field(
            label="输出目录",
            value=str(default_output),
            read_only=True,
            dense=True,
            expand=True,
            disabled=True,  # 默认禁用
        )
        
        self.browse_output_button = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=lambda _: self._page.run_task(self._on_browse_output),
            disabled=True,  # 默认禁用
        )
        
        output_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("输出设置", size=14, weight=ft.FontWeight.W_500),
                    ft.Text("音频模式:", size=13),
                    self.audio_mode_radio,
                    ft.Container(height=PADDING_SMALL // 2),
                    ft.Row(
                        controls=[
                            self.video_codec_dropdown,
                            self.audio_codec_dropdown,
                        ],
                        spacing=PADDING_MEDIUM,
                    ),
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
        
        progress_section = ft.Column(
            controls=[
                self.progress_text,
                self.progress_bar,
                self.current_file_text,
            ],
            spacing=PADDING_SMALL,
        )
        
        # 底部大按钮
        self.process_button = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.VIDEO_LIBRARY, size=24),
                        ft.Text("开始处理", size=18, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_MEDIUM,
                ),
                on_click=self._on_process_click,
                disabled=True,
                style=ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=PADDING_LARGE * 2, vertical=PADDING_LARGE),
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            alignment=ft.Alignment.CENTER,
        )
        
        # 取消按钮
        self.cancel_button = ft.Button(
            "取消",
            icon=ft.Icons.STOP,
            on_click=self._on_cancel_click,
            visible=False,
            style=ft.ButtonStyle(
                padding=ft.Padding.symmetric(horizontal=24, vertical=12),
            ),
        )
        
        button_row = ft.Row(
            controls=[
                self.cancel_button,
            ],
            spacing=PADDING_MEDIUM,
            alignment=ft.MainAxisAlignment.CENTER,
        )
        
        # 可滚动内容区域
        self.model_dropdown.width = 450
        model_status_row.wrap = True
        for option in output_section.content.controls:
            if isinstance(option, ft.Row) and not any(getattr(c, 'expand', False) for c in option.controls):
                option.wrap = True
        self.content = batch_file_workspace(
            header, file_select_area, self.file_list_view,
            [model_section, output_section], self.process_button,
            status=ft.Column([progress_section, button_row], spacing=4),
            options_width=500,
        )
    
    def _init_empty_state(self) -> None:
        """初始化空状态显示。"""
        self.file_list_view.controls.clear()
        self.file_list_view.controls.append(
            ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Icon(ft.Icons.VIDEO_FILE, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text(
                            "未选择文件",
                            size=14,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        ft.Text(
                            "点击此处选择视频文件",
                            size=12,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_SMALL // 2,
                ),
                height=188,
                alignment=ft.Alignment.CENTER,
                on_click=lambda _: self._page.run_task(self._on_empty_area_click),
                ink=True,
                tooltip="点击选择视频文件",
            )
        )
    
    async def _on_empty_area_click(self) -> None:
        """点击空白区域，触发选择文件。"""
        await self._on_select_files()
    
    async def _on_select_files(self) -> None:
        """选择文件按钮点击事件。"""
        files = await pick_files(
            self._page,
            dialog_title="选择视频文件",
            allowed_extensions=["mp4", "avi", "mkv", "mov", "flv", "wmv", "webm", "m4v", "mpg", "mpeg"],
            allow_multiple=True,
        )
        if files:
            for file in files:
                file_path = Path(file.path)
                if file_path not in self.selected_files:
                    self.selected_files.append(file_path)
            self._update_file_list()
    
    async def _on_select_folder(self) -> None:
        """选择文件夹按钮点击事件。"""
        folder_path = await get_directory_path(
            self._page, dialog_title="选择包含视频的文件夹"
        )
        if folder_path:
            video_extensions = {".mp4", ".avi", ".mkv", ".mov", ".flv", ".wmv", ".webm", ".m4v", ".mpg", ".mpeg"}
            for file_path in Path(folder_path).rglob("*"):
                if file_path.suffix.lower() in video_extensions and file_path not in self.selected_files:
                    self.selected_files.append(file_path)
            self._update_file_list()
    
    def _check_has_audio_stream(self, file_path: Path) -> bool:
        """检测视频文件是否包含音频流。"""
        cache_key = str(file_path)
        if cache_key in self._audio_stream_cache:
            return self._audio_stream_cache[cache_key]
        
        has_audio = True
        try:
            import ffmpeg
            ffprobe_path = self.ffmpeg_service.get_ffprobe_path()
            if ffprobe_path:
                probe = ffmpeg.probe(str(file_path), cmd=ffprobe_path)
                has_audio = any(s.get('codec_type') == 'audio' for s in probe.get('streams', []))
        except Exception:
            has_audio = True  # 检测失败时假设有音频
        
        self._audio_stream_cache[cache_key] = has_audio
        return has_audio
    
    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self.file_list_view.controls.clear()
        
        if not self.selected_files:
            self._init_empty_state()
            self.process_button.content.disabled = True
        else:
            no_audio_count = 0
            for file_path in self.selected_files:
                has_audio = self._check_has_audio_stream(file_path)
                if not has_audio:
                    no_audio_count += 1
                self.file_list_view.controls.append(
                    self._create_file_item(file_path, has_audio)
                )
            
            # 显示警告
            if no_audio_count > 0:
                warning = ft.Container(
                    content=ft.Row([
                        ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=ft.Colors.ORANGE),
                        ft.Text(f"{no_audio_count} 个文件不包含音频流，将被跳过", size=12, color=ft.Colors.ORANGE),
                    ], spacing=8),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                )
                self.file_list_view.controls.insert(0, warning)
            
            self.process_button.content.disabled = False
        
        self._page.update()
    
    def _create_file_item(self, file_path: Path, has_audio: bool = True) -> ft.Container:
        """创建文件列表项。"""
        try:
            file_size = file_path.stat().st_size
            size_text = format_file_size(file_size)
        except Exception:
            size_text = "未知大小"
        
        # 根据是否有音频流显示不同样式
        if has_audio:
            icon = ft.Icon(ft.Icons.VIDEO_FILE, size=20)
            subtitle = size_text
            subtitle_color = ft.Colors.ON_SURFACE_VARIANT
            border_color = None
        else:
            icon = ft.Icon(ft.Icons.VOLUME_OFF, size=20, color=ft.Colors.ORANGE)
            subtitle = f"⚠️ 无音频流 • {size_text}"
            subtitle_color = ft.Colors.ORANGE
            border_color = ft.Colors.ORANGE
        
        container = ft.Container(
            content=ft.Row(
                controls=[
                    icon,
                    ft.Column(
                        controls=[
                            ft.Text(
                                file_path.name,
                                size=13,
                                weight=ft.FontWeight.W_500,
                            ),
                            ft.Text(
                                subtitle,
                                size=11,
                                color=subtitle_color,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CLOSE,
                        icon_size=16,
                        tooltip="移除",
                        on_click=lambda _, fp=file_path: self._remove_file(fp),
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_SMALL,
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
        )
        
        if border_color:
            container.border = ft.Border.all(1, border_color)
        
        return container
    
    def _remove_file(self, file_path: Path) -> None:
        """移除文件。"""
        if file_path in self.selected_files:
            self.selected_files.remove(file_path)
            self._update_file_list()
    
    def _clear_files(self) -> None:
        """清空文件列表。"""
        self.selected_files.clear()
        self._update_file_list()
    
    @model_action
    async def _on_process_click(self, e: ft.ControlEvent) -> None:
        """开始处理按钮点击事件。"""
        if not self.selected_files:
            return
        
        # 开始处理
        self.is_processing = True
        self.process_button.content.disabled = True
        self.cancel_button.visible = True
        self.progress_bar.visible = True
        self.progress_text.visible = True
        self.current_file_text.visible = True
        
        self._page.update()
        
        # 在事件循环中异步处理
        await self._process_files_async()
    
    def _on_cancel_click(self, e: ft.ControlEvent) -> None:
        """取消按钮点击事件。"""
        self.is_processing = False
        self._reset_ui()
    
    async def _process_files_async(self) -> None:
        """处理文件（异步方法，在事件循环中运行）。"""
        import asyncio
        try:
            # 在事件循环中读取 UI 值
            output_mode = self.output_mode_radio.value
            output_dir_value = self.output_dir_field.value
            model_key = self.model_dropdown.value
            audio_mode = self.audio_mode_radio.value
            video_codec = self.video_codec_dropdown.value
            audio_codec = self.audio_codec_dropdown.value
            add_sequence = self.config_service.get_config_value("output_add_sequence", False)
            
            if output_mode == "custom":
                output_dir = Path(output_dir_value)
                output_dir.mkdir(parents=True, exist_ok=True)
            else:
                # 保存到源文件目录，每个文件单独处理
                output_dir = None  # 在循环中为每个文件设置
            
            # 加载模型
            model_info = VOCAL_SEPARATION_MODELS[model_key]
            model_path = vocal_model_path(self.config_service, model_info.filename)
            
            # 检查模型是否已下载
            if not model_path.exists():
                self._show_snackbar("请先下载模型!", ft.Colors.ERROR)
                self._reset_ui()
                return
            
            if self.vocal_service.current_model != model_path.name or self.vocal_service.session is None:
                self._update_progress("正在加载模型...", 0.0)
                await asyncio.to_thread(self.vocal_service.load_model, model_path, invert_output=model_info.invert_output)
                self.model_loaded = True

            # 处理每个文件
            total_files = len(self.selected_files)
            files_to_process = list(self.selected_files)
            
            for i, file_path in enumerate(files_to_process):
                if not self.is_processing:
                    break
                
                self.current_file_text.value = f"正在处理: {file_path.name} ({i+1}/{total_files})"
                self._page.update()
                
                # 如果是保存到源文件目录，使用文件所在目录
                if output_mode == "source":
                    current_output_dir = file_path.parent
                else:
                    current_output_dir = output_dir
                
                self._process_finished = False
                self._pending_progress = None
                
                async def _poll_progress():
                    while not self._process_finished:
                        if self._pending_progress is not None:
                            msg, prog = self._pending_progress
                            self._pending_progress = None
                            self.progress_text.value = msg
                            self.progress_bar.value = prog
                            self._page.update()
                        await asyncio.sleep(0.3)
                
                def progress_callback(message: str, progress: float, _i=i):
                    if self.is_processing:
                        overall_progress = (_i + progress) / total_files
                        self._pending_progress = (message, overall_progress)
                
                poll_task = asyncio.create_task(_poll_progress())
                
                try:
                    await asyncio.to_thread(
                        self._process_single_video,
                        file_path,
                        current_output_dir,
                        progress_callback,
                        audio_mode,
                        video_codec,
                        audio_codec,
                        add_sequence,
                    )
                except Exception as e:
                    import traceback
                    error_detail = traceback.format_exc()
                    logger.error(f"处理文件失败: {file_path.name}")
                    logger.error(error_detail)
                    self._show_snackbar(f"处理 {file_path.name} 失败: {e}", ft.Colors.ERROR)
                finally:
                    self._process_finished = True
                    await poll_task
            
            if self.is_processing:
                self._update_progress("处理完成!", 1.0)
                self._show_snackbar(f"成功处理 {total_files} 个文件", ft.Colors.GREEN)
            
        except Exception as e:
            self._show_snackbar(f"处理失败: {e}", ft.Colors.ERROR)
        finally:
            self._reset_ui()
    
    def _process_single_video(
        self,
        video_path: Path,
        output_dir: Path,
        progress_callback: Callable[[str, float], None],
        audio_mode: str = "vocals",
        video_codec: str = "copy",
        audio_codec: str = "aac",
        add_sequence: bool = False,
    ) -> None:
        """处理单个视频文件。
        
        Args:
            video_path: 视频文件路径
            output_dir: 输出目录
            progress_callback: 进度回调函数
            audio_mode: 音频模式 (vocals/instrumental/both)
            video_codec: 视频编码器
            audio_codec: 音频编码器
            add_sequence: 是否添加序号后缀
        """
        import ffmpeg
        
        # 先检测视频是否有音频流
        ffprobe_path = self.ffmpeg_service.get_ffprobe_path()
        if not ffprobe_path:
            raise RuntimeError("未找到 FFprobe")
        
        try:
            probe = ffmpeg.probe(str(video_path), cmd=ffprobe_path)
            has_audio = any(stream['codec_type'] == 'audio' for stream in probe['streams'])
            if not has_audio:
                raise RuntimeError("视频文件不包含音频流，无法进行人声分离")
        except ffmpeg.Error as e:
            raise RuntimeError(f"无法读取视频信息: {e.stderr.decode('utf-8', errors='ignore') if e.stderr else str(e)}")
        
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            
            # 1. 提取音频
            progress_callback("提取音频...", 0.1)
            audio_file = temp_path / "audio.wav"
            
            try:
                stream = ffmpeg.input(str(video_path))
                stream = ffmpeg.output(stream, str(audio_file), acodec='pcm_s16le', ac=2, ar=44100)
                ffmpeg.run(
                    stream,
                    cmd=self.ffmpeg_service.get_ffmpeg_path(),
                    overwrite_output=True,
                    capture_stdout=True,
                    capture_stderr=True,
                    quiet=True
                )
            except ffmpeg.Error as e:
                raise RuntimeError(f"提取音频失败: {e.stderr.decode('utf-8', errors='ignore') if e.stderr else str(e)}")
            
            # 2. 分离人声
            progress_callback("分离人声...", 0.2)
            
            def vocal_progress_callback(message: str, progress: float):
                # 将 0.2-0.8 的进度映射到人声分离
                overall_progress = 0.2 + progress * 0.6
                progress_callback(f"分离人声: {message}", overall_progress)
            
            vocals_path, instrumental_path = self.vocal_service.separate(
                audio_file,
                temp_path,
                vocal_progress_callback,
                output_format='wav',
                output_sample_rate=None,
            )
            
            # 3. 根据用户选择合并视频
            progress_callback("合并视频...", 0.85)
            
            # 生成输出文件名
            stem = video_path.stem
            ext = video_path.suffix
            
            if audio_mode == "vocals":
                # 仅保留人声
                output_path = output_dir / f"{stem}_vocals{ext}"
                output_path = get_unique_path(output_path, add_sequence=add_sequence)
                self._merge_video_audio(
                    video_path,
                    vocals_path,
                    output_path,
                    video_codec,
                    audio_codec
                )
            elif audio_mode == "instrumental":
                # 仅保留背景音
                output_path = output_dir / f"{stem}_instrumental{ext}"
                output_path = get_unique_path(output_path, add_sequence=add_sequence)
                self._merge_video_audio(
                    video_path,
                    instrumental_path,
                    output_path,
                    video_codec,
                    audio_codec
                )
            else:  # both
                # 输出两个版本
                vocals_output = output_dir / f"{stem}_vocals{ext}"
                instrumental_output = output_dir / f"{stem}_instrumental{ext}"
                
                self._merge_video_audio(
                    video_path,
                    vocals_path,
                    vocals_output,
                    video_codec,
                    audio_codec
                )
                
                self._merge_video_audio(
                    video_path,
                    instrumental_path,
                    instrumental_output,
                    video_codec,
                    audio_codec
                )
            
            progress_callback("完成!", 1.0)
    
    def _merge_video_audio(
        self,
        video_path: Path,
        audio_path: Path,
        output_path: Path,
        video_codec: str,
        audio_codec: str
    ) -> None:
        """合并视频和音频。
        
        Args:
            video_path: 视频文件路径
            audio_path: 音频文件路径
            output_path: 输出文件路径
            video_codec: 视频编码器
            audio_codec: 音频编码器
        """
        import ffmpeg
        
        try:
            # 读取视频和音频流
            video_stream = ffmpeg.input(str(video_path))
            audio_stream = ffmpeg.input(str(audio_path))
            
            # 视频编码设置
            if video_codec == "copy":
                v_codec = "copy"
            elif video_codec == "h264":
                v_codec = "libx264"
            elif video_codec == "h265":
                v_codec = "libx265"
            else:
                v_codec = "copy"
            
            # 音频编码设置
            if audio_codec == "aac":
                a_codec = "aac"
                audio_bitrate = "192k"
            elif audio_codec == "mp3":
                a_codec = "libmp3lame"
                audio_bitrate = "192k"
            elif audio_codec == "opus":
                a_codec = "libopus"
                audio_bitrate = "128k"
            else:
                a_codec = "aac"
                audio_bitrate = "192k"
            
            # 合并视频和音频
            output_kwargs = {
                'vcodec': v_codec,
                'acodec': a_codec,
            }
            
            # 如果不是复制音频，设置比特率
            if audio_codec != "copy":
                output_kwargs['audio_bitrate'] = audio_bitrate
            
            stream = ffmpeg.output(
                video_stream.video,
                audio_stream.audio,
                str(output_path),
                **output_kwargs
            )
            
            ffmpeg.run(
                stream,
                cmd=self.ffmpeg_service.get_ffmpeg_path(),
                overwrite_output=True,
                capture_stdout=True,
                capture_stderr=True,
                quiet=True
            )
            
        except ffmpeg.Error as e:
            raise RuntimeError(f"合并视频失败: {e.stderr.decode('utf-8', errors='ignore') if e.stderr else str(e)}")
    
    def _update_progress(self, message: str, progress: float) -> None:
        """更新进度显示。"""
        self.progress_text.value = message
        self.progress_bar.value = progress
        self._page.update()
    
    def _reset_ui(self) -> None:
        """重置UI状态。"""
        self.is_processing = False
        self.process_button.content.disabled = False
        self.cancel_button.visible = False
        self.progress_bar.visible = False
        self.progress_text.visible = False
        self.current_file_text.visible = False
        self._page.update()
    
    def _show_snackbar(self, message: str, bgcolor: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=bgcolor,
        )
        self._page.show_dialog(snackbar)
    
    def _on_model_change(self, e: ft.ControlEvent) -> None:
        """模型选择变化事件。"""
        # 如果之前有模型已加载，先卸载
        if self.model_loaded:
            self.vocal_service.unload_model()
            self.model_loaded = False
        
        self._update_model_status()

    def _init_model_status(self) -> None:
        """初始化模型状态（不调用 update）。"""
        model_key = self.model_dropdown.value
        model_info = VOCAL_SEPARATION_MODELS[model_key]
        model_path = vocal_model_path(self.config_service, model_info.filename)
        
        # 更新模型信息显示
        self.model_info_text.value = f"质量: {model_info.quality} | 特点: {model_info.performance}"
        
        if model_path.exists():
            # 模型已下载
            file_size = model_path.stat().st_size
            size_mb = file_size / (1024 * 1024)
            
            if self.model_loaded:
                # 模型已加载
                message = f"模型就绪 ({size_mb:.1f}MB)"
                self._update_model_status_ui("ready", message)
            else:
                # 模型已下载但未加载
                message = f"已下载 ({size_mb:.1f}MB) - 未加载"
                self._update_model_status_ui("unloaded", message)
        else:
            # 模型未下载
            message = f"未下载 (需下载 {model_info.size_mb}MB)"
            self._update_model_status_ui("need_download", message)
    
    def _update_model_status_ui(self, status: str, message: str) -> None:
        """更新模型状态 UI 显示。
        
        Args:
            status: 状态类型 (loading, ready, unloaded, need_download, error)
            message: 状态消息
        """
        if status == "loading":
            self.model_status_icon.name = ft.Icons.HOURGLASS_EMPTY
            self.model_status_icon.color = ft.Colors.BLUE
        elif status == "ready":
            self.model_status_icon.name = ft.Icons.CHECK_CIRCLE
            self.model_status_icon.color = ft.Colors.GREEN
        elif status == "unloaded":
            self.model_status_icon.name = ft.Icons.DOWNLOAD_DONE
            self.model_status_icon.color = ft.Colors.GREY
        elif status == "need_download":
            self.model_status_icon.name = ft.Icons.CLOUD_DOWNLOAD
            self.model_status_icon.color = ft.Colors.ORANGE
        elif status == "error":
            self.model_status_icon.name = ft.Icons.ERROR
            self.model_status_icon.color = ft.Colors.RED
        
        self.model_status_text.value = message
    
    def _update_model_status(self) -> None:
        """更新模型状态显示（已添加到页面后调用）。"""
        self._init_model_status()
        
        # 只有在已添加到页面后才调用 update
        try:
            self._page.update()
        except Exception:
            pass

    def _on_output_mode_change(self, e: ft.ControlEvent) -> None:
        """输出模式变化事件。"""
        mode = e.control.value
        is_custom = mode == "custom"
        
        self.output_dir_field.disabled = not is_custom
        self.browse_output_button.disabled = not is_custom
        
        self._page.update()
    
    async def _on_browse_output(self) -> None:
        """浏览输出目录按钮点击事件。"""
        folder_path = await get_directory_path(self._page, dialog_title="选择输出目录")
        if folder_path:
            self.output_dir_field.value = folder_path
            self._page.update()
    
    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。"""
        if self.on_back:
            self.on_back()
    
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
            snackbar = ft.SnackBar(content=ft.Text(f"已添加 {added_count} 个文件"), bgcolor=ft.Colors.GREEN)
            self._page.show_dialog(snackbar)
        elif skipped_count > 0:
            snackbar = ft.SnackBar(content=ft.Text("视频人声分离不支持该格式"), bgcolor=ft.Colors.ORANGE)
            self._page.show_dialog(snackbar)
        self._page.update()
    
    def _release_sessions(self):
        self.vocal_service.unload_model()
        self.model_loaded = False

    def _dispose_tool(self) -> None:
        """清理视图资源，释放内存。
        
        在视图被销毁时调用，确保所有资源被正确释放。
        """
        import gc
        
        try:
            # 1. 卸载人声分离模型
            if self.vocal_service:
                self.vocal_service.unload_model()
            
            # 2. 清空文件列表
            if self.selected_files:
                self.selected_files.clear()
            
            # 3. 清除回调引用，打破循环引用
            self.on_back = None
            
            # 4. 清除 UI 内容
            self.content = None
            
            # 5. 强制垃圾回收
            gc.collect()
            
            logger.info("视频人声分离视图资源已清理")
        except Exception as e:
            logger.warning(f"清理视频人声分离视图资源时出错: {e}")
