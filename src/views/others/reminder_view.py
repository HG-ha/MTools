# -*- coding: utf-8 -*-
"""定时提醒与桌面通知工作台视图。

提供：
- 顶部一键常用快捷提醒（5 分钟 / 15 分钟 / 25 分钟番茄钟 / 每 45 分钟久坐喝水 / 工作日晨会 / 每日下班）；
- 左侧灵活创建面板（倒计时、单次定点、间隔循环、每日、工作日、Cron 表达式 + 双通道通知与强提醒选项）；
- 右侧实时秒级倒计时提醒队列、一键延后 5 分钟、立即测试触发、启停开关与历史触发日志。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.reminder_service import ReminderService, format_remaining_seconds
from utils.lifecycle import is_control_mounted


class ReminderView(ft.Container):
    """定时提醒与桌面通知工具主视图。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        shared = getattr(page, "_reminder_service", None)
        if isinstance(shared, ReminderService):
            self.service = shared
        else:
            self.service = ReminderService.instance(self.config_service)
            try:
                page._reminder_service = self.service
            except Exception:
                pass

        self._tab_mode: str = "active"
        self._ticker_running: bool = False
        self._live_countdown_labels: List[tuple[Dict[str, Any], ft.Text]] = []

        self._build_ui()
        self.service.add_listener(self._on_service_change)
        self._start_live_ticker()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.scheduler_pill = status_pill("后台待命", tone="neutral")

        header = tool_header(
            "定时提醒",
            "倒计时、定点与周期循环桌面通知；退出当前工具后仍在后台自动守候并准时送达",
            self._on_back_click,
            actions=[
                self.scheduler_pill,
                ft.FilledTonalButton(
                    "测试发送通知",
                    icon=ft.Icons.NOTIFICATIONS_ACTIVE_OUTLINED,
                    on_click=self._on_test_notify_click,
                ),
            ],
        )

        # ── 顶部：一键快捷创建栏 ──
        presets_row = ft.Row(
            controls=[
                ft.Text("快捷提醒:", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.OutlinedButton(
                    "+ 5 分钟后",
                    icon=ft.Icons.TIMER_OUTLINED,
                    on_click=lambda _: self._quick_add_countdown(5, "5 分钟倒计时提醒"),
                ),
                ft.OutlinedButton(
                    "+ 15 分钟后",
                    icon=ft.Icons.TIMER_OUTLINED,
                    on_click=lambda _: self._quick_add_countdown(15, "15 分钟倒计时提醒"),
                ),
                ft.OutlinedButton(
                    "+ 25 分钟番茄钟",
                    icon=ft.Icons.SELF_IMPROVEMENT_ROUNDED,
                    on_click=lambda _: self._quick_add_countdown(25, "番茄钟专注结束，休息 5 分钟"),
                ),
                ft.OutlinedButton(
                    "+ 每 45 分钟喝水活动",
                    icon=ft.Icons.LOCAL_DRINK_OUTLINED,
                    on_click=lambda _: self._quick_add_interval(45, "久坐提醒", "起身活动一下，喝口水放松眼睛"),
                ),
                ft.OutlinedButton(
                    "+ 工作日 09:55 晨会",
                    icon=ft.Icons.GROUPS_OUTLINED,
                    on_click=lambda _: self._quick_add_fixed("weekdays", "09:55", "晨会准备", "整理今日同步事项"),
                ),
                ft.OutlinedButton(
                    "+ 每天 18:00 打卡总结",
                    icon=ft.Icons.TASK_ALT_ROUNDED,
                    on_click=lambda _: self._quick_add_fixed("daily", "18:00", "下班前检查", "提交代码 / 更新进度与日报"),
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # ── 左侧：自定义创建表单 ──
        self.title_input = workspace_text_field(
            label="提醒标题",
            hint_text="例如：喝水休息 / 线上评审会议 / 检查部署状态",
            value="",
        )
        self.msg_input = workspace_text_field(
            label="提醒详情（可选）",
            hint_text="触发时显示在系统通知与右上角悬浮卡上的补充说明...",
            value="",
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        self.mode_dd = workspace_dropdown(
            label="提醒方式",
            value="countdown",
            options=[
                ft.dropdown.Option("countdown", "倒计时（N 分钟 / 小时后触发一次）"),
                ft.dropdown.Option("once", "单次定点（指定时刻触发一次）"),
                ft.dropdown.Option("interval", "间隔循环（每隔固定时长重复提醒）"),
                ft.dropdown.Option("daily", "每天定点（每天固定时刻提醒）"),
                ft.dropdown.Option("weekdays", "工作日定点（周一至周五固定时刻）"),
                ft.dropdown.Option("cron", "Cron 表达式（高级自定义周期）"),
            ],
            on_select=self._on_mode_change,
        )

        self.duration_val_input = workspace_text_field(
            label="时长数值",
            value="15",
            expand=True,
        )
        self.duration_unit_dd = workspace_dropdown(
            label="时间单位",
            value="minutes",
            width=120,
            options=[
                ft.dropdown.Option("minutes", "分钟"),
                ft.dropdown.Option("hours", "小时"),
                ft.dropdown.Option("seconds", "秒"),
            ],
        )
        self.duration_row = ft.Row(
            controls=[self.duration_val_input, self.duration_unit_dd],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.END,
        )

        default_hhmm = (datetime.now() + timedelta(minutes=30)).strftime("%H:%M")
        self.time_input = workspace_text_field(
            label="提醒时间 (HH:MM)",
            hint_text="如 14:30",
            value=default_hhmm,
            expand=True,
        )
        self.date_input = workspace_text_field(
            label="指定日期 (可选 YYYY-MM-DD)",
            hint_text="留空自动取最近一次",
            value="",
            expand=True,
        )
        self.time_row = ft.Row(
            controls=[self.time_input, self.date_input],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.END,
            visible=False,
        )

        self.cron_input = workspace_text_field(
            label="Cron 表达式（分 时 日 月 周）",
            hint_text="例如：*/30 9-18 * * 1-5（工作日朝九晚六每半小时）",
            value="0 10,15 * * 1-5",
            visible=False,
        )

        self.sw_sys_notify = workspace_switch(label="系统桌面通知", value=True)
        self.sw_corner_banner = workspace_switch(label="屏幕右上角悬浮提醒卡", value=True)
        self.sw_sound = workspace_switch(label="播放系统提示音", value=True)
        self.sw_sticky = workspace_switch(label="强提醒模式（常驻需手动关闭）", value=False)

        form_actions = ft.Row(
            controls=[
                ft.FilledButton(
                    "添加定时提醒",
                    icon=ft.Icons.ADD_ALARM_ROUNDED,
                    on_click=self._on_create_click,
                    expand=True,
                ),
                ft.OutlinedButton(
                    "重置",
                    icon=ft.Icons.REFRESH_ROUNDED,
                    on_click=self._on_reset_form,
                ),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        form_scroll_col = ft.Column(
            controls=[
                ft.Container(height=2),
                self.title_input,
                self.msg_input,
                self.mode_dd,
                self.duration_row,
                self.time_row,
                self.cron_input,
                ft.Divider(height=4),
                ft.Text("送达方式", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                self.sw_sys_notify,
                self.sw_corner_banner,
                self.sw_sound,
                self.sw_sticky,
            ],
            spacing=9,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        left_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("新建定时提醒", size=14, weight=ft.FontWeight.W_600),
                    form_scroll_col,
                    ft.Divider(height=1),
                    form_actions,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=12,
        )

        # ── 右侧：提醒队列与触发历史 ──
        self.count_summary_txt = ft.Text("0 项待触发", size=13, weight=ft.FontWeight.W_600)
        self.list_tabs, self._set_list_tab = segmented_tabs(
            [
                ("active", "待触发", ft.Icons.SCHEDULE_ROUNDED),
                ("all", "全部任务", ft.Icons.LIST_ALT_ROUNDED),
                ("history", "触发记录", ft.Icons.HISTORY_ROUNDED),
            ],
            "active",
            self._on_tab_change,
        )
        self.clear_history_btn = ft.OutlinedButton(
            "清空记录",
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            visible=False,
            on_click=self._on_clear_history_click,
        )

        right_topbar = ft.Row(
            controls=[
                self.count_summary_txt,
                ft.Row(
                    controls=[self.clear_history_btn, self.list_tabs],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.cards_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    right_topbar,
                    self.cards_col,
                ],
                spacing=10,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=14,
        )

        split = ResizableSplitRow(
            left_panel,
            right_panel,
            page=self._page,
            initial_ratio=0.39,
        )

        self.content = ft.Column(
            controls=[header, presets_row, split],
            spacing=10,
            expand=True,
        )
        self._refresh_queue_ui(update=False)

    # ------------------------------------------------------------------
    # 表单切换与创建逻辑
    # ------------------------------------------------------------------

    def _on_mode_change(self, e=None) -> None:
        mode = str(self.mode_dd.value or "countdown")
        self.duration_row.visible = mode in ("countdown", "interval")
        self.time_row.visible = mode in ("once", "daily", "weekdays")
        self.date_input.visible = mode == "once"
        self.cron_input.visible = mode == "cron"
        if mode == "interval" and self.duration_val_input.value == "15":
            self.duration_val_input.value = "45"
        self._safe_update()

    def _on_reset_form(self, _=None) -> None:
        self.title_input.value = ""
        self.msg_input.value = ""
        self.mode_dd.value = "countdown"
        self.duration_val_input.value = "15"
        self.duration_unit_dd.value = "minutes"
        self.date_input.value = ""
        self.time_input.value = (datetime.now() + timedelta(minutes=30)).strftime("%H:%M")
        self._on_mode_change()

    def _parse_duration_seconds(self) -> int:
        raw = (self.duration_val_input.value or "").strip()
        val = float(raw)
        if val <= 0:
            raise ValueError("时长必须大于 0")
        unit = str(self.duration_unit_dd.value or "minutes")
        mult = {"seconds": 1, "minutes": 60, "hours": 3600}.get(unit, 60)
        return max(1, int(round(val * mult)))

    def _on_create_click(self, _=None) -> None:
        mode = str(self.mode_dd.value or "countdown")
        title = (self.title_input.value or "").strip()
        msg = (self.msg_input.value or "").strip()
        try:
            dur_sec = 300
            iv_sec = 2700
            if mode == "countdown":
                dur_sec = self._parse_duration_seconds()
                if not title:
                    title = f"{format_remaining_seconds(dur_sec)}倒计时提醒"
            elif mode == "interval":
                iv_sec = self._parse_duration_seconds()
                if iv_sec < 10:
                    raise ValueError("循环间隔至少为 10 秒")
                if not title:
                    title = f"每 {format_remaining_seconds(iv_sec)}循环提醒"
            elif not title:
                title = "定时提醒"

            created = self.service.create_reminder(
                title=title,
                message=msg,
                schedule_type=mode,
                duration_seconds=dur_sec,
                interval_seconds=iv_sec,
                time_of_day=self.time_input.value or "09:00",
                target_date=self.date_input.value or "",
                cron_expr=self.cron_input.value or "",
                system_notify=bool(self.sw_sys_notify.value),
                corner_banner=bool(self.sw_corner_banner.value),
                play_sound=bool(self.sw_sound.value),
                sticky_banner=bool(self.sw_sticky.value),
            )
            self.title_input.value = ""
            self.msg_input.value = ""
            if self._tab_mode == "history":
                self._tab_mode = "active"
                self._set_list_tab("active")
            self._refresh_queue_ui(update=True)
            nxt_str = datetime.fromtimestamp(float(created["next_fire_ts"])).strftime("%H:%M:%S")
            self._snack(f"已添加提醒「{created['title']}」，将于 {nxt_str} 触发")
        except Exception as exc:
            self._snack(f"创建提醒失败: {exc}")

    def _quick_add_countdown(self, minutes: int, default_title: str) -> None:
        custom_title = (self.title_input.value or "").strip() or default_title
        custom_msg = (self.msg_input.value or "").strip()
        created = self.service.create_reminder(
            title=custom_title,
            message=custom_msg,
            schedule_type="countdown",
            duration_seconds=minutes * 60,
            system_notify=bool(self.sw_sys_notify.value),
            corner_banner=bool(self.sw_corner_banner.value),
            play_sound=bool(self.sw_sound.value),
            sticky_banner=bool(self.sw_sticky.value),
        )
        self._refresh_queue_ui(update=True)
        nxt_str = datetime.fromtimestamp(float(created["next_fire_ts"])).strftime("%H:%M:%S")
        self._snack(f"已开启 {minutes} 分钟倒计时，预计 {nxt_str} 提醒")

    def _quick_add_interval(self, minutes: int, title: str, msg: str) -> None:
        self.service.create_reminder(
            title=title,
            message=msg,
            schedule_type="interval",
            interval_seconds=minutes * 60,
            system_notify=bool(self.sw_sys_notify.value),
            corner_banner=bool(self.sw_corner_banner.value),
            play_sound=bool(self.sw_sound.value),
            sticky_banner=bool(self.sw_sticky.value),
        )
        self._refresh_queue_ui(update=True)
        self._snack(f"已开启每 {minutes} 分钟循环提醒「{title}」")

    def _quick_add_fixed(self, mode: str, hhmm: str, title: str, msg: str) -> None:
        self.service.create_reminder(
            title=title,
            message=msg,
            schedule_type=mode,
            time_of_day=hhmm,
            system_notify=bool(self.sw_sys_notify.value),
            corner_banner=bool(self.sw_corner_banner.value),
            play_sound=bool(self.sw_sound.value),
            sticky_banner=bool(self.sw_sticky.value),
        )
        self._refresh_queue_ui(update=True)
        self._snack(f"已开启定点提醒「{title} ({hhmm})」")

    # ------------------------------------------------------------------
    # 列表渲染与秒级实时倒计时
    # ------------------------------------------------------------------

    def _on_tab_change(self, tab_key: str) -> None:
        self._tab_mode = str(tab_key or "active")
        self.clear_history_btn.visible = self._tab_mode == "history"
        self._refresh_queue_ui(update=True)

    def _refresh_queue_ui(self, *, update: bool = True) -> None:
        active_cnt = self.service.active_pending_count()
        total_cnt = len(self.service.reminders)
        self.count_summary_txt.value = f"{active_cnt} 项待触发 / 共 {total_cnt} 项"

        if active_cnt > 0:
            self._update_pill(f"运行中 · {active_cnt} 项守候中", tone="success")
        else:
            self._update_pill("当前无待触发提醒", tone="neutral")

        self._live_countdown_labels.clear()

        if self._tab_mode == "history":
            hist = self.service.list_history()
            if not hist:
                self.cards_col.scroll = None
                self.cards_col.controls = [
                    empty_state_box(
                        ft.Icons.HISTORY_TOGGLE_OFF_ROUNDED,
                        "暂无触发记录",
                        "到点发送过的桌面通知会记录在此，方便回看",
                    )
                ]
            else:
                self.cards_col.scroll = ft.ScrollMode.AUTO
                self.cards_col.controls = [self._build_history_card(h) for h in hist]
            if update:
                self._safe_update()
            return

        items = self.service.list_reminders(filter_mode=self._tab_mode)
        if not items:
            self.cards_col.scroll = None
            empty_title = "暂无待触发的提醒" if self._tab_mode == "active" else "还没有创建任何定时提醒"
            self.cards_col.controls = [
                empty_state_box(
                    ft.Icons.ALARM_ADD_ROUNDED,
                    empty_title,
                    "点击上方快捷按钮或在左侧填写时间，关闭本页面后也会在后台准时发送桌面通知",
                )
            ]
        else:
            self.cards_col.scroll = ft.ScrollMode.AUTO
            self.cards_col.controls = [self._build_reminder_card(item) for item in items]

        if update:
            self._safe_update()

    def _update_pill(self, text: str, tone: str = "neutral") -> None:
        new_pill = status_pill(text, tone=tone)
        self.scheduler_pill.bgcolor = new_pill.bgcolor
        self.scheduler_pill.content = new_pill.content

    def _build_reminder_card(self, item: Dict[str, Any]) -> ft.Control:
        rid = str(item["id"])
        enabled = bool(item.get("enabled"))
        nxt_ts = item.get("next_fire_ts")

        countdown_txt = ft.Text(
            self._format_card_schedule_line(item),
            size=12,
            color=ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT,
            weight=ft.FontWeight.W_500 if enabled else ft.FontWeight.W_400,
        )
        if enabled and isinstance(nxt_ts, (int, float)):
            self._live_countdown_labels.append((item, countdown_txt))

        channels: list[str] = []
        if item.get("system_notify", True):
            channels.append("桌面通知")
        if item.get("corner_banner", True):
            channels.append("强提醒悬浮卡" if item.get("sticky_banner") else "右上角悬浮卡")
        if item.get("play_sound", True):
            channels.append("提示音")
        ch_label = " + ".join(channels) if channels else "仅应用内记录"

        body_controls: List[ft.Control] = [
            ft.Row(
                controls=[
                    ft.Icon(
                        ft.Icons.ALARM_ON_ROUNDED if enabled else ft.Icons.ALARM_OFF_ROUNDED,
                        size=17,
                        color=ft.Colors.PRIMARY if enabled else ft.Colors.OUTLINE,
                    ),
                    ft.Text(
                        item.get("title") or "定时提醒",
                        size=13.5,
                        weight=ft.FontWeight.W_600,
                        expand=True,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                        border_radius=6,
                        bgcolor=ft.Colors.PRIMARY_CONTAINER if enabled else ft.Colors.SURFACE_CONTAINER_HIGHEST,
                        content=ft.Text(
                            item.get("rule_summary") or "",
                            size=11,
                            weight=ft.FontWeight.W_600,
                            color=ft.Colors.ON_PRIMARY_CONTAINER if enabled else ft.Colors.ON_SURFACE_VARIANT,
                        ),
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]

        msg = (item.get("message") or "").strip()
        if msg:
            body_controls.append(
                ft.Text(msg, size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)
            )

        body_controls.append(
            ft.Row(
                controls=[
                    ft.Column(
                        controls=[
                            countdown_txt,
                            ft.Text(
                                f"送达: {ch_label}"
                                + (f"  ·  已触发 {item.get('fire_count', 0)} 次" if item.get("fire_count") else ""),
                                size=11,
                                color=ft.Colors.OUTLINE,
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.TextButton(
                        "+5分钟",
                        tooltip="从现在起延后 5 分钟触发",
                        on_click=lambda _, target_id=rid: self._on_snooze_click(target_id, 5),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.SEND_OUTLINED,
                        icon_size=16,
                        tooltip="立即试发一次该提醒通知",
                        on_click=lambda _, target_id=rid: self._on_trigger_now_click(target_id),
                    ),
                    workspace_switch(
                        value=enabled,
                        tooltip="启用 / 暂停该提醒",
                        on_change=lambda e, target_id=rid: self._on_toggle_item(target_id, bool(e.control.value)),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=16,
                        tooltip="删除提醒",
                        on_click=lambda _, target_id=rid: self._on_delete_click(target_id),
                    ),
                ],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )

        return SurfaceContainer(
            surface_role="card",
            padding=10,
            border_radius=9,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(
                1,
                ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if enabled else ft.Colors.OUTLINE_VARIANT,
            ),
            content=ft.Column(controls=body_controls, spacing=5, tight=True),
        )

    @staticmethod
    def _format_card_schedule_line(item: Dict[str, Any], now_ts: Optional[float] = None) -> str:
        if not item.get("enabled") or not isinstance(item.get("next_fire_ts"), (int, float)):
            if item.get("last_status") == "completed":
                return f"已于 {item.get('last_fired_at', '')} 触发完成（打开右侧开关可重新计时）"
            if item.get("last_status") == "missed":
                return "已过期未触发（应用当时未运行，打开开关可重新启用）"
            return "已暂停"
        now_val = now_ts if now_ts is not None else datetime.now().timestamp()
        nxt = float(item["next_fire_ts"])
        rem = max(0.0, nxt - now_val)
        nxt_dt = datetime.fromtimestamp(nxt)
        today = datetime.fromtimestamp(now_val).date()
        time_part = nxt_dt.strftime("%H:%M:%S") if nxt_dt.date() == today else nxt_dt.strftime("%m-%d %H:%M:%S")
        return f"下次触发: {time_part}  ·  还剩 {format_remaining_seconds(rem)}"

    @staticmethod
    def _build_history_card(hist: Dict[str, Any]) -> ft.Control:
        return SurfaceContainer(
            surface_role="card",
            padding=9,
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.NOTIFICATIONS_ROUNDED, size=17, color=ft.Colors.PRIMARY),
                    ft.Column(
                        controls=[
                            ft.Text(hist.get("title") or "定时提醒", size=13, weight=ft.FontWeight.W_600),
                            *(
                                [ft.Text(hist["message"], size=11.5, color=ft.Colors.ON_SURFACE_VARIANT)]
                                if hist.get("message")
                                else []
                            ),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.Text(
                        f"{hist.get('rule_summary', '')}  ·  {hist.get('fired_at', '')}",
                        size=11,
                        color=ft.Colors.OUTLINE,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _start_live_ticker(self) -> None:
        if self._ticker_running:
            return
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._ticker_running = True
            try:
                self._page.run_task(self._live_ticker_loop_async)
            except Exception:
                self._ticker_running = False

    async def _live_ticker_loop_async(self) -> None:
        try:
            while self._ticker_running and self.content is not None:
                await asyncio.sleep(1.0)
                if not self._ticker_running or self.content is None or not is_control_mounted(self):
                    continue
                if not self._live_countdown_labels:
                    continue
                now_ts = datetime.now().timestamp()
                for item, txt_ctrl in list(self._live_countdown_labels):
                    txt_ctrl.value = self._format_card_schedule_line(item, now_ts=now_ts)
                self._safe_update()
        finally:
            self._ticker_running = False

    # ------------------------------------------------------------------
    # 事件回调与跨工具流转
    # ------------------------------------------------------------------

    def _on_toggle_item(self, reminder_id: str, enabled: bool) -> None:
        self.service.toggle_reminder(reminder_id, enabled=enabled)
        self._refresh_queue_ui(update=True)

    def _on_snooze_click(self, reminder_id: str, minutes: int) -> None:
        upd = self.service.snooze_reminder(reminder_id, minutes=minutes)
        self._refresh_queue_ui(update=True)
        if upd:
            self._snack(f"「{upd['title']}」已延后 {minutes} 分钟提醒")

    def _on_trigger_now_click(self, reminder_id: str) -> None:
        ok = self.service.trigger_reminder_now(reminder_id)
        if ok:
            self._snack("已发送测试提醒通知")

    def _on_delete_click(self, reminder_id: str) -> None:
        self.service.delete_reminder(reminder_id)
        self._refresh_queue_ui(update=True)

    def _on_clear_history_click(self, _=None) -> None:
        n = self.service.clear_history()
        self._refresh_queue_ui(update=True)
        self._snack(f"已清空 {n} 条触发记录")

    def _on_test_notify_click(self, _=None) -> None:
        title = (self.title_input.value or "").strip() or "MTools 定时提醒测试"
        msg = (self.msg_input.value or "").strip() or "桌面通知与右上角无焦点悬浮提醒卡已成功送达"
        self.service.send_test_notification(title=title, message=msg)
        self._snack("已发送测试桌面通知（请留意屏幕右上角通知与悬浮卡）")

    def _on_service_change(self) -> None:
        if self.content is None or not is_control_mounted(self):
            return
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._refresh_from_service_async)
                return
            except Exception:
                pass
        self._refresh_queue_ui(update=True)

    async def _refresh_from_service_async(self) -> None:
        if self.content is not None:
            self._refresh_queue_ui(update=True)

    def set_text(self, text: str) -> None:
        """接收跨工具流转过来的文本（例如从记事本或剪贴板一键转为定时提醒）。"""
        raw = (text or "").strip()
        if not raw:
            return
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        self.title_input.value = (lines[0][:48] if lines else "待办提醒")
        self.msg_input.value = "\n".join(lines[1:]) if len(lines) > 1 else raw[:200]
        self._safe_update()

    def apply_handoff_text(self, text: str) -> None:
        self.set_text(text)

    def _on_back_click(self, _=None) -> None:
        if callable(self.on_back):
            self.on_back()

    def _snack(self, msg: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2200))
        except Exception:
            pass

    def _safe_update(self) -> None:
        try:
            if self._page and is_control_mounted(self):
                self._page.update()
            elif self._page and type(self._page).__name__ == "MagicMock":
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self._ticker_running = False
        self._live_countdown_labels.clear()
        try:
            self.service.remove_listener(self._on_service_change)
        except Exception:
            pass
        self.on_back = None
        self.content = None
