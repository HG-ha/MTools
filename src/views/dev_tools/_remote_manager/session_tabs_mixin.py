# -*- coding: utf-8 -*-
"""远程工作台：主机侧栏筛选、多协议标签栏渲染、会话活动增量刷新与连接总览台。"""

from __future__ import annotations

import asyncio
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
from utils.lifecycle import is_control_mounted
from .common import _PROTO_COLORS


class RemoteSessionTabsMixin:
    """远程工作台：主机侧栏筛选、多协议标签栏渲染、会话活动增量刷新与连接总览台。"""

    def _refresh_hosts(self, update: bool = True) -> None:
        hosts = self.service.list_hosts(
            protocol=self.proto_filter.value or "all",
            query=self.search_tf.value or "",
        )
        open_host_ids = {t.host_item.get("id") for t in self.hub.list_tabs() if t.is_alive}
        self.host_list_col.controls.clear()

        if not hosts:
            self.host_list_col.scroll = None
            self.host_list_col.controls.append(
                empty_state_box(
                    ft.Icons.DNS_OUTLINED,
                    "暂无主机资产",
                    "点击右上角「新建主机」或菜单导入 ~/.ssh/config",
                    expand=True,
                )
            )
        else:
            self.host_list_col.scroll = ft.ScrollMode.AUTO
            if self._selected_host_id not in {h["id"] for h in hosts}:
                self._selected_host_id = hosts[0]["id"]

            for h in hosts:
                hid = h["id"]
                proto = h.get("protocol", "ssh")
                color = _PROTO_COLORS.get(proto, ft.Colors.BLUE)
                selected = (hid == self._selected_host_id)
                is_live = (hid in open_host_ids)
                probe = self._probe_results.get(hid)

                badges: list[ft.Control] = [
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=5, vertical=1),
                        border_radius=4,
                        bgcolor=ft.Colors.with_opacity(0.16, color),
                        content=ft.Text(proto.upper(), size=10, weight=ft.FontWeight.W_700, color=color),
                    ),
                    ft.Text(
                        h["name"],
                        size=12,
                        weight=ft.FontWeight.W_600,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                    ),
                ]
                if is_live:
                    badges.append(ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=10, color=ft.Colors.GREEN))
                elif probe is not None:
                    ok_p = probe.get("reachable", False)
                    badges.append(
                        ft.Text(
                            f"{probe['latency_ms']:.0f}ms" if ok_p else "离线",
                            size=10,
                            color=ft.Colors.GREEN if ok_p else ft.Colors.ERROR,
                        )
                    )

                if proto == "serial":
                    so = h.get("serial_options") or {}
                    endpoint = f"{h['host']} · {so.get('baudrate', h.get('port', 115200))} {so.get('bytesize', 8)}{so.get('parity', 'N')}{so.get('stopbits', 1)}"
                else:
                    endpoint = f"{h['username']}@{h['host']}:{h['port']}" if h.get("username") else f"{h['host']}:{h['port']}"
                card = ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if selected else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(
                        1.2 if selected else 1,
                        ft.Colors.PRIMARY if selected else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                    ),
                    ink=True,
                    on_click=lambda _, host_id=hid: self._on_click_host_card(host_id),
                    content=ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Row(badges, spacing=5, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                    ft.Text(
                                        endpoint,
                                        size=10,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        font_family=MONO_FONT_FAMILY,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.PLAY_ARROW_ROUNDED,
                                icon_size=19,
                                tooltip="在右侧新标签页内直接连接并操作",
                                on_click=lambda _, item=h: self.open_host_in_tab(item, reuse_existing=False),
                            ),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
                self.host_list_col.controls.append(card)

        if self.hub.active_tab_id in (None, self.OVERVIEW_TAB):
            self._render_active_stage(force_rebuild=True)
        if update:
            self._safe_update()

    def _on_click_host_card(self, host_id: str) -> None:
        self._selected_host_id = host_id
        self.hub.active_tab_id = self.OVERVIEW_TAB
        self._refresh_hosts(update=False)
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._safe_update()

    def open_host_in_tab(
        self,
        host_item: dict[str, Any],
        *,
        reuse_existing: bool = True,
        custom_ssh_argv: Optional[list[str]] = None,
    ) -> Optional[RemoteTabEntry]:
        """在软件内打开一个 SSH / VNC / RDP 会话标签页并异步建立连接。"""
        proto = str(host_item.get("protocol") or "ssh").lower()
        jump_host = None
        jump_id = str(host_item.get("vnc_via_ssh_id") or "").strip()
        if jump_id:
            jump_host = self.service.get_host(jump_id)

        try:
            entry = self.hub.open_tab(
                host_item,
                ssh_jump_host=jump_host,
                reuse_existing=reuse_existing,
                custom_ssh_argv=custom_ssh_argv,
            )
        except Exception as exc:
            self._snack(str(exc), error=True)
            return None

        if host_item.get("id"):
            self.service.mark_connected(host_item["id"])

        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._refresh_hosts(update=False)
        self._safe_update()
        self._reclaim_terminal_focus(delay=0.04)

        # 若会话尚未连接，后台发起非阻塞建连
        if proto == "ssh" and entry.ssh_session and not entry.ssh_session.is_running:
            def _start_ssh() -> None:
                try:
                    entry.ssh_session.start()  # type: ignore[union-attr]
                except Exception as exc:
                    entry.ssh_session.screen.feed_text(f"\r\n[连接失败] {exc}\r\n")  # type: ignore[union-attr]
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_ssh, daemon=True).start()

        elif proto == "ftp" and entry.ftp_session and not entry.ftp_session.is_running:
            def _start_ftp() -> None:
                try:
                    entry.ftp_session.connect()  # type: ignore[union-attr]
                    self._on_hub_session_activity(entry.tab_id)
                    self._load_remote_dir_async(entry, entry.remote_cwd or "/", force_network=True)
                except Exception as exc:
                    self._run_on_ui(lambda e_msg=str(exc): self._snack(f"FTP 连接失败: {e_msg}", error=True))
                    self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_ftp, daemon=True).start()

        elif proto == "vnc" and entry.vnc_session and not entry.vnc_session.is_running:
            def _start_vnc() -> None:
                try:
                    entry.vnc_session.connect()  # type: ignore[union-attr]
                except Exception as exc:
                    self._run_on_ui(lambda e_msg=str(exc): self._snack(f"VNC 连接失败: {e_msg}", error=True))
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_vnc, daemon=True).start()

        elif proto == "rdp" and entry.rdp_session and entry.rdp_session.inspect_result is None:
            def _probe_rdp() -> None:
                entry.rdp_session.probe_handshake()  # type: ignore[union-attr]
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_probe_rdp, daemon=True).start()

        elif proto == "ipmi" and entry.ipmi_session and not entry.ipmi_session.is_running and not entry.ipmi_session.loading:
            def _start_ipmi() -> None:
                try:
                    entry.ipmi_session.connect_and_refresh()  # type: ignore[union-attr]
                except Exception as exc:
                    self._run_on_ui(lambda e_msg=str(exc): self._snack(f"IPMI / BMC 连接失败: {e_msg}", error=True))
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_ipmi, daemon=True).start()

        elif proto == "serial" and entry.serial_session and not entry.serial_session.is_running:
            def _start_serial() -> None:
                try:
                    entry.serial_session.open()  # type: ignore[union-attr]
                except Exception as exc:
                    self._run_on_ui(lambda e_msg=str(exc): self._snack(f"打开串口失败: {e_msg}", error=True))
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_serial, daemon=True).start()

        return entry

    def _switch_tab(self, tab_id: str) -> None:
        if tab_id == self.OVERVIEW_TAB and self._immersive_mode:
            self.set_fullscreen(False, update=False)
        if self.hub.active_tab_id == tab_id and self._mounted_stage_tab_id == tab_id:
            return
        # 切换离开 VNC 标签页时清空旧 Image Base64 引用，只保留当前可见标签图像在 Flutter 纹理缓存
        if self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self._active_local_tf = None
        self._local_input_focused = False
        self.hub.active_tab_id = tab_id
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._safe_update()
        self._reclaim_terminal_focus(delay=0.04)

    def _close_tab(self, tab_id: str) -> None:
        if self._mounted_stage_tab_id == tab_id and self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self.hub.close_tab(tab_id)
        if self.hub.active_tab_id is None:
            self.hub.active_tab_id = self.OVERVIEW_TAB
            if self._immersive_mode:
                self.set_fullscreen(False, update=False)
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._refresh_hosts(update=False)
        self._safe_update()
        self._reclaim_terminal_focus(delay=0.04)

    def _on_close_all_tabs(self, _=None) -> None:
        if self._immersive_mode:
            self.set_fullscreen(False, update=False)
        if self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self.hub.close_all()
        self.hub.active_tab_id = self.OVERVIEW_TAB
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._refresh_hosts(update=False)
        self._snack("已关闭全部会话标签页并释放连接资源")
        self._safe_update()

    def _render_tab_strip(self) -> None:
        tabs = self.hub.list_tabs()
        active_id = self.hub.active_tab_id or self.OVERVIEW_TAB
        self.close_all_tabs_btn.visible = len(tabs) >= 2

        ov_active = (active_id == self.OVERVIEW_TAB)
        pills: list[ft.Control] = [
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                border_radius=8,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if ov_active else ft.Colors.SURFACE_CONTAINER_HIGH,
                ink=True,
                on_click=lambda _: self._switch_tab(self.OVERVIEW_TAB),
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.DASHBOARD_OUTLINED, size=14, color=ft.Colors.ON_PRIMARY_CONTAINER if ov_active else ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text("资产概览", size=12, weight=ft.FontWeight.W_600 if ov_active else ft.FontWeight.W_400),
                    ],
                    spacing=5,
                    tight=True,
                ),
            )
        ]

        proto_icons = {
            "ssh": ft.Icons.TERMINAL,
            "ftp": ft.Icons.FOLDER_SHARED_OUTLINED,
            "vnc": ft.Icons.DESKTOP_MAC_OUTLINED,
            "rdp": ft.Icons.WINDOW_OUTLINED,
            "ipmi": ft.Icons.DEVELOPER_BOARD,
            "serial": ft.Icons.USB,
        }
        for t in tabs:
            tid = t.tab_id
            is_act = (tid == active_id)
            alive = t.is_alive
            dot_col = ft.Colors.GREEN if alive else ft.Colors.OUTLINE
            pills.append(
                ft.Container(
                    padding=ft.Padding.only(left=9, right=4, top=4, bottom=4),
                    border_radius=8,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_act else ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.PRIMARY if is_act else ft.Colors.TRANSPARENT),
                    ink=True,
                    on_click=lambda _, x=tid: self._switch_tab(x),
                    content=ft.Row(
                        [
                            ft.Icon(proto_icons.get(t.protocol, ft.Icons.TERMINAL), size=13, color=_PROTO_COLORS.get(t.protocol, ft.Colors.PRIMARY)),
                            ft.Text(t.title[:20], size=12, weight=ft.FontWeight.W_600 if is_act else ft.FontWeight.W_400, no_wrap=True),
                            ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=8, color=dot_col),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=13,
                                width=22,
                                height=22,
                                padding=0,
                                tooltip="断开并关闭此标签页",
                                on_click=lambda _, x=tid: self._close_tab(x),
                            ),
                        ],
                        spacing=4,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        self.tab_strip_row.controls = pills

    def _apply_ssh_screen_spans(self, sess) -> int:
        """将 VT100 缓冲同步到预分配的三段式 TextSpan（零控件新建开销），返回当前渲染总行数。"""
        pre, cur_ch, post, total_lines = sess.screen.render_cursor_parts(tail_lines=160)
        if not pre and not post and not sess.is_running and sess._exit_code is None:
            pre = "正在建立 SSH 交互终端会话..."
            cur_ch = ""
        if self._ssh_span_pre is not None and self._ssh_span_cur is not None and self._ssh_span_post is not None:
            self._ssh_span_pre.text = pre
            # Flutter 对行尾普通空白不会绘制 TextSpan 背景色，用不换行空格确保行尾块状光标可见
            self._ssh_span_cur.text = "\u00a0" if cur_ch == " " else cur_ch
            self._ssh_span_post.text = post
        elif self._ssh_screen_txt is not None:
            self._ssh_screen_txt.value = pre + ("\u00a0" if cur_ch == " " else cur_ch) + post
        return total_lines

    async def _scroll_ssh_to_bottom_async(self, *, confirm_next_frame: bool = False) -> None:
        col = self._ssh_scroll_col
        if col is None or not self._ssh_pinned_bottom or self._disposed or self._is_mock_page():
            return
        if is_control_mounted(col):
            try:
                await col.scroll_to(offset=-1, duration=0)
            except Exception:
                return
        if confirm_next_frame:
            await asyncio.sleep(0.016)
            if (
                not self._disposed
                and self._ssh_pinned_bottom
                and self._ssh_scroll_col is col
                and is_control_mounted(col)
            ):
                try:
                    await col.scroll_to(offset=-1, duration=0)
                except Exception:
                    pass

    def _on_ssh_scroll(self, e: ft.OnScrollEvent) -> None:
        """监测用户滚轮回看历史：距底部 <= 28px 自动吸附底部，向上翻阅时暂停强制拉底。"""
        try:
            after = float(getattr(e, "extent_after", 0.0) or 0.0)
            self._ssh_pinned_bottom = after <= 28.0
        except Exception:
            pass

    def _on_hub_session_activity(self, tab_id: str) -> None:
        if self._disposed:
            return

        # 极速叶子通道：当前活跃 SSH 标签在连接状态未变化时，仅更新单个终端 Text 节点并触底滚动，
        # 彻底跳过标签栏重建、状态胶囊重建与整棵 RemoteManagerView.update() 序列化开销。
        if not self._is_mock_page() and tab_id == self.hub.active_tab_id:
            tab_fast = self.hub.get_tab(tab_id)
            if (
                tab_fast is not None
                and tab_fast.protocol == "serial"
                and tab_fast.serial_view_mode == "terminal"
                and tab_fast.serial_session is not None
                and self._serial_screen_txt is not None
                and (
                    tab_fast.serial_session.is_running,
                    tab_fast.serial_session.status_text,
                    tab_fast.serial_session.cyclic_active,
                )
                == self._serial_last_state
            ):
                if self._serial_ui_flush_pending:
                    return
                self._serial_ui_flush_pending = True

                async def _fast_serial_flush() -> None:
                    self._serial_ui_flush_pending = False
                    if self._disposed or tab_id != self.hub.active_tab_id:
                        return
                    tb = self.hub.get_tab(tab_id)
                    if (
                        tb is None
                        or tb.protocol != "serial"
                        or tb.serial_view_mode != "terminal"
                        or tb.serial_session is None
                        or self._serial_screen_txt is None
                    ):
                        return
                    total_lines = self._apply_serial_screen_spans(tb.serial_session)
                    line_changed = total_lines != self._serial_last_line_count
                    self._serial_last_line_count = total_lines
                    if is_control_mounted(self._serial_screen_txt):
                        try:
                            self._serial_screen_txt.update()
                        except Exception:
                            pass
                    if self._serial_counters_txt is not None and is_control_mounted(self._serial_counters_txt):
                        try:
                            self._serial_counters_txt.update()
                        except Exception:
                            pass
                    if self._serial_pinned_bottom:
                        await self._scroll_serial_to_bottom_async(confirm_next_frame=line_changed)

                try:
                    self._page.run_task(_fast_serial_flush)
                    return
                except Exception:
                    self._serial_ui_flush_pending = False

            if (
                tab_fast is not None
                and tab_fast.protocol == "ipmi"
                and tab_fast.ipmi_sub_tab == "sol"
                and tab_fast.ipmi_session is not None
                and self._ipmi_sol_screen_txt is not None
                and (
                    tab_fast.ipmi_session.sol_active,
                    tab_fast.ipmi_session.status_text,
                    tab_fast.ipmi_session.last_refreshed_at,
                )
                == self._ipmi_sol_last_state
            ):
                if self._ipmi_sol_ui_flush_pending:
                    return
                self._ipmi_sol_ui_flush_pending = True

                async def _fast_sol_flush() -> None:
                    self._ipmi_sol_ui_flush_pending = False
                    if self._disposed or tab_id != self.hub.active_tab_id:
                        return
                    tb = self.hub.get_tab(tab_id)
                    if (
                        tb is None
                        or tb.protocol != "ipmi"
                        or tb.ipmi_sub_tab != "sol"
                        or tb.ipmi_session is None
                        or self._ipmi_sol_screen_txt is None
                    ):
                        return
                    total_lines = self._apply_sol_screen_spans(tb.ipmi_session)
                    line_changed = total_lines != self._ipmi_sol_last_line_count
                    self._ipmi_sol_last_line_count = total_lines
                    if is_control_mounted(self._ipmi_sol_screen_txt):
                        try:
                            self._ipmi_sol_screen_txt.update()
                        except Exception:
                            pass
                    if self._ipmi_sol_pinned_bottom:
                        await self._scroll_sol_to_bottom_async(confirm_next_frame=line_changed)

                try:
                    self._page.run_task(_fast_sol_flush)
                    return
                except Exception:
                    self._ipmi_sol_ui_flush_pending = False

            if (
                tab_fast is not None
                and tab_fast.protocol == "ssh"
                and tab_fast.ssh_session is not None
                and self._ssh_screen_txt is not None
                and (tab_fast.ssh_session.is_running, tab_fast.ssh_session.status_text) == self._ssh_last_status
            ):
                if self._ssh_ui_flush_pending:
                    return
                self._ssh_ui_flush_pending = True

                async def _fast_ssh_flush() -> None:
                    self._ssh_ui_flush_pending = False
                    if self._disposed or tab_id != self.hub.active_tab_id:
                        return
                    tb = self.hub.get_tab(tab_id)
                    if tb is None or tb.protocol != "ssh" or tb.ssh_session is None or self._ssh_screen_txt is None:
                        return
                    cur_st = (tb.ssh_session.is_running, tb.ssh_session.status_text)
                    if cur_st != self._ssh_last_status:
                        self._ssh_last_status = cur_st
                        self._apply_ssh_screen_spans(tb.ssh_session)
                        if self._ssh_status_pill is not None:
                            p = status_pill(tb.ssh_session.status_text, tone="success" if tb.ssh_session.is_running else "neutral")
                            self._ssh_status_pill.bgcolor = p.bgcolor
                            self._ssh_status_pill.content = p.content
                        self._render_tab_strip()
                        self._safe_update()
                        await self._scroll_ssh_to_bottom_async(confirm_next_frame=True)
                        return

                    total_lines = self._apply_ssh_screen_spans(tb.ssh_session)
                    line_changed = total_lines != self._ssh_last_line_count
                    self._ssh_last_line_count = total_lines
                    if is_control_mounted(self._ssh_screen_txt):
                        try:
                            self._ssh_screen_txt.update()
                        except Exception:
                            pass
                    if self._ssh_pinned_bottom:
                        await self._scroll_ssh_to_bottom_async(confirm_next_frame=line_changed)

                try:
                    self._page.run_task(_fast_ssh_flush)
                    return
                except Exception:
                    self._ssh_ui_flush_pending = False

        def _sync_ui() -> None:
            self._render_tab_strip()
            if tab_id != self.hub.active_tab_id:
                return
            tab = self.hub.get_tab(tab_id)
            if tab is None:
                return
            if tab.protocol == "ssh" and tab.ssh_session and self._ssh_screen_txt is not None:
                self._ssh_last_status = (tab.ssh_session.is_running, tab.ssh_session.status_text)
                self._ssh_last_line_count = self._apply_ssh_screen_spans(tab.ssh_session)
                if self._ssh_status_pill is not None:
                    p = status_pill(tab.ssh_session.status_text, tone="success" if tab.ssh_session.is_running else "neutral")
                    self._ssh_status_pill.bgcolor = p.bgcolor
                    self._ssh_status_pill.content = p.content
                if not self._is_mock_page() and self._ssh_pinned_bottom:
                    try:
                        self._page.run_task(self._scroll_ssh_to_bottom_async, confirm_next_frame=True)
                    except Exception:
                        pass
            elif tab.protocol == "vnc" and tab.vnc_session:
                if self._vnc_image is None:
                    self._render_active_stage(force_rebuild=True)
                else:
                    uri = tab.vnc_session.get_jpeg_data_uri(
                        quality=82 if self._immersive_mode else 76,
                        max_width=1920 if self._immersive_mode else 1360,
                    )
                    if uri:
                        self._vnc_image.src = uri
                    if self._vnc_status_pill is not None:
                        p = status_pill(tab.vnc_session.status_text, tone="success" if tab.vnc_session.is_running else "error")
                        self._vnc_status_pill.bgcolor = p.bgcolor
                        self._vnc_status_pill.content = p.content
            elif tab.protocol == "ftp" and tab.ftp_session:
                if self._ftp_status_pill is not None:
                    tone = "success" if tab.ftp_session.is_running else ("error" if tab.ftp_session.last_error else "neutral")
                    p = status_pill(tab.ftp_session.status_text, tone=tone)
                    self._ftp_status_pill.bgcolor = p.bgcolor
                    self._ftp_status_pill.content = p.content
                else:
                    self._render_active_stage(force_rebuild=True)
            elif tab.protocol == "rdp":
                self._render_active_stage(force_rebuild=True)
            elif tab.protocol == "ipmi":
                if (
                    tab.ipmi_sub_tab == "sol"
                    and tab.ipmi_session is not None
                    and self._ipmi_sol_screen_txt is not None
                    and (
                        tab.ipmi_session.sol_active,
                        tab.ipmi_session.status_text,
                        tab.ipmi_session.last_refreshed_at,
                    )
                    == self._ipmi_sol_last_state
                ):
                    self._ipmi_sol_last_line_count = self._apply_sol_screen_spans(tab.ipmi_session)
                    if not self._is_mock_page() and self._ipmi_sol_pinned_bottom:
                        try:
                            self._page.run_task(self._scroll_sol_to_bottom_async, confirm_next_frame=True)
                        except Exception:
                            pass
                else:
                    self._render_active_stage(force_rebuild=True)
            elif tab.protocol == "serial":
                if (
                    tab.serial_view_mode == "terminal"
                    and tab.serial_session is not None
                    and self._serial_screen_txt is not None
                    and (
                        tab.serial_session.is_running,
                        tab.serial_session.status_text,
                        tab.serial_session.cyclic_active,
                    )
                    == self._serial_last_state
                ):
                    self._serial_last_line_count = self._apply_serial_screen_spans(tab.serial_session)
                    if not self._is_mock_page() and self._serial_pinned_bottom:
                        try:
                            self._page.run_task(self._scroll_serial_to_bottom_async, confirm_next_frame=True)
                        except Exception:
                            pass
                else:
                    self._render_active_stage(force_rebuild=True)

        self._run_on_ui(_sync_ui)

    def _render_active_stage(self, *, force_rebuild: bool = False) -> None:
        active_id = self.hub.active_tab_id or self.OVERVIEW_TAB
        if not force_rebuild and self._mounted_stage_tab_id == active_id:
            return

        self._dismiss_context_menu(update=False)
        self._mounted_stage_tab_id = active_id
        self._stage_local_tfs.clear()
        self._term_kbd_listener = None
        self._ssh_screen_txt = None
        self._ssh_span_pre = None
        self._ssh_span_cur = None
        self._ssh_span_post = None
        self._ssh_scroll_col = None
        self._ssh_last_status = None
        self._ssh_selected_text = ""
        self._ssh_ui_flush_pending = False
        self._ssh_status_pill = None
        self._ftp_status_pill = None
        self._file_browser_host = None
        self._file_entries_col = None
        self._file_count_txt = None
        if self._vnc_image is not None:
            self._vnc_image.src = ""
        self._vnc_image = None
        self._vnc_status_pill = None
        self._ipmi_sol_screen_txt = None
        self._ipmi_sol_span_pre = None
        self._ipmi_sol_span_cur = None
        self._ipmi_sol_span_post = None
        self._ipmi_sol_scroll_col = None
        self._ipmi_sol_selected_text = ""
        self._ipmi_sol_ui_flush_pending = False
        self._ipmi_sol_last_state = None
        self._serial_screen_txt = None
        self._serial_span_pre = None
        self._serial_span_cur = None
        self._serial_span_post = None
        self._serial_scroll_col = None
        self._serial_counters_txt = None
        self._serial_selected_text = ""
        self._serial_ui_flush_pending = False
        self._serial_last_state = None

        if active_id == self.OVERVIEW_TAB:
            self._sync_local_tf_focus_gates(update_controls=False)
            self.stage_host.content = self._build_overview_stage()
            return

        tab = self.hub.get_tab(active_id)
        if tab is None:
            self.hub.active_tab_id = self.OVERVIEW_TAB
            self._sync_local_tf_focus_gates(update_controls=False)
            self.stage_host.content = self._build_overview_stage()
            return

        if tab.protocol == "ssh":
            self.stage_host.content = self._build_ssh_tab_stage(tab)
        elif tab.protocol == "ftp":
            self.stage_host.content = self._build_ftp_tab_stage(tab)
        elif tab.protocol == "vnc":
            self.stage_host.content = self._build_vnc_tab_stage(tab)
        elif tab.protocol == "ipmi":
            self.stage_host.content = self._build_ipmi_tab_stage(tab)
        elif tab.protocol == "serial":
            self.stage_host.content = self._build_serial_tab_stage(tab)
        else:
            self.stage_host.content = self._build_rdp_tab_stage(tab)
        self._sync_local_tf_focus_gates(update_controls=False)

    def _build_overview_stage(self) -> ft.Control:
        host = self.service.get_host(self._selected_host_id) if self._selected_host_id else None
        if not host:
            return empty_state_box(
                ft.Icons.COMPUTER_OUTLINED,
                "选择左侧主机或新建主机",
                "支持在软件内开启多个 SSH 交互终端、VNC 实时远程桌面与 RDP 跳板会话标签页",
                expand=True,
            )

        proto = host.get("protocol", "ssh")
        color = _PROTO_COLORS.get(proto, ft.Colors.BLUE)
        if proto == "serial":
            sopts = host.get("serial_options") or {}
            endpoint = f"{host['host']} ({sopts.get('baudrate', host.get('port', 115200))} {sopts.get('bytesize', 8)}{sopts.get('parity', 'N')}{sopts.get('stopbits', 1)})"
        else:
            endpoint = f"{host['username']}@{host['host']}:{host['port']}" if host.get("username") else f"{host['host']}:{host['port']}"

        top_bar = ft.Row(
            [
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                    border_radius=6,
                    bgcolor=ft.Colors.with_opacity(0.16, color),
                    content=ft.Text(proto.upper(), size=11, weight=ft.FontWeight.W_700, color=color),
                ),
                ft.Text(host["name"], size=17, weight=ft.FontWeight.W_600, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                ft.IconButton(icon=ft.Icons.NETWORK_PING, tooltip="测试连通性", on_click=lambda _, h=host: self._probe_single(h)),
                ft.IconButton(icon=ft.Icons.EDIT_OUTLINED, tooltip="编辑主机", on_click=lambda _, h=host: self._open_host_dialog(h)),
                ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, tooltip="删除主机", on_click=lambda _, h=host: self._delete_host(h)),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        primary_label = {
            "ssh": "进入终端",
            "ftp": "进入 FTP 文件管理",
            "vnc": "进入远程桌面",
            "rdp": "进入 RDP 会话",
            "ipmi": "进入 BMC 控制台",
            "serial": "打开串口终端",
        }.get(proto, "进入会话")

        primary_icon = (
            ft.Icons.TERMINAL
            if proto == "ssh"
            else (
                ft.Icons.DEVELOPER_BOARD
                if proto == "ipmi"
                else (ft.Icons.USB if proto == "serial" else ft.Icons.LOGIN)
            )
        )
        action_btns: list[ft.Control] = [
            ft.FilledButton(
                primary_label,
                icon=primary_icon,
                on_click=lambda _, h=host: self.open_host_in_tab(h, reuse_existing=True),
            ),
            ft.OutlinedButton(
                "新开并行标签",
                icon=ft.Icons.ADD_TO_QUEUE,
                on_click=lambda _, h=host: self.open_host_in_tab(h, reuse_existing=False),
            ),
        ]
        if proto != "serial":
            action_btns.append(
                ft.OutlinedButton(
                    "打开 Web / KVM" if proto == "ipmi" else "系统外部打开",
                    icon=ft.Icons.OPEN_IN_BROWSER if proto == "ipmi" else ft.Icons.LAUNCH,
                    tooltip="在浏览器打开 BMC Web / HTML5 KVM 控制台" if proto == "ipmi" else "调用系统 iTerm2 / Terminal / Windows App / mstsc / 屏幕共享",
                    on_click=lambda _, h=host: self._launch_external_client(h),
                )
            )
        if proto == "ssh":
            cmd_preview = self.service.format_ssh_command(host)
            copy_id = self.service.build_ssh_copy_id_command(host)
            action_btns.extend([
                ft.OutlinedButton("复制命令", icon=ft.Icons.COPY, on_click=lambda _, c=cmd_preview: self._copy_text(c)),
                ft.OutlinedButton("复制公钥命令", icon=ft.Icons.VPN_KEY, on_click=lambda _, c=copy_id: self._copy_text(c)),
            ])
        elif proto == "rdp":
            action_btns.append(
                ft.OutlinedButton("导出 .rdp", icon=ft.Icons.SAVE_ALT, on_click=lambda _, h=host: self._on_export_rdp(h))
            )
        elif proto == "ipmi":
            ipmi_cmd = build_ipmitool_command(host)
            action_btns.append(
                ft.OutlinedButton("复制 ipmitool 命令", icon=ft.Icons.COPY, on_click=lambda _, c=ipmi_cmd: self._copy_text(c))
            )

        info_rows: list[ft.Control] = [
            kv_row("连接端点", endpoint, label_width=105, on_copy=lambda _, v=endpoint: self._copy_text(v)),
            kv_row("所属分组", host.get("group") or "默认", label_width=105),
            kv_row("认证方式", "密码已加密存储" if host.get("password") else (f"私钥 ({host['key_path']})" if host.get("key_path") else "系统默认密钥 / 免密"), label_width=105),
        ]
        if proto == "ipmi":
            iopts = host.get("ipmi_options") or {}
            tr_label = {
                "auto": "自动（优先 IPMI 2.0 UDP，回退 Redfish HTTPS）",
                "ipmi2": "IPMI 2.0 (RMCP+ UDP)",
                "redfish": "Redfish (HTTPS REST)",
            }.get(str(iopts.get("transport") or "auto"), "自动")
            web_u = build_bmc_web_url(host)
            info_rows.extend([
                kv_row("传输引擎", tr_label, label_width=105),
                kv_row("加密套件 / 权限", f"Suite {iopts.get('cipher_suite', 'auto')} · {str(iopts.get('privilege', 'admin')).upper()}", label_width=105),
                kv_row("BMC Web / KVM", web_u, label_width=105, on_copy=lambda _, v=web_u: self._copy_text(v)),
            ])
        elif proto == "serial":
            sopts = host.get("serial_options") or {}
            info_rows.extend([
                kv_row("波特率 / 帧格式", f"{sopts.get('baudrate', 115200)} bps · {sopts.get('bytesize', 8)}{sopts.get('parity', 'N')}{sopts.get('stopbits', 1)}", label_width=105),
                kv_row("流控 / 行尾符", f"{FLOW_LABELS.get(str(sopts.get('flow_control', 'none')), '无流控')} · {LINE_ENDINGS.get(str(sopts.get('line_ending', 'crlf')), (b'', 'CRLF'))[1]}", label_width=105),
                kv_row("字符编码", str(sopts.get("encoding") or "utf-8").upper(), label_width=105),
            ])
        if host.get("proxy_jump"):
            info_rows.append(kv_row("SSH 跳板机", host["proxy_jump"], label_width=105))
        if host.get("vnc_via_ssh_id"):
            jh = self.service.get_host(host["vnc_via_ssh_id"])
            info_rows.append(kv_row("SSH 加密隧道", jh["name"] if jh else host["vnc_via_ssh_id"], label_width=105))
        if host.get("last_connected_at"):
            info_rows.append(kv_row("最近连接", host["last_connected_at"], label_width=105))
        if host.get("notes"):
            info_rows.append(kv_row("备注说明", host["notes"], label_width=105))

        return ft.Column(
            [
                top_bar,
                ft.Row(action_btns, spacing=8, run_spacing=6, wrap=True),
                ft.Divider(height=6),
                *info_rows,
            ],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
