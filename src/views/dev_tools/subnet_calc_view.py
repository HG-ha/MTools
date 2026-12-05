# -*- coding: utf-8 -*-
"""IP / CIDR 子网计算器视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_extra_service import DevExtraService


class SubnetCalcView(ft.Container):
    """IP / CIDR 子网计算器视图类。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self.dev_service = DevExtraService()
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("子网计算", "计算 IPv4/IPv6 网段范围、掩码二进制、子网划分与 IP 归属检测", self._on_back_click)

        self.cidr_input = workspace_text_field(
            label="IP / CIDR 地址（输入实时计算）",
            value="",
            hint_text="如 192.168.1.0/24 或 2001:db8::/64",
            expand=True,
            dense=True,
            on_change=lambda _: self._on_calculate(quiet=True),
            on_submit=self._on_calculate,
        )
        self.new_prefix_input = workspace_text_field(
            label="子网划分前缀",
            value="26",
            width=130,
            dense=True,
            on_submit=self._on_split,
        )
        self.check_ip_input = workspace_text_field(
            label="检测 IP 是否在网段内（回车即测）",
            hint_text="例如 192.168.1.88",
            expand=True,
            dense=True,
            on_submit=self._on_check_ip,
        )

        self.result_panel = StructuredResultPanel(
            "子网计算结果",
            empty_icon=ft.Icons.LAN_OUTLINED,
            empty_title="输入 IP / CIDR 地址开始计算",
            empty_hint="支持 IPv4 / IPv6 网段范围、子网划分与 IP 归属检测",
            expand=True,
        )

        controls_bar = ft.Row(
            controls=[
                self.cidr_input,
                ft.FilledButton("计算网段", icon=ft.Icons.CALCULATE, on_click=self._on_calculate),
                self.new_prefix_input,
                ft.OutlinedButton("划分子网", icon=ft.Icons.CALL_SPLIT, on_click=self._on_split),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        check_bar = ft.Row(
            controls=[
                self.check_ip_input,
                ft.OutlinedButton("归属检测", icon=ft.Icons.CHECK_CIRCLE_OUTLINE, on_click=self._on_check_ip),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                controls_bar,
                check_bar,
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    def _on_calculate(self, e=None, quiet: bool = False) -> None:
        raw = (self.cidr_input.value or "").strip()
        if not raw:
            self.result_panel.set_empty()
            self._safe_update()
            return
        try:
            res = self.dev_service.calculate_subnet(raw)
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            kpis = ft.Row(
                [
                    metric_card("网络地址", str(res.get("network") or res.get("network_address") or "-"), accent_color=ft.Colors.PRIMARY, min_width=175),
                    metric_card("广播地址", str(res.get("broadcast") or res.get("broadcast_address") or "-"), min_width=175),
                    metric_card("可用主机数", str(res.get("usable_hosts", res.get("num_addresses", "-"))), min_width=125),
                    metric_card("协议版本", f"IPv{res.get('version', 4)}", min_width=100),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            lbl_map = {
                "version": "IP 版本",
                "input": "输入地址",
                "ip": "主机 IP",
                "cidr": "标准 CIDR",
                "network": "网络地址",
                "broadcast": "广播地址",
                "netmask": "子网掩码",
                "hostmask": "反掩码",
                "prefixlen": "前缀长度",
                "first_host": "首可用 IP",
                "last_host": "末可用 IP",
                "usable_hosts": "可用主机数",
                "total_addresses": "总地址数",
                "is_private": "内网地址",
            }
            rows = [
                kv_row(lbl_map.get(str(k), str(k)), str(v), label_width=120, on_copy=lambda _, val=str(v): self._page.run_task(self._copy_text, val))
                for k, v in res.items()
            ]
            self.result_panel.set_sections([kpis, ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            if not quiet:
                self.result_panel.set_message(f"计算失败: {exc}", tone="error")
        self._safe_update()

    def _on_split(self, e=None) -> None:
        raw = (self.cidr_input.value or "").strip()
        if not raw:
            self.result_panel.set_message("请先输入父网段 CIDR（如 192.168.1.0/24）", tone="info")
            self._safe_update()
            return
        try:
            new_prefix = int((self.new_prefix_input.value or "26").strip() or "26")
            subs = self.dev_service.split_subnet(raw, new_prefix)
            raw_json = json.dumps({"count": len(subs), "subnets": subs}, ensure_ascii=False, indent=2)
            rows = [
                kv_row(f"子网 #{i}", str(s), label_width=85, on_copy=lambda _, val=str(s): self._page.run_task(self._copy_text, val))
                for i, s in enumerate(subs[:128], 1)
            ]
            self.result_panel.set_sections([ft.Row([status_pill(f"共划分出 {len(subs)} 个 /{new_prefix} 子网", tone="info")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"子网划分失败: {exc}", tone="error")
        self._safe_update()

    def _on_check_ip(self, e=None) -> None:
        raw_ip = (self.check_ip_input.value or "").strip()
        raw_cidr = (self.cidr_input.value or "").strip()
        if not raw_ip or not raw_cidr:
            self.result_panel.set_message("请同时填写目标网段 CIDR 与待检测 IP", tone="info")
            self._safe_update()
            return
        try:
            res = self.dev_service.check_ip_in_subnet(raw_ip, raw_cidr)
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            inside = bool(res.get("in_subnet") or res.get("belongs"))
            rows = [kv_row(str(k), str(v), label_width=130) for k, v in res.items()]
            self.result_panel.set_sections(
                [ft.Row([status_pill("属于该网段" if inside else "不属于该网段", tone="ok" if inside else "warn")]), ft.Column(rows, spacing=0)],
                raw_text=raw_json,
            )
        except Exception as exc:
            self.result_panel.set_message(f"检测失败: {exc}", tone="error")
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
