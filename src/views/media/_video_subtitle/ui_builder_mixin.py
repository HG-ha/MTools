# -*- coding: utf-8 -*-
"""视频配字幕视图：主工作台布局构建、视频文件列表与拖拽导入。"""

from __future__ import annotations

from pathlib import Path
import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import (
    FileWorkspaceColumn,
    batch_file_workspace,
    compact_choices,
    tool_header,
    workspace_dropdown,
    workspace_text_field,
)
from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_LARGE,
    WHISPER_MODELS,
    SENSEVOICE_MODELS,
    DEFAULT_WHISPER_MODEL_KEY,
    DEFAULT_SENSEVOICE_MODEL_KEY,
    DEFAULT_VAD_MODEL_KEY,
    DEFAULT_VOCAL_MODEL_KEY,
    VAD_MODELS,
    VOCAL_SEPARATION_MODELS,
    SenseVoiceModelInfo,
    WhisperModelInfo,
)
from services import ConfigService, FFmpegService, SpeechRecognitionService, TranslateService, VADService, VocalSeparationService, AISubtitleFixService, SUPPORTED_LANGUAGES
from utils import format_file_size, logger, get_unique_path
from views.media.ffmpeg_install_view import FFmpegInstallView
from ._compat import pick_files


class VideoSubtitleUiBuilderMixin:
    """视频配字幕视图：主工作台布局构建、视频文件列表与拖拽导入。"""

    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 检查 FFmpeg 是否可用
        is_ffmpeg_available, _ = self.ffmpeg_service.is_ffmpeg_available()
        if not is_ffmpeg_available:
            self.padding = ft.Padding.all(0)
            self.content = FFmpegInstallView(
                self._page,
                self.ffmpeg_service,
                on_back=self._on_back_click,
                tool_name="视频配字幕"
            )
            return
        
        # 顶部：标题和返回按钮
        header = tool_header('视频配字幕', "", self._on_back_click)
        
        # 文件选择区域
        self.file_list_view = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            spacing=PADDING_SMALL,
            scroll=ft.ScrollMode.ADAPTIVE,
        )
        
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
                                "支持 MP4、AVI、MKV、MOV 等常见视频格式",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    margin=ft.Margin.only(left=4, bottom=4),
                ),
                SurfaceContainer(
                    content=self.file_list_view,
                    height=150,
                    border=ft.Border.all(1, ft.Colors.OUTLINE),
                    border_radius=BORDER_RADIUS_MEDIUM,
                    padding=PADDING_MEDIUM,
                ),
            ],
            spacing=PADDING_MEDIUM,
        )
        
        # 语音识别引擎选择
        self.engine_selector = ft.RadioGroup(
            content=ft.Row(
                controls=[
                    ft.Radio(value="whisper", label="Whisper（多语言）"),
                    ft.Radio(value="sensevoice", label="SenseVoice（中文优化）"),
                ],
                spacing=PADDING_LARGE,
            ),
            value=self.current_engine,
            on_change=self._on_engine_change,
        )
        
        # 模型选择 - 根据当前引擎初始化
        if self.current_engine == "sensevoice":
            model_options = [
                ft.dropdown.Option(key=k, text=v.display_name)
                for k, v in SENSEVOICE_MODELS.items()
            ]
        else:
            model_options = [
                ft.dropdown.Option(key=k, text=v.display_name)
                for k, v in WHISPER_MODELS.items()
            ]
        
        self.model_dropdown = workspace_dropdown(
            label="选择模型",
            width=420,
            options=model_options,
            value=self.current_model_key,
            on_select=self._on_model_change,
        )
        
        # 模型状态
        self.model_status_icon = ft.Icon(
            ft.Icons.HOURGLASS_EMPTY,
            size=20,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.model_status_text = ft.Text(
            "正在检查模型...",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        model_status_row = ft.Row(
            controls=[
                self.model_status_icon,
                self.model_status_text,
            ],
            spacing=PADDING_SMALL,
        )

        recognition_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("语音识别设置", size=14, weight=ft.FontWeight.W_500),
                    self.engine_selector,
                    ft.Row(
                        controls=[self.model_dropdown],
                        spacing=PADDING_MEDIUM,
                    ),

                ],
                spacing=PADDING_SMALL,
            ),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=PADDING_MEDIUM,
        )
        
        # === 预处理设置 ===
        # VAD 设置
        self.vad_checkbox = ft.Checkbox(
            label="启用 VAD 智能分片",
            value=self.use_vad,
            on_change=self._on_vad_change,
        )
        
        self.vad_status_icon = ft.Icon(
            ft.Icons.CLOUD_DOWNLOAD,
            size=16,
            color=ft.Colors.ORANGE,
        )
        self.vad_status_text = ft.Text(
            "未加载",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        vad_row = compact_choices(
            [self.vad_checkbox],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        
        vad_hint = ft.Text(
            "在静音处智能分片，避免在说话中间切断",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 人声分离设置
        self.vocal_checkbox = ft.Checkbox(
            label="启用人声分离（降噪）",
            value=self.use_vocal_separation,
            on_change=self._on_vocal_change,
        )
        
        # 人声分离模型选择
        vocal_model_options = []
        for model_key, model_info in VOCAL_SEPARATION_MODELS.items():
            prefix = "[伴奏]" if model_info.invert_output else "[人声]"
            option_text = f"{prefix} {model_info.display_name}"
            vocal_model_options.append(
                ft.dropdown.Option(key=model_key, text=option_text)
            )
        
        self.vocal_model_dropdown = workspace_dropdown(
            options=vocal_model_options,
            value=self.current_vocal_model_key,
            label="降噪模型",
            hint_text="选择人声分离模型",
            on_select=self._on_vocal_model_change,
            width=300,
            dense=True,
            text_size=12,
            disabled=not self.use_vocal_separation,
        )
        
        self.vocal_status_icon = ft.Icon(
            ft.Icons.CLOUD_DOWNLOAD,
            size=16,
            color=ft.Colors.ORANGE,
        )
        self.vocal_status_text = ft.Text(
            "未加载",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        vocal_status_row = ft.Row(
            controls=[

            ],
            spacing=PADDING_SMALL,
        )
        
        vocal_hint = ft.Text(
            "对嘈杂音频进行人声分离，去除背景音乐和噪音（处理时间会增加）",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        preprocess_hint = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.TIPS_AND_UPDATES, size=14, color=ft.Colors.PRIMARY),
                    ft.Text(
                        "推荐：同时启用 VAD 和人声分离可获得最佳识别效果",
                        size=11,
                        color=ft.Colors.PRIMARY,
                    ),
                ],
                spacing=4,
            ),
            padding=ft.Padding.only(bottom=4),
        )
        
        # === AI 字幕修复设置 ===
        self.ai_fix_checkbox = ft.Checkbox(
            label="启用 AI 修复字幕",
            value=self.use_ai_fix,
            on_change=self._on_ai_fix_change,
        )
        
        self.ai_fix_base_url_field = workspace_text_field(
            label="Base URL",
            value=self.ai_fix_base_url,
            hint_text="https://api.openai.com/v1",
            on_change=self._on_ai_fix_config_change,
            width=300,
            dense=True,
            text_size=12,
            disabled=not self.use_ai_fix,
        )

        self.ai_fix_api_key_field = workspace_text_field(
            label="API Key",
            value=self.ai_fix_api_key,
            password=True,
            can_reveal_password=True,
            hint_text="sk-...",
            on_change=self._on_ai_fix_config_change,
            width=300,
            dense=True,
            text_size=12,
            disabled=not self.use_ai_fix,
        )

        self.ai_fix_model_field = workspace_text_field(
            label="模型名称",
            value=self.ai_fix_model,
            hint_text="gpt-4o-mini",
            on_change=self._on_ai_fix_config_change,
            width=300,
            dense=True,
            text_size=12,
            disabled=not self.use_ai_fix,
        )

        ai_fix_hint = ft.Text(
            "使用 OpenAI 兼容接口修复识别结果中的错词、同音字等问题，也可用作下方的 AI 翻译引擎",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # === 标点恢复设置 ===
        self.punctuation_checkbox = ft.Checkbox(
            label="启用标点恢复",
            value=self.use_punctuation,
            on_change=self._on_punctuation_change,
        )
        
        punctuation_hint = ft.Text(
            "使用 AI 模型优化或添加标点符号，提升识别结果的可读性",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # === 字幕分段设置 ===
        self.subtitle_split_checkbox = ft.Checkbox(
            label="在标点处自动分段",
            value=self.subtitle_split_by_punctuation,
            on_change=self._on_subtitle_split_change,
        )
        
        self.subtitle_keep_punct_checkbox = ft.Checkbox(
            label="保留结尾标点",
            value=self.subtitle_keep_ending_punctuation,
            on_change=self._on_subtitle_keep_punct_change,
        )
        
        self.subtitle_length_slider = ft.Slider(
            min=15,
            max=60,
            divisions=9,
            value=self.subtitle_max_length,
            label="{value} 字/段",
            on_change=self._on_subtitle_length_change,
            expand=True,
        )
        
        self.subtitle_length_text = ft.Text(
            f"每段最大 {self.subtitle_max_length} 字",
            size=12,
        )
        
        subtitle_settings_hint = ft.Text(
            "较短的分段更易阅读，建议 25-35 字/段",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        preprocess_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("预处理设置", size=14, weight=ft.FontWeight.W_500),
                    preprocess_hint,
                    vad_row,
                    vad_hint,
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                    self.vocal_checkbox,
                    self.vocal_model_dropdown,
                    vocal_status_row,
                    vocal_hint,
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                    self.ai_fix_checkbox,
                    self.ai_fix_base_url_field,
                    self.ai_fix_api_key_field,
                    self.ai_fix_model_field,
                    ai_fix_hint,
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                    self.punctuation_checkbox,
                    punctuation_hint,
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                    ft.Text("字幕分段设置", size=13, weight=ft.FontWeight.W_500),
                    compact_choices(
                        [
                            self.subtitle_split_checkbox,
                            self.subtitle_keep_punct_checkbox,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.subtitle_length_text,
                            self.subtitle_length_slider,
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    subtitle_settings_hint,
                ],
                spacing=4,
            ),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=PADDING_MEDIUM,
        )
        
        # 字幕样式设置
        # 字体选择 - 当前选择的字体
        self.current_font_key = self.system_fonts[0][0] if self.system_fonts else "System"
        self.current_font_display = self.system_fonts[0][1] if self.system_fonts else "系统默认"
        self.custom_font_path = None  # 自定义字体文件路径（临时使用）
        
        # 字体选择器显示当前字体
        self.font_display_text = ft.Text(
            self.current_font_display,
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        
        self.font_selector_tile = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.FONT_DOWNLOAD_OUTLINED, size=20, color=ft.Colors.PRIMARY),
                    ft.Container(width=8),
                    ft.Column(
                        controls=[
                            ft.Text("字体", size=13, weight=ft.FontWeight.W_500),
                            self.font_display_text,
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=ft.Colors.OUTLINE),
                ],
                alignment=ft.MainAxisAlignment.START,
            ),
            padding=PADDING_SMALL,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            ink=True,
            on_click=self._open_font_selector_dialog,
            width=200,
        )
        
        # 字体与样式 16:9 视频画面实时预览画布
        self.font_preview_text = ft.Text(
            "字幕预览 Subtitle Preview 123",
            size=14,
            weight=ft.FontWeight.W_500,
            font_family=self.current_font_key if self.current_font_key != "System" else None,
            color="#FFFFFF",
            text_align=ft.TextAlign.CENTER,
        )
        self._font_preview_sub_box = ft.Container(
            content=self.font_preview_text,
            width=240,
            alignment=ft.Alignment.CENTER,
        )
        self._font_preview_stage = ft.Container(
            content=self._font_preview_sub_box,
            width=304,
            height=171,
            alignment=ft.Alignment.BOTTOM_CENTER,
            padding=ft.Padding.only(left=8, right=8, top=10, bottom=10),
        )
        self.font_preview = ft.Container(
            content=ft.Stack(
                controls=[
                    ft.Container(
                        width=304,
                        height=171,
                        gradient=ft.LinearGradient(
                            begin=ft.Alignment.TOP_LEFT,
                            end=ft.Alignment.BOTTOM_RIGHT,
                            colors=["#2A3441", "#182028", "#0F141A"],
                        ),
                    ),
                    ft.Container(
                        content=ft.Text("16:9 实时预览", size=10, color=ft.Colors.with_opacity(0.45, ft.Colors.WHITE)),
                        left=8,
                        top=6,
                    ),
                    self._font_preview_stage,
                ],
                width=304,
                height=171,
            ),
            width=304,
            height=171,
            border_radius=BORDER_RADIUS_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

        # 字体大小
        self.font_size_field = workspace_text_field(
            label="字号",
            value="24",
            width=80,
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_style_preview_change,
        )
        
        # 字体颜色
        self.font_color_dropdown = workspace_dropdown(
            label="颜色",
            width=120,
            options=[
                ft.dropdown.Option(key="&HFFFFFF", text="白色"),
                ft.dropdown.Option(key="&H00FFFF", text="黄色"),
                ft.dropdown.Option(key="&H00FF00", text="绿色"),
                ft.dropdown.Option(key="&HFF0000", text="蓝色"),
                ft.dropdown.Option(key="&H0000FF", text="红色"),
                ft.dropdown.Option(key="&H000000", text="黑色"),
            ],
            value="&HFFFFFF",
            on_select=self._on_style_preview_change,
        )
        
        # 字体粗细
        self.font_weight_dropdown = workspace_dropdown(
            label="粗细",
            width=100,
            options=[
                ft.dropdown.Option(key="normal", text="常规"),
                ft.dropdown.Option(key="bold", text="粗体"),
                ft.dropdown.Option(key="light", text="细体"),
            ],
            value="normal",
            on_select=self._on_style_preview_change,
        )
        
        # 描边宽度（支持无描边）
        self.outline_width_dropdown = workspace_dropdown(
            label="描边",
            width=100,
            options=[
                ft.dropdown.Option(key="0", text="无描边"),
                ft.dropdown.Option(key="1", text="细 (1px)"),
                ft.dropdown.Option(key="2", text="中 (2px)"),
                ft.dropdown.Option(key="3", text="粗 (3px)"),
                ft.dropdown.Option(key="4", text="超粗 (4px)"),
            ],
            value="2",
            on_select=self._on_style_preview_change,
        )
        
        # 描边颜色
        self.outline_color_dropdown = workspace_dropdown(
            label="描边颜色",
            width=110,
            options=[
                ft.dropdown.Option(key="&H000000", text="黑色"),
                ft.dropdown.Option(key="&HFFFFFF", text="白色"),
                ft.dropdown.Option(key="&H404040", text="深灰色"),
            ],
            value="&H000000",
            on_select=self._on_style_preview_change,
        )
        
        # 字幕位置
        self.position_dropdown = workspace_dropdown(
            label="位置",
            width=100,
            options=[
                ft.dropdown.Option(key="bottom", text="底部"),
                ft.dropdown.Option(key="top", text="顶部"),
                ft.dropdown.Option(key="center", text="居中"),
            ],
            value="bottom",
            on_select=self._on_style_preview_change,
        )
        
        # 边距
        self.margin_field = workspace_text_field(
            label="边距",
            value="20",
            width=70,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix="px",
            on_change=self._on_style_preview_change,
        )
        
        # 最大宽度（自动换行）
        self.max_width_field = workspace_text_field(
            label="最大宽度",
            value="80",
            width=90,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix="%",
            tooltip="超过此宽度自动换行",
            on_change=self._on_style_preview_change,
        )
        self._refresh_live_style_preview(update_ui=False)
        
        # 左侧：字体和样式设置
        style_left_column = ft.Column(
            controls=[
                ft.Row([
                    self.font_selector_tile,
                    self.font_size_field,
                    self.font_weight_dropdown,
                ], spacing=PADDING_SMALL),
                ft.Row([
                    self.font_color_dropdown,
                    self.outline_width_dropdown,
                    self.outline_color_dropdown,
                ], spacing=PADDING_SMALL),
                ft.Row([
                    self.position_dropdown,
                    self.margin_field,
                    self.max_width_field,
                ], spacing=PADDING_SMALL),
            ],
            spacing=PADDING_SMALL,
        )
        
        # 右侧：预览效果
        style_right_column = ft.Container(
            content=ft.Column([
                ft.Text("预览效果:", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                self.font_preview,
            ], spacing=PADDING_SMALL, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            expand=True,
            alignment=ft.Alignment.CENTER,
        )
        
        subtitle_style_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("字幕样式", size=14, weight=ft.FontWeight.W_500),
                    ft.Row(
                        controls=[
                            style_left_column,
                            ft.VerticalDivider(width=1),
                            style_right_column,
                        ],
                        spacing=PADDING_MEDIUM,
                        expand=True,
                    ),
                ],
                spacing=PADDING_SMALL,
            ),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=PADDING_MEDIUM,
        )
        
        # 多语言翻译设置
        self.translate_checkbox = ft.Checkbox(
            label="启用字幕翻译",
            value=self.enable_translation,
            on_change=self._on_translate_toggle,
        )
        
        # 翻译引擎选择
        self.translate_engine_dropdown = workspace_dropdown(
            label="翻译引擎",
            width=150,
            options=[
                ft.dropdown.Option(key="bing", text="Bing 翻译"),
                ft.dropdown.Option(key="ai", text="AI 翻译"),
            ],
            value=self.translate_engine,
            disabled=True,
            on_select=self._on_translate_engine_change,
            tooltip="Bing 免费无需配置；AI 翻译复用「预处理设置」中的 Base URL / API Key / 模型",
        )
        
        self.translate_engine_hint = ft.Text(
            "Bing 翻译：免费，无需配置",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        # 语言选项
        language_options = [
            ft.dropdown.Option(key=code, text=name) 
            for code, name in SUPPORTED_LANGUAGES.items()
        ]
        
        self.target_lang_dropdown = workspace_dropdown(
            label="目标语言",
            width=150,
            options=language_options,
            value=self.target_language,
            disabled=True,  # 默认禁用，勾选启用翻译后才可用
            on_select=self._on_target_lang_change,
        )
        
        # 翻译模式选项
        self.translate_mode_dropdown = workspace_dropdown(
            label="字幕模式",
            width=180,
            options=[
                ft.dropdown.Option(key="replace", text="替换原文"),
                ft.dropdown.Option(key="bilingual", text="双语字幕"),
                ft.dropdown.Option(key="bilingual_top", text="双语(译文在上)"),
            ],
            value="bilingual",
            disabled=True,
            tooltip="替换原文仅显示翻译，双语同时显示原文和翻译",
        )
        
        # 双语字幕行距
        self.bilingual_spacing_field = workspace_text_field(
            label="行距",
            value=str(self.bilingual_line_spacing),
            width=80,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix="px",
            disabled=True,
            on_change=self._on_bilingual_spacing_change,
            tooltip="双语字幕两行之间的距离（像素）",
        )
        
        translate_settings_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row([
                        ft.Text("多语言字幕", size=14, weight=ft.FontWeight.W_500),
                    ]),
                    compact_choices([
                        self.translate_checkbox,
                        self.translate_engine_dropdown,
                        self.target_lang_dropdown,
                        self.translate_mode_dropdown,
                        self.bilingual_spacing_field,
                    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    self.translate_engine_hint,
                ],
                spacing=PADDING_SMALL,
            ),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=PADDING_MEDIUM,
        )
        
        # 输出设置
        self.output_mode = ft.RadioGroup(
            content=ft.Column([
                ft.Radio(value="same", label="输出到源文件目录"),
                ft.Radio(value="custom", label="自定义输出目录"),
            ]),
            value="same",
            on_change=lambda e: self._on_output_mode_change(),
        )
        
        default_output_dir = str(self.config_service.get_output_dir())
        
        self.output_dir_field = workspace_text_field(
            label="输出目录",
            value=default_output_dir,
            disabled=True,
            expand=True,
            read_only=True,
        )
        
        self.output_dir_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="选择目录",
            disabled=True,
            on_click=lambda _: self._page.run_task(self._select_output_dir),
        )
        
        # 输出选项
        self.export_subtitle_checkbox = ft.Checkbox(
            label="同时导出字幕文件",
            value=self.config_service.get_config_value("video_subtitle_export_subtitle", False),
            on_change=self._on_export_subtitle_change,
            tooltip="导出独立的字幕文件，方便二次编辑",
        )
        
        self.subtitle_format_dropdown = workspace_dropdown(
            label="字幕格式",
            width=120,
            options=[
                ft.dropdown.Option(key="srt", text="SRT"),
                ft.dropdown.Option(key="ass", text="ASS"),
            ],
            value=self.config_service.get_config_value("video_subtitle_format", "srt"),
            disabled=True,
            on_select=self._on_subtitle_format_change,
        )
        
        self.only_subtitle_checkbox = ft.Checkbox(
            label="仅导出字幕（不烧录视频）",
            value=self.config_service.get_config_value("video_subtitle_only_subtitle", False),
            on_change=self._on_only_subtitle_change,
            disabled=True,
            tooltip="只生成字幕文件，不生成带字幕的视频",
        )
        
        export_subtitle_hint = ft.Text(
            "导出字幕文件后可使用其他软件进行二次编辑",
            size=10,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        
        output_settings_area = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("输出设置:", size=14, weight=ft.FontWeight.W_500),
                    self.output_mode,
                    ft.Row(
                        controls=[
                            self.output_dir_field,
                            self.output_dir_btn,
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                    compact_choices([
                        self.export_subtitle_checkbox,
                        self.subtitle_format_dropdown,
                        self.only_subtitle_checkbox,
                    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    export_subtitle_hint,
                ],
                spacing=PADDING_SMALL,
            ),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=PADDING_MEDIUM,
        )
        
        # 处理进度
        self.progress_text = ft.Text(
            "",
            size=14,
            weight=ft.FontWeight.W_500,
            visible=False,
        )
        
        self.progress_bar = ft.ProgressBar(
            value=0,
            visible=False,
        )
        
        # 开始处理按钮
        self.process_btn: ft.Container = ft.Container(
            content=ft.Button(
                content=ft.Row(
                    controls=[
                        ft.Icon(ft.Icons.SUBTITLES, size=24),
                        ft.Text("开始配字幕", size=18, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=PADDING_MEDIUM,
                ),
                on_click=self._start_processing,
                disabled=True,
                style=ft.ButtonStyle(
                    padding=ft.Padding.symmetric(horizontal=PADDING_LARGE * 2, vertical=PADDING_LARGE),
                    shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
                ),
            ),
            alignment=ft.Alignment.CENTER,
        )
        
        # 可滚动内容区域
        self.engine_selector.content.wrap = True
        model_status_row.wrap = True
        vocal_status_row.wrap = True
        preprocess_hint.content.controls[1].expand = True
        for row in style_left_column.controls:
            row.wrap = True
        style_right_column.expand = None
        subtitle_style_area.content.controls[1] = ft.Column(
            [style_left_column, style_right_column], spacing=12,
        )
        self.content = batch_file_workspace(
            header, file_select_area, self.file_list_view,
            [recognition_area, preprocess_area, subtitle_style_area,
             translate_settings_area, output_settings_area],
            self.process_btn, status=ft.Column([self.progress_text, self.progress_bar], spacing=4),
            options_width=500,
        )
        
        # 初始化模型状态
        self._init_model_status()
        
        # 初始化 VAD 和人声分离 UI 状态
        self._init_vad_status()
        self._init_vocal_status()

    def _init_empty_state(self) -> None:
        """初始化空文件列表状态。"""
        self.file_list_view.controls.clear()
        self.file_list_view.controls.append(
            ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Icon(
                            ft.Icons.VIDEO_FILE,
                            size=48,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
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
                height=118,
                alignment=ft.Alignment.CENTER,
                on_click=lambda _: self._page.run_task(self._on_select_files),
                ink=True,
            )
        )

    async def _on_select_files(self) -> None:
        """选择文件。"""
        files = await pick_files(
            self._page,
            dialog_title="选择视频文件",
            allowed_extensions=["mp4", "avi", "mkv", "mov", "wmv", "flv", "webm", "m4v"],
            allow_multiple=True,
        )
        if files:
            for f in files:
                file_path = Path(f.path)
                if file_path not in self.selected_files:
                    self.selected_files.append(file_path)
            self._update_file_list()
            self._update_process_button()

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
            has_audio = True
        
        self._audio_stream_cache[cache_key] = has_audio
        return has_audio

    def _update_file_list(self) -> None:
        """更新文件列表显示。"""
        self._update_process_button()
        if not self.selected_files:
            self._init_empty_state()
            return
        
        self.file_list_view.controls.clear()
        no_audio_count = 0
        
        for file_path in self.selected_files:
            try:
                file_size = format_file_size(file_path.stat().st_size)
            except Exception:
                file_size = "未知"
            
            # 检查是否有自定义设置
            file_key = str(file_path)
            has_custom_settings = file_key in self.video_settings
            
            # 检测是否有音频流
            has_audio = self._check_has_audio_stream(file_path)
            if not has_audio:
                no_audio_count += 1
            
            # 根据音频流状态显示不同图标
            if has_audio:
                icon = ft.Icon(ft.Icons.VIDEO_FILE, size=20, color=ft.Colors.PRIMARY)
                size_text = file_size
                size_color = ft.Colors.ON_SURFACE_VARIANT
            else:
                icon = ft.Icon(ft.Icons.VOLUME_OFF, size=20, color=ft.Colors.ORANGE)
                size_text = f"⚠️ 无音频 • {file_size}"
                size_color = ft.Colors.ORANGE
            
            file_row = ft.Row(
                controls=[
                    icon,
                    ft.Text(
                        file_path.name,
                        size=13,
                        expand=True,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(size_text, size=11, color=size_color),
                    # 自定义设置标记
                    ft.Container(
                        content=ft.Text("已设置", size=10, color=ft.Colors.PRIMARY),
                        bgcolor=ft.Colors.PRIMARY_CONTAINER,
                        border_radius=4,
                        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                        visible=has_custom_settings,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.TUNE,
                        icon_size=18,
                        tooltip="单独设置字幕样式",
                        icon_color=ft.Colors.PRIMARY if has_custom_settings else None,
                        on_click=lambda _, p=file_path: self._open_video_settings_dialog(p),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.PREVIEW,
                        icon_size=18,
                        tooltip="预览字幕效果",
                        on_click=lambda _, p=file_path: self._preview_subtitle_effect(p),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CLOSE,
                        icon_size=16,
                        tooltip="移除",
                        on_click=lambda _, p=file_path: self._remove_file(p),
                    ),
                ],
                spacing=PADDING_SMALL,
            )
            self.file_list_view.controls.append(file_row)
        
        # 显示警告
        if no_audio_count > 0:
            warning = ft.Container(
                content=ft.Row([
                    ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=ft.Colors.ORANGE),
                    ft.Text(f"{no_audio_count} 个视频无音频流，无法识别语音生成字幕", size=12, color=ft.Colors.ORANGE),
                ], spacing=8),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            )
            self.file_list_view.controls.insert(0, warning)
        
        self._page.update()

    def _remove_file(self, file_path: Path) -> None:
        """移除文件。"""
        if file_path in self.selected_files:
            self.selected_files.remove(file_path)
        # 清理该视频的自定义设置
        file_key = str(file_path)
        if file_key in self.video_settings:
            del self.video_settings[file_key]
        self._update_file_list()
        self._update_process_button()

    def _clear_files(self) -> None:
        """清空文件列表。"""
        self.selected_files.clear()
        self._update_file_list()
        self._update_process_button()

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
            self._show_snackbar(f"已添加 {added_count} 个文件")
        elif skipped_count > 0:
            snackbar = ft.SnackBar(content=ft.Text("视频字幕不支持该格式"), bgcolor=ft.Colors.ORANGE)
            self._page.show_dialog(snackbar)
