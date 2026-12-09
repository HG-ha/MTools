# -*- coding: utf-8 -*-
"""远程工作台：IPMI / BMC 带外电源传感器 SOL 控制台与本地串口 (UART) 调试终端。"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional
import flet as ft
from constants.fonts import MONO_FONT_FALLBACK, MONO_FONT_FAMILY
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_menu_item,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from services.ipmi_bmc_service import (
    BOOT_DEVICES,
    POWER_ACTIONS,
    build_bmc_web_url,
    build_ipmitool_command,
)
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from services.serial_port_service import (
    FLOW_LABELS,
    LINE_ENDINGS,
    PARITY_LABELS,
    STANDARD_BAUDRATES,
    list_serial_ports,
)


class RemoteIpmiSerialMixin:
    """远程工作台：IPMI / BMC 带外电源传感器 SOL 控制台与本地串口 (UART) 调试终端。"""

    def _build_ipmi_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        sess = tab.ipmi_session
        assert sess is not None
        snap = sess.snapshot or {}
        device = snap.get("device") or {}
        chassis = snap.get("chassis") or {}
        boot = snap.get("boot") or {}
        fru = snap.get("fru") or {}
        lan = snap.get("lan") or {}
        sensors: list[dict[str, Any]] = list(snap.get("sensors") or [])
        sel_entries: list[dict[str, Any]] = list(snap.get("sel") or [])

        def _switch_sub(sub_key: str) -> None:
            if tab.ipmi_sub_tab == sub_key:
                return
            tab.ipmi_sub_tab = sub_key
            self._render_active_stage(force_rebuild=True)
            self._safe_update()
            if sub_key == "sol":
                self._reclaim_terminal_focus(delay=0.04)

        def _do_refresh(_=None, *, reconnect: bool = False) -> None:
            def _w() -> None:
                try:
                    if reconnect or not sess.is_running:
                        sess.connect_and_refresh()
                    else:
                        sess.refresh_all()
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"BMC 刷新失败: {m}", error=True))
                self._on_hub_session_activity(tab.tab_id)

            threading.Thread(target=_w, daemon=True).start()

        def _exec_power(act: str, *, confirm: bool = False) -> None:
            label = POWER_ACTIONS.get(act, (0, "", act))[2]

            def _run() -> None:
                def _w() -> None:
                    try:
                        msg = sess.power_action(act)
                        self._run_on_ui(lambda m=msg: self._snack(m))
                    except Exception as exc:
                        self._run_on_ui(lambda m=str(exc): self._snack(f"电源操作失败: {m}", error=True))
                    self._on_hub_session_activity(tab.tab_id)

                threading.Thread(target=_w, daemon=True).start()

            if not confirm:
                _run()
                return

            def _ok(_=None) -> None:
                self._pop_modal_dialog(cdlg)
                _run()

            cdlg = ft.AlertDialog(
                title=ft.Text(f"确认执行「{label}」"),
                content=ft.Text(
                    f"目标主机：{tab.host_item.get('name')} ({tab.host_item.get('host')})\n"
                    f"此操作将直接作用于服务器物理电源，请确认业务已做好切换或停机准备。",
                    size=12.5,
                ),
                actions=[
                    ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(cdlg)),
                    ft.FilledButton(
                        f"确认{label}",
                        icon=ft.Icons.POWER_SETTINGS_NEW,
                        style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                        on_click=_ok,
                    ),
                ],
            )
            self._show_modal_dialog(cdlg)

        def _exec_uid(interval: int) -> None:
            def _w() -> None:
                try:
                    msg = sess.set_identify_led(interval_sec=interval)
                    self._run_on_ui(lambda m=msg: self._snack(m))
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"定位灯控制失败: {m}", error=True))
                self._on_hub_session_activity(tab.tab_id)

            threading.Thread(target=_w, daemon=True).start()

        def _exec_clear_sel(_=None) -> None:
            def _ok(_=None) -> None:
                self._pop_modal_dialog(cdlg)

                def _w() -> None:
                    try:
                        msg = sess.clear_sel()
                        self._run_on_ui(lambda m=msg: self._snack(m))
                    except Exception as exc:
                        self._run_on_ui(lambda m=str(exc): self._snack(f"清空 SEL 失败: {m}", error=True))
                    self._on_hub_session_activity(tab.tab_id)

                threading.Thread(target=_w, daemon=True).start()

            cdlg = ft.AlertDialog(
                title=ft.Text("确认清空 SEL 系统事件日志"),
                content=ft.Text("清空后 BMC 硬件事件历史将无法恢复，是否继续？", size=12.5),
                actions=[
                    ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(cdlg)),
                    ft.FilledButton(
                        "确认清空",
                        style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                        on_click=_ok,
                    ),
                ],
            )
            self._show_modal_dialog(cdlg)

        sub_tabs, _ = segmented_tabs(
            [
                ("overview", "概览与电源", ft.Icons.POWER_SETTINGS_NEW),
                ("sensors", f"传感器 ({len(sensors)})" if sensors else "硬件传感器", ft.Icons.SENSORS),
                ("sel", f"SEL ({len(sel_entries)})" if sel_entries else "系统日志 SEL", ft.Icons.LIST_ALT),
                ("sol", "SOL 串口终端", ft.Icons.TERMINAL),
            ],
            tab.ipmi_sub_tab,
            _switch_sub,
        )

        conn_tone = "success" if sess.is_running else ("error" if sess.last_error else "info")
        power_on = bool(chassis.get("power_on"))
        has_power = "power_on" in chassis
        status_row_left: list[ft.Control] = [
            status_pill(sess.status_text, tone=conn_tone),
        ]
        if has_power:
            status_row_left.append(
                status_pill("电源: 运行中" if power_on else "电源: 已关机", tone="ok" if power_on else "neutral")
            )
        if sess.last_refreshed_at:
            status_row_left.append(
                ft.Text(f"更新 {sess.last_refreshed_at}", size=10.5, color=ft.Colors.ON_SURFACE_VARIANT)
            )

        ipmi_cmd = build_ipmitool_command(tab.host_item)
        top_bar = ft.Row(
            [
                ft.Row(status_row_left, spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Container(expand=True),
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="刷新 BMC 传感器与电源状态",
                    on_click=lambda _: _do_refresh(reconnect=False),
                ),
                ft.IconButton(
                    icon=ft.Icons.LINK,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="重新建立 BMC 会话",
                    on_click=lambda _: _do_refresh(reconnect=True),
                ),
                ft.IconButton(
                    icon=ft.Icons.OPEN_IN_BROWSER,
                    icon_size=16,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip=f"在浏览器打开 BMC Web / KVM ({build_bmc_web_url(tab.host_item)})",
                    on_click=lambda _, h=tab.host_item: self._launch_external_client(h),
                ),
                ft.IconButton(
                    icon=ft.Icons.COPY,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="复制等效 ipmitool 命令",
                    on_click=lambda _, c=ipmi_cmd: self._copy_text(c, "已复制 ipmitool 命令"),
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        header_stack: list[ft.Control] = [top_bar, sub_tabs]
        if sess.loading:
            header_stack.append(ft.ProgressBar(height=2, border_radius=1))
        if sess.last_error:
            header_stack.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    border_radius=8,
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.36, ft.Colors.ERROR)),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.ERROR_OUTLINE, size=16, color=ft.Colors.ERROR),
                            ft.Text(sess.last_error, size=11.5, color=ft.Colors.ERROR, expand=True),
                            ft.OutlinedButton("重试连接", icon=ft.Icons.REFRESH, on_click=lambda _: _do_refresh(reconnect=True)),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        # ── 子页签 1：概览与电源 ──
        if tab.ipmi_sub_tab == "overview":
            temps = [s["value"] for s in sensors if s.get("category") == "Temperature" and s.get("value") is not None]
            fans = [s["value"] for s in sensors if s.get("category") == "Fan" and s.get("value") is not None]
            watts = [s["value"] for s in sensors if s.get("unit") == "W" and s.get("value") is not None]
            warn_cnt = sum(1 for s in sensors if s.get("status") in ("warn", "critical"))

            max_temp_str = f"{max(temps):g} °C" if temps else "-"
            fan_sub = f"风扇均值 {int(sum(fans) / len(fans))} RPM" if fans else f"共 {len(sensors)} 项传感"
            watt_str = f"{sum(watts):g} W" if watts else (fru.get("product_name") or device.get("vendor") or "-")
            watt_sub = fru.get("product_serial") or (f"{len(watts)} 路功耗读数" if watts else (device.get("product_id") or "-"))
            bmc_ip = lan.get("ip") or tab.host_item.get("host") or "-"
            fw_str = device.get("firmware_version") or "-"
            proto_ver = device.get("ipmi_version") or (snap.get("transport") or "IPMI").upper()

            kpis = ft.Row(
                [
                    metric_card(
                        "电源状态",
                        ("运行中 ON" if power_on else "已关机 OFF") if has_power else ("连接中..." if sess.loading else "-"),
                        f"恢复策略: {chassis.get('restore_policy') or '-'}",
                        accent_color=ft.Colors.GREEN if (has_power and power_on) else None,
                        min_width=150,
                    ),
                    metric_card(
                        "温度与健康",
                        max_temp_str,
                        f"异常告警 {warn_cnt} 项 · {fan_sub}" if warn_cnt else fan_sub,
                        accent_color=ft.Colors.ERROR if warn_cnt else None,
                        min_width=165,
                    ),
                    metric_card(
                        "整机功耗 / 型号" if watts else "服务器型号",
                        watt_str,
                        watt_sub,
                        min_width=165,
                    ),
                    metric_card(
                        "BMC 固件与地址",
                        f"v{fw_str}" if fw_str != "-" else proto_ver,
                        f"{bmc_ip} · {lan.get('mac') or proto_ver}",
                        min_width=175,
                    ),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )

            power_card = workspace_panel(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(ft.Icons.BOLT, size=15, color=ft.Colors.ORANGE),
                                ft.Text("物理电源与机箱定位灯控制", size=12.5, weight=ft.FontWeight.W_600),
                                ft.Container(expand=True),
                                ft.Text(
                                    f"UID 定位灯: {chassis.get('identify_state') or '-'}",
                                    size=11,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.FilledButton("开机", icon=ft.Icons.POWER_SETTINGS_NEW, on_click=lambda _: _exec_power("on", confirm=False)),
                                ft.OutlinedButton("ACPI 软关机", icon=ft.Icons.POWER_OFF, on_click=lambda _: _exec_power("soft", confirm=True)),
                                ft.OutlinedButton("硬重启", icon=ft.Icons.RESTART_ALT, on_click=lambda _: _exec_power("reset", confirm=True)),
                                ft.OutlinedButton("断电重启", icon=ft.Icons.AUTORENEW, on_click=lambda _: _exec_power("cycle", confirm=True)),
                                ft.OutlinedButton(
                                    "强制断电",
                                    icon=ft.Icons.FLASH_OFF,
                                    style=ft.ButtonStyle(color=ft.Colors.ERROR),
                                    on_click=lambda _: _exec_power("off", confirm=True),
                                ),
                                ft.OutlinedButton("UID 闪烁 15s", icon=ft.Icons.LIGHTBULB_OUTLINE, on_click=lambda _: _exec_uid(15)),
                                ft.TextButton("关定位灯", on_click=lambda _: _exec_uid(0)),
                            ],
                            spacing=6,
                            run_spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
                padding=10,
            )

            boot_dd = workspace_dropdown(
                label="下次引导设备",
                value=boot.get("device") if boot.get("device") in BOOT_DEVICES else "none",
                width=220,
                options=[ft.dropdown.Option(k, v[2]) for k, v in BOOT_DEVICES.items()],
            )
            boot_persist_sw = workspace_switch(label="持久生效", value=bool(boot.get("persistent", False)))
            boot_efi_sw = workspace_switch(label="UEFI 模式", value=bool(boot.get("efi", False)))

            def _apply_boot(_=None) -> None:
                dev_val = boot_dd.value or "none"
                pers_val = bool(boot_persist_sw.value)
                efi_val = bool(boot_efi_sw.value)

                def _w() -> None:
                    try:
                        msg = sess.set_boot_device(dev_val, persistent=pers_val, efi=efi_val)
                        self._run_on_ui(lambda m=msg: self._snack(m))
                    except Exception as exc:
                        self._run_on_ui(lambda m=str(exc): self._snack(f"设置引导项失败: {m}", error=True))
                    self._on_hub_session_activity(tab.tab_id)

                threading.Thread(target=_w, daemon=True).start()

            boot_card = workspace_panel(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(ft.Icons.SETTINGS_SYSTEM_DAYDREAM_OUTLINED, size=15, color=ft.Colors.PRIMARY),
                                ft.Text("一次性 / 持久引导项覆盖", size=12.5, weight=ft.FontWeight.W_600),
                                ft.Container(expand=True),
                                status_pill(
                                    f"当前: {boot.get('label', '默认引导顺序')}" + (" (持久)" if boot.get("persistent") else ""),
                                    tone="info" if boot.get("valid") else "neutral",
                                ),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                boot_dd,
                                boot_persist_sw,
                                boot_efi_sw,
                                ft.FilledTonalButton("应用引导设置", icon=ft.Icons.CHECK, on_click=_apply_boot),
                            ],
                            spacing=10,
                            run_spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                ),
                padding=10,
            )

            info_items: list[ft.Control] = [
                kv_row("BMC 厂商 / 协议", f"{device.get('vendor') or '-'} · {device.get('ipmi_version') or '-'}", label_width=125),
                kv_row("管理网口 IP / 掩码", f"{lan.get('ip') or tab.host_item.get('host')} / {lan.get('netmask') or '-'} ({lan.get('ip_source') or '-'})", label_width=125),
                kv_row("网关 / MAC", f"{lan.get('gateway') or '-'} · {lan.get('mac') or '-'}", label_width=125),
            ]
            if fru.get("product_mfg") or fru.get("product_name"):
                info_items.append(kv_row("整机厂商与型号", f"{fru.get('product_mfg', '')} {fru.get('product_name', '')}".strip(), label_width=125))
            if fru.get("product_serial"):
                info_items.append(kv_row("整机序列号 (S/N)", fru["product_serial"], label_width=125, on_copy=lambda _, v=fru["product_serial"]: self._copy_text(v)))
            if fru.get("board_mfg") or fru.get("board_product"):
                info_items.append(kv_row("主板 / 计算概要", f"{fru.get('board_mfg', '')} {fru.get('board_product', '')}".strip(), label_width=125))
            if fru.get("board_serial") or fru.get("board_part"):
                info_items.append(kv_row("主板序号 / 规格", f"{fru.get('board_serial', '')} {fru.get('board_part', '')}".strip(), label_width=125))
            if fru.get("asset_tag"):
                info_items.append(kv_row("资产标签", fru["asset_tag"], label_width=125))

            body_ctrl: ft.Control = ft.Column(
                [kpis, power_card, boot_card, *info_items],
                spacing=8,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            )

        # ── 子页签 2：硬件传感器 ──
        elif tab.ipmi_sub_tab == "sensors":
            def _set_sfilter(k: str) -> None:
                tab.ipmi_sensor_filter = k
                self._render_active_stage(force_rebuild=True)
                self._safe_update()

            def _on_squery(e) -> None:
                tab.ipmi_sensor_query = str(e.control.value or "")
                self._render_active_stage(force_rebuild=True)
                self._safe_update()

            f_tabs, _ = segmented_tabs(
                [
                    ("all", "全部", None),
                    ("Temperature", "温度", None),
                    ("Fan", "风扇", None),
                    ("power_volt", "电压/功耗", None),
                    ("alert", "仅异常", None),
                ],
                tab.ipmi_sensor_filter,
                _set_sfilter,
            )
            q_tf = self._bind_local_focus(
                workspace_text_field(
                    hint_text="筛选传感器名称...",
                    value=tab.ipmi_sensor_query,
                    width=200,
                    on_change=_on_squery,
                ),
                allow_tab_focus=True,
            )
            kw = tab.ipmi_sensor_query.strip().lower()
            filtered: list[dict[str, Any]] = []
            for s in sensors:
                sf = tab.ipmi_sensor_filter
                if sf == "Temperature" and s.get("category") != "Temperature":
                    continue
                if sf == "Fan" and s.get("category") != "Fan":
                    continue
                if sf == "power_volt" and s.get("category") not in ("Voltage", "Power", "Current"):
                    continue
                if sf == "alert" and s.get("status") not in ("warn", "critical"):
                    continue
                if kw and kw not in str(s.get("name", "")).lower() and kw not in str(s.get("category_zh", "")).lower():
                    continue
                filtered.append(s)

            sensor_rows: list[ft.Control] = []
            for s in filtered:
                st = s.get("status", "na")
                st_label, st_tone = {
                    "ok": ("正常", "ok"),
                    "warn": ("告警", "warn"),
                    "critical": ("严重", "error"),
                }.get(st, ("不可用", "neutral"))
                sensor_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        border_radius=7,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(
                            1,
                            ft.Colors.with_opacity(0.45, ft.Colors.ERROR)
                            if st == "critical"
                            else (ft.Colors.with_opacity(0.4, ft.Colors.AMBER) if st == "warn" else ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                        ),
                        content=ft.Row(
                            [
                                ft.Text(str(s.get("name") or "-"), size=12, weight=ft.FontWeight.W_600, expand=2, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(str(s.get("category_zh") or "-"), size=11, color=ft.Colors.ON_SURFACE_VARIANT, width=66),
                                ft.Text(
                                    str(s.get("display") or "N/A"),
                                    size=12.5,
                                    weight=ft.FontWeight.W_700,
                                    font_family=MONO_FONT_FAMILY,
                                    color=ft.Colors.ERROR if st == "critical" else (ft.Colors.AMBER if st == "warn" else ft.Colors.ON_SURFACE),
                                    width=110,
                                ),
                                ft.Text(str(s.get("thresholds") or "-"), size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, expand=2, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                status_pill(st_label, tone=st_tone),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

            if not sensor_rows:
                sensor_list: ft.Control = empty_state_box(
                    ft.Icons.SENSORS_OFF,
                    "暂无匹配的硬件传感器",
                    "请先确认 BMC 已连接，或调整上方分类与关键字筛选条件",
                    expand=True,
                )
            else:
                sensor_list = ft.Column(sensor_rows, spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)

            body_ctrl = ft.Column(
                [
                    ft.Row(
                        [f_tabs, q_tf],
                        spacing=8,
                        run_spacing=6,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    sensor_list,
                ],
                spacing=8,
                expand=True,
            )

        # ── 子页签 3：SEL 系统事件日志 ──
        elif tab.ipmi_sub_tab == "sel":
            def _on_sel_q(e) -> None:
                tab.ipmi_sel_query = str(e.control.value or "")
                self._render_active_stage(force_rebuild=True)
                self._safe_update()

            sel_q_tf = self._bind_local_focus(
                workspace_text_field(
                    hint_text="搜索 SEL 事件或传感器...",
                    value=tab.ipmi_sel_query,
                    expand=True,
                    on_change=_on_sel_q,
                ),
                allow_tab_focus=True,
            )
            skw = tab.ipmi_sel_query.strip().lower()
            vis_sel = [
                ev for ev in sel_entries
                if not skw
                or skw in str(ev.get("sensor", "")).lower()
                or skw in str(ev.get("message", "")).lower()
                or skw in str(ev.get("timestamp", "")).lower()
            ]
            sel_rows: list[ft.Control] = []
            for ev in vis_sel:
                sev = str(ev.get("severity") or "info")
                sel_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        border_radius=7,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                        content=ft.Row(
                            [
                                ft.Text(f"#{ev.get('id', '-')}", size=10.5, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT, width=42),
                                ft.Text(str(ev.get("timestamp") or "-"), size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT, width=142),
                                ft.Text(str(ev.get("sensor") or "-"), size=11.5, weight=ft.FontWeight.W_600, width=115, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(str(ev.get("message") or "-"), size=11.5, expand=True),
                                status_pill(str(ev.get("direction") or "记录"), tone=sev),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

            sel_list: ft.Control = (
                ft.Column(sel_rows, spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)
                if sel_rows
                else empty_state_box(ft.Icons.EVENT_NOTE, "暂无 SEL 硬件事件日志", "当前 BMC 事件日志为空或无匹配记录", expand=True)
            )
            body_ctrl = ft.Column(
                [
                    ft.Row(
                        [
                            sel_q_tf,
                            ft.OutlinedButton("刷新日志", icon=ft.Icons.REFRESH, on_click=lambda _: _do_refresh(reconnect=False)),
                            ft.OutlinedButton(
                                "清空 SEL",
                                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                                style=ft.ButtonStyle(color=ft.Colors.ERROR),
                                on_click=_exec_clear_sel,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    sel_list,
                ],
                spacing=8,
                expand=True,
            )

        # ── 子页签 4：SOL 交互式串口终端 ──
        else:
            self._ipmi_sol_pinned_bottom = True
            self._ipmi_sol_last_state = (sess.sol_active, sess.status_text, sess.last_refreshed_at)
            self._ipmi_sol_span_pre = ft.TextSpan("")
            self._ipmi_sol_span_cur = ft.TextSpan("\u00a0", style=ft.TextStyle(bgcolor="#E6EDF3", color="#0D1117"))
            self._ipmi_sol_span_post = ft.TextSpan("")

            def _on_sol_sel(e: ft.TextSelectionChangeEvent) -> None:
                self._ipmi_sol_selected_text = str(getattr(e, "selected_text", "") or "")

            def _on_sol_tap(_=None) -> None:
                self._active_local_tf = None
                self._local_input_focused = False
                self._sync_local_tf_focus_gates(update_controls=True)
                if not self._ipmi_sol_selected_text:
                    self._reclaim_terminal_focus()

            self._ipmi_sol_screen_txt = ft.Text(
                spans=[self._ipmi_sol_span_pre, self._ipmi_sol_span_cur, self._ipmi_sol_span_post],
                size=12.5,
                font_family=MONO_FONT_FAMILY,
                color="#E6EDF3",
                style=ft.TextStyle(
                    font_family=MONO_FONT_FAMILY,
                    font_family_fallback=MONO_FONT_FALLBACK,
                    size=12.5,
                    height=1.32,
                    color="#E6EDF3",
                ),
                selectable=True,
                on_selection_change=_on_sol_sel,
                on_tap=_on_sol_tap,
            )
            self._ipmi_sol_last_line_count = self._apply_sol_screen_spans(sess)

            def _toggle_sol(_=None) -> None:
                if sess.sol_active:
                    sess.stop_sol()
                    self._render_active_stage(force_rebuild=True)
                    self._safe_update()
                    return

                def _w() -> None:
                    try:
                        if not sess.is_running:
                            sess.connect_and_refresh()
                        sess.start_sol()
                    except Exception as exc:
                        self._run_on_ui(lambda m=str(exc): self._snack(f"启动 SOL 失败: {m}", error=True))
                    self._on_hub_session_activity(tab.tab_id)

                threading.Thread(target=_w, daemon=True).start()

            sol_toolbar = ft.Row(
                [
                    status_pill(sess.sol_status_text, tone="success" if sess.sol_active else "neutral"),
                    ft.FilledButton(
                        "断开 SOL" if sess.sol_active else "启动 SOL",
                        icon=ft.Icons.STOP if sess.sol_active else ft.Icons.PLAY_ARROW,
                        on_click=_toggle_sol,
                    ),
                    ft.OutlinedButton(
                        "发送 Enter",
                        icon=ft.Icons.KEYBOARD_RETURN,
                        disabled=not sess.sol_active,
                        on_click=lambda _: (sess.send_sol(b"\r"), self._reclaim_terminal_focus(delay=0.02)),
                    ),
                    ft.OutlinedButton(
                        "发送 Break",
                        icon=ft.Icons.FLASH_ON,
                        disabled=not sess.sol_active,
                        tooltip="向串口发送硬件 Break 信号（用于 SysRq / 引导中断）",
                        on_click=lambda _: (sess.send_sol(b"", send_break=True), self._snack("已发送串口 Break 信号")),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CONTENT_PASTE,
                        icon_size=16,
                        width=28,
                        height=28,
                        padding=0,
                        tooltip="粘贴剪贴板到 SOL 串口",
                        disabled=not sess.sol_active,
                        on_click=lambda _: self._paste_clipboard_to_sol(sess),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.COPY,
                        icon_size=15,
                        width=28,
                        height=28,
                        padding=0,
                        tooltip="复制 SOL 屏幕内容",
                        on_click=lambda _: self._copy_text(sess.sol_screen.render_text(tail_lines=500), "已复制 SOL 屏幕内容"),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                        icon_size=15,
                        width=28,
                        height=28,
                        padding=0,
                        tooltip="清空 SOL 终端屏幕",
                        on_click=lambda _: (sess.sol_screen.clear_all(), self._apply_sol_screen_spans(sess), self._safe_update()),
                    ),
                ],
                spacing=6,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            sol_blocks: list[ft.Control] = [sol_toolbar]
            if sess.active_transport == "redfish":
                sol_blocks.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        border_radius=8,
                        bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.AMBER),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.36, ft.Colors.AMBER)),
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.AMBER),
                                ft.Text("当前通过 Redfish HTTPS 连接；SOL 串口终端需 BMC 开启 IPMI over LAN (UDP 623)，或直接点击右侧打开 Web HTML5 KVM。", size=11.5, expand=True),
                                ft.OutlinedButton("打开 Web / KVM", icon=ft.Icons.OPEN_IN_BROWSER, on_click=lambda _, h=tab.host_item: self._launch_external_client(h)),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

            top_guard, focus_strip = self._build_focus_trap_strip()
            self._ipmi_sol_scroll_col = ft.Column(
                [self._ipmi_sol_screen_txt],
                scroll=ft.ScrollMode.AUTO,
                on_scroll=self._on_sol_scroll,
                expand=True,
            )
            term_canvas = ft.Container(
                expand=True,
                padding=10,
                border_radius=8,
                bgcolor="#0D1117",
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                on_click=_on_sol_tap,
                content=ft.Column([top_guard, self._ipmi_sol_scroll_col, focus_strip], spacing=0, expand=True),
            )
            sol_blocks.append(term_canvas)
            body_ctrl = ft.Column(sol_blocks, spacing=8, expand=True)

        return ft.Column(
            [*header_stack, body_ctrl],
            spacing=8,
            expand=True,
        )

    def _build_serial_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        sess = tab.serial_session
        assert sess is not None

        def _switch_mode(mode_key: str) -> None:
            if tab.serial_view_mode == mode_key:
                return
            tab.serial_view_mode = mode_key
            self._render_active_stage(force_rebuild=True)
            self._safe_update()
            if mode_key == "terminal":
                self._reclaim_terminal_focus(delay=0.04)

        def _toggle_conn(_=None) -> None:
            if sess.is_running:
                sess.disconnect()
                self._render_active_stage(force_rebuild=True)
                self._safe_update()
                return

            def _w() -> None:
                try:
                    sess.open()
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"打开串口失败: {m}", error=True))
                self._on_hub_session_activity(tab.tab_id)

            threading.Thread(target=_w, daemon=True).start()

        def _toggle_raw(_=None) -> None:
            tab.serial_raw_kbd = not tab.serial_raw_kbd
            self._render_active_stage(force_rebuild=True)
            self._safe_update()
            if tab.serial_raw_kbd:
                self._reclaim_terminal_focus(delay=0.03)

        mode_tabs, _ = segmented_tabs(
            [
                ("terminal", "交互终端", ft.Icons.TERMINAL),
                ("hex", "HEX 监视", ft.Icons.DATA_OBJECT),
            ],
            tab.serial_view_mode,
            _switch_mode,
        )

        self._serial_counters_txt = ft.Text(
            f"RX {sess.rx_bytes} B · TX {sess.tx_bytes} B",
            size=11,
            font_family=MONO_FONT_FAMILY,
            color=ft.Colors.ON_SURFACE_VARIANT,
            no_wrap=True,
        )
        dtr_sw = workspace_switch(
            label="DTR",
            value=sess.dtr,
            on_change=lambda e: sess.set_modem_lines(dtr=bool(e.control.value)),
        )
        rts_sw = workspace_switch(
            label="RTS",
            value=sess.rts,
            on_change=lambda e: sess.set_modem_lines(rts=bool(e.control.value)),
        )
        raw_chip = ft.Container(
            visible=(tab.serial_view_mode == "terminal"),
            padding=ft.Padding.symmetric(horizontal=7, vertical=3),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.16, ft.Colors.GREEN) if tab.serial_raw_kbd else ft.Colors.SURFACE_CONTAINER_HIGH,
            ink=True,
            tooltip="开启时键盘输入实时直发串口；关闭时通过底部发送栏发送指令",
            on_click=_toggle_raw,
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.KEYBOARD_ALT_OUTLINED,
                        size=13,
                        color=ft.Colors.GREEN if tab.serial_raw_kbd else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(
                        "实时按键" if tab.serial_raw_kbd else "行发送",
                        size=11,
                        color=ft.Colors.GREEN if tab.serial_raw_kbd else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=3,
                tight=True,
            ),
        )

        conn_tone = "success" if sess.is_running else ("error" if sess.last_error else "neutral")
        top_bar = ft.Row(
            [
                ft.Row(
                    [status_pill(sess.status_text, tone=conn_tone), mode_tabs, raw_chip, dtr_sw, rts_sw],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        self._serial_counters_txt,
                        ft.OutlinedButton(
                            "断开" if sess.is_running else "打开串口",
                            icon=ft.Icons.LINK_OFF if sess.is_running else ft.Icons.USB,
                            on_click=_toggle_conn,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.FLASH_ON,
                            icon_size=15,
                            width=28,
                            height=28,
                            padding=0,
                            tooltip="发送串口 Break 信号",
                            disabled=not sess.is_running,
                            on_click=lambda _: (sess.send_break(), self._snack("已发送串口 Break 信号")),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                            icon_size=15,
                            width=28,
                            height=28,
                            padding=0,
                            tooltip="清空缓冲与收发计数",
                            on_click=lambda _: (sess.clear_buffers(), self._render_active_stage(force_rebuild=True), self._safe_update()),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            icon_size=15,
                            width=28,
                            height=28,
                            padding=0,
                            tooltip="复制全部串口收发日志 (HEX + ASCII)",
                            on_click=lambda _: self._copy_text(
                                sess.export_log_text() if tab.serial_view_mode == "hex" else sess.screen.render_text(tail_lines=600),
                                "已复制串口日志",
                            ),
                        ),
                    ],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=6,
            run_spacing=6,
            wrap=True,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 中央区域：交互终端 或 HEX 协议监视
        if tab.serial_view_mode == "terminal":
            self._serial_pinned_bottom = True
            self._serial_last_state = (sess.is_running, sess.status_text, sess.cyclic_active)
            self._serial_span_pre = ft.TextSpan("")
            self._serial_span_cur = ft.TextSpan("\u00a0", style=ft.TextStyle(bgcolor="#E6EDF3", color="#0D1117"))
            self._serial_span_post = ft.TextSpan("")

            def _on_ser_sel(e: ft.TextSelectionChangeEvent) -> None:
                self._serial_selected_text = str(getattr(e, "selected_text", "") or "")

            def _on_ser_tap(_=None) -> None:
                self._active_local_tf = None
                self._local_input_focused = False
                self._sync_local_tf_focus_gates(update_controls=True)
                if not self._serial_selected_text:
                    self._reclaim_terminal_focus()

            self._serial_screen_txt = ft.Text(
                spans=[self._serial_span_pre, self._serial_span_cur, self._serial_span_post],
                size=12.5,
                font_family=MONO_FONT_FAMILY,
                color="#E6EDF3",
                style=ft.TextStyle(
                    font_family=MONO_FONT_FAMILY,
                    font_family_fallback=MONO_FONT_FALLBACK,
                    size=12.5,
                    height=1.32,
                    color="#E6EDF3",
                ),
                selectable=True,
                on_selection_change=_on_ser_sel,
                on_tap=_on_ser_tap,
            )
            self._serial_last_line_count = self._apply_serial_screen_spans(sess)
            top_guard, focus_strip = self._build_focus_trap_strip()
            self._serial_scroll_col = ft.Column(
                [self._serial_screen_txt],
                scroll=ft.ScrollMode.AUTO,
                on_scroll=self._on_serial_scroll,
                expand=True,
            )
            main_pane: ft.Control = ft.Container(
                expand=True,
                padding=10,
                border_radius=8,
                bgcolor="#0D1117",
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                on_click=_on_ser_tap,
                content=ft.Column([top_guard, self._serial_scroll_col, focus_strip], spacing=0, expand=True),
            )
        else:
            frames = list(sess.frames)[-200:]
            frame_rows: list[ft.Control] = []
            for fr in reversed(frames):
                is_rx = fr["dir"] == "RX"
                frame_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                        border_radius=5,
                        bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.CYAN if is_rx else ft.Colors.AMBER),
                        content=ft.Row(
                            [
                                ft.Text(fr["ts"], size=11, font_family=MONO_FONT_FAMILY, color="#8B949E", width=92),
                                status_pill(f"{fr['dir']} {fr['size']}B", tone="info" if is_rx else "warn"),
                                ft.Text(
                                    fr["hex"],
                                    size=11.5,
                                    font_family=MONO_FONT_FAMILY,
                                    color="#79C0FF" if is_rx else "#FFA657",
                                    selectable=True,
                                    expand=3,
                                ),
                                ft.Text(
                                    fr["ascii"],
                                    size=11.5,
                                    font_family=MONO_FONT_FAMILY,
                                    color="#E6EDF3",
                                    selectable=True,
                                    expand=2,
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            main_pane = ft.Container(
                expand=True,
                padding=8,
                border_radius=8,
                bgcolor="#0D1117",
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                content=(
                    ft.Column(frame_rows, spacing=3, scroll=ft.ScrollMode.AUTO, expand=True)
                    if frame_rows
                    else empty_state_box(
                        ft.Icons.DATA_OBJECT,
                        "等待串口收发数据帧",
                        "已打开串口后，所有收发字节将以毫秒级时间戳 + HEX + ASCII 实时记录在此",
                        expand=True,
                    )
                ),
            )

        # 底部快速发送栏（支持文本 / HEX、行尾符、本地回显、定时循环发送）
        send_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="输入串口数据（HEX 模式支持如 AA 55 01 0D），回车立即发送...",
                value=tab.serial_send_draft,
                expand=True,
                on_change=lambda e: setattr(tab, "serial_send_draft", str(e.control.value or "")),
            ),
            allow_tab_focus=(tab.serial_view_mode != "terminal" or not tab.serial_raw_kbd),
        )
        eol_dd = workspace_dropdown(
            value=sess.line_ending,
            width=124,
            options=[ft.dropdown.Option(k, v[1]) for k, v in LINE_ENDINGS.items()],
            on_select=lambda e: setattr(sess, "line_ending", str(e.control.value or "crlf")),
        )
        hex_sw = workspace_switch(
            label="HEX 发送",
            value=sess.hex_send,
            on_change=lambda e: setattr(sess, "hex_send", bool(e.control.value)),
        )
        echo_sw = workspace_switch(
            label="本地回显",
            value=sess.local_echo,
            on_change=lambda e: setattr(sess, "local_echo", bool(e.control.value)),
        )
        ms_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="ms",
                value=tab.serial_cyclic_ms,
                width=74,
                on_change=lambda e: setattr(tab, "serial_cyclic_ms", str(e.control.value or "1000")),
            ),
            allow_tab_focus=(tab.serial_view_mode != "terminal" or not tab.serial_raw_kbd),
        )

        def _do_send(_=None) -> None:
            payload = str(send_tf.value or "")
            tab.serial_send_draft = payload
            try:
                n = sess.send_payload(payload, as_hex=sess.hex_send, append_eol=not sess.hex_send)
                if n == 0 and not payload:
                    sess.send_payload("", as_hex=False, append_eol=True)
                self._on_hub_session_activity(tab.tab_id)
            except Exception as exc:
                self._snack(f"发送失败: {exc}", error=True)

        send_tf.on_submit = _do_send

        def _toggle_cyclic(_=None) -> None:
            if sess.cyclic_active:
                sess.stop_cyclic_send()
                self._render_active_stage(force_rebuild=True)
                self._safe_update()
                return
            payload = str(send_tf.value or "")
            if not payload:
                self._snack("请先输入要定时发送的内容", error=True)
                return
            try:
                interval = int(ms_tf.value or 1000)
                sess.start_cyclic_send(payload, interval_ms=interval, as_hex=sess.hex_send)
                self._render_active_stage(force_rebuild=True)
                self._safe_update()
            except Exception as exc:
                self._snack(f"启动循环发送失败: {exc}", error=True)

        send_bar = ft.Column(
            [
                ft.Row(
                    [
                        send_tf,
                        eol_dd,
                        ft.FilledButton("发送", icon=ft.Icons.SEND, on_click=_do_send),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        ft.Row([hex_sw, echo_sw], spacing=8, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        ft.Row(
                            [
                                ft.Text("定时循环 (ms)", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ms_tf,
                                ft.OutlinedButton(
                                    "停止循环" if sess.cyclic_active else "循环发送",
                                    icon=ft.Icons.STOP if sess.cyclic_active else ft.Icons.REPEAT,
                                    on_click=_toggle_cyclic,
                                ),
                            ],
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                    run_spacing=6,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=6,
            tight=True,
        )

        blocks: list[ft.Control] = [top_bar]
        if sess.last_error:
            blocks.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.36, ft.Colors.ERROR)),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.ERROR_OUTLINE, size=15, color=ft.Colors.ERROR),
                            ft.Text(sess.last_error, size=11.5, color=ft.Colors.ERROR, expand=True),
                            ft.OutlinedButton("重新打开", icon=ft.Icons.REFRESH, on_click=_toggle_conn),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        blocks.extend([main_pane, send_bar])
        return ft.Column(blocks, spacing=8, expand=True)
