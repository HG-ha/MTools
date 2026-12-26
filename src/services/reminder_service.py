# -*- coding: utf-8 -*-
"""定时提醒与桌面通知后台调度服务（零新增依赖）。

支持提醒模式：
- countdown : 倒计时提醒（如 5 分钟 / 25 分钟番茄钟 / 1 小时后）
- once      : 单次定点提醒（指定日期 YYYY-MM-DD + 时间 HH:MM，留空日期自动取最近一次）
- interval  : 固定间隔循环提醒（如每隔 45 分钟久坐喝水提醒）
- daily     : 每天固定时间提醒（如每天 18:00 日报打卡）
- weekdays  : 工作日固定时间提醒（周一至周五 HH:MM）
- cron      : 高级 Cron 表达式循环提醒（复用项目内置 croniter）
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from utils.desktop_notifier import deliver_reminder_notification
from utils.logger import logger

SCHEDULE_TYPE_LABELS: Dict[str, str] = {
    "countdown": "倒计时",
    "once": "单次定点",
    "interval": "间隔循环",
    "daily": "每天定点",
    "weekdays": "工作日定点",
    "cron": "Cron 循环",
}


def format_remaining_seconds(seconds: float) -> str:
    """将剩余秒数格式化为紧凑中文倒计时（如 `14分08秒` / `2小时15分`）。"""
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec}秒"
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}分{rem_s:02d}秒"
    hrs, rem_m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}小时{rem_m:02d}分"
    days, rem_h = divmod(hrs, 24)
    return f"{days}天{rem_h}小时"


def parse_hhmm(time_str: str) -> tuple[int, int, int]:
    """解析 HH:MM 或 HH:MM:SS 字符串，非法时抛出 ValueError。"""
    raw = (time_str or "").strip().replace("：", ":")
    parts = raw.split(":")
    if len(parts) not in (2, 3):
        raise ValueError("时间格式需为 HH:MM（如 09:30 或 18:00）")
    hh = int(parts[0])
    mm = int(parts[1])
    ss = int(parts[2]) if len(parts) == 3 else 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
        raise ValueError("时间数值超出有效范围（00:00 ~ 23:59）")
    return hh, mm, ss


class ReminderService:
    """进程级定时提醒后台调度与持久化引擎。"""

    MAX_HISTORY = 60
    OVERDUE_GRACE_SEC = 600.0  # 10 分钟内苏醒自动补发；更早的过期任务跳过刷屏并推进到下一周期

    _SINGLETON_LOCK = threading.RLock()
    _SINGLETON: Optional["ReminderService"] = None

    @classmethod
    def instance(cls, config_service: Any = None) -> "ReminderService":
        with cls._SINGLETON_LOCK:
            if cls._SINGLETON is None:
                cls._SINGLETON = cls(config_service=config_service)
            elif config_service is not None and cls._SINGLETON.config_service is None:
                cls._SINGLETON.config_service = config_service
            return cls._SINGLETON

    @classmethod
    def reset_singleton_for_tests(cls) -> None:
        with cls._SINGLETON_LOCK:
            inst = cls._SINGLETON
            cls._SINGLETON = None
        if inst is not None:
            inst.stop_scheduler()

    def __init__(
        self,
        config_service: Any = None,
        *,
        store_path: Optional[Path] = None,
        now_fn: Optional[Callable[[], float]] = None,
        notifier_fn: Optional[Callable[..., dict[str, bool]]] = None,
    ) -> None:
        self.config_service = config_service
        if store_path is not None:
            self.store_path = Path(store_path)
        elif config_service is not None and hasattr(config_service, "get_data_dir"):
            self.store_path = Path(config_service.get_data_dir()) / "reminders.json"
        else:
            self.store_path = Path.cwd() / "reminders.json"

        self._now_fn = now_fn or time.time
        self._notifier_fn = notifier_fn or deliver_reminder_notification
        self._tray_provider: Optional[Callable[[], Any]] = None
        self._in_app_callback: Optional[Callable[[dict[str, Any]], None]] = None

        self._lock = threading.RLock()
        self._listeners: List[Callable[[], None]] = []
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._manually_paused = False

        self.reminders: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []
        self._load_from_disk()
        self._reconcile_overdue_on_boot()

    # ------------------------------------------------------------------
    # 外部钩子与持久化
    # ------------------------------------------------------------------

    def set_tray_provider(self, fn: Optional[Callable[[], Any]]) -> None:
        self._tray_provider = fn

    def set_in_app_callback(self, fn: Optional[Callable[[dict[str, Any]], None]]) -> None:
        self._in_app_callback = fn

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _notify_listeners(self) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass
        self._refresh_active_tools_badge()

    @staticmethod
    def _refresh_active_tools_badge() -> None:
        try:
            from services.active_tools_service import ActiveToolsManager
            mgr = getattr(ActiveToolsManager, "_instance", None)
            if mgr is not None:
                mgr.refresh_now(force=True)
        except Exception:
            pass

    def _load_from_disk(self) -> None:
        if not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_r = data.get("reminders")
                raw_h = data.get("history")
                if isinstance(raw_r, list):
                    self.reminders = [x for x in raw_r if isinstance(x, dict) and x.get("id")]
                if isinstance(raw_h, list):
                    self.history = [x for x in raw_h if isinstance(x, dict)][: self.MAX_HISTORY]
        except Exception as ex:
            logger.warning(f"加载定时提醒数据失败: {ex}")

    def _save_locked(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "reminders": self.reminders,
            "history": self.history[: self.MAX_HISTORY],
        }
        tmp = self.store_path.with_name(f".{self.store_path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    # ------------------------------------------------------------------
    # 时间推算引擎
    # ------------------------------------------------------------------

    @staticmethod
    def compute_next_fire_ts(rule: Dict[str, Any], base_ts: float) -> Optional[float]:
        """根据规则和基准时间戳计算下一次触发的 Unix 时间戳。"""
        stype = str(rule.get("schedule_type") or "countdown")
        base_dt = datetime.fromtimestamp(base_ts)

        if stype == "countdown":
            dur = max(1, int(rule.get("duration_seconds") or 300))
            return base_ts + dur

        if stype == "interval":
            iv = max(10, int(rule.get("interval_seconds") or 1800))
            return base_ts + iv

        if stype == "once":
            hh, mm, ss = parse_hhmm(str(rule.get("time_of_day") or "09:00"))
            date_str = str(rule.get("target_date") or "").strip()
            if date_str:
                dt_date = datetime.strptime(date_str, "%Y-%m-%d").date()
                target_dt = datetime(dt_date.year, dt_date.month, dt_date.day, hh, mm, ss)
                return target_dt.timestamp()
            candidate = base_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if candidate.timestamp() <= base_ts:
                candidate += timedelta(days=1)
            return candidate.timestamp()

        if stype == "daily":
            hh, mm, ss = parse_hhmm(str(rule.get("time_of_day") or "09:00"))
            candidate = base_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if candidate.timestamp() <= base_ts:
                candidate += timedelta(days=1)
            return candidate.timestamp()

        if stype == "weekdays":
            hh, mm, ss = parse_hhmm(str(rule.get("time_of_day") or "09:00"))
            candidate = base_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if candidate.timestamp() <= base_ts:
                candidate += timedelta(days=1)
            while candidate.weekday() >= 5:  # 5=周六, 6=周日
                candidate += timedelta(days=1)
            return candidate.timestamp()

        if stype == "cron":
            expr = str(rule.get("cron_expr") or "").strip()
            if not expr:
                raise ValueError("请输入有效的 Cron 表达式")
            from croniter import croniter
            if not croniter.is_valid(expr):
                raise ValueError(f"无效的 Cron 表达式: {expr}")
            itr = croniter(expr, base_dt)
            nxt = itr.get_next(datetime)
            return nxt.timestamp()

        raise ValueError(f"不支持的提醒类型: {stype}")

    @staticmethod
    def describe_rule(rule: Dict[str, Any]) -> str:
        """生成人类易读的周期描述标签。"""
        stype = str(rule.get("schedule_type") or "countdown")
        if stype == "countdown":
            dur = int(rule.get("duration_seconds") or 0)
            return f"倒计时 {format_remaining_seconds(dur)}"
        if stype == "interval":
            iv = int(rule.get("interval_seconds") or 0)
            return f"每隔 {format_remaining_seconds(iv)}"
        if stype == "once":
            d = str(rule.get("target_date") or "").strip()
            t = str(rule.get("time_of_day") or "")
            return f"单次 {d} {t}".strip()
        if stype == "daily":
            return f"每天 {rule.get('time_of_day', '')}"
        if stype == "weekdays":
            return f"工作日 {rule.get('time_of_day', '')}"
        if stype == "cron":
            return f"Cron ({rule.get('cron_expr', '')})"
        return SCHEDULE_TYPE_LABELS.get(stype, stype)

    def _reconcile_overdue_on_boot(self) -> None:
        """启动时对齐陈旧过期任务：超过宽限期的周期任务自动推进到未来，一次性过期任务标记已错过。"""
        now = self._now_fn()
        changed = False
        with self._lock:
            for r in self.reminders:
                if not r.get("enabled"):
                    continue
                nxt = r.get("next_fire_ts")
                if not isinstance(nxt, (int, float)):
                    continue
                overdue = now - float(nxt)
                if overdue > self.OVERDUE_GRACE_SEC:
                    stype = r.get("schedule_type", "countdown")
                    if stype in ("interval", "daily", "weekdays", "cron"):
                        try:
                            r["next_fire_ts"] = self.compute_next_fire_ts(r, now)
                            changed = True
                        except Exception:
                            r["enabled"] = False
                            changed = True
                    else:
                        r["enabled"] = False
                        r["next_fire_ts"] = None
                        r["last_status"] = "missed"
                        changed = True
            if changed:
                self._save_locked()

    # ------------------------------------------------------------------
    # CRUD 与快捷操作
    # ------------------------------------------------------------------

    def create_reminder(
        self,
        title: str,
        message: str = "",
        *,
        schedule_type: str = "countdown",
        duration_seconds: int = 300,
        interval_seconds: int = 2700,
        time_of_day: str = "09:00",
        target_date: str = "",
        cron_expr: str = "",
        system_notify: bool = True,
        corner_banner: bool = True,
        play_sound: bool = True,
        sticky_banner: bool = False,
        auto_start_scheduler: bool = True,
    ) -> Dict[str, Any]:
        clean_title = (title or "").strip() or "定时提醒"
        clean_msg = (message or "").strip()
        stype = (schedule_type or "countdown").strip().lower()
        if stype not in SCHEDULE_TYPE_LABELS:
            raise ValueError(f"不支持的提醒方式: {stype}")

        now = self._now_fn()
        rule: Dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "title": clean_title,
            "message": clean_msg,
            "schedule_type": stype,
            "duration_seconds": max(1, int(duration_seconds)),
            "interval_seconds": max(10, int(interval_seconds)),
            "time_of_day": (time_of_day or "09:00").strip().replace("：", ":"),
            "target_date": (target_date or "").strip(),
            "cron_expr": (cron_expr or "").strip(),
            "system_notify": bool(system_notify),
            "corner_banner": bool(corner_banner),
            "play_sound": bool(play_sound),
            "sticky_banner": bool(sticky_banner),
            "enabled": True,
            "fire_count": 0,
            "created_at": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
            "last_fired_at": "",
            "last_status": "scheduled",
        }
        next_ts = self.compute_next_fire_ts(rule, now)
        if stype == "once" and next_ts is not None and next_ts <= now:
            raise ValueError("指定的单次提醒时间早于当前时间，请调整日期或时间")
        rule["next_fire_ts"] = next_ts

        with self._lock:
            self._manually_paused = False
            self.reminders.insert(0, rule)
            self._save_locked()

        if auto_start_scheduler:
            self.ensure_scheduler_running()
        self._wake_event.set()
        self._notify_listeners()
        return dict(rule)

    def list_reminders(self, filter_mode: str = "all") -> List[Dict[str, Any]]:
        now = self._now_fn()
        mode = (filter_mode or "all").strip().lower()
        with self._lock:
            items = [dict(r) for r in self.reminders]

        if mode == "active":
            items = [r for r in items if r.get("enabled") and r.get("next_fire_ts")]
        elif mode == "inactive":
            items = [r for r in items if not r.get("enabled")]

        # 启用中的按最近触发时间升序排列，已停用的排在后面
        def _sort_key(r: Dict[str, Any]):
            en = bool(r.get("enabled") and r.get("next_fire_ts"))
            nxt = float(r["next_fire_ts"]) if en else float("inf")
            return (0 if en else 1, nxt)

        items.sort(key=_sort_key)
        for r in items:
            r["rule_summary"] = self.describe_rule(r)
            nxt = r.get("next_fire_ts")
            if r.get("enabled") and isinstance(nxt, (int, float)):
                rem = max(0.0, float(nxt) - now)
                r["remaining_seconds"] = rem
                r["remaining_label"] = format_remaining_seconds(rem)
                r["next_fire_str"] = datetime.fromtimestamp(float(nxt)).strftime("%Y-%m-%d %H:%M:%S")
            else:
                r["remaining_seconds"] = None
                r["remaining_label"] = "已完成" if r.get("last_status") == "completed" else "已暂停"
                r["next_fire_str"] = ""
        return items

    def list_history(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(h) for h in self.history]

    def clear_history(self) -> int:
        with self._lock:
            n = len(self.history)
            self.history.clear()
            self._save_locked()
        self._notify_listeners()
        return n

    def toggle_reminder(self, reminder_id: str, enabled: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        now = self._now_fn()
        updated: Optional[Dict[str, Any]] = None
        with self._lock:
            for r in self.reminders:
                if r.get("id") == reminder_id:
                    target_en = (not bool(r.get("enabled"))) if enabled is None else bool(enabled)
                    if target_en:
                        cand = dict(r)
                        cand["enabled"] = True
                        if cand.get("schedule_type") == "once" and cand.get("target_date"):
                            try:
                                ts = self.compute_next_fire_ts(cand, now)
                                if ts is not None and ts <= now:
                                    cand["target_date"] = ""
                            except Exception:
                                cand["target_date"] = ""
                        next_ts = self.compute_next_fire_ts(cand, now)
                        # 校验并计算成功后才一次性提交内存变更，避免异常导致半修改脏状态
                        r["target_date"] = cand.get("target_date", r.get("target_date"))
                        r["enabled"] = True
                        r["next_fire_ts"] = next_ts
                        r["last_status"] = "scheduled"
                        self._manually_paused = False
                    else:
                        r["enabled"] = False
                        r["next_fire_ts"] = None
                        r["last_status"] = "paused"
                    updated = dict(r)
                    self._save_locked()
                    break

        if updated is not None:
            if updated.get("enabled"):
                self.ensure_scheduler_running()
            self._wake_event.set()
            self._notify_listeners()
        return updated

    def snooze_reminder(self, reminder_id: str, minutes: int = 5) -> Optional[Dict[str, Any]]:
        """将指定提醒（包括刚触发完毕的单次提醒）延后 N 分钟再次提醒。"""
        mins = max(1, int(minutes))
        now = self._now_fn()
        updated: Optional[Dict[str, Any]] = None
        with self._lock:
            for r in self.reminders:
                if r.get("id") == reminder_id:
                    r["enabled"] = True
                    r["next_fire_ts"] = now + mins * 60.0
                    r["last_status"] = f"snoozed_{mins}m"
                    self._manually_paused = False
                    updated = dict(r)
                    self._save_locked()
                    break
        if updated is not None:
            self.ensure_scheduler_running()
            self._wake_event.set()
            self._notify_listeners()
        return updated

    def delete_reminder(self, reminder_id: str) -> bool:
        removed = False
        with self._lock:
            before = len(self.reminders)
            self.reminders = [r for r in self.reminders if r.get("id") != reminder_id]
            if len(self.reminders) != before:
                removed = True
                self._save_locked()
        if removed:
            self._wake_event.set()
            self._notify_listeners()
        return removed

    # ------------------------------------------------------------------
    # 触发投递与调度循环
    # ------------------------------------------------------------------

    def send_test_notification(
        self,
        title: str = "MTools 定时提醒测试",
        message: str = "桌面通知与右上角悬浮提醒卡工作正常",
    ) -> dict[str, bool]:
        tray = self._tray_provider() if callable(self._tray_provider) else None
        return self._notifier_fn(
            title,
            message,
            use_system_notification=True,
            use_corner_banner=True,
            use_sound=True,
            sticky_banner=False,
            tray_icon=tray,
        )

    def trigger_reminder_now(self, reminder_id: str) -> bool:
        """立即手动触发一次指定提醒（不影响原有周期计划）。"""
        with self._lock:
            target = next((dict(r) for r in self.reminders if r.get("id") == reminder_id), None)
        if target is None:
            return False
        self._deliver_one(target, is_manual_test=True)
        return True

    def _deliver_one(self, rule: Dict[str, Any], *, is_manual_test: bool = False) -> None:
        rid = str(rule.get("id") or "")
        title = str(rule.get("title") or "定时提醒")
        msg = str(rule.get("message") or "").strip() or f"{self.describe_rule(rule)} · 时间已到"
        tray = self._tray_provider() if callable(self._tray_provider) else None

        try:
            self._notifier_fn(
                title,
                msg,
                use_system_notification=bool(rule.get("system_notify", True)),
                use_corner_banner=bool(rule.get("corner_banner", True)),
                use_sound=bool(rule.get("play_sound", True)),
                sticky_banner=bool(rule.get("sticky_banner", False)),
                tray_icon=tray,
                on_snooze=(lambda mins, target_id=rid: self.snooze_reminder(target_id, minutes=mins)) if rid else None,
            )
        except Exception as ex:
            logger.warning(f"发送定时提醒通知异常: {ex}")

        if callable(self._in_app_callback):
            try:
                self._in_app_callback({"id": rid, "title": title, "message": msg, "manual": is_manual_test})
            except Exception:
                pass

    def tick_once(self) -> List[Dict[str, Any]]:
        """执行一次到期扫描（供后台线程每秒调用，也可在单元测试中无等待确定性驱动）。"""
        now = self._now_fn()
        due_list: List[Dict[str, Any]] = []

        with self._lock:
            if self._manually_paused:
                return []
            changed = False
            for r in self.reminders:
                if not r.get("enabled"):
                    continue
                nxt = r.get("next_fire_ts")
                if not isinstance(nxt, (int, float)) or float(nxt) > now:
                    continue

                due_copy = dict(r)
                due_list.append(due_copy)

                fired_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
                r["fire_count"] = int(r.get("fire_count") or 0) + 1
                r["last_fired_at"] = fired_str

                stype = str(r.get("schedule_type") or "countdown")
                if stype in ("interval", "daily", "weekdays", "cron"):
                    try:
                        r["next_fire_ts"] = self.compute_next_fire_ts(r, now)
                        r["last_status"] = "scheduled"
                    except Exception:
                        r["enabled"] = False
                        r["next_fire_ts"] = None
                        r["last_status"] = "error"
                else:
                    r["enabled"] = False
                    r["next_fire_ts"] = None
                    r["last_status"] = "completed"

                self.history.insert(
                    0,
                    {
                        "reminder_id": r.get("id", ""),
                        "title": r.get("title", "定时提醒"),
                        "message": r.get("message", ""),
                        "rule_summary": self.describe_rule(r),
                        "fired_at": fired_str,
                    },
                )
                self.history = self.history[: self.MAX_HISTORY]
                changed = True

            if changed:
                self._save_locked()

        for item in due_list:
            self._deliver_one(item)

        if due_list:
            self._notify_listeners()
        return due_list

    @property
    def is_scheduler_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self._manually_paused)

    def active_pending_count(self) -> int:
        with self._lock:
            return sum(1 for r in self.reminders if r.get("enabled") and r.get("next_fire_ts"))

    def get_keepalive_summary(self) -> Dict[str, Any]:
        """供 ActiveToolsManager 探测当前后台待触发提醒概况。"""
        with self._lock:
            if self._manually_paused:
                return {"active": False}
            enabled_items = [
                dict(r) for r in self.reminders if r.get("enabled") and isinstance(r.get("next_fire_ts"), (int, float))
            ]
        if not enabled_items:
            return {"active": False}

        enabled_items.sort(key=lambda x: float(x["next_fire_ts"]))
        nearest = enabled_items[0]
        hhmm = datetime.fromtimestamp(float(nearest["next_fire_ts"])).strftime("%H:%M")
        short_title = (nearest.get("title") or "提醒")[:12]
        detail = f"{len(enabled_items)} 项待提醒 · 下次 {hhmm} ({short_title})"
        return {
            "active": True,
            "status": "running",
            "count": len(enabled_items),
            "detail": detail,
        }

    def ensure_scheduler_running(self) -> bool:
        """若有待触发的启用提醒，确保后台守护调度线程已运行。"""
        with self._lock:
            if self.active_pending_count() <= 0 or self._manually_paused:
                return False
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._wake_event.clear()

            def _loop() -> None:
                while not self._stop_event.is_set():
                    try:
                        self.tick_once()
                    except Exception as ex:
                        logger.debug(f"定时提醒调度循环异常: {ex}")
                    if self.active_pending_count() <= 0 or self._manually_paused:
                        break
                    self._wake_event.wait(timeout=1.0)
                    self._wake_event.clear()
                self._refresh_active_tools_badge()

            self._thread = threading.Thread(target=_loop, name="MToolsReminderScheduler", daemon=True)
            self._thread.start()

        try:
            from utils.lifecycle import AppLifecycleRegistry
            AppLifecycleRegistry.register("reminder_service", self.stop_scheduler)
        except Exception:
            pass
        self._refresh_active_tools_badge()
        return True

    def pause_all_scheduler(self) -> None:
        """由顶部活动工具管理面板点击「释放/停止」时调用：暂停后台提醒调度。"""
        with self._lock:
            self._manually_paused = True
        self._wake_event.set()
        self._notify_listeners()

    def resume_scheduler(self) -> bool:
        with self._lock:
            self._manually_paused = False
        ok = self.ensure_scheduler_running()
        self._notify_listeners()
        return ok

    def stop_scheduler(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.0)
            except Exception:
                pass
        self._thread = None
