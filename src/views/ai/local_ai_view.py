# -*- coding: utf-8 -*-
"""本地 AI 助手 (LocalAiView) — 面向普通用户的极简智能对话、看图识字、AI 绘画与音视频创作工作台。"""

from __future__ import annotations

from pathlib import Path
import threading
import time
import uuid
from typing import Any, Optional
import flet as ft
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
from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
from views.ai._local_ai.helpers import (
    CAPABILITY_META,
    _compact_ref_quota_label,
    _build_io_pills,
    ROLE_PRESETS,
    STARTER_PROMPTS,
    _QUANT_CLEAN_RE,
    _inspect_svg_preview_meta,
    _strip_svg_block_from_markdown,
    _friendly_model_name,
    _friendly_edition_info,
    _split_installed_resident_and_mmap_bytes,
    _fmt_size,
)
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.lifecycle import is_control_mounted
from views.ai._local_ai.studio_layout_mixin import LocalAiStudioLayoutMixin
from views.ai._local_ai.media_and_mcp_mixin import LocalAiMediaAndMcpMixin
from views.ai._local_ai.server_and_params_mixin import LocalAiServerParamsMixin
from views.ai._local_ai.composer_attachments_mixin import LocalAiComposerAttachmentsMixin
from views.ai._local_ai.conversation_bubbles_mixin import LocalAiConversationBubblesMixin
from views.ai._local_ai.generation_workers_mixin import LocalAiGenerationWorkersMixin
from views.ai._local_ai.gen_queue_mixin import LocalAiGenQueueMixin
from views.ai._local_ai.market_installed_mixin import LocalAiMarketInstalledMixin


class LocalAiView(
    LocalAiStudioLayoutMixin,
    LocalAiMediaAndMcpMixin,
    LocalAiServerParamsMixin,
    LocalAiComposerAttachmentsMixin,
    LocalAiConversationBubblesMixin,
    LocalAiGenerationWorkersMixin,
    LocalAiGenQueueMixin,
    LocalAiMarketInstalledMixin,
    ft.Container,
):
    """一体化离线大模型对话、看图问答、AI 绘画、视频生成与语音创作工作台。"""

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
        self._last_clipboard_paste_ts: float = 0.0
        self._last_clipboard_paste_sig: str = ""
        self._follow_chat_bottom: bool = True
        self._last_scroll_pixels: float = 0.0
        self._last_auto_scroll_ts: float = 0.0
        self._chat_window_sid = ""
        self._chat_window_end: Optional[int] = None  # None 表示最新一段
        self._chat_visible_start = self._chat_visible_end = 0
        self._chat_rows: dict[int, tuple[tuple, ft.Control]] = {}
        self._chat_scroll_epoch = 0
        self._chat_moving = False

        # 模型广场状态
        self._market_category: str = "all"
        self._market_sort: str = "trending"
        self._market_page: int = 1
        self._market_visible_limit: int = 20
        self._market_has_more: bool = True
        self._market_loading_more: bool = False
        self._market_repos: list[dict[str, Any]] = list(OFFICIAL_SEED_REPOS)
        self._market_mem_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._market_known_pool: dict[str, dict[str, Any]] = {
            r["repo_id"].lower(): dict(r) for r in OFFICIAL_SEED_REPOS
        }
        self._market_inspected_cache: dict[str, dict[str, Any]] = {}
        self._market_card_cache: dict[str, tuple[Any, SurfaceContainer]] = {}
        self._market_warmed_sorts: set[str] = set()
        self._market_disk_loaded: bool = False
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
        self._bound_gen_queue: Optional[LocalAiGenQueueService] = None
        self._bound_gen_queue_snap_cb: Any = None
        self._bound_gen_queue_done_cb: Any = None
        self._bound_gguf_service: Optional[GgufModelService] = self.gguf_service
        self._bound_gguf_service.add_task_listener(self._on_global_download_task_update)
        self._bind_gen_queue_listeners()
        self._refresh_installed_dropdown(initial=True)
        self._refresh_top_status()
        self._refresh_session_list()
        self._render_current_conversation()
        self._sync_composer_for_capability()
        self._refresh_send_queue_ui()

    @property
    def gguf_service(self) -> GgufModelService:
        """始终动态跟随设置中的当前数据存储目录。"""
        return GgufModelService.instance(self.config_service)

    @property
    def gen_queue(self) -> LocalAiGenQueueService:
        """始终动态跟随当前数据目录的本地生图/生视频串行任务队列。"""
        return LocalAiGenQueueService.instance(self.config_service, self.engine_service)

    def _run_on_ui(self, fn) -> None:
        """确保跨线程回调在 Flet asyncio 事件循环上执行（测试 mock 页面无 loop 时直接同步执行）。"""
        try:
            import asyncio

            sess = getattr(self._saved_page, "session", None)
            conn = getattr(sess, "connection", None) if sess is not None else None
            loop = getattr(conn, "loop", None) if conn is not None else None
            if isinstance(loop, asyncio.AbstractEventLoop) and loop.is_running():
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None
                if running_loop is loop:
                    fn()
                else:
                    loop.call_soon_threadsafe(fn)
                return
        except Exception:
            pass
        fn()

    def did_mount(self) -> None:
        super().did_mount()
        if getattr(self, "_bound_gguf_service", None) is None:
            cur_gguf = self.gguf_service
            cur_gguf.add_task_listener(self._on_global_download_task_update)
            self._bound_gguf_service = cur_gguf
        if getattr(self, "_bound_gen_queue", None) is None:
            self._bind_gen_queue_listeners()
        self._scroll_messages_to_bottom(animate=False, settle=True)

    def _unbind_gen_queue_listeners(self, q: Optional[LocalAiGenQueueService] = None) -> None:
        target = q if q is not None else getattr(self, "_bound_gen_queue", None)
        snap_cb = getattr(self, "_bound_gen_queue_snap_cb", None)
        done_cb = getattr(self, "_bound_gen_queue_done_cb", None)
        if target is not None:
            target.remove_listener(snap_cb or self._on_gen_queue_snapshot)
            target.remove_complete_listener(done_cb or self._on_gen_queue_task_complete)
        if q is None or q is getattr(self, "_bound_gen_queue", None):
            self._bound_gen_queue = None
            self._bound_gen_queue_snap_cb = None
            self._bound_gen_queue_done_cb = None

    def will_unmount(self) -> None:
        if hasattr(self, "_cancel_market_search_timer"):
            self._cancel_market_search_timer()
        elif self._search_debounce_timer is not None:
            try:
                self._search_debounce_timer.cancel()
            except Exception:
                pass
            self._search_debounce_timer = None
        old_gguf = getattr(self, "_bound_gguf_service", None)
        if old_gguf is not None and hasattr(old_gguf, "remove_task_listener"):
            old_gguf.remove_task_listener(self._on_global_download_task_update)
        self._bound_gguf_service = None
        self._unbind_gen_queue_listeners()
        super().will_unmount()

    def _bind_gen_queue_listeners(self) -> None:
        """切换 data_dir 时先解绑旧队列监听，再绑定至当前目录实例，避免重复回调与引用泄漏。"""
        old_q = getattr(self, "_bound_gen_queue", None)
        cur_q = self.gen_queue
        if old_q is cur_q and getattr(self, "_bound_gen_queue_snap_cb", None) is not None:
            return
        if old_q is not None:
            self._unbind_gen_queue_listeners(old_q)

        def _snap_cb(tasks: list[Any], _src: LocalAiGenQueueService = cur_q) -> None:
            if getattr(self, "_bound_gen_queue", None) is not _src:
                return
            self._on_gen_queue_snapshot(tasks, _source_queue=_src)

        def _done_cb(task: Any, _src: LocalAiGenQueueService = cur_q) -> None:
            if getattr(self, "_bound_gen_queue", None) is not _src:
                return
            self._on_gen_queue_task_complete(task, _source_queue=_src)

        cur_q.add_listener(_snap_cb)
        cur_q.add_complete_listener(_done_cb)
        self._bound_gen_queue = cur_q
        self._bound_gen_queue_snap_cb = _snap_cb
        self._bound_gen_queue_done_cb = _done_cb

    @property
    def ext_store(self):
        """始终动态跟随设置中的当前扩展工具存储目录。"""
        return get_extension_store(self.config_service)

    def _sync_if_data_dir_changed(self) -> None:
        cur_dir = Path(self.config_service.get_data_dir()).resolve()
        if cur_dir == self._last_data_dir:
            return
        if hasattr(self, "_cancel_market_search_timer"):
            self._cancel_market_search_timer()
        elif self._search_debounce_timer is not None:
            try:
                self._search_debounce_timer.cancel()
            except Exception:
                pass
            self._search_debounce_timer = None
        self._market_probe_gen += 1
        old_q = getattr(self, "_bound_gen_queue", None)
        old_gguf = getattr(self, "_bound_gguf_service", None)
        if old_q is not None:
            self._unbind_gen_queue_listeners(old_q)
            try:
                old_q.set_paused(True)
            except Exception:
                pass
        if hasattr(self, "_close_gen_queue_dialog"):
            try:
                self._close_gen_queue_dialog()
            except Exception:
                pass
        self._last_data_dir = cur_dir
        self._chat_window_sid = ""
        self._conv_render_sig = None
        self._market_render_sig = None
        self._installed_render_sig = None
        self._last_task_ui_states.clear()
        self._installed_dl_refs.clear()
        self._market_dl_refs.clear()
        self._market_mem_cache.clear()
        self._market_known_pool.clear()
        self._market_inspected_cache.clear()
        self._market_card_cache.clear()
        self._market_warmed_sorts.clear()
        self._market_disk_loaded = False
        self._inspected_repo_data = None
        self._inspecting_repo_id = ""
        if isinstance(getattr(self, "_mcp_probed_tools", None), dict):
            self._mcp_probed_tools.clear()
        if isinstance(getattr(self, "_mcp_probe_errors", None), dict):
            self._mcp_probe_errors.clear()
        if isinstance(getattr(self, "_mcp_probing_ids", None), set):
            self._mcp_probing_ids.clear()
        if hasattr(self, "_selected_mcp_id"):
            self._selected_mcp_id = ""
        # 清理与旧 data_dir 绑定的队列缓存、媒体列表与待发附件
        if hasattr(self, "_gen_queue_last_pill_sig"):
            self._gen_queue_last_pill_sig = None
        if hasattr(self, "_gen_queue_last_dialog_struct_sig"):
            self._gen_queue_last_dialog_struct_sig = None
        if isinstance(getattr(self, "_gen_queue_last_bubble_sig", None), dict):
            self._gen_queue_last_bubble_sig.clear()
        if isinstance(getattr(self, "_gen_queue_bubble_refs", None), dict):
            self._gen_queue_bubble_refs.clear()
        if hasattr(self, "_media_items"):
            self._media_items = []
        if hasattr(self, "_selected_media_path"):
            self._selected_media_path = ""
        self._pending_images.clear()
        self._pending_audios.clear()
        self._pending_docs.clear()
        self._pending_ref_images.clear()
        self._pending_end_image = ""
        self._pending_ref_videos.clear()
        self._pending_ref_audios.clear()
        self._pending_speaker_audio = ""
        self._pending_audio_durs.clear()
        cur_gguf = self.gguf_service
        if old_gguf is not None and old_gguf is not cur_gguf and hasattr(old_gguf, "remove_task_listener"):
            old_gguf.remove_task_listener(self._on_global_download_task_update)
        cur_gguf.add_task_listener(self._on_global_download_task_update)
        self._bound_gguf_service = cur_gguf
        self._bind_gen_queue_listeners()
        loaded_sess = self.engine_service.load_sessions()
        self._sessions = loaded_sess if loaded_sess else [self._make_new_session_dict()]
        self._current_session_id = self._sessions[0]["id"]
        self._refresh_installed_dropdown()
        self._sync_composer_for_capability()
        self._refresh_top_status()
        if hasattr(self, "_refresh_send_queue_ui"):
            self._refresh_send_queue_ui(do_update=False)
        self._refresh_session_list()
        if self._active_mode == "installed":
            self._render_installed_list()
        elif self._active_mode == "media":
            self._refresh_media_library()
        elif self._active_mode == "mcp":
            self._render_external_mcp_list()
            self._render_mcp_detail_pane()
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
                if is_control_mounted(target):
                    target.update()
                elif is_control_mounted(self):
                    self.update()
            except Exception:
                pass

        self._run_on_ui(_do_patch)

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
                    if is_control_mounted(c):
                        c.update()
                except Exception:
                    pass

        self._run_on_ui(_do_leaf_patch)

    def _toast(self, message: str, *, error: bool = False) -> None:
        if not self._saved_page:
            return

        def _show() -> None:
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

        self._run_on_ui(_show)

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
