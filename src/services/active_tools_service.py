# -*- coding: utf-8 -*-
"""全局工具保活与后台活动管理器。

负责在用户返回分类列表或切换工具/导航分类时，按需保留：
1. 正在执行耗时任务（视频增强、插帧、语音转写等 `is_processing=True`）的工具视图实例；
2. 持有一线运行中服务的工具视图（本地静态服务器、反向代理、OpenAPI Mock、Webhook、目录监听、局域网传输、MQTT、MTR 等）；
3. 被用户显式固定为「退出后保持后台运行」的工具视图；
4. 全局后台服务单例（GitHub 加速代理、FTP/TFTP 服务器、远程 SSH/SFTP/VNC 会话中枢）。

同时向标题栏「活动工具」胶囊、悬浮管理面板和 FeatureCard「运行中 / 已完成 / 常驻」徽章提供统一快照。
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from utils import get_tool
from utils.lifecycle import AppLifecycleRegistry, is_control_mounted
from utils.logger import logger


_SUB_VIEW_TO_TOOL_ID: Dict[tuple[str, str], str] = {
    # 音频（MediaView 内部 sub_view_type -> tool_registry 的 canonical tool_id）
    ("media", "audio_format"): "audio.format",
    ("media", "audio_compress"): "audio.compress",
    ("media", "audio_speed"): "audio.speed",
    ("media", "vocal_extraction"): "audio.vocal_extraction",
    ("media", "audio_to_text"): "audio.to_text",
    ("media", "live_transcribe"): "audio.live_transcribe",
    ("media", "text_to_speech"): "audio.text_to_speech",
    ("media", "audio_edit"): "audio.edit",
    ("media", "audio_effects"): "audio.effects",
    ("media", "audio_split"): "audio.split_track",
    # 视频（MediaView 内部 sub_view_type -> tool_registry 的 canonical tool_id）
    ("media", "video_compress"): "video.compress",
    ("media", "video_convert"): "video.convert",
    ("media", "video_extract_audio"): "video.extract_audio",
    ("media", "video_repair"): "video.repair",
    ("media", "video_speed"): "video.speed",
    ("media", "video_vocal_separation"): "video.vocal_separation",
    ("media", "video_watermark"): "video.watermark",
    ("media", "video_enhance"): "video.enhance",
    ("media", "video_interpolation"): "video.interpolation",
    ("media", "video_subtitle"): "video.subtitle",
    ("media", "subtitle_remove"): "video.subtitle_remove",
    ("media", "video_depth"): "video.depth",
    ("media", "video_face_swap"): "video.face_swap",
    ("media", "silence_remove"): "video.silence_remove",
    ("media", "video_trim_merge"): "video.trim_merge",
    ("media", "video_to_gif"): "video.to_gif",
    ("media", "media_info"): "video.media_info",
    ("media", "subtitle_tool"): "video.subtitle_tool",
    ("media", "video_transform"): "video.transform",
    ("media", "video_bgm_mix"): "video.bgm_mix",
    ("media", "video_contact_sheet"): "video.contact_sheet",
    ("media", "video_compose_fx"): "video.compose_fx",
}

_PIN_CONFIG_KEY = "keepalive_pinned_tools"

# 状态显示标签映射
_STATUS_LABELS: Dict[str, str] = {
    "running": "运行中",
    "done": "已完成",
    "paused": "已暂停",
    "pinned": "后台常驻",
    "idle": "空闲",
}


@dataclass
class ActiveToolInfo:
    """单个活动/常驻工具的状态快照，供标题栏、面板与卡片徽章消费。"""

    tool_id: str
    name: str
    category: str
    icon: str
    status: str  # "running" | "done" | "paused" | "pinned"
    detail: str = ""
    progress: Optional[float] = None
    is_busy: bool = False
    is_pinned: bool = False
    has_retained_view: bool = False
    can_release: bool = True
    updated_at: float = field(default_factory=time.time)

    @property
    def badge_text(self) -> str:
        if self.status == "running" and self.progress is not None:
            pct = max(0, min(100, int(round(self.progress * 100))))
            return f"运行中 {pct}%"
        return _STATUS_LABELS.get(self.status, self.status)


@dataclass
class _ServiceProvider:
    """独立于视图存活的后台服务状态探针与停止钩子。"""

    tool_id: str
    probe: Callable[[], Optional[Dict[str, Any]]]
    stop: Optional[Callable[[], None]] = None
    fallback_name: str = ""
    fallback_category: str = "开发工具"
    fallback_icon: str = "EXTENSION"


@dataclass
class _RetainedEntry:
    tool_id: str
    category: str
    sub_view_type: str
    view_attr: Optional[str]
    category_view: Any
    view: Any
    retained_at: float = field(default_factory=time.time)
    last_touch: float = field(default_factory=time.time)
    was_busy: bool = False
    completed_notice: bool = False


class ActiveToolsManager:
    """全局工具保活与运行状态管理器（进程级单例）。"""

    MAX_RETAINED = 10
    POLL_INTERVAL_SEC = 1.5

    _lock = threading.RLock()
    _instance: Optional["ActiveToolsManager"] = None

    @classmethod
    def instance(cls) -> "ActiveToolsManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_for_tests(cls) -> "ActiveToolsManager":
        """测试专用：清空所有保活视图、服务探针、监听器与固定列表。"""
        with cls._lock:
            inst = cls._instance
            if inst is not None:
                inst._stop_event.set()
                retained = list(inst._retained.values())
                inst._retained.clear()
                inst._providers.clear()
                inst._listeners.clear()
                inst._pinned.clear()
                inst._config_service = None
                inst._page = None
                inst._main_view = None
                inst._last_signature = None
                for entry in retained:
                    cls._safe_cleanup_view(entry.view)
            cls._instance = cls()
            return cls._instance

    def __init__(self) -> None:
        self._retained: Dict[str, _RetainedEntry] = {}
        self._providers: Dict[str, _ServiceProvider] = {}
        self._pinned: set[str] = set()
        self._listeners: List[Callable[[List[ActiveToolInfo]], None]] = []
        self._page: Any = None
        self._main_view: Any = None
        self._config_service: Any = None
        self._stop_event = threading.Event()
        self._loop_started = False
        self._last_signature: Optional[tuple] = None
        self._last_snapshot: List[ActiveToolInfo] = []
        self._releasing: set[str] = set()
        self.register_builtin_providers()

    # ------------------------------------------------------------------
    # 工具 ID 解析与视图状态探测
    # ------------------------------------------------------------------

    @staticmethod
    def tool_id_for(category: str, sub_view_type: str) -> str:
        """将分类与子视图标识统一解析为工具注册表中的 canonical tool_id。"""
        cat = (category or "").strip().lower()
        sub = (sub_view_type or "").strip()
        if not sub:
            return cat
        if "." in sub and sub.startswith(("image.", "audio.", "video.", "dev.", "others.")):
            return sub
        mapped = _SUB_VIEW_TO_TOOL_ID.get((cat, sub))
        if mapped:
            return mapped
        if cat == "media":
            if sub.startswith("audio_"):
                return f"audio.{sub[len('audio_'):]}"
            if sub.startswith("video_"):
                return f"video.{sub[len('video_'):]}"
        return f"{cat}.{sub}" if cat else sub

    @staticmethod
    def _normalize_progress(val: Any) -> Optional[float]:
        if val is None or isinstance(val, bool):
            return None
        try:
            num = float(val)
        except (TypeError, ValueError):
            return None
        if num > 1.0:
            num = num / 100.0
        return max(0.0, min(1.0, num))

    @classmethod
    def view_status(cls, view: Any) -> Dict[str, Any]:
        """探测子视图当前是否忙碌/持有活动会话，并返回标准化状态字典。"""
        if view is None:
            return {"busy": False, "status": "idle", "detail": "", "progress": None}

        # 1. 优先读取视图显式实现的 get_keepalive_status()
        getter = getattr(view, "get_keepalive_status", None)
        if callable(getter):
            try:
                raw = getter()
                if isinstance(raw, dict):
                    busy = bool(raw.get("active", raw.get("busy", False)))
                    status = str(raw.get("status") or ("running" if busy else "idle"))
                    detail = str(raw.get("detail") or "")
                    progress = cls._normalize_progress(raw.get("progress"))
                    return {
                        "busy": busy,
                        "status": status,
                        "detail": detail,
                        "progress": progress,
                    }
            except Exception as ex:
                logger.debug(f"get_keepalive_status 探测失败: {ex}")

        # 2. 常见布尔忙状态标志
        for attr in ("is_processing", "_busy", "is_running", "_running", "is_recording"):
            try:
                if bool(getattr(view, attr, False)):
                    detail = ""
                    prog = None
                    # 尝试提取常见进度文本/数值
                    status_lbl = getattr(view, "status_text", None) or getattr(view, "progress_text", None)
                    val = getattr(status_lbl, "value", None)
                    if isinstance(val, str) and val.strip():
                        detail = val.strip()[:48]
                    pb = getattr(view, "progress_bar", None)
                    prog = cls._normalize_progress(getattr(pb, "value", None))
                    return {"busy": True, "status": "running", "detail": detail or "处理中", "progress": prog}
            except Exception:
                continue

        # 3. 本地服务器 / 监听器 / PTY 会话通用属性探测
        try:
            srv = getattr(view, "server", None) or getattr(view, "_server", None)
            if srv is not None and bool(getattr(srv, "is_running", False)):
                port = getattr(srv, "port", None)
                detail = f"端口 :{port}" if port else "服务运行中"
                return {"busy": True, "status": "running", "detail": detail, "progress": None}
        except Exception:
            pass

        try:
            hub = getattr(view, "hub", None)
            list_tabs = getattr(hub, "list_tabs", None)
            if callable(list_tabs):
                tabs = list_tabs() or []
                if tabs:
                    return {"busy": True, "status": "running", "detail": f"{len(tabs)} 个会话", "progress": None}
        except Exception:
            pass

        try:
            pty = getattr(view, "_exec_pty", None)
            is_alive = getattr(pty, "is_alive", None)
            if callable(is_alive) and is_alive():
                return {"busy": True, "status": "running", "detail": "容器交互终端运行中", "progress": None}
        except Exception:
            pass

        try:
            observer = getattr(view, "_observer", None) or getattr(view, "watcher", None)
            is_alive = getattr(observer, "is_alive", None)
            if callable(is_alive) and is_alive():
                return {"busy": True, "status": "running", "detail": "目录监控运行中", "progress": None}
            if bool(getattr(observer, "is_running", False)):
                return {"busy": True, "status": "running", "detail": "目录监控运行中", "progress": None}
        except Exception:
            pass

        return {"busy": False, "status": "idle", "detail": "", "progress": None}

    # ------------------------------------------------------------------
    # 生命周期挂载与内置后台服务探针
    # ------------------------------------------------------------------

    def attach(self, page: Any, main_view: Any = None, config_service: Any = None) -> None:
        """在 MainView 初始化后绑定页面上下文、配置服务和 UI 轮询循环。"""
        with self._lock:
            self._page = page
            self._main_view = main_view
            self._config_service = config_service
            if config_service is not None:
                raw_pinned = config_service.get_config_value(_PIN_CONFIG_KEY, []) or []
                if isinstance(raw_pinned, (list, tuple, set)):
                    self._pinned = {str(x) for x in raw_pinned if x}
            self._stop_event.clear()

        AppLifecycleRegistry.register("active_tools_manager", self.shutdown)

        # 启动 UI 状态同步任务（单测使用 MagicMock 时跳过真实异步任务）
        if (
            not self._loop_started
            and page is not None
            and type(page).__name__ != "MagicMock"
            and callable(getattr(page, "run_task", None))
        ):
            self._loop_started = True
            try:
                page.run_task(self._ui_loop)
            except Exception as ex:
                self._loop_started = False
                logger.debug(f"ActiveToolsManager UI 轮询启动失败: {ex}")

        self.refresh_now(force=True)

    async def _ui_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.refresh_now()
            except Exception as ex:
                logger.debug(f"ActiveToolsManager 轮询异常: {ex}")
            await asyncio.sleep(self.POLL_INTERVAL_SEC)

    def register_provider(
        self,
        tool_id: str,
        probe: Callable[[], Optional[Dict[str, Any]]],
        stop: Optional[Callable[[], None]] = None,
        *,
        fallback_name: str = "",
        fallback_category: str = "开发工具",
        fallback_icon: str = "EXTENSION",
    ) -> None:
        with self._lock:
            self._providers[tool_id] = _ServiceProvider(
                tool_id=tool_id,
                probe=probe,
                stop=stop,
                fallback_name=fallback_name,
                fallback_category=fallback_category,
                fallback_icon=fallback_icon,
            )

    def register_builtin_providers(self) -> None:
        """注册独立于 UI 视图的全局常驻服务探针（不主动创建未初始化单例）。"""
        self.register_provider(
            "dev.github_accel",
            probe=self._probe_github_accel,
            stop=self._stop_github_accel,
            fallback_name="GitHub 加速",
            fallback_category="开发工具",
            fallback_icon="ROCKET_LAUNCH_ROUNDED",
        )
        self.register_provider(
            "dev.ftp_server",
            probe=self._probe_ftp_server,
            stop=self._stop_ftp_server,
            fallback_name="FTP / TFTP 服务与客户端",
            fallback_category="开发工具",
            fallback_icon="FOLDER_SHARED_ROUNDED",
        )
        self.register_provider(
            "dev.remote_manager",
            probe=self._probe_remote_manager,
            stop=self._stop_remote_manager,
            fallback_name="远程连接",
            fallback_category="开发工具",
            fallback_icon="TERMINAL_ROUNDED",
        )
        self.register_provider(
            "others.clipboard_history",
            probe=self._probe_clipboard_history,
            stop=self._stop_clipboard_history,
            fallback_name="剪贴板历史与智能路由",
            fallback_category="其他工具",
            fallback_icon="CONTENT_PASTE_SEARCH_ROUNDED",
        )
        self.register_provider(
            "others.reminder",
            probe=self._probe_reminder_service,
            stop=self._stop_reminder_service,
            fallback_name="定时提醒",
            fallback_category="其他工具",
            fallback_icon="ALARM_ON_ROUNDED",
        )

    @staticmethod
    def _probe_github_accel() -> Optional[Dict[str, Any]]:
        try:
            from services.github_accel_service import LocalGithubAccelProxy
        except Exception:
            return None
        singleton = getattr(LocalGithubAccelProxy, "_SINGLETON", None)
        if singleton is None or not bool(getattr(singleton, "is_running", False)):
            return None
        port = getattr(singleton, "port", "")
        conns = getattr(singleton, "total_requests", None)
        detail = f"代理 :{port}" if port else "代理运行中"
        if isinstance(conns, int) and conns > 0:
            detail = f"{detail} · {conns} 请求"
        return {"active": True, "status": "running", "detail": detail}

    @staticmethod
    def _stop_github_accel() -> None:
        try:
            from services.github_accel_service import LocalGithubAccelProxy
            singleton = getattr(LocalGithubAccelProxy, "_SINGLETON", None)
            if singleton is not None and bool(getattr(singleton, "is_running", False)):
                singleton.stop()
        except Exception as ex:
            logger.warning(f"停止 GitHub 加速服务失败: {ex}")

    @staticmethod
    def _probe_ftp_server() -> Optional[Dict[str, Any]]:
        try:
            from services.ftp_tftp_service import FtpTftpServerHub
        except Exception:
            return None
        hub = getattr(FtpTftpServerHub, "_INSTANCE", None)
        if hub is None:
            return None
        parts: List[str] = []
        ftp = getattr(hub, "ftp", None)
        tftp = getattr(hub, "tftp", None)
        if ftp is not None and bool(getattr(ftp, "is_running", False)):
            parts.append(f"FTP :{getattr(ftp, 'port', '')}")
        if tftp is not None and bool(getattr(tftp, "is_running", False)):
            parts.append(f"TFTP :{getattr(tftp, 'port', '')}")
        if not parts:
            return None
        return {"active": True, "status": "running", "detail": " / ".join(parts)}

    @staticmethod
    def _stop_ftp_server() -> None:
        try:
            from services.ftp_tftp_service import FtpTftpServerHub
            hub = getattr(FtpTftpServerHub, "_INSTANCE", None)
            if hub is not None and callable(getattr(hub, "stop_all", None)):
                hub.stop_all()
        except Exception as ex:
            logger.warning(f"停止 FTP/TFTP 服务失败: {ex}")

    @staticmethod
    def _probe_remote_manager() -> Optional[Dict[str, Any]]:
        try:
            from services.remote_session_hub import RemoteSessionHub
        except Exception:
            return None
        hub = getattr(RemoteSessionHub, "_singleton", None)
        if hub is None:
            return None
        list_tabs = getattr(hub, "list_tabs", None)
        if not callable(list_tabs):
            return None
        tabs = list_tabs() or []
        if not tabs:
            return None
        return {"active": True, "status": "running", "detail": f"{len(tabs)} 个连接会话"}

    @staticmethod
    def _stop_remote_manager() -> None:
        try:
            from services.remote_session_hub import RemoteSessionHub
            hub = getattr(RemoteSessionHub, "_singleton", None)
            if hub is not None and callable(getattr(hub, "close_all", None)):
                hub.close_all()
        except Exception as ex:
            logger.warning(f"关闭远程会话失败: {ex}")

    @staticmethod
    def _probe_clipboard_history() -> Optional[Dict[str, Any]]:
        try:
            from services.platform_productivity_service import ClipboardHistoryService
        except Exception:
            return None
        svc = getattr(ClipboardHistoryService, "_ACTIVE_INSTANCE", None)
        if svc is None or not bool(getattr(svc, "is_monitoring", False)):
            return None
        count = len(getattr(svc, "items", []) or [])
        return {
            "active": True,
            "status": "running",
            "detail": f"后台自动记录 · {count} 条历史",
        }

    @staticmethod
    def _stop_clipboard_history() -> None:
        try:
            from services.platform_productivity_service import ClipboardHistoryService
            svc = getattr(ClipboardHistoryService, "_ACTIVE_INSTANCE", None)
            if svc is not None:
                svc.stop_monitoring()
        except Exception as ex:
            logger.warning(f"停止剪贴板后台监听失败: {ex}")

    @staticmethod
    def _probe_reminder_service() -> Optional[Dict[str, Any]]:
        try:
            from services.reminder_service import ReminderService
        except Exception:
            return None
        svc = getattr(ReminderService, "_SINGLETON", None)
        if svc is None:
            return None
        summary = svc.get_keepalive_summary()
        if not summary.get("active"):
            return None
        return summary

    @staticmethod
    def _stop_reminder_service() -> None:
        try:
            from services.reminder_service import ReminderService
            svc = getattr(ReminderService, "_SINGLETON", None)
            if svc is not None:
                svc.pause_all_scheduler()
        except Exception as ex:
            logger.warning(f"暂停定时提醒后台调度失败: {ex}")

    # ------------------------------------------------------------------
    # 固定（常驻）开关、保留/回收视图
    # ------------------------------------------------------------------

    def is_pinned(self, tool_id: str) -> bool:
        with self._lock:
            return tool_id in self._pinned

    def set_pinned(self, tool_id: str, pinned: bool, *, config_service: Any = None) -> None:
        if not tool_id:
            return
        release_idle = False
        with self._lock:
            if pinned:
                self._pinned.add(tool_id)
            else:
                self._pinned.discard(tool_id)
                entry = self._retained.get(tool_id)
                if entry is not None:
                    st = self.view_status(entry.view)
                    if not st["busy"] and not entry.completed_notice:
                        release_idle = True
            cfg = config_service or self._config_service
            if cfg is not None:
                try:
                    cfg.set_config_value(_PIN_CONFIG_KEY, sorted(self._pinned))
                except Exception as ex:
                    logger.debug(f"持久化常驻工具配置失败: {ex}")

        if release_idle:
            self.release(tool_id, unpin=False)
        else:
            self.refresh_now(force=True)

    def try_retain(
        self,
        category_view: Any,
        category: str,
        sub_view_type: str,
        view_instance: Any,
        view_attr: Optional[str] = None,
    ) -> bool:
        """在分类页退出或切换工具前判定是否保留子视图；返回 False 时由调用方按原路径 cleanup。"""
        if view_instance is None or not sub_view_type:
            return False

        tool_id = self.tool_id_for(category, sub_view_type)
        with self._lock:
            if tool_id in self._releasing:
                return False
        st = self.view_status(view_instance)
        pinned = self.is_pinned(tool_id)

        if not st["busy"] and not pinned:
            # 若此前因任务完成保留，用户再次进入查看后已退出且未固定，则释放残留记录
            with self._lock:
                self._retained.pop(tool_id, None)
            self.refresh_now(force=True)
            return False

        evict_view = None
        with self._lock:
            now = time.time()
            existing = self._retained.get(tool_id)
            if existing is not None and existing.view is not view_instance:
                evict_view = existing.view
            self._retained[tool_id] = _RetainedEntry(
                tool_id=tool_id,
                category=category,
                sub_view_type=sub_view_type,
                view_attr=view_attr,
                category_view=category_view,
                view=view_instance,
                retained_at=existing.retained_at if existing else now,
                last_touch=now,
                was_busy=bool(st["busy"]) or (existing.was_busy if existing else False),
                completed_notice=False if st["busy"] else (existing.completed_notice if existing else False),
            )
            evict_extra = self._enforce_limit_locked(exclude_tool_id=tool_id)

        if evict_view is not None:
            self._safe_cleanup_view(evict_view)
        for view in evict_extra:
            self._safe_cleanup_view(view)

        self.refresh_now(force=True)
        return True

    def _enforce_limit_locked(self, *, exclude_tool_id: Optional[str] = None) -> List[Any]:
        """超过 MAX_RETAINED 时优先淘汰最久未用的非忙碌常驻视图。"""
        to_cleanup: List[Any] = []
        while len(self._retained) > self.MAX_RETAINED:
            candidates = [
                e for tid, e in self._retained.items() if tid != exclude_tool_id
            ]
            if not candidates:
                break
            idle_candidates = [
                e for e in candidates if not self.view_status(e.view)["busy"]
            ]
            victim = min(
                idle_candidates or candidates,
                key=lambda e: e.last_touch,
            )
            self._retained.pop(victim.tool_id, None)
            if victim.view_attr and victim.category_view is not None:
                try:
                    if getattr(victim.category_view, victim.view_attr, None) is victim.view:
                        setattr(victim.category_view, victim.view_attr, None)
                except Exception:
                    pass
            to_cleanup.append(victim.view)
        return to_cleanup

    def get_retained_view(self, tool_id: str) -> Optional[Any]:
        with self._lock:
            entry = self._retained.get(tool_id)
            if entry is None:
                return None
            entry.last_touch = time.time()
            return entry.view

    def forget_view(self, tool_id: str) -> None:
        with self._lock:
            self._retained.pop(tool_id, None)
        self.refresh_now(force=True)

    def release(self, tool_id: str, *, unpin: bool = True) -> bool:
        """强制停止并释放指定保活工具/后台服务。"""
        released = False
        view_to_cleanup = None
        provider: Optional[_ServiceProvider] = None
        entry: Optional[_RetainedEntry] = None

        with self._lock:
            if unpin and tool_id in self._pinned:
                self._pinned.discard(tool_id)
                if self._config_service is not None:
                    try:
                        self._config_service.set_config_value(_PIN_CONFIG_KEY, sorted(self._pinned))
                    except Exception:
                        pass
                released = True
            entry = self._retained.pop(tool_id, None)
            provider = self._providers.get(tool_id)
            self._releasing.add(tool_id)

        try:
            if entry is not None:
                released = True
                cv = entry.category_view
                view = entry.view
                # 若当前正好显示着该视图，通过分类页返回并让 _dispose_current_sub_view 走完整清理
                if cv is not None and getattr(cv, "current_sub_view", None) is view:
                    back_fn = getattr(cv, "_back_to_main", None) or getattr(cv, "_restore_main_view", None)
                    if callable(back_fn):
                        try:
                            back_fn()
                        except Exception as ex:
                            logger.warning(f"释放当前展示视图失败: {ex}")
                            view_to_cleanup = view
                    else:
                        view_to_cleanup = view
                else:
                    view_to_cleanup = view
                    if cv is not None and entry.view_attr:
                        try:
                            if getattr(cv, entry.view_attr, None) is view:
                                setattr(cv, entry.view_attr, None)
                        except Exception:
                            pass

            if view_to_cleanup is not None:
                self._safe_cleanup_view(view_to_cleanup)

            if provider is not None and callable(provider.stop):
                try:
                    info = provider.probe()
                    if info and info.get("active"):
                        provider.stop()
                        released = True
                except Exception as ex:
                    logger.warning(f"停止后台服务 {tool_id} 失败: {ex}")
        finally:
            with self._lock:
                self._releasing.discard(tool_id)

        self.refresh_now(force=True)
        return released

    def open(self, tool_id: str) -> None:
        """从活动面板跳转进入指定工具（若已保活则秒级恢复原实例）。"""
        if not tool_id or self._main_view is None:
            return
        open_fn = getattr(self._main_view, "_open_tool_by_id", None)
        if callable(open_fn):
            try:
                open_fn(tool_id)
            except Exception as ex:
                logger.warning(f"跳转打开工具 {tool_id} 失败: {ex}")

    # ------------------------------------------------------------------
    # 快照聚合、监听器通知与 FeatureCard 徽章刷新
    # ------------------------------------------------------------------

    def _resolve_meta(self, tool_id: str, provider: Optional[_ServiceProvider] = None) -> tuple[str, str, str]:
        meta = get_tool(tool_id)
        if meta is not None:
            return meta.name, meta.category, meta.icon
        if provider is not None and provider.fallback_name:
            return provider.fallback_name, provider.fallback_category, provider.fallback_icon
        return tool_id, "", "EXTENSION"

    def snapshot(self) -> List[ActiveToolInfo]:
        """构建当前所有保活视图与运行中后台服务的统一状态快照。"""
        with self._lock:
            retained_items = list(self._retained.values())
            providers = list(self._providers.values())
            pinned_set = set(self._pinned)

        items_by_id: Dict[str, ActiveToolInfo] = {}

        for entry in retained_items:
            st = self.view_status(entry.view)
            is_pinned = entry.tool_id in pinned_set
            if st["busy"]:
                entry.was_busy = True
                entry.completed_notice = False
                status = st["status"]
            elif entry.was_busy:
                entry.completed_notice = True
                status = "done"
            elif is_pinned:
                status = "pinned"
            else:
                status = "done"

            name, cat, icon = self._resolve_meta(entry.tool_id)
            detail = st["detail"]
            if not detail:
                if status == "done":
                    detail = "后台任务已完成"
                elif status == "pinned":
                    detail = "已固定后台保活"

            items_by_id[entry.tool_id] = ActiveToolInfo(
                tool_id=entry.tool_id,
                name=name,
                category=cat,
                icon=icon,
                status=status,
                detail=detail,
                progress=st["progress"],
                is_busy=bool(st["busy"]),
                is_pinned=is_pinned,
                has_retained_view=True,
                can_release=True,
                updated_at=entry.last_touch,
            )

        for prov in providers:
            try:
                p_info = prov.probe()
            except Exception:
                p_info = None
            if not p_info or not p_info.get("active"):
                continue

            existing = items_by_id.get(prov.tool_id)
            p_detail = str(p_info.get("detail") or "")
            if existing is not None:
                # 视图已保活且后台服务也在跑：合并更丰富的状态细节
                existing.is_busy = True
                existing.status = str(p_info.get("status") or "running")
                if p_detail:
                    existing.detail = p_detail
                continue

            name, cat, icon = self._resolve_meta(prov.tool_id, prov)
            items_by_id[prov.tool_id] = ActiveToolInfo(
                tool_id=prov.tool_id,
                name=name,
                category=cat,
                icon=icon,
                status=str(p_info.get("status") or "running"),
                detail=p_detail or "后台服务运行中",
                progress=self._normalize_progress(p_info.get("progress")),
                is_busy=True,
                is_pinned=prov.tool_id in pinned_set,
                has_retained_view=False,
                can_release=callable(prov.stop),
            )

        # 排序规则：运行中 > 已完成 > 后台常驻，同状态按最近更新倒序
        order = {"running": 0, "done": 1, "paused": 2, "pinned": 3}
        result = sorted(
            items_by_id.values(),
            key=lambda x: (order.get(x.status, 9), -x.updated_at, x.name),
        )
        return result

    def add_listener(self, cb: Callable[[List[ActiveToolInfo]], None]) -> None:
        if not callable(cb):
            return
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)
        try:
            cb(self.snapshot())
        except Exception:
            pass

    def remove_listener(self, cb: Callable[[List[ActiveToolInfo]], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def last_snapshot(self) -> List[ActiveToolInfo]:
        """返回最近一次刷新的缓存快照，供批量构建卡片时免探测读取。"""
        with self._lock:
            return list(self._last_snapshot)

    def refresh_now(self, *, force: bool = False) -> List[ActiveToolInfo]:
        snap = self.snapshot()
        sig = tuple(
            (i.tool_id, i.status, i.detail, i.progress, i.is_pinned, i.has_retained_view)
            for i in snap
        )
        with self._lock:
            changed = force or (sig != self._last_signature)
            self._last_signature = sig
            self._last_snapshot = list(snap)
            listeners = list(self._listeners)

        self._apply_card_badges(snap)
        if changed:
            for cb in listeners:
                try:
                    cb(snap)
                except Exception as ex:
                    logger.debug(f"ActiveTools 监听器通知失败: {ex}")
        return snap

    def _apply_card_badges(self, snap: List[ActiveToolInfo]) -> None:
        """同步可见 FeatureCard 上的运行状态徽章，不触发整页重建。"""
        try:
            from components.feature_card import iter_live_cards
        except Exception:
            return

        by_id = {info.tool_id: info for info in snap}
        with self._lock:
            pinned_set = set(self._pinned)

        for card in iter_live_cards():
            tid = getattr(card, "tool_id", None)
            if not tid:
                continue
            info = by_id.get(tid)
            is_pin = tid in pinned_set
            # 若卡片自身处于可交互页面且已挂载，刷新运行角标与固定态
            setter = getattr(card, "set_running_state", None)
            if callable(setter):
                try:
                    setter(info, is_pinned=is_pin)
                except Exception:
                    pass
            # 若卡片尚未销毁但未在 page 树上，仅跳过 UI update（FeatureCard 内部用 is_control_mounted 防护）

    @staticmethod
    def _safe_cleanup_view(view: Any) -> None:
        cleanup = getattr(view, "cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception as ex:
                logger.warning(f"清理保活视图资源失败: {ex}")

    def shutdown(self) -> None:
        """应用退出时停掉轮询并彻底释放所有保活视图。"""
        self._stop_event.set()
        with self._lock:
            retained = list(self._retained.values())
            self._retained.clear()
            self._listeners.clear()
        for entry in retained:
            self._safe_cleanup_view(entry.view)


def get_active_tools_manager() -> ActiveToolsManager:
    """便捷函数：获取全局 ActiveToolsManager 单例。"""
    return ActiveToolsManager.instance()
