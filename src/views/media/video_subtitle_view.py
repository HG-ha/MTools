# -*- coding: utf-8 -*-
"""视频配字幕视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional, Dict, Any
import flet as ft
from components.model_controls import ModelToolView, attach_model_management, model_action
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
from utils import format_file_size, logger, get_system_fonts, get_unique_path
from utils.file_utils import pick_files, get_directory_path
from views.media._video_subtitle.ui_builder_mixin import VideoSubtitleUiBuilderMixin
from views.media._video_subtitle.preview_and_settings_mixin import VideoSubtitlePreviewSettingsMixin
from views.media._video_subtitle.model_and_font_mixin import VideoSubtitleModelFontMixin
from views.media._video_subtitle.pipeline_export_mixin import VideoSubtitlePipelineExportMixin


class VideoSubtitleView(
    VideoSubtitleUiBuilderMixin,
    VideoSubtitlePreviewSettingsMixin,
    VideoSubtitleModelFontMixin,
    VideoSubtitlePipelineExportMixin,
    ModelToolView,
):
    """视频配字幕视图类。"""

    SUPPORTED_EXTENSIONS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v'}

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None
    ) -> None:
        """初始化视频配字幕视图。
        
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
        
        # 每个视频的独立字幕设置 {file_path: {setting_key: value}}
        self.video_settings: Dict[str, Dict[str, Any]] = {}
        
        # 语音识别相关 - 优先使用 SenseVoice
        self.current_engine: str = self.config_service.get_config_value("video_subtitle_engine", "sensevoice")
        if self.current_engine not in ["whisper", "sensevoice"]:
            self.current_engine = "sensevoice"
        
        if self.current_engine == "sensevoice":
            self.current_model_key: str = DEFAULT_SENSEVOICE_MODEL_KEY
            self.current_model = SENSEVOICE_MODELS[self.current_model_key]
        else:
            self.current_model_key: str = DEFAULT_WHISPER_MODEL_KEY
            self.current_model = WHISPER_MODELS[self.current_model_key]
        
        self.model_loaded: bool = False
        self.model_loading: bool = False
        
        # 初始化服务
        model_dir = self.config_service.get_data_dir() / "models" / "whisper"
        vad_model_dir = self.config_service.get_data_dir() / "models" / "vad"
        vocal_model_dir = self.config_service.get_data_dir() / "models" / "vocal"
        
        # VAD 服务
        self.vad_service: VADService = VADService(vad_model_dir)
        self.vad_loaded: bool = False
        
        # 人声分离服务（用于降噪）
        self.vocal_service: VocalSeparationService = VocalSeparationService(
            vocal_model_dir, 
            ffmpeg_service=self.ffmpeg_service,
            config_service=self.config_service
        )
        self.vocal_loaded: bool = False
        
        # VAD 和人声分离设置（默认启用，效果最好）
        self.use_vad: bool = self.config_service.get_config_value("video_subtitle_use_vad", True)
        self.use_vocal_separation: bool = self.config_service.get_config_value("video_subtitle_use_vocal_separation", True)
        self.current_vocal_model_key: str = self.config_service.get_config_value("video_subtitle_vocal_model_key", DEFAULT_VOCAL_MODEL_KEY)
        if self.current_vocal_model_key not in VOCAL_SEPARATION_MODELS:
            self.current_vocal_model_key = DEFAULT_VOCAL_MODEL_KEY
        
        # AI 字幕修复设置（OpenAI 兼容接口，默认不启用，需要配置 base_url / api_key / 模型）
        self.use_ai_fix: bool = self.config_service.get_config_value("video_subtitle_use_ai_fix", False)
        self.ai_fix_base_url: str = self.config_service.get_config_value("video_subtitle_ai_fix_base_url", "")
        self.ai_fix_api_key: str = self.config_service.get_config_value("video_subtitle_ai_fix_api_key", "")
        self.ai_fix_model: str = self.config_service.get_config_value("video_subtitle_ai_fix_model", "")
        self.ai_fix_service: AISubtitleFixService = AISubtitleFixService(
            base_url=self.ai_fix_base_url,
            api_key=self.ai_fix_api_key,
            model=self.ai_fix_model,
        )
        
        # 标点恢复设置
        self.use_punctuation: bool = self.config_service.get_config_value("video_subtitle_use_punctuation", True)
        
        # 字幕分段设置
        self.subtitle_max_length: int = self.config_service.get_config_value("video_subtitle_max_length", 30)
        self.subtitle_split_by_punctuation: bool = self.config_service.get_config_value("video_subtitle_split_by_punctuation", True)
        self.subtitle_keep_ending_punctuation: bool = self.config_service.get_config_value("video_subtitle_keep_ending_punctuation", True)
        
        # 初始化语音识别服务（传入 VAD 服务）
        self.speech_service: SpeechRecognitionService = SpeechRecognitionService(
            model_dir,
            self.ffmpeg_service,
            vad_service=self.vad_service
        )
        
        # 同步标点和字幕分段设置到服务
        self.speech_service.use_punctuation = self.use_punctuation
        self.speech_service.set_subtitle_settings(
            max_length=self.subtitle_max_length,
            split_by_punctuation=self.subtitle_split_by_punctuation,
            keep_ending_punctuation=self.subtitle_keep_ending_punctuation
        )
        
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 获取系统字体列表
        self.system_fonts = get_system_fonts()
        
        # 翻译服务
        self.translate_service = TranslateService()
        self.enable_translation: bool = False
        self.target_language: str = "en"  # 默认翻译目标语言
        # 翻译引擎：bing 或 ai（OpenAI 兼容）
        self.translate_engine: str = self.config_service.get_config_value("video_subtitle_translate_engine", "bing")
        if self.translate_engine == "iflow":
            self.translate_engine = "ai"
        self.bilingual_line_spacing: int = self.config_service.get_config_value("video_subtitle_bilingual_spacing", 10)  # 双语字幕行距（像素）
        
        # 构建界面
        self._build_ui()
        attach_model_management(self, "speech")

    def _on_back_click(self, e: ft.ControlEvent = None) -> None:
        """返回按钮点击事件。"""
        if self.on_back:
            self.on_back()

    def _show_snackbar(self, message: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(content=ft.Text(message))
        self._page.show_dialog(snackbar)
