# -*- coding: utf-8 -*-
"""本地 AI 助手 (LocalAiView) — 面向普通用户的极简智能对话、看图识字与 AI 绘画工作台。

设计原则：
1. 零技术术语干扰：界面完全隐藏底层引擎名称、端口号、量化代号、分卷文件名、视觉投影头与推理速率指标，
   统一转化为「标准推荐版 / 轻量高速版 / 本机流畅」等直观日常语言。
2. 全自动无感准备：首次发送消息或生成图片时，若本地运行环境尚未就绪，后台自动完成下载与配置并无缝接续推理，
   无需用户手动分步安装组件。
3. 能力自动适配：根据当前所选模型类型（智能对话 / 看图识字 / AI 绘画 / 矢量图标）自动切换底部输入工具栏与操作项。
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import threading
import time
import uuid
import webbrowser
from typing import Any, Optional

import flet as ft

from components.extension_manager import show_extension_manager
from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services import ConfigService
from services.extension_store import get_extension_store
from services.gguf_model_service import (
    GgufDownloadTask,
    GgufModelService,
    OFFICIAL_SEED_REPOS,
    evaluate_model_fit_detail,
)
from services.auto_start_service import AutoStartService
from services.local_ai_api_server import LocalAiApiServer
from services.local_ai_engine_service import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    LocalAiEngineService,
    format_web_search_prompt,
    search_web_context,
)
from services.model_store import ACTIVE_DOWNLOAD_STATES
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.tool_handoff import send_to_tool


CAPABILITY_META: dict[str, tuple[str, str, object]] = {
    "chat": ("智能对话", "info", ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED),
    "vision": ("看图识字", "ok", ft.Icons.VISIBILITY_OUTLINED),
    "image_gen": ("AI 绘画", "warn", ft.Icons.PALETTE_OUTLINED),
    "video_gen": ("AI 视频", "warn", ft.Icons.MOVIE_CREATION_OUTLINED),
    "tts": ("语音克隆", "ok", ft.Icons.RECORD_VOICE_OVER_OUTLINED),
    "music_gen": ("AI 音乐", "info", ft.Icons.MUSIC_NOTE_OUTLINED),
    "svg": ("矢量图标", "info", ft.Icons.POLYLINE_OUTLINED),
}

ROLE_PRESETS: dict[str, tuple[str, str]] = {
    "general": ("通用助手", "你是一个温和、严谨、表达清晰的 AI 助手。请直接给出准确易懂的回答。"),
    "translate": ("中英翻译", "你是专业翻译助手。请将用户输入自然准确地翻译为目标语言（中文译英文，外文译中文），保留原有段落格式，不要附加多余解释。"),
    "summary": ("总结提炼", "请提炼核心结论、关键要点与待办事项，使用清晰的条目列表输出。"),
    "coder": ("编程助手", "你是资深软件工程师。请提供可直接运行的高质量代码，并附简短说明。"),
    "vl_ocr": ("提取表格文字", "请完整识别图片或文档中的全部文字、表格与公式，整理为清晰工整的排版输出。"),
}

STARTER_PROMPTS: dict[str, list[tuple[str, str]]] = {
    "chat": [
        ("润色工作周报", "帮我把本周零散的工作内容整理成条理清晰的周报，包含本周进展、亮点成果和下周计划。"),
        ("地道中英互译", "请将下面这段话翻译成自然地道的英文邮件表达，语气礼貌专业："),
        ("通俗解释概念", "请用通俗易懂的生活例子，给我讲清楚什么是复利效应？"),
    ],
    "vision": [
        ("提取图中表格与文字", "请完整识别图片中的文字与表格内容，整理成清晰工整的表格排版。"),
        ("看图问答分析", "请详细描述这张图片里的关键内容，并提取其中的重点信息。"),
        ("总结文档要点", "请帮我阅读附件文档，提炼出最核心的 5 个要点。"),
    ],
    "image_gen": [
        ("雨夜霓虹街景", "赛博朋克风格的雨夜城市街景，柔和的霓虹灯倒映在湿润地面，电影级光影质感，高清细节"),
        ("夏日海边小站", "温暖治愈的手绘动画风格，晴朗夏日的海边小火车站，蓝天白云与波光粼粼的海面"),
        ("极简立体图标", "极简现代 3D 玻璃质感悬浮图标，柔和蓝紫渐变灯光，干净深色背景"),
    ],
    "video_gen": [
        ("海浪拍打礁石", "夕阳余晖下的金色海面，海浪缓慢拍打岸边礁石，镜头平稳推进，电影级自然光效"),
        ("雨中咖啡馆窗景", "温暖灯光的街角咖啡馆玻璃窗，窗外细雨轻落，热咖啡升起袅袅热气"),
        ("云海日出延时", "高山云海翻涌流动，晨光穿透云层洒向山巅，大气壮阔延时摄影质感"),
    ],
    "tts": [
        ("自然中文旁白", "欢迎使用本地离线语音工作台，所有音频均在你的电脑本机合成，支持上传几秒人声样本克隆音色。"),
        ("英文播客开场", "Welcome back to today's tech briefing, generated completely offline on your personal computer."),
        ("双语通知播报", "温馨提示：下午三点的项目评审会议即将开始，请准备好演示文稿。"),
    ],
    "music_gen": [
        ("温暖木吉他民谣", "[verse]\nMorning sunlight through the quiet window\nGentle breeze across the open road\n[chorus]\nTake it slow and let the melody flow"),
        ("轻快城市流行曲", "[verse]\nCity lights are shining in the midnight rain\nWalking down the avenue again\n[chorus]\nDancing through the neon glow tonight"),
        ("治愈纯钢琴旋律", "[instrumental]\nSoft solo piano with warm ambient strings, peaceful evening atmosphere"),
    ],
    "svg": [
        ("扁平火箭图标", "生成一个现代简约扁平风格的火箭升空矢量图标，配色柔和协调，viewBox 0 0 256 256。"),
        ("自然树叶徽标", "生成一个极简几何线条风格的绿色树叶徽标矢量图形，viewBox 0 0 256 256。"),
        ("数据增长图标", "生成一个干净现代的数据柱状图与上升趋势箭头矢量图标，viewBox 0 0 256 256。"),
    ],
}

_QUANT_CLEAN_RE = re.compile(
    r"([-_\s]*(?:GGUF|I?Q\d(?:_[A-Z0-9]+)*|BF16|FP16|F16|F32|PQ\d_\d|PTQ\d_\d))+$",
    re.IGNORECASE,
)


def _friendly_model_name(raw: str) -> str:
    """去除文件名中的量化代号、GGUF 后缀与分卷括号，保留清爽可读的模型名称。"""
    s = str(raw or "").strip()
    if s.startswith("local:"):
        s = s[6:]
    s = re.sub(r"\s*\((?:I?Q\d[^)]*|BF16|FP16|F16|FP32|F32|GGUF)\)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"-\d{5}-of-\d{5}$", "", s, flags=re.IGNORECASE)
    s = _QUANT_CLEAN_RE.sub("", s).strip("-_ ")
    return s or str(raw or "本地模型")


def _friendly_edition_info(quant: str, *, recommended: bool, index: int) -> tuple[str, str]:
    """将底层量化档位映射为普通用户一看即懂的版本说明。"""
    q = (quant or "").upper()
    if recommended or "Q4_K_M" in q:
        return "标准均衡版", "效果与速度均衡，适合大多数电脑日常使用"
    if any(k in q for k in ("IQ1", "IQ2", "Q2", "PQ", "PTQ")):
        return "超轻省内存版", "极限压缩体积，尽可能降低内存门槛"
    if any(k in q for k in ("IQ3", "IQ4", "Q3", "Q4_K_S", "Q4_0")):
        return "轻量高速版", "占用内存更少，启动和回复速度更快"
    if any(k in q for k in ("Q5", "Q6")):
        return "增强画质版", "细节表现更出色，占用空间适中"
    if any(k in q for k in ("Q8", "F16", "FP16", "BF16", "F32", "FP32")):
        return "高精完整版", "接近原版最高精度，适合大内存电脑"
    return f"标准版本 {index + 1}", "支持离线本地运行"


def _fmt_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    gb = num_bytes / (1024 ** 3)
    if gb >= 0.1:
        return f"{gb:.2f} GB"
    return f"{max(1, int(round(num_bytes / (1024 ** 2))))} MB"


class LocalAiView(ft.Container):
    """左侧一级导航「本地模型」主视图（常驻槽位，切换页面不中断对话生成或模型下载）。"""

    _keep_mounted: bool = True

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
    ) -> None:
        super().__init__()
        self._saved_page: ft.Page = page
        self.config_service: ConfigService = config_service or ConfigService()
        self.engine_service: LocalAiEngineService = LocalAiEngineService.instance(self.config_service)
        self.api_server: LocalAiApiServer = LocalAiApiServer.instance(self.config_service)
        self._last_data_dir: Path = Path(self.config_service.get_data_dir()).resolve()

        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        # 状态数据
        self._active_mode: str = "studio"
        self._selected_model_id: str = str(self.config_service.get_config_value("local_ai_selected_model_id", "") or "")
        self._enable_thinking: bool = bool(self.config_service.get_config_value("local_ai_enable_thinking", True))
        self._enable_web_search: bool = bool(self.config_service.get_config_value("local_ai_enable_web_search", False))
        self._role_key: str = "general"

        self._sessions: list[dict[str, Any]] = self.engine_service.load_sessions()
        if not self._sessions:
            self._sessions = [self._make_new_session_dict()]
        self._current_session_id: str = self._sessions[0]["id"]

        self._pending_images: list[str] = []
        self._pending_docs: list[str] = []
        self._pending_init_image: str = ""
        self._pending_speaker_audio: str = ""

        self._is_generating: bool = False
        self._is_loading_model: bool = False
        self._gen_cancel_event: Optional[threading.Event] = None

        # 模型广场状态
        self._market_category: str = "all"
        self._market_repos: list[dict[str, Any]] = list(OFFICIAL_SEED_REPOS)
        self._selected_repo: Optional[dict[str, Any]] = OFFICIAL_SEED_REPOS[0] if OFFICIAL_SEED_REPOS else None
        self._inspected_repo_data: Optional[dict[str, Any]] = None
        self._inspecting_repo_id: str = ""
        self._market_synced_once: bool = False
        self._market_searching: bool = False
        self._search_debounce_timer: Optional[threading.Timer] = None
        self._last_dark_mode: Optional[bool] = None

        self._build_ui()
        self._refresh_installed_dropdown(initial=True)
        self._refresh_top_status()
        self._refresh_session_list()
        self._render_current_conversation()
        self._sync_composer_for_capability()

    # ── 基础更新与提示辅助 ──

    @property
    def gguf_service(self) -> GgufModelService:
        """始终动态跟随设置中的当前数据存储目录。"""
        return GgufModelService.instance(self.config_service)

    @property
    def ext_store(self):
        """始终动态跟随设置中的当前扩展工具存储目录。"""
        return get_extension_store(self.config_service)

    def _sync_if_data_dir_changed(self) -> None:
        cur_dir = Path(self.config_service.get_data_dir()).resolve()
        if cur_dir == self._last_data_dir:
            return
        self._last_data_dir = cur_dir
        loaded_sess = self.engine_service.load_sessions()
        self._sessions = loaded_sess if loaded_sess else [self._make_new_session_dict()]
        self._current_session_id = self._sessions[0]["id"]
        self._refresh_installed_dropdown()
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._refresh_session_list()
        if self._active_mode == "installed":
            self._render_installed_list()
        elif self._active_mode == "market":
            self._render_market_repo_list()
            if self._inspected_repo_data:
                self._render_variant_details()
        else:
            self._render_current_conversation()

    def _is_dark_mode(self) -> bool:
        p = self._saved_page
        if p is None:
            return True
        tm = getattr(p, "theme_mode", None)
        if tm == ft.ThemeMode.LIGHT:
            return False
        if tm == ft.ThemeMode.DARK:
            return True
        return getattr(p, "platform_brightness", None) != ft.Brightness.LIGHT

    def before_update(self) -> None:
        super().before_update()
        self._sync_if_data_dir_changed()
        cur_dark = self._is_dark_mode()
        if self._last_dark_mode is not None and self._last_dark_mode != cur_dark:
            target_theme = ft.MarkdownCodeTheme.ATOM_ONE_DARK if cur_dark else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT

            def _sync_md(ctrl: Any) -> None:
                if isinstance(ctrl, ft.Markdown):
                    ctrl.code_theme = target_theme
                c = getattr(ctrl, "content", None)
                if c is not None:
                    _sync_md(c)
                for ch in getattr(ctrl, "controls", None) or []:
                    _sync_md(ch)

            _sync_md(self.messages_col)
        self._last_dark_mode = cur_dark

    def _safe_update(self, ctrl: Optional[ft.Control] = None) -> None:
        target = ctrl or self
        try:
            if getattr(target, "page", None) is not None:
                target.update()
            elif self._saved_page is not None:
                self._saved_page.update()
        except Exception:
            pass

    def _toast(self, message: str, *, error: bool = False) -> None:
        if not self._saved_page:
            return
        try:
            self._saved_page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(message),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2400,
                )
            )
        except Exception:
            pass

    @staticmethod
    def _make_new_session_dict(title: str = "新对话") -> dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:10],
            "title": title,
            "updated_at": time.strftime("%H:%M"),
            "messages": [],
        }

    def _current_session(self) -> dict[str, Any]:
        for s in self._sessions:
            if s["id"] == self._current_session_id:
                return s
        s = self._make_new_session_dict()
        self._sessions.insert(0, s)
        self._current_session_id = s["id"]
        return s

    def _active_model_record(self) -> Optional[dict[str, Any]]:
        if not self._selected_model_id:
            return None
        return self.gguf_service.get_installed_model(self._selected_model_id)

    def _active_capability(self) -> str:
        rec = self._active_model_record()
        if rec:
            return str(rec.get("capability") or "chat")
        loaded = self.engine_service.loaded_model
        if loaded:
            return str(loaded.get("capability") or "chat")
        return "chat"

    # ── 顶层 UI 组装（极简无技术噪音） ──

    def _build_ui(self) -> None:
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("studio", "对话创作", ft.Icons.AUTO_AWESOME_OUTLINED),
                ("market", "模型广场", ft.Icons.STOREFRONT_OUTLINED),
                ("installed", "我的模型", ft.Icons.STORAGE_OUTLINED),
                ("server", "服务设置", ft.Icons.TUNE_ROUNDED),
            ],
            "studio",
            self._on_mode_change,
        )

        self.model_dropdown = workspace_dropdown(
            width=226,
            hint_text="选择模型",
            options=[],
            visible=False,
            on_select=self._on_model_select,
        )

        # 仅当模型常驻内存时才显示「释放内存」按钮，平时完全隐藏不打扰用户
        self.load_btn = ft.OutlinedButton(
            "释放内存",
            icon=ft.Icons.POWER_SETTINGS_NEW_ROUNDED,
            visible=False,
            on_click=self._on_toggle_load_click,
            tooltip="关闭后台运行中的模型并释放占用的电脑内存",
        )

        self.toggle_sidebar_btn = ft.IconButton(
            icon=ft.Icons.VIEW_SIDEBAR_OUTLINED,
            icon_size=17,
            width=32,
            height=32,
            padding=0,
            tooltip="展开 / 收起历史对话列表",
            on_click=self._on_toggle_sidebar,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=7),
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT),
            ),
        )

        top_bar = ft.Row(
            controls=[
                self.mode_tabs,
                ft.Container(
                    content=ft.Row(
                        controls=[
                            self.model_dropdown,
                            self.load_btn,
                            self.toggle_sidebar_btn,
                        ],
                        spacing=6,
                        scroll=ft.ScrollMode.AUTO,
                        alignment=ft.MainAxisAlignment.END,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    expand=True,
                    alignment=ft.Alignment.CENTER_RIGHT,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.studio_pane = self._build_studio_pane()
        self.market_pane = self._build_market_pane()
        self.installed_pane = self._build_installed_pane()
        self.server_pane = self._build_server_pane()
        self.market_pane.visible = False
        self.installed_pane.visible = False
        self.server_pane.visible = False

        self.content = ft.Column(
            controls=[
                top_bar,
                self.studio_pane,
                self.market_pane,
                self.installed_pane,
                self.server_pane,
            ],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    # ── Pane 1: 对话创作 ──

    def _build_studio_pane(self) -> ft.Container:
        self.role_dropdown = workspace_dropdown(
            label="助手角色",
            value=self._role_key,
            options=[ft.dropdown.Option(k, v[0]) for k, v in ROLE_PRESETS.items()],
            on_select=self._on_role_change,
        )

        self.session_list_col = ft.Column(
            spacing=4,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.session_sidebar = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.FilledTonalButton(
                                "新建对话",
                                icon=ft.Icons.ADD_COMMENT_OUTLINED,
                                on_click=self._on_new_session,
                            ),
                            ft.Container(expand=True),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                                icon_size=16,
                                width=28,
                                height=28,
                                padding=0,
                                tooltip="清空历史记录",
                                on_click=self._on_clear_all_sessions,
                            ),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.role_dropdown,
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    self.session_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            width=198,
        )

        self.welcome_box = ft.Container(expand=True, alignment=ft.Alignment.CENTER)
        self.messages_col = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # 附件预览条
        self.attachments_row = ft.Row(spacing=6, run_spacing=4, wrap=True, visible=False)

        # AI 绘画专属直观工具栏（无像素、步数、随机种子等生僻参数）
        self.aspect_dropdown = workspace_dropdown(
            label="画面比例",
            width=142,
            value="768x768",
            options=[
                ft.dropdown.Option("768x768", "方形 1:1"),
                ft.dropdown.Option("1024x576", "横屏 16:9"),
                ft.dropdown.Option("576x1024", "竖屏 9:16"),
                ft.dropdown.Option("896x672", "标准 4:3"),
            ],
        )
        self.steps_dropdown = workspace_dropdown(
            label="画质模式",
            width=136,
            value="8",
            options=[
                ft.dropdown.Option("4", "快速出图"),
                ft.dropdown.Option("8", "标准画质"),
                ft.dropdown.Option("20", "高清精绘"),
            ],
        )
        self.init_img_btn = ft.OutlinedButton(
            "参考图",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传一张参考图片，在其构图基础上生成新画面",
            on_click=self._on_pick_init_image,
        )
        self.image_gen_bar = ft.Row(
            controls=[self.aspect_dropdown, self.steps_dropdown, self.init_img_btn],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 视频专属直观工具栏
        self.video_aspect_dropdown = workspace_dropdown(
            label="视频尺寸",
            width=164,
            value="480x272",
            options=[
                ft.dropdown.Option("480x272", "快速横屏 16:9"),
                ft.dropdown.Option("832x480", "高清横屏 16:9"),
                ft.dropdown.Option("480x832", "高清竖屏 9:16"),
                ft.dropdown.Option("512x512", "方形构图 1:1"),
            ],
        )
        self.video_frames_dropdown = workspace_dropdown(
            label="视频时长",
            width=164,
            value="9",
            options=[
                ft.dropdown.Option("9", "快速预览 (9帧)"),
                ft.dropdown.Option("17", "标准短片 (17帧)"),
                ft.dropdown.Option("33", "长动态 (33帧)"),
            ],
        )
        self.video_init_btn = ft.OutlinedButton(
            "首帧图片",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="可选：上传首帧图片生成动态视频（图生视频）",
            on_click=self._on_pick_init_image,
        )
        self.video_gen_bar = ft.Row(
            controls=[self.video_aspect_dropdown, self.video_frames_dropdown, self.video_init_btn],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 语音合成与零样本声音克隆工具栏
        self.tts_lang_dropdown = workspace_dropdown(
            label="语种",
            width=116,
            value="",
            options=[
                ft.dropdown.Option("", "自动识别"),
                ft.dropdown.Option("zh", "中文"),
                ft.dropdown.Option("en", "英文"),
                ft.dropdown.Option("ja", "日文"),
            ],
        )
        self.tts_voice_tf = workspace_text_field(
            label="预置音色（选填）",
            hint_text="如 af_heart / default",
            width=165,
        )
        self.pick_speaker_btn = ft.OutlinedButton(
            "上传参考人声（克隆音色）",
            icon=ft.Icons.MIC_NONE_ROUNDED,
            tooltip="上传一段 3~15 秒清晰 WAV/MP3 人声样本，即可离线克隆该声音朗读下方文字",
            on_click=self._on_pick_speaker_audio,
        )
        self.tts_ref_text_tf = workspace_text_field(
            label="参考音频原台词（选填，提升克隆还原度）",
            hint_text="填写参考音频里说的原话…",
            width=250,
            visible=False,
        )
        self.tts_bar = ft.Row(
            controls=[self.tts_lang_dropdown, self.tts_voice_tf, self.pick_speaker_btn, self.tts_ref_text_tf],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 音乐词曲编配工具栏
        self.music_tags_tf = workspace_text_field(
            label="曲风与乐器编配",
            hint_text="例如：Genre: acoustic pop, warm female vocal, guitar and piano, 96 BPM",
            value="Genre: acoustic pop, warm vocal, fingerstyle guitar and soft piano, 96 BPM",
        )
        self.music_bar = ft.Container(content=self.music_tags_tf, visible=False)

        # 主输入框
        self.prompt_input = workspace_text_field(
            hint_text="输入问题，或直接拖入图片与文档…",
            multiline=True,
            min_lines=2,
            max_lines=5,
            shift_enter=True,
            on_submit=self._on_send_click,
            border=ft.NoInputBorder(),
            filled=False,
            content_padding=ft.Padding.symmetric(horizontal=6, vertical=4),
        )

        # 输入框底部简洁操作栏
        self.attach_img_btn = ft.TextButton(
            "图片",
            icon=ft.Icons.IMAGE_OUTLINED,
            on_click=self._on_pick_images,
            tooltip="添加图片进行问答或文字提取",
        )
        self.attach_doc_btn = ft.TextButton(
            "文档",
            icon=ft.Icons.ATTACH_FILE_ROUNDED,
            on_click=self._on_pick_docs,
            tooltip="添加 PDF、Word 或文本文档进行阅读总结",
        )
        self.ocr_quick_btn = ft.TextButton(
            "提取表格文字",
            icon=ft.Icons.TABLE_CHART_OUTLINED,
            on_click=self._on_quick_vl_ocr,
            visible=False,
            tooltip="自动识别图片中的文字与表格内容",
        )

        self._think_icon = ft.Icon(
            ft.Icons.PSYCHOLOGY_ROUNDED,
            size=15,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT,
        )
        self._think_label = ft.Text(
            "深度思考",
            size=11,
            weight=ft.FontWeight.W_600 if self._enable_thinking else ft.FontWeight.W_400,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT,
        )
        self.think_chip = SurfaceContainer(
            surface_role="card",
            content=ft.Row([self._think_icon, self._think_label], spacing=4, tight=True),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=14,
            padding=ft.Padding.symmetric(horizontal=9, vertical=4),
            ink=True,
            tooltip="开启后模型会先梳理思路再作答，适合复杂问题",
            on_click=self._on_toggle_thinking,
        )

        self._web_icon = ft.Icon(
            ft.Icons.LANGUAGE_ROUNDED,
            size=15,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT,
        )
        self._web_label = ft.Text(
            "联网搜索",
            size=11,
            weight=ft.FontWeight.W_600 if self._enable_web_search else ft.FontWeight.W_400,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT,
        )
        self.web_search_chip = SurfaceContainer(
            surface_role="card",
            content=ft.Row([self._web_icon, self._web_label], spacing=4, tight=True),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=14,
            padding=ft.Padding.symmetric(horizontal=9, vertical=4),
            ink=True,
            tooltip="开启后自动联网检索最新网页资讯并附带网页参考来源",
            on_click=self._on_toggle_web_search,
        )

        self.send_btn = ft.FilledButton(
            "发送",
            icon=ft.Icons.ARROW_UPWARD_ROUNDED,
            on_click=self._on_send_click,
        )
        self.stop_btn = ft.FilledTonalButton(
            "停止",
            icon=ft.Icons.STOP_ROUNDED,
            visible=False,
            on_click=self._on_stop_click,
        )

        composer_card = SurfaceContainer(
            surface_role="panel",
            content=ft.Column(
                controls=[
                    self.image_gen_bar,
                    self.video_gen_bar,
                    self.tts_bar,
                    self.music_bar,
                    self.attachments_row,
                    self.prompt_input,
                    ft.Row(
                        controls=[
                            ft.Row(
                                controls=[
                                    self.think_chip,
                                    self.web_search_chip,
                                    self.attach_img_btn,
                                    self.attach_doc_btn,
                                    self.ocr_quick_btn,
                                ],
                                spacing=4,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Container(expand=True),
                            self.send_btn,
                            self.stop_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        )

        main_stage = workspace_panel(
            ft.Column(
                controls=[
                    self.welcome_box,
                    self.messages_col,
                    composer_card,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        return ft.Container(
            content=ft.Row(
                controls=[self.session_sidebar, main_stage],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

    # ── Pane 2: 模型广场 ──

    def _build_market_pane(self) -> ft.Container:
        self.market_cat_tabs, _ = segmented_tabs(
            [
                ("all", "全部", None),
                ("chat", "智能对话", None),
                ("vision", "看图识字", None),
                ("image_gen", "AI 绘画", None),
                ("video_gen", "AI 视频", None),
                ("tts", "语音克隆", None),
                ("music_gen", "AI 音乐", None),
                ("svg", "矢量图标", None),
            ],
            "all",
            self._on_market_cat_change,
        )

        self._clear_search_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED,
            icon_size=14,
            width=24,
            height=24,
            padding=0,
            visible=False,
            tooltip="清空搜索词",
            on_click=self._on_clear_market_search,
        )
        self.market_search_tf = workspace_text_field(
            hint_text="在线搜索模型或用途（如 千问 / DeepSeek / 识图 / 绘画）…",
            width=260,
            prefix_icon=ft.Icons.SEARCH,
            suffix=self._clear_search_btn,
            on_change=self._on_market_search_change,
            on_submit=lambda e: self._refresh_market_feed(force=True),
        )

        filter_bar = ft.Row(
            controls=[
                self.market_cat_tabs,
                self.market_search_tf,
                ft.FilledTonalButton(
                    "搜索",
                    icon=ft.Icons.SEARCH_ROUNDED,
                    on_click=lambda e: self._refresh_market_feed(force=True),
                ),
                ft.OutlinedButton(
                    "刷新",
                    icon=ft.Icons.REFRESH_ROUNDED,
                    on_click=lambda e: self._refresh_market_feed(force=True),
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        hw = self.gguf_service.hardware_info()
        hw_banner = SurfaceContainer(
            surface_role="card",
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.MEMORY_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                    ft.Text(
                        f"本机硬件检测：{hw['device_summary']}  ·  建议优先下载 {hw['recommend_max_file_gb']} GB 以内、标有「本机流畅」的模型",
                        size=12,
                        color=ft.Colors.ON_SURFACE,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )

        self.repo_list_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_panel = workspace_panel(self.repo_list_col, expand=True)

        self.variant_empty_box = empty_state_box(
            ft.Icons.CLOUD_DOWNLOAD_OUTLINED,
            "选择左侧模型查看可下载版本",
            "系统会自动根据你的电脑配置推荐最流畅的版本",
            expand=True,
        )
        self.variant_detail_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_panel = workspace_panel(
            ft.Column(
                controls=[self.variant_empty_box, self.variant_detail_col],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    filter_bar,
                    hw_banner,
                    ResizableSplitRow(
                        left_panel,
                        right_panel,
                        initial_ratio=0.44,
                        min_ratio=0.30,
                        max_ratio=0.65,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    # ── Pane 3: 我的模型 ──

    def _build_installed_pane(self) -> ft.Container:
        self.disk_usage_pill = status_pill("已安装 0 款模型", tone="neutral")

        toolbar = ft.Row(
            controls=[
                self.disk_usage_pill,
                ft.FilledTonalButton(
                    "导入本地模型",
                    icon=ft.Icons.FILE_OPEN_OUTLINED,
                    on_click=self._on_import_local_gguf,
                ),
                ft.OutlinedButton(
                    "检查模型更新",
                    icon=ft.Icons.UPDATE_ROUNDED,
                    on_click=self._on_check_model_updates,
                ),
                ft.OutlinedButton(
                    "打开存储文件夹",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda e: reveal_in_file_manager(self.gguf_service.models_root),
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.installed_empty_box = empty_state_box(
            ft.Icons.STORAGE_OUTLINED,
            "还没有下载本地模型",
            "前往「模型广场」挑选一款适合你的模型即可离线使用",
            button_label="去模型广场挑选",
            button_icon=ft.Icons.STOREFRONT_OUTLINED,
            on_click=lambda e: self._switch_to_mode("market"),
            expand=True,
        )
        self.installed_list_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    toolbar,
                    workspace_panel(
                        ft.Column(
                            controls=[self.installed_empty_box, self.installed_list_col],
                            spacing=6,
                            expand=True,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                        expand=True,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    # ── Pane 4: 服务设置（开放 API 网关 + 自启动 + 模型启动参数，类 Ollama） ──

    def _build_server_pane(self) -> ft.Container:
        srv_cfg = self.api_server.get_config()
        lp = self.engine_service.get_launch_params()
        auto_svc = AutoStartService()

        self.api_status_pill = status_pill("未开启", tone="neutral")
        self.api_toggle_btn = ft.FilledButton(
            "开启 API 服务",
            icon=ft.Icons.PLAY_ARROW_ROUNDED,
            on_click=self._on_toggle_api_server,
        )
        self.api_port_tf = workspace_text_field(
            label="服务监听端口",
            value=str(srv_cfg.get("port", 11435)),
            width=135,
        )
        self.api_lan_switch = ft.Switch(
            label="允许局域网其他设备访问 (0.0.0.0)",
            value=bool(srv_cfg.get("allow_lan", False)),
            on_change=self._on_save_api_server_settings,
        )
        self.api_key_tf = workspace_text_field(
            label="访问密钥 API Key（选填，留空免密）",
            hint_text="设置后外部调用需携带 Bearer 密钥",
            value=str(srv_cfg.get("api_key", "")),
            password=True,
            can_reveal_password=True,
            width=260,
        )
        self.api_endpoint_txt = ft.Text(
            f"OpenAI 兼容地址：{self.api_server.base_url}   |   Ollama 兼容地址：{self.api_server.base_url[:-3]}",
            size=12,
            selectable=True,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        api_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.HUB_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("本地开放 API 接口服务", size=15, weight=ft.FontWeight.W_600),
                            self.api_status_pill,
                            ft.Container(expand=True),
                            self.api_toggle_btn,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "同时兼容 OpenAI (/v1/chat/completions, /v1/images/generations, /v1/audio/speech) 与 Ollama (/api/tags, /api/chat) 双协议。"
                        "外部工具请求指定模型时会自动在后台按需加载。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Row(
                        controls=[
                            self.api_port_tf,
                            self.api_key_tf,
                            self.api_lan_switch,
                            ft.OutlinedButton(
                                "应用端口与密钥",
                                icon=ft.Icons.CHECK_ROUNDED,
                                on_click=self._on_save_api_server_settings,
                            ),
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            ft.Container(content=self.api_endpoint_txt, expand=True),
                            ft.OutlinedButton(
                                "复制接口地址",
                                icon=ft.Icons.CONTENT_COPY_ROUNDED,
                                on_click=lambda _: self._saved_page.run_task(self._copy_text, self.api_server.base_url),
                            ),
                            ft.OutlinedButton(
                                "复制调用示例",
                                icon=ft.Icons.CODE_ROUNDED,
                                on_click=self._on_copy_curl_snippet,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
        )

        # 卡片 2：开机与启动自运行策略
        try:
            boot_enabled = auto_svc.is_enabled() if auto_svc.supported() else False
        except Exception:
            boot_enabled = bool(self.config_service.get_config_value("auto_start", False))

        self.os_boot_switch = ft.Switch(
            label="开机自动启动 MTools" if auto_svc.supported() else "开机自动启动（当前系统不支持）",
            value=boot_enabled,
            disabled=not auto_svc.supported(),
            on_change=self._on_toggle_os_boot,
        )
        self.auto_api_switch = ft.Switch(
            label="打开软件时自动启动本地 API 服务",
            value=bool(srv_cfg.get("auto_start_server", False)),
            on_change=self._on_save_startup_policy,
        )
        self.auto_model_dropdown = workspace_dropdown(
            label="启动时自动预热常驻模型",
            width=260,
            value=str(srv_cfg.get("auto_load_model_id", "")),
            options=[ft.dropdown.Option("", "不预热（收到提问或 API 请求时按需加载）")],
            on_select=self._on_save_startup_policy,
        )
        self.keep_alive_dropdown = workspace_dropdown(
            label="空闲自动释放内存时间 (Keep Alive)",
            width=210,
            value=str(lp.get("keep_alive_minutes", 15)),
            options=[
                ft.dropdown.Option("5", "5 分钟无对话自动释放"),
                ft.dropdown.Option("15", "15 分钟无对话自动释放"),
                ft.dropdown.Option("30", "30 分钟无对话自动释放"),
                ft.dropdown.Option("-1", "常驻内存（不自动释放）"),
            ],
            on_select=self._on_save_launch_params,
        )

        autostart_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.ROCKET_LAUNCH_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("开机自启动与后台驻留策略", size=15, weight=ft.FontWeight.W_600),
                        ],
                        spacing=8,
                    ),
                    ft.Row(
                        controls=[self.os_boot_switch, self.auto_api_switch],
                        spacing=20,
                        run_spacing=6,
                        wrap=True,
                    ),
                    ft.Row(
                        controls=[self.auto_model_dropdown, self.keep_alive_dropdown],
                        spacing=12,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
        )

        # 卡片 3：模型默认启动与推理参数
        self.param_ctx_dropdown = workspace_dropdown(
            label="默认上下文长度 (Context)",
            width=175,
            value=str(lp.get("ctx_size", 8192)),
            options=[
                ft.dropdown.Option("4096", "4K (省内存)"),
                ft.dropdown.Option("8192", "8K (推荐日常)"),
                ft.dropdown.Option("16384", "16K (长文档)"),
                ft.dropdown.Option("32768", "32K (超长上下文)"),
                ft.dropdown.Option("65536", "64K (大内存工作站)"),
            ],
        )
        ngl_init = int(lp.get("n_gpu_layers", -1))
        ngl_preset = "-1" if ngl_init < 0 else ("0" if ngl_init == 0 else "custom")
        self.param_ngl_dropdown = workspace_dropdown(
            label="GPU 加速层数 (-ngl)",
            width=185,
            value=ngl_preset,
            options=[
                ft.dropdown.Option("-1", "全部交由 GPU 加速"),
                ft.dropdown.Option("0", "仅使用 CPU 运行"),
                ft.dropdown.Option("custom", "自定义加载层数"),
            ],
            on_select=lambda _: self._on_ngl_preset_change(),
        )
        self.param_ngl_custom_tf = workspace_text_field(
            label="自定义层数",
            value=str(max(1, ngl_init)) if ngl_preset == "custom" else "24",
            width=105,
            visible=ngl_preset == "custom",
        )
        self.param_kv_dropdown = workspace_dropdown(
            label="KV 缓存精度",
            width=185,
            value=str(lp.get("kv_cache_type", "f16")),
            options=[
                ft.dropdown.Option("f16", "标准无损 (F16)"),
                ft.dropdown.Option("q8_0", "均衡省内存 (Q8_0)"),
                ft.dropdown.Option("q4_0", "极致省内存 (Q4_0)"),
            ],
        )
        self.param_parallel_dropdown = workspace_dropdown(
            label="并发请求槽位",
            width=135,
            value=str(lp.get("parallel", 1)),
            options=[
                ft.dropdown.Option("1", "单路 (1)"),
                ft.dropdown.Option("2", "双路并发 (2)"),
                ft.dropdown.Option("4", "四路并发 (4)"),
            ],
        )
        self.param_threads_tf = workspace_text_field(
            label="CPU 线程数（0=自动）",
            value=str(lp.get("threads", 0)),
            width=145,
        )
        self.param_temp_tf = workspace_text_field(
            label="默认温度 (0~2)",
            value=str(lp.get("temperature", 0.7)),
            width=125,
        )
        self.param_fa_switch = ft.Switch(
            label="开启 Flash Attention 加速",
            value=bool(lp.get("flash_attn", True)),
        )
        self.param_extra_tf = workspace_text_field(
            label="附加自定义启动参数（高阶可选，直接透传给 llama-server）",
            hint_text="例如：--rope-scale 2 --no-mmap",
            value=str(lp.get("extra_args", "")),
        )

        params_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.SLIDERS_OUTLINED if hasattr(ft.Icons, "SLIDERS_OUTLINED") else ft.Icons.TUNE_ROUNDED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("模型默认启动与推理参数", size=15, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            ft.FilledButton(
                                "保存参数设置",
                                icon=ft.Icons.SAVE_OUTLINED,
                                on_click=self._on_save_launch_params,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.param_ctx_dropdown,
                            self.param_ngl_dropdown,
                            self.param_ngl_custom_tf,
                            self.param_kv_dropdown,
                            self.param_parallel_dropdown,
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.param_threads_tf,
                            self.param_temp_tf,
                            self.param_fa_switch,
                        ],
                        spacing=14,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.param_extra_tf,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        return ft.Container(
            content=workspace_panel(
                ft.Column(
                    controls=[api_card, autostart_card, params_card],
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                expand=True,
            ),
            expand=True,
        )

    # ── 顶栏状态与模式切换逻辑 ──

    def _switch_to_mode(self, mode: str) -> None:
        self._set_mode_tab(mode)
        self._on_mode_change(mode)

    def _on_mode_change(self, mode: str) -> None:
        self._active_mode = mode
        self.studio_pane.visible = mode == "studio"
        self.market_pane.visible = mode == "market"
        self.installed_pane.visible = mode == "installed"
        self.server_pane.visible = mode == "server"
        self.toggle_sidebar_btn.visible = mode == "studio"

        if mode == "market":
            self._render_market_repo_list()
            if not self._market_synced_once:
                self._market_synced_once = True
                self._refresh_market_feed(force=False)
            elif self._selected_repo and not self._inspected_repo_data:
                self._inspect_repo_async(self._selected_repo)
        elif mode == "installed":
            self._render_installed_list()
        elif mode == "server":
            self._refresh_server_pane_ui()
        else:
            self._render_current_conversation()

        self._safe_update()

    def _on_toggle_sidebar(self, e=None) -> None:
        self.session_sidebar.visible = not self.session_sidebar.visible
        self._safe_update()

    # ── 开放 API 服务、开机自启与启动参数处理逻辑 ──

    def _refresh_server_pane_ui(self) -> None:
        srv_cfg = self.api_server.get_config()
        running = self.api_server.is_running
        pill = status_pill(
            f"运行中 · 端口 {self.api_server._bound_port}" if running else "未开启",
            tone="ok" if running else "neutral",
        )
        self.api_status_pill.bgcolor = pill.bgcolor
        self.api_status_pill.content = pill.content
        self.api_toggle_btn.content = "停止 API 服务" if running else "开启 API 服务"
        self.api_toggle_btn.icon = ft.Icons.STOP_ROUNDED if running else ft.Icons.PLAY_ARROW_ROUNDED

        lan_note = f"   |   局域网地址：{self.api_server.lan_base_url}" if srv_cfg.get("allow_lan") else ""
        self.api_endpoint_txt.value = (
            f"OpenAI 接口：{self.api_server.base_url}   |   Ollama 接口：{self.api_server.base_url[:-3]}{lan_note}"
        )

        # 刷新自启预热模型列表
        chat_models = [
            m for m in self.gguf_service.list_installed_models()
            if str(m.get("capability") or "chat") in ("chat", "vision", "svg")
        ]
        opts = [ft.dropdown.Option("", "不预热（收到提问或 API 请求时按需加载）")]
        for m in chat_models:
            opts.append(ft.dropdown.Option(m["id"], _friendly_model_name(str(m.get("title") or m["id"]))))
        self.auto_model_dropdown.options = opts
        cur_auto = str(srv_cfg.get("auto_load_model_id") or "")
        self.auto_model_dropdown.value = cur_auto if any(o.key == cur_auto for o in opts) else ""

    def _on_toggle_api_server(self, e=None) -> None:
        try:
            if self.api_server.is_running:
                self.api_server.stop()
                self._toast("已停止本地开放 API 服务")
            else:
                port_val = int((self.api_port_tf.value or "11435").strip())
                lan_val = bool(self.api_lan_switch.value)
                key_val = (self.api_key_tf.value or "").strip()
                self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
                url = self.api_server.start(port=port_val, allow_lan=lan_val)
                self._toast(f"本地开放 API 服务已启动：{url}")
            self._refresh_server_pane_ui()
            self._safe_update()
        except Exception as exc:
            self._toast(f"启动服务失败：{exc}", error=True)

    def _on_save_api_server_settings(self, e=None) -> None:
        try:
            port_val = max(1024, min(65535, int((self.api_port_tf.value or "11435").strip())))
            lan_val = bool(self.api_lan_switch.value)
            key_val = (self.api_key_tf.value or "").strip()
            self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
            if self.api_server.is_running:
                self.api_server.stop()
                self.api_server.start(port=port_val, allow_lan=lan_val)
            self._refresh_server_pane_ui()
            self._toast("已更新 API 服务配置")
            self._safe_update()
        except Exception as exc:
            self._toast(f"端口格式有误：{exc}", error=True)

    def _on_copy_curl_snippet(self, e=None) -> None:
        base = self.api_server.base_url
        key = (self.api_key_tf.value or "").strip() or "local-gguf"
        models = self.gguf_service.list_installed_models()
        sample_model = models[0]["id"] if models else "local-model"
        snippet = (
            f'curl {base}/chat/completions \\\n'
            f'  -H "Content-Type: application/json" \\\n'
            f'  -H "Authorization: Bearer {key}" \\\n'
            f'  -d \'{{"model": "{sample_model}", "messages": [{{"role": "user", "content": "你好"}}], "stream": false}}\''
        )
        if self._saved_page:
            self._saved_page.run_task(self._copy_text, snippet)

    def _on_toggle_os_boot(self, e=None) -> None:
        svc = AutoStartService()
        want = bool(self.os_boot_switch.value)
        try:
            if want:
                svc.enable()
            else:
                svc.disable()
            self.config_service.set_config_value("auto_start", want)
            self._toast("已开启开机自启动" if want else "已关闭开机自启动")
        except Exception as exc:
            self.os_boot_switch.value = not want
            self._toast(f"设置开机自启动失败：{exc}", error=True)
        self._safe_update()

    def _on_save_startup_policy(self, e=None) -> None:
        self.api_server.save_config(
            {
                "auto_start_server": bool(self.auto_api_switch.value),
                "auto_load_model_id": str(self.auto_model_dropdown.value or ""),
            }
        )
        self._toast("已保存自启动策略")

    def _on_ngl_preset_change(self) -> None:
        self.param_ngl_custom_tf.visible = self.param_ngl_dropdown.value == "custom"
        self._safe_update()

    def _on_save_launch_params(self, e=None) -> None:
        try:
            ngl_sel = str(self.param_ngl_dropdown.value or "-1")
            if ngl_sel == "custom":
                ngl_val = max(0, int((self.param_ngl_custom_tf.value or "24").strip()))
            else:
                ngl_val = int(ngl_sel)
            threads_val = max(0, int((self.param_threads_tf.value or "0").strip()))
            temp_val = max(0.0, min(2.0, float((self.param_temp_tf.value or "0.7").strip())))
            self.engine_service.save_global_launch_params(
                {
                    "ctx_size": int(self.param_ctx_dropdown.value or "8192"),
                    "n_gpu_layers": ngl_val,
                    "kv_cache_type": str(self.param_kv_dropdown.value or "f16"),
                    "parallel": int(self.param_parallel_dropdown.value or "1"),
                    "threads": threads_val,
                    "temperature": temp_val,
                    "flash_attn": bool(self.param_fa_switch.value),
                    "extra_args": (self.param_extra_tf.value or "").strip(),
                    "keep_alive_minutes": int(self.keep_alive_dropdown.value or "15"),
                }
            )
            self._toast("模型启动参数已保存（下次加载或切换模型时自动生效）")
        except Exception as exc:
            self._toast(f"参数格式有误：{exc}", error=True)

    def _open_model_params_dialog(self, model_record: dict[str, Any]) -> None:
        if not self._saved_page:
            return
        mid = model_record["id"]
        ov = self.engine_service.get_model_override(mid)
        clean_title = _friendly_model_name(str(model_record.get("title") or mid))

        ctx_dd = workspace_dropdown(
            label="专属上下文长度",
            width=210,
            value=str(ov.get("ctx_size", "")),
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("4096", "4K"),
                ft.dropdown.Option("8192", "8K"),
                ft.dropdown.Option("16384", "16K"),
                ft.dropdown.Option("32768", "32K"),
                ft.dropdown.Option("65536", "64K"),
            ],
        )
        kv_dd = workspace_dropdown(
            label="专属 KV 缓存精度",
            width=210,
            value=str(ov.get("kv_cache_type", "")),
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("f16", "标准 F16"),
                ft.dropdown.Option("q8_0", "省内存 Q8_0"),
                ft.dropdown.Option("q4_0", "极致省内存 Q4_0"),
            ],
        )
        ngl_tf = workspace_text_field(
            label="专属 GPU 层数（留空跟随全局，-1 全量 GPU，0 纯 CPU）",
            value="" if "n_gpu_layers" not in ov else str(ov["n_gpu_layers"]),
        )
        extra_tf = workspace_text_field(
            label="专属附加启动参数（选填）",
            hint_text="如 --rope-scale 2",
            value=str(ov.get("extra_args", "")),
        )

        def _save(_e) -> None:
            new_ov: dict[str, Any] = {}
            if ctx_dd.value:
                new_ov["ctx_size"] = int(ctx_dd.value)
            if kv_dd.value:
                new_ov["kv_cache_type"] = str(kv_dd.value)
            if (ngl_tf.value or "").strip():
                try:
                    new_ov["n_gpu_layers"] = int(ngl_tf.value.strip())
                except ValueError:
                    pass
            if (extra_tf.value or "").strip():
                new_ov["extra_args"] = extra_tf.value.strip()
            self.engine_service.save_model_override(mid, new_ov)
            self._saved_page.pop_dialog()
            self._toast(f"已保存「{clean_title}」的专属启动参数")

        def _reset(_e) -> None:
            self.engine_service.save_model_override(mid, {})
            self._saved_page.pop_dialog()
            self._toast("已恢复为全局默认参数")

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(f"模型启动参数 · {clean_title}", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=440,
                content=ft.Column(
                    controls=[
                        ft.Row([ctx_dd, kv_dd], spacing=10, wrap=True),
                        ngl_tf,
                        extra_tf,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("恢复默认", on_click=_reset),
                ft.TextButton("取消", on_click=lambda _: self._saved_page.pop_dialog()),
                ft.FilledButton("保存", on_click=_save),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

    def _refresh_top_status(self) -> None:
        loaded = self.engine_service.loaded_model
        is_running = bool(loaded and self.engine_service.is_llama_running)
        self.load_btn.visible = is_running
        self.load_btn.disabled = self._is_loading_model or self._is_generating

    def _refresh_installed_dropdown(self, *, initial: bool = False) -> None:
        models = self.gguf_service.list_installed_models()
        opts: list[ft.dropdown.Option] = []
        ids: list[str] = []
        for m in models:
            mid = str(m["id"])
            ids.append(mid)
            clean_name = _friendly_model_name(str(m.get("title") or mid))
            opts.append(ft.dropdown.Option(mid, clean_name))

        self.model_dropdown.options = opts
        self.model_dropdown.visible = bool(opts)
        if self._selected_model_id in ids:
            self.model_dropdown.value = self._selected_model_id
        elif ids:
            self._selected_model_id = ids[0]
            self.model_dropdown.value = ids[0]
            if not initial:
                self.config_service.set_config_value("local_ai_selected_model_id", self._selected_model_id)
        else:
            self._selected_model_id = ""
            self.model_dropdown.value = None

    def _on_model_select(self, e) -> None:
        new_id = str(self.model_dropdown.value or "")
        if not new_id or new_id == self._selected_model_id:
            return
        self._selected_model_id = new_id
        self.config_service.set_config_value("local_ai_selected_model_id", new_id)
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._render_current_conversation()
        self._safe_update()

    def _on_toggle_load_click(self, e=None) -> None:
        if self.engine_service.loaded_model:
            self.engine_service.unload_model()
            self._refresh_top_status()
            self._toast("已关闭后台模型并释放内存")
            self._safe_update()

    def _on_bind_global_ai_for_model(self, model_id: str) -> None:
        rec = self.gguf_service.get_installed_model(model_id)
        if not rec:
            return

        def _worker() -> None:
            try:
                self._ensure_engine_installed_blocking("llama_cpp")
                self.engine_service.load_model(rec)
                self.engine_service.bind_as_default_mtools_ai()
                self._refresh_top_status()
                self._render_installed_list()
                self._toast(f"已将「{_friendly_model_name(rec['title'])}」设为软件内翻译与字幕默认 AI")
                self._safe_update()
            except Exception as exc:
                self._toast(f"设置失败：{exc}", error=True)

        threading.Thread(target=_worker, daemon=True, name="bind-default-ai").start()

    # ── 无感自动准备运行环境 ──

    def _ensure_engine_installed_blocking(
        self,
        ext_key: str,
        *,
        on_status=None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """若本地尚未准备对应推理组件，自动在后台下载配置并实时回报简洁进度。"""
        info = self.ext_store.inspect(ext_key)
        if info.state in ("installed", "external") and info.path:
            return

        job = self.ext_store.start(ext_key)
        while job.state in ACTIVE_DOWNLOAD_STATES:
            if cancel_event and cancel_event.is_set():
                self.ext_store.cancel(ext_key)
                raise InterruptedError("已取消操作")
            if callable(on_status):
                pct = int(max(1.0, min(99.0, job.progress * 100.0)))
                on_status(job.progress, f"首次使用，正在自动准备本地加速环境（{pct}%）…")
            time.sleep(0.2)

        if job.state != "complete":
            raise RuntimeError(job.message or "自动准备运行环境未完成，请检查网络连接后重试")

    # ── 能力自适应输入台与附件管理 ──

    def _sync_composer_for_capability(self) -> None:
        cap = self._active_capability()
        is_img_gen = cap == "image_gen"
        is_vid_gen = cap == "video_gen"
        is_tts = cap == "tts"
        is_music = cap == "music_gen"
        is_vision = cap == "vision"
        is_media_gen = cap in ("image_gen", "video_gen", "tts", "music_gen")

        self.image_gen_bar.visible = is_img_gen
        self.video_gen_bar.visible = is_vid_gen
        self.tts_bar.visible = is_tts
        self.music_bar.visible = is_music
        self.think_chip.visible = cap in ("chat", "vision")
        self.web_search_chip.visible = cap in ("chat", "vision")
        self.attach_img_btn.visible = not is_media_gen
        self.attach_doc_btn.visible = not is_media_gen
        self.ocr_quick_btn.visible = is_vision
        self.tts_ref_text_tf.visible = is_tts and bool(self._pending_speaker_audio)

        if is_img_gen:
            self.prompt_input.hint_text = "描述你想生成的画面内容，例如：夕阳下的海边灯塔，温暖水彩画风…"
            self.send_btn.content = "生成图片"
            self.send_btn.icon = ft.Icons.BRUSH_ROUNDED
        elif is_vid_gen:
            self.prompt_input.hint_text = "描述你想生成的动态视频镜头，例如：金色夕阳下海浪轻拍礁石，镜头缓缓推进…"
            self.send_btn.content = "生成视频"
            self.send_btn.icon = ft.Icons.MOVIE_CREATION_OUTLINED
        elif is_tts:
            self.prompt_input.hint_text = "输入需要合成配音的文字内容（上传上方参考人声即可离线克隆该声音朗读）…"
            self.send_btn.content = "克隆并合成" if self._pending_speaker_audio else "生成语音"
            self.send_btn.icon = ft.Icons.GRAPHIC_EQ_ROUNDED
        elif is_music:
            self.prompt_input.hint_text = "输入歌词结构（如 [verse] ... [chorus] ...）或纯音乐氛围描述…"
            self.send_btn.content = "生成音乐"
            self.send_btn.icon = ft.Icons.MUSIC_NOTE_ROUNDED
        elif is_vision:
            self.prompt_input.hint_text = "上传或拖入图片、截图、文档，直接提问或提取文字表格…"
            self.send_btn.content = "发送"
            self.send_btn.icon = ft.Icons.ARROW_UPWARD_ROUNDED
        elif cap == "svg":
            self.prompt_input.hint_text = "描述你想生成的图标内容与风格，例如：简约蓝色云朵同步图标…"
            self.send_btn.content = "生成图标"
            self.send_btn.icon = ft.Icons.POLYLINE_ROUNDED
        else:
            self.prompt_input.hint_text = "输入问题，或直接拖入图片与文档…"
            self.send_btn.content = "发送"
            self.send_btn.icon = ft.Icons.ARROW_UPWARD_ROUNDED

        self._render_attachments_bar()

    def _on_toggle_thinking(self, e=None) -> None:
        self._enable_thinking = not self._enable_thinking
        self.config_service.set_config_value("local_ai_enable_thinking", self._enable_thinking)
        self.think_chip.bgcolor = ft.Colors.PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.SURFACE_CONTAINER_HIGH
        self._think_icon.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT
        self._think_label.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT
        self._think_label.weight = ft.FontWeight.W_600 if self._enable_thinking else ft.FontWeight.W_400
        self._safe_update(self.think_chip)

    def _on_toggle_web_search(self, e=None) -> None:
        self._enable_web_search = not self._enable_web_search
        self.config_service.set_config_value("local_ai_enable_web_search", self._enable_web_search)
        self.web_search_chip.bgcolor = ft.Colors.PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.SURFACE_CONTAINER_HIGH
        self._web_icon.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT
        self._web_label.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT
        self._web_label.weight = ft.FontWeight.W_600 if self._enable_web_search else ft.FontWeight.W_400
        self._safe_update(self.web_search_chip)

    def _on_role_change(self, e=None) -> None:
        self._role_key = str(self.role_dropdown.value or "general")

    def _on_quick_vl_ocr(self, e=None) -> None:
        self._role_key = "vl_ocr"
        self.role_dropdown.value = "vl_ocr"
        if not (self.prompt_input.value or "").strip():
            self.prompt_input.value = "请完整提取图中的文字与表格内容，并按清晰易读的格式整理。"
        self._safe_update()

    def _render_attachments_bar(self) -> None:
        chips: list[ft.Control] = []
        if self._pending_speaker_audio:
            p = Path(self._pending_speaker_audio)
            chips.append(
                self._make_attachment_chip(
                    f"参考人声: {p.name}",
                    lambda: self._remove_attachment("speaker", ""),
                    icon=ft.Icons.MIC_NONE_ROUNDED,
                )
            )
        if self._pending_init_image:
            p = Path(self._pending_init_image)
            chips.append(
                self._make_attachment_chip(
                    f"参考图: {p.name}",
                    lambda: self._remove_attachment("init", ""),
                    icon=ft.Icons.BRUSH_OUTLINED,
                )
            )
        for img in list(self._pending_images):
            p = Path(img)
            chips.append(
                self._make_attachment_chip(
                    p.name,
                    lambda path=img: self._remove_attachment("img", path),
                    icon=ft.Icons.IMAGE_OUTLINED,
                )
            )
        for doc in list(self._pending_docs):
            p = Path(doc)
            chips.append(
                self._make_attachment_chip(
                    p.name,
                    lambda path=doc: self._remove_attachment("doc", path),
                    icon=ft.Icons.DESCRIPTION_OUTLINED,
                )
            )

        self.attachments_row.controls = chips
        self.attachments_row.visible = bool(chips)

    def _make_attachment_chip(self, label: str, on_remove, *, icon=None) -> ft.Container:
        row_items: list[ft.Control] = []
        if icon is not None:
            row_items.append(ft.Icon(icon, size=13, color=ft.Colors.ON_SURFACE_VARIANT))
        row_items.extend([
            ft.Text(label, size=11, no_wrap=True),
            ft.IconButton(
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=13,
                width=20,
                height=20,
                padding=0,
                on_click=lambda _: on_remove(),
            ),
        ])
        return ft.Container(
            content=ft.Row(
                row_items,
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=6,
            padding=ft.Padding.only(left=8, right=3, top=2, bottom=2),
        )

    def _remove_attachment(self, kind: str, path: str) -> None:
        if kind == "init":
            self._pending_init_image = ""
        elif kind == "speaker":
            self._pending_speaker_audio = ""
            self.tts_ref_text_tf.visible = False
            if self._active_capability() == "tts":
                self.send_btn.content = "生成语音"
        elif kind == "img" and path in self._pending_images:
            self._pending_images.remove(path)
        elif kind == "doc" and path in self._pending_docs:
            self._pending_docs.remove(path)
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_speaker_audio(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择参考人声样本 (3~15秒 WAV / MP3)",
            allowed_extensions=["wav", "mp3", "flac", "m4a"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            self._pending_speaker_audio = files[0].path
            self.tts_ref_text_tf.visible = True
            self.send_btn.content = "克隆并合成"
            self._render_attachments_bar()
            self._safe_update()

    async def _on_pick_images(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择图片",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=True,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if fp and fp not in self._pending_images:
                self._pending_images.append(fp)
        if self._active_capability() == "chat":
            rec = self._active_model_record()
            if rec and not rec.get("mmproj_path"):
                self._toast("当前模型仅支持纯文字对话，如需看图提问请切换「看图识字」类模型")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_docs(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择需要阅读分析的文档",
            allowed_extensions=["pdf", "docx", "txt", "md", "json", "csv", "py", "js", "ts", "sql", "yaml", "log"],
            allow_multiple=True,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if fp and fp not in self._pending_docs:
                self._pending_docs.append(fp)
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_init_image(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择参考图片",
            allowed_extensions=["png", "jpg", "jpeg", "webp"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            self._pending_init_image = files[0].path
            self._render_attachments_bar()
            self._safe_update()

    def apply_handoff_text(self, text: str) -> None:
        self._switch_to_mode("studio")
        self.prompt_input.value = text
        self._safe_update()

    def add_files(self, files: list) -> None:
        imported = 0
        for raw in files:
            p = Path(raw)
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext == ".gguf":
                try:
                    rec = self.gguf_service.import_local_gguf(p)
                    self._selected_model_id = rec["id"]
                    self.config_service.set_config_value("local_ai_selected_model_id", rec["id"])
                    imported += 1
                except Exception as exc:
                    self._toast(f"导入失败: {exc}", error=True)
            elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
                if self._active_capability() == "image_gen":
                    self._pending_init_image = str(p)
                elif str(p) not in self._pending_images:
                    self._pending_images.append(str(p))
            else:
                if str(p) not in self._pending_docs:
                    self._pending_docs.append(str(p))

        if imported > 0:
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._refresh_top_status()
            self._render_current_conversation()
            self._toast(f"已成功添加 {imported} 款本地模型")
        else:
            self._switch_to_mode("studio")
            self._render_attachments_bar()
        self._safe_update()

    # ── 会话管理与对话气泡渲染 ──

    def _on_new_session(self, e=None) -> None:
        if self._is_generating:
            self._toast("请先等待当前回复完成")
            return
        cur = self._current_session()
        if not cur.get("messages"):
            return
        new_s = self._make_new_session_dict()
        self._sessions.insert(0, new_s)
        self._current_session_id = new_s["id"]
        self.engine_service.save_sessions(self._sessions)
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _on_clear_all_sessions(self, e=None) -> None:
        if self._is_generating:
            return
        self._sessions = [self._make_new_session_dict()]
        self._current_session_id = self._sessions[0]["id"]
        self.engine_service.save_sessions(self._sessions)
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _select_session(self, sid: str) -> None:
        if self._is_generating or sid == self._current_session_id:
            return
        self._current_session_id = sid
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _delete_session(self, sid: str) -> None:
        if self._is_generating:
            return
        self._sessions = [s for s in self._sessions if s["id"] != sid]
        if not self._sessions:
            self._sessions = [self._make_new_session_dict()]
        if self._current_session_id == sid:
            self._current_session_id = self._sessions[0]["id"]
        self.engine_service.save_sessions(self._sessions)
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _refresh_session_list(self) -> None:
        rows: list[ft.Control] = []
        for s in self._sessions:
            sid = s["id"]
            is_cur = sid == self._current_session_id
            rows.append(
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.CHAT_BUBBLE_ROUNDED if is_cur else ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                                size=13,
                                color=ft.Colors.ON_PRIMARY_CONTAINER if is_cur else ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Text(
                                s.get("title") or "新对话",
                                size=12,
                                weight=ft.FontWeight.W_600 if is_cur else ft.FontWeight.W_400,
                                color=ft.Colors.ON_PRIMARY_CONTAINER if is_cur else ft.Colors.ON_SURFACE,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE_ROUNDED,
                                icon_size=13,
                                width=22,
                                height=22,
                                padding=0,
                                tooltip="删除",
                                on_click=lambda _, target_id=sid: self._delete_session(target_id),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_cur else ft.Colors.TRANSPARENT,
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    ink=True,
                    on_click=lambda _, target_id=sid: self._select_session(target_id),
                )
            )
        self.session_list_col.controls = rows

    def _render_current_conversation(self) -> None:
        session = self._current_session()
        msgs = session.get("messages") or []
        if not msgs:
            self.messages_col.visible = False
            self.welcome_box.visible = True
            self.welcome_box.content = self._build_welcome_content()
            return

        self.welcome_box.visible = False
        self.messages_col.visible = True
        self.messages_col.controls = [self._build_message_bubble(m) for m in msgs]

    def _build_welcome_content(self) -> ft.Control:
        rec = self._active_model_record()
        if rec is None:
            return ft.Column(
                controls=[
                    ft.Container(
                        content=ft.Icon(ft.Icons.AUTO_AWESOME_ROUNDED, size=32, color=ft.Colors.PRIMARY),
                        width=60,
                        height=60,
                        border_radius=30,
                        bgcolor=ft.Colors.PRIMARY_CONTAINER,
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Text("本地 AI 助手", size=17, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER),
                    ft.Text(
                        "在你的电脑上离线私密运行 · 支持智能对话、看图识字、文档总结与 AI 绘画",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            ft.FilledButton(
                                "去模型广场挑选模型",
                                icon=ft.Icons.STOREFRONT_OUTLINED,
                                on_click=lambda e: self._switch_to_mode("market"),
                            ),
                            ft.OutlinedButton(
                                "导入本地模型文件",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                on_click=self._on_import_local_gguf,
                            ),
                        ],
                        spacing=10,
                        run_spacing=6,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                spacing=12,
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )

        cap = str(rec.get("capability") or "chat")
        cap_label, cap_tone, cap_icon = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        starters = STARTER_PROMPTS.get(cap, STARTER_PROMPTS["chat"])
        clean_name = _friendly_model_name(str(rec.get("title") or ""))

        starter_cards: list[ft.Control] = []
        for title, prompt_txt in starters:
            starter_cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        [
                            ft.Text(title, size=12, weight=ft.FontWeight.W_600),
                            ft.Text(prompt_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    width=210,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    ink=True,
                    on_click=lambda _, p=prompt_txt: self._fill_and_focus_prompt(p),
                )
            )

        return ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Icon(cap_icon, size=21, color=ft.Colors.PRIMARY),
                        ft.Text(clean_name, size=16, weight=ft.FontWeight.W_600),
                        status_pill(cap_label, tone=cap_tone),
                    ],
                    spacing=8,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    "点击下方常用示例快速开始，或直接在底部输入框提问",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Row(
                    controls=starter_cards,
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            ],
            spacing=12,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _fill_and_focus_prompt(self, prompt_txt: str) -> None:
        self.prompt_input.value = prompt_txt
        self._safe_update()

    def _build_message_bubble(self, msg: dict[str, Any]) -> ft.Control:
        role = msg.get("role", "user")
        if role == "user":
            items: list[ft.Control] = []
            imgs = [p for p in (msg.get("images") or []) if Path(p).is_file()]
            if imgs:
                items.append(
                    ft.Row(
                        [ft.Image(src=ip, width=88, height=88, fit=ft.BoxFit.COVER, border_radius=6) for ip in imgs],
                        spacing=6,
                        wrap=True,
                    )
                )
            docs = msg.get("docs") or []
            if docs:
                items.append(
                    ft.Row(
                        [status_pill(Path(dp).name, tone="neutral") for dp in docs],
                        spacing=4,
                        wrap=True,
                    )
                )
            if msg.get("init_image") and Path(msg["init_image"]).is_file():
                items.append(
                    ft.Row(
                        [
                            ft.Image(src=msg["init_image"], width=68, height=68, fit=ft.BoxFit.COVER, border_radius=6),
                            status_pill("参考图", tone="warn"),
                        ],
                        spacing=6,
                        tight=True,
                    )
                )
            if msg.get("content"):
                items.append(ft.Text(str(msg["content"]), size=13, selectable=True, color=ft.Colors.ON_PRIMARY_CONTAINER))

            return ft.Container(
                content=ft.Container(
                    content=ft.Column(items, spacing=6, tight=True),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER,
                    border_radius=ft.BorderRadius.only(top_left=12, top_right=4, bottom_left=12, bottom_right=12),
                    padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                ),
                alignment=ft.Alignment.CENTER_RIGHT,
                padding=ft.Padding.only(left=48),
            )

        # AI 回复气泡（清爽无内部性能指标噪音）
        body_items: list[ft.Control] = []
        clean_model = _friendly_model_name(str(msg.get("model") or "AI 助手"))
        header_row = ft.Row(
            controls=[
                ft.Icon(ft.Icons.AUTO_AWESOME, size=14, color=ft.Colors.PRIMARY),
                ft.Text(clean_model, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Container(expand=True),
                ft.Text(str(msg.get("metrics") or ""), size=10, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        body_items.append(header_row)

        web_sources = list(msg.get("sources") or [])
        if web_sources:
            src_links = [
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(f"[{i}] {s.get('title', '网页来源')}", size=11, color=ft.Colors.PRIMARY, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                            ft.Icon(ft.Icons.OPEN_IN_NEW_ROUNDED, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                    ),
                    padding=ft.Padding.symmetric(horizontal=6, vertical=3),
                    border_radius=5,
                    ink=True,
                    on_click=lambda _, u=s.get("url", ""): webbrowser.open(u) if u else None,
                )
                for i, s in enumerate(web_sources, start=1)
            ]
            sources_body = ft.Column(src_links, spacing=2, tight=True, visible=bool(msg.get("_sources_open", False)))

            def _toggle_sources(_e, box=sources_body, m=msg) -> None:
                box.visible = not box.visible
                m["_sources_open"] = box.visible
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        ft.Container(
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.LANGUAGE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text(f"已检索 {len(web_sources)} 个实时网页来源", size=11, color=ft.Colors.PRIMARY),
                                    ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_sources,
                        ),
                        sources_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        thinking_txt = str(msg.get("thinking") or "").strip()
        if thinking_txt:
            think_body = ft.Container(
                content=ft.Text(thinking_txt, size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True),
                border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
                padding=ft.Padding.only(left=10, top=4, bottom=4),
                visible=bool(msg.get("_think_open", False)),
            )

            def _toggle_think(_e, box=think_body, m=msg) -> None:
                box.visible = not box.visible
                m["_think_open"] = box.visible
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        ft.Container(
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.PSYCHOLOGY_OUTLINED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text("思考过程", size=11, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_think,
                        ),
                        think_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        ans_txt = str(msg.get("content") or "")
        if ans_txt:
            body_items.append(
                ft.Markdown(
                    ans_txt,
                    selectable=True,
                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                    code_theme=ft.MarkdownCodeTheme.ATOM_ONE_DARK if self._is_dark_mode() else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT,
                )
            )

        gen_img = str(msg.get("image_path") or "")
        if gen_img and Path(gen_img).is_file():
            body_items.append(
                ft.Column(
                    controls=[
                        ft.Container(
                            content=ft.Image(src=gen_img, height=290, fit=ft.BoxFit.CONTAIN, border_radius=8),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=8,
                            padding=6,
                        ),
                        ft.Row(
                            controls=[
                                ft.FilledTonalButton(
                                    "保存图片",
                                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                                    on_click=lambda _, p=gen_img: self._saved_page.run_task(self._save_generated_image_as, p),
                                ),
                                ft.OutlinedButton(
                                    "打开位置",
                                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                    on_click=lambda _, p=gen_img: reveal_in_file_manager(p),
                                ),
                                ft.OutlinedButton(
                                    "高清放大",
                                    icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                                    on_click=lambda _, p=gen_img: send_to_tool(self._saved_page, "image.enhance", files=[Path(p)]),
                                ),
                                ft.OutlinedButton(
                                    "一键抠图",
                                    icon=ft.Icons.CONTENT_CUT_ROUNDED,
                                    on_click=lambda _, p=gen_img: send_to_tool(self._saved_page, "image.background", files=[Path(p)]),
                                ),
                            ],
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                )
            )

        gen_vid = str(msg.get("video_path") or "")
        if gen_vid and Path(gen_vid).is_file():
            vid_p = Path(gen_vid)
            preview_img_src = ""
            if vid_p.suffix.lower() in (".webp", ".gif", ".png", ".jpg"):
                preview_img_src = str(vid_p)
            else:
                thumb_p = vid_p.with_suffix(".preview.png")
                if not thumb_p.is_file():
                    try:
                        import cv2

                        cap_v = cv2.VideoCapture(str(vid_p))
                        total_f = int(cap_v.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                        if total_f > 2:
                            cap_v.set(cv2.CAP_PROP_POS_FRAMES, total_f // 2)
                        ok_f, frame_bgr = cap_v.read()
                        cap_v.release()
                        if ok_f and frame_bgr is not None:
                            cv2.imwrite(str(thumb_p), frame_bgr)
                    except Exception:
                        pass
                if thumb_p.is_file():
                    preview_img_src = str(thumb_p)

            vid_controls: list[ft.Control] = []
            if preview_img_src:
                vid_controls.append(
                    ft.Container(
                        content=ft.Image(src=preview_img_src, height=185, fit=ft.BoxFit.CONTAIN, border_radius=8),
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=6,
                    )
                )
            vid_controls.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.MOVIE_CREATION_OUTLINED, size=22, color=ft.Colors.PRIMARY),
                                    ft.Column(
                                        [
                                            ft.Row([ft.Text(vid_p.name, size=13, weight=ft.FontWeight.W_600), status_pill("AI 视频", tone="warn")], spacing=6),
                                            ft.Text("视频已生成完毕，可点击播放预览、打开文件夹，或流转至插帧与超分增强", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ],
                                        spacing=2,
                                        expand=True,
                                    ),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(
                                controls=[
                                    ft.FilledTonalButton(
                                        "播放视频",
                                        icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                                        on_click=lambda _, p=gen_vid: LocalAiEngineService.play_local_media(p),
                                    ),
                                    ft.OutlinedButton(
                                        "打开位置",
                                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                        on_click=lambda _, p=gen_vid: reveal_in_file_manager(p),
                                    ),
                                    ft.OutlinedButton(
                                        "视频插帧",
                                        icon=ft.Icons.VIDEO_SETTINGS_OUTLINED,
                                        on_click=lambda _, p=gen_vid: send_to_tool(self._saved_page, "video.interpolation", files=[Path(p)]),
                                    ),
                                    ft.OutlinedButton(
                                        "视频增强",
                                        icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                                        on_click=lambda _, p=gen_vid: send_to_tool(self._saved_page, "video.enhance", files=[Path(p)]),
                                    ),
                                ],
                                spacing=8,
                                run_spacing=6,
                                wrap=True,
                            ),
                        ],
                        spacing=8,
                        tight=True,
                    ),
                )
            )
            body_items.append(ft.Column(controls=vid_controls, spacing=6, tight=True))

        gen_aud = str(msg.get("audio_path") or "")
        if gen_aud and Path(gen_aud).is_file():
            aud_kind = str(msg.get("audio_kind") or "语音合成")
            dur_s = msg.get("duration_s") or 0
            sr = msg.get("sample_rate") or 24000
            aud_meta = f"时长 {dur_s} 秒 · {int(sr) // 1000} kHz 无损 WAV" if dur_s else f"{Path(gen_aud).name}"
            body_items.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.MUSIC_NOTE_ROUNDED if aud_kind == "AI 音乐" else ft.Icons.GRAPHIC_EQ_ROUNDED,
                                size=22,
                                color=ft.Colors.PRIMARY,
                            ),
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(Path(gen_aud).name, size=13, weight=ft.FontWeight.W_600),
                                            status_pill(aud_kind, tone="ok" if "克隆" in aud_kind else "info"),
                                        ],
                                        spacing=6,
                                    ),
                                    ft.Text(aud_meta, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.FilledTonalButton(
                                "播放试听",
                                icon=ft.Icons.VOLUME_UP_ROUNDED,
                                on_click=lambda _, p=gen_aud: LocalAiEngineService.play_local_media(p),
                            ),
                            ft.OutlinedButton(
                                "打开位置",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                on_click=lambda _, p=gen_aud: reveal_in_file_manager(p),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        svg_code = str(msg.get("svg_code") or "")
        if svg_code:
            body_items.append(
                ft.Row(
                    controls=[
                        ft.FilledTonalButton(
                            "保存图标 (.svg)",
                            icon=ft.Icons.SAVE_ALT_ROUNDED,
                            on_click=lambda _, s=svg_code: self._saved_page.run_task(self._save_svg_as, s),
                        ),
                        ft.OutlinedButton(
                            "编辑与压缩",
                            icon=ft.Icons.POLYLINE_OUTLINED,
                            on_click=lambda _, s=svg_code: send_to_tool(self._saved_page, "others.svg_tool", text=s),
                        ),
                    ],
                    spacing=6,
                    wrap=True,
                )
            )

        if ans_txt:
            body_items.append(
                ft.Row(
                    controls=[
                        ft.IconButton(
                            icon=ft.Icons.CONTENT_COPY_ROUNDED,
                            icon_size=14,
                            width=26,
                            height=26,
                            padding=0,
                            tooltip="复制内容",
                            on_click=lambda _, t=ans_txt: self._saved_page.run_task(self._copy_text, t),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.TRANSLATE_ROUNDED,
                            icon_size=14,
                            width=26,
                            height=26,
                            padding=0,
                            tooltip="去翻译工具打开",
                            on_click=lambda _, t=ans_txt: send_to_tool(self._saved_page, "others.translate", text=t),
                        ),
                    ],
                    spacing=2,
                )
            )

        return SurfaceContainer(
            surface_role="card",
            content=ft.Column(body_items, spacing=6, tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=ft.BorderRadius.only(top_left=4, top_right=12, bottom_left=12, bottom_right=12),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        )

    async def _copy_text(self, text: str) -> None:
        try:
            await ft.Clipboard().set(text)
            self._toast("已复制到剪贴板")
        except Exception:
            pass

    async def _save_generated_image_as(self, src_path: str) -> None:
        src = Path(src_path)
        if not src.is_file():
            return
        dst = await save_file(
            self._saved_page,
            dialog_title="保存生成的图片",
            file_name=src.name,
            allowed_extensions=["png"],
        )
        if dst:
            shutil.copy2(src, dst)
            self._toast(f"已保存至 {dst}")

    async def _save_svg_as(self, svg_code: str) -> None:
        dst = await save_file(
            self._saved_page,
            dialog_title="保存矢量图标",
            file_name=f"icon_{int(time.time())}.svg",
            allowed_extensions=["svg"],
        )
        if dst:
            out = Path(dst if dst.lower().endswith(".svg") else f"{dst}.svg")
            out.write_text(svg_code, encoding="utf-8")
            self._toast(f"已保存至 {out}")

    # ── 发送消息 / 流式推理 / 本地绘画调度 ──

    def _on_stop_click(self, e=None) -> None:
        if self._gen_cancel_event is not None:
            self._gen_cancel_event.set()

    def _set_generating_ui(self, active: bool) -> None:
        self._is_generating = active
        self.send_btn.visible = not active
        self.stop_btn.visible = active
        self.model_dropdown.disabled = active

    def _on_send_click(self, e=None) -> None:
        if self._is_generating or self._is_loading_model:
            return
        rec = self._active_model_record()
        if not rec:
            self._toast("请先在「模型广场」下载一款模型")
            self._switch_to_mode("market")
            return

        text = (self.prompt_input.value or "").strip()
        cap = str(rec.get("capability") or "chat")
        if not text and not self._pending_images and not self._pending_docs:
            return

        user_msg: dict[str, Any] = {
            "role": "user",
            "content": text,
            "images": list(self._pending_images),
            "docs": list(self._pending_docs),
            "init_image": self._pending_init_image if cap in ("image_gen", "video_gen") else "",
        }
        if cap == "tts" and self._pending_speaker_audio:
            user_msg["speaker_audio"] = Path(self._pending_speaker_audio).name

        self.prompt_input.value = ""
        self._pending_images.clear()
        self._pending_docs.clear()
        init_img_for_run = self._pending_init_image
        speaker_for_run = self._pending_speaker_audio
        speaker_txt_for_run = (self.tts_ref_text_tf.value or "").strip()
        self._pending_init_image = ""
        self._render_attachments_bar()

        session = self._current_session()
        if not session["messages"]:
            raw_title = text or (Path(user_msg["images"][0]).name if user_msg["images"] else "新对话")
            session["title"] = raw_title[:18]
        session["updated_at"] = time.strftime("%H:%M")
        session["messages"].append(user_msg)
        self._refresh_session_list()
        self._render_current_conversation()

        cancel_ev = threading.Event()
        self._gen_cancel_event = cancel_ev
        self._set_generating_ui(True)

        clean_name = _friendly_model_name(str(rec.get("title") or ""))
        live_status_txt = ft.Text("正在准备模型…", size=11, color=ft.Colors.PRIMARY)
        live_think_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT, visible=False, selectable=True)
        live_ans_txt = ft.Text("", size=13, selectable=True)
        live_prog = ft.ProgressBar(value=None, height=4, border_radius=2)

        live_card = SurfaceContainer(
            surface_role="card",
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.AUTO_AWESOME, size=14, color=ft.Colors.PRIMARY),
                            ft.Text(clean_name, size=11, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            live_status_txt,
                        ],
                        spacing=6,
                    ),
                    live_prog,
                    live_think_txt,
                    live_ans_txt,
                ],
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=12,
        )
        self.welcome_box.visible = False
        self.messages_col.visible = True
        self.messages_col.controls.append(live_card)
        self._safe_update()

        if cap == "image_gen":
            w_str, h_str = (self.aspect_dropdown.value or "768x768").split("x", 1)
            steps_val = int(self.steps_dropdown.value or "8")
            threading.Thread(
                target=self._run_image_gen_worker,
                args=(rec, session, text, int(w_str), int(h_str), steps_val, init_img_for_run, cancel_ev, live_status_txt, live_prog),
                daemon=True,
                name="local-ai-imggen",
            ).start()
        elif cap == "video_gen":
            vw_str, vh_str = (self.video_aspect_dropdown.value or "832x480").split("x", 1)
            vframes = int(self.video_frames_dropdown.value or "17")
            threading.Thread(
                target=self._run_video_gen_worker,
                args=(rec, session, text, int(vw_str), int(vh_str), vframes, init_img_for_run, cancel_ev, live_status_txt, live_prog),
                daemon=True,
                name="local-ai-vidgen",
            ).start()
        elif cap in ("tts", "music_gen"):
            voice_val = (self.tts_voice_tf.value or "").strip()
            lang_val = str(self.tts_lang_dropdown.value or "")
            mtags_val = (self.music_tags_tf.value or "").strip()
            threading.Thread(
                target=self._run_audio_gen_worker,
                args=(rec, session, text, voice_val, lang_val, speaker_for_run, speaker_txt_for_run, mtags_val, cancel_ev, live_status_txt, live_prog),
                daemon=True,
                name="local-ai-audiogen",
            ).start()
        else:
            sys_prompt = ROLE_PRESETS.get(self._role_key, ROLE_PRESETS["general"])[1]
            if cap == "svg":
                sys_prompt = (
                    "You are an expert vector graphics designer. Output clean, self-contained, valid <svg>...</svg> "
                    "markup with explicit viewBox and harmonious colors."
                )
            history_wire = [{"role": "system", "content": sys_prompt}]
            for m in session["messages"][-12:]:
                if m.get("role") in ("user", "assistant"):
                    history_wire.append(m)

            threading.Thread(
                target=self._run_chat_stream_worker,
                args=(rec, session, history_wire, cancel_ev, live_status_txt, live_think_txt, live_ans_txt, live_prog),
                daemon=True,
                name="local-ai-chat",
            ).start()

    def _run_chat_stream_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        wire_messages: list[dict[str, Any]],
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_think_txt: ft.Text,
        live_ans_txt: ft.Text,
        live_prog: ft.ProgressBar,
    ) -> None:
        t_start = time.perf_counter()
        last_ui_push = 0.0
        web_sources: list[dict[str, str]] = []
        try:
            def _on_env_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            if self._enable_web_search and wire_messages and wire_messages[-1].get("role") == "user":
                user_query = str(wire_messages[-1].get("content") or "").strip()
                if user_query:
                    live_status_txt.value = "正在联网搜索实时网页…"
                    self._safe_update(self.messages_col)
                    web_sources = search_web_context(user_query, max_results=5)
                    if web_sources:
                        augmented_last = dict(wire_messages[-1])
                        augmented_last["content"] = format_web_search_prompt(user_query, web_sources)
                        wire_messages = [*wire_messages[:-1], augmented_last]

            self._ensure_engine_installed_blocking("llama_cpp", on_status=_on_env_prog, cancel_event=cancel_ev)

            loaded = self.engine_service.loaded_model
            if not (self.engine_service.is_llama_running and loaded and loaded.get("id") == rec.get("id")):
                live_prog.value = None
                live_status_txt.value = "正在启动模型，请稍候…"
                self._safe_update(self.messages_col)
                self.engine_service.load_model(rec)
                self._refresh_top_status()
                self._safe_update()

            live_prog.visible = False
            live_status_txt.value = "正在回复…"
            self._safe_update()

            def _on_chunk(pkt: dict[str, Any]) -> None:
                nonlocal last_ui_push
                now = time.monotonic()
                if now - last_ui_push < 0.06:
                    return
                last_ui_push = now
                th = pkt.get("thinking") or ""
                ans = pkt.get("answer") or ""
                if th:
                    live_think_txt.visible = True
                    live_think_txt.value = th[-500:] if len(th) > 500 else th
                if ans:
                    live_ans_txt.value = ans
                live_status_txt.value = "正在生成…"
                self._safe_update(self.messages_col)

            lp_cur = self.engine_service.get_launch_params(rec["id"])
            res = self.engine_service.stream_chat_completion(
                wire_messages,
                temperature=float(lp_cur.get("temperature", 0.7)),
                enable_thinking=self._enable_thinking,
                cancel_event=cancel_ev,
                on_chunk=_on_chunk,
            )

            elapsed_s = round(time.perf_counter() - t_start, 1)
            ans_final = res["answer"] or ("*(已停止生成)*" if cancel_ev.is_set() else "")
            assistant_msg = {
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "thinking": res["thinking"],
                "content": ans_final,
                "svg_code": res["svg_code"],
                "sources": web_sources,
                "metrics": f"用时 {elapsed_s} 秒",
            }
            session["messages"].append(assistant_msg)
            self.engine_service.save_sessions(self._sessions)
        except EngineUpgradeRequiredError:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "当前模型版本较新，正在为你打开组件更新页面，点击「更新」后即可正常使用。",
            })
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus="llama_cpp")
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已停止)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"生成未能完成：{exc}"})
        finally:
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()

    def _run_image_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        width: int,
        height: int,
        steps: int,
        init_img: str,
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
    ) -> None:
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("sd_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            live_prog.value = 0.08
            live_status_txt.value = "正在绘制画面…"
            self._safe_update(self.messages_col)

            def _on_draw_prog(ratio: float, _raw_msg: str) -> None:
                pct = int(max(5.0, min(98.0, ratio * 100.0)))
                live_prog.value = ratio
                live_status_txt.value = f"正在绘制画面（{pct}%）…"
                self._safe_update(self.messages_col)

            res = self.engine_service.generate_image(
                rec,
                prompt,
                width=width,
                height=height,
                steps=steps,
                seed=-1,
                init_image=Path(init_img) if init_img else None,
                cancel_event=cancel_ev,
                on_progress=_on_draw_prog,
            )
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "image_path": res["image_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消绘画)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"绘画未能完成：{exc}"})
        finally:
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()

    def _run_video_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        width: int,
        height: int,
        frames: int,
        init_img: str,
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
    ) -> None:
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("sd_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            live_prog.value = 0.08
            live_status_txt.value = "正在合成视频帧序列（运算量较大，请稍候）…"
            self._safe_update(self.messages_col)

            res = self.engine_service.generate_video(
                rec,
                prompt,
                width=width,
                height=height,
                video_frames=frames,
                init_image=Path(init_img) if init_img else None,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "video_path": res["video_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒 · {frames} 帧",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消视频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"视频生成未完成：{exc}"})
        finally:
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()

    def _run_audio_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        voice: str,
        lang: str,
        speaker_path: str,
        speaker_text: str,
        music_tags: str,
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
    ) -> None:
        cap = str(rec.get("capability") or "tts")
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("llama_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            res = self.engine_service.generate_audio(
                rec,
                prompt,
                voice=voice,
                lang=lang,
                speaker_file=Path(speaker_path) if speaker_path else None,
                speaker_text=speaker_text,
                music_tags=music_tags,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            kind_label = "AI 音乐" if cap == "music_gen" else ("声音克隆" if res["cloned"] else "语音合成")
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "audio_path": res["audio_path"],
                "audio_kind": kind_label,
                "duration_s": res["duration_s"],
                "sample_rate": res["sample_rate"],
                "metrics": f"用时 {res['elapsed_s']} 秒",
            })
            self.engine_service.save_sessions(self._sessions)
        except EngineUpgradeRequiredError:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "当前语音/音乐模型需要更新本地加速组件，正在为你打开更新窗口。",
            })
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus="llama_cpp")
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消音频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"音频生成未完成：{exc}"})
        finally:
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()

    # ── 模型广场交互逻辑（去术语化展示） ──

    def _on_market_cat_change(self, cat: str) -> None:
        self._market_category = cat
        self._refresh_market_feed(force=False)

    def _on_market_search_change(self, e=None) -> None:
        val = (self.market_search_tf.value or "").strip()
        self._clear_search_btn.visible = bool(val)
        self._safe_update(self.market_search_tf)
        if self._search_debounce_timer is not None:
            self._search_debounce_timer.cancel()
        self._search_debounce_timer = threading.Timer(0.45, lambda: self._refresh_market_feed(force=True))
        self._search_debounce_timer.daemon = True
        self._search_debounce_timer.start()

    def _on_clear_market_search(self, e=None) -> None:
        self.market_search_tf.value = ""
        self._clear_search_btn.visible = False
        self._refresh_market_feed(force=False)

    def _refresh_market_feed(self, *, force: bool = False) -> None:
        query = (self.market_search_tf.value or "").strip()
        cat = self._market_category
        if query:
            self._market_searching = True
            self.repo_list_col.controls = [
                ft.Row(
                    [ft.ProgressRing(width=18, height=18, stroke_width=2.5), ft.Text(f"正在联网搜索「{query}」相关模型…", size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
                    spacing=8,
                )
            ]
            self._safe_update()

        def _worker() -> None:
            rows = self.gguf_service.fetch_official_feed(category=cat, query=query, force_refresh=force)
            self._market_searching = False
            self._market_repos = rows
            if rows and (self._selected_repo is None or self._selected_repo["repo_id"] not in {r["repo_id"] for r in rows}):
                self._selected_repo = rows[0]
                self._inspected_repo_data = None
            self._render_market_repo_list()
            self._safe_update()
            if self._selected_repo and self._inspected_repo_data is None:
                self._inspect_repo_async(self._selected_repo)
            # 后台补全尚未缓存真实文件体积的仓库卡片，完成后自动刷新列表大小与可运行标签
            self.gguf_service.enrich_repos_with_sizes(
                rows,
                on_updated=lambda: (self._render_market_repo_list(), self._safe_update()),
            )

        threading.Thread(target=_worker, daemon=True, name="gguf-feed-sync").start()

    def _render_market_repo_list(self) -> None:
        cards: list[ft.Control] = []
        sel_id = (self._selected_repo or {}).get("repo_id", "")
        hw = self.gguf_service.hardware_info()
        for repo in self._market_repos:
            rid = repo["repo_id"]
            is_sel = rid == sel_id
            cap = str(repo.get("capability") or "chat")
            cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
            clean_title = _friendly_model_name(repo.get("title") or rid.split("/")[-1])

            rec_sz = int(repo.get("rec_bytes") or 0) or self.gguf_service.get_cached_repo_size(rid)
            fit_info = evaluate_model_fit_detail(rec_sz, hw)
            sz_text = (
                f"最小 {_fmt_size(rec_sz)}"
                if (rec_sz > 0 and fit_info["tone"] == "error")
                else (_fmt_size(rec_sz) if rec_sz > 0 else "点击查看大小")
            )

            cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                [
                                    ft.Text(clean_title, size=13, weight=ft.FontWeight.W_600, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    status_pill(cap_label, tone=cap_tone),
                                ],
                                spacing=6,
                            ),
                            ft.Text(
                                repo.get("summary") or "支持本地离线使用",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Row(
                                [
                                    ft.Text(sz_text, size=11, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT),
                                    status_pill(fit_info["label"], tone=fit_info["tone"]),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=5,
                        tight=True,
                    ),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1.5 if is_sel else 1, ft.Colors.PRIMARY if is_sel else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    ink=True,
                    on_click=lambda _, r=repo: self._on_select_market_repo(r),
                )
            )
        if not cards:
            cards.append(ft.Text("没有找到匹配的模型，试试换个关键词搜索", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        self.repo_list_col.controls = cards

    def _on_select_market_repo(self, repo: dict[str, Any]) -> None:
        self._selected_repo = repo
        self._inspected_repo_data = None
        self._render_market_repo_list()
        self._inspect_repo_async(repo)

    def _inspect_repo_async(self, repo: dict[str, Any]) -> None:
        rid = repo["repo_id"]
        self._inspecting_repo_id = rid
        self.variant_detail_col.visible = False
        self.variant_empty_box.visible = True
        self.variant_empty_box.content = ft.Column(
            [
                ft.ProgressRing(width=24, height=24, stroke_width=3),
                ft.Text("正在获取可下载版本…", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=10,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._safe_update()

        def _worker() -> None:
            try:
                info = self.gguf_service.inspect_repo_variants(rid, source=repo.get("source", "modelscope"))
                if self._inspecting_repo_id != rid:
                    return
                if repo.get("capability") in ("image_gen", "video_gen", "tts", "music_gen", "svg"):
                    info["capability"] = repo["capability"]
                self._inspected_repo_data = info
                self._render_variant_details()
            except Exception:
                if self._inspecting_repo_id != rid:
                    return
                self.variant_detail_col.visible = False
                self.variant_empty_box.visible = True
                self.variant_empty_box.content = ft.Column(
                    [
                        ft.Icon(ft.Icons.CLOUD_OFF_OUTLINED, size=30, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text("暂时无法连接模型源，请检查网络后重试", size=12, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
                        ft.FilledTonalButton("重新加载", icon=ft.Icons.REFRESH, on_click=lambda _: self._inspect_repo_async(repo)),
                    ],
                    spacing=8,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                )
            self._safe_update()

        threading.Thread(target=_worker, daemon=True, name="gguf-inspect").start()

    def _render_variant_details(self) -> None:
        data = self._inspected_repo_data
        if not data:
            return
        rid = data["repo_id"]
        src = data["source"]
        cap = data["capability"]
        cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        installed_ids = {m["id"] for m in self.gguf_service.list_installed_models()}
        hw = self.gguf_service.hardware_info()

        all_variants = list(data.get("variants") or [])[:4]
        if all_variants and self._selected_repo is not None and all_variants[0]["total_bytes"] > 0:
            self._selected_repo["rec_bytes"] = int(all_variants[0]["total_bytes"])
            self._render_market_repo_list()

        repo_meta = self._selected_repo or {}
        display_title = _friendly_model_name(repo_meta.get("title") or rid.split("/")[-1])
        display_desc = repo_meta.get("summary") or "下载完成后即可在本地离线使用，无需联网或付费。"

        items: list[ft.Control] = [
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text(display_title, size=16, weight=ft.FontWeight.W_600),
                            status_pill(cap_label, tone=cap_tone),
                            *(
                                [status_pill("支持发图识别", tone="ok")]
                                if data.get("mmproj") and cap == "chat"
                                else []
                            ),
                        ],
                        spacing=8,
                        wrap=True,
                    ),
                    ft.Text(display_desc, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=4,
            ),
            ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
        ]

        if data.get("all_exceed_hardware") and all_variants:
            min_need_gb = all_variants[0].get("runtime_gb") or round((all_variants[0]["total_bytes"] / (1024 ** 3)) * 1.18 + 0.35, 1)
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=18, color=ft.Colors.ERROR),
                            ft.Text(
                                f"本机内存不足提醒：该模型体积过大，最精简版本运行也需约 {min_need_gb} GB 内存（本机总内存 {hw['ram_gb']:.0f} GB），强行运行极易卡顿或失败。建议在左侧选择标有「本机流畅」的模型。",
                                size=12,
                                color=ft.Colors.ERROR,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.ERROR)),
                    border_radius=8,
                    padding=10,
                )
            )

        seen_titles: set[str] = set()

        for idx, v in enumerate(all_variants):
            quant = v["quant"]
            model_id = f"{rid}:{quant}"
            task = self.gguf_service.tasks.get(model_id)
            is_installed = model_id in installed_ids

            fit_detail = evaluate_model_fit_detail(int(v.get("total_bytes") or 0), hw)
            v_tone = str(v.get("fit_tone") or fit_detail["tone"])
            v_label = str(v.get("fit_label") or fit_detail["label"])
            v_reason = str(v.get("fit_reason") or fit_detail["reason"])

            ed_title, ed_desc = _friendly_edition_info(quant, recommended=bool(v.get("recommended")), index=idx)
            if ed_title in seen_titles and not v.get("recommended"):
                ed_title = f"{ed_title} ({_fmt_size(v['total_bytes'])})"
            seen_titles.add(ed_title)

            badges: list[ft.Control] = [status_pill(v_label, tone=v_tone)]
            if v.get("recommended"):
                badges.insert(0, status_pill("推荐下载", tone="ok"))

            if is_installed:
                action_ctrl: ft.Control = ft.FilledButton(
                    "开始使用",
                    icon=ft.Icons.CHAT_OUTLINED,
                    on_click=lambda _, mid=model_id: self._use_installed_model(mid),
                )
            elif task and task.state in ("queued", "downloading"):
                action_ctrl = ft.FilledTonalButton(
                    "暂停",
                    icon=ft.Icons.PAUSE_ROUNDED,
                    on_click=lambda _, mid=model_id: self.gguf_service.pause_download(mid),
                )
            elif task and task.state in ("paused", "error"):
                action_ctrl = ft.FilledButton(
                    "继续下载",
                    icon=ft.Icons.PLAY_ARROW_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            elif v_tone == "error":
                action_ctrl = ft.OutlinedButton(
                    "仍要下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            elif v.get("recommended"):
                action_ctrl = ft.FilledButton(
                    "一键下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            else:
                action_ctrl = ft.FilledTonalButton(
                    "下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )

            size_str = _fmt_size(v["total_bytes"]) or "大小获取中"
            sub_line = f"文件大小：{size_str}  ·  {ed_desc}"

            card_rows: list[ft.Control] = [
                ft.Row(
                    controls=[
                        ft.Column(
                            [
                                ft.Row([ft.Text(ed_title, size=14, weight=ft.FontWeight.W_600), *badges], spacing=6, wrap=True),
                                ft.Text(sub_line, size=12, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE),
                                ft.Text(
                                    f"硬件评估：{v_reason}",
                                    size=11,
                                    color=ft.Colors.ERROR if v_tone == "error" else ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=3,
                            expand=True,
                        ),
                        action_ctrl,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]

            if task and task.state in ("queued", "downloading", "paused", "error"):
                card_rows.append(
                    ft.ProgressBar(
                        value=max(0.01, task.progress),
                        height=5,
                        border_radius=3,
                        color=ft.Colors.ERROR if task.state == "error" else ft.Colors.PRIMARY,
                    )
                )
                pct = int(task.progress * 100)
                spd = f" · {task.speed_mbps} MB/s" if task.speed_mbps > 0 and task.state == "downloading" else ""
                friendly_msg = (
                    f"正在下载 {pct}%{spd}"
                    if task.state == "downloading"
                    else ("已暂停，点击「继续下载」可接着上次进度下载" if task.state == "paused" else "网络中断，点击「继续下载」即可断点续传")
                )
                card_rows.append(
                    ft.Text(
                        friendly_msg,
                        size=11,
                        color=ft.Colors.ERROR if task.state == "error" else ft.Colors.ON_SURFACE_VARIANT,
                    )
                )

            items.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(card_rows, spacing=6, tight=True),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1.5 if v.get("recommended") else 1, ft.Colors.PRIMARY if v.get("recommended") else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        self.variant_empty_box.visible = False
        self.variant_detail_col.controls = items
        self.variant_detail_col.visible = True

    def _start_download_variant(self, repo_id: str, variant: dict[str, Any], source: str, capability: str) -> None:
        repo_title = (self._selected_repo or {}).get("title") or repo_id.split("/")[-1]

        def _on_task_update(task: GgufDownloadTask) -> None:
            if task.state == "complete":
                # 用友好标题更新安装记录展示名
                self._refresh_installed_dropdown()
                self._selected_model_id = task.model_id
                self.model_dropdown.value = task.model_id
                self.config_service.set_config_value("local_ai_selected_model_id", task.model_id)
                self._sync_composer_for_capability()
                self._refresh_top_status()
                self._toast(f"「{_friendly_model_name(repo_title)}」下载完成，可以开始对话了")
            if self._active_mode == "market":
                self._render_variant_details()
            elif self._active_mode == "installed":
                self._render_installed_list()
            self._safe_update()

        self.gguf_service.start_variant_download(
            repo_id,
            variant,
            source=source,
            capability=capability,
            on_update=_on_task_update,
        )
        self._render_variant_details()
        self._safe_update()

    def _use_installed_model(self, model_id: str) -> None:
        self._selected_model_id = model_id
        self.config_service.set_config_value("local_ai_selected_model_id", model_id)
        self._refresh_installed_dropdown()
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._switch_to_mode("studio")

    # ── 我的模型列表与导入管理 ──

    def _render_installed_list(self) -> None:
        models = self.gguf_service.list_installed_models()
        total_bytes = sum(int(m.get("size_bytes") or 0) for m in models)
        size_note = f" · 共 {_fmt_size(total_bytes)}" if total_bytes > 0 else ""
        upd_pill = status_pill(f"已安装 {len(models)} 款模型{size_note}", tone="info" if models else "neutral")
        self.disk_usage_pill.bgcolor = upd_pill.bgcolor
        self.disk_usage_pill.content = upd_pill.content

        if not models:
            self.installed_list_col.visible = False
            self.installed_empty_box.visible = True
            return

        loaded_id = (self.engine_service.loaded_model or {}).get("id", "")
        hw = self.gguf_service.hardware_info()
        cards: list[ft.Control] = []
        for idx, m in enumerate(models):
            mid = m["id"]
            cap = str(m.get("capability") or "chat")
            cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
            is_running = mid == loaded_id
            clean_name = _friendly_model_name(str(m.get("title") or mid))
            ed_title, _ = _friendly_edition_info(str(m.get("quant") or ""), recommended=False, index=idx)
            sz_bytes = int(m.get("size_bytes") or 0)
            fit_info = evaluate_model_fit_detail(sz_bytes, hw)

            badges: list[ft.Control] = [
                status_pill(cap_label, tone=cap_tone),
                status_pill(fit_info["label"], tone=fit_info["tone"]),
            ]
            if is_running:
                badges.insert(0, status_pill("使用中", tone="ok"))
            if m.get("update_available"):
                badges.append(status_pill("有新版本", tone="warn"))

            sz_txt = _fmt_size(sz_bytes)
            sub_txt = f"文件大小：{sz_txt} · {ed_title} · {fit_info['reason']}" if sz_txt else ed_title

            row_actions: list[ft.Control] = [
                ft.FilledTonalButton(
                    "开始使用",
                    icon=ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                    on_click=lambda _, target=mid: self._use_installed_model(target),
                ),
            ]
            if cap in ("chat", "vision", "svg"):
                row_actions.append(
                    ft.OutlinedButton(
                        "启动参数",
                        tooltip="单独配置该模型的上下文长度、GPU 层数与附加启动参数",
                        on_click=lambda _, item_rec=m: self._open_model_params_dialog(item_rec),
                    )
                )
            if cap in ("chat", "vision"):
                row_actions.append(
                    ft.OutlinedButton(
                        "用于软件翻译",
                        tooltip="将该模型设为「文本翻译」与「视频配字幕」功能的默认本地 AI",
                        on_click=lambda _, target=mid: self._on_bind_global_ai_for_model(target),
                    )
                )
            row_actions.extend([
                ft.IconButton(
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    icon_size=16,
                    tooltip="打开文件所在位置",
                    on_click=lambda _, p=m["model_path"]: reveal_in_file_manager(p),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    tooltip="移除模型",
                    on_click=lambda _, target=mid: self._on_delete_model(target),
                ),
            ])

            cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Row(
                        controls=[
                            ft.Column(
                                controls=[
                                    ft.Row([ft.Text(clean_name, size=14, weight=ft.FontWeight.W_600), *badges], spacing=6, wrap=True),
                                    ft.Text(sub_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=3,
                                expand=True,
                            ),
                            *row_actions,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.PRIMARY if is_running else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        self.installed_empty_box.visible = False
        self.installed_list_col.controls = cards
        self.installed_list_col.visible = True

    def _on_delete_model(self, model_id: str) -> None:
        active_id = (self.engine_service.loaded_model or {}).get("id", "")
        try:
            self.gguf_service.delete_installed_model(model_id, active_model_id=active_id)
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._render_installed_list()
            self._toast("已移除该模型")
            self._safe_update()
        except Exception as exc:
            self._toast(str(exc), error=True)

    async def _on_import_local_gguf(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择本地模型文件",
            allowed_extensions=["gguf"],
            allow_multiple=True,
        )
        if not files:
            return
        added = 0
        last_id = ""
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or "mmproj" in Path(fp).name.lower():
                continue
            try:
                rec = self.gguf_service.import_local_gguf(Path(fp))
                last_id = rec["id"]
                added += 1
            except Exception as exc:
                self._toast(f"添加失败: {exc}", error=True)
        if added > 0:
            self._selected_model_id = last_id
            self.config_service.set_config_value("local_ai_selected_model_id", last_id)
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._render_installed_list()
            self._render_current_conversation()
            self._toast(f"已添加 {added} 款本地模型")
            self._safe_update()

    def _on_check_model_updates(self, e=None) -> None:
        self._toast("正在检查模型更新…")

        def _worker() -> None:
            cnt = self.gguf_service.check_installed_updates()
            self._render_installed_list()
            if cnt > 0:
                self._toast(f"发现 {cnt} 款模型有可用更新")
            else:
                self._toast("当前所有模型均为最新版本")
            self._safe_update()

        threading.Thread(target=_worker, daemon=True, name="gguf-upd-check").start()
