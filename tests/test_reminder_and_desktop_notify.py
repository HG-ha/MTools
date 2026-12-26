# -*- coding: utf-8 -*-
"""定时提醒服务、跨平台无焦点抢占桌面通知、后台常驻指示、视图交互与 MCP 接口回归测试。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import MagicMock

import flet as ft

from services.active_tools_service import ActiveToolsManager
from services.config_service import ConfigService
from services.reminder_service import ReminderService
from utils import desktop_notifier
from views.others.others_view import OthersView
from views.others.reminder_view import ReminderView


class _IsolatedConfig:
    def __init__(self, data_dir: Path) -> None:
        self._dir = data_dir
        self._data: dict = {}

    def get_data_dir(self) -> Path:
        return self._dir

    def get_output_dir(self) -> Path:
        out = self._dir / "out"
        out.mkdir(parents=True, exist_ok=True)
        return out

    def get_config_value(self, key: str, default=None):
        return self._data.get(key, default)

    def set_config_value(self, key: str, value) -> bool:
        self._data[key] = value
        return True

    def save_config(self) -> bool:
        return True

    def record_tool_usage(self, name: str) -> None:
        pass

    def is_tool_pinned(self, tool_id: str) -> bool:
        return False


def _mock_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.services = []
    p.theme_mode = ft.ThemeMode.DARK
    p.width = 1200.0
    p.height = 800.0
    p.window = MagicMock()
    p.window.width = 1200
    p.window.height = 800
    p._reminder_service = None
    return p


def test_reminder_service_all_schedule_modes_snooze_and_overdue_recovery() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_reminder_svc_"))
    store = tmp_dir / "reminders.json"
    # 固定基准时刻：2026-12-11 周五 10:00:00
    base_dt = datetime(2026, 12, 11, 10, 0, 0)
    clock = [base_dt.timestamp()]
    delivered: list[tuple[str, str]] = []

    def _fake_notify(title: str, message: str, **_kwargs):
        delivered.append((title, message))
        return {"system_notification": True, "corner_banner": True, "sound": True}

    svc = ReminderService(
        store_path=store,
        now_fn=lambda: clock[0],
        notifier_fn=_fake_notify,
    )
    try:
        # 1. 倒计时提醒（5 分钟）
        r_cd = svc.create_reminder("泡茶提醒", "水开了", schedule_type="countdown", duration_seconds=300, auto_start_scheduler=False)
        assert r_cd["next_fire_ts"] == clock[0] + 300

        # 2. 工作日提醒：周五 09:55 已过，下一次应自动跳过周六/周日落在下周一 (2026-12-14 09:55)
        r_wd = svc.create_reminder("晨会准备", "同步进展", schedule_type="weekdays", time_of_day="09:55", auto_start_scheduler=False)
        wd_dt = datetime.fromtimestamp(r_wd["next_fire_ts"])
        assert wd_dt.weekday() == 0 and wd_dt.hour == 9 and wd_dt.minute == 55

        # 3. 间隔循环提醒（每 30 分钟）
        r_iv = svc.create_reminder("久坐活动", "站起来走走", schedule_type="interval", interval_seconds=1800, auto_start_scheduler=False)

        # 4. Cron 表达式提醒
        r_cron = svc.create_reminder("整点巡检", "", schedule_type="cron", cron_expr="0 * * * *", auto_start_scheduler=False)
        assert datetime.fromtimestamp(r_cron["next_fire_ts"]).hour == 11

        # 推进时钟 5 分钟：倒计时触发一次后自动标记 completed，循环提醒继续等待
        clock[0] += 301
        due = svc.tick_once()
        assert len(due) == 1 and due[0]["id"] == r_cd["id"]
        assert delivered[-1] == ("泡茶提醒", "水开了")
        cd_after = next(x for x in svc.list_reminders("all") if x["id"] == r_cd["id"])
        assert cd_after["enabled"] is False and cd_after["last_status"] == "completed"

        # 用户在悬浮横幅点击「稍后 5 分钟」：已完成的一次性提醒也应重新激活并于 5 分钟后再次触发
        snoozed = svc.snooze_reminder(r_cd["id"], minutes=5)
        assert snoozed is not None and snoozed["enabled"] is True
        clock[0] += 301
        due2 = svc.tick_once()
        assert any(x["id"] == r_cd["id"] for x in due2)
        assert len(svc.list_history()) == 2

        # 推进到 +31 分钟：间隔循环提醒触发并自动推进下一次时间，绝不停用
        clock[0] = base_dt.timestamp() + 1805
        due3 = svc.tick_once()
        assert any(x["id"] == r_iv["id"] for x in due3)
        iv_after = next(x for x in svc.list_reminders("active") if x["id"] == r_iv["id"])
        assert iv_after["enabled"] is True and iv_after["next_fire_ts"] > clock[0]

        # 模拟关机 2 天后重启：一次性过期提醒应标记 missed 不刷屏，循环提醒自动对齐到未来时刻
        svc.create_reminder("临时单次", "", schedule_type="countdown", duration_seconds=60, auto_start_scheduler=False)
        svc.stop_scheduler()
        clock[0] += 2 * 86400
        svc_reboot = ReminderService(
            store_path=store,
            now_fn=lambda: clock[0],
            notifier_fn=_fake_notify,
        )
        before_cnt = len(delivered)
        svc_reboot.tick_once()
        assert len(delivered) == before_cnt
        for active_r in svc_reboot.list_reminders("active"):
            assert active_r["next_fire_ts"] > clock[0]
    finally:
        svc.stop_scheduler()


def test_reminder_keepalive_active_tools_and_mcp_and_view() -> None:
    ReminderService.reset_singleton_for_tests()
    mgr = ActiveToolsManager.reset_for_tests()
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_reminder_ui_"))
    cfg = _IsolatedConfig(tmp_dir)
    page = _mock_page()

    sent_box: list[str] = []
    svc = ReminderService.instance(cfg)
    svc._notifier_fn = lambda title, msg, **_kw: (sent_box.append(f"{title}:{msg}"), {"system_notification": True})[1]
    page._reminder_service = svc

    try:
        # 初始无提醒时不应出现在运行中列表
        assert not any(x.tool_id == "others.reminder" for x in mgr.snapshot())

        view = ReminderView(page, config_service=cfg)  # type: ignore[arg-type]
        view._quick_add_countdown(15, "15 分钟番茄专注")
        assert svc.active_pending_count() == 1

        # ActiveToolsManager 应实时探测到后台守候中的定时提醒
        snap = mgr.snapshot()
        rem_info = next((x for x in snap if x.tool_id == "others.reminder"), None)
        assert rem_info is not None
        assert rem_info.status == "running"
        assert "1 项待提醒" in rem_info.detail

        # 跨工具文本流转
        view.set_text("下午三点评审\n准备压测报告与架构图")
        assert view.title_input.value == "下午三点评审"
        assert "压测报告" in (view.msg_input.value or "")
        view._on_test_notify_click()
        assert any("下午三点评审" in s for s in sent_box)
        view.cleanup()

        # OthersView 1:1 卡片对齐与路由打开校验
        real_cfg = ConfigService()
        real_cfg.get_data_dir = lambda: tmp_dir
        ov = OthersView(page, real_cfg, ft.Container())
        assert len(ov.content.controls[0].controls) == len(ov._drop_tool_map)
        ov.open_tool("reminder")
        assert ov.current_sub_view_type == "reminder"
        assert isinstance(ov.current_sub_view, ReminderView)
        ov._restore_main_view()

        # MCP 处理器完整增删查校验
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime

        init_runtime(cfg)  # type: ignore[arg-type]
        r_create = json.loads(
            call_handler(
                "mtools_others",
                action="reminder",
                reminder_op="create",
                title="提交周报",
                text="周五下班前发送",
                schedule_type="daily",
                time_of_day="17:30",
            )
        )
        assert r_create["ok"] is True
        new_id = r_create["reminder"]["id"]

        r_list = json.loads(call_handler("mtools_others", action="reminder", reminder_op="list"))
        assert r_list["ok"] is True and r_list["active_count"] >= 2

        r_del = json.loads(
            call_handler("mtools_others", action="reminder", reminder_op="delete", reminder_id=new_id)
        )
        assert r_del["ok"] is True and r_del["deleted"] is True

        # 活动工具面板点击释放时暂停后台调度
        assert mgr.release("others.reminder") is True
        assert not any(x.tool_id == "others.reminder" for x in mgr.snapshot())
    finally:
        ReminderService.reset_singleton_for_tests()
        ActiveToolsManager.reset_for_tests()


def test_cross_platform_desktop_notifier_command_safety(monkeypatch) -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        res = MagicMock()
        res.returncode = 0
        return res

    monkeypatch.setattr(desktop_notifier.subprocess, "run", _fake_run)
    monkeypatch.setattr(desktop_notifier.shutil, "which", lambda name: f"/usr/bin/{name}")

    # macOS 参数化 osascript 防注入校验（标题含双引号、单引号与换行）
    monkeypatch.setattr(desktop_notifier.sys, "platform", "darwin")
    assert desktop_notifier.send_system_notification('喝水 "提醒"', "第一行'内容") is True
    assert calls[-1][0] == "osascript"
    assert '喝水 "提醒"' in calls[-1]

    # Windows PowerShell WinRT Toast XML 转义校验（Base64 编码防单引号命令注入）
    import base64 as _b64
    import re as _re
    monkeypatch.setattr(desktop_notifier.sys, "platform", "win32")
    assert desktop_notifier.send_system_notification("会议 <A&B>", "Bob's \"链接\"") is True
    ps_cmd = calls[-1][-1]
    m_b64 = _re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", ps_cmd)
    assert m_b64 is not None
    decoded_xml = _b64.b64decode(m_b64.group(1)).decode("utf-8")
    assert "&lt;A&amp;B&gt;" in decoded_xml
    assert "Bob&apos;s" in decoded_xml
    assert "<A&B>" not in ps_cmd

    if sys.platform == "darwin":
        panel_cls, _bg_cls, _ctrl_cls = desktop_notifier._ensure_macos_banner_classes()
        # 确保右上角提醒卡绝不成为 KeyWindow 抢夺用户打字焦点
        assert panel_cls.canBecomeKeyWindow(None) is False
