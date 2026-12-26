# -*- coding: utf-8 -*-
"""媒体处理视图模块。

提供音频和视频处理相关功能的统一用户界面。
"""

from __future__ import annotations

from typing import Optional, TYPE_CHECKING

import flet as ft
from components.workspace_ui import tool_grid, tool_grid_index
from utils.file_utils import wrap_dropzone

from components import FeatureCard
from utils.logger import logger
from constants import (
    NAVIGATION_RAIL_WIDTH,
    PADDING_LARGE,
    PADDING_MEDIUM,
)
from services import AudioService, ConfigService, FFmpegService

if TYPE_CHECKING:
    from views.image.depth_view import ImageDepthView
    from views.image.face_swap_view import FaceSwapView
    from views.media.audio_compress_view import AudioCompressView
    from views.media.audio_format_view import AudioFormatView
    from views.media.audio_speed_view import AudioSpeedView
    from views.media.audio_to_text_view import AudioToTextView
    from views.media.ffmpeg_install_view import FFmpegInstallView
    from views.media.video_compress_view import VideoCompressView
    from views.media.video_convert_view import VideoConvertView
    from views.media.video_enhance_view import VideoEnhanceView
    from views.media.video_extract_audio_view import VideoExtractAudioView
    from views.media.video_interpolation_view import VideoInterpolationView
    from views.media.video_repair_view import VideoRepairView
    from views.media.video_speed_view import VideoSpeedView
    from views.media.video_vocal_separation_view import VideoVocalSeparationView
    from views.media.video_watermark_view import VideoWatermarkView
    from views.media.subtitle_remove_view import SubtitleRemoveView
    from views.media.subtitle_convert_view import SubtitleConvertView
    from views.media.text_to_speech_view import TextToSpeechView
    from views.media.ts_merge_view import TSMergeView
    from views.media.video_subtitle_view import VideoSubtitleView
    from views.media.screen_record_view import ScreenRecordView
    from views.media.silence_remove_view import SilenceRemoveView
    from views.media.video_trim_merge_view import VideoTrimMergeView
    from views.media.video_to_gif_view import VideoToGifView
    from views.media.audio_edit_view import AudioEditView
    from views.media.media_info_view import MediaInfoView


class MediaView(ft.Container):
    """媒体处理视图类。
    
    提供音频和视频处理相关功能的统一用户界面，包括：
    - 音频格式转换
    - 音频压缩
    - 人声提取
    - 视频压缩
    - 视频格式转换
    - 视频提取音频
    - 视频倍速调整
    - 视频人声分离
    - 视频添加水印
    """

    _keep_mounted: bool = True

    def is_isolated(self) -> bool:
        return True

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        parent_container: Optional[ft.Container] = None
    ) -> None:
        """初始化媒体处理视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
            parent_container: 父容器（用于视图切换）
        """
        super().__init__()
        self._page: ft.Page = page
        self._saved_page: ft.Page = page  # 保存页面引用
        self.config_service: ConfigService = config_service if config_service else ConfigService()
        self.parent_container: Optional[ft.Container] = parent_container
        self.expand: bool = True
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 创建服务（并在后台异步预热 FFmpeg 可用性与 GPU 编码器探测，避免首次打开视频工具卡顿）
        self.ffmpeg_service: FFmpegService = FFmpegService(self.config_service)
        self.ffmpeg_service.prewarm_probes_async()
        self.audio_service: AudioService = AudioService(self.ffmpeg_service)
        
        # 创建音频子视图（延迟创建）
        self.audio_format_view: Optional[AudioFormatView] = None
        self.audio_compress_view: Optional[AudioCompressView] = None
        self.audio_speed_view: Optional[AudioSpeedView] = None
        self.vocal_extraction_view = None  # 人声提取视图
        self.audio_to_text_view: Optional[AudioToTextView] = None  # 音视频转文字视图
        self.live_transcribe_view = None  # 实时会议纪要视图
        self.text_to_speech_view: Optional[TextToSpeechView] = None  # 文字转语音视图
        self.audio_edit_view: Optional[AudioEditView] = None
        self.audio_effects_view = None
        self.audio_split_view = None
        
        # 创建视频子视图（延迟创建）
        self.video_compress_view: Optional[VideoCompressView] = None
        self.video_convert_view: Optional[VideoConvertView] = None
        self.video_enhance_view: Optional[VideoEnhanceView] = None
        self.video_depth_view: Optional[ImageDepthView] = None
        self.video_face_swap_view: Optional[FaceSwapView] = None
        self.video_interpolation_view: Optional[VideoInterpolationView] = None
        self.video_extract_audio_view: Optional[VideoExtractAudioView] = None
        self.video_repair_view: Optional[VideoRepairView] = None
        self.video_speed_view: Optional[VideoSpeedView] = None
        self.video_vocal_separation_view: Optional[VideoVocalSeparationView] = None
        self.video_watermark_view: Optional[VideoWatermarkView] = None
        self.subtitle_remove_view: Optional[SubtitleRemoveView] = None
        self.subtitle_convert_view: Optional[SubtitleConvertView] = None
        self.ts_merge_view: Optional[TSMergeView] = None
        self.video_subtitle_view: Optional[VideoSubtitleView] = None
        self.screen_record_view: Optional[ScreenRecordView] = None
        self.silence_remove_view: Optional[SilenceRemoveView] = None
        self.video_trim_merge_view: Optional[VideoTrimMergeView] = None
        self.video_to_gif_view: Optional[VideoToGifView] = None
        self.subtitle_tool_view = None
        self.video_transform_view = None
        self.video_bgm_mix_view = None
        self.video_contact_sheet_view = None
        self.video_compose_fx_view = None
        self.media_info_view: Optional[MediaInfoView] = None
        
        # FFmpeg安装视图
        self.ffmpeg_install_view: Optional[FFmpegInstallView] = None
        
        # 记录当前显示的视图（用于状态恢复）
        self.current_sub_view: Optional[ft.Container] = None
        # 记录当前子视图的类型（用于销毁）
        self.current_sub_view_type: Optional[str] = None
        
        # 创建UI组件
        self._build_ui()
    
    def _safe_page_update(self) -> None:
        """安全地更新页面。"""
        page = getattr(self, '_saved_page', self._page)
        if self.current_sub_view is not None and self.current_sub_view_type:
            try:
                from components.navigation_enhancements import decorate_tool_view
                from services.active_tools_service import _SUB_VIEW_TO_TOOL_ID
                tid = _SUB_VIEW_TO_TOOL_ID.get(("media", self.current_sub_view_type), "")
                if not tid and self.current_sub_view_type == "screen_record":
                    tid = "video.screen_record"
                if tid:
                    decorate_tool_view(page, tid, self.current_sub_view)
            except Exception:
                pass
        if page:
            page.update()
    
    def _hide_search_button(self) -> None:
        """隐藏主视图的搜索按钮（随界面更新一起提交）。"""
        if hasattr(self._page, '_main_view'):
            self._page._main_view.hide_search_button(update=False)
    
    def _show_search_button(self) -> None:
        """显示主视图的搜索按钮（随界面更新一起提交）。"""
        if hasattr(self._page, '_main_view'):
            self._page._main_view.show_search_button(update=False)
    
    def _on_pin_change(self, tool_id: str, is_pinned: bool) -> None:
        """处理置顶状态变化。"""
        if is_pinned:
            self.config_service.pin_tool(tool_id)
            self._show_snackbar("已置顶到推荐")
        else:
            self.config_service.unpin_tool(tool_id)
            self._show_snackbar("已取消置顶")
        
        # 刷新推荐视图
        if hasattr(self._page, '_main_view') and self._page._main_view.recommendations_view:
            self._page._main_view.recommendations_view.refresh()
    
    def _show_snackbar(self, message: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(content=ft.Text(message), duration=2000)
        self._page.show_dialog(snackbar)
    
    def _create_card(self, icon, title, description, gradient_colors, on_click, tool_id):
        """创建带置顶功能的卡片，外层包裹 Dropzone 支持拖放。"""
        card = FeatureCard(
            icon=icon,
            title=title,
            description=description,
            gradient_colors=gradient_colors,
            on_click=on_click,
            tool_id=tool_id,
            is_pinned=self.config_service.is_tool_pinned(tool_id),
            on_pin_change=self._on_pin_change,
        )
        return wrap_dropzone(
            card,
            on_dropped=lambda e, oc=on_click: self._on_card_drop(e, oc),
        )

    def _on_card_drop(self, e, on_click) -> None:
        """处理卡片上的文件拖放：打开工具并导入文件。"""
        from utils.file_utils import dropped_file_paths

        files = dropped_file_paths(e)
        if not files:
            return
        # 1. 打开工具
        on_click(None)

        # 2. 延迟导入文件（等待工具 UI 加载）
        async def import_files():
            import asyncio
            await asyncio.sleep(0.3)
            if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
                self.current_sub_view.add_files(files)

        self._page.run_task(import_files)
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 所有媒体处理功能卡片
        feature_cards = [
            # 音频处理
            self._create_card(
                icon=ft.Icons.AUDIO_FILE_ROUNDED,
                title="音频格式转换",
                description="转换音频格式(MP3/WAV/AAC等)",
                on_click=lambda e: self._open_view('audio_format'),
                gradient_colors=("#a8edea", "#fed6e3"),
                tool_id="audio.format",
            ),
            self._create_card(
                icon=ft.Icons.COMPRESS,
                title="音频压缩",
                description="压缩音频文件大小",
                on_click=lambda e: self._open_view('audio_compress'),
                gradient_colors=("#fbc2eb", "#a6c1ee"),
                tool_id="audio.compress",
            ),
            self._create_card(
                icon=ft.Icons.SPEED,
                title="音频倍速调整",
                description="调整音频播放速度(0.1x-10x)",
                on_click=lambda e: self._open_view('audio_speed'),
                gradient_colors=("#f093fb", "#f5576c"),
                tool_id="audio.speed",
            ),
            self._create_card(
                icon=ft.Icons.MUSIC_NOTE,
                title="人声提取",
                description="AI智能分离人声和伴奏",
                on_click=lambda e: self._open_view('vocal_extraction'),
                gradient_colors=("#ffecd2", "#fcb69f"),
                tool_id="audio.vocal_extraction",
            ),
            self._create_card(
                icon=ft.Icons.TRANSCRIBE,
                title="音视频转文字",
                description="AI语音识别，音视频转文字字幕",
                on_click=lambda e: self._open_view('audio_to_text'),
                gradient_colors=("#a8c0ff", "#3f2b96"),
                tool_id="audio.to_text",
            ),
            self._create_card(
                icon=ft.Icons.RECORD_VOICE_OVER_OUTLINED,
                title="实时会议纪要",
                description="麦克风离线实时听写，一键导出 MD/SRT 并提炼纪要与待办提醒",
                on_click=lambda e: self._open_view('live_transcribe'),
                gradient_colors=("#00B4DB", "#0083B0"),
                tool_id="audio.live_transcribe",
            ),
            self._create_card(
                icon=ft.Icons.RECORD_VOICE_OVER,
                title="文字转语音",
                description="AI语音合成，支持本地模型与 Edge TTS",
                on_click=lambda e: self._open_view('text_to_speech'),
                gradient_colors=("#6a11cb", "#2575fc"),
                tool_id="audio.text_to_speech",
            ),
            self._create_card(
                icon=ft.Icons.AUDIO_FILE,
                title="音频剪辑",
                description="裁剪淡入淡出、多段拼接与响度标准化",
                on_click=lambda e: self._open_view('audio_edit'),
                gradient_colors=("#43cea2", "#185a9d"),
                tool_id="audio.edit",
            ),
            self._create_card(
                icon=ft.Icons.GRAPHIC_EQ,
                title="音频降噪",
                description="FFT 降噪、高低音 EQ、声道拆分与高清波形 PNG 导出",
                on_click=lambda e: self._open_view('audio_effects'),
                gradient_colors=("#00C9FF", "#92FE9D"),
                tool_id="audio.effects",
            ),
            self._create_card(
                icon=ft.Icons.CONTENT_CUT,
                title="音频切片",
                description="按固定时长、时间点/CUE 表或静音停顿拆分长音频",
                on_click=lambda e: self._open_view('audio_split'),
                gradient_colors=("#667EEA", "#764BA2"),
                tool_id="audio.split_track",
            ),
            # 视频处理
            self._create_card(
                icon=ft.Icons.LAYERS,
                title="深度估计",
                description="Depth Anything，图片、动态图和视频估计深度",
                on_click=lambda e: self._open_view('video_depth'),
                gradient_colors=("#5B86E5", "#36D1DC"),
                tool_id="video.depth",
            ),
            self._create_card(
                icon=ft.Icons.FACE_RETOUCHING_NATURAL,
                title="AI 换脸",
                description="视频流式无损音轨换脸、摄像头低延迟实时换脸与图片换脸",
                on_click=lambda e: self._open_view('video_face_swap'),
                gradient_colors=("#FF512F", "#DD2476"),
                tool_id="video.face_swap",
            ),
            self._create_card(
                icon=ft.Icons.AUTO_AWESOME,
                title="视频增强",
                description="AI视频超分辨率增强，提升画质清晰度",
                on_click=lambda e: self._open_view('video_enhance'),
                gradient_colors=("#fa709a", "#fee140"),
                tool_id="video.enhance",
            ),
            self._create_card(
                icon=ft.Icons.SLOW_MOTION_VIDEO,
                title="视频插帧",
                description="AI帧率提升，让视频更流畅",
                on_click=lambda e: self._open_view('video_interpolation'),
                gradient_colors=("#667eea", "#764ba2"),
                tool_id="video.interpolation",
            ),
            self._create_card(
                icon=ft.Icons.AUTO_FIX_HIGH,
                title="视频去字幕/水印",
                description="AI智能移除视频字幕和水印",
                on_click=lambda e: self._open_view('subtitle_remove'),
                gradient_colors=("#FA709A", "#FEE140"),
                tool_id="video.subtitle_remove",
            ),
            self._create_card(
                icon=ft.Icons.SUBTITLES,
                title="视频配字幕",
                description="AI语音识别自动生成字幕并烧录到视频",
                on_click=lambda e: self._open_view('video_subtitle'),
                gradient_colors=("#4776E6", "#8E54E9"),
                tool_id="video.subtitle",
            ),
            self._create_card(
                icon=ft.Icons.SWAP_HORIZ,
                title="字幕格式转换",
                description="SRT、VTT、LRC、ASS 字幕格式互转",
                on_click=lambda e: self._open_view('subtitle_convert'),
                gradient_colors=("#11998E", "#38EF7D"),
                tool_id="subtitle.convert",
            ),
            self._create_card(
                icon=ft.Icons.MERGE,
                title="TS 视频合成",
                description="合并多个 TS 分片文件为完整视频",
                on_click=lambda e: self._open_view('ts_merge'),
                gradient_colors=("#834D9B", "#D04ED6"),
                tool_id="video.ts_merge",
            ),
            self._create_card(
                icon=ft.Icons.COMPRESS,
                title="视频压缩",
                description="减小视频文件大小，支持CRF和分辨率调整",
                on_click=lambda e: self._open_view('video_compress'),
                gradient_colors=("#84fab0", "#8fd3f4"),
                tool_id="video.compress",
            ),
            self._create_card(
                icon=ft.Icons.VIDEO_FILE_ROUNDED,
                title="视频格式转换",
                description="支持MP4、AVI、MKV等格式互转",
                on_click=lambda e: self._open_view('video_convert'),
                gradient_colors=("#a8edea", "#fed6e3"),
                tool_id="video.convert",
            ),
            self._create_card(
                icon=ft.Icons.AUDIO_FILE_ROUNDED,
                title="视频提取音频",
                description="从视频中提取音频轨道",
                on_click=lambda e: self._open_view('video_extract_audio'),
                gradient_colors=("#ff9a9e", "#fad0c4"),
                tool_id="video.extract_audio",
            ),
            self._create_card(
                icon=ft.Icons.SPEED,
                title="视频倍速调整",
                description="调整视频播放速度(0.1x-10x)",
                on_click=lambda e: self._open_view('video_speed'),
                gradient_colors=("#667eea", "#764ba2"),
                tool_id="video.speed",
            ),
            self._create_card(
                icon=ft.Icons.GRAPHIC_EQ,
                title="视频人声分离",
                description="分离视频中的人声和背景音",
                on_click=lambda e: self._open_view('video_vocal_separation'),
                gradient_colors=("#fbc2eb", "#a6c1ee"),
                tool_id="video.vocal_separation",
            ),
            self._create_card(
                icon=ft.Icons.BRANDING_WATERMARK,
                title="视频添加水印",
                description="为视频添加文字或图片水印",
                on_click=lambda e: self._open_view('video_watermark'),
                gradient_colors=("#ffecd2", "#fcb69f"),
                tool_id="video.watermark",
            ),
            self._create_card(
                icon=ft.Icons.HEALING,
                title="视频修复",
                description="修复损坏、卡顿、无法播放的视频",
                on_click=lambda e: self._open_view('video_repair'),
                gradient_colors=("#30cfd0", "#330867"),
                tool_id="video.repair",
            ),
            self._create_card(
                icon=ft.Icons.CONTENT_CUT,
                title="静音切除",
                description="自动裁掉口播/播客停顿气口与空白片段",
                on_click=lambda e: self._open_view('silence_remove'),
                gradient_colors=("#F7971E", "#FFD200"),
                tool_id="video.silence_remove",
            ),
            self._create_card(
                icon=ft.Icons.MOVIE_EDIT,
                title="视频剪辑",
                description="无损截取视频片段、多段视频拼接合并",
                on_click=lambda e: self._open_view('video_trim_merge'),
                gradient_colors=("#56ab2f", "#a8e063"),
                tool_id="video.trim_merge",
            ),
            self._create_card(
                icon=ft.Icons.GIF,
                title="视频转动图",
                description="转 GIF / WebP 动图、批量抽帧与缩略图墙",
                on_click=lambda e: self._open_view('video_to_gif'),
                gradient_colors=("#ee0979", "#ff6a00"),
                tool_id="video.to_gif",
            ),
            self._create_card(
                icon=ft.Icons.INFO_OUTLINE,
                title="媒体信息",
                description="ffprobe 流信息探测与元数据/封面编辑",
                on_click=lambda e: self._open_view('media_info'),
                gradient_colors=("#2193b0", "#6dd5ed"),
                tool_id="video.media_info",
            ),
            self._create_card(
                icon=ft.Icons.CLOSED_CAPTION,
                title="字幕编辑",
                description="字幕平移偏移、双语两条合并与样式标签清理",
                on_click=lambda e: self._open_view('subtitle_tool'),
                gradient_colors=("#667EEA", "#764BA2"),
                tool_id="video.subtitle_tool",
            ),
            self._create_card(
                icon=ft.Icons.CROP_ROTATE,
                title="视频裁切",
                description="自动检测去黑边、自定义裁切、旋转与水平/垂直镜像",
                gradient_colors=("#FF512F", "#DD2476"),
                tool_id="video.transform",
                on_click=lambda e: self._open_view('video_transform'),
            ),
            self._create_card(
                icon=ft.Icons.LIBRARY_MUSIC,
                title="视频配乐",
                description="保留原画质替换音轨或叠加循环背景音乐",
                on_click=lambda e: self._open_view('video_bgm_mix'),
                gradient_colors=("#F093FB", "#F5576C"),
                tool_id="video.bgm_mix",
            ),
            self._create_card(
                icon=ft.Icons.GRID_ON,
                title="视频预览墙",
                description="均匀抽帧拼成带时间戳与文件信息的高清 Contact Sheet",
                on_click=lambda e: self._open_view('video_contact_sheet'),
                gradient_colors=("#4FACFE", "#00F2FE"),
                tool_id="video.contact_sheet",
            ),
            self._create_card(
                icon=ft.Icons.MOVIE_FILTER,
                title="视频合成",
                description="左右/上下分屏对比、画中画叠加及绿幕抠像换背景",
                on_click=lambda e: self._open_view('video_compose_fx'),
                gradient_colors=("#11998E", "#38EF7D"),
                tool_id="video.compose_fx",
            ),
            self._create_card(
                icon=ft.Icons.VIDEOCAM,
                title="屏幕录制",
                description="使用 FFmpeg 录制屏幕，支持多种格式",
                on_click=lambda e: self._open_view('screen_record'),
                gradient_colors=("#FF416C", "#FF4B2B"),
                tool_id="video.screen_record",
            ),
            # 工具类（FFmpeg 终端不需要置顶功能）
            FeatureCard(
                icon=ft.Icons.TERMINAL,
                title="FFmpeg 终端",
                description="配置环境变量并打开命令行",
                on_click=lambda e: self._open_ffmpeg_terminal(),
                gradient_colors=("#4facfe", "#00f2fe"),
                card_key="media.ffmpeg_terminal",
            ),
        ]
        
        # 初始化拖放工具映射
        self._init_drop_tool_map()
        
        # 统一展示所有功能卡片（带顶部子分组筛选与即时过滤）
        self._feature_grid = tool_grid(
            controls=feature_cards,
            wrap=True,
            spacing=PADDING_LARGE,
            run_spacing=PADDING_LARGE,
            alignment=ft.MainAxisAlignment.START,
        )
        from components.navigation_enhancements import CategoryFilterBar, apply_category_grid_filter

        def _on_filter(subgroup: str, query: str, compact: bool) -> None:
            vis, tot = apply_category_grid_filter(
                self._feature_grid,
                category_key="media",
                subgroup=subgroup,
                query=query,
                compact_families=compact,
            )
            self._filter_bar.set_match_count(vis, tot)
            try:
                if getattr(self, "page", None) is not None:
                    self.update()
            except Exception:
                pass

        self._filter_bar = CategoryFilterBar(
            "media",
            on_filter_change=_on_filter,
            total_count=len(feature_cards),
            supports_compact_families=False,
        )

        self.content = ft.Column(
            controls=[
                self._filter_bar,
                self._feature_grid,
            ],
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.START,
            alignment=ft.MainAxisAlignment.START,
            expand=True,
            width=float('inf'),  # 占满可用宽度
            on_scroll=self._on_scroll,  # 跟踪滚动位置
        )

    def _open_view(self, view_name: str) -> None:
        """打开子视图。
        
        Args:
            view_name: 视图名称
        """
        # 记录工具使用次数
        from utils import get_tool
        # 将view_name转换为tool_id格式 (如 "audio_format" -> "audio.format")
        if view_name.startswith("audio_"):
            tool_id = "audio." + view_name.replace("audio_", "")
        elif view_name.startswith("video_"):
            tool_id = "video." + view_name.replace("video_", "")
        elif view_name == "text_to_speech":
            tool_id = "audio.text_to_speech"
        elif view_name == "silence_remove":
            tool_id = "video.silence_remove"
        elif view_name == "video_trim_merge":
            tool_id = "video.trim_merge"
        elif view_name == "video_to_gif":
            tool_id = "video.to_gif"
        elif view_name == "media_info":
            tool_id = "video.media_info"
        elif view_name == "subtitle_tool":
            tool_id = "video.subtitle_tool"
        else:
            tool_id = None
        
        if tool_id:
            tool_meta = get_tool(tool_id)
            if tool_meta:
                self.config_service.record_tool_usage(tool_meta.name)

        if view_name == 'subtitle_tool':
            if not self.subtitle_tool_view:
                from views.media.subtitle_tool_view import SubtitleToolView
                self.subtitle_tool_view = SubtitleToolView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.subtitle_tool_view, 'subtitle_tool')
            return

        if view_name == 'video_contact_sheet':
            if not self.video_contact_sheet_view:
                from views.media.video_contact_sheet_view import VideoContactSheetView
                self.video_contact_sheet_view = VideoContactSheetView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_contact_sheet_view, 'video_contact_sheet')
            return
        
        # 检查FFmpeg是否可用
        is_available, _ = self.ffmpeg_service.is_ffmpeg_available()
        if not is_available:
            self._show_ffmpeg_install_view()
            return
        
        # 根据视图名称按需导入并创建对应子视图
        if view_name == 'audio_format':
            if not self.audio_format_view:
                from views.media.audio_format_view import AudioFormatView
                self.audio_format_view = AudioFormatView(
                    self._saved_page,
                    self.config_service,
                    self.audio_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.audio_format_view, 'audio_format')
            
        elif view_name == 'audio_compress':
            if not self.audio_compress_view:
                from views.media.audio_compress_view import AudioCompressView
                self.audio_compress_view = AudioCompressView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.audio_compress_view, 'audio_compress')
            
        elif view_name == 'audio_speed':
            if not self.audio_speed_view:
                from views.media.audio_speed_view import AudioSpeedView
                self.audio_speed_view = AudioSpeedView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.audio_speed_view, 'audio_speed')
            
        elif view_name == 'vocal_extraction':
            if not self.vocal_extraction_view:
                from views.media.vocal_extraction_view import VocalExtractionView
                self.vocal_extraction_view = VocalExtractionView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.vocal_extraction_view, 'vocal_extraction')
            
        elif view_name == 'audio_to_text':
            if not self.audio_to_text_view:
                from views.media.audio_to_text_view import AudioToTextView
                self.audio_to_text_view = AudioToTextView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.audio_to_text_view, 'audio_to_text')

        elif view_name == 'live_transcribe':
            if not self.live_transcribe_view:
                from views.media.live_transcribe_view import LiveTranscribeView
                self.live_transcribe_view = LiveTranscribeView(
                    self._saved_page,
                    self.config_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.live_transcribe_view, 'live_transcribe')
            
        elif view_name == 'text_to_speech':
            if not self.text_to_speech_view:
                from views.media.text_to_speech_view import TextToSpeechView
                self.text_to_speech_view = TextToSpeechView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.text_to_speech_view, 'text_to_speech')
            
        elif view_name == 'video_compress':
            if not self.video_compress_view:
                from views.media.video_compress_view import VideoCompressView
                self.video_compress_view = VideoCompressView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_compress_view, 'video_compress')
            
        elif view_name == 'video_convert':
            if not self.video_convert_view:
                from views.media.video_convert_view import VideoConvertView
                self.video_convert_view = VideoConvertView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_convert_view, 'video_convert')
            
        elif view_name == 'video_depth':
            if not self.video_depth_view:
                from services import ImageService
                from views.image.depth_view import ImageDepthView
                self.video_depth_view = ImageDepthView(
                    self._saved_page,
                    self.config_service,
                    ImageService(self.config_service),
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_depth_view, 'video_depth')

        elif view_name == 'video_face_swap':
            if not self.video_face_swap_view:
                from services import ImageService
                from views.image.face_swap_view import FaceSwapView
                self.video_face_swap_view = FaceSwapView(
                    self._saved_page,
                    self.config_service,
                    ImageService(self.config_service),
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                    initial_tab="video",
                )
            self._switch_to_sub_view(self.video_face_swap_view, 'video_face_swap')

        elif view_name == 'video_enhance':
            if not self.video_enhance_view:
                from views.media.video_enhance_view import VideoEnhanceView
                self.video_enhance_view = VideoEnhanceView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_enhance_view, 'video_enhance')
            
        elif view_name == 'video_interpolation':
            if not self.video_interpolation_view:
                from views.media.video_interpolation_view import VideoInterpolationView
                self.video_interpolation_view = VideoInterpolationView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_interpolation_view, 'video_interpolation')
        
        elif view_name == 'subtitle_remove':
            if not self.subtitle_remove_view:
                from views.media.subtitle_remove_view import SubtitleRemoveView
                self.subtitle_remove_view = SubtitleRemoveView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.subtitle_remove_view, 'subtitle_remove')
        
        elif view_name == 'subtitle_convert':
            if not self.subtitle_convert_view:
                from views.media.subtitle_convert_view import SubtitleConvertView
                self.subtitle_convert_view = SubtitleConvertView(
                    self._saved_page,
                    self.config_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.subtitle_convert_view, 'subtitle_convert')
        
        elif view_name == 'ts_merge':
            if not self.ts_merge_view:
                from views.media.ts_merge_view import TSMergeView
                self.ts_merge_view = TSMergeView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.ts_merge_view, 'ts_merge')
        
        elif view_name == 'video_subtitle':
            if not self.video_subtitle_view:
                from views.media.video_subtitle_view import VideoSubtitleView
                self.video_subtitle_view = VideoSubtitleView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_subtitle_view, 'video_subtitle')
            
        elif view_name == 'video_extract_audio':
            if not self.video_extract_audio_view:
                from views.media.video_extract_audio_view import VideoExtractAudioView
                self.video_extract_audio_view = VideoExtractAudioView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_extract_audio_view, 'video_extract_audio')
            
        elif view_name == 'video_speed':
            if not self.video_speed_view:
                from views.media.video_speed_view import VideoSpeedView
                self.video_speed_view = VideoSpeedView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_speed_view, 'video_speed')
            
        elif view_name == 'video_vocal_separation':
            if not self.video_vocal_separation_view:
                from views.media.video_vocal_separation_view import VideoVocalSeparationView
                self.video_vocal_separation_view = VideoVocalSeparationView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_vocal_separation_view, 'video_vocal_separation')
            
        elif view_name == 'video_watermark':
            if not self.video_watermark_view:
                from views.media.video_watermark_view import VideoWatermarkView
                self.video_watermark_view = VideoWatermarkView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_watermark_view, 'video_watermark')
            
        elif view_name == 'video_repair':
            if not self.video_repair_view:
                from views.media.video_repair_view import VideoRepairView
                self.video_repair_view = VideoRepairView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.video_repair_view, 'video_repair')
        
        elif view_name == 'screen_record':
            if not self.screen_record_view:
                from views.media.screen_record_view import ScreenRecordView
                self.screen_record_view = ScreenRecordView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main
                )
            self._switch_to_sub_view(self.screen_record_view, 'screen_record')

        elif view_name == 'audio_edit':
            if not self.audio_edit_view:
                from views.media.audio_edit_view import AudioEditView
                self.audio_edit_view = AudioEditView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.audio_edit_view, 'audio_edit')

        elif view_name == 'silence_remove':
            if not self.silence_remove_view:
                from views.media.silence_remove_view import SilenceRemoveView
                self.silence_remove_view = SilenceRemoveView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.silence_remove_view, 'silence_remove')

        elif view_name == 'video_trim_merge':
            if not self.video_trim_merge_view:
                from views.media.video_trim_merge_view import VideoTrimMergeView
                self.video_trim_merge_view = VideoTrimMergeView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_trim_merge_view, 'video_trim_merge')

        elif view_name == 'video_to_gif':
            if not self.video_to_gif_view:
                from views.media.video_to_gif_view import VideoToGifView
                self.video_to_gif_view = VideoToGifView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_to_gif_view, 'video_to_gif')

        elif view_name == 'media_info':
            if not self.media_info_view:
                from views.media.media_info_view import MediaInfoView
                self.media_info_view = MediaInfoView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.media_info_view, 'media_info')

        elif view_name == 'audio_effects':
            if not self.audio_effects_view:
                from views.media.audio_effects_view import AudioEffectsView
                self.audio_effects_view = AudioEffectsView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.audio_effects_view, 'audio_effects')

        elif view_name == 'video_transform':
            if not self.video_transform_view:
                from views.media.video_transform_view import VideoTransformView
                self.video_transform_view = VideoTransformView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_transform_view, 'video_transform')

        elif view_name == 'video_bgm_mix':
            if not self.video_bgm_mix_view:
                from views.media.video_bgm_mix_view import VideoBgmMixView
                self.video_bgm_mix_view = VideoBgmMixView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_bgm_mix_view, 'video_bgm_mix')

        elif view_name == 'audio_split':
            if not self.audio_split_view:
                from views.media.audio_split_view import AudioSplitView
                self.audio_split_view = AudioSplitView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.audio_split_view, 'audio_split')

        elif view_name == 'video_compose_fx':
            if not self.video_compose_fx_view:
                from views.media.video_compose_fx_view import VideoComposeFxView
                self.video_compose_fx_view = VideoComposeFxView(
                    self._saved_page,
                    self.config_service,
                    self.ffmpeg_service,
                    on_back=self._back_to_main,
                )
            self._switch_to_sub_view(self.video_compose_fx_view, 'video_compose_fx')
    
    def _show_ffmpeg_install_view(self) -> None:
        """显示FFmpeg安装提示视图。"""
        if not self.ffmpeg_install_view:
            from views.media.ffmpeg_install_view import FFmpegInstallView
            self.ffmpeg_install_view = FFmpegInstallView(
                self._saved_page,
                self.ffmpeg_service,
                on_back=self._back_to_main,
                on_installed=self._on_ffmpeg_installed
            )
        self._switch_to_sub_view(self.ffmpeg_install_view, 'ffmpeg_install')
    
    def _on_ffmpeg_installed(self, e=None) -> None:
        """FFmpeg安装完成回调。
        
        Args:
            e: 事件对象（可选）
        """
        # 返回主视图
        self._back_to_main()
    
    def _switch_to_sub_view(self, view: ft.Container, view_type: str) -> None:
        """切换到子视图。
        
        Args:
            view: 子视图容器
            view_type: 视图类型
        """
        if not self.parent_container:
            return
        
        # 如果当前已经是该视图，直接返回，避免重复切换
        if self.current_sub_view_type == view_type and self.current_sub_view == view:
            self._hide_search_button()
            # 确保视图显示在容器中
            if self.parent_container.content != view:
                self.parent_container.content = view
                self._safe_page_update()
            return

        if self.current_sub_view is not None and self.current_sub_view is not view:
            self._dispose_current_sub_view()
        
        # 记录当前子视图
        self.current_sub_view = view
        self.current_sub_view_type = view_type
        
        # 隐藏搜索按钮
        self._hide_search_button()
        
        # 切换视图
        self.parent_container.content = view
        self._safe_page_update()
        
        # 处理从推荐视图传递的待处理文件
        if hasattr(self._saved_page, '_pending_drop_files') and self._saved_page._pending_drop_files:
            pending_files = self._saved_page._pending_drop_files
            self._saved_page._pending_drop_files = None
            self._saved_page._pending_tool_id = None
            
            # 让当前子视图处理文件
            if view and hasattr(view, 'add_files'):
                view.add_files(pending_files)
    
    def _dispose_current_sub_view(self) -> None:
        """销毁当前媒体子视图并释放资源。"""
        if self.current_sub_view_type:
            view_map = {
                "audio_format": "audio_format_view",
                "audio_compress": "audio_compress_view",
                "audio_speed": "audio_speed_view",
                "vocal_extraction": "vocal_extraction_view",
                "audio_to_text": "audio_to_text_view",
                "text_to_speech": "text_to_speech_view",
                "audio_edit": "audio_edit_view",
                "audio_effects": "audio_effects_view",
                "video_compress": "video_compress_view",
                "video_convert": "video_convert_view",
                "video_enhance": "video_enhance_view",
                "video_depth": "video_depth_view",
                "video_face_swap": "video_face_swap_view",
                "video_interpolation": "video_interpolation_view",
                "subtitle_remove": "subtitle_remove_view",
                "subtitle_convert": "subtitle_convert_view",
                "ts_merge": "ts_merge_view",
                "video_subtitle": "video_subtitle_view",
                "video_extract_audio": "video_extract_audio_view",
                "video_repair": "video_repair_view",
                "video_speed": "video_speed_view",
                "video_vocal_separation": "video_vocal_separation_view",
                "video_watermark": "video_watermark_view",
                "silence_remove": "silence_remove_view",
                "video_trim_merge": "video_trim_merge_view",
                "video_to_gif": "video_to_gif_view",
                "media_info": "media_info_view",
                "subtitle_tool": "subtitle_tool_view",
                "video_transform": "video_transform_view",
                "video_bgm_mix": "video_bgm_mix_view",
                "audio_split": "audio_split_view",
                "video_contact_sheet": "video_contact_sheet_view",
                "video_compose_fx": "video_compose_fx_view",
                "screen_record": "screen_record_view",
                "live_transcribe": "live_transcribe_view",
                "ffmpeg_install": "ffmpeg_install_view",
            }
            view_attr = view_map.get(self.current_sub_view_type)
            if view_attr:
                view_instance = getattr(self, view_attr, None)
                if view_instance is not None:
                    from services.active_tools_service import ActiveToolsManager
                    if ActiveToolsManager.instance().try_retain(
                        self, "media", self.current_sub_view_type, view_instance, view_attr
                    ):
                        self.current_sub_view = None
                        self.current_sub_view_type = None
                        return
                    if hasattr(view_instance, "cleanup"):
                        try:
                            view_instance.cleanup()
                        except Exception as ex:
                            logger.warning(f"清理视图 {view_attr} 时出错: {ex}")
                setattr(self, view_attr, None)
        elif self.current_sub_view is not None and hasattr(self.current_sub_view, "cleanup"):
            try:
                self.current_sub_view.cleanup()
            except Exception:
                pass
        self.current_sub_view = None
        self.current_sub_view_type = None

    def _back_to_main(self, e=None) -> None:
        """返回主视图（使用路由导航）。"""
        import gc

        if not self.parent_container:
            return

        self._dispose_current_sub_view()
        
        # 先立即恢复主界面（配合常驻隔离槽位毫秒级返回），再异步回收重型资源
        if self.parent_container:
            self.parent_container.content = self
            self._show_search_button()
            self._safe_page_update()
        import threading
        t = threading.Timer(0.25, gc.collect)
        t.daemon = True
        t.start()
    
    def _open_ffmpeg_terminal(self) -> None:
        """打开FFmpeg终端。"""
        import os
        import subprocess
        import platform
        from pathlib import Path

        try:
            is_available, location = self.ffmpeg_service.is_ffmpeg_available()
            if not is_available:
                self._show_ffmpeg_install_view()
                return

            ffmpeg_path = self.ffmpeg_service.get_ffmpeg_path()
            env = os.environ.copy()
            system = platform.system()
            path_sep = ";" if system == "Windows" else ":"

            if self.ffmpeg_service.ffmpeg_exe.exists():
                ffmpeg_bin_dir = str(self.ffmpeg_service.ffmpeg_bin)
                if "PATH" in env:
                    env["PATH"] = f"{ffmpeg_bin_dir}{path_sep}{env['PATH']}"
                else:
                    env["PATH"] = ffmpeg_bin_dir

            work_dir = str(Path.home())

            if system == "Windows":
                startup_script = f"""@echo off
title FFmpeg Terminal
echo ========================================
echo FFmpeg Terminal - Ready
echo ========================================
echo.
echo FFmpeg: {ffmpeg_path}
echo Working Directory: {work_dir}
echo.
echo You can now use ffmpeg and ffprobe commands.
echo Type 'ffmpeg -version' to verify.
echo.
cd /d "{work_dir}"
"""
                temp_script = Path(self.config_service.get_temp_dir()) / "ffmpeg_terminal_startup.bat"
                temp_script.write_text(startup_script, encoding="utf-8")
                subprocess.Popen(
                    ["cmd.exe", "/K", str(temp_script)],
                    env=env,
                    cwd=work_dir,
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            elif system == "Darwin":
                import shlex
                temp_script = Path(self.config_service.get_temp_dir()) / "ffmpeg_terminal.sh"
                temp_script.write_text(
                    f'#!/bin/bash\nexport PATH={shlex.quote(env.get("PATH", ""))}\n'
                    f'cd {shlex.quote(work_dir)}\n'
                    f'echo "FFmpeg Terminal - Ready"\n'
                    f'echo {shlex.quote(f"FFmpeg: {ffmpeg_path}")}\n'
                    f'echo "Type ffmpeg -version to verify."\nexec "$SHELL"\n',
                    encoding="utf-8",
                )
                temp_script.chmod(0o755)
                subprocess.Popen(["open", "-a", "Terminal", str(temp_script)], cwd=work_dir)
            else:
                import shlex
                import shutil
                temp_script = Path(self.config_service.get_temp_dir()) / "ffmpeg_terminal.sh"
                temp_script.write_text(
                    f'#!/bin/bash\nexport PATH={shlex.quote(env.get("PATH", ""))}\n'
                    f'cd {shlex.quote(work_dir)}\n'
                    f'echo "FFmpeg Terminal - Ready"\n'
                    f'echo {shlex.quote(f"FFmpeg: {ffmpeg_path}")}\n'
                    f'echo "Type ffmpeg -version to verify."\nexec "$SHELL"\n',
                    encoding="utf-8",
                )
                temp_script.chmod(0o755)
                custom_term = (self.config_service.get_config_value("custom_terminal_command", "") or "").strip()
                candidate_cmds = []
                if custom_term:
                    if "{cmd}" in custom_term or "{script}" in custom_term:
                        formatted = custom_term.replace("{script}", shlex.quote(str(temp_script))).replace("{cmd}", shlex.quote(f"bash {temp_script}"))
                        candidate_cmds.append(shlex.split(formatted))
                    else:
                        parts = shlex.split(custom_term)
                        exe_base = Path(parts[0]).name if parts else ""
                        if exe_base in ("kitty", "foot", "wezterm"):
                            if exe_base == "wezterm":
                                candidate_cmds.append([*parts, "start", "--", "bash", str(temp_script)])
                            else:
                                candidate_cmds.append([*parts, "bash", str(temp_script)])
                        elif exe_base in ("gnome-terminal", "ptyxis", "kgx"):
                            candidate_cmds.append([*parts, "--", "bash", str(temp_script)])
                        else:
                            candidate_cmds.append([*parts, "-e", "bash", str(temp_script)])
                env_term = (os.environ.get("TERMINAL") or "").strip()
                if env_term and shutil.which(env_term):
                    tbase = Path(env_term).name
                    if tbase in ("kitty", "foot"):
                        candidate_cmds.append([env_term, "bash", str(temp_script)])
                    elif tbase == "wezterm":
                        candidate_cmds.append([env_term, "start", "--", "bash", str(temp_script)])
                    else:
                        candidate_cmds.append([env_term, "-e", "bash", str(temp_script)])
                candidate_cmds.extend([
                    ["kitty", "bash", str(temp_script)],
                    ["alacritty", "-e", "bash", str(temp_script)],
                    ["foot", "bash", str(temp_script)],
                    ["wezterm", "start", "--", "bash", str(temp_script)],
                    ["ghostty", "-e", f"bash {shlex.quote(str(temp_script))}"],
                    ["ptyxis", "--", "bash", str(temp_script)],
                    ["kgx", "--", "bash", str(temp_script)],
                    ["gnome-terminal", "--", "bash", str(temp_script)],
                    ["konsole", "-e", "bash", str(temp_script)],
                    ["xfce4-terminal", "-e", f"bash {shlex.quote(str(temp_script))}"],
                    ["tilix", "-e", f"bash {shlex.quote(str(temp_script))}"],
                    ["mate-terminal", "-e", f"bash {shlex.quote(str(temp_script))}"],
                    ["lxterminal", "-e", f"bash {shlex.quote(str(temp_script))}"],
                    ["x-terminal-emulator", "-e", "bash", str(temp_script)],
                    ["xterm", "-e", "bash", str(temp_script)],
                ])
                for term_cmd in candidate_cmds:
                    if not term_cmd:
                        continue
                    try:
                        subprocess.Popen(term_cmd, env=env, cwd=work_dir)
                        break
                    except FileNotFoundError:
                        continue
                else:
                    raise RuntimeError("未找到可用的终端模拟器，请在「设置 -> 界面与启动 -> 默认终端模拟器」中填写您的终端命令（如 kitty / alacritty / foot）")

            snackbar = ft.SnackBar(
                content=ft.Text("FFmpeg 终端已打开！"),
                bgcolor=ft.Colors.GREEN,
                duration=2000,
            )
            self._page.show_dialog(snackbar)

        except Exception as e:
            snackbar = ft.SnackBar(
                content=ft.Text(f"打开终端失败: {str(e)}"),
                bgcolor=ft.Colors.ERROR,
                duration=3000,
            )
            self._page.show_dialog(snackbar)
    
    def restore_state(self) -> bool:
        """恢复视图状态。
        
        Returns:
            是否成功恢复了子视图
        """
        if self.current_sub_view and self.current_sub_view_type:
            # 恢复到之前的子视图
            self._switch_to_sub_view(self.current_sub_view, self.current_sub_view_type)
            return True
        return False
    
    def _init_drop_tool_map(self) -> None:
        """初始化拖放工具映射。"""
        # 音频格式
        _audio_exts = {'.mp3', '.wav', '.flac', '.aac', '.ogg', '.m4a', '.wma', '.aiff', '.ape'}
        # 视频格式
        _video_exts = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v', '.mpeg', '.mpg', '.3gp'}
        # 字幕格式
        _subtitle_exts = {'.srt', '.vtt', '.lrc', '.ass', '.ssa', '.txt'}
        # TS 视频格式
        _ts_exts = {'.ts', '.m2ts', '.mts'}
        # 音视频混合
        _media_exts = _audio_exts | _video_exts
        
        self._drop_tool_map = [
            # 音频工具
            ("音频格式转换", _audio_exts, 'audio_format', "audio_format_view"),
            ("音频压缩", _audio_exts, 'audio_compress', "audio_compress_view"),
            ("音频倍速调整", _audio_exts, 'audio_speed', "audio_speed_view"),
            ("人声提取", _audio_exts, 'vocal_extraction', "vocal_extraction_view"),
            ("音视频转文字", _media_exts, 'audio_to_text', "audio_to_text_view"),
            ("实时会议纪要", set(), 'live_transcribe', "live_transcribe_view"),
            ("文字转语音", set(), None, None),
            ("音频剪辑与响度", _audio_exts, 'audio_edit', "audio_edit_view"),
            ("音频降噪 / 声道 / 波形图", _audio_exts, 'audio_effects', "audio_effects_view"),
            ("音频分轨与智能切片", _audio_exts | {'.cue'}, 'audio_split', "audio_split_view"),
            # 视频工具
            ("深度估计", _video_exts | {'.jpg', '.jpeg', '.jfif', '.png', '.gif', '.webp', '.bmp', '.tiff', '.tif', '.apng'}, 'video_depth', "video_depth_view"),
            ("AI 换脸", _video_exts | {'.jpg', '.jpeg', '.jfif', '.png', '.gif', '.webp', '.bmp', '.tiff', '.tif', '.apng'}, 'video_face_swap', "video_face_swap_view"),
            ("视频增强", _video_exts, 'video_enhance', "video_enhance_view"),
            ("视频插帧", _video_exts, 'video_interpolation', "video_interpolation_view"),
            ("视频去字幕/水印", _video_exts, 'subtitle_remove', "subtitle_remove_view"),
            ("视频配字幕", _video_exts, 'video_subtitle', "video_subtitle_view"),
            ("字幕格式转换", _subtitle_exts, 'subtitle_convert', "subtitle_convert_view"),
            ("TS 视频合成", _ts_exts, 'ts_merge', "ts_merge_view"),
            ("视频压缩", _video_exts, 'video_compress', "video_compress_view"),
            ("视频格式转换", _video_exts, 'video_convert', "video_convert_view"),
            ("视频提取音频", _video_exts, 'video_extract_audio', "video_extract_audio_view"),
            ("视频倍速调整", _video_exts, 'video_speed', "video_speed_view"),
            ("视频人声分离", _video_exts, 'video_vocal_separation', "video_vocal_separation_view"),
            ("视频添加水印", _video_exts, 'video_watermark', "video_watermark_view"),
            ("视频修复", _video_exts, 'video_repair', "video_repair_view"),
            ("静音段自动切除", _media_exts, 'silence_remove', "silence_remove_view"),
            ("视频裁剪 / 合并", _video_exts, 'video_trim_merge', "video_trim_merge_view"),
            ("视频转动图 / 抽帧", _video_exts, 'video_to_gif', "video_to_gif_view"),
            ("媒体信息与标签", _media_exts, 'media_info', "media_info_view"),
            ("字幕时间轴与双语工具", _subtitle_exts, 'subtitle_tool', "subtitle_tool_view"),
            ("视频去黑边 / 裁切 / 翻转", _video_exts, 'video_transform', "video_transform_view"),
            ("视频 BGM 混音 / 换音轨", _media_exts, 'video_bgm_mix', "video_bgm_mix_view"),
            ("视频缩略图预览墙", _video_exts, 'video_contact_sheet', "video_contact_sheet_view"),
            ("双视频对比 / 画中画 / 绿幕", _video_exts | {'.png', '.jpg', '.jpeg'}, 'video_compose_fx', "video_compose_fx_view"),
            ("屏幕录制", set(), None, None),  # 不接受拖放
            ("FFmpeg 终端", set(), None, None),  # 不接受拖放
        ]
        
        # 卡片布局参数（与 FeatureCard 一致）
        self._content_padding = PADDING_MEDIUM
        self._scroll_offset_y = 0.0
    
    def _on_scroll(self, e: ft.OnScrollEvent) -> None:
        """跟踪滚动位置。"""
        self._scroll_offset_y = e.pixels
    
    def handle_dropped_files_at(self, files: list, x: int, y: int) -> None:
        """处理拖放到指定位置的文件。"""
        from pathlib import Path
        
        # 如果当前显示的是子视图，让子视图处理
        if self.current_sub_view and hasattr(self.current_sub_view, 'add_files'):
            self.current_sub_view.add_files(files)
            return
        
        # 初始化工具映射（如果还没初始化）
        if not hasattr(self, '_drop_tool_map'):
            self._init_drop_tool_map()
        
        # 计算点击的是哪个工具卡片
        nav_width = NAVIGATION_RAIL_WIDTH
        title_height = 32
        
        local_x = x - nav_width - self._content_padding
        local_y = y - title_height - self._content_padding + self._scroll_offset_y
        
        if local_x < 0 or local_y < 0:
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        
        window_width = self._page.window.width or 1000
        content_width = window_width - nav_width - self._content_padding * 2
        index = tool_grid_index(window_width, content_width, local_x, local_y)
        
        if index < 0 or index >= len(self._drop_tool_map):
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        
        tool_name, supported_exts, view_name, view_attr = self._drop_tool_map[index]
        
        if not supported_exts or not view_name:
            self._show_snackbar(f"「{tool_name}」不支持文件拖放")
            return
        
        # 展开文件夹
        all_files = []
        for f in files:
            if f.is_dir():
                for item in f.iterdir():
                    if item.is_file():
                        all_files.append(item)
            else:
                all_files.append(f)
        
        # 过滤支持的文件
        supported_files = [f for f in all_files if f.suffix.lower() in supported_exts]
        
        if not supported_files:
            self._show_snackbar(f"「{tool_name}」不支持该格式")
            return
        
        # 保存待导入的文件
        self._pending_drop_files = supported_files
        self._pending_view_attr = view_attr
        
        # 打开工具
        self._open_view(view_name)
        
        # 导入文件
        self._import_pending_files()
    
    def _import_pending_files(self) -> None:
        """导入待处理的拖放文件。"""
        if not hasattr(self, '_pending_drop_files') or not self._pending_drop_files:
            return
        
        view_attr = getattr(self, '_pending_view_attr', None)
        if view_attr:
            view = getattr(self, view_attr, None)
            if view and hasattr(view, 'add_files'):
                view.add_files(self._pending_drop_files)
        
        self._pending_drop_files = []
        self._pending_view_attr = None
    
    def _show_snackbar(self, message: str) -> None:
        """显示提示消息。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            duration=3000,
        )
        self._saved_page.show_dialog(snackbar)