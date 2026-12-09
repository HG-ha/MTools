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
import xml.etree.ElementTree as ET
from typing import Any, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.extension_manager import show_extension_manager
from components.media_previewer import (
    close_media_preview,
    open_image_preview,
    open_media_preview,
    open_svg_preview,
    open_video_preview,
    wrap_preview_trigger,
)
from components.surface import SurfaceContainer
from components.workspace_ui import (
    workspace_switch,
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
    _is_ple_or_ngram_gguf,
    evaluate_model_fit_detail,
    inspect_gguf_file,
    is_image_to_svg_model,
    resolve_model_io_modalities,
    resolve_model_reference_policy,
)
from services.auto_start_service import AutoStartService
from services.local_ai_agent_harness import (
    ConfirmationTicket,
    LocalAgentHarness,
    build_cua_driver_mcp_preset,
    detect_cua_driver_binary,
)
from services.local_ai_api_server import LocalAiApiServer, build_model_api_spec
from services.local_ai_engine_service import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    LocalAiEngineService,
    _enrich_record_gguf_meta,
    format_ctx_label,
    format_max_tokens_label,
    parse_ctx_size_input,
    parse_max_tokens_input,
    format_web_search_prompt,
    probe_audio_duration_seconds,
    probe_media_dimensions,
    resolve_adaptive_media_dimensions,
    search_web_context,
)
from services.model_store import ACTIVE_DOWNLOAD_STATES
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.tool_handoff import send_to_tool


CAPABILITY_META: dict[str, tuple[str, str, object]] = {
    "chat": ("文本对话", "info", ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED),
    "vision": ("视觉多模态", "ok", ft.Icons.VISIBILITY_OUTLINED),
    "image_gen": ("图片生成", "warn", ft.Icons.PALETTE_OUTLINED),
    "video_gen": ("视频生成", "warn", ft.Icons.MOVIE_CREATION_OUTLINED),
    "tts": ("语音生成", "ok", ft.Icons.RECORD_VOICE_OVER_OUTLINED),
    "music_gen": ("音乐创作", "info", ft.Icons.MUSIC_NOTE_OUTLINED),
    "svg": ("矢量图标", "info", ft.Icons.POLYLINE_OUTLINED),
}


def _compact_ref_quota_label(pol: dict[str, Any]) -> str:
    """将模型参考策略浓缩为短小直观的胶囊标签（用于模型广场、下载栏与我的模型卡片）。"""
    mode = str(pol.get("mode") or "")
    mi = int(pol.get("max_images") or 0)
    mv = int(pol.get("max_videos") or 0)
    ma = int(pol.get("max_audios") or 0)
    if mode == "img2svg":
        return "参考: 固定1张图"
    if mode == "multi_ref_image":
        return f"参考: 1~{mi}张图"
    if mode in ("z_image_init", "single_init_image"):
        return "参考: 底图×1"
    if mode == "t2i_only":
        return "纯文生图"
    if mode == "t2v_only":
        return "纯文生视频"
    if mode == "first_last_frame":
        return "参考: 首帧+尾帧"
    if mode == "ref2va":
        return f"参考: 图×{mi}·视频×{mv}·音频×{ma}"
    if mode == "speech_to_video":
        return "参考: 人物图×1+驱动音频×1"
    if mode == "control_video":
        return "参考: 首帧×1+控制视频×1"
    if mode == "first_frame":
        return "参考: 首帧×1"
    if mode == "voice_clone":
        return "参考: 人声×1(3~15s)"
    if mode in ("vision_chat", "vision_video_chat", "omni_chat"):
        segs = [f"图≤{mi}"]
        if mv > 0:
            segs.append(f"视频≤{mv}")
        if ma > 0:
            segs.append(f"语音≤{ma}")
        return "参考: " + "·".join(segs)
    return ""


def _build_io_pills(item: dict[str, Any]) -> list[ft.Control]:
    """根据模型的真实输入输出模态与多模态参考上限生成直观胶囊标识。"""
    io = resolve_model_io_modalities(item)
    pol = resolve_model_reference_policy(item)
    in_mods = io["inputs"]
    out_mods = io["outputs"]
    in_tone = "ok" if len(in_mods) > 1 else "neutral"
    out_tone = "warn" if out_mods and out_mods[0] in ("图片", "视频", "音乐") else "info"
    pills: list[ft.Control] = [
        status_pill(f"输入: {' / '.join(in_mods)}", tone=in_tone),
        status_pill(f"输出: {' / '.join(out_mods)}", tone=out_tone),
    ]
    quota_lbl = _compact_ref_quota_label(pol)
    if quota_lbl:
        pills.append(status_pill(quota_lbl, tone="neutral"))
    return pills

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


def _inspect_svg_preview_meta(svg_code: str) -> str:
    """解析 SVG 尺寸、图形元素数量与字节大小，用于预览卡片元信息栏展示。"""
    parts: list[str] = []
    try:
        root = ET.fromstring(svg_code)
        vb = (root.attrib.get("viewBox") or "").strip().split()
        if len(vb) == 4:
            parts.append(f"{vb[2]}×{vb[3]}")
        else:
            w = (root.attrib.get("width") or "").strip()
            h = (root.attrib.get("height") or "").strip()
            if w and h:
                parts.append(f"{w}×{h}")
        shape_tags = {"path", "circle", "rect", "ellipse", "polygon", "polyline", "line", "text", "image"}
        elem_cnt = sum(
            1
            for el in root.iter()
            if (el.tag.rsplit("}", 1)[-1].lower() if "}" in el.tag else el.tag.lower()) in shape_tags
        )
        if elem_cnt > 0:
            parts.append(f"{elem_cnt} 个矢量元素")
    except Exception:
        pass
    raw_bytes = len(svg_code.encode("utf-8", errors="ignore"))
    if raw_bytes >= 1024:
        parts.append(f"{raw_bytes / 1024.0:.1f} KB")
    elif raw_bytes > 0:
        parts.append(f"{raw_bytes} B")
    return " · ".join(parts) if parts else "SVG 矢量图"


def _strip_svg_block_from_markdown(ans_txt: str, svg_code: str) -> str:
    """当消息已提取完整 SVG 预览卡片时，剔除正文中的大段原始 <svg> XML 代码，仅保留伴随文字说明。"""
    if not ans_txt or not svg_code:
        return ans_txt
    cleaned = re.sub(
        r"```(?:svg|xml|html)?\s*<svg\b[^>]*>.*?</svg>\s*```",
        "",
        ans_txt,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(
        r"<svg\b[^>]*>.*?</svg>",
        "",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned.strip()


def _friendly_model_name(raw: str) -> str:
    """去除文件名中的量化代号、GGUF 后缀与分卷括号，保留清爽可读的模型名称。"""
    s = str(raw or "").strip()
    if s.startswith("local:"):
        s = s[6:]
    s = re.sub(r"\s*\((?:I?Q\d[^)]*|BF16|FP16|F16|FP32|F32|GGUF)\)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"-\d{5}-of-\d{5}$", "", s, flags=re.IGNORECASE)
    s = _QUANT_CLEAN_RE.sub("", s).strip("-_ ")
    return s or str(raw or "本地模型")


def _friendly_edition_info(
    quant: str,
    *,
    recommended: bool,
    index: int,
    variant_bytes: int = 0,
    ref_bytes: int = 0,
) -> tuple[str, str]:
    """根据真实量化精度档位与同仓库体积关系生成前后自洽的版本标题与说明（绝不把更大体积版本描述为更省内存）。"""
    q = (quant or "").upper()
    is_larger_than_ref = bool(ref_bytes > 0 and variant_bytes > ref_bytes + 50_000_000)

    if any(k in q for k in ("Q4_K_M", "Q4_K_L", "Q4_K_XL")) or q == "Q4_K":
        return "标准均衡版", "效果与速度均衡，适合大多数电脑日常使用"
    if any(k in q for k in ("IQ1", "IQ2", "Q2", "PQ", "PTQ")):
        if is_larger_than_ref:
            return "超轻进阶版", "在超轻体积基础上提升量化精度，表现更稳"
        return "超轻省内存版", "极限压缩体积，尽可能降低内存门槛"
    if any(k in q for k in ("IQ3", "Q3")):
        if is_larger_than_ref:
            return "轻量精简版", "中等压缩精度，推理细节优于超轻版"
        return "轻量精简版", "压缩体积，占用内存比标准版更少"
    if any(k in q for k in ("IQ4", "Q4_K_S", "Q4_0", "Q4_1", "Q4")):
        if is_larger_than_ref:
            return "轻量均衡版", "均衡压缩精度，兼顾响应速度与回答质量"
        return "轻量均衡版", "占用内存适中，兼顾启动速度与日常效果"
    if any(k in q for k in ("Q5", "Q6")):
        return "高精增强版", "保留更多原版细节，复杂推理与创作表现更稳"
    if any(k in q for k in ("Q8", "F16", "FP16", "BF16", "F32", "FP32")):
        return "高精完整版", "接近原版最高精度，适合大内存电脑"
    if recommended:
        return "标准均衡版", "效果与速度均衡，适合大多数电脑日常使用"
    return f"标准版本 {index + 1}", "支持离线本地运行"


def _split_installed_resident_and_mmap_bytes(m: dict[str, Any]) -> tuple[int, int]:
    """区分已安装模型的常驻内存权重体积与按需磁盘映射 (PLE/Engram/N-gram) 词表体积，确保与模型广场口径完全一致。"""
    total_sz = int(m.get("size_bytes") or 0)
    if total_sz <= 0:
        return 0, 0
    mmap_sz = 0
    counted_paths: set[Path] = set()
    ple_p_str = str(m.get("ple_path") or "").strip()
    if ple_p_str:
        pp = Path(ple_p_str)
        if pp.is_file():
            rp = pp.resolve()
            counted_paths.add(rp)
            mmap_sz += pp.stat().st_size
    shards = list(m.get("shard_paths") or [])
    if len(shards) >= 2:
        for sp_str in shards[1:]:
            sp = Path(str(sp_str))
            if not sp.is_file():
                continue
            rp = sp.resolve()
            if rp in counted_paths:
                continue
            if _is_ple_or_ngram_gguf(sp.name) or _is_ple_or_ngram_gguf(rp.name) or inspect_gguf_file(sp).get("aux_role") == "ple":
                counted_paths.add(rp)
                mmap_sz += sp.stat().st_size
    if 0 < mmap_sz < total_sz:
        return total_sz - mmap_sz, mmap_sz
    return total_sz, 0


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
        self.agent_harness: LocalAgentHarness = LocalAgentHarness(self.engine_service, self.config_service)
        self._role_key: str = "general"

        self._sessions: list[dict[str, Any]] = self.engine_service.load_sessions()
        if not self._sessions:
            self._sessions = [self._make_new_session_dict()]
        self._current_session_id: str = self._sessions[0]["id"]

        self._pending_images: list[str] = []
        self._pending_audios: list[str] = []
        self._pending_docs: list[str] = []
        self._pending_ref_images: list[str] = []
        self._pending_end_image: str = ""
        self._pending_ref_videos: list[str] = []
        self._pending_ref_audios: list[str] = []
        self._pending_speaker_audio: str = ""
        self._pending_audio_durs: dict[str, float] = {}

        self._is_generating: bool = False
        self._is_loading_model: bool = False
        self._gen_cancel_event: Optional[threading.Event] = None
        self._active_live_state: Optional[dict[str, Any]] = None

        # 模型广场状态
        self._market_category: str = "all"
        self._market_repos: list[dict[str, Any]] = list(OFFICIAL_SEED_REPOS)
        self._selected_repo: Optional[dict[str, Any]] = OFFICIAL_SEED_REPOS[0] if OFFICIAL_SEED_REPOS else None
        self._inspected_repo_data: Optional[dict[str, Any]] = None
        self._inspecting_repo_id: str = ""
        self._market_synced_once: bool = False
        self._market_searching: bool = False
        self._market_probe_gen: int = 0
        self._scroll_probe_busy: bool = False
        self._last_scroll_probe_idx: int = -1
        self._search_debounce_timer: Optional[threading.Timer] = None
        self._last_dark_mode: Optional[bool] = None
        self._conv_render_sig: Any = None
        self._market_render_sig: Any = None
        self._installed_render_sig: Any = None
        self._last_task_ui_states: dict[str, str] = {}
        self._installed_dl_refs: dict[str, dict[str, Any]] = {}
        self._market_dl_refs: dict[str, dict[str, Any]] = {}

        self._build_ui()
        self.gguf_service.add_task_listener(self._on_global_download_task_update)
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
        self._conv_render_sig = None
        self._market_render_sig = None
        self._installed_render_sig = None
        self._last_task_ui_states.clear()
        self._installed_dl_refs.clear()
        self._market_dl_refs.clear()
        self.gguf_service.add_task_listener(self._on_global_download_task_update)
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
        if self._active_mode == "server":
            if hasattr(self, "os_boot_status_txt"):
                self.os_boot_status_txt.value = self._format_os_boot_status()
            if hasattr(self, "compute_policy_txt"):
                self.compute_policy_txt.value = self._format_compute_policy_summary()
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

        def _do_patch() -> None:
            try:
                if getattr(target, "page", None) is not None:
                    target.update()
                elif getattr(self, "page", None) is not None:
                    self.update()
            except Exception:
                pass

        try:
            sess = getattr(self._saved_page, "session", None)
            conn = getattr(sess, "connection", None) if sess is not None else None
            loop = getattr(conn, "loop", None) if conn is not None else None
            if loop is not None and loop.is_running():
                import asyncio

                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None
                if running_loop is loop:
                    _do_patch()
                else:
                    # 关键：从后台推理线程通过 call_soon_threadsafe 唤醒 Flet asyncio 事件循环，确保流式分块即时推送到界面
                    loop.call_soon_threadsafe(_do_patch)
                return
        except Exception:
            pass
        _do_patch()

    def _safe_update_many(self, controls: list[ft.Control]) -> None:
        """仅对指定的叶子控件（如进度文字、ProgressBar）执行局部增量刷新，绝不触发整页重绘以避免悬停按钮闪烁。"""
        if not controls:
            return
        unique_ctrls: list[ft.Control] = []
        seen_ids: set[int] = set()
        for c in controls:
            if c is not None and id(c) not in seen_ids:
                seen_ids.add(id(c))
                unique_ctrls.append(c)

        def _do_leaf_patch() -> None:
            for c in unique_ctrls:
                try:
                    if getattr(c, "page", None) is not None:
                        c.update()
                except Exception:
                    pass

        try:
            sess = getattr(self._saved_page, "session", None)
            conn = getattr(sess, "connection", None) if sess is not None else None
            loop = getattr(conn, "loop", None) if conn is not None else None
            if loop is not None and loop.is_running():
                import asyncio

                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None
                if running_loop is loop:
                    _do_leaf_patch()
                else:
                    loop.call_soon_threadsafe(_do_leaf_patch)
                return
        except Exception:
            pass
        _do_leaf_patch()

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
    def _make_new_session_dict(title: str = "新对话", model_id: str = "") -> dict[str, Any]:
        return {
            "id": uuid.uuid4().hex[:10],
            "title": title,
            "model_id": model_id,
            "updated_at": time.strftime("%H:%M"),
            "messages": [],
        }

    def _current_session(self) -> dict[str, Any]:
        for s in self._sessions:
            if s["id"] == self._current_session_id:
                return s
        s = self._make_new_session_dict(model_id=self._selected_model_id)
        self._sessions.insert(0, s)
        self._current_session_id = s["id"]
        return s

    def _sync_model_from_current_session(self) -> None:
        """切换历史对话时，自动恢复该对话绑定的模型及底部输入栏形态。"""
        sess = self._current_session()
        sess_mid = str(sess.get("model_id") or "").strip()
        installed_ids = {str(m["id"]) for m in self.gguf_service.list_installed_models()}
        if sess_mid and sess_mid in installed_ids:
            self._selected_model_id = sess_mid
            self.model_dropdown.value = sess_mid
        elif self._selected_model_id in installed_ids:
            sess["model_id"] = self._selected_model_id
            self.model_dropdown.value = self._selected_model_id
        self._sync_composer_for_capability()

    @property
    def _pending_init_image(self) -> str:
        return self._pending_ref_images[0] if self._pending_ref_images else ""

    @_pending_init_image.setter
    def _pending_init_image(self, val: str) -> None:
        s = str(val or "").strip()
        if not s:
            self._pending_ref_images.clear()
        else:
            self._pending_ref_images = [s]

    def _active_model_record(self) -> Optional[dict[str, Any]]:
        if not self._selected_model_id:
            return None
        return self.gguf_service.get_installed_model(self._selected_model_id)

    def _active_reference_policy(self, rec: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        target = rec if rec is not None else self._active_model_record()
        if target is None:
            return resolve_model_reference_policy({"capability": self._active_capability()})
        mid = str(target.get("id") or "")
        ctx_sz = int(self.engine_service.get_launch_params(mid).get("ctx_size") or 0) if mid else 0
        return resolve_model_reference_policy(target, ctx_size=ctx_sz)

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
            height=34,
            text_size=12,
            content_padding=ft.Padding.only(left=10, right=4, top=2, bottom=2),
            hint_text="选择模型",
            options=[],
            visible=False,
            on_select=self._on_model_select,
        )

        # 顶栏实时下载进度胶囊（跨标签页随时可见，点击直达「我的模型」管理下载）
        self._top_dl_icon = ft.Icon(ft.Icons.DOWNLOADING_ROUNDED, size=14, color=ft.Colors.ON_PRIMARY_CONTAINER)
        self._top_dl_txt = ft.Text("", size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_PRIMARY_CONTAINER, no_wrap=True)
        self.top_dl_pill_btn = SurfaceContainer(
            surface_role="card",
            height=30,
            visible=False,
            ink=True,
            border_radius=15,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            tooltip="点击前往「我的模型」查看进度、暂停或续传下载",
            on_click=lambda _: self._switch_to_mode("installed"),
            content=ft.Row(
                [self._top_dl_icon, self._top_dl_txt],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        # 仅当模型常驻内存时才显示「释放内存」按钮，平时完全隐藏不打扰用户
        self.load_btn = ft.OutlinedButton(
            "释放内存",
            icon=ft.Icons.POWER_SETTINGS_NEW_ROUNDED,
            height=32,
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

        top_bar = ft.Container(
            height=36,
            content=ft.Row(
                controls=[
                    self.mode_tabs,
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                self.top_dl_pill_btn,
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
            ),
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
            auto_scroll=True,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # 附件预览条
        self.attachments_row = ft.Row(spacing=6, run_spacing=4, wrap=True, visible=False)

        self._fixed_img_size_opts: tuple[tuple[str, str], ...] = (
            ("512x512", "512 × 512 (1:1 快速)"),
            ("768x768", "768 × 768 (1:1 标准)"),
            ("1024x1024", "1024 × 1024 (1:1 高清)"),
            ("1024x576", "1024 × 576 (16:9 横屏)"),
            ("1280x720", "1280 × 720 (16:9 720P)"),
            ("576x1024", "576 × 1024 (9:16 竖屏)"),
            ("720x1280", "720 × 1280 (9:16 竖版高清)"),
            ("896x672", "896 × 672 (4:3 横版)"),
            ("672x896", "672 × 896 (3:4 竖版)"),
            ("1344x768", "1344 × 768 (宽幅海报)"),
            ("custom", "自定义宽高 (px)…"),
        )
        self._fixed_vid_size_opts: tuple[tuple[str, str], ...] = (
            ("480x272", "480 × 272 (16:9 极速预览)"),
            ("640x368", "640 × 368 (16:9 轻量横屏)"),
            ("832x480", "832 × 480 (16:9 480P 标准)"),
            ("1280x720", "1280 × 720 (16:9 720P 高清)"),
            ("272x480", "272 × 480 (9:16 极速竖屏)"),
            ("480x832", "480 × 832 (9:16 480P 竖屏)"),
            ("720x1280", "720 × 1280 (9:16 720P 竖屏)"),
            ("512x512", "512 × 512 (1:1 方形)"),
            ("768x768", "768 × 768 (1:1 高清方形)"),
            ("custom", "自定义宽高 (px)…"),
        )
        self._fixed_vid_dur_opts: tuple[tuple[str, str], ...] = (
            ("0.5", "约 0.5 秒（极速试镜）"),
            ("1.0", "1 秒（推荐短片）"),
            ("2.0", "2 秒（标准动态）"),
            ("3.0", "3 秒（较长镜头）"),
            ("5.0", "5 秒（长镜头）"),
            ("custom", "自定义秒数…"),
        )
        self._saved_t2i_res: str = "768x768"
        self._saved_t2v_res: str = "480x272"
        self._saved_t2v_dur: str = "1.0"
        self._had_img_gen_ref: bool = False
        self._had_vid_visual_ref: bool = False
        self._had_vid_time_ref: bool = False

        # AI 绘画工具栏（无参考图时展示明确固定像素档位；挂载参考图后自动插入并切换至「跟随原图尺寸」）
        self.aspect_dropdown = workspace_dropdown(
            label="图像分辨率",
            width=216,
            value="768x768",
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts],
            on_select=self._on_img_resolution_change,
        )
        self.img_custom_w_tf = workspace_text_field(
            label="宽(px)",
            hint_text="1024",
            value="1024",
            width=84,
            visible=False,
        )
        self.img_custom_h_tf = workspace_text_field(
            label="高(px)",
            hint_text="1024",
            value="1024",
            width=84,
            visible=False,
        )
        self.steps_dropdown = workspace_dropdown(
            label="采样步数",
            width=156,
            value="8",
            options=[
                ft.dropdown.Option("4", "4 步 (Turbo 极速)"),
                ft.dropdown.Option("8", "8 步 (蒸馏快速)"),
                ft.dropdown.Option("20", "20 步 (标准采样)"),
                ft.dropdown.Option("28", "28 步 (精细采样)"),
                ft.dropdown.Option("40", "40 步 (高精慢绘)"),
                ft.dropdown.Option("custom", "自定义步数…"),
            ],
            on_select=self._on_img_steps_change,
        )
        self.img_custom_steps_tf = workspace_text_field(
            label="步数",
            hint_text="25",
            value="25",
            width=76,
            visible=False,
        )
        self.init_img_btn = ft.OutlinedButton(
            "参考图",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传参考图片生成新画面",
            on_click=self._on_pick_init_image,
        )
        self.img_strength_dropdown = workspace_dropdown(
            label="重绘幅度",
            width=158,
            value="0.72",
            visible=False,
            options=[
                ft.dropdown.Option("0.45", "0.45 (保留原构图)"),
                ft.dropdown.Option("0.65", "0.65 (均衡重绘)"),
                ft.dropdown.Option("0.72", "0.72 (推荐幅度)"),
                ft.dropdown.Option("0.85", "0.85 (大幅重构)"),
            ],
        )
        self.img_ref_hint_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.image_gen_bar = ft.Row(
            controls=[
                self.aspect_dropdown,
                self.img_custom_w_tf,
                self.img_custom_h_tf,
                self.steps_dropdown,
                self.img_custom_steps_tf,
                self.init_img_btn,
                self.img_strength_dropdown,
                self.img_ref_hint_txt,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 视频工具栏（无参考素材时展示明确像素与秒数；挂载参考图/视频后自动插入并切换至「跟随参考比例 / 时长」）
        self.video_aspect_dropdown = workspace_dropdown(
            label="视频分辨率",
            width=222,
            value="480x272",
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts],
            on_select=self._on_vid_resolution_change,
        )
        self.vid_custom_w_tf = workspace_text_field(
            label="宽(px)",
            hint_text="832",
            value="832",
            width=84,
            visible=False,
        )
        self.vid_custom_h_tf = workspace_text_field(
            label="高(px)",
            hint_text="480",
            value="480",
            width=84,
            visible=False,
        )
        self.video_frames_dropdown = workspace_dropdown(
            label="视频时长",
            width=184,
            value="1.0",
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts],
            on_select=self._on_video_duration_change,
        )
        self.video_custom_sec_tf = workspace_text_field(
            label="自定义(秒)",
            hint_text="如 1.5",
            value="2.5",
            width=88,
            visible=False,
        )
        self.video_steps_dropdown = workspace_dropdown(
            label="采样步数",
            width=142,
            value="15",
            options=[
                ft.dropdown.Option("10", "10 步 (快速)"),
                ft.dropdown.Option("15", "15 步 (推荐)"),
                ft.dropdown.Option("25", "25 步 (精细)"),
                ft.dropdown.Option("35", "35 步 (高精)"),
            ],
        )
        self.video_init_btn = ft.OutlinedButton(
            "首帧图片",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传首帧图片生成动态视频",
            on_click=self._on_pick_init_image,
        )
        self.video_end_btn = ft.OutlinedButton(
            "尾帧图片",
            icon=ft.Icons.FILTER_FRAMES_OUTLINED,
            tooltip="上传结尾画面图片（首尾帧过渡生成视频）",
            visible=False,
            on_click=self._on_pick_end_image,
        )
        self.video_ref_vid_btn = ft.OutlinedButton(
            "参考视频",
            icon=ft.Icons.VIDEO_LIBRARY_OUTLINED,
            tooltip="上传参考视频或动作控制视频（后台自动对齐帧率与安全时长）",
            visible=False,
            on_click=self._on_pick_ref_videos,
        )
        self.video_ref_aud_btn = ft.OutlinedButton(
            "参考音频",
            icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
            tooltip="上传参考音频或人物驱动语音（后台自动转标准 WAV）",
            visible=False,
            on_click=self._on_pick_ref_audios,
        )
        self.vid_ref_hint_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.video_gen_bar = ft.Row(
            controls=[
                self.video_aspect_dropdown,
                self.vid_custom_w_tf,
                self.vid_custom_h_tf,
                self.video_frames_dropdown,
                self.video_custom_sec_tf,
                self.video_steps_dropdown,
                self.video_init_btn,
                self.video_end_btn,
                self.video_ref_vid_btn,
                self.video_ref_aud_btn,
                self.vid_ref_hint_txt,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 语音合成与零样本声音克隆工具栏（支持显式/自定义采样率、格式、保调语速与克隆音色）
        self.tts_lang_dropdown = workspace_dropdown(
            label="语种",
            width=114,
            value="",
            options=[
                ft.dropdown.Option("", "自动识别"),
                ft.dropdown.Option("zh", "中文"),
                ft.dropdown.Option("en", "英文"),
                ft.dropdown.Option("yue", "粤语"),
                ft.dropdown.Option("ja", "日文"),
                ft.dropdown.Option("ko", "韩文"),
                ft.dropdown.Option("fr", "法语"),
                ft.dropdown.Option("de", "德语"),
            ],
        )
        self.tts_sr_dropdown = workspace_dropdown(
            label="采样率",
            width=176,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生采样率 (默认)"),
                ft.dropdown.Option("16000", "16000 Hz (16kHz 语音)"),
                ft.dropdown.Option("22050", "22050 Hz (22.05kHz)"),
                ft.dropdown.Option("24000", "24000 Hz (24kHz 人声)"),
                ft.dropdown.Option("44100", "44100 Hz (44.1kHz CD级)"),
                ft.dropdown.Option("48000", "48000 Hz (48kHz 影视级)"),
                ft.dropdown.Option("custom", "自定义采样率…"),
            ],
            on_select=self._on_tts_sr_change,
        )
        self.tts_custom_sr_tf = workspace_text_field(
            label="采样率(Hz)",
            value="32000",
            width=96,
            visible=False,
            tooltip="输入自定义采样率（8000 ~ 192000 Hz）",
        )
        self.tts_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=138,
            value="wav",
            options=[
                ft.dropdown.Option("wav", "WAV (无损 PCM)"),
                ft.dropdown.Option("mp3", "MP3 (320kbps)"),
                ft.dropdown.Option("flac", "FLAC (无损压缩)"),
                ft.dropdown.Option("m4a", "M4A (AAC 256k)"),
            ],
        )
        self.tts_speed_dropdown = workspace_dropdown(
            label="语速",
            width=132,
            value="1.0",
            options=[
                ft.dropdown.Option("0.75", "0.75x (慢速)"),
                ft.dropdown.Option("0.9", "0.9x (舒缓)"),
                ft.dropdown.Option("1.0", "1.0x (标准原速)"),
                ft.dropdown.Option("1.15", "1.15x (轻快)"),
                ft.dropdown.Option("1.25", "1.25x (快速)"),
                ft.dropdown.Option("1.5", "1.5x (倍速)"),
                ft.dropdown.Option("custom", "自定义倍速…"),
            ],
            on_select=self._on_tts_speed_change,
        )
        self.tts_custom_speed_tf = workspace_text_field(
            label="倍速",
            value="1.1",
            width=76,
            visible=False,
            tooltip="输入自定义语速倍率（0.5 ~ 2.0，自动保调不变声）",
        )
        self.tts_voice_tf = workspace_text_field(
            label="预置音色（选填）",
            hint_text="如 af_heart / default",
            width=155,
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
            width=240,
            visible=False,
        )
        self.tts_bar = ft.Row(
            controls=[
                self.tts_lang_dropdown,
                self.tts_sr_dropdown,
                self.tts_custom_sr_tf,
                self.tts_format_dropdown,
                self.tts_speed_dropdown,
                self.tts_custom_speed_tf,
                self.tts_voice_tf,
                self.pick_speaker_btn,
                self.tts_ref_text_tf,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 音乐词曲编配工具栏（支持显式/自定义时长、采样率、声道与导出格式）
        self.music_dur_dropdown = workspace_dropdown(
            label="音乐时长",
            width=172,
            value="15",
            options=[
                ft.dropdown.Option("6", "6 秒 (短小动机)"),
                ft.dropdown.Option("15", "15 秒 (推荐片段)"),
                ft.dropdown.Option("30", "30 秒 (标准乐段)"),
                ft.dropdown.Option("60", "60 秒 (完整主副歌)"),
                ft.dropdown.Option("90", "90 秒 (长曲编排)"),
                ft.dropdown.Option("custom", "自定义时长(秒)…"),
            ],
            on_select=self._on_music_dur_change,
        )
        self.music_custom_dur_tf = workspace_text_field(
            label="时长(秒)",
            value="20",
            width=84,
            visible=False,
            tooltip="输入目标音乐时长（3 ~ 180 秒）",
        )
        self.music_sr_dropdown = workspace_dropdown(
            label="采样率",
            width=178,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生采样率 (默认)"),
                ft.dropdown.Option("32000", "32000 Hz (32kHz)"),
                ft.dropdown.Option("44100", "44100 Hz (44.1kHz CD级)"),
                ft.dropdown.Option("48000", "48000 Hz (48kHz 母带级)"),
                ft.dropdown.Option("custom", "自定义采样率…"),
            ],
            on_select=self._on_music_sr_change,
        )
        self.music_custom_sr_tf = workspace_text_field(
            label="采样率(Hz)",
            value="48000",
            width=96,
            visible=False,
            tooltip="输入自定义采样率（8000 ~ 192000 Hz）",
        )
        self.music_channels_dropdown = workspace_dropdown(
            label="声道",
            width=136,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生声道 (默认)"),
                ft.dropdown.Option("2", "立体声 (2.0 ch)"),
                ft.dropdown.Option("1", "单声道 (1.0 ch)"),
            ],
        )
        self.music_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=138,
            value="wav",
            options=[
                ft.dropdown.Option("wav", "WAV (无损 PCM)"),
                ft.dropdown.Option("mp3", "MP3 (320kbps)"),
                ft.dropdown.Option("flac", "FLAC (无损压缩)"),
                ft.dropdown.Option("m4a", "M4A (AAC 256k)"),
            ],
        )
        self.music_spec_row = ft.Row(
            controls=[
                self.music_dur_dropdown,
                self.music_custom_dur_tf,
                self.music_sr_dropdown,
                self.music_custom_sr_tf,
                self.music_channels_dropdown,
                self.music_format_dropdown,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.music_tags_tf = workspace_text_field(
            label="曲风与乐器编配",
            hint_text="例如：Genre: acoustic pop, warm female vocal, guitar and piano, 96 BPM",
            value="Genre: acoustic pop, warm vocal, fingerstyle guitar and soft piano, 96 BPM",
        )
        self.music_bar = ft.Column(
            controls=[self.music_spec_row, self.music_tags_tf],
            spacing=6,
            tight=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # 图转矢量 SVG（如 Unlimited-SVG）专用工具栏
        self.svg_temp_dropdown = workspace_dropdown(
            label="重绘风格",
            width=240,
            value="0.0",
            options=[
                ft.dropdown.Option("0.0", "精准还原 (图标/线稿/图表 · T=0)"),
                ft.dropdown.Option("0.3", "均衡重绘 (扁平插画 · T=0.3)"),
                ft.dropdown.Option("0.6", "自然变化 (照片/复杂画面 · T=0.6)"),
            ],
        )
        self.svg_pick_img_btn = ft.OutlinedButton(
            "选择待矢量化图片",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传或更换需要重绘为 SVG 矢量图的图片（支持 PNG/JPG/WebP/BMP）",
            on_click=self._on_pick_images,
        )
        self.svg_img2svg_bar = ft.Row(
            controls=[
                self.svg_temp_dropdown,
                self.svg_pick_img_btn,
                ft.Text(
                    "单图直转 · 自动白底合成并对齐 2048×2048 画布",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 主输入框
        self.prompt_input = workspace_text_field(
            hint_text="输入问题，或直接拖入图片与文档…",
            text_size=13,
            hint_style=ft.TextStyle(
                size=12,
                color=ft.Colors.with_opacity(0.58, ft.Colors.ON_SURFACE_VARIANT),
            ),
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
        self.attach_audio_btn = ft.TextButton(
            "语音",
            icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
            on_click=self._on_pick_omni_audios,
            visible=False,
            tooltip="添加语音片段供全模态模型听取理解",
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

        init_max_tok = int(self.engine_service.get_launch_params(self._selected_model_id).get("max_tokens", 4096))
        self._max_tokens_label = ft.Text(
            f"输出 {format_max_tokens_label(init_max_tok)}",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.max_tokens_menu = ft.PopupMenuButton(
            tooltip="设置单次回复最大输出长度 (Output Tokens)",
            padding=0,
            content=SurfaceContainer(
                surface_role="card",
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.SHORT_TEXT_ROUNDED, size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                        self._max_tokens_label,
                        ft.Icon(ft.Icons.ARROW_DROP_DOWN_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=3,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=14,
                padding=ft.Padding.only(left=9, right=6, top=4, bottom=4),
            ),
            items=[
                ft.PopupMenuItem(content="1024 (1K · 简短快答)", on_click=lambda _: self._on_quick_select_max_tokens(1024)),
                ft.PopupMenuItem(content="2048 (2K · 常规回复)", on_click=lambda _: self._on_quick_select_max_tokens(2048)),
                ft.PopupMenuItem(content="4096 (4K · 推荐日常/思考)", on_click=lambda _: self._on_quick_select_max_tokens(4096)),
                ft.PopupMenuItem(content="8192 (8K · 长文/完整代码)", on_click=lambda _: self._on_quick_select_max_tokens(8192)),
                ft.PopupMenuItem(content="16384 (16K · 深度长推理)", on_click=lambda _: self._on_quick_select_max_tokens(16384)),
                ft.PopupMenuItem(content="32768 (32K · 超长输出)", on_click=lambda _: self._on_quick_select_max_tokens(32768)),
                ft.PopupMenuItem(content="自动不限（填满可用上下文余量）", on_click=lambda _: self._on_quick_select_max_tokens(0)),
                ft.PopupMenuItem(content="自定义精确 Token 数…", on_click=lambda _: self._open_custom_max_tokens_dialog()),
            ],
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
                    self.svg_img2svg_bar,
                    self.attachments_row,
                    self.prompt_input,
                    ft.Row(
                        controls=[
                            ft.Row(
                                controls=[
                                    self.think_chip,
                                    self.web_search_chip,
                                    self.max_tokens_menu,
                                    self.attach_img_btn,
                                    self.attach_audio_btn,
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
                ("chat", "文本对话", None),
                ("vision", "视觉多模态", None),
                ("image_gen", "图片生成", None),
                ("video_gen", "视频生成", None),
                ("tts", "语音生成", None),
                ("music_gen", "音乐创作", None),
                ("svg", "矢量图标", None),
            ],
            "all",
            self._on_market_cat_change,
        )

        self._clear_search_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED,
            icon_size=13,
            width=20,
            height=20,
            padding=0,
            visible=False,
            tooltip="清空搜索词",
            on_click=self._on_clear_market_search,
        )
        self.market_search_tf = ft.TextField(
            hint_text="搜索模型或用途（如 千问 / DeepSeek / 识图）…",
            hint_style=ft.TextStyle(
                size=12,
                color=ft.Colors.with_opacity(0.58, ft.Colors.ON_SURFACE_VARIANT),
            ),
            text_size=12,
            expand=True,
            dense=True,
            border=ft.NoInputBorder(),
            filled=False,
            content_padding=ft.Padding.symmetric(horizontal=2, vertical=8),
            on_change=self._on_market_search_change,
            on_submit=lambda e: self._refresh_market_feed(force=True),
            on_focus=lambda e: self._set_market_search_focus(True),
            on_blur=lambda e: self._set_market_search_focus(False),
        )
        self.market_search_box = SurfaceContainer(
            surface_role="input",
            width=262,
            height=34,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SEARCH_ROUNDED, size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.market_search_tf,
                    self._clear_search_btn,
                ],
                spacing=5,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        filter_bar = ft.Row(
            controls=[
                self.market_cat_tabs,
                self.market_search_box,
                ft.FilledTonalButton(
                    "搜索",
                    height=34,
                    icon=ft.Icons.SEARCH_ROUNDED,
                    on_click=lambda e: self._refresh_market_feed(force=True),
                ),
                ft.OutlinedButton(
                    "刷新",
                    height=34,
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
                        f"本机硬件检测：{hw['device_summary']}（扣除系统占用后安全可用约 {hw['hybrid_budget_gb']} GB） · 建议选择常驻权重 {hw['recommend_max_file_gb']} GB 以内、标有「本机流畅」的模型",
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
            on_scroll=self._on_repo_list_scroll,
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
        self.api_lan_switch = workspace_switch(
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
                        "同时兼容 OpenAI (/v1/chat/completions, /v1/images/generations, /v1/videos/generations, /v1/audio/speech, /v1/audio/music) "
                        "与 Ollama (/api/tags, /api/show, /api/chat) 双协议，支持全部自定义参数透传与按模型实时参数自省（/docs 与 /v1/models/{id}）。",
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
                    self.api_endpoint_txt,
                    ft.Row(
                        controls=[
                            ft.FilledTonalButton(
                                "API 文档与模型参数",
                                icon=ft.Icons.MENU_BOOK_ROUNDED,
                                tooltip="在应用内查看任意已安装模型的开放接口、支持的全部自定义参数、默认值与代码示例",
                                on_click=lambda _: self._open_api_docs_dialog(),
                            ),
                            ft.OutlinedButton(
                                "浏览器打开 /docs",
                                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                tooltip="在浏览器打开离线交互式 API 文档页面（若服务未启动会自动开启）",
                                on_click=self._on_open_browser_api_docs,
                            ),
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
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
        )

        # 卡片 2：服务自启与内存驻留策略（系统开机自启统一收口至全局「设置 -> 通用」）
        self.auto_api_switch = workspace_switch(
            label="打开软件时自动启动本地 API 服务",
            value=bool(srv_cfg.get("auto_start_server", False)),
            on_change=self._on_save_startup_policy,
        )
        self.os_boot_status_txt = ft.Text(
            self._format_os_boot_status(),
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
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
                            ft.Text("服务自启与内存驻留策略", size=15, weight=ft.FontWeight.W_600),
                        ],
                        spacing=8,
                    ),
                    ft.Row(
                        controls=[
                            self.auto_api_switch,
                            self.os_boot_status_txt,
                            ft.TextButton(
                                "前往通用设置",
                                icon=ft.Icons.SETTINGS_OUTLINED,
                                on_click=self._on_open_general_settings,
                                tooltip="前往「设置 -> 通用 -> 界面与启动」统一管理 MTools 开机自启动",
                            ),
                        ],
                        spacing=14,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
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
        _ctx_presets = ("0", "4096", "8192", "16384", "32768", "65536", "131072", "262144", "524288", "1048576")
        saved_ctx_int = int(lp.get("ctx_size", 8192))
        saved_ctx_str = str(max(0, saved_ctx_int))
        ctx_is_custom = saved_ctx_str not in _ctx_presets
        self.param_ctx_dropdown = workspace_dropdown(
            label="默认上下文长度 (Context)",
            width=195,
            value="custom" if ctx_is_custom else saved_ctx_str,
            options=[
                ft.dropdown.Option("0", "自动按模型原生上限"),
                ft.dropdown.Option("4096", "4K (省内存)"),
                ft.dropdown.Option("8192", "8K (推荐日常)"),
                ft.dropdown.Option("16384", "16K"),
                ft.dropdown.Option("32768", "32K"),
                ft.dropdown.Option("65536", "64K"),
                ft.dropdown.Option("131072", "128K (长文档)"),
                ft.dropdown.Option("262144", "256K (超长上下文)"),
                ft.dropdown.Option("524288", "512K"),
                ft.dropdown.Option("1048576", "1M (百万上下文)"),
                ft.dropdown.Option("custom", "自定义任意长度…"),
            ],
            on_select=lambda _: self._on_ctx_preset_change(),
        )
        self.param_ctx_custom_tf = workspace_text_field(
            label="自定义上下文",
            hint_text="如 96k / 200000",
            value=saved_ctx_str if ctx_is_custom else "131072",
            width=145,
            visible=ctx_is_custom,
        )
        _max_tok_presets = ("0", "1024", "2048", "4096", "8192", "16384", "32768")
        saved_mtok_int = int(lp.get("max_tokens", 4096))
        saved_mtok_str = "0" if saved_mtok_int <= 0 else str(saved_mtok_int)
        mtok_is_custom = saved_mtok_str not in _max_tok_presets
        self.param_max_tokens_dropdown = workspace_dropdown(
            label="默认最大输出 (Output Tokens)",
            width=205,
            value="custom" if mtok_is_custom else saved_mtok_str,
            options=[
                ft.dropdown.Option("1024", "1K (1024 · 简短)"),
                ft.dropdown.Option("2048", "2K (2048 · 常规)"),
                ft.dropdown.Option("4096", "4K (4096 · 推荐日常/思考)"),
                ft.dropdown.Option("8192", "8K (8192 · 长文/代码)"),
                ft.dropdown.Option("16384", "16K (16384 · 深度推理)"),
                ft.dropdown.Option("32768", "32K (32768 · 超长输出)"),
                ft.dropdown.Option("0", "自动不限 (填满上下文余量)"),
                ft.dropdown.Option("custom", "自定义输出 Token 数…"),
            ],
            on_select=lambda _: self._on_max_tokens_preset_change(),
        )
        self.param_max_tokens_custom_tf = workspace_text_field(
            label="自定义最大输出",
            hint_text="如 6000 / 12k",
            value=saved_mtok_str if mtok_is_custom else "6144",
            width=135,
            visible=mtok_is_custom,
        )
        ngl_init = int(lp.get("n_gpu_layers", -1))
        raw_dev_mode = str(lp.get("device_mode") or "").lower()
        if raw_dev_mode in ("auto", "gpu", "cpu", "custom"):
            ngl_preset = raw_dev_mode
        else:
            ngl_preset = "cpu" if ngl_init == 0 else ("custom" if ngl_init > 0 else "auto")

        self.param_ngl_dropdown = workspace_dropdown(
            label="计算设备（对话 / 生图 / 视频 / 语音通用）",
            width=235,
            value=ngl_preset,
            options=[
                ft.dropdown.Option("auto", "跟随软件全局设置 (默认)"),
                ft.dropdown.Option("gpu", "强制显卡 GPU 加速"),
                ft.dropdown.Option("cpu", "强制纯 CPU 运行"),
                ft.dropdown.Option("custom", "自定义显卡加载层数"),
            ],
            on_select=lambda _: self._on_ngl_preset_change(),
        )
        self.param_ngl_custom_tf = workspace_text_field(
            label="自定义层数",
            value=str(max(1, ngl_init)) if ngl_preset == "custom" else "24",
            width=105,
            visible=ngl_preset == "custom",
        )
        bk_options = self.ext_store.backend_options("llama_cpp")
        cur_bk = self.ext_store.get_backend_preference("llama_cpp")
        self.param_backend_dropdown = workspace_dropdown(
            label="推理引擎硬件后端",
            width=215,
            value=cur_bk if any(k == cur_bk for k, _ in bk_options) else (bk_options[0][0] if bk_options else "auto"),
            options=[ft.dropdown.Option(val, lbl) for val, lbl in bk_options],
            disabled=len(bk_options) <= 1,
            on_select=self._on_engine_backend_change,
        )
        self.open_ext_mgr_btn = ft.OutlinedButton(
            "管理加速组件",
            icon=ft.Icons.EXTENSION_OUTLINED,
            tooltip="查看、切换或更新 llama.cpp 与 stable-diffusion.cpp 硬件加速组件",
            on_click=lambda _: show_extension_manager(self._saved_page, self.config_service) if self._saved_page else None,
        )
        self.compute_policy_txt = ft.Text(
            self._format_compute_policy_summary(),
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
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
        self.param_fa_switch = workspace_switch(
            label="开启 Flash Attention 加速",
            value=bool(lp.get("flash_attn", True)),
        )
        self.param_extra_tf = workspace_text_field(
            label="附加自定义启动参数（高阶可选，直接透传给 llama-server）",
            hint_text="例如：--rope-scale 2 --no-mmap",
            value=str(lp.get("extra_args", "")),
        )
        self.param_hf_mirror_tf = workspace_text_field(
            label="HuggingFace 国内加速镜像地址（魔搭无同名模型时自动启用）",
            hint_text="默认 https://hf-mirror.com",
            value=str(self.config_service.get_config_value("local_ai_hf_mirror", "") or self.gguf_service.get_hf_mirror_url()),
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
                    self.compute_policy_txt,
                    ft.Row(
                        controls=[
                            self.param_ngl_dropdown,
                            self.param_ngl_custom_tf,
                            self.param_backend_dropdown,
                            self.open_ext_mgr_btn,
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.param_ctx_dropdown,
                            self.param_ctx_custom_tf,
                            self.param_max_tokens_dropdown,
                            self.param_max_tokens_custom_tf,
                            self.param_kv_dropdown,
                            self.param_parallel_dropdown,
                            self.param_threads_tf,
                            self.param_temp_tf,
                            self.param_fa_switch,
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.param_extra_tf,
                    self.param_hf_mirror_tf,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        # 卡片 1.5：Agent 工具编排与外部 MCP 接入
        cur_rounds = str(self.agent_harness.get_max_rounds())
        if cur_rounds not in ("6", "10", "15", "25"):
            cur_rounds = "10"
        self.agent_max_rounds_dropdown = workspace_dropdown(
            label="单轮最大工具步数",
            width=170,
            value=cur_rounds,
            options=[
                ft.dropdown.Option("6", "6 步 (轻量快速)"),
                ft.dropdown.Option("10", "10 步 (推荐日常)"),
                ft.dropdown.Option("15", "15 步 (复杂多步)"),
                ft.dropdown.Option("25", "25 步 (深度编排)"),
            ],
            on_select=self._on_change_agent_max_rounds,
        )
        self.ext_mcp_list_col = ft.Column(
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._render_external_mcp_list()

        agent_mcp_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CONSTRUCTION_ROUNDED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("Agent 工具编排与外部 MCP 接入", size=15, weight=ft.FontWeight.W_600),
                        ],
                        spacing=8,
                    ),
                    ft.Text(
                        "文本对话与视觉多模态模型已默认内置 Agent 能力，可按需自动调用 MTools 80+ 项桌面工具、会话文件沙箱与气泡内审批脚本；亦可在此接入 Cua Driver 等外部 MCP 服务。",
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Row(
                        controls=[
                            self.agent_max_rounds_dropdown,
                            ft.FilledTonalButton(
                                "一键接入 Cua Driver (后台桌面控制)",
                                icon=ft.Icons.DESKTOP_MAC_OUTLINED,
                                on_click=self._on_add_cua_driver_mcp,
                            ),
                            ft.OutlinedButton(
                                "添加外部 MCP 服务",
                                icon=ft.Icons.ADD_ROUNDED,
                                on_click=self._on_open_add_ext_mcp_dialog,
                            ),
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.ext_mcp_list_col,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        return ft.Container(
            content=workspace_panel(
                ft.Column(
                    controls=[api_card, agent_mcp_card, autostart_card, params_card],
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
        if mode == self._active_mode and getattr(self, f"{mode}_pane", None) is not None and getattr(self, f"{mode}_pane").visible:
            return
        self._active_mode = mode
        self.studio_pane.visible = mode == "studio"
        self.market_pane.visible = mode == "market"
        self.installed_pane.visible = mode == "installed"
        self.server_pane.visible = mode == "server"
        self.toggle_sidebar_btn.visible = mode == "studio"
        self.model_dropdown.visible = bool(self.model_dropdown.options) and (mode == "studio")
        self._refresh_top_status()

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
            if hasattr(self, "compute_policy_txt"):
                self.compute_policy_txt.value = self._format_compute_policy_summary()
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

        lan_note = f"   |   局域网：{self.api_server.lan_base_url}" if srv_cfg.get("allow_lan") else ""
        self.api_endpoint_txt.value = (
            f"OpenAI 接口：{self.api_server.base_url}   |   Ollama 接口：{self.api_server.base_url[:-3]}   |   离线文档：{self.api_server.docs_url}{lan_note}"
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
        if hasattr(self, "os_boot_status_txt"):
            self.os_boot_status_txt.value = self._format_os_boot_status()
        self._render_external_mcp_list()

    def _on_change_agent_max_rounds(self, e=None) -> None:
        try:
            val = int(self.agent_max_rounds_dropdown.value or "10")
            saved = self.agent_harness.set_max_rounds(val)
            self._toast(f"已更新 Agent 单轮最大工具步数为 {saved} 步")
        except Exception:
            pass

    def _render_external_mcp_list(self) -> None:
        if not hasattr(self, "ext_mcp_list_col"):
            return
        servers = self.agent_harness.external_mcp.list_servers()
        if not servers:
            self.ext_mcp_list_col.controls = [
                ft.Text(
                    "当前未配置外部 MCP 服务（MTools 内置 80+ 项工具已默认就绪；点击上方按钮可一键接入 Cua Driver 或自定义 MCP）。",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            ]
            return

        rows: list[ft.Control] = []
        for srv in servers:
            sid = srv["id"]
            trans = str(srv.get("transport") or "stdio")
            endpoint_desc = (
                f"{srv.get('command', '')} {' '.join(srv.get('args') or [])}".strip()
                if trans == "stdio"
                else str(srv.get("url") or "")
            )
            rows.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    content=ft.Row(
                        controls=[
                            workspace_switch(
                                value=bool(srv.get("enabled", True)),
                                on_change=lambda ev, s_id=sid: self._on_toggle_ext_mcp_enabled(s_id, bool(ev.control.value)),
                            ),
                            ft.Column(
                                controls=[
                                    ft.Row(
                                        [
                                            ft.Text(str(srv.get("name") or sid), size=12, weight=ft.FontWeight.W_600),
                                            status_pill(trans.upper(), tone="info"),
                                        ],
                                        spacing=6,
                                        tight=True,
                                    ),
                                    ft.Text(
                                        endpoint_desc or sid,
                                        size=11,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                                spacing=2,
                                tight=True,
                                expand=True,
                            ),
                            ft.Checkbox(
                                label="免确认动作",
                                value=bool(srv.get("auto_approve_actions", False)),
                                tooltip="勾选后调用此 MCP 的点击/修改类工具不再逐次弹窗确认（只读工具默认始终免确认）",
                                on_change=lambda ev, s_id=sid: self._on_toggle_ext_mcp_auto_approve(s_id, bool(ev.control.value)),
                            ),
                            ft.TextButton(
                                "测试连接",
                                icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                                on_click=lambda _, s_obj=dict(srv): self._on_test_ext_mcp(s_obj),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                icon_size=16,
                                tooltip="移除此外部 MCP 服务",
                                on_click=lambda _, s_id=sid: self._on_remove_ext_mcp(s_id),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        self.ext_mcp_list_col.controls = rows

    def _on_toggle_ext_mcp_enabled(self, server_id: str, enabled: bool) -> None:
        servers = self.agent_harness.external_mcp.list_servers()
        for s in servers:
            if s["id"] == server_id:
                s["enabled"] = enabled
        self.agent_harness.external_mcp.save_servers(servers)
        self._render_external_mcp_list()
        self._safe_update()

    def _on_toggle_ext_mcp_auto_approve(self, server_id: str, auto_ok: bool) -> None:
        servers = self.agent_harness.external_mcp.list_servers()
        for s in servers:
            if s["id"] == server_id:
                s["auto_approve_actions"] = auto_ok
        self.agent_harness.external_mcp.save_servers(servers)

    def _on_remove_ext_mcp(self, server_id: str) -> None:
        self.agent_harness.external_mcp.remove_server(server_id)
        self._render_external_mcp_list()
        self._toast(f"已移除外部 MCP 服务：{server_id}")
        self._safe_update()

    def _on_add_cua_driver_mcp(self, e=None) -> None:
        bin_p = detect_cua_driver_binary()
        preset = build_cua_driver_mcp_preset()
        preset["enabled"] = True
        self.agent_harness.external_mcp.upsert_server(preset)
        self._render_external_mcp_list()
        if bin_p:
            self._toast(f"已接入 Cua Driver 后台桌面自动化 ({bin_p})")
        else:
            self._toast("已添加 Cua Driver 配置模板（未检测到 ~/.local/bin/cua-driver，请确认已安装）")
        self._safe_update()

    def _on_test_ext_mcp(self, srv: dict[str, Any]) -> None:
        self._toast(f"正在连接 {srv.get('name') or srv['id']} 获取工具清单…")

        def _probe() -> None:
            try:
                tools = self.agent_harness.external_mcp.list_tools(srv, force_refresh=True)
                self._toast(f"连接成功：{srv.get('name') or srv['id']} 共提供 {len(tools)} 个 MCP 工具")
            except Exception as exc:
                self._toast(f"MCP 连接失败：{exc}", error=True)

        threading.Thread(target=_probe, daemon=True, name="ext-mcp-probe").start()

    def _on_open_add_ext_mcp_dialog(self, e=None) -> None:
        if not self._saved_page:
            return
        import json as _json
        import shlex as _shlex

        name_tf = workspace_text_field(label="服务名称 / ID", hint_text="例如：filesystem 或 github")
        trans_dd = workspace_dropdown(
            label="传输协议",
            width=200,
            value="stdio",
            options=[
                ft.dropdown.Option("stdio", "本地命令行 (stdio)"),
                ft.dropdown.Option("streamable_http", "HTTP Streamable (/mcp)"),
                ft.dropdown.Option("sse", "HTTP SSE (/sse)"),
            ],
        )
        cmd_or_url_tf = workspace_text_field(
            label="启动命令 (stdio) 或服务 URL (HTTP)",
            hint_text="例如：npx  或  http://127.0.0.1:8080/mcp",
        )
        args_tf = workspace_text_field(
            label="命令参数（空格分隔，仅 stdio 使用）",
            hint_text="例如：-y @modelcontextprotocol/server-filesystem /Users/me/Docs",
        )
        raw_json_tf = ft.TextField(
            label="或直接粘贴 mcpServers JSON 配置（优先解析此项）",
            hint_text='{"mcpServers": {"my-tool": {"command": "uvx", "args": ["mcp-server-git"]}}}',
            multiline=True,
            min_lines=3,
            max_lines=5,
            text_size=12,
        )

        def _do_add(_ev) -> None:
            raw_j = (raw_json_tf.value or "").strip()
            if raw_j:
                try:
                    parsed = _json.loads(raw_j)
                    mp = parsed.get("mcpServers") if isinstance(parsed, dict) and isinstance(parsed.get("mcpServers"), dict) else parsed
                    if not isinstance(mp, dict):
                        raise ValueError("JSON 顶层需为对象")
                    added = 0
                    if "command" in mp or "url" in mp:
                        mp = {(name_tf.value or "custom-mcp").strip() or "custom-mcp": mp}
                    for k, cfg in mp.items():
                        if not isinstance(cfg, dict):
                            continue
                        url_s = str(cfg.get("url") or "").strip()
                        t_mode = str(cfg.get("transport") or ("sse" if url_s.endswith("/sse") else ("streamable_http" if url_s else "stdio")))
                        self.agent_harness.external_mcp.upsert_server({
                            "id": str(k),
                            "name": str(cfg.get("name") or k),
                            "enabled": True,
                            "transport": t_mode,
                            "command": str(cfg.get("command") or ""),
                            "args": list(cfg.get("args") or []),
                            "env": dict(cfg.get("env") or {}),
                            "url": url_s,
                            "headers": dict(cfg.get("headers") or {}),
                        })
                        added += 1
                    self._saved_page.pop_dialog()
                    self._render_external_mcp_list()
                    self._toast(f"已导入 {added} 个外部 MCP 服务")
                    self._safe_update()
                    return
                except Exception as exc:
                    self._toast(f"JSON 解析失败：{exc}", error=True)
                    return

            nm = (name_tf.value or "").strip()
            target = (cmd_or_url_tf.value or "").strip()
            t_mode = str(trans_dd.value or "stdio")
            if not nm or not target:
                self._toast("请填写服务名称及启动命令/URL，或直接粘贴 JSON", error=True)
                return
            arg_list = _shlex.split(args_tf.value or "") if t_mode == "stdio" and (args_tf.value or "").strip() else []
            self.agent_harness.external_mcp.upsert_server({
                "id": nm,
                "name": nm,
                "enabled": True,
                "transport": t_mode,
                "command": target if t_mode == "stdio" else "",
                "args": arg_list,
                "url": "" if t_mode == "stdio" else target,
            })
            self._saved_page.pop_dialog()
            self._render_external_mcp_list()
            self._toast(f"已添加外部 MCP 服务：{nm}")
            self._safe_update()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("添加外部 MCP 服务", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=480,
                content=ft.Column(
                    controls=[name_tf, trans_dd, cmd_or_url_tf, args_tf, raw_json_tf],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._saved_page.pop_dialog()),
                ft.FilledButton("保存接入", on_click=_do_add),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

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
        key = (self.api_key_tf.value or "").strip()
        models = self.gguf_service.list_installed_models()
        chosen = next((m for m in models if m.get("id") == self._selected_model_id), models[0] if models else None)
        if chosen is not None:
            spec = build_model_api_spec(
                chosen,
                base_url=base,
                api_key=key,
                launch_params=self.engine_service.get_launch_params(str(chosen.get("id") or "")),
            )
            snippet = spec["examples"]["curl"]
        else:
            auth_line = f'  -H "Authorization: Bearer {key}" \\\n' if key else ""
            snippet = (
                f'curl {base}/chat/completions \\\n'
                f'  -H "Content-Type: application/json" \\\n'
                f'{auth_line}'
                f'  -d \'{{"model": "local-model", "messages": [{{"role": "user", "content": "你好"}}], "stream": false}}\''
            )
        if self._saved_page:
            self._saved_page.run_task(self._copy_text, snippet)

    def _on_open_browser_api_docs(self, e=None) -> None:
        try:
            if not self.api_server.is_running:
                port_val = max(1024, min(65535, int((self.api_port_tf.value or "11435").strip())))
                lan_val = bool(self.api_lan_switch.value)
                key_val = (self.api_key_tf.value or "").strip()
                self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
                self.api_server.start(port=port_val, allow_lan=lan_val)
                self._refresh_server_pane_ui()
                self._safe_update()
            webbrowser.open(self.api_server.docs_url)
        except Exception as exc:
            self._toast(f"打开文档页面失败：{exc}", error=True)

    def _open_api_docs_dialog(self, model_id: str = "") -> None:
        """应用内交互式 API 文档与按模型参数自省速查弹窗。"""
        if not self._saved_page:
            return
        models = self.gguf_service.list_installed_models()
        if not models:
            self._toast("请先在「模型广场」安装至少一款模型后查看专属 API 参数")
            return

        init_id = model_id or self._selected_model_id or str(models[0]["id"])
        if not any(m["id"] == init_id for m in models):
            init_id = str(models[0]["id"])

        state: dict[str, Any] = {"model_id": init_id, "tab": "params", "spec": {}}

        model_dd = workspace_dropdown(
            label="选择要查看 API 参数的已安装模型",
            width=360,
            value=init_id,
            options=[
                ft.dropdown.Option(
                    str(m["id"]),
                    f"{_friendly_model_name(str(m.get('title') or m['id']))} ({CAPABILITY_META.get(str(m.get('capability') or 'chat'), CAPABILITY_META['chat'])[0]})",
                )
                for m in models
            ],
        )

        traits_row = ft.Row(spacing=6, run_spacing=6, wrap=True)
        notes_col = ft.Column(spacing=3, tight=True)
        body_host = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        tab_btns: dict[str, ft.Control] = {}

        def _render_spec() -> None:
            rec = next((m for m in models if m["id"] == state["model_id"]), models[0])
            key_val = (self.api_key_tf.value or "").strip() if hasattr(self, "api_key_tf") else str(self.api_server.get_config().get("api_key") or "")
            spec = build_model_api_spec(
                rec,
                base_url=self.api_server.base_url,
                api_key=key_val,
                launch_params=self.engine_service.get_launch_params(str(rec["id"])),
            )
            state["spec"] = spec

            traits_row.controls = [
                status_pill(f"{t['label']}: {t['value']}", tone="info" if idx == 0 else "neutral")
                for idx, t in enumerate(spec.get("traits") or [])
            ]
            notes_col.controls = [
                ft.Text(f"• {n}", size=11, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
                for n in (spec.get("notes") or [])
            ]
            notes_col.visible = bool(spec.get("notes"))

            cur_tab = state["tab"]
            for k, btn in tab_btns.items():
                is_sel = k == cur_tab
                btn.style = ft.ButtonStyle(
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    color=ft.Colors.ON_PRIMARY_CONTAINER if is_sel else ft.Colors.ON_SURFACE_VARIANT,
                )

            if cur_tab == "params":
                rows: list[ft.Control] = []
                for p in spec.get("supported_parameters") or []:
                    req_pill = status_pill("必填" if p.get("required") else "选填", tone="warn" if p.get("required") else "neutral")
                    rows.append(
                        ft.Container(
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=8,
                            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                            content=ft.Column(
                                controls=[
                                    ft.Row(
                                        controls=[
                                            ft.Text(str(p["name"]), size=13, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
                                            status_pill(str(p["type"]), tone="neutral"),
                                            req_pill,
                                            ft.Text(f"默认/推荐: {p['default']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                            ft.Text(f"范围: {p['range']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ],
                                        spacing=8,
                                        run_spacing=4,
                                        wrap=True,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(str(p["description"]), size=12, color=ft.Colors.ON_SURFACE, selectable=True),
                                ],
                                spacing=4,
                                tight=True,
                            ),
                        )
                    )
                body_host.controls = rows
            else:
                code_map = {
                    "curl": ("cURL 终端请求示例（已预填当前模型与服务地址）", spec["examples"]["curl"]),
                    "python": ("Python 调用示例（已预填当前模型与推荐参数）", spec["examples"]["python"]),
                    "inspect": (
                        "通过 HTTP 接口实时自省该模型支持的全部参数（JSON Schema）",
                        f"# 1. OpenAI 扩展模型详情与参数表：\n{spec['examples']['inspect_curl']}\n\n"
                        f"# 2. Ollama 兼容模型参数自省：\ncurl {self.api_server.base_url[:-3]}/api/show \\\n"
                        f'  -H "Content-Type: application/json" \\\n'
                        f"  -d '{{\"model\": \"{spec['model_id']}\"}}'",
                    ),
                }
                caption, code_txt = code_map.get(cur_tab, code_map["curl"])
                body_host.controls = [
                    ft.Row(
                        controls=[
                            ft.Text(caption, size=12, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            ft.FilledTonalButton(
                                "复制代码",
                                icon=ft.Icons.CONTENT_COPY_ROUNDED,
                                on_click=lambda _, txt=code_txt: self._saved_page.run_task(self._copy_text, txt),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=12,
                        content=ft.Text(code_txt, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    ),
                ]

        def _switch_tab(tab_key: str) -> None:
            state["tab"] = tab_key
            _render_spec()
            self._safe_update(dlg)

        def _on_pick_model(_e=None) -> None:
            state["model_id"] = str(model_dd.value or init_id)
            _render_spec()
            self._safe_update(dlg)

        model_dd.on_select = _on_pick_model

        for t_key, t_lbl, t_ico in (
            ("params", "支持参数列表", ft.Icons.TUNE_ROUNDED),
            ("curl", "cURL 示例", ft.Icons.TERMINAL_ROUNDED),
            ("python", "Python 示例", ft.Icons.CODE_ROUNDED),
            ("inspect", "参数自省接口", ft.Icons.DATA_OBJECT_ROUNDED),
        ):
            tab_btns[t_key] = ft.TextButton(
                t_lbl,
                icon=t_ico,
                on_click=lambda _, k=t_key: _switch_tab(k),
            )

        _render_spec()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.MENU_BOOK_ROUNDED, size=20, color=ft.Colors.PRIMARY),
                    ft.Text("开放 API 接口文档与模型专属参数速查", size=16, weight=ft.FontWeight.W_600),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Container(
                width=780,
                height=520,
                content=ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                model_dd,
                                ft.OutlinedButton(
                                    "浏览器打开完整 /docs",
                                    icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                    on_click=self._on_open_browser_api_docs,
                                ),
                            ],
                            spacing=10,
                            run_spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        traits_row,
                        notes_col,
                        ft.Row(controls=list(tab_btns.values()), spacing=6, run_spacing=4, wrap=True),
                        ft.Divider(height=1),
                        body_host,
                    ],
                    spacing=8,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
            actions=[
                ft.TextButton("关闭", on_click=lambda _: self._saved_page.pop_dialog()),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

    @staticmethod
    def _format_os_boot_status() -> str:
        svc = AutoStartService()
        if not svc.supported():
            return "软件开机自启：当前系统不支持"
        try:
            on = bool(svc.is_enabled())
        except Exception:
            on = False
        return f"跟随全局「设置 -> 通用 -> 开机自启动」（当前：{'已开启' if on else '未开启'}）"

    def _on_open_general_settings(self, e=None) -> None:
        mv = getattr(self._saved_page, "_main_view", None) if self._saved_page else None
        if mv is not None and hasattr(mv, "_safe_go"):
            mv._safe_go("/settings")

    def _on_save_startup_policy(self, e=None) -> None:
        self.api_server.save_config(
            {
                "auto_start_server": bool(self.auto_api_switch.value),
                "auto_load_model_id": str(self.auto_model_dropdown.value or ""),
            }
        )
        self._toast("已保存自启动策略")

    def _format_compute_policy_summary(self) -> str:
        comp = self.engine_service.resolve_compute_policy()
        mode_map = {
            "auto": (
                "智能显存+内存动态调度（按空闲显存自动分配 GPU 层数，溢出层自动回退系统内存）"
                if comp["global_gpu_acceleration"]
                else "跟随全局「设置 -> GPU加速」（当前全局已关闭，走纯 CPU）"
            ),
            "gpu": "强制显卡全量加载（忽略全局开关，尝试将全部层载入显存）",
            "cpu": "强制纯 CPU 推理（零显存占用）",
            "custom": f"GPU + CPU 混合推理（显卡固定加载 {comp['effective_ngl']} 层）",
        }
        mode_desc = mode_map.get(str(comp["device_mode"]), "")
        dev_Note = f" · 显卡 #{comp['gpu_device_id']}" if comp["use_gpu"] and int(comp["gpu_device_id"]) > 0 else ""
        return f"当前生效：{mode_desc}{dev_Note}  |  引擎后端：{str(comp['llama_backend']).upper()}"

    def _on_engine_backend_change(self, e=None) -> None:
        new_bk = str(self.param_backend_dropdown.value or "auto")
        for k in ("llama_cpp", "sd_cpp"):
            self.ext_store.set_backend_preference(k, new_bk)
        self.compute_policy_txt.value = self._format_compute_policy_summary()
        self._safe_update()
        self._toast(f"已将推理后端偏好切换为 {new_bk.upper()}；如已安装旧后端，可点击「管理加速组件」重装对应版本")

    def _on_ctx_preset_change(self) -> None:
        self.param_ctx_custom_tf.visible = self.param_ctx_dropdown.value == "custom"
        self._safe_update()

    def _on_max_tokens_preset_change(self) -> None:
        self.param_max_tokens_custom_tf.visible = self.param_max_tokens_dropdown.value == "custom"
        self._safe_update()

    def _on_ngl_preset_change(self) -> None:
        self.param_ngl_custom_tf.visible = self.param_ngl_dropdown.value == "custom"
        self._safe_update()

    def _on_save_launch_params(self, e=None) -> None:
        try:
            ctx_sel = str(self.param_ctx_dropdown.value or "8192")
            if ctx_sel == "custom":
                ctx_val = parse_ctx_size_input(self.param_ctx_custom_tf.value, default=131072)
            else:
                ctx_val = parse_ctx_size_input(ctx_sel, default=8192)
            mtok_sel = str(self.param_max_tokens_dropdown.value or "4096")
            if mtok_sel == "custom":
                mtok_val = parse_max_tokens_input(self.param_max_tokens_custom_tf.value, default=4096)
            else:
                mtok_val = parse_max_tokens_input(mtok_sel, default=4096)
            dev_sel = str(self.param_ngl_dropdown.value or "auto")
            if dev_sel == "custom":
                ngl_val = max(1, int((self.param_ngl_custom_tf.value or "24").strip()))
                dev_mode = "custom"
            elif dev_sel == "cpu":
                ngl_val = 0
                dev_mode = "cpu"
            elif dev_sel == "gpu":
                ngl_val = -1
                dev_mode = "gpu"
            else:
                ngl_val = -1
                dev_mode = "auto"
            threads_val = max(0, int((self.param_threads_tf.value or "0").strip()))
            temp_val = max(0.0, min(2.0, float((self.param_temp_tf.value or "0.7").strip())))
            self.engine_service.save_global_launch_params(
                {
                    "ctx_size": ctx_val,
                    "max_tokens": mtok_val,
                    "device_mode": dev_mode,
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
            self._refresh_max_tokens_chip_label()
            hf_mirror_val = (self.param_hf_mirror_tf.value or "").strip() or "https://hf-mirror.com"
            if not hf_mirror_val.startswith(("http://", "https://")):
                hf_mirror_val = f"https://{hf_mirror_val}"
            self.config_service.set_config_value("local_ai_hf_mirror", hf_mirror_val.rstrip("/"))
            self.compute_policy_txt.value = self._format_compute_policy_summary()
            self._safe_update()
            self._toast("模型计算设备与启动参数已保存（下次加载或切换模型时自动生效）")
        except Exception as exc:
            self._toast(f"参数格式有误：{exc}", error=True)

    def _open_model_params_dialog(self, model_record: dict[str, Any]) -> None:
        if not self._saved_page:
            return
        mid = model_record["id"]
        ov = self.engine_service.get_model_override(mid)
        clean_title = _friendly_model_name(str(model_record.get("title") or mid))

        cur_cap = str(model_record.get("capability") or "chat")
        cap_dd = workspace_dropdown(
            label="模型主模态（默认结合 GGUF 二进制头与附属编码器自动识别）",
            width=260,
            value=cur_cap,
            options=[
                ft.dropdown.Option("chat", "文本对话 (文字输入 -> 文字输出)"),
                ft.dropdown.Option("vision", "视觉多模态 (文字/图片/视频输入 -> 文字输出)"),
                ft.dropdown.Option("image_gen", "图片生成 (文字/图片输入 -> 图片输出)"),
                ft.dropdown.Option("video_gen", "视频生成 (文字/图片输入 -> 视频输出)"),
                ft.dropdown.Option("tts", "语音生成 (文字/语音输入 -> 语音输出)"),
                ft.dropdown.Option("music_gen", "音乐创作 (文字输入 -> 音乐输出)"),
                ft.dropdown.Option("svg", "矢量图 (图转 SVG / 文生 SVG)"),
            ],
        )
        meta = _enrich_record_gguf_meta(model_record)
        native_ctx = int(meta.get("context_length") or 0)
        dyn_ctx_opts: list[ft.dropdown.Option] = [ft.dropdown.Option("", "跟随全局默认")]
        dyn_ctx_keys: set[str] = {""}
        std_tiers = [2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576]
        if native_ctx > 0:
            for t in std_tiers:
                if t < native_ctx:
                    dyn_ctx_opts.append(ft.dropdown.Option(str(t), format_ctx_label(t)))
                    dyn_ctx_keys.add(str(t))
            dyn_ctx_opts.append(
                ft.dropdown.Option(str(native_ctx), f"模型原生上限 ({format_ctx_label(native_ctx)})")
            )
            dyn_ctx_keys.add(str(native_ctx))
        else:
            dyn_ctx_opts.append(ft.dropdown.Option("0", "自动读取模型原生上限"))
            dyn_ctx_keys.add("0")
            for t in std_tiers[1:]:
                dyn_ctx_opts.append(ft.dropdown.Option(str(t), format_ctx_label(t)))
                dyn_ctx_keys.add(str(t))
        dyn_ctx_opts.append(ft.dropdown.Option("custom", "自定义任意长度…"))

        ov_ctx_raw = str(ov.get("ctx_size", "")) if "ctx_size" in ov else ""
        ov_is_custom = bool(ov_ctx_raw) and (ov_ctx_raw not in dyn_ctx_keys)
        custom_ctx_tf = workspace_text_field(
            label="自定义上下文 (支持填 96k / 262144 等)",
            hint_text=f"如 {native_ctx or 131072}",
            value=ov_ctx_raw if ov_is_custom else str(native_ctx or 131072),
            width=225,
            visible=ov_is_custom,
        )

        def _on_dlg_ctx_change(_e=None) -> None:
            custom_ctx_tf.visible = ctx_dd.value == "custom"
            if self._saved_page:
                self._saved_page.update()

        ctx_dd = workspace_dropdown(
            label="专属上下文长度",
            width=215,
            value="custom" if ov_is_custom else ov_ctx_raw,
            options=dyn_ctx_opts,
            on_select=_on_dlg_ctx_change,
        )
        kv_dd = workspace_dropdown(
            label="专属 KV 缓存精度",
            width=205,
            value=str(ov.get("kv_cache_type", "")),
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("f16", "标准 F16"),
                ft.dropdown.Option("q8_0", "省内存 Q8_0"),
                ft.dropdown.Option("q4_0", "极致省内存 Q4_0"),
            ],
        )
        _dlg_mtok_keys = {"", "0", "1024", "2048", "4096", "8192", "16384", "32768"}
        ov_mtok_raw = ("0" if int(ov["max_tokens"]) <= 0 else str(int(ov["max_tokens"]))) if "max_tokens" in ov else ""
        ov_mtok_custom = bool(ov_mtok_raw) and (ov_mtok_raw not in _dlg_mtok_keys)
        custom_mtok_tf = workspace_text_field(
            label="自定义最大输出 (如 6000 / 12k)",
            hint_text="如 6144",
            value=ov_mtok_raw if ov_mtok_custom else "6144",
            width=210,
            visible=ov_mtok_custom,
        )

        def _on_dlg_mtok_change(_e=None) -> None:
            custom_mtok_tf.visible = mtok_dd.value == "custom"
            if self._saved_page:
                self._saved_page.update()

        mtok_dd = workspace_dropdown(
            label="专属最大输出 (Output Tokens)",
            width=225,
            value="custom" if ov_mtok_custom else ov_mtok_raw,
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("1024", "1K (1024)"),
                ft.dropdown.Option("2048", "2K (2048)"),
                ft.dropdown.Option("4096", "4K (4096 · 推荐)"),
                ft.dropdown.Option("8192", "8K (8192)"),
                ft.dropdown.Option("16384", "16K (16384)"),
                ft.dropdown.Option("32768", "32K (32768)"),
                ft.dropdown.Option("0", "自动不限 (填满上下文)"),
                ft.dropdown.Option("custom", "自定义输出长度…"),
            ],
            on_select=_on_dlg_mtok_change,
        )
        ctx_hint_txt = ft.Text(
            (
                f"检测到该模型原生训练最大上下文为 {format_ctx_label(native_ctx)}（{native_ctx:,} tokens）。"
                "如需扩展超出原生上限，可在下方附加参数中配合 --rope-scale 使用。"
            )
            if native_ctx > 0
            else "支持直接填写数字（如 131072）或 k/m 简写（如 128k、1m）。",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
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
            try:
                new_cap = str(cap_dd.value or cur_cap)
                if new_cap != cur_cap:
                    self.gguf_service.update_installed_model_capability(mid, new_cap)
                    if self._selected_model_id == mid:
                        self._sync_composer_for_capability()
                new_ov: dict[str, Any] = {}
                if ctx_dd.value == "custom":
                    new_ov["ctx_size"] = parse_ctx_size_input(custom_ctx_tf.value, default=native_ctx or 131072)
                elif ctx_dd.value != "" and ctx_dd.value is not None:
                    new_ov["ctx_size"] = parse_ctx_size_input(ctx_dd.value, default=8192)
                if mtok_dd.value == "custom":
                    new_ov["max_tokens"] = parse_max_tokens_input(custom_mtok_tf.value, default=4096)
                elif mtok_dd.value != "" and mtok_dd.value is not None:
                    new_ov["max_tokens"] = parse_max_tokens_input(mtok_dd.value, default=4096)
                if kv_dd.value:
                    new_ov["kv_cache_type"] = str(kv_dd.value)
                if (ngl_tf.value or "").strip():
                    new_ov["n_gpu_layers"] = int(ngl_tf.value.strip())
                if (extra_tf.value or "").strip():
                    new_ov["extra_args"] = extra_tf.value.strip()
                self.engine_service.save_model_override(mid, new_ov)
                self._refresh_max_tokens_chip_label()
                self._render_installed_list()
                self._saved_page.pop_dialog()
                self._safe_update()
                self._toast(f"已保存「{clean_title}」的模型设置")
            except Exception as exc:
                self._toast(f"上下文或参数格式有误：{exc}", error=True)

        def _reset(_e) -> None:
            self.engine_service.save_model_override(mid, {})
            self._refresh_max_tokens_chip_label()
            self._render_installed_list()
            self._saved_page.pop_dialog()
            self._safe_update()
            self._toast("已恢复为全局默认参数")

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(f"模型设置 · {clean_title}", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=460,
                content=ft.Column(
                    controls=[
                        cap_dd,
                        ft.Row([ctx_dd, custom_ctx_tf, kv_dd], spacing=10, run_spacing=8, wrap=True),
                        ft.Row([mtok_dd, custom_mtok_tf], spacing=10, run_spacing=8, wrap=True),
                        ctx_hint_txt,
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

    def _refresh_top_status(self) -> list[ft.Control]:
        dirty: list[ft.Control] = []
        loaded = self.engine_service.loaded_model
        is_running = bool(loaded and self.engine_service.is_llama_running)
        new_load_dis = self._is_loading_model or self._is_generating
        if self.load_btn.visible != is_running or self.load_btn.disabled != new_load_dis:
            self.load_btn.visible = is_running
            self.load_btn.disabled = new_load_dis
            dirty.append(self.load_btn)

        unfinished = self.gguf_service.list_unfinished_tasks()
        active = [t for t in unfinished if t.state in ("queued", "downloading")]
        if active:
            lead = active[0]
            pct = int(lead.progress * 100)
            spd = f" · {lead.speed_mbps} MB/s" if lead.speed_mbps > 0 and lead.state == "downloading" else ""
            cnt_prefix = f"下载中 ({len(active)})" if len(active) > 1 else f"下载中 {_friendly_model_name(lead.title)[:12]}"
            new_icon_name = ft.Icons.DOWNLOADING_ROUNDED
            new_fg = ft.Colors.ON_PRIMARY_CONTAINER
            new_bg = ft.Colors.PRIMARY_CONTAINER
            new_txt = f"{cnt_prefix} · {pct}%{spd}"
            if not self.top_dl_pill_btn.visible or self.top_dl_pill_btn.bgcolor != new_bg:
                self._top_dl_icon.name = new_icon_name
                self._top_dl_icon.color = new_fg
                self._top_dl_txt.value = new_txt
                self._top_dl_txt.color = new_fg
                self.top_dl_pill_btn.bgcolor = new_bg
                self.top_dl_pill_btn.visible = True
                dirty.append(self.top_dl_pill_btn)
            else:
                if self._top_dl_icon.name != new_icon_name or self._top_dl_icon.color != new_fg:
                    self._top_dl_icon.name = new_icon_name
                    self._top_dl_icon.color = new_fg
                    dirty.append(self._top_dl_icon)
                if self._top_dl_txt.value != new_txt or self._top_dl_txt.color != new_fg:
                    self._top_dl_txt.value = new_txt
                    self._top_dl_txt.color = new_fg
                    dirty.append(self._top_dl_txt)
        elif unfinished and self._active_mode != "installed":
            new_icon_name = ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED
            new_fg = ft.Colors.ON_SURFACE_VARIANT
            new_bg = ft.Colors.SURFACE_CONTAINER_HIGH
            new_txt = f"{len(unfinished)} 项下载待续传"
            if (
                not self.top_dl_pill_btn.visible
                or self.top_dl_pill_btn.bgcolor != new_bg
                or self._top_dl_txt.value != new_txt
            ):
                self._top_dl_icon.name = new_icon_name
                self._top_dl_icon.color = new_fg
                self._top_dl_txt.value = new_txt
                self._top_dl_txt.color = new_fg
                self.top_dl_pill_btn.bgcolor = new_bg
                self.top_dl_pill_btn.visible = True
                dirty.append(self.top_dl_pill_btn)
        else:
            if self.top_dl_pill_btn.visible:
                self.top_dl_pill_btn.visible = False
                dirty.append(self.top_dl_pill_btn)
        return dirty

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
        self.model_dropdown.visible = bool(opts) and (self._active_mode == "studio")
        cur_sess = self._current_session()
        sess_mid = str(cur_sess.get("model_id") or "").strip()
        if initial and sess_mid in ids:
            self._selected_model_id = sess_mid
            self.model_dropdown.value = sess_mid
        elif self._selected_model_id in ids:
            self.model_dropdown.value = self._selected_model_id
            if not sess_mid:
                cur_sess["model_id"] = self._selected_model_id
        elif ids:
            self._selected_model_id = ids[0]
            self.model_dropdown.value = ids[0]
            cur_sess["model_id"] = ids[0]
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
        cur_sess = self._current_session()
        cur_sess["model_id"] = new_id
        self.engine_service.save_sessions(self._sessions)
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

    def _enforce_pending_limits_for_policy(self, policy: dict[str, Any]) -> None:
        """切换模型后自动收敛待发送附件队列至新模型的参考上限，防止跨模型残留超额/不兼容素材。"""
        cap = str(policy.get("capability") or "chat")
        max_imgs = int(policy.get("max_images") or 0)
        max_vids = int(policy.get("max_videos") or 0)
        max_auds = int(policy.get("max_audios") or 0)
        max_docs = int(policy.get("max_docs") or 0)

        if cap in ("image_gen", "video_gen"):
            ref_cap = 1 if policy.get("supports_end_image") else max_imgs
            if ref_cap <= 0:
                self._pending_ref_images.clear()
            elif len(self._pending_ref_images) > ref_cap:
                self._pending_ref_images = self._pending_ref_images[:ref_cap]
            if not policy.get("supports_end_image"):
                self._pending_end_image = ""
            if max_vids <= 0:
                self._pending_ref_videos.clear()
            elif len(self._pending_ref_videos) > max_vids:
                self._pending_ref_videos = self._pending_ref_videos[:max_vids]
            if max_auds <= 0:
                self._pending_ref_audios.clear()
            elif len(self._pending_ref_audios) > max_auds:
                self._pending_ref_audios = self._pending_ref_audios[:max_auds]
        else:
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            cur_vids = [p for p in self._pending_images if Path(p).suffix.lower() in _v_exts]
            cur_imgs = [p for p in self._pending_images if Path(p).suffix.lower() not in _v_exts]
            if max_imgs > 0:
                cur_imgs = cur_imgs[:max_imgs]
            elif cap == "svg":
                cur_imgs = []
            if max_vids > 0:
                cur_vids = cur_vids[:max_vids]
            else:
                cur_vids = []
            if max_imgs > 0 or max_vids > 0 or cap == "svg":
                self._pending_images = cur_imgs + cur_vids
            if max_auds <= 0:
                self._pending_audios.clear()
            elif len(self._pending_audios) > max_auds:
                self._pending_audios = self._pending_audios[:max_auds]
            if max_docs <= 0:
                self._pending_docs.clear()
            elif len(self._pending_docs) > max_docs:
                self._pending_docs = self._pending_docs[:max_docs]

        if cap == "tts" and max_auds <= 0:
            self._pending_speaker_audio = ""

    def _sync_dynamic_media_resolution_options(self) -> None:
        """仅在挂载了参考图/参考视频/参考音频时动态开放并自动选中「跟随原图 / 跟随参考」选项；无参考时恢复为明确的固定分辨率与时长。"""
        # 1. AI 绘画分辨率
        has_img_ref = bool(self._pending_ref_images)
        if has_img_ref:
            src_wh = probe_media_dimensions(self._pending_ref_images[0])
            auto_lbl = f"跟随原图 ({src_wh[0]} × {src_wh[1]})" if src_wh else "跟随原图尺寸"
            self.aspect_dropdown.options = [
                ft.dropdown.Option("auto", auto_lbl),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts],
            ]
            if not self._had_img_gen_ref:
                cur_img_v = str(self.aspect_dropdown.value or "768x768")
                if cur_img_v != "auto":
                    self._saved_t2i_res = cur_img_v
                self.aspect_dropdown.value = "auto"
                self.img_custom_w_tf.visible = False
                self.img_custom_h_tf.visible = False
        else:
            self.aspect_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts]
            if str(self.aspect_dropdown.value or "") in ("", "auto"):
                self.aspect_dropdown.value = self._saved_t2i_res
                is_ci = self._saved_t2i_res == "custom"
                self.img_custom_w_tf.visible = is_ci
                self.img_custom_h_tf.visible = is_ci
        self._had_img_gen_ref = has_img_ref

        # 2. AI 视频分辨率
        has_vid_vis = bool(self._pending_ref_videos or self._pending_ref_images or self._pending_end_image)
        if has_vid_vis:
            rec_cur = self._active_model_record()
            aw, ah, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=rec_cur,
                ref_images=self._pending_ref_images,
                end_image=self._pending_end_image or None,
                ref_videos=self._pending_ref_videos,
                strict_source_size=False,
            )
            sw, sh, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=rec_cur,
                ref_images=self._pending_ref_images,
                end_image=self._pending_end_image or None,
                ref_videos=self._pending_ref_videos,
                strict_source_size=True,
            )
            self.video_aspect_dropdown.options = [
                ft.dropdown.Option("auto", f"跟随参考比例 ({aw} × {ah})"),
                ft.dropdown.Option("match_source", f"严格原尺寸 ({sw} × {sh})"),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts],
            ]
            if not self._had_vid_visual_ref:
                cur_vid_v = str(self.video_aspect_dropdown.value or "480x272")
                if cur_vid_v not in ("auto", "match_source"):
                    self._saved_t2v_res = cur_vid_v
                self.video_aspect_dropdown.value = "auto"
                self.vid_custom_w_tf.visible = False
                self.vid_custom_h_tf.visible = False
        else:
            self.video_aspect_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts]
            if str(self.video_aspect_dropdown.value or "") in ("", "auto", "match_source"):
                self.video_aspect_dropdown.value = self._saved_t2v_res
                is_cv = self._saved_t2v_res == "custom"
                self.vid_custom_w_tf.visible = is_cv
                self.vid_custom_h_tf.visible = is_cv
        self._had_vid_visual_ref = has_vid_vis

        # 3. AI 视频时长（仅在挂载了参考视频/控制视频/参考或驱动音频时开放「跟随参考时长」）
        has_vid_time = bool(self._pending_ref_videos or self._pending_ref_audios)
        if has_vid_time:
            self.video_frames_dropdown.options = [
                ft.dropdown.Option("auto", "跟随参考音视频时长"),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts],
            ]
            if not self._had_vid_time_ref:
                cur_dur_v = str(self.video_frames_dropdown.value or "1.0")
                if cur_dur_v != "auto":
                    self._saved_t2v_dur = cur_dur_v
                self.video_frames_dropdown.value = "auto"
                self.video_custom_sec_tf.visible = False
        else:
            self.video_frames_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts]
            if str(self.video_frames_dropdown.value or "") in ("", "auto"):
                self.video_frames_dropdown.value = self._saved_t2v_dur
                self.video_custom_sec_tf.visible = self._saved_t2v_dur == "custom"
        self._had_vid_time_ref = has_vid_time

    def _update_reference_button_badges(self, policy: Optional[dict[str, Any]] = None) -> None:
        self._sync_dynamic_media_resolution_options()
        pol = policy if policy is not None else self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        mode = str(pol.get("mode") or "")
        max_imgs = int(pol.get("max_images") or 0)
        max_vids = int(pol.get("max_videos") or 0)
        max_auds = int(pol.get("max_audios") or 0)
        max_docs = int(pol.get("max_docs") or 0)

        if cap == "image_gen":
            self.init_img_btn.visible = max_imgs > 0
            n_ref = len(self._pending_ref_images)
            if pol.get("image_role") == "ref_images":
                self.init_img_btn.content = f"参考图 ({n_ref}/{max_imgs})" if n_ref > 0 else f"参考图 (最多{max_imgs}张)"
                self.init_img_btn.tooltip = str(pol.get("summary") or "")
                base_hint = "多图参考：可同时传角色/风格/构图"
            elif max_imgs == 1:
                self.init_img_btn.content = "参考底图 (已选1/1)" if n_ref > 0 else "参考底图 (限1张)"
                self.init_img_btn.tooltip = str(pol.get("summary") or "")
                base_hint = "单底图重绘" if mode != "z_image_init" else "Z-Image 限 1 张底图重绘"
            else:
                base_hint = "纯文生图模型（不支持参考图）"
            if n_ref > 0 and str(self.aspect_dropdown.value or "auto") == "auto":
                src_wh = probe_media_dimensions(self._pending_ref_images[0])
                if src_wh is not None:
                    base_hint = f"{base_hint} · 输出保持原图尺寸 {src_wh[0]}×{src_wh[1]}"
            self.img_ref_hint_txt.value = base_hint
            self.img_strength_dropdown.visible = bool(pol.get("supports_strength") and n_ref > 0)

        elif cap == "video_gen":
            n_ref_i = len(self._pending_ref_images)
            n_ref_v = len(self._pending_ref_videos)
            n_ref_a = len(self._pending_ref_audios)
            has_end = bool(self._pending_end_image)
            self.video_init_btn.visible = max_imgs > 0
            self.video_end_btn.visible = bool(pol.get("supports_end_image"))
            self.video_ref_vid_btn.visible = max_vids > 0
            self.video_ref_aud_btn.visible = max_auds > 0

            if mode == "ref2va":
                self.video_init_btn.content = f"参考图 ({n_ref_i}/{max_imgs})"
                self.video_ref_vid_btn.content = f"参考视频 ({n_ref_v}/{max_vids})"
                self.video_ref_aud_btn.content = f"参考音频 ({n_ref_a}/{max_auds})"
                self.vid_ref_hint_txt.value = "Ref2VA 全模态参考（提示词可用 <Picture 1> <Video 1> 指代）"
            elif mode == "first_last_frame":
                self.video_init_btn.content = "首帧图 (已选)" if n_ref_i > 0 else "首帧图"
                self.video_end_btn.content = "尾帧图 (已选)" if has_end else "尾帧图"
                self.vid_ref_hint_txt.value = "首尾双帧过渡（限首帧+尾帧各1张，不支持参考视频）"
            elif mode == "speech_to_video":
                self.video_init_btn.content = "人物首帧 (已选)" if n_ref_i > 0 else "人物首帧"
                self.video_ref_aud_btn.content = "驱动音频 (已选)" if n_ref_a > 0 else "驱动音频 (≤30s)"
                self.vid_ref_hint_txt.value = "S2V 语音驱动（1张人物图 + 1段音频）"
            elif mode == "control_video":
                self.video_init_btn.content = "首帧图 (已选)" if n_ref_i > 0 else "首帧图"
                self.video_ref_vid_btn.content = "控制视频 (已选)" if n_ref_v > 0 else "控制视频 (≤12s)"
                self.vid_ref_hint_txt.value = "动作控制（视频自动转兼容帧序列）"
            elif mode == "t2v_only":
                self.vid_ref_hint_txt.value = "纯文生视频（不支持参考素材）"
            else:
                self.video_init_btn.content = "首帧图 (已选1/1)" if n_ref_i > 0 else "首帧图 (限1张)"
                self.vid_ref_hint_txt.value = ""

            vres_mode = str(self.video_aspect_dropdown.value or "auto")
            if vres_mode in ("auto", "match_source") and (n_ref_v > 0 or n_ref_i > 0 or has_end):
                vw, vh, _ = resolve_adaptive_media_dimensions(
                    capability="video_gen",
                    model_record=self._active_model_record(),
                    ref_images=self._pending_ref_images,
                    end_image=self._pending_end_image or None,
                    ref_videos=self._pending_ref_videos,
                    strict_source_size=(vres_mode == "match_source"),
                )
                sz_note = f"跟随目标输出 {vw}×{vh}"
                self.vid_ref_hint_txt.value = f"{self.vid_ref_hint_txt.value} · {sz_note}" if self.vid_ref_hint_txt.value else sz_note

            for b in (self.video_init_btn, self.video_end_btn, self.video_ref_vid_btn, self.video_ref_aud_btn):
                b.tooltip = str(pol.get("summary") or "")

        else:
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            n_v = sum(1 for p in self._pending_images if Path(p).suffix.lower() in _v_exts)
            n_i = len(self._pending_images) - n_v
            if mode == "img2svg":
                self.attach_img_btn.content = "已选图片 (1/1)" if n_i > 0 else "上传图片 (限1张)"
            elif max_imgs > 0:
                base_lbl = "图片/视频" if max_vids > 0 else "图片"
                if n_i > 0 or n_v > 0:
                    cnt_s = f"{n_i}/{max_imgs}" + (f" · 视频{n_v}/{max_vids}" if max_vids > 0 and n_v > 0 else "")
                    self.attach_img_btn.content = f"{base_lbl} ({cnt_s})"
                else:
                    self.attach_img_btn.content = f"{base_lbl} (≤{max_imgs})"
            else:
                self.attach_img_btn.content = "图片"
            self.attach_img_btn.tooltip = str(pol.get("summary") or "")

            self.attach_audio_btn.visible = (cap not in ("image_gen", "video_gen", "tts", "music_gen")) and (max_auds > 0)
            if self.attach_audio_btn.visible:
                n_a = len(self._pending_audios)
                self.attach_audio_btn.content = f"语音 ({n_a}/{max_auds})" if n_a > 0 else f"语音 (≤{max_auds})"
                self.attach_audio_btn.tooltip = f"添加语音输入（最多 {max_auds} 段，单段 ≤60 秒，自动转 16kHz WAV）"

            if max_docs > 0:
                n_d = len(self._pending_docs)
                self.attach_doc_btn.content = f"文档 ({n_d}/{max_docs})" if n_d > 0 else "文档"
                self.attach_doc_btn.tooltip = f"添加 PDF / Word / 代码文本（单轮最多 {max_docs} 份）"

    def _sync_composer_for_capability(self) -> None:
        rec = self._active_model_record()
        io_spec = resolve_model_io_modalities(rec) if rec else {"capability": self._active_capability(), "inputs": ["文字"], "outputs": ["文字"]}
        ref_policy = self._active_reference_policy(rec)
        self._enforce_pending_limits_for_policy(ref_policy)
        cap = str(io_spec.get("capability") or self._active_capability())
        in_mods = io_spec.get("inputs") or ["文字"]

        is_img_gen = cap == "image_gen"
        is_vid_gen = cap == "video_gen"
        is_tts = cap == "tts"
        is_music = cap == "music_gen"
        is_img2svg = bool(rec and is_image_to_svg_model(rec))
        is_vision = "图片" in in_mods and cap in ("vision", "chat")
        supports_vid_in = "视频" in in_mods and is_vision
        is_media_gen = cap in ("image_gen", "video_gen", "tts", "music_gen")

        self.image_gen_bar.visible = is_img_gen
        self.video_gen_bar.visible = is_vid_gen
        self.tts_bar.visible = is_tts
        self.pick_speaker_btn.visible = is_tts and (int(ref_policy.get("max_audios") or 0) > 0)
        self.pick_speaker_btn.content = "更换参考人声 (1/1)" if self._pending_speaker_audio else "上传参考人声 (3~15秒)"
        self.pick_speaker_btn.tooltip = str(ref_policy.get("summary") or "")
        self.music_bar.visible = is_music
        self.svg_img2svg_bar.visible = is_img2svg
        self.think_chip.visible = cap in ("chat", "vision")
        self.web_search_chip.visible = cap in ("chat", "vision")
        self.max_tokens_menu.visible = cap in ("chat", "vision", "svg")
        self._refresh_max_tokens_chip_label()
        self.attach_img_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_images") or 0) > 0)
        self.attach_audio_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_audios") or 0) > 0)
        self.attach_doc_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_docs") or 0) > 0)
        self.ocr_quick_btn.visible = is_vision
        self.tts_ref_text_tf.visible = is_tts and (int(ref_policy.get("max_audios") or 0) > 0) and bool(self._pending_speaker_audio)
        self._update_reference_button_badges(ref_policy)

        if is_img_gen:
            self.prompt_input.hint_text = "描述你想生成的画面内容，例如：夕阳下的海边灯塔，温暖水彩画风…"
            self.send_btn.content = "生成图片"
            self.send_btn.icon = ft.Icons.BRUSH_ROUNDED
        elif is_vid_gen:
            self.prompt_input.hint_text = "描述你想生成的动态视频镜头，例如：金色夕阳下海浪轻拍礁石，镜头缓缓推进…"
            self.send_btn.content = "生成视频"
            self.send_btn.icon = ft.Icons.MOVIE_CREATION_OUTLINED
        elif is_tts:
            emb_voices = list((rec or {}).get("gguf_meta", {}).get("embedded_voices") or [])
            self.tts_voice_tf.hint_text = (
                f"内嵌音色: {', '.join(str(v) for v in emb_voices[:3])}"
                if emb_voices
                else "如 af_heart / default"
            )
            self.prompt_input.hint_text = (
                "输入需要合成配音的文字内容（上传上方参考人声即可离线克隆该声音朗读）…"
                if "语音" in in_mods
                else "输入需要合成配音的文字内容…"
            )
            self.send_btn.content = "克隆并合成" if (self._pending_speaker_audio and "语音" in in_mods) else "生成语音"
            self.send_btn.icon = ft.Icons.GRAPHIC_EQ_ROUNDED
        elif is_music:
            self.prompt_input.hint_text = "输入歌词结构（如 [verse] ... [chorus] ...）或纯音乐氛围描述…"
            self.send_btn.content = "生成音乐"
            self.send_btn.icon = ft.Icons.MUSIC_NOTE_ROUNDED
        elif is_vision:
            self.prompt_input.hint_text = (
                "上传或拖入图片、短视频、文档，直接提问或分析内容…"
                if supports_vid_in
                else "上传或拖入图片、截图、文档，直接提问或分析内容…"
            )
            self.send_btn.content = "发送"
            self.send_btn.icon = ft.Icons.ARROW_UPWARD_ROUNDED
        elif cap == "svg":
            if is_img2svg:
                self.prompt_input.hint_text = "请点击上方按钮或直接拖入图片（该模型为图转矢量专用，无需输入文字，选好图片直接点「转为 SVG」即可）…"
                self.send_btn.content = "转为 SVG"
            else:
                self.prompt_input.hint_text = "描述你想生成的图标内容与风格，例如：简约蓝色云朵同步图标…"
                self.send_btn.content = "生成图标"
            self.send_btn.icon = ft.Icons.POLYLINE_ROUNDED
        else:
            self.prompt_input.hint_text = "输入问题，或拖入文档进行总结分析…"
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

    def _effective_max_tokens_for_model(self, rec: Optional[dict[str, Any]] = None) -> int:
        target = rec if rec is not None else self._active_model_record()
        mid = str((target or {}).get("id") or self._selected_model_id or "")
        if target and is_image_to_svg_model(target):
            ov = self.engine_service.get_model_override(mid)
            if "max_tokens" in ov:
                return int(ov["max_tokens"])
            # 复杂矢量图常输出 10K~30K tokens，未设专属覆盖时默认自动不限（用满 32K 上下文余量）
            return 0
        return int(self.engine_service.get_launch_params(mid).get("max_tokens", 4096))

    def _refresh_max_tokens_chip_label(self) -> None:
        if not hasattr(self, "_max_tokens_label"):
            return
        cur_mtok = self._effective_max_tokens_for_model()
        self._max_tokens_label.value = f"输出 {format_max_tokens_label(cur_mtok)}"

    def _apply_max_tokens_from_studio(self, tokens_val: int) -> None:
        """从对话输入框快捷胶囊修改最大输出长度：图转矢量模型写入专属覆盖，避免影响日常对话默认 4K。"""
        rec = self._active_model_record()
        if rec and is_image_to_svg_model(rec) and self._selected_model_id:
            ov = self.engine_service.get_model_override(self._selected_model_id)
            ov["max_tokens"] = int(tokens_val)
            self.engine_service.save_model_override(self._selected_model_id, ov)
        else:
            self.engine_service.save_global_launch_params({"max_tokens": int(tokens_val)})
            if self._selected_model_id:
                ov = self.engine_service.get_model_override(self._selected_model_id)
                if "max_tokens" in ov:
                    ov["max_tokens"] = int(tokens_val)
                    self.engine_service.save_model_override(self._selected_model_id, ov)
            if hasattr(self, "param_max_tokens_dropdown"):
                presets = {"0", "1024", "2048", "4096", "8192", "16384", "32768"}
                s_val = "0" if tokens_val <= 0 else str(tokens_val)
                if s_val in presets:
                    self.param_max_tokens_dropdown.value = s_val
                    self.param_max_tokens_custom_tf.visible = False
                else:
                    self.param_max_tokens_dropdown.value = "custom"
                    self.param_max_tokens_custom_tf.value = s_val
                    self.param_max_tokens_custom_tf.visible = True
        self._refresh_max_tokens_chip_label()
        lbl = "自动不限（填满上下文余量）" if tokens_val <= 0 else f"{format_max_tokens_label(tokens_val)} ({tokens_val} tokens)"
        self._toast(f"单次最大输出长度已设为：{lbl}")
        self._safe_update()

    def _on_quick_select_max_tokens(self, tokens_val: int) -> None:
        self._apply_max_tokens_from_studio(tokens_val)

    def _open_custom_max_tokens_dialog(self) -> None:
        if not self._saved_page:
            return
        cur_mtok = self._effective_max_tokens_for_model()
        tf = workspace_text_field(
            label="单次最大输出 Token 数（填 0 表示自动不限，支持 6k / 12000 等格式）",
            hint_text="例如：6144、12k 或 0",
            value="0" if cur_mtok <= 0 else str(cur_mtok),
            autofocus=True,
        )

        def _confirm(_e=None) -> None:
            try:
                parsed = parse_max_tokens_input(tf.value, default=4096)
                self._saved_page.pop_dialog()
                self._apply_max_tokens_from_studio(parsed)
            except Exception as exc:
                self._toast(str(exc), error=True)

        tf.on_submit = _confirm
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("自定义最大输出长度 (Output Tokens)", size=15, weight=ft.FontWeight.W_600),
            content=ft.Container(width=380, content=tf),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._saved_page.pop_dialog()),
                ft.FilledButton("确定", on_click=_confirm),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

    def _on_img_resolution_change(self, e=None) -> None:
        val = str(self.aspect_dropdown.value or "768x768")
        if val != "auto":
            self._saved_t2i_res = val
        is_custom = val == "custom"
        self.img_custom_w_tf.visible = is_custom
        self.img_custom_h_tf.visible = is_custom
        self._update_reference_button_badges()
        self._safe_update(self.image_gen_bar)

    def _on_img_steps_change(self, e=None) -> None:
        is_custom = str(self.steps_dropdown.value or "") == "custom"
        self.img_custom_steps_tf.visible = is_custom
        self._safe_update(self.image_gen_bar)

    def _on_vid_resolution_change(self, e=None) -> None:
        val = str(self.video_aspect_dropdown.value or "480x272")
        if val not in ("auto", "match_source"):
            self._saved_t2v_res = val
        is_custom = val == "custom"
        self.vid_custom_w_tf.visible = is_custom
        self.vid_custom_h_tf.visible = is_custom
        self._update_reference_button_badges()
        self._safe_update(self.video_gen_bar)

    def _on_video_duration_change(self, e=None) -> None:
        val = str(self.video_frames_dropdown.value or "1.0")
        if val != "auto":
            self._saved_t2v_dur = val
        is_custom = val == "custom"
        self.video_custom_sec_tf.visible = is_custom
        self._safe_update(self.video_gen_bar)

    def _on_tts_sr_change(self, e=None) -> None:
        is_custom = str(self.tts_sr_dropdown.value or "") == "custom"
        self.tts_custom_sr_tf.visible = is_custom
        self._safe_update(self.tts_bar)

    def _on_tts_speed_change(self, e=None) -> None:
        is_custom = str(self.tts_speed_dropdown.value or "") == "custom"
        self.tts_custom_speed_tf.visible = is_custom
        self._safe_update(self.tts_bar)

    def _on_music_dur_change(self, e=None) -> None:
        is_custom = str(self.music_dur_dropdown.value or "") == "custom"
        self.music_custom_dur_tf.visible = is_custom
        self._safe_update(self.music_bar)

    def _on_music_sr_change(self, e=None) -> None:
        is_custom = str(self.music_sr_dropdown.value or "") == "custom"
        self.music_custom_sr_tf.visible = is_custom
        self._safe_update(self.music_bar)

    def _on_role_change(self, e=None) -> None:
        self._role_key = str(self.role_dropdown.value or "general")

    def _on_quick_vl_ocr(self, e=None) -> None:
        self._role_key = "vl_ocr"
        self.role_dropdown.value = "vl_ocr"
        if not (self.prompt_input.value or "").strip():
            self.prompt_input.value = "请完整提取图中的文字与表格内容，并按清晰易读的格式整理。"
        self._safe_update()

    def _format_audio_chip_label(self, prefix: str, path_str: str, max_dur_s: float) -> str:
        name = Path(path_str).name
        dur = self._pending_audio_durs.get(path_str) or 0.0
        if dur <= 0:
            return f"{prefix}: {name}"
        if max_dur_s > 0 and dur > max_dur_s + 0.1:
            return f"{prefix}: {name} ({dur:.1f}s→截取{int(max_dur_s)}s)"
        return f"{prefix}: {name} ({dur:.1f}s)"

    def _validate_and_cache_audio_candidate(self, path_str: str, policy: dict[str, Any]) -> bool:
        min_d = float(policy.get("min_audio_duration_s") or 0.0)
        max_d = float(policy.get("max_audio_duration_s") or 0.0)
        _, fp_bin = self.engine_service._resolve_ffmpeg_tools()
        dur = probe_audio_duration_seconds(Path(path_str), ffprobe_bin=fp_bin)
        if dur > 0:
            self._pending_audio_durs[path_str] = dur
            if min_d > 0 and dur < min_d:
                self._toast(f"音频「{Path(path_str).name}」仅 {dur:.1f} 秒（至少需 {min_d:g} 秒），请更换清晰音频样本", error=True)
                return False
            if max_d > 0 and dur > max_d + 0.1:
                self._toast(f"音频时长 {dur:.1f} 秒超出上限，推理时将自动截取前 {int(max_d)} 秒并转码为标准 WAV")
        return True

    def _render_attachments_bar(self) -> None:
        pol = self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        v_mode = str(pol.get("mode") or "")
        max_aud_d = float(pol.get("max_audio_duration_s") or 0.0)
        chips: list[ft.Control] = []

        if self._pending_speaker_audio:
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label("参考人声", self._pending_speaker_audio, max_aud_d or 25.0),
                    lambda: self._remove_attachment("speaker", ""),
                    icon=ft.Icons.MIC_NONE_ROUNDED,
                )
            )
        annot_dir = self._annotated_refs_dir()
        for idx_r, r_img in enumerate(list(self._pending_ref_images)):
            p = Path(r_img)
            if cap == "video_gen" and v_mode != "ref2va":
                lbl = f"人物首帧: {p.name}" if v_mode == "speech_to_video" else f"首帧图: {p.name}"
            elif pol.get("image_role") == "ref_images" and len(self._pending_ref_images) > 1:
                lbl = f"参考图#{idx_r + 1}: {p.name}"
            elif pol.get("image_role") == "init_img":
                lbl = f"参考底图: {p.name}"
            else:
                lbl = f"参考图: {p.name}"
            chips.append(
                self._make_attachment_chip(
                    lbl,
                    lambda path=r_img: self._remove_attachment("ref_img", path),
                    icon=ft.Icons.BRUSH_OUTLINED,
                    on_preview=lambda path=r_img, t=lbl, slot_i=idx_r: open_image_preview(
                        self._saved_page,
                        path,
                        title=t,
                        on_save_edited=lambda new_p, si=slot_i: self._replace_pending_ref_image(si, new_p),
                        apply_button_label="应用到参考图",
                        edited_output_dir=annot_dir,
                    ),
                    on_edit=lambda path=r_img, t=lbl, slot_i=idx_r: open_image_preview(
                        self._saved_page,
                        path,
                        title=t,
                        start_in_edit_mode=True,
                        on_save_edited=lambda new_p, si=slot_i: self._replace_pending_ref_image(si, new_p),
                        apply_button_label="应用到参考图",
                        edited_output_dir=annot_dir,
                    ),
                )
            )
        if self._pending_end_image:
            ep = Path(self._pending_end_image)
            chips.append(
                self._make_attachment_chip(
                    f"尾帧图: {ep.name}",
                    lambda: self._remove_attachment("end_img", ""),
                    icon=ft.Icons.FILTER_FRAMES_OUTLINED,
                    on_preview=lambda path=self._pending_end_image: open_image_preview(
                        self._saved_page,
                        path,
                        title=f"尾帧图 · {Path(path).name}",
                        on_save_edited=self._replace_pending_end_image,
                        apply_button_label="应用到尾帧图",
                        edited_output_dir=annot_dir,
                    ),
                    on_edit=lambda path=self._pending_end_image: open_image_preview(
                        self._saved_page,
                        path,
                        title=f"尾帧图 · {Path(path).name}",
                        start_in_edit_mode=True,
                        on_save_edited=self._replace_pending_end_image,
                        apply_button_label="应用到尾帧图",
                        edited_output_dir=annot_dir,
                    ),
                )
            )
        for rv in list(self._pending_ref_videos):
            vp = Path(rv)
            v_lbl = f"控制视频: {vp.name}" if v_mode == "control_video" else f"参考视频: {vp.name}"
            chips.append(
                self._make_attachment_chip(
                    v_lbl,
                    lambda path=rv: self._remove_attachment("ref_vid", path),
                    icon=ft.Icons.MOVIE_OUTLINED,
                    on_preview=lambda path=rv: self._open_video_preview(path),
                )
            )
        for ra in list(self._pending_ref_audios):
            a_pref = "驱动音频" if v_mode == "speech_to_video" else "参考音频"
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label(a_pref, ra, max_aud_d or 30.0),
                    lambda path=ra: self._remove_attachment("ref_aud", path),
                    icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
                )
            )
        _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        for media_p in list(self._pending_images):
            p = Path(media_p)
            is_v = p.suffix.lower() in _v_exts
            is_svg_f = p.suffix.lower() == ".svg"
            chips.append(
                self._make_attachment_chip(
                    p.name,
                    lambda path=media_p: self._remove_attachment("img", path),
                    icon=ft.Icons.MOVIE_OUTLINED if is_v else ft.Icons.IMAGE_OUTLINED,
                    on_preview=(
                        (lambda path=media_p: self._open_video_preview(path))
                        if is_v
                        else (
                            lambda path=media_p: open_image_preview(
                                self._saved_page,
                                path,
                                title=Path(path).name,
                                on_save_edited=lambda new_p, old_p=path: self._replace_pending_chat_image(old_p, new_p),
                                apply_button_label="应用标注",
                                edited_output_dir=annot_dir,
                            )
                        )
                    ),
                    on_edit=(
                        None
                        if (is_v or is_svg_f)
                        else (
                            lambda path=media_p: open_image_preview(
                                self._saved_page,
                                path,
                                title=Path(path).name,
                                start_in_edit_mode=True,
                                on_save_edited=lambda new_p, old_p=path: self._replace_pending_chat_image(old_p, new_p),
                                apply_button_label="应用标注",
                                edited_output_dir=annot_dir,
                            )
                        )
                    ),
                )
            )
        for oa in list(self._pending_audios):
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label("语音", oa, max_aud_d or 60.0),
                    lambda path=oa: self._remove_attachment("omni_aud", path),
                    icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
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
        self._update_reference_button_badges(pol)

    def _make_attachment_chip(self, label: str, on_remove, *, icon=None, on_preview=None, on_edit=None) -> ft.Container:
        row_items: list[ft.Control] = []
        if icon is not None:
            row_items.append(ft.Icon(icon, size=13, color=ft.Colors.ON_SURFACE_VARIANT))
        row_items.append(ft.Text(label, size=11, no_wrap=True))
        if on_edit is not None:
            row_items.append(
                ft.IconButton(
                    icon=ft.Icons.DRAW_OUTLINED,
                    icon_size=13,
                    width=20,
                    height=20,
                    padding=0,
                    tooltip="在图片上画圈 / 涂鸦标注",
                    on_click=lambda _: on_edit(),
                )
            )
        row_items.append(
            ft.IconButton(
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=13,
                width=20,
                height=20,
                padding=0,
                on_click=lambda _: on_remove(),
            )
        )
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
            ink=on_preview is not None,
            tooltip=("点击预览与圈选标注" if on_edit is not None else "点击预览") if on_preview is not None else None,
            on_click=(lambda _: on_preview()) if on_preview is not None else None,
        )

    def _annotated_refs_dir(self) -> Path:
        cfg = getattr(self, "config_service", None)
        if cfg is not None and hasattr(cfg, "get_data_dir"):
            try:
                return Path(cfg.get_data_dir()) / "cache" / "annotated_refs"
            except Exception:
                pass
        import tempfile

        return Path(tempfile.gettempdir()) / "mtools_annotated_refs"

    def _replace_pending_ref_image(self, index: int, new_path: Path) -> None:
        p_str = str(new_path)
        if 0 <= index < len(self._pending_ref_images):
            self._pending_ref_images[index] = p_str
        elif p_str not in self._pending_ref_images:
            self._pending_ref_images.append(p_str)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的参考图片")
        self._safe_update()

    def _replace_pending_end_image(self, new_path: Path) -> None:
        self._pending_end_image = str(new_path)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的尾帧图片")
        self._safe_update()

    def _replace_pending_chat_image(self, old_path: str, new_path: Path) -> None:
        p_str = str(new_path)
        if old_path in self._pending_images:
            idx = self._pending_images.index(old_path)
            self._pending_images[idx] = p_str
        elif p_str not in self._pending_images:
            self._pending_images.append(p_str)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的图片")
        self._safe_update()

    def _apply_annotated_image_as_reference(self, new_path: Path) -> None:
        close_media_preview(self._saved_page)
        try:
            pol = self._active_reference_policy()
        except Exception:
            pol = {"max_images": 1}
        if int(pol.get("max_images") or 0) <= 0:
            self._toast(
                f"当前模型不支持图片输入；标注图已保存为 {new_path.name}，切换视觉或图生图模型即可引用"
            )
            return
        self.add_files([new_path])
        self._toast("已将图片加入参考槽位，可直接输入指令进行局部修改或视觉提问")

    def _remove_attachment(self, kind: str, path: str) -> None:
        if kind in ("init", "ref_img"):
            if path and path in self._pending_ref_images:
                self._pending_ref_images.remove(path)
            elif not path:
                self._pending_ref_images.clear()
        elif kind == "end_img":
            self._pending_end_image = ""
        elif kind == "ref_vid" and path in self._pending_ref_videos:
            self._pending_ref_videos.remove(path)
        elif kind == "ref_aud" and path in self._pending_ref_audios:
            self._pending_ref_audios.remove(path)
        elif kind == "omni_aud" and path in self._pending_audios:
            self._pending_audios.remove(path)
        elif kind == "speaker":
            self._pending_speaker_audio = ""
            self.tts_ref_text_tf.visible = False
            if self._active_capability() == "tts":
                self.send_btn.content = "生成语音"
                self.pick_speaker_btn.content = "上传参考人声 (3~15秒)"
        elif kind == "img" and path in self._pending_images:
            self._pending_images.remove(path)
        elif kind == "doc" and path in self._pending_docs:
            self._pending_docs.remove(path)
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_speaker_audio(self, e=None) -> None:
        pol = self._active_reference_policy()
        if int(pol.get("max_audios") or 0) <= 0:
            self._toast("当前语音模型为固定内嵌音色，不支持上传外部参考人声", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title="选择参考人声样本 (建议 3~15秒，超 25 秒自动截取)",
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            fp = files[0].path
            if not self._validate_and_cache_audio_candidate(fp, pol):
                return
            self._pending_speaker_audio = fp
            self.tts_ref_text_tf.visible = True
            self.send_btn.content = "克隆并合成"
            self.pick_speaker_btn.content = "更换参考人声 (1/1)"
            self._render_attachments_bar()
            self._safe_update()

    async def _on_pick_images(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_imgs = int(pol.get("max_images") or 0)
        max_vids = int(pol.get("max_videos") or 0)
        is_img2svg = pol.get("mode") == "img2svg"
        if max_imgs <= 0 and max_vids <= 0:
            self._toast("当前模型仅支持纯文字输入，如需识别图片或视频请切换支持视觉输入的模型", error=True)
            return
        allow_video = (not is_img2svg) and (max_vids > 0)
        exts = ["png", "jpg", "jpeg", "webp", "bmp"] + (["mp4", "mov", "mkv", "webm"] if allow_video else [])
        files = await pick_files(
            self._saved_page,
            dialog_title=(
                "选择待矢量化的图片（限 1 张）"
                if is_img2svg
                else (f"选择图片(≤{max_imgs}张)或视频(≤{max_vids}段)" if allow_video else f"选择图片（单轮最多 {max_imgs} 张）")
            ),
            allowed_extensions=exts,
            allow_multiple=(max_imgs > 1 or max_vids > 1),
        )
        if not files:
            return
        if is_img2svg or (max_imgs == 1 and max_vids == 0):
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_images = [fp]
                if len(files) > 1:
                    self._toast("当前模型单次仅支持 1 张图片，已保留第 1 张")
        else:
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            cur_vids = [p for p in self._pending_images if Path(p).suffix.lower() in _v_exts]
            cur_imgs = [p for p in self._pending_images if Path(p).suffix.lower() not in _v_exts]
            skipped_img = False
            skipped_vid = False
            for f in files:
                fp = getattr(f, "path", None)
                if not fp:
                    continue
                if Path(fp).suffix.lower() in _v_exts:
                    if fp not in cur_vids:
                        if len(cur_vids) < max_vids:
                            cur_vids.append(fp)
                        else:
                            skipped_vid = True
                else:
                    if fp not in cur_imgs:
                        if len(cur_imgs) < max_imgs:
                            cur_imgs.append(fp)
                        else:
                            skipped_img = True
            self._pending_images = cur_imgs + cur_vids
            if skipped_img:
                self._toast(f"当前模型上下文单轮最多支持 {max_imgs} 张图片，超出部分已自动忽略")
            elif skipped_vid:
                self._toast(f"当前模型单轮最多支持 {max_vids} 段视频，超出部分已自动忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_omni_audios(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_auds = int(pol.get("max_audios") or 0)
        if max_auds <= 0:
            self._toast("当前模型不支持语音输入，请切换 Omni 全模态模型", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title=f"选择语音文件（最多 {max_auds} 段，单段 ≤60 秒）",
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=max_auds > 1,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or fp in self._pending_audios:
                continue
            if not self._validate_and_cache_audio_candidate(fp, pol):
                continue
            if max_auds == 1:
                self._pending_audios = [fp]
                break
            if len(self._pending_audios) < max_auds:
                self._pending_audios.append(fp)
            else:
                self._toast(f"当前模型单轮最多支持 {max_auds} 段语音")
                break
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_docs(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_docs = int(pol.get("max_docs") or 0)
        if max_docs <= 0:
            self._toast("当前模型模式不支持附加文档", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title=f"选择需要阅读分析的文档（最多 {max_docs} 份）",
            allowed_extensions=["pdf", "docx", "txt", "md", "json", "csv", "py", "js", "ts", "sql", "yaml", "log"],
            allow_multiple=max_docs > 1,
        )
        if not files:
            return
        skipped = False
        for f in files:
            fp = getattr(f, "path", None)
            if fp and fp not in self._pending_docs:
                if len(self._pending_docs) < max_docs:
                    self._pending_docs.append(fp)
                else:
                    skipped = True
        if skipped:
            self._toast(f"单轮最多附加 {max_docs} 份参考文档，超出部分已忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_init_image(self, e=None) -> None:
        pol = self._active_reference_policy()
        slot_cap = 1 if pol.get("supports_end_image") else int(pol.get("max_images") or 0)
        if slot_cap <= 0:
            self._toast("当前模型为纯文本生成架构，不支持传入参考图", error=True)
            return
        is_multi = slot_cap > 1
        title = (
            f"选择参考图片（支持 1~{slot_cap} 张多图联合参考）"
            if is_multi
            else ("选择首帧图片（限 1 张，自动对齐视频宽高比）" if pol.get("capability") == "video_gen" else "选择参考底图（限 1 张）")
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=is_multi,
        )
        if not files:
            return
        if not is_multi:
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_ref_images = [fp]
                if len(files) > 1:
                    self._toast("当前模型最多支持 1 张参考底图，已使用第 1 张")
        else:
            skipped = False
            for f in files:
                fp = getattr(f, "path", None)
                if fp and fp not in self._pending_ref_images:
                    if len(self._pending_ref_images) < slot_cap:
                        self._pending_ref_images.append(fp)
                    else:
                        skipped = True
            if skipped:
                self._toast(f"当前模型最多支持 {slot_cap} 张参考图片，超出部分已自动忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_end_image(self, e=None) -> None:
        pol = self._active_reference_policy()
        if not pol.get("supports_end_image"):
            self._toast("当前视频模型不支持尾帧图（仅 FLF2V / FL2VA 首尾帧模型支持）", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title="选择视频结尾画面（尾帧图 · 限 1 张）",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            self._pending_end_image = files[0].path
            self._render_attachments_bar()
            self._safe_update()

    async def _on_pick_ref_videos(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_vids = int(pol.get("max_videos") or 0)
        if max_vids <= 0:
            self._toast("当前视频模型不支持参考视频输入（例如 FL2VA 仅支持首尾帧图片，Ref2VA 才支持参考视频）", error=True)
            return
        max_dur = int(float(pol.get("max_video_duration_s") or 10.0))
        title = (
            f"选择动作控制视频（限 1 段 · 建议 ≤{max_dur}秒）"
            if pol.get("mode") == "control_video"
            else f"选择参考视频（最多 {max_vids} 段 · 超 {max_dur} 秒自动截取并对齐 24fps）"
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["mp4", "mov", "mkv", "webm", "avi", "webp"],
            allow_multiple=max_vids > 1,
        )
        if not files:
            return
        if max_vids == 1:
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_ref_videos = [fp]
        else:
            skipped = False
            for f in files:
                fp = getattr(f, "path", None)
                if fp and fp not in self._pending_ref_videos:
                    if len(self._pending_ref_videos) < max_vids:
                        self._pending_ref_videos.append(fp)
                    else:
                        skipped = True
            if skipped:
                self._toast(f"当前模型最多支持 {max_vids} 段参考视频，超出部分已忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_ref_audios(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_auds = int(pol.get("max_audios") or 0)
        if max_auds <= 0:
            self._toast("当前模型不支持音频参考输入", error=True)
            return
        title = (
            "选择人物驱动音频（限 1 段 · ≤30秒）"
            if pol.get("mode") == "speech_to_video"
            else f"选择参考音频（最多 {max_auds} 段 · ≤30秒）"
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=max_auds > 1,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or fp in self._pending_ref_audios:
                continue
            if not self._validate_and_cache_audio_candidate(fp, pol):
                continue
            if max_auds == 1:
                self._pending_ref_audios = [fp]
                break
            if len(self._pending_ref_audios) < max_auds:
                self._pending_ref_audios.append(fp)
            else:
                self._toast(f"当前模型最多支持 {max_auds} 段参考音频")
                break
        self._render_attachments_bar()
        self._safe_update()

    def apply_handoff_text(self, text: str) -> None:
        self._switch_to_mode("studio")
        self.prompt_input.value = text
        self._safe_update()

    def add_files(self, files: list) -> None:
        imported = 0
        pol = self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        mode = str(pol.get("mode") or "")
        _img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        _vid_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        _aud_exts = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
        warn_msgs: list[str] = []

        for raw in files:
            p = Path(raw)
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            p_str = str(p)
            if ext == ".gguf":
                try:
                    rec = self.gguf_service.import_local_gguf(p)
                    self._selected_model_id = rec["id"]
                    self.config_service.set_config_value("local_ai_selected_model_id", rec["id"])
                    pol = self._active_reference_policy(rec)
                    cap = str(pol.get("capability") or "chat")
                    mode = str(pol.get("mode") or "")
                    imported += 1
                except Exception as exc:
                    self._toast(f"导入失败: {exc}", error=True)
            elif ext in _img_exts:
                max_imgs = int(pol.get("max_images") or 0)
                if cap in ("image_gen", "video_gen"):
                    if max_imgs <= 0:
                        warn_msgs.append("当前模型为纯文字生成架构，不支持参考图片")
                    elif pol.get("supports_end_image"):
                        if not self._pending_ref_images:
                            self._pending_ref_images = [p_str]
                        elif not self._pending_end_image and p_str != self._pending_ref_images[0]:
                            self._pending_end_image = p_str
                        else:
                            self._pending_end_image = p_str
                            warn_msgs.append("首尾帧模型最多支持首帧+尾帧 2 张图片，已更新尾帧图")
                    elif max_imgs == 1:
                        if self._pending_ref_images and self._pending_ref_images[0] != p_str:
                            warn_msgs.append("当前模型限 1 张参考底图，已替换为最新拖入的图片")
                        self._pending_ref_images = [p_str]
                    else:
                        if p_str not in self._pending_ref_images:
                            if len(self._pending_ref_images) < max_imgs:
                                self._pending_ref_images.append(p_str)
                            else:
                                warn_msgs.append(f"当前模型最多支持 {max_imgs} 张参考图")
                elif mode == "img2svg":
                    self._pending_images = [p_str]
                elif max_imgs > 0:
                    cur_i = [x for x in self._pending_images if Path(x).suffix.lower() not in _vid_exts]
                    if p_str not in self._pending_images:
                        if len(cur_i) < max_imgs:
                            self._pending_images.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型单轮最多支持 {max_imgs} 张图片")
                else:
                    warn_msgs.append("当前模型仅支持文字输入，无法接收图片")
            elif ext in _vid_exts:
                max_vids = int(pol.get("max_videos") or 0)
                if cap == "video_gen":
                    if max_vids <= 0:
                        warn_msgs.append("当前视频模型变体不支持参考视频输入（如 FL2VA 仅支持首尾帧图片）")
                    elif max_vids == 1:
                        self._pending_ref_videos = [p_str]
                    elif p_str not in self._pending_ref_videos and len(self._pending_ref_videos) < max_vids:
                        self._pending_ref_videos.append(p_str)
                    else:
                        warn_msgs.append(f"当前模型最多支持 {max_vids} 段参考视频")
                elif max_vids > 0:
                    cur_v = [x for x in self._pending_images if Path(x).suffix.lower() in _vid_exts]
                    if p_str not in self._pending_images:
                        if len(cur_v) < max_vids:
                            self._pending_images.append(p_str)
                        else:
                            warn_msgs.append(f"当前视觉模型单轮最多支持 {max_vids} 段视频")
                else:
                    warn_msgs.append("当前模型不支持视频输入")
            elif ext in _aud_exts:
                max_auds = int(pol.get("max_audios") or 0)
                if max_auds <= 0:
                    warn_msgs.append("当前模型不支持外部参考音频输入")
                elif self._validate_and_cache_audio_candidate(p_str, pol):
                    if cap == "tts":
                        self._pending_speaker_audio = p_str
                        self.tts_ref_text_tf.visible = True
                        self.send_btn.content = "克隆并合成"
                        self.pick_speaker_btn.content = "更换参考人声 (1/1)"
                    elif cap == "video_gen":
                        if max_auds == 1:
                            self._pending_ref_audios = [p_str]
                        elif p_str not in self._pending_ref_audios and len(self._pending_ref_audios) < max_auds:
                            self._pending_ref_audios.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型最多支持 {max_auds} 段参考音频")
                    else:
                        if max_auds == 1:
                            self._pending_audios = [p_str]
                        elif p_str not in self._pending_audios and len(self._pending_audios) < max_auds:
                            self._pending_audios.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型最多支持 {max_auds} 段语音")
            else:
                max_docs = int(pol.get("max_docs") or 0)
                if max_docs <= 0:
                    warn_msgs.append("当前生成模式不支持附加文档")
                elif p_str not in self._pending_docs:
                    if len(self._pending_docs) < max_docs:
                        self._pending_docs.append(p_str)
                    else:
                        warn_msgs.append(f"单轮最多附加 {max_docs} 份文档")

        if imported > 0:
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._refresh_top_status()
            self._render_current_conversation()
            self._toast(f"已成功添加 {imported} 款本地模型")
        else:
            self._switch_to_mode("studio")
            self._render_attachments_bar()
            if warn_msgs:
                self._toast(warn_msgs[0])
        self._safe_update()

    # ── 会话管理与对话气泡渲染 ──

    def _on_new_session(self, e=None) -> None:
        if self._is_generating:
            self._toast("请先等待当前回复完成")
            return
        cur = self._current_session()
        if not cur.get("messages"):
            return
        new_s = self._make_new_session_dict(model_id=self._selected_model_id)
        self._sessions.insert(0, new_s)
        self._current_session_id = new_s["id"]
        self.engine_service.save_sessions(self._sessions)
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _clear_all_sessions(self, *, delete_artifacts: bool = True) -> None:
        if self._is_generating:
            return
        old_sessions = list(self._sessions)
        self._sessions = [self._make_new_session_dict(model_id=self._selected_model_id)]
        self._current_session_id = self._sessions[0]["id"]
        self.engine_service.cleanup_removed_sessions(old_sessions, self._sessions, delete_artifacts=delete_artifacts)
        self.engine_service.save_sessions(self._sessions)
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _on_clear_all_sessions(self, e=None) -> None:
        if self._is_generating:
            return
        if not any(s.get("messages") for s in self._sessions):
            return
        if not self._saved_page:
            self._clear_all_sessions(delete_artifacts=True)
            return
        media_files, _ = self.engine_service.list_session_managed_artifacts(self._sessions, [])
        total_bytes = sum(p.stat().st_size for p in media_files if p.is_file())
        del_chk = ft.Checkbox(
            label=f"同时删除对话生成的图片/视频/音频文件（共 {len(media_files)} 个，{_fmt_size(total_bytes)}）",
            value=True,
            visible=bool(media_files),
        )

        def _do_clear(_ev) -> None:
            self._saved_page.pop_dialog()
            self._clear_all_sessions(delete_artifacts=bool(del_chk.value))
            self._toast("已清空历史对话与缓存")

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("清空全部对话", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=400,
                content=ft.Column(
                    [
                        ft.Text("确定清空左侧全部历史对话记录与预览缓存吗？（你上传的外部原图和原文档不会受影响）", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        del_chk,
                    ],
                    spacing=8,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._saved_page.pop_dialog()),
                ft.FilledButton("确定清空", on_click=_do_clear),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

    def _select_session(self, sid: str) -> None:
        if self._is_generating or sid == self._current_session_id:
            return
        self._current_session_id = sid
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _delete_session(self, sid: str, *, delete_artifacts: bool = True) -> None:
        if self._is_generating:
            return
        removed = [s for s in self._sessions if s["id"] == sid]
        self._sessions = [s for s in self._sessions if s["id"] != sid]
        if not self._sessions:
            self._sessions = [self._make_new_session_dict(model_id=self._selected_model_id)]
        if self._current_session_id == sid:
            self._current_session_id = self._sessions[0]["id"]
            self._sync_model_from_current_session()
        if removed:
            self.engine_service.cleanup_removed_sessions(removed, self._sessions, delete_artifacts=delete_artifacts)
        self.engine_service.save_sessions(self._sessions)
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _on_click_delete_session(self, sid: str) -> None:
        if self._is_generating:
            return
        removed = [s for s in self._sessions if s["id"] == sid]
        remaining = [s for s in self._sessions if s["id"] != sid]
        media_files, _ = self.engine_service.list_session_managed_artifacts(removed, remaining)
        # 纯文字对话无本地生成媒体文件时，直接秒删无弹窗打扰
        if not media_files or not self._saved_page:
            self._delete_session(sid, delete_artifacts=True)
            return
        total_bytes = sum(p.stat().st_size for p in media_files if p.is_file())
        del_chk = ft.Checkbox(
            label=f"同时删除该对话生成的图片/视频/音频文件（共 {len(media_files)} 个，{_fmt_size(total_bytes)}）",
            value=True,
        )

        def _do_del(_ev) -> None:
            self._saved_page.pop_dialog()
            self._delete_session(sid, delete_artifacts=bool(del_chk.value))

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("删除对话与生成文件", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=400,
                content=ft.Column(
                    [
                        ft.Text("该对话包含本地生成的媒体作品，预览缩略图缓存将自动清理。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        del_chk,
                    ],
                    spacing=8,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._saved_page.pop_dialog()),
                ft.FilledButton("确定删除", on_click=_do_del),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self._saved_page.show_dialog(dlg)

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
                                tooltip="删除对话",
                                on_click=lambda _, target_id=sid: self._on_click_delete_session(target_id),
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
        live_state = self._active_live_state
        has_live_here = bool(
            self._is_generating
            and live_state is not None
            and live_state.get("session_id") == session["id"]
        )
        sig = (
            session["id"],
            len(msgs),
            id(msgs[-1]) if msgs else 0,
            str((msgs[-1] if msgs else {}).get("content") or "")[-64:],
            has_live_here,
            id(live_state.get("card")) if (has_live_here and live_state) else 0,
            self._selected_model_id,
            self._is_dark_mode(),
        )
        if sig == self._conv_render_sig and (self.messages_col.controls or self.welcome_box.content is not None):
            return
        self._conv_render_sig = sig

        if not msgs and not has_live_here:
            self.messages_col.visible = False
            self.welcome_box.visible = True
            self.welcome_box.content = self._build_welcome_content()
            return

        self.welcome_box.visible = False
        self.messages_col.visible = True
        bubbles = [self._build_message_bubble(m) for m in msgs]
        if has_live_here and live_state.get("card") is not None:
            bubbles.append(live_state["card"])
        self.messages_col.controls = bubbles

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
                        "在你的电脑上离线私密运行 · 支持文字、图片、视频、语音多模态输入与创作",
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

        io_spec = resolve_model_io_modalities(rec)
        cap = str(io_spec.get("capability") or rec.get("capability") or "chat")
        is_img2svg = is_image_to_svg_model(rec)
        _, _, cap_icon = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        starters = STARTER_PROMPTS.get(cap, STARTER_PROMPTS["chat"])
        clean_name = _friendly_model_name(str(rec.get("title") or ""))

        if is_img2svg:
            scene_hints = [
                ("图标与 Logo 矢量化", "上传 PNG/JPG 图标或标志，精准还原清晰可无限缩放的矢量路径（建议 T=0）"),
                ("图表 / 架构图 / 线稿", "将截图中的流程图、几何草图与文字标签重绘为可编辑的 SVG 图层"),
                ("插画与照片转矢量", "将彩色扁平插画或风景照片转为多层矢量色块，复杂场景可调高重绘温度"),
            ]
            hint_cards = [
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        [
                            ft.Text(title, size=12, weight=ft.FontWeight.W_600),
                            ft.Text(desc, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    width=215,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    ink=True,
                    on_click=self._on_pick_images,
                )
                for title, desc in scene_hints
            ]
            return ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(cap_icon, size=21, color=ft.Colors.PRIMARY),
                            ft.Text(clean_name, size=16, weight=ft.FontWeight.W_600),
                            *_build_io_pills(rec),
                        ],
                        spacing=8,
                        tight=True,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "上传或直接拖入一张图片，离线重绘为可编辑的 SVG 矢量图（该模型仅接收图片输入）",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.FilledButton(
                        "上传图片开始矢量化",
                        icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                        on_click=self._on_pick_images,
                    ),
                    ft.Row(
                        controls=hint_cards,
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
                        *_build_io_pills(rec),
                    ],
                    spacing=8,
                    tight=True,
                    wrap=True,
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

    def _collect_session_media_gallery(self) -> list[dict[str, Any]]:
        """收集当前会话中所有可预览的图片与 SVG 矢量图，供软件内灯箱多图翻页。"""
        gallery: list[dict[str, Any]] = []
        session = self._current_session()
        for m in session.get("messages") or []:
            if m.get("role") == "user":
                _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
                for ip in m.get("images") or []:
                    if ip and Path(str(ip)).is_file() and Path(str(ip)).suffix.lower() not in _v_exts:
                        gallery.append({
                            "src": str(ip),
                            "path": str(ip),
                            "title": Path(str(ip)).name,
                            "is_svg": str(ip).lower().endswith(".svg"),
                            "svg_code": "",
                            "kind": "upload",
                        })
                ref_list = list(m.get("ref_images") or [])
                init_p = str(m.get("init_image") or "")
                if init_p and init_p not in ref_list:
                    ref_list.insert(0, init_p)
                for r_ip in ref_list:
                    if r_ip and Path(str(r_ip)).is_file():
                        gallery.append({
                            "src": str(r_ip),
                            "path": str(r_ip),
                            "title": f"参考图 · {Path(str(r_ip)).name}",
                            "is_svg": str(r_ip).lower().endswith(".svg"),
                            "svg_code": "",
                            "kind": "init",
                        })
                end_p = str(m.get("end_image") or "")
                if end_p and Path(end_p).is_file():
                    gallery.append({
                        "src": end_p,
                        "path": end_p,
                        "title": f"尾帧图 · {Path(end_p).name}",
                        "is_svg": end_p.lower().endswith(".svg"),
                        "svg_code": "",
                        "kind": "end",
                    })
            else:
                gen_img = str(m.get("image_path") or "")
                if gen_img and Path(gen_img).is_file():
                    gallery.append({
                        "src": gen_img,
                        "path": gen_img,
                        "title": Path(gen_img).name,
                        "subtitle": str(m.get("meta") or ""),
                        "is_svg": False,
                        "svg_code": "",
                        "kind": "generated_image",
                    })
                svg_code = str(m.get("svg_code") or "")
                if svg_code:
                    svg_p = str(m.get("svg_path") or "")
                    preview_src: Any = svg_p if (svg_p and Path(svg_p).is_file()) else svg_code.encode("utf-8")
                    gallery.append({
                        "src": preview_src,
                        "path": svg_p if (svg_p and Path(svg_p).is_file()) else "",
                        "title": Path(svg_p).name if (svg_p and Path(svg_p).is_file()) else "SVG 矢量图",
                        "subtitle": _inspect_svg_preview_meta(svg_code),
                        "is_svg": True,
                        "svg_code": svg_code,
                        "kind": "generated_svg",
                    })
        return gallery

    def _build_lightbox_actions_for_item(self, item: dict[str, Any]) -> list[ft.Control]:
        """根据灯箱当前展示的媒体项动态构建底部操作按钮。"""
        if item.get("is_svg") and item.get("svg_code"):
            svg_code = str(item["svg_code"])
            svg_p = str(item.get("path") or "")
            btns: list[ft.Control] = [
                ft.FilledTonalButton(
                    "保存 SVG",
                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._save_svg_as, s),
                ),
                ft.OutlinedButton(
                    "复制源码",
                    icon=ft.Icons.CONTENT_COPY_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._copy_text, s),
                ),
            ]
            if svg_p and Path(svg_p).is_file():
                btns.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, p=svg_p: reveal_in_file_manager(p),
                    )
                )
            btns.append(
                ft.OutlinedButton(
                    "编辑与压缩",
                    icon=ft.Icons.POLYLINE_OUTLINED,
                    on_click=lambda _, s=svg_code: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "others.svg_tool", text=s)),
                )
            )
            return btns

        p_str = str(item.get("path") or "")
        if not (p_str and Path(p_str).is_file()):
            return []
        btns = [
            ft.FilledTonalButton(
                "作为参考图",
                icon=ft.Icons.BRUSH_OUTLINED,
                on_click=lambda _, p=p_str: self._apply_annotated_image_as_reference(Path(p)),
            ),
            ft.FilledTonalButton(
                "保存图片",
                icon=ft.Icons.SAVE_ALT_ROUNDED,
                on_click=lambda _, p=p_str: self._saved_page.run_task(self._save_generated_image_as, p),
            ),
            ft.OutlinedButton(
                "打开位置",
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                on_click=lambda _, p=p_str: reveal_in_file_manager(p),
            ),
            ft.OutlinedButton(
                "高清放大",
                icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                on_click=lambda _, p=p_str: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "image.enhance", files=[Path(p)])),
            ),
            ft.OutlinedButton(
                "一键抠图",
                icon=ft.Icons.CONTENT_CUT_ROUNDED,
                on_click=lambda _, p=p_str: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "image.background", files=[Path(p)])),
            ),
        ]
        return btns

    def _open_session_image_preview(
        self,
        *,
        path: str = "",
        svg_code: str = "",
        title: str = "",
        start_in_edit_mode: bool = False,
    ) -> None:
        gallery = self._collect_session_media_gallery()
        idx = 0
        matched = False
        for i, item in enumerate(gallery):
            if svg_code and item.get("is_svg") and item.get("svg_code") == svg_code:
                idx = i
                matched = True
                break
            if path and item.get("path") == path:
                idx = i
                matched = True
                break
        annot_dir = self._annotated_refs_dir()
        if matched and gallery:
            cur = gallery[idx]
            open_image_preview(
                self._saved_page,
                cur["src"],
                title=cur["title"],
                subtitle=cur.get("subtitle", ""),
                is_svg=bool(cur.get("is_svg")),
                svg_code=str(cur.get("svg_code") or ""),
                bg_mode="light" if cur.get("is_svg") else "dark",
                gallery=gallery,
                initial_index=idx,
                actions_builder=self._build_lightbox_actions_for_item,
                start_in_edit_mode=start_in_edit_mode,
                on_save_edited=self._apply_annotated_image_as_reference,
                apply_button_label="作为参考图",
                edited_output_dir=annot_dir,
            )
            return
        if svg_code:
            open_svg_preview(
                self._saved_page,
                svg_code,
                svg_path=path,
                title=title or "SVG 矢量预览",
                actions_builder=self._build_lightbox_actions_for_item,
            )
        elif path:
            open_image_preview(
                self._saved_page,
                path,
                title=title or Path(path).name,
                actions_builder=self._build_lightbox_actions_for_item,
                start_in_edit_mode=start_in_edit_mode,
                on_save_edited=self._apply_annotated_image_as_reference,
                apply_button_label="作为参考图",
                edited_output_dir=annot_dir,
            )

    def _open_video_preview(self, video_path: str) -> None:
        open_video_preview(
            self._saved_page,
            video_path,
            title=Path(video_path).name,
            on_open_external=lambda p=video_path: LocalAiEngineService.play_local_media(p),
            actions=[
                ft.OutlinedButton(
                    "打开位置",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda _, p=video_path: reveal_in_file_manager(p),
                ),
                ft.OutlinedButton(
                    "视频插帧",
                    icon=ft.Icons.VIDEO_SETTINGS_OUTLINED,
                    on_click=lambda _, p=video_path: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "video.interpolation", files=[Path(p)])),
                ),
                ft.OutlinedButton(
                    "视频增强",
                    icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                    on_click=lambda _, p=video_path: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "video.enhance", files=[Path(p)])),
                ),
            ],
        )

    def _build_message_bubble(self, msg: dict[str, Any]) -> ft.Control:
        role = msg.get("role", "user")
        if role == "user":
            items: list[ft.Control] = []
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            all_u_media = [p for p in (msg.get("images") or []) if Path(p).is_file()]
            u_vids = [p for p in all_u_media if Path(p).suffix.lower() in _v_exts]
            imgs = [p for p in all_u_media if Path(p).suffix.lower() not in _v_exts]
            if imgs:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=ft.Image(src=ip, width=88, height=88, fit=ft.BoxFit.COVER, border_radius=6),
                                border_radius=6,
                                ink=True,
                                tooltip="点击查看大图",
                                on_click=lambda _, p=ip: self._open_session_image_preview(path=p),
                            )
                            for ip in imgs
                        ],
                        spacing=6,
                        wrap=True,
                    )
                )
            if u_vids:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=status_pill(f"视频: {Path(vp).name}", tone="info"),
                                ink=True,
                                border_radius=12,
                                tooltip="点击在软件内预览视频",
                                on_click=lambda _, p=vp: self._open_video_preview(p),
                            )
                            for vp in u_vids
                        ],
                        spacing=4,
                        wrap=True,
                    )
                )
            u_auds = msg.get("audios") or []
            if u_auds:
                items.append(
                    ft.Row(
                        [status_pill(f"语音: {Path(ap).name}", tone="info") for ap in u_auds],
                        spacing=4,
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
            ref_list = [p for p in (msg.get("ref_images") or []) if p and Path(p).is_file()]
            if not ref_list and msg.get("init_image") and Path(msg["init_image"]).is_file():
                ref_list = [str(msg["init_image"])]
            end_img_p = str(msg.get("end_image") or "")
            has_end_f = bool(end_img_p and Path(end_img_p).is_file())
            if ref_list or has_end_f:
                ref_ctrls: list[ft.Control] = []
                for r_i, rp in enumerate(ref_list):
                    ref_ctrls.append(
                        ft.Container(
                            content=ft.Image(src=rp, width=68, height=68, fit=ft.BoxFit.COVER, border_radius=6),
                            border_radius=6,
                            ink=True,
                            tooltip="点击查看参考图大图",
                            on_click=lambda _, p=rp: self._open_session_image_preview(path=p),
                        )
                    )
                if has_end_f:
                    ref_ctrls.append(status_pill("首帧 → 尾帧" if ref_list else "尾帧图", tone="warn"))
                    ref_ctrls.append(
                        ft.Container(
                            content=ft.Image(src=end_img_p, width=68, height=68, fit=ft.BoxFit.COVER, border_radius=6),
                            border_radius=6,
                            ink=True,
                            tooltip="点击查看尾帧图大图",
                            on_click=lambda _, p=end_img_p: self._open_session_image_preview(path=p),
                        )
                    )
                else:
                    ref_ctrls.append(status_pill(f"参考图 ×{len(ref_list)}" if len(ref_list) > 1 else "参考图", tone="warn"))
                items.append(ft.Row(ref_ctrls, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER))
            ref_vids = [p for p in (msg.get("ref_videos") or []) if p]
            if ref_vids:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=status_pill(f"参考视频: {Path(vp).name}", tone="warn"),
                                ink=Path(vp).is_file(),
                                border_radius=12,
                                tooltip="点击在软件内预览参考视频" if Path(vp).is_file() else None,
                                on_click=(lambda _, p=vp: self._open_video_preview(p)) if Path(vp).is_file() else None,
                            )
                            for vp in ref_vids
                        ],
                        spacing=4,
                        wrap=True,
                    )
                )
            ref_auds = list(msg.get("ref_audios") or [])
            if msg.get("speaker_audio"):
                ref_auds.append(str(msg["speaker_audio"]))
            if ref_auds:
                items.append(
                    ft.Row(
                        [status_pill(f"参考音频: {Path(ap).name}", tone="ok") for ap in ref_auds],
                        spacing=4,
                        wrap=True,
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

        agent_steps = list(msg.get("agent_steps") or [])
        if agent_steps:
            step_rows: list[ft.Control] = [self._build_agent_step_row(st) for st in agent_steps]
            steps_body = ft.Container(
                content=ft.Column(step_rows, spacing=3, tight=True),
                border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
                padding=ft.Padding.only(left=10, top=4, bottom=4),
                visible=bool(msg.get("_steps_open", False)),
            )

            def _toggle_steps(_e, box=steps_body, m=msg) -> None:
                box.visible = not box.visible
                m["_steps_open"] = box.visible
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        ft.Container(
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.CONSTRUCTION_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text(f"已执行 {len(agent_steps)} 步工具调用", size=11, color=ft.Colors.PRIMARY),
                                    ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_steps,
                        ),
                        steps_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        svg_code = str(msg.get("svg_code") or "")
        ans_txt = str(msg.get("content") or "")
        display_ans_txt = _strip_svg_block_from_markdown(ans_txt, svg_code) if svg_code else ans_txt
        if display_ans_txt:
            body_items.append(
                ft.Markdown(
                    display_ans_txt,
                    selectable=True,
                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                    code_theme=ft.MarkdownCodeTheme.ATOM_ONE_DARK if self._is_dark_mode() else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT,
                )
            )
        if msg.get("svg_truncated") and not svg_code:
            body_items.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.TERTIARY),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=ft.Colors.TERTIARY),
                            ft.Text(
                                "本次生成的 SVG 未完整闭合 </svg>（可能达到输出长度上限或提前停止），请确认左下角输出长度为「不限」后重试。",
                                size=11,
                                color=ft.Colors.ON_SURFACE,
                                expand=True,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        gen_img = str(msg.get("image_path") or "")
        if gen_img and Path(gen_img).is_file():
            body_items.append(
                ft.Column(
                    controls=[
                        wrap_preview_trigger(
                            ft.Image(src=gen_img, height=290, fit=ft.BoxFit.CONTAIN, border_radius=8),
                            on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p),
                            badge_text="查看大图",
                            tooltip="点击在软件内全屏查看大图（支持滚轮缩放、旋转与画布切换）",
                        ),
                        ft.Row(
                            controls=[
                                ft.FilledTonalButton(
                                    "大图预览",
                                    icon=ft.Icons.ZOOM_IN_ROUNDED,
                                    on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p),
                                ),
                                ft.FilledTonalButton(
                                    "圈选标注",
                                    icon=ft.Icons.DRAW_OUTLINED,
                                    on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p, start_in_edit_mode=True),
                                ),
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
                    wrap_preview_trigger(
                        ft.Image(src=preview_img_src, height=185, fit=ft.BoxFit.CONTAIN, border_radius=8),
                        on_click=lambda _, p=gen_vid: self._open_video_preview(p),
                        badge_text="软件内播放",
                        badge_icon=ft.Icons.PLAY_CIRCLE_FILLED_ROUNDED,
                        tooltip="点击在软件内直接播放与逐帧预览",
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
                                            ft.Text("视频已生成完毕，可直接在软件内预览、使用系统播放器有声播放，或流转至插帧与超分增强", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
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
                                        "软件内预览",
                                        icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                                        on_click=lambda _, p=gen_vid: self._open_video_preview(p),
                                    ),
                                    ft.OutlinedButton(
                                        "系统播放",
                                        icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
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
            aud_p = Path(gen_aud)
            aud_kind = str(msg.get("audio_kind") or "语音合成")
            dur_s = msg.get("duration_s") or 0
            sr = int(msg.get("sample_rate") or 24000)
            ch_num = int(msg.get("channels") or 0)
            ext_up = aud_p.suffix.lstrip(".").upper() or "WAV"
            sr_khz = f"{sr / 1000.0:g} kHz"
            meta_parts: list[str] = []
            if dur_s:
                meta_parts.append(f"时长 {dur_s} 秒")
            meta_parts.append(sr_khz)
            if ch_num == 2:
                meta_parts.append("立体声")
            elif ch_num == 1:
                meta_parts.append("单声道")
            meta_parts.append(f"无损 {ext_up}" if ext_up in ("WAV", "FLAC") else ext_up)
            aud_meta = " · ".join(meta_parts) if meta_parts else aud_p.name
            body_items.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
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
                                                    ft.Text(aud_p.name, size=13, weight=ft.FontWeight.W_600),
                                                    status_pill(aud_kind, tone="ok" if "克隆" in aud_kind else "info"),
                                                ],
                                                spacing=6,
                                            ),
                                            ft.Text(aud_meta, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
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
                                        "播放试听",
                                        icon=ft.Icons.VOLUME_UP_ROUNDED,
                                        on_click=lambda _, p=gen_aud: LocalAiEngineService.play_local_media(p),
                                    ),
                                    ft.OutlinedButton(
                                        "保存音频",
                                        icon=ft.Icons.SAVE_ALT_ROUNDED,
                                        on_click=lambda _, p=gen_aud: self._saved_page.run_task(self._save_generated_audio_as, p),
                                    ),
                                    ft.OutlinedButton(
                                        "打开位置",
                                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                        on_click=lambda _, p=gen_aud: reveal_in_file_manager(p),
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

        agent_files = [str(fp) for fp in (msg.get("agent_files") or []) if fp and Path(str(fp)).is_file()]
        if agent_files:
            file_cards: list[ft.Control] = []
            for fp in agent_files[:8]:
                p_obj = Path(fp)
                try:
                    sz_str = _fmt_size(p_obj.stat().st_size)
                except OSError:
                    sz_str = ""
                file_row_btns: list[ft.Control] = []
                if p_obj.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".mp4", ".mov", ".mkv", ".webm", ".avi"}:
                    file_row_btns.append(
                        ft.FilledTonalButton(
                            "预览",
                            icon=ft.Icons.VISIBILITY_OUTLINED,
                            on_click=lambda _, path_s=fp: open_media_preview(
                                self._saved_page,
                                path_s,
                                on_open_external=(lambda p=path_s: LocalAiEngineService.play_local_media(p))
                                if Path(path_s).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"}
                                else None,
                            ),
                        )
                    )
                file_row_btns.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, path_s=fp: reveal_in_file_manager(path_s),
                    )
                )
                file_cards.append(
                    ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        content=ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INSERT_DRIVE_FILE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                                ft.Column(
                                    [
                                        ft.Text(p_obj.name, size=12, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(f"{sz_str} · {p_obj.parent}" if sz_str else str(p_obj.parent), size=10, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ],
                                    spacing=1,
                                    tight=True,
                                    expand=True,
                                ),
                                *file_row_btns,
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            body_items.append(ft.Column(file_cards, spacing=5, tight=True))

        if svg_code:
            svg_path = str(msg.get("svg_path") or "")
            if not (svg_path and Path(svg_path).is_file()):
                try:
                    svg_path = self.engine_service.save_svg_artifact(svg_code)
                    if svg_path:
                        msg["svg_path"] = svg_path
                except Exception:
                    svg_path = ""
            preview_src: Any = svg_path if (svg_path and Path(svg_path).is_file()) else svg_code.encode("utf-8")
            svg_meta_txt = _inspect_svg_preview_meta(svg_code)

            svg_src_body = ft.Container(
                content=ft.Text(
                    svg_code if len(svg_code) <= 12000 else (svg_code[:12000] + "\n…（源码较长，已截断预览，请点击「复制源码」或「保存 SVG」获取完整内容）"),
                    size=11,
                    font_family=MONO_FONT_FAMILY,
                    selectable=True,
                    color=ft.Colors.ON_SURFACE,
                ),
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=6,
                padding=8,
                visible=bool(msg.get("_svg_src_open", False)),
            )

            def _toggle_svg_src(_e, box=svg_src_body, m=msg) -> None:
                box.visible = not box.visible
                m["_svg_src_open"] = box.visible
                self._safe_update(box)

            svg_actions: list[ft.Control] = [
                ft.FilledTonalButton(
                    "大图预览",
                    icon=ft.Icons.ZOOM_IN_ROUNDED,
                    on_click=lambda _, s=svg_code, p=svg_path: self._open_session_image_preview(path=p, svg_code=s),
                ),
                ft.FilledTonalButton(
                    "保存 SVG",
                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._save_svg_as, s),
                ),
                ft.OutlinedButton(
                    "复制源码",
                    icon=ft.Icons.CONTENT_COPY_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._copy_text, s),
                ),
            ]
            if svg_path and Path(svg_path).is_file():
                svg_actions.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, p=svg_path: reveal_in_file_manager(p),
                    )
                )
            svg_actions.append(
                ft.OutlinedButton(
                    "编辑与压缩",
                    icon=ft.Icons.POLYLINE_OUTLINED,
                    on_click=lambda _, s=svg_code: send_to_tool(self._saved_page, "others.svg_tool", text=s),
                )
            )

            body_items.append(
                ft.Column(
                    controls=[
                        wrap_preview_trigger(
                            ft.Image(
                                src=preview_src,
                                width=300,
                                height=300,
                                fit=ft.BoxFit.CONTAIN,
                                error_content=ft.Column(
                                    [
                                        ft.Icon(ft.Icons.POLYLINE_OUTLINED, size=30, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ft.Text(
                                            "当前 SVG 含扩展滤镜或复杂语法，请点击下方「保存 SVG」在浏览器查看",
                                            size=11,
                                            color=ft.Colors.ON_SURFACE_VARIANT,
                                            text_align=ft.TextAlign.CENTER,
                                        ),
                                    ],
                                    spacing=6,
                                    tight=True,
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            ),
                            on_click=lambda _, s=svg_code, p=svg_path: self._open_session_image_preview(path=p, svg_code=s),
                            badge_text="矢量放大",
                            tooltip="点击在软件内全屏预览 SVG（支持 12 倍无损缩放、切换画布背景与查看源码）",
                            bgcolor="#FFFFFF",
                            padding=10,
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Row(
                            controls=[
                                status_pill("SVG 矢量图", tone="ok"),
                                ft.Text(svg_meta_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ft.Container(expand=True),
                                ft.Container(
                                    content=ft.Row(
                                        [
                                            ft.Icon(ft.Icons.CODE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                            ft.Text(f"查看源码 ({len(svg_code):,} 字符)", size=11, color=ft.Colors.PRIMARY),
                                        ],
                                        spacing=4,
                                        tight=True,
                                    ),
                                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                                    border_radius=6,
                                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                                    ink=True,
                                    on_click=_toggle_svg_src,
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        svg_src_body,
                        ft.Row(
                            controls=svg_actions,
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                )
            )

        if display_ans_txt:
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

    @staticmethod
    def _build_agent_step_row(st: dict[str, Any]) -> ft.Control:
        status = str(st.get("status") or "ok")
        icon_map = {
            "ok": (ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, ft.Colors.PRIMARY),
            "running": (ft.Icons.SYNC_ROUNDED, ft.Colors.PRIMARY),
            "waiting_confirm": (ft.Icons.SHIELD_OUTLINED, ft.Colors.TERTIARY),
            "skipped": (ft.Icons.SKIP_NEXT_ROUNDED, ft.Colors.ON_SURFACE_VARIANT),
            "denied": (ft.Icons.BLOCK_ROUNDED, ft.Colors.ERROR),
            "error": (ft.Icons.ERROR_OUTLINE_ROUNDED, ft.Colors.ERROR),
        }
        ic, ic_color = icon_map.get(status, (ft.Icons.CIRCLE_OUTLINED, ft.Colors.ON_SURFACE_VARIANT))
        step_no = st.get("step") or 1
        label = str(st.get("label") or st.get("tool") or "")
        detail = str(st.get("detail") or "").strip()
        elapsed = st.get("elapsed_s")
        tail = f" · {detail}" if detail else ""
        if elapsed:
            tail += f" ({elapsed}s)"
        return ft.Row(
            controls=[
                ft.Icon(ic, size=13, color=ic_color),
                ft.Text(
                    f"[{step_no}] {label}{tail}",
                    size=11,
                    color=ft.Colors.ON_SURFACE if status in ("running", "waiting_confirm") else ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ],
            spacing=5,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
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

    async def _save_generated_audio_as(self, src_path: str) -> None:
        src = Path(src_path)
        if not src.is_file():
            return
        ext = src.suffix.lstrip(".").lower() or "wav"
        dst = await save_file(
            self._saved_page,
            dialog_title="保存生成的音频",
            file_name=src.name,
            allowed_extensions=[ext],
        )
        if dst:
            out = Path(dst if dst.lower().endswith(f".{ext}") else f"{dst}.{ext}")
            shutil.copy2(src, out)
            self._toast(f"已保存至 {out}")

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
        self.agent_harness.broker.cancel_session(self._current_session_id)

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
        ref_pol = self._active_reference_policy(rec)
        is_img2svg = is_image_to_svg_model(rec)
        if is_img2svg and not self._pending_images:
            self._toast("该模型为「图转矢量 SVG」专用视觉模型，请先上传或拖入一张图片", error=True)
            if self._saved_page:
                self._saved_page.run_task(self._on_pick_images)
            return
        if cap == "video_gen" and ref_pol.get("supports_end_image") and self._pending_end_image and not self._pending_ref_images:
            self._toast("已选择尾帧图，请同时补充「首帧图」以完成首尾双帧过渡视频生成", error=True)
            return
        if not text and not self._pending_images and not self._pending_audios and not self._pending_docs:
            return

        ref_imgs_for_run = list(self._pending_ref_images) if cap in ("image_gen", "video_gen") else []
        end_img_for_run = self._pending_end_image if (cap == "video_gen" and ref_pol.get("supports_end_image")) else ""
        ref_vids_for_run = list(self._pending_ref_videos) if cap == "video_gen" else []
        ref_auds_for_run = list(self._pending_ref_audios) if cap == "video_gen" else []
        img_res_sel_for_run = str(self.aspect_dropdown.value or "768x768").strip()
        vid_res_sel_for_run = str(self.video_aspect_dropdown.value or "480x272").strip()
        vid_dur_sel_for_run = str(self.video_frames_dropdown.value or "1.0").strip()

        user_msg: dict[str, Any] = {
            "role": "user",
            "content": (text or "转为 SVG 矢量图") if is_img2svg else text,
            "images": list(self._pending_images),
            "audios": [] if is_img2svg else list(self._pending_audios),
            "docs": [] if is_img2svg else list(self._pending_docs),
            "init_image": ref_imgs_for_run[0] if ref_imgs_for_run else "",
            "ref_images": ref_imgs_for_run,
            "end_image": end_img_for_run,
            "ref_videos": ref_vids_for_run,
            "ref_audios": ref_auds_for_run,
        }
        if cap == "tts" and self._pending_speaker_audio:
            user_msg["speaker_audio"] = Path(self._pending_speaker_audio).name

        self.prompt_input.value = ""
        self._pending_images.clear()
        self._pending_audios.clear()
        self._pending_docs.clear()
        speaker_for_run = self._pending_speaker_audio
        speaker_txt_for_run = (self.tts_ref_text_tf.value or "").strip()
        self._pending_ref_images.clear()
        self._pending_end_image = ""
        self._pending_ref_videos.clear()
        self._pending_ref_audios.clear()
        self._render_attachments_bar()

        session = self._current_session()
        session["model_id"] = str(rec["id"])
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
        loaded_now = self.engine_service.loaded_model
        is_warm_chat = (
            cap not in ("image_gen", "video_gen", "tts", "music_gen")
            and self.engine_service.is_llama_running
            and loaded_now is not None
            and loaded_now.get("id") == rec.get("id")
        )
        if is_warm_chat:
            init_status = (
                "正在编码图片并绘制矢量路径…"
                if is_img2svg
                else ("正在思考…" if self._enable_thinking else "正在回复…")
            )
        elif cap in ("image_gen", "video_gen", "tts", "music_gen"):
            init_status = "正在准备生成环境…"
        else:
            init_status = "首次加载模型至内存…"

        live_status_txt = ft.Text(init_status, size=11, color=ft.Colors.PRIMARY)
        live_think_txt = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
        live_think_box = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.PSYCHOLOGY_OUTLINED, size=13, color=ft.Colors.PRIMARY),
                            ft.Text("思考过程（实时）", size=11, color=ft.Colors.PRIMARY),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    live_think_txt,
                ],
                spacing=4,
                tight=True,
            ),
            border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
            padding=ft.Padding.only(left=10, top=2, bottom=2),
            visible=False,
        )
        live_ans_md = ft.Markdown(
            "",
            visible=False,
            selectable=True,
            extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
            code_theme=ft.MarkdownCodeTheme.ATOM_ONE_DARK if self._is_dark_mode() else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT,
        )
        live_prog = ft.ProgressBar(value=None, height=4, border_radius=2, visible=not is_warm_chat)
        live_steps_col = ft.Column(spacing=3, tight=True, visible=False)
        live_confirm_box = ft.Container(visible=False)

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
                    live_steps_col,
                    live_confirm_box,
                    live_think_box,
                    live_ans_md,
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
        self._active_live_state = {
            "session_id": session["id"],
            "card": live_card,
        }
        self._render_current_conversation()
        self._safe_update()

        def _parse_aligned_dim(raw_s: str, fallback: int, max_dim: int) -> int:
            try:
                v = int(float((raw_s or "").strip()))
            except ValueError:
                v = fallback
            return max(128, min(max_dim, int(round(v / 16.0)) * 16))

        if cap == "image_gen":
            res_sel = img_res_sel_for_run
            if res_sel == "auto":
                img_w, img_h = 0, 0
            elif res_sel == "custom":
                img_w = _parse_aligned_dim(self.img_custom_w_tf.value, 1024, 2560)
                img_h = _parse_aligned_dim(self.img_custom_h_tf.value, 1024, 2560)
            else:
                w_str, h_str = res_sel.split("x", 1)
                img_w, img_h = int(w_str), int(h_str)
            st_sel = str(self.steps_dropdown.value or "8").strip()
            if st_sel == "custom":
                try:
                    steps_val = max(1, min(150, int((self.img_custom_steps_tf.value or "25").strip())))
                except ValueError:
                    steps_val = 25
            else:
                steps_val = int(st_sel)
            try:
                strength_val = max(0.05, min(1.0, float(self.img_strength_dropdown.value or "0.72")))
            except ValueError:
                strength_val = 0.72
            threading.Thread(
                target=self._run_image_gen_worker,
                args=(rec, session, text, img_w, img_h, steps_val, ref_imgs_for_run, strength_val, cancel_ev, live_status_txt, live_prog),
                daemon=True,
                name="local-ai-imggen",
            ).start()
        elif cap == "video_gen":
            vres_sel = vid_res_sel_for_run
            strict_vid_src = False
            if vres_sel == "auto":
                vid_w, vid_h = 0, 0
            elif vres_sel == "match_source":
                vid_w, vid_h = 0, 0
                strict_vid_src = True
            elif vres_sel == "custom":
                vid_w = _parse_aligned_dim(self.vid_custom_w_tf.value, 832, 1920)
                vid_h = _parse_aligned_dim(self.vid_custom_h_tf.value, 480, 1920)
            else:
                vw_str, vh_str = vres_sel.split("x", 1)
                vid_w, vid_h = int(vw_str), int(vh_str)
            dur_sel = vid_dur_sel_for_run
            if dur_sel == "auto":
                v_sec = 0.0
                v_frames = 0
            elif dur_sel == "custom":
                try:
                    v_sec = min(max(float((self.video_custom_sec_tf.value or "2.0").strip()), 0.3), 12.0)
                except ValueError:
                    v_sec = 2.0
                v_frames = 0
            else:
                try:
                    num_v = float(dur_sel)
                except ValueError:
                    num_v = 1.0
                # 兼容按秒数 (<=8.0 或含小数点) 与旧版按帧数 (>=9 且无小数点) 两种格式
                if "." in dur_sel or num_v <= 8.0:
                    v_sec = max(0.3, num_v)
                    v_frames = 0
                else:
                    v_sec = 0.0
                    v_frames = int(num_v)
            v_steps = int(self.video_steps_dropdown.value or "15")
            threading.Thread(
                target=self._run_video_gen_worker,
                args=(
                    rec, session, text, vid_w, vid_h, v_sec, v_frames, v_steps,
                    ref_imgs_for_run, end_img_for_run, ref_vids_for_run, ref_auds_for_run,
                    cancel_ev, live_status_txt, live_prog, strict_vid_src,
                ),
                daemon=True,
                name="local-ai-vidgen",
            ).start()
        elif cap in ("tts", "music_gen"):
            voice_val = (self.tts_voice_tf.value or "").strip()
            lang_val = str(self.tts_lang_dropdown.value or "")
            mtags_val = (self.music_tags_tf.value or "").strip()
            if cap == "music_gen":
                sr_sel = str(self.music_sr_dropdown.value or "0").strip()
                custom_sr_raw = (self.music_custom_sr_tf.value or "48000").strip()
                aud_fmt = str(self.music_format_dropdown.value or "wav").strip()
                try:
                    aud_ch = int(self.music_channels_dropdown.value or "0")
                except ValueError:
                    aud_ch = 0
                aud_spd = 1.0
                mdur_sel = str(self.music_dur_dropdown.value or "15").strip()
                if mdur_sel == "custom":
                    try:
                        aud_dur_sec = max(3.0, min(180.0, float((self.music_custom_dur_tf.value or "20").strip())))
                    except ValueError:
                        aud_dur_sec = 20.0
                else:
                    try:
                        aud_dur_sec = max(3.0, min(180.0, float(mdur_sel)))
                    except ValueError:
                        aud_dur_sec = 15.0
            else:
                sr_sel = str(self.tts_sr_dropdown.value or "0").strip()
                custom_sr_raw = (self.tts_custom_sr_tf.value or "32000").strip()
                aud_fmt = str(self.tts_format_dropdown.value or "wav").strip()
                aud_ch = 0
                aud_dur_sec = 0.0
                spd_sel = str(self.tts_speed_dropdown.value or "1.0").strip()
                if spd_sel == "custom":
                    try:
                        aud_spd = max(0.5, min(2.0, float((self.tts_custom_speed_tf.value or "1.1").strip())))
                    except ValueError:
                        aud_spd = 1.0
                else:
                    try:
                        aud_spd = max(0.5, min(2.0, float(spd_sel)))
                    except ValueError:
                        aud_spd = 1.0

            if sr_sel == "custom":
                try:
                    aud_sr = max(8000, min(192000, int(float(custom_sr_raw))))
                except ValueError:
                    aud_sr = 44100
            else:
                try:
                    aud_sr = int(sr_sel)
                except ValueError:
                    aud_sr = 0

            threading.Thread(
                target=self._run_audio_gen_worker,
                args=(
                    rec,
                    session,
                    text,
                    voice_val,
                    lang_val,
                    speaker_for_run,
                    speaker_txt_for_run,
                    mtags_val,
                    aud_dur_sec,
                    aud_sr,
                    aud_fmt,
                    aud_ch,
                    aud_spd,
                    cancel_ev,
                    live_status_txt,
                    live_prog,
                ),
                daemon=True,
                name="local-ai-audiogen",
            ).start()
        else:
            if is_img2svg:
                # Unlimited-SVG 为纯图转矢量视觉模型，chat_template 无 role 分隔符，严格单轮仅发当前带图消息
                history_wire = [user_msg]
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
                args=(
                    rec,
                    session,
                    history_wire,
                    cancel_ev,
                    live_status_txt,
                    live_think_box,
                    live_think_txt,
                    live_ans_md,
                    live_prog,
                    live_steps_col,
                    live_confirm_box,
                ),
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
        live_think_box: ft.Container,
        live_think_txt: ft.Text,
        live_ans_md: ft.Markdown,
        live_prog: ft.ProgressBar,
        live_steps_col: Optional[ft.Column] = None,
        live_confirm_box: Optional[ft.Container] = None,
    ) -> None:
        t_start = time.perf_counter()
        last_ui_push = 0.0
        saw_first_ans = False
        web_sources: list[dict[str, str]] = []
        is_img2svg = is_image_to_svg_model(rec)
        try:
            def _on_env_prog(ratio: float, msg_txt: str) -> None:
                live_prog.visible = True
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            if (not is_img2svg) and self._enable_web_search and wire_messages and wire_messages[-1].get("role") == "user":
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
                live_prog.visible = True
                live_prog.value = None
                live_status_txt.value = "首次加载模型至内存，请稍候…"
                self._safe_update(self.messages_col)
                self.engine_service.load_model(rec)
                self._refresh_top_status()
                self._safe_update()

            live_prog.visible = False
            live_status_txt.value = (
                "正在编码 2048×2048 图片并绘制矢量路径…"
                if is_img2svg
                else ("正在思考…" if self._enable_thinking else "正在回复…")
            )
            self._safe_update(self.messages_col)

            def _clean_live_preview_text(raw_ans: str) -> str:
                if not raw_ans:
                    return ""
                s = re.sub(r"<tool_call>.*?</tool_call>", "", raw_ans, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<tool_call>.*$", "", s, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<\s*[\uff5c|][^<>\n]{1,60}[\uff5c|].*$", "", s, flags=re.DOTALL)
                return s.strip()

            def _on_chunk(pkt: dict[str, Any]) -> None:
                nonlocal last_ui_push, saw_first_ans
                th = pkt.get("thinking") or ""
                ans = _clean_live_preview_text(pkt.get("answer") or "")
                tps = pkt.get("tps") or 0
                now = time.monotonic()
                is_milestone = (last_ui_push == 0.0) or (bool(ans) and not saw_first_ans)
                if not is_milestone and (now - last_ui_push) < (0.12 if is_img2svg else 0.045):
                    return
                last_ui_push = now
                if th and not is_img2svg:
                    live_think_box.visible = True
                    live_think_txt.value = f"…{th[-600:]}" if len(th) > 600 else th
                if ans:
                    saw_first_ans = True
                    live_ans_md.visible = True
                    if is_img2svg:
                        tail = ans[-900:] if len(ans) > 900 else ans
                        prefix = "<!-- 实时生成中，完成后自动渲染矢量预览 -->\n" if len(ans) > 900 else ""
                        live_ans_md.value = f"```xml\n{prefix}{tail}\n```"
                    else:
                        live_ans_md.value = ans
                spd_txt = f" · {tps} 字/秒" if tps else ""
                if is_img2svg:
                    live_status_txt.value = (
                        f"正在绘制矢量路径 · 已输出 {len(ans):,} 字符{spd_txt}"
                        if ans
                        else "正在编码图片并准备矢量输出…"
                    )
                else:
                    live_status_txt.value = ("正在输出…" if ans else "正在思考…") + spd_txt
                self._safe_update(self.messages_col)

            def _on_step_event(evt: dict[str, Any]) -> None:
                nonlocal saw_first_ans
                if live_steps_col is None:
                    return
                steps_list = list(evt.get("steps") or [])
                cur_step = evt.get("step") or {}
                live_steps_col.controls = [self._build_agent_step_row(st) for st in steps_list]
                live_steps_col.visible = bool(steps_list)
                ev_type = str(evt.get("type") or "")
                if ev_type in ("step_start", "step_running"):
                    saw_first_ans = False
                    live_ans_md.value = ""
                    live_ans_md.visible = False
                    live_status_txt.value = f"执行步骤 {cur_step.get('step', 1)} · {cur_step.get('label', '')}…"
                elif ev_type == "step_waiting":
                    live_status_txt.value = "等待安全确认…"
                elif ev_type == "step_done":
                    live_status_txt.value = "正在汇总工具结果…"
                self._safe_update(self.messages_col)

            def _on_confirm_request(ticket: ConfirmationTicket) -> None:
                if live_confirm_box is None:
                    self.agent_harness.broker.resolve(ticket.ticket_id, "deny")
                    return

                def _resolve_ticket(verdict: str) -> None:
                    live_confirm_box.visible = False
                    live_confirm_box.content = None
                    self.agent_harness.broker.resolve(ticket.ticket_id, verdict)
                    self._safe_update(self.messages_col)

                action_btns: list[ft.Control] = [
                    ft.FilledButton(
                        "允许执行",
                        icon=ft.Icons.CHECK_ROUNDED,
                        on_click=lambda _: _resolve_ticket("allow_once"),
                    ),
                ]
                if ticket.category_key:
                    action_btns.append(
                        ft.OutlinedButton(
                            "本会话自动允许此类",
                            icon=ft.Icons.DONE_ALL_ROUNDED,
                            on_click=lambda _: _resolve_ticket("allow_session"),
                        )
                    )
                action_btns.append(
                    ft.TextButton(
                        "拒绝",
                        icon=ft.Icons.CLOSE_ROUNDED,
                        on_click=lambda _: _resolve_ticket("deny"),
                    )
                )

                live_confirm_box.content = ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.TERTIARY),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                [
                                    ft.Icon(ft.Icons.SHIELD_OUTLINED, size=16, color=ft.Colors.TERTIARY),
                                    ft.Text(f"安全确认 · {ticket.risk_label}", size=12, weight=ft.FontWeight.W_600),
                                ],
                                spacing=6,
                            ),
                            ft.Text(ticket.summary, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Container(
                                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                                border_radius=6,
                                padding=8,
                                content=ft.Text(
                                    ticket.preview or "(无附加参数)",
                                    size=11,
                                    font_family=MONO_FONT_FAMILY,
                                    selectable=True,
                                ),
                            ),
                            ft.Row(
                                controls=action_btns,
                                spacing=8,
                                run_spacing=6,
                                wrap=True,
                            ),
                        ],
                        spacing=6,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                )
                live_confirm_box.visible = True
                self._safe_update(self.messages_col)

            lp_cur = self.engine_service.get_launch_params(rec["id"])
            eff_max_tok = self._effective_max_tokens_for_model(rec)
            if str(rec.get("capability") or "chat") != "svg":
                res = self.agent_harness.run_turn(
                    wire_messages,
                    session_id=str(session.get("id") or "default"),
                    temperature=float(lp_cur.get("temperature", 0.7)),
                    max_tokens=eff_max_tok,
                    enable_thinking=self._enable_thinking,
                    cancel_event=cancel_ev,
                    on_chunk=_on_chunk,
                    on_step_event=_on_step_event,
                    on_confirm_request=_on_confirm_request,
                )
            else:
                if is_img2svg:
                    try:
                        svg_temp = float(self.svg_temp_dropdown.value or "0.0")
                    except (TypeError, ValueError):
                        svg_temp = 0.0
                else:
                    svg_temp = float(lp_cur.get("temperature", 0.7))
                res = self.engine_service.stream_chat_completion(
                    wire_messages,
                    temperature=svg_temp,
                    max_tokens=eff_max_tok,
                    enable_thinking=False if is_img2svg else self._enable_thinking,
                    cancel_event=cancel_ev,
                    on_chunk=_on_chunk,
                )

            elapsed_s = round(time.perf_counter() - t_start, 1)
            ans_final = res["answer"] or ("*(已停止生成)*" if cancel_ev.is_set() else "")
            svg_final = str(res.get("svg_code") or "")
            svg_saved_path = ""
            if svg_final:
                try:
                    svg_saved_path = self.engine_service.save_svg_artifact(svg_final)
                except Exception:
                    svg_saved_path = ""
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "thinking": res["thinking"],
                "content": ans_final,
                "svg_code": svg_final,
                "svg_path": svg_saved_path,
                "svg_truncated": bool(is_img2svg and not svg_final and "<svg" in ans_final.lower()),
                "sources": web_sources,
                "metrics": f"用时 {elapsed_s} 秒",
            }
            if res.get("agent_steps"):
                assistant_msg["agent_steps"] = list(res["agent_steps"])
            harvested = res.get("artifacts") or {}
            extra_files: list[str] = []
            imgs = list(harvested.get("images") or [])
            vids = list(harvested.get("videos") or [])
            auds = list(harvested.get("audios") or [])
            if imgs:
                assistant_msg["image_path"] = imgs[0]
                extra_files.extend(imgs[1:])
            if vids:
                assistant_msg["video_path"] = vids[0]
                extra_files.extend(vids[1:])
            if auds:
                assistant_msg["audio_path"] = auds[0]
                assistant_msg["audio_kind"] = "工具产出音频"
                extra_files.extend(auds[1:])
            extra_files.extend(list(harvested.get("files") or []))
            if extra_files:
                assistant_msg["agent_files"] = extra_files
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
            self._active_live_state = None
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
        ref_imgs: list[str],
        strength: float,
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
            live_status_txt.value = "正在规整参考素材并绘制画面…" if ref_imgs else "正在绘制画面…"
            self._safe_update(self.messages_col)

            def _on_draw_prog(ratio: float, raw_msg: str) -> None:
                pct = int(max(2.0, min(98.0, ratio * 100.0)))
                live_prog.value = ratio
                live_status_txt.value = (raw_msg or "").strip() or f"正在绘制画面（{pct}%）…"
                self._safe_update(self.messages_col)

            res = self.engine_service.generate_image(
                rec,
                prompt,
                width=width,
                height=height,
                steps=steps,
                seed=-1,
                init_image=Path(ref_imgs[0]) if len(ref_imgs) == 1 else None,
                ref_images=[Path(p) for p in ref_imgs] if ref_imgs else None,
                strength=strength,
                cancel_event=cancel_ev,
                on_progress=_on_draw_prog,
            )
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "image_path": res["image_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒 · {res['width']}×{res['height']} · {res['steps']}步",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消绘画)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"绘画未能完成：{exc}"})
        finally:
            self._active_live_state = None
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
        duration_sec: float,
        frames: int,
        steps: int,
        ref_imgs: list[str],
        end_img: str,
        ref_vids: list[str],
        ref_auds: list[str],
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
        strict_source_size: bool = False,
    ) -> None:
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("sd_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            live_prog.value = 0.08
            live_status_txt.value = "正在规整参考素材并合成动态视频画面（运算量较大，请稍候）…"
            self._safe_update(self.messages_col)

            pol = self._active_reference_policy(rec)
            v_mode = str(pol.get("mode") or "")
            res = self.engine_service.generate_video(
                rec,
                prompt,
                width=width,
                height=height,
                duration_seconds=duration_sec,
                video_frames=frames,
                steps=steps,
                init_image=(Path(ref_imgs[0]) if (ref_imgs and v_mode != "ref2va") else None),
                end_image=(Path(end_img) if end_img else None),
                ref_images=([Path(p) for p in ref_imgs] if (ref_imgs and v_mode == "ref2va") else None),
                ref_videos=([Path(p) for p in ref_vids] if (ref_vids and v_mode == "ref2va") else None),
                ref_audios=([Path(p) for p in ref_auds] if (ref_auds and v_mode == "ref2va") else None),
                driving_audio=(Path(ref_auds[0]) if (ref_auds and v_mode == "speech_to_video") else None),
                control_video=(Path(ref_vids[0]) if (ref_vids and v_mode == "control_video") else None),
                strict_source_size=strict_source_size,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            out_dur = res.get("duration_s") or round(int(res.get("frames", 17)) / 16.0, 1)
            out_frames = res.get("frames", frames or 17)
            out_fps = res.get("fps", 16)
            out_w = res.get("width", width)
            out_h = res.get("height", height)
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "video_path": res["video_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒 · {out_w}×{out_h} · {out_dur}秒 ({out_frames}帧·{out_fps}fps)",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消视频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"视频生成未完成：{exc}"})
        finally:
            self._active_live_state = None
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
        duration_sec: float,
        target_sr: int,
        audio_fmt: str,
        channels: int,
        speed: float,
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
            if str(audio_fmt or "wav").lower() != "wav" or abs(float(speed or 1.0) - 1.0) >= 0.02:
                self._ensure_engine_installed_blocking("ffmpeg", on_status=_on_prog, cancel_event=cancel_ev)

            res = self.engine_service.generate_audio(
                rec,
                prompt,
                voice=voice,
                lang=lang,
                speaker_file=Path(speaker_path) if speaker_path else None,
                speaker_text=speaker_text,
                music_tags=music_tags,
                duration_seconds=duration_sec,
                target_sample_rate=target_sr,
                audio_format=audio_fmt,
                channels=channels,
                speed=speed,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            kind_label = "AI 音乐" if cap == "music_gen" else ("声音克隆" if res["cloned"] else "语音合成")
            out_sr = int(res.get("sample_rate") or 24000)
            out_fmt = str(res.get("format") or audio_fmt or "wav").upper()
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "audio_path": res["audio_path"],
                "audio_kind": kind_label,
                "duration_s": res["duration_s"],
                "sample_rate": out_sr,
                "channels": int(res.get("channels") or 0),
                "audio_format": out_fmt.lower(),
                "metrics": f"用时 {res['elapsed_s']} 秒 · {out_sr / 1000.0:g}kHz · {out_fmt}",
            })
            self.engine_service.save_sessions(self._sessions)
        except EngineUpgradeRequiredError as exc:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "当前语音/音乐模型需要更新本地加速组件，正在为你打开更新窗口。",
            })
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus=getattr(exc, "ext_key", "llama_cpp"))
        except EngineNotInstalledError as exc:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": str(exc),
            })
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus=getattr(exc, "ext_key", "ffmpeg"))
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消音频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"音频生成未完成：{exc}"})
        finally:
            self._active_live_state = None
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()

    # ── 模型广场交互逻辑（去术语化展示） ──

    def _on_market_cat_change(self, cat: str) -> None:
        self._market_category = cat
        self._refresh_market_feed(force=False)

    def _set_market_search_focus(self, focused: bool) -> None:
        if hasattr(self, "market_search_box"):
            self.market_search_box.border = ft.Border.all(
                1,
                ft.Colors.PRIMARY if focused else ft.Colors.OUTLINE_VARIANT,
            )
            self._safe_update(self.market_search_box)

    def _on_market_search_change(self, e=None) -> None:
        val = (self.market_search_tf.value or "").strip()
        self._clear_search_btn.visible = bool(val)
        self._safe_update(self.market_search_box)
        if self._search_debounce_timer is not None:
            self._search_debounce_timer.cancel()
        self._search_debounce_timer = threading.Timer(0.45, lambda: self._refresh_market_feed(force=True))
        self._search_debounce_timer.daemon = True
        self._search_debounce_timer.start()

    def _on_clear_market_search(self, e=None) -> None:
        self.market_search_tf.value = ""
        self._clear_search_btn.visible = False
        self._safe_update(self.market_search_box)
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

        self._market_probe_gen += 1
        probe_gen = self._market_probe_gen

        def _worker() -> None:
            rows = self.gguf_service.fetch_official_feed(category=cat, query=query, force_refresh=force)
            if self._market_probe_gen != probe_gen:
                return
            self._market_searching = False
            self._market_repos = rows
            self._last_scroll_probe_idx = -1
            if rows and (self._selected_repo is None or self._selected_repo["repo_id"] not in {r["repo_id"] for r in rows}):
                self._selected_repo = rows[0]
                self._inspected_repo_data = None
            self._render_market_repo_list()
            self._safe_update()
            if self._selected_repo and self._inspected_repo_data is None:
                self._inspect_repo_async(self._selected_repo)
            # 后台自动分批探测全部模型体积（无需手动点击），每完成一批实时刷新列表体积与硬件流畅标签
            self.gguf_service.enrich_repos_with_sizes(
                rows,
                start_index=0,
                batch_size=6,
                cancel_check=lambda: self._market_probe_gen != probe_gen,
                on_updated=lambda: (self._render_market_repo_list(), self._safe_update()),
            )

        threading.Thread(target=_worker, daemon=True, name="gguf-feed-sync").start()

    def _on_repo_list_scroll(self, e) -> None:
        """滑动模型列表时，立即优先探测当前视口附近的模型体积与硬件适配度。"""
        repos = self._market_repos
        if not repos or self._scroll_probe_busy:
            return
        max_ext = float(getattr(e, "max_scroll_extent", 0.0) or 0.0)
        pixels = float(getattr(e, "pixels", 0.0) or 0.0)
        if max_ext <= 0:
            return
        ratio = min(max(pixels / max_ext, 0.0), 1.0)
        approx_idx = int(ratio * max(0, len(repos) - 4))
        if abs(approx_idx - self._last_scroll_probe_idx) < 2:
            return
        window = repos[max(0, approx_idx - 1) : approx_idx + 9]
        if not any(int(r.get("rec_bytes") or 0) <= 0 and not r.get("_size_probed") for r in window):
            return

        self._last_scroll_probe_idx = approx_idx
        self._scroll_probe_busy = True
        probe_gen = self._market_probe_gen

        def _scroll_worker() -> None:
            try:
                self.gguf_service.enrich_repos_with_sizes(
                    repos,
                    start_index=max(0, approx_idx - 1),
                    max_probe=8,
                    batch_size=4,
                    cancel_check=lambda: self._market_probe_gen != probe_gen,
                    on_updated=lambda: (self._render_market_repo_list(), self._safe_update()),
                )
            finally:
                self._scroll_probe_busy = False

        threading.Thread(target=_scroll_worker, daemon=True, name="gguf-scroll-probe").start()

    def _render_market_repo_list(self) -> None:
        sel_id = (self._selected_repo or {}).get("repo_id", "")
        sig = (
            self._market_category,
            sel_id,
            len(self._market_repos),
            tuple(
                (
                    r["repo_id"],
                    int(r.get("rec_bytes") or 0),
                    int(r.get("resident_bytes") or 0),
                    bool(r.get("no_variants")),
                    bool(r.get("_size_probed")),
                    str(r.get("capability") or ""),
                    bool(r.get("has_mmproj")),
                )
                for r in self._market_repos
            ),
        )
        if not self._market_searching and sig == self._market_render_sig and self.repo_list_col.controls:
            return
        self._market_render_sig = sig

        cards: list[ft.Control] = []
        hw = self.gguf_service.hardware_info()
        seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        for repo in self._market_repos:
            rid = repo["repo_id"]
            is_sel = rid == sel_id
            cap = str(repo.get("capability") or "chat")
            cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
            clean_title = _friendly_model_name(repo.get("title") or rid.split("/")[-1])

            c_meta = self.gguf_service.get_cached_repo_meta(rid)
            no_vars = bool(repo.get("no_variants") or (c_meta or {}).get("no_variants"))
            if no_vars:
                rec_sz = 0
                res_sz = 0
            elif c_meta is not None or rid.lower() in seed_ids or int(repo.get("rec_bytes") or 0) > 0:
                rec_sz = int(repo.get("rec_bytes") or 0) or self.gguf_service.get_cached_repo_size(rid)
                res_sz = int(repo.get("resident_bytes") or 0) or int((c_meta or {}).get("resident_bytes") or 0) or rec_sz
            else:
                rec_sz = 0
                res_sz = 0

            if no_vars or (repo.get("_size_probed") and rec_sz <= 0):
                sz_text = "缺少完整主模型文件"
                pill_label, pill_tone = "不可独立运行", "neutral"
            elif rec_sz > 0:
                fit_info = evaluate_model_fit_detail(
                    res_sz,
                    hw,
                    capability=str(repo.get("capability") or "chat"),
                )
                mmap_diff = max(0, rec_sz - res_sz)
                if mmap_diff > 100_000_000:
                    prefix = "最小 " if fit_info["tone"] == "error" else ""
                    sz_text = f"{prefix}常驻 {_fmt_size(res_sz)} · 下载 {_fmt_size(rec_sz)}"
                else:
                    sz_text = f"最小 {_fmt_size(rec_sz)}" if fit_info["tone"] == "error" else _fmt_size(rec_sz)
                pill_label, pill_tone = fit_info["label"], fit_info["tone"]
            else:
                sz_text = "自动获取体积中…"
                pill_label, pill_tone = "获取中", "neutral"

            cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        controls=[
                            ft.Text(clean_title, size=13, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Row(
                                _build_io_pills(repo),
                                spacing=5,
                                run_spacing=4,
                                wrap=True,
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
                                    status_pill(pill_label, tone=pill_tone),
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
                specific_caps = ("svg", "music_gen", "tts", "image_gen", "video_gen")
                inspect_kw: dict[str, Any] = {"source": repo.get("source", "modelscope")}
                if repo.get("tags"):
                    inspect_kw["tags"] = repo["tags"]
                if repo.get("capability") in specific_caps:
                    inspect_kw["hint_capability"] = repo["capability"]
                info = self.gguf_service.inspect_repo_variants(rid, **inspect_kw)
                if self._inspecting_repo_id != rid:
                    return
                if repo.get("capability") in specific_caps and info.get("capability") not in specific_caps:
                    info["capability"] = repo["capability"]
                    info["io_modalities"] = resolve_model_io_modalities({
                        **repo,
                        "capability": info["capability"],
                        "has_mmproj": bool(info.get("mmproj")),
                        "clip_vision": info.get("clip_vision"),
                        "_size_probed": True,
                    })
                repo["capability"] = info["capability"]
                repo["has_mmproj"] = bool(info.get("mmproj"))
                repo["io_modalities"] = info.get("io_modalities") or resolve_model_io_modalities(repo)
                repo["_size_probed"] = True
                self._inspected_repo_data = info
                self._render_variant_details()
                self._render_market_repo_list()
            except Exception as exc:
                if self._inspecting_repo_id != rid:
                    return
                err_msg = str(exc).strip() or "暂时无法连接模型源，请检查网络或代理设置后重试"
                self.variant_detail_col.visible = False
                self.variant_empty_box.visible = True
                self.variant_empty_box.content = ft.Column(
                    [
                        ft.Icon(ft.Icons.CLOUD_OFF_OUTLINED, size=30, color=ft.Colors.ERROR),
                        ft.Text("无法获取该模型的远程文件列表", size=13, weight=ft.FontWeight.W_600),
                        ft.Container(
                            width=380,
                            content=ft.Text(
                                err_msg,
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ),
                        ft.Row(
                            [
                                ft.FilledTonalButton("重新尝试", icon=ft.Icons.REFRESH, on_click=lambda _: self._inspect_repo_async(repo)),
                                ft.OutlinedButton("配置 HF 镜像", icon=ft.Icons.TUNE_ROUNDED, on_click=lambda _: self._switch_to_mode("server")),
                                ft.OutlinedButton("导入本地模型", icon=ft.Icons.FILE_OPEN_OUTLINED, on_click=self._on_import_local_gguf),
                            ],
                            spacing=8,
                            run_spacing=6,
                            wrap=True,
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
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
        installed_map = {m["id"]: m for m in self.gguf_service.list_installed_models()}
        # 若远端未识别出明确非文本模态但本地已安装模型通过 GGUF 元数据或手动标记确认了真实模态，优先以本地为准
        if cap == "chat":
            for inst_m in installed_map.values():
                if (
                    str(inst_m.get("repo_id") or "").lower() == rid.lower()
                    and str(inst_m.get("capability") or "chat") in ("svg", "music_gen", "tts", "image_gen", "video_gen")
                ):
                    cap = str(inst_m["capability"])
                    data["capability"] = cap
                    data["io_modalities"] = resolve_model_io_modalities({
                        **inst_m,
                        "capability": cap,
                        "has_mmproj": bool(data.get("mmproj") or inst_m.get("mmproj_path")),
                        "clip_vision": data.get("clip_vision") or inst_m.get("clip_vision_path"),
                        "_size_probed": True,
                    })
                    if self._selected_repo is not None and self._selected_repo.get("repo_id") == rid:
                        self._selected_repo["capability"] = cap
                        self._selected_repo["io_modalities"] = data["io_modalities"]
                    break
        cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        installed_ids = {mid for mid, m in installed_map.items() if not m.get("missing_shards")}
        incomplete_ids = {mid for mid, m in installed_map.items() if m.get("missing_shards")}
        incomplete_repo_files = {
            Path(str(m.get("model_path") or "")).name
            for m in installed_map.values()
            if m.get("repo_id") == rid and m.get("missing_shards")
        }
        hw = self.gguf_service.hardware_info()

        raw_variants = list(data.get("variants") or [])
        has_sub_editions = any(v.get("subvariant") for v in raw_variants)
        if has_sub_editions:
            # 同一仓库包含多套功能子变体（如 MiniMax-H3 的 Ref2VA 与 FL2VA）时，优先保证每套子变体的优选档位并列展示
            by_sub: dict[str, list[dict[str, Any]]] = {}
            for rv in raw_variants:
                by_sub.setdefault(str(rv.get("subvariant") or ""), []).append(rv)
            interleaved: list[dict[str, Any]] = []
            ordered_sub_keys = sorted(by_sub.keys(), key=lambda sk: (0 if sk == "Ref2VA" else 1, sk))
            max_per_sub = max(3, 8 // max(1, len(ordered_sub_keys)))
            for round_i in range(max_per_sub):
                for sk in ordered_sub_keys:
                    if round_i < len(by_sub[sk]):
                        interleaved.append(by_sub[sk][round_i])
            all_variants = interleaved[:8]
        else:
            all_variants = raw_variants[:4]
        if self._selected_repo is not None:
            if all_variants and all_variants[0]["total_bytes"] > 0:
                v0_tot = int(all_variants[0]["total_bytes"])
                v0_res = int(all_variants[0].get("resident_bytes") or v0_tot)
                self._selected_repo["rec_bytes"] = v0_tot
                self._selected_repo["resident_bytes"] = v0_res
                self._selected_repo["no_variants"] = False
                self._selected_repo["fit_tone"] = all_variants[0].get("fit_tone")
                self._selected_repo["fit_label"] = all_variants[0].get("fit_label")
            else:
                self._selected_repo["rec_bytes"] = 0
                self._selected_repo["resident_bytes"] = 0
                self._selected_repo["no_variants"] = True
                self._selected_repo["fit_tone"] = "neutral"
                self._selected_repo["fit_label"] = "不可独立运行"
            self._selected_repo["_size_probed"] = True
            self._render_market_repo_list()

        repo_meta = self._selected_repo or {}
        display_title = _friendly_model_name(repo_meta.get("title") or rid.split("/")[-1])
        display_desc = repo_meta.get("summary") or "下载完成后即可在本地离线使用，无需联网或付费。"

        detail_io_pills = _build_io_pills({
            "repo_id": rid,
            "title": display_title,
            "capability": cap,
            "has_mmproj": bool(data.get("mmproj")),
            "clip_vision": data.get("clip_vision"),
            "io_modalities": data.get("io_modalities"),
            "_size_probed": True,
        })
        items: list[ft.Control] = [
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text(display_title, size=16, weight=ft.FontWeight.W_600),
                            *detail_io_pills,
                        ],
                        spacing=8,
                        run_spacing=4,
                        wrap=True,
                    ),
                    ft.Text(display_desc, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=4,
            ),
            ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
        ]

        if not all_variants:
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=18, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "该社区仓库仅包含附属词表/组件或分卷尚未上传完整，无法作为独立模型直接运行，请在左侧选择其他完整模型仓库。",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        if data.get("all_exceed_hardware") and all_variants:
            v0_res_b = int(all_variants[0].get("resident_bytes") or all_variants[0]["total_bytes"] or 0)
            min_need_gb = all_variants[0].get("runtime_gb") or round((v0_res_b / (1024 ** 3)) * 1.18 + 0.35, 1)
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=18, color=ft.Colors.ERROR),
                            ft.Text(
                                f"本机内存不足提醒：该模型体积过大，最精简版本常驻运行也需约 {min_need_gb} GB 内存（超出本机安全可用上限约 {hw['hybrid_budget_gb']} GB / 总内存 {hw['ram_gb']:.0f} GB），强行运行极易卡顿或失败。建议在左侧选择标有「本机流畅」的模型。",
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
        self._market_dl_refs.clear()
        ref_v_bytes = int(all_variants[0].get("resident_bytes") or all_variants[0]["total_bytes"] or 0) if all_variants else 0

        for idx, v in enumerate(all_variants):
            quant = v["quant"]
            base_quant_for_ui = str(v.get("base_quant") or quant)
            model_id = f"{rid}:{quant}"
            v_first_fname = Path(str(((v.get("files") or [{}])[0]).get("path") or "")).name
            legacy_match_id = next(
                (
                    mid for mid, inst_rec in installed_map.items()
                    if mid in installed_ids
                    and str(inst_rec.get("repo_id") or "").lower() == rid.lower()
                    and v_first_fname
                    and Path(str(inst_rec.get("model_path") or "")).name == v_first_fname
                ),
                "",
            )
            if legacy_match_id and model_id not in installed_ids:
                model_id = legacy_match_id
            task = self.gguf_service.tasks.get(model_id)
            is_installed = model_id in installed_ids

            v_total_b = int(v.get("total_bytes") or 0)
            v_res_b = int(v.get("resident_bytes") or v_total_b)
            fit_detail = evaluate_model_fit_detail(v_res_b, hw, capability=cap)
            v_tone = str(v.get("fit_tone") or fit_detail["tone"])
            v_label = str(v.get("fit_label") or fit_detail["label"])
            v_reason = str(v.get("fit_reason") or fit_detail["reason"])

            ed_title, ed_desc = _friendly_edition_info(
                base_quant_for_ui,
                recommended=bool(v.get("recommended")),
                index=idx,
                variant_bytes=v_res_b,
                ref_bytes=ref_v_bytes if idx > 0 else 0,
            )
            if v.get("subvariant_label"):
                ed_title = f"{v['subvariant_label']} · {ed_title}"
            if ed_title in seen_titles:
                ed_title = f"{ed_title} ({quant})"
            seen_titles.add(ed_title)

            badges: list[ft.Control] = [status_pill(v_label, tone=v_tone)]
            if v.get("subvariant_pill"):
                badges.insert(
                    0,
                    status_pill(
                        str(v["subvariant_pill"]),
                        tone="ok" if v.get("subvariant") == "Ref2VA" else "neutral",
                    ),
                )
            if v.get("recommended"):
                badges.insert(0, status_pill("推荐下载", tone="ok"))

            ple_fname = Path(str((v.get("ple") or {}).get("path") or "")).name
            has_partial_files = (model_id in incomplete_ids) or bool(ple_fname and ple_fname in incomplete_repo_files)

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
            elif has_partial_files:
                action_ctrl = ft.FilledButton(
                    "补全缺失分卷",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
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

            v_mmap_b = max(0, v_total_b - v_res_b)
            size_str = _fmt_size(v_total_b) or "大小获取中"
            if v_mmap_b > 100_000_000:
                sub_line = f"下载体积：{size_str}（常驻权重 {_fmt_size(v_res_b)} + 磁盘按需词表 {_fmt_size(v_mmap_b)}）  ·  {ed_desc}"
            else:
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
                self._last_task_ui_states[model_id] = task.state
                v_prog_bar = ft.ProgressBar(
                    value=round(max(0.01, task.progress), 3),
                    height=5,
                    border_radius=3,
                    color=ft.Colors.ERROR if task.state == "error" else ft.Colors.PRIMARY,
                )
                pct = int(task.progress * 100)
                spd = f" · {task.speed_mbps} MB/s" if task.speed_mbps > 0 and task.state == "downloading" else ""
                friendly_msg = (
                    f"正在下载 {pct}%{spd}"
                    if task.state == "downloading"
                    else ("已暂停，点击「继续下载」可接着上次进度下载" if task.state == "paused" else "网络中断，点击「继续下载」即可断点续传")
                )
                v_prog_txt = ft.Text(
                    friendly_msg,
                    size=11,
                    color=ft.Colors.ERROR if task.state == "error" else ft.Colors.ON_SURFACE_VARIANT,
                )
                card_rows.extend([v_prog_bar, v_prog_txt])
                self._market_dl_refs[model_id] = {"bar": v_prog_bar, "desc": v_prog_txt}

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

    def _patch_download_task_progress_in_place(self, task: GgufDownloadTask) -> list[ft.Control]:
        """仅原地更新下载任务的进度条与百分比文本引用，不重建任何按钮或卡片实例，彻底消除悬停闪烁。"""
        dirty: list[ft.Control] = []
        pct = int(task.progress * 100)
        spd_str = f" · {task.speed_mbps} MB/s" if task.speed_mbps > 0 and task.state == "downloading" else ""

        if self._active_mode == "installed":
            ref = self._installed_dl_refs.get(task.model_id)
            if ref:
                pill_txt = ref.get("pill_txt")
                desc_txt = ref.get("desc")
                prog_bar = ref.get("bar")
                ed_lbl = str(ref.get("ed_lbl") or "")
                new_pill = f"下载中 {pct}%" if task.state == "downloading" else "准备续传…"
                if isinstance(pill_txt, ft.Text) and pill_txt.value != new_pill:
                    pill_txt.value = new_pill
                    dirty.append(pill_txt)

                got_str = _fmt_size(task.downloaded_bytes) or "0 MB"
                tot_str = _fmt_size(task.total_bytes)
                if tot_str:
                    new_desc = f"进度：{got_str} / {tot_str} ({pct}%){spd_str}  ·  {ed_lbl}"
                else:
                    new_desc = f"已缓存分片：{got_str}  ·  {ed_lbl}  ·  {task.message}"
                if isinstance(desc_txt, ft.Text) and desc_txt.value != new_desc:
                    desc_txt.value = new_desc
                    dirty.append(desc_txt)

                new_val = round(max(0.015, task.progress), 3) if task.total_bytes > 0 else None
                if isinstance(prog_bar, ft.ProgressBar) and prog_bar.value != new_val:
                    prog_bar.value = new_val
                    dirty.append(prog_bar)
        elif self._active_mode == "market":
            ref = self._market_dl_refs.get(task.model_id)
            if ref:
                desc_txt = ref.get("desc")
                prog_bar = ref.get("bar")
                new_msg = f"正在下载 {pct}%{spd_str}"
                if isinstance(desc_txt, ft.Text) and desc_txt.value != new_msg:
                    desc_txt.value = new_msg
                    dirty.append(desc_txt)
                new_val = round(max(0.01, task.progress), 3)
                if isinstance(prog_bar, ft.ProgressBar) and prog_bar.value != new_val:
                    prog_bar.value = new_val
                    dirty.append(prog_bar)
        return dirty

    def _on_global_download_task_update(self, task: GgufDownloadTask) -> None:
        is_removed = task.model_id not in self.gguf_service.tasks
        prev_state = self._last_task_ui_states.get(task.model_id)

        # 纯进度跳动（任务状态未发生迁移）：仅局部刷新进度条与文字叶子节点，绝不重建按钮树或调用整页 update()
        if (
            not is_removed
            and task.state == prev_state
            and task.state in ("queued", "downloading")
            and (self._active_mode != "installed" or task.model_id in self._installed_dl_refs)
            and (
                self._active_mode != "market"
                or not self._inspected_repo_data
                or self._inspected_repo_data.get("repo_id") != task.repo_id
                or task.model_id in self._market_dl_refs
            )
        ):
            dirty_ctrls = self._refresh_top_status()
            dirty_ctrls.extend(self._patch_download_task_progress_in_place(task))
            if dirty_ctrls:
                self._safe_update_many(dirty_ctrls)
            return

        if is_removed:
            self._last_task_ui_states.pop(task.model_id, None)
        else:
            self._last_task_ui_states[task.model_id] = task.state

        if task.state == "complete":
            cur_sess = self._current_session()
            if cur_sess.get("model_id") and not self.gguf_service.get_installed_model(str(cur_sess["model_id"])):
                cur_sess["model_id"] = task.model_id
                self.engine_service.save_sessions(self._sessions)
            self._refresh_installed_dropdown()
            self._selected_model_id = task.model_id
            self.model_dropdown.value = task.model_id
            self.config_service.set_config_value("local_ai_selected_model_id", task.model_id)
            self._sync_composer_for_capability()
            self._toast(f"「{_friendly_model_name(task.title)}」下载完成，可以开始使用了")
        self._refresh_top_status()
        if self._active_mode == "market":
            self._render_variant_details()
        elif self._active_mode == "installed":
            self._render_installed_list()
        self._safe_update()

    def _start_download_variant(self, repo_id: str, variant: dict[str, Any], source: str, capability: str) -> None:
        self.gguf_service.start_variant_download(
            repo_id,
            variant,
            source=source,
            capability=capability,
        )
        self._refresh_top_status()
        if self._active_mode == "market":
            self._render_variant_details()
        elif self._active_mode == "installed":
            self._render_installed_list()
        self._safe_update()

    def _use_installed_model(self, model_id: str) -> None:
        self._selected_model_id = model_id
        cur_sess = self._current_session()
        if not cur_sess.get("messages"):
            cur_sess["model_id"] = model_id
        else:
            # 若当前对话已有其他模型的历史消息，点击「开始使用」另一款模型时自动新建或切换至该模型的对话，避免串台
            new_s = self._make_new_session_dict(model_id=model_id)
            self._sessions.insert(0, new_s)
            self._current_session_id = new_s["id"]
        self.engine_service.save_sessions(self._sessions)
        self.config_service.set_config_value("local_ai_selected_model_id", model_id)
        self._switch_to_mode("studio")
        self._refresh_installed_dropdown()
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    # ── 我的模型列表与导入管理 ──

    def _render_installed_list(self) -> None:
        unfinished = self.gguf_service.list_unfinished_tasks()
        models = self.gguf_service.list_installed_models()
        total_bytes = sum(int(m.get("size_bytes") or 0) for m in models)
        size_note = f" · 共 {_fmt_size(total_bytes)}" if total_bytes > 0 else ""
        dl_note = f" · {len(unfinished)} 项下载任务" if unfinished else ""
        upd_pill = status_pill(
            f"已安装 {len(models)} 款模型{size_note}{dl_note}",
            tone="info" if (models or unfinished) else "neutral",
        )
        self.disk_usage_pill.bgcolor = upd_pill.bgcolor
        self.disk_usage_pill.content = upd_pill.content

        if not models and not unfinished:
            self._installed_render_sig = ("empty",)
            self._installed_dl_refs.clear()
            self.installed_list_col.visible = False
            self.installed_empty_box.visible = True
            return

        loaded_id = (self.engine_service.loaded_model or {}).get("id", "")
        sig = (
            loaded_id,
            tuple(
                (m["id"], m.get("capability"), m.get("size_bytes"), bool(m.get("update_available")), tuple(m.get("missing_shards") or ()))
                for m in models
            ),
            tuple((t.model_id, t.state) for t in unfinished),
        )
        if sig == self._installed_render_sig and self.installed_list_col.visible and self.installed_list_col.controls:
            for t in unfinished:
                self._patch_download_task_progress_in_place(t)
            return
        self._installed_render_sig = sig
        self._installed_dl_refs.clear()

        hw = self.gguf_service.hardware_info()
        cards: list[ft.Control] = []

        # ── 分区 1：正在下载与未完成断点续传任务 ──
        if unfinished:
            cards.append(
                ft.Row(
                    [
                        ft.Icon(ft.Icons.DOWNLOADING_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                        ft.Text(f"下载任务 ({len(unfinished)})", size=13, weight=ft.FontWeight.W_600),
                        ft.Text("切换页面或关闭软件均会自动保存分片进度，随时可继续下载", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            for t in unfinished:
                self._last_task_ui_states[t.model_id] = t.state
                clean_dl_name = _friendly_model_name(t.title)
                ed_lbl, _ = _friendly_edition_info(t.quant, recommended=False, index=0)
                is_active_dl = t.state in ("queued", "downloading")
                pct = int(t.progress * 100)
                if t.state == "downloading":
                    st_pill = status_pill(f"下载中 {pct}%", tone="info")
                elif t.state == "queued":
                    st_pill = status_pill("准备续传…", tone="info")
                elif t.state == "error":
                    st_pill = status_pill("网络中断 · 可续传", tone="error")
                else:
                    st_pill = status_pill("已暂停 · 可断点续传", tone="warn")

                got_str = _fmt_size(t.downloaded_bytes) or "0 MB"
                tot_str = _fmt_size(t.total_bytes)
                spd_str = f" · {t.speed_mbps} MB/s" if t.speed_mbps > 0 and t.state == "downloading" else ""
                if tot_str:
                    prog_desc = f"进度：{got_str} / {tot_str} ({pct}%){spd_str}  ·  {ed_lbl}"
                else:
                    prog_desc = f"已缓存分片：{got_str}  ·  {ed_lbl}  ·  {t.message}"

                dl_actions: list[ft.Control] = []
                if is_active_dl:
                    dl_actions.append(
                        ft.FilledTonalButton(
                            "暂停",
                            icon=ft.Icons.PAUSE_ROUNDED,
                            on_click=lambda _, mid=t.model_id: self._on_pause_download(mid),
                        )
                    )
                else:
                    dl_actions.append(
                        ft.FilledButton(
                            "继续下载",
                            icon=ft.Icons.PLAY_ARROW_ROUNDED,
                            on_click=lambda _, mid=t.model_id: self._on_resume_download(mid),
                        )
                    )
                dl_actions.append(
                    ft.OutlinedButton(
                        "取消并清理" if is_active_dl else "清理缓存",
                        icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                        tooltip="取消任务并删除已下载的 .part 临时分片文件",
                        on_click=lambda _, mid=t.model_id: self._on_discard_download(mid),
                    )
                )

                dl_desc_txt = ft.Text(
                    prog_desc if t.state != "error" else f"{prog_desc}  ·  {t.message}",
                    size=11,
                    color=ft.Colors.ERROR if t.state == "error" else ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
                dl_prog_bar = ft.ProgressBar(
                    value=(round(max(0.015, t.progress), 3) if t.total_bytes > 0 else (None if is_active_dl else 0.08)),
                    height=5,
                    border_radius=3,
                    color=ft.Colors.ERROR if t.state == "error" else ft.Colors.PRIMARY,
                )
                self._installed_dl_refs[t.model_id] = {
                    "pill_txt": st_pill.content,
                    "desc": dl_desc_txt,
                    "bar": dl_prog_bar,
                    "ed_lbl": ed_lbl,
                }

                cards.append(
                    SurfaceContainer(
                        surface_role="card",
                        content=ft.Column(
                            controls=[
                                ft.Row(
                                    controls=[
                                        ft.Column(
                                            controls=[
                                                ft.Row(
                                                    [
                                                        ft.Text(clean_dl_name, size=14, weight=ft.FontWeight.W_600),
                                                        st_pill,
                                                        *_build_io_pills({"repo_id": t.repo_id, "title": t.title, "capability": t.capability}),
                                                    ],
                                                    spacing=6,
                                                    wrap=True,
                                                ),
                                                dl_desc_txt,
                                            ],
                                            spacing=3,
                                            expand=True,
                                        ),
                                        *dl_actions,
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                dl_prog_bar,
                            ],
                            spacing=8,
                            tight=True,
                        ),
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.PRIMARY if is_active_dl else ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=12,
                    )
                )

            if models:
                cards.append(
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                            ft.Text(f"已安装模型 ({len(models)})", size=13, weight=ft.FontWeight.W_600),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )
        for idx, m in enumerate(models):
            mid = m["id"]
            cap = str(m.get("capability") or "chat")
            cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
            is_running = mid == loaded_id
            clean_name = _friendly_model_name(str(m.get("title") or mid))
            ed_title, _ = _friendly_edition_info(str(m.get("quant") or ""), recommended=False, index=idx)
            sz_bytes = int(m.get("size_bytes") or 0)
            res_sz_bytes, mmap_sz_bytes = _split_installed_resident_and_mmap_bytes(m)
            fit_info = evaluate_model_fit_detail(res_sz_bytes, hw, capability=cap)

            badges: list[ft.Control] = [
                *_build_io_pills(m),
                status_pill(fit_info["label"], tone=fit_info["tone"]),
            ]
            if cap in ("chat", "vision", "svg"):
                m_meta = _enrich_record_gguf_meta(m)
                m_native_ctx = int(m_meta.get("context_length") or 0)
                if m_native_ctx > 0:
                    badges.append(status_pill(f"最大 {format_ctx_label(m_native_ctx)} 上下文", tone="neutral"))
            missing_shards = list(m.get("missing_shards") or [])
            missing_main_weights = any("主模型权重" in s for s in missing_shards)
            if is_running:
                badges.insert(0, status_pill("使用中", tone="ok"))
            if missing_shards:
                badges.insert(
                    0,
                    status_pill("缺少主权重 · 需补全" if missing_main_weights else "缺少分卷 · 需补全", tone="error"),
                )
            if m.get("update_available"):
                badges.append(status_pill("有新版本", tone="warn"))

            sz_txt = _fmt_size(sz_bytes)
            if missing_main_weights:
                sub_txt = f"已下载附属词表与组件 {sz_txt} · 缺少主模型权重文件（点击右侧「补全分卷」自动复用已下文件，仅补充下载主权重）"
            elif missing_shards:
                sub_txt = f"已下载主文件 {sz_txt} · 尚缺少分卷 {', '.join(missing_shards)}（点击右侧「补全分卷」自动复用已下文件续传）"
            elif mmap_sz_bytes > 100_000_000:
                sub_txt = f"总占用：{sz_txt}（常驻权重 {_fmt_size(res_sz_bytes)} + 磁盘按需词表 {_fmt_size(mmap_sz_bytes)}） · {ed_title} · {fit_info['reason']}"
            else:
                sub_txt = f"文件大小：{sz_txt} · {ed_title} · {fit_info['reason']}" if sz_txt else ed_title

            if missing_shards:
                repo_repair_task = next(
                    (t for t in unfinished if t.repo_id and t.repo_id == m.get("repo_id")),
                    None,
                )
                if repo_repair_task is not None:
                    is_rep_active = repo_repair_task.state in ("queued", "downloading")
                    row_actions: list[ft.Control] = [
                        ft.FilledTonalButton(
                            "上方补全中…" if is_rep_active else "上方待续传",
                            icon=ft.Icons.DOWNLOADING_ROUNDED if is_rep_active else ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED,
                            disabled=True,
                        ),
                    ]
                else:
                    row_actions = [
                        ft.FilledButton(
                            "补全分卷",
                            icon=ft.Icons.DOWNLOAD_ROUNDED,
                            tooltip="自动复用已下载的文件，仅下载缺失的分卷或主模型权重",
                            on_click=lambda _, item_rec=m: self._on_repair_incomplete_shards(item_rec),
                        ),
                    ]
            else:
                row_actions = [
                    ft.FilledTonalButton(
                        "开始使用",
                        icon=ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                        on_click=lambda _, target=mid: self._use_installed_model(target),
                    ),
                ]
            row_actions.append(
                ft.OutlinedButton(
                    "模型设置",
                    tooltip="修改模型用途分类、上下文长度、GPU 层数与专属启动参数",
                    on_click=lambda _, item_rec=m: self._open_model_params_dialog(item_rec),
                )
            )
            row_actions.append(
                ft.OutlinedButton(
                    "API 参数",
                    tooltip="查看该模型专属的开放 API 接口地址、支持的全部自定义参数与代码示例",
                    on_click=lambda _, target=mid: self._open_api_docs_dialog(model_id=target),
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

    def _on_repair_incomplete_shards(self, model_record: dict[str, Any]) -> None:
        rid = str(model_record.get("repo_id") or "").strip()
        quant = str(model_record.get("quant") or "").strip()
        src = str(model_record.get("source") or "modelscope")
        cap = str(model_record.get("capability") or "chat")
        if not rid or "/" not in rid:
            self._toast("本地手动导入的分卷模型请将全部 -0000X-of-0000N.gguf 分卷放入同一文件夹", error=True)
            return
        self._toast("正在查询仓库缺失分卷信息并准备续传…")

        def _worker() -> None:
            try:
                detail = self.gguf_service.inspect_repo_variants(rid, source=src)
                variants = list(detail.get("variants") or [])
                chosen = next((v for v in variants if str(v.get("quant") or "").upper() == quant.upper()), None)
                if chosen is None and variants:
                    chosen = variants[0]
                if chosen is None:
                    raise RuntimeError("未找到对应的远程分卷信息")
                self.gguf_service.start_variant_download(
                    rid,
                    chosen,
                    source=str(detail.get("source") or src),
                    capability=str(detail.get("capability") or cap),
                )
                self._refresh_top_status()
                self._render_installed_list()
                self._toast("已开始下载缺失分卷（已有主文件已自动跳过，可在上方「下载任务」查看进度）")
                self._safe_update()
            except Exception as exc:
                self._toast(f"补全分卷失败：{exc}", error=True)

        threading.Thread(target=_worker, daemon=True, name="gguf-repair-shards").start()

    def _on_pause_download(self, model_id: str) -> None:
        self.gguf_service.pause_download(model_id)
        self._refresh_top_status()
        self._render_installed_list()
        self._safe_update()

    def _on_resume_download(self, model_id: str) -> None:
        self.gguf_service.resume_download(model_id)
        self._refresh_top_status()
        self._render_installed_list()
        self._safe_update()

    def _on_discard_download(self, model_id: str) -> None:
        if self.gguf_service.discard_download(model_id):
            self._refresh_top_status()
            self._render_installed_list()
            self._toast("已取消下载任务并清理临时分片缓存")
            self._safe_update()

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
