# -*- coding: utf-8 -*-
"""Hosts 多环境方案管理与跨时区会议对齐 / 工作日计算视图模块。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    metric_card,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_advanced_service import OthersAdvancedService


class HostsTimezoneView(ft.Container):
    """可视化管理校验多套 Hosts 方案，以及全球多城市 24 小时会议黄金时段对齐与工作日差计算。"""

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
        self._profiles_path = Path(self.config_service.get_data_dir()) / "hosts_profiles.json"
        self._profiles: dict[str, str] = self._load_profiles()
        self._build_ui()

    def _load_profiles(self) -> dict[str, str]:
        if self._profiles_path.is_file():
            try:
                data = json.loads(self._profiles_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    return data
            except Exception:
                pass
        return {}

    def _save_profiles(self) -> None:
        self._profiles_path.parent.mkdir(parents=True, exist_ok=True)
        self._profiles_path.write_text(json.dumps(self._profiles, ensure_ascii=False, indent=2), encoding="utf-8")

    def _build_ui(self) -> None:
        header = tool_header(
            "Hosts 与时区",
            "管理与语法校验多套本地 Hosts 环境配置；提供全球多城市会议黄金时间轴对齐与工作日计算",
            self._on_back_click,
        )

        # Left: Hosts Manager
        first_profile = next(iter(self._profiles.keys()), "")
        self.profile_dropdown = workspace_dropdown(
            label="Hosts 方案",
            value=first_profile,
            width=190,
            dense=True,
            options=[ft.dropdown.Option(key=k, text=k) for k in self._profiles.keys()],
            on_select=lambda e: self._on_select_profile(),
        )
        self.new_profile_input = workspace_text_field(label="新建方案名", value="", width=140, dense=True)
        self.hosts_editor = workspace_text_field(
            label="Hosts 内容编辑",
            value=self._profiles.get(first_profile, ""),
            hint_text="输入 Hosts 映射（如 127.0.0.1 api.local），或点击「读系统 Hosts」...",
            multiline=True,
            expand=True,
            on_change=lambda e: self._validate_hosts(),
        )
        self.hosts_status = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        # Right: Timezone & Workdays
        self.base_tz = workspace_dropdown(
            label="基准时区",
            value="Asia/Shanghai",
            width=205,
            dense=True,
            options=[
                ft.dropdown.Option(key="Asia/Shanghai", text="北京/上海 (UTC+8)"),
                ft.dropdown.Option(key="Asia/Tokyo", text="东京 (UTC+9)"),
                ft.dropdown.Option(key="Europe/London", text="伦敦 (UTC+0/+1)"),
                ft.dropdown.Option(key="America/New_York", text="纽约 (UTC-5/-4)"),
                ft.dropdown.Option(key="America/Los_Angeles", text="硅谷/洛杉矶 (UTC-8/-7)"),
            ],
            on_select=lambda e: self._refresh_tz(),
        )
        today = date.today()
        self.date_a_input = workspace_text_field(label="开始日期", value=today.isoformat(), width=118, dense=True, on_change=lambda e: self._refresh_tz())
        self.date_b_input = workspace_text_field(label="结束日期", value=(today + timedelta(days=30)).isoformat(), width=118, dense=True, on_change=lambda e: self._refresh_tz())
        self.tz_output = StructuredResultPanel(
            "多城市 24h 会议对齐与工作日统计",
            empty_icon=ft.Icons.PUBLIC,
            empty_title="正在计算时区对齐",
            expand=True,
        )

        left_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("Hosts 多环境方案管理与校验", weight=ft.FontWeight.W_600),
                    ft.Row(
                        [
                            self.profile_dropdown,
                            self.new_profile_input,
                            ft.OutlinedButton("保存方案", icon=ft.Icons.SAVE, on_click=self._on_save_profile),
                            ft.OutlinedButton("读系统 Hosts", icon=ft.Icons.DNS, on_click=self._on_read_system),
                            ft.OutlinedButton("复制", icon=ft.Icons.COPY, on_click=self._on_copy_hosts),
                        ],
                        spacing=6,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.hosts_status,
                    self.hosts_editor,
                ],
                expand=True,
                spacing=8,
            ),
            expand=1,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text("跨时区会议对齐 & 工作日计算", weight=ft.FontWeight.W_600, expand=True),
                            ft.FilledButton("刷新", icon=ft.Icons.PUBLIC, on_click=lambda e: self._refresh_tz()),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self.base_tz,
                            self.date_a_input,
                            self.date_b_input,
                        ],
                        spacing=6,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.tz_output,
                ],
                expand=True,
                spacing=8,
            ),
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    left_panel,
                    right_panel,
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )
        if first_profile:
            self._validate_hosts()
        self._refresh_tz()

    def _on_select_profile(self) -> None:
        key = self.profile_dropdown.value or ""
        if key in self._profiles:
            self.hosts_editor.value = self._profiles[key]
            self._validate_hosts()

    def _on_save_profile(self, e=None) -> None:
        name = (self.new_profile_input.value or "").strip() or (self.profile_dropdown.value or "默认方案")
        self._profiles[name] = self.hosts_editor.value or ""
        self._save_profiles()
        self.profile_dropdown.options = [ft.dropdown.Option(key=k, text=k) for k in self._profiles.keys()]
        self.profile_dropdown.value = name
        self.new_profile_input.value = ""
        self._page.show_dialog(ft.SnackBar(ft.Text(f"已保存 Hosts 方案: {name}"), duration=1800))
        self._validate_hosts()

    def _on_read_system(self, e=None) -> None:
        try:
            self.hosts_editor.value = OthersAdvancedService.read_system_hosts()
            self._validate_hosts()
        except Exception as exc:
            self.hosts_status.value = f"读取失败: {exc}"
            self._safe_update()

    def _validate_hosts(self) -> None:
        res = OthersAdvancedService.validate_hosts(self.hosts_editor.value or "")
        status = "语法合法" if res["valid"] else f"{res['error_count']} 处语法错误"
        dup = f"  |  {res['duplicate_count']} 处冲突映射" if res["duplicate_count"] else ""
        self.hosts_status.value = f"{status}  |  有效映射: {res['entry_count']} 条{dup}"
        self._safe_update()

    def _refresh_tz(self) -> None:
        try:
            plan = OthersAdvancedService.world_meeting_planner(base_tz=self.base_tz.value or "Asia/Shanghai")
            diff = OthersAdvancedService.date_diff_workdays(self.date_a_input.value or "", self.date_b_input.value or "")
            tzs = plan["timezones"]
            code_map = {
                "Asia/Shanghai": "SH",
                "America/New_York": "NYC",
                "Europe/London": "LON",
                "Asia/Tokyo": "TYO",
                "America/Los_Angeles": "LA",
            }
            from datetime import date as _date, timedelta as _td
            base_date = _date.fromisoformat(plan["date"])
            base_mmdd = plan["date"][5:]

            def _day_delta(mmdd_str: str) -> int:
                if not mmdd_str or mmdd_str == base_mmdd:
                    return 0
                try:
                    m, d = (int(x) for x in mmdd_str.split("-"))
                except Exception:
                    return 0
                # 跨年比较：优先取距 base_date 最近的一年 (-1/0/+1)
                for y_off in (0, 1, -1):
                    try:
                        cand = _date(base_date.year + y_off, m, d)
                    except ValueError:
                        continue
                    diff_days = (cand - base_date).days
                    if abs(diff_days) <= 7:
                        return diff_days
                return 0

            short = [code_map.get(z, z.split("/")[-1][:4]) for z in tzs]
            lines = [
                f"=== 工作日 ({diff['start']} → {diff['end']}) ===",
                f"自然日: {diff['calendar_days']}天 ({diff['weeks']}周) | 工作日: {diff['workdays']}天 | 周末: {diff['weekend_days']}天",
                "",
                f"=== 会议时间轴 ({plan['date']}  ●=工作时段  +/-=跨日) ===",
                "黄金时段: " + (", ".join(plan["golden_hours"]) or "无完全重叠，参考 ● 较多行"),
                "",
                "BASE   " + " ".join(f"{s:<7}" for s in short),
                "-" * (7 + 8 * len(short)),
            ]
            for slot in plan["slots"]:
                cols = []
                for z in tzs:
                    c = slot["cities"][z]
                    parts = c["time"].split()
                    mmdd, hhmm = (parts[0], parts[1]) if len(parts) == 2 else (base_mmdd, c["time"])
                    dd = _day_delta(mmdd)
                    day_tag = "+" if dd > 0 else ("-" if dd < 0 else " ")
                    mark = "●" if c["working"] else " "
                    cols.append(f"{mark}{hhmm}{day_tag}")
                star = "★" if slot["all_working"] else ""
                lines.append(f"{slot['base_hour']}  " + " ".join(cols) + star)

            golden_str = ", ".join(plan["golden_hours"][:4]) if plan["golden_hours"] else "无全员重叠"
            kpis = ft.Row(
                [
                    metric_card("自然日", f"{diff['calendar_days']} 天", subtitle=f"{diff['weeks']} 周", min_width=95),
                    metric_card("工作日", f"{diff['workdays']} 天", accent_color=ft.Colors.PRIMARY, min_width=95),
                    metric_card("周末", f"{diff['weekend_days']} 天", min_width=88),
                    metric_card("推荐黄金时段", golden_str, accent_color=ft.Colors.GREEN if plan["golden_hours"] else None, min_width=135),
                ],
                spacing=6,
                run_spacing=6,
                wrap=True,
            )
            slot_tiles: list[ft.Control] = []
            for slot in plan["slots"]:
                city_parts = []
                work_cnt = 0
                for s_code, z in zip(short, tzs):
                    c = slot["cities"][z]
                    if c["working"]:
                        work_cnt += 1
                    parts = c["time"].split()
                    mmdd, hhmm = (parts[0], parts[1]) if len(parts) == 2 else (base_mmdd, c["time"])
                    dd = _day_delta(mmdd)
                    day_tag = f"(+{dd})" if dd > 0 else (f"({dd})" if dd < 0 else "")
                    dot = "●" if c["working"] else "○"
                    city_parts.append(f"{dot} {s_code} {hhmm}{day_tag}")
                is_gold = bool(slot["all_working"])
                slot_tiles.append(
                    result_list_tile(
                        f"基准 {slot['base_hour']}",
                        subtitle="  ·  ".join(city_parts),
                        badge="黄金时段" if is_gold else f"{work_cnt}/{len(tzs)} 在岗",
                        badge_tone="ok" if is_gold else ("info" if work_cnt >= len(tzs) - 1 else "neutral"),
                        copy_value=f"{slot['base_hour']} -> " + " | ".join(city_parts),
                    )
                )
            self.tz_output.set_sections(
                [
                    kpis,
                    ft.Column(slot_tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                ],
                raw_text="\n".join(lines),
                badge=plan["date"],
                badge_tone="info",
            )
        except Exception as exc:
            self.tz_output.set_message(f"计算失败: {exc}", tone="error")
        self._safe_update()

    async def _on_copy_hosts(self, e=None) -> None:
        if self.hosts_editor.value:
            await ft.Clipboard().set(self.hosts_editor.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("Hosts 内容已复制"), duration=1800))

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
