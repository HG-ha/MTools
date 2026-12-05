# -*- coding: utf-8 -*-
"""软件内多标签远程工作台视图（SSH 持久 PTY 终端 + 远程文件浏览传输 / VNC 实时桌面操控 / RDP 握手预检与跳板托管）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from services.ssh_pty_service import SshRemoteFileService, flet_key_event_to_pty_bytes
from services.vnc_rfb_service import X11_KEYSYMS, flet_key_event_to_vnc_keysyms
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.lifecycle import is_control_mounted


_PROTO_COLORS = {
    "ssh": ft.Colors.BLUE,
    "rdp": ft.Colors.INDIGO,
    "vnc": ft.Colors.PURPLE,
}


def _human_size(n: int) -> str:
    val = float(max(0, n))
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{int(val)} B" if u == "B" else f"{val:.1f} {u}"
        val /= 1024.0
    return f"{val:.1f} GB"


class RemoteManagerView(ft.Container):
    """集加密主机资产树、多标签内嵌 SSH PTY + 文件管理、纯 Python VNC 实时远程桌面与 RDP 预检托管于一体的远程工作台。"""

    OVERVIEW_TAB = "__overview__"

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(expand=True, padding=ft.Padding.all(PADDING_MEDIUM))
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.service = RemoteManagerService(self.config_service)
        self.hub = RemoteSessionHub.instance()

        self._disposed = False
        self._top_mode = "workspace"  # "workspace" | "tunnels"
        self._sidebar_visible = True
        self._immersive_mode = False
        self._os_fullscreen = False
        self._local_input_focused = False
        self._selected_host_id: Optional[str] = None
        self._probe_results: dict[str, dict[str, Any]] = {}
        self._terminal_pref = "auto"
        self._hist_cursor: int = 0

        # 当前活跃标签页动态局部刷新控件引用（切换标签或销毁时立即释放，避免重绘整棵树）
        self._mounted_stage_tab_id: Optional[str] = None
        self._ssh_screen_txt: Optional[ft.Text] = None
        self._ssh_status_pill: Optional[ft.Container] = None
        self._vnc_image: Optional[ft.Image] = None
        self._vnc_status_pill: Optional[ft.Container] = None
        self._vnc_canvas_w: float = 820.0
        self._vnc_canvas_h: float = 500.0

        self._build_ui()
        if type(self._page).__name__ != "MagicMock":
            self.hub.attach_view_notifier(self._on_hub_session_activity)

    # ── 安全更新与通知辅助 ──

    def _is_mock_page(self) -> bool:
        return self._page is None or type(self._page).__name__ == "MagicMock"

    def _safe_update(self) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        if self._disposed:
            return
        if self._is_mock_page():
            fn()
            return

        async def _task() -> None:
            if self._disposed:
                return
            try:
                fn()
                self._safe_update()
            except Exception:
                pass

        try:
            self._page.run_task(_task)
        except Exception:
            pass

    def _snack(self, msg: str, *, error: bool = False) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(msg),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2300,
                )
            )
        except Exception:
            pass

    def _copy_text(self, text: str, tip: str = "已复制到剪贴板") -> None:
        if not text or self._is_mock_page():
            return

        async def _do() -> None:
            await ft.Clipboard().set(text)
            self._snack(tip)

        self._page.run_task(_do)

    def _bind_local_focus(self, tf: ft.TextField) -> ft.TextField:
        """标记本地输入框焦点状态：当用户在搜索框或命令框打字时自动暂停底层按键直通，失焦后立即恢复。"""
        orig_focus = tf.on_focus
        orig_blur = tf.on_blur

        def _on_f(e) -> None:
            self._local_input_focused = True
            if callable(orig_focus):
                orig_focus(e)

        def _on_b(e) -> None:
            self._local_input_focused = False
            if callable(orig_blur):
                orig_blur(e)

        tf.on_focus = _on_f
        tf.on_blur = _on_b
        return tf

    # ── 顶层 UI 构建 ──

    def _build_ui(self) -> None:
        self.top_tabs, self._set_top_mode_ui = segmented_tabs(
            [
                ("workspace", "多标签工作台", ft.Icons.TAB),
                ("tunnels", "SSH 隧道", ft.Icons.SWAP_HORIZ),
            ],
            "workspace",
            self._switch_top_mode,
        )

        self.header_row = tool_header(
            "远程连接",
            "",
            self._on_back_click,
            actions=[
                self.top_tabs,
                ft.IconButton(
                    icon=ft.Icons.VIEW_SIDEBAR_OUTLINED,
                    icon_size=17,
                    width=30,
                    height=30,
                    padding=0,
                    tooltip="折叠/展开左侧主机资产栏",
                    on_click=self._toggle_sidebar,
                ),
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_VERT,
                    icon_size=17,
                    tooltip="导入与批量探活",
                    items=[
                        ft.PopupMenuItem(content="导入 ~/.ssh/config", icon=ft.Icons.TERMINAL, on_click=self._on_import_ssh_config),
                        ft.PopupMenuItem(content="导入 .rdp 文件", icon=ft.Icons.DESKTOP_WINDOWS, on_click=self._on_import_rdp),
                        ft.PopupMenuItem(content="并发探活全部主机", icon=ft.Icons.NETWORK_CHECK, on_click=self._on_probe_all),
                    ],
                ),
                ft.FilledButton("新建主机", icon=ft.Icons.ADD, on_click=lambda _: self._open_host_dialog(None)),
            ],
        )

        # ── 左栏：主机资产列表 ──
        self.proto_filter = workspace_dropdown(
            value="all",
            width=80,
            content_padding=ft.Padding.symmetric(horizontal=8, vertical=6),
            options=[
                ft.dropdown.Option("all", "全部"),
                ft.dropdown.Option("ssh", "SSH"),
                ft.dropdown.Option("vnc", "VNC"),
                ft.dropdown.Option("rdp", "RDP"),
            ],
            on_select=lambda _: self._refresh_hosts(),
        )
        self.search_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="搜索主机 / IP",
                expand=True,
                dense=True,
                on_change=lambda _: self._refresh_hosts(),
            )
        )
        self.host_list_col = ft.Column(spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)

        self.sidebar_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row([self.proto_filter, self.search_tf], spacing=5, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    self.host_list_col,
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=7,
        )

        # ── 右栏：多标签页切换栏 + 活跃会话舞台 ──
        self.tab_strip_row = ft.Row(spacing=4, scroll=ft.ScrollMode.AUTO)
        self.close_all_tabs_btn = ft.IconButton(
            icon=ft.Icons.CLEAR_ALL,
            icon_size=15,
            width=26,
            height=26,
            padding=0,
            tooltip="关闭全部连接标签页并释放内存",
            visible=False,
            on_click=self._on_close_all_tabs,
        )
        self.tab_header_bar = ft.Row(
            [
                ft.Container(content=self.tab_strip_row, expand=True),
                self.close_all_tabs_btn,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.tab_divider = ft.Divider(height=1)

        self.stage_host = ft.Container(expand=True)
        self.right_workspace = workspace_panel(
            ft.Column(
                [
                    self.tab_header_bar,
                    self.tab_divider,
                    self.stage_host,
                ],
                spacing=4,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=7,
        )

        self.workspace_split = ResizableSplitRow(
            left=self.sidebar_panel,
            right=self.right_workspace,
            page=self._page,
            initial_ratio=0.25,
            min_left_px=195,
            min_right_px=340,
            expand=True,
        )

        # ── 独立隧道视图 (-L / -R / -D) ──
        self.tunnel_list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        tunnel_bar = ft.Row(
            controls=[
                ft.Text("SSH 端口转发隧道（-L 本地 / -R 远程 / -D SOCKS5）", size=13, weight=ft.FontWeight.W_600, expand=True),
                ft.OutlinedButton("刷新", icon=ft.Icons.REFRESH, on_click=lambda _: self._refresh_tunnels()),
                ft.FilledButton("新建隧道", icon=ft.Icons.ADD_LINK, on_click=lambda _: self._open_tunnel_dialog(None)),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.tunnels_body = workspace_panel(
            ft.Column([tunnel_bar, ft.Divider(height=1), self.tunnel_list_col], spacing=8, expand=True),
            expand=True,
            visible=False,
        )

        self.root_col = ft.Column(
            controls=[self.header_row, self.workspace_split, self.tunnels_body],
            spacing=6,
            expand=True,
        )
        self.content = self.root_col

        # 初始化选中默认标签
        if self.hub.active_tab_id is None:
            self.hub.active_tab_id = self.OVERVIEW_TAB

        self._refresh_hosts(update=False)
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._refresh_tunnels(update=False)

    # ── 顶栏模式、侧栏折叠、全屏模式与实时快捷键引擎 ──

    def _switch_top_mode(self, mode: str) -> None:
        if self._immersive_mode:
            self.set_fullscreen(False, update=False)
        self._top_mode = mode
        is_ws = (mode == "workspace")
        self.workspace_split.visible = is_ws
        self.tunnels_body.visible = not is_ws
        if not is_ws:
            self._refresh_tunnels(update=False)
        self._safe_update()

    def _toggle_sidebar(self, _=None) -> None:
        self._sidebar_visible = not self._sidebar_visible
        self.sidebar_panel.visible = self._sidebar_visible
        self._safe_update()

    def _apply_main_view_fullscreen(self, enabled: bool, *, os_fullscreen: bool = False, update: bool = False) -> None:
        mv = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        if mv is not None and hasattr(mv, "set_immersive_fullscreen"):
            mv.set_immersive_fullscreen(enabled, os_fullscreen=os_fullscreen, update=update)
            return
        try:
            win = getattr(self._page, "window", None)
            if win is not None:
                win.full_screen = bool(enabled and os_fullscreen)
        except Exception:
            pass

    def set_fullscreen(self, enabled: bool, *, os_fullscreen: bool = False, update: bool = True) -> None:
        """进入或退出远程会话全屏模式。

        - enabled=True, os_fullscreen=False: 应用内沉浸全屏（收起导航栏、顶栏、主机树与标签栏，保留 28px 极窄控制条）
        - enabled=True, os_fullscreen=True:  系统级窗口真全屏 + 应用内沉浸全屏（占满整块显示器）
        """
        self._immersive_mode = bool(enabled)
        self._os_fullscreen = bool(enabled and os_fullscreen)
        self.padding = ft.Padding.all(4 if enabled else PADDING_MEDIUM)
        self.header_row.visible = not enabled
        self.sidebar_panel.visible = False if enabled else self._sidebar_visible
        self.tab_header_bar.visible = not enabled
        self.tab_divider.visible = not enabled
        self.right_workspace.padding = 5 if enabled else 7

        self._apply_main_view_fullscreen(enabled, os_fullscreen=os_fullscreen, update=False)
        self._render_active_stage(force_rebuild=True)
        if update:
            self._safe_update()
            if not self._is_mock_page():
                try:
                    self._page.update()
                except Exception:
                    pass

    def toggle_fullscreen(self, *, os_fullscreen: bool = True) -> None:
        if self._immersive_mode and (not os_fullscreen or self._os_fullscreen == os_fullscreen):
            self.set_fullscreen(False)
        else:
            self.set_fullscreen(True, os_fullscreen=os_fullscreen)

    def _cycle_open_tab(self, step: int) -> bool:
        tabs = self.hub.list_tabs()
        if not tabs:
            return False
        order = [t.tab_id for t in tabs] if self._immersive_mode else [self.OVERVIEW_TAB, *[t.tab_id for t in tabs]]
        cur = self.hub.active_tab_id or self.OVERVIEW_TAB
        idx = order.index(cur) if cur in order else 0
        nxt = order[(idx + step) % len(order)]
        self._switch_tab(nxt)
        return True

    def _build_fullscreen_tab_switcher(self) -> ft.Control:
        """沉浸/全屏模式下供顶栏快速切换已打开会话的下拉菜单。"""
        tabs = self.hub.list_tabs()
        cur_id = self.hub.active_tab_id
        cur_tab = self.hub.get_tab(cur_id) if cur_id else None
        cur_title = cur_tab.title[:18] if cur_tab else "切换会话"
        items: list[ft.PopupMenuItem] = []
        for t in tabs:
            mark = "● " if t.tab_id == cur_id else "  "
            items.append(
                ft.PopupMenuItem(
                    content=f"{mark}[{t.protocol.upper()}] {t.title}",
                    on_click=lambda _, tid=t.tab_id: self._switch_tab(tid),
                )
            )
        items.append(
            ft.PopupMenuItem(
                content="返回主机资产概览",
                icon=ft.Icons.DASHBOARD_OUTLINED,
                on_click=lambda _: (self.set_fullscreen(False, update=False), self._switch_tab(self.OVERVIEW_TAB)),
            )
        )
        return ft.PopupMenuButton(
            tooltip="在全屏内直接切换多标签会话 (Ctrl+Shift+[ / ])",
            items=items,
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                border_radius=6,
                bgcolor=ft.Colors.PRIMARY_CONTAINER,
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.TAB, size=13, color=ft.Colors.ON_PRIMARY_CONTAINER),
                        ft.Text(cur_title, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_PRIMARY_CONTAINER),
                        ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=15, color=ft.Colors.ON_PRIMARY_CONTAINER),
                    ],
                    spacing=3,
                    tight=True,
                ),
            ),
        )

    def _push_local_clipboard_to_vnc(self, vnc, *, also_paste: bool = False) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            txt = await ft.Clipboard().get()
            if not txt:
                self._snack("本机剪贴板为空")
                return
            vnc.send_clipboard(txt)
            if also_paste:
                vnc.send_combo([X11_KEYSYMS["Control_L"], ord("v")])
                self._snack("已同步本机剪贴板并发送远程粘贴 (Ctrl+V)")
            else:
                self._snack("已推送本机剪贴板至远程主机")

        self._page.run_task(_do)

    def _pull_vnc_clipboard_to_local(self, vnc) -> None:
        txt = getattr(vnc, "remote_clipboard", "") or ""
        if not txt:
            self._snack("远程主机尚未发送剪贴板内容")
            return
        self._copy_text(txt, "已拉取远程剪贴板到本机")

    def _paste_clipboard_to_ssh(self, sess) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            txt = await ft.Clipboard().get()
            if txt:
                sess.send(txt)

        self._page.run_task(_do)

    def handle_key_event(self, e: ft.KeyboardEvent) -> bool:
        """处理远程会话全屏快捷键、多标签切换快捷键以及 VNC/SSH 实时按键直通。"""
        if self._disposed:
            return False

        key = str(e.key or "")
        kn = key.lower()
        ctrl = bool(e.ctrl)
        alt = bool(e.alt)
        shift = bool(e.shift)
        meta = bool(e.meta)

        # 1. F11：一键切换系统级窗口真全屏 + 沉浸视图（保留纯 Esc 给远程 vim/弹窗使用）
        if kn == "f11" and not (ctrl or alt or meta):
            self.toggle_fullscreen(os_fullscreen=True)
            return True

        # 2. Ctrl+Shift+F / ⌘+Shift+F：一键切换应用内沉浸全屏
        if kn == "f" and shift and (ctrl or meta) and not alt:
            self.toggle_fullscreen(os_fullscreen=False)
            return True

        # 3. 沉浸模式下按 ⌘[ 先退出沉浸全屏，避免误关整个远程工作台
        if self._immersive_mode and meta and key == "[" and not shift and not alt:
            self.set_fullscreen(False)
            return True

        # 4. 多标签快速轮换：Ctrl/⌘ + Shift + [ 或 ] ，以及 Ctrl + PageUp/PageDown
        if shift and (ctrl or meta) and not alt and key in ("[", "{", "bracket left"):
            return self._cycle_open_tab(-1)
        if shift and (ctrl or meta) and not alt and key in ("]", "}", "bracket right"):
            return self._cycle_open_tab(1)
        if ctrl and not alt and not meta and kn in ("page up", "pageup"):
            return self._cycle_open_tab(-1)
        if ctrl and not alt and not meta and kn in ("page down", "pagedown"):
            return self._cycle_open_tab(1)

        # 非沉浸模式下放行 macOS ⌘K 全局工具搜索
        if meta and kn == "k" and not shift and not alt and not self._immersive_mode:
            return False

        if self._top_mode != "workspace":
            return False
        active_id = self.hub.active_tab_id
        tab = self.hub.get_tab(active_id) if active_id else None
        if tab is None:
            return False

        # 5. VNC 实时键盘与快捷键直通
        if tab.protocol == "vnc" and tab.vnc_session and tab.vnc_session.is_running:
            vnc = tab.vnc_session
            # Ctrl/⌘ + Shift + V：一键同步本机剪贴板并在远程执行粘贴
            if kn == "v" and shift and (ctrl or meta) and not alt:
                self._push_local_clipboard_to_vnc(vnc, also_paste=True)
                return True
            if not tab.vnc_interactive or not tab.vnc_kbd_capture or self._local_input_focused:
                return False
            keysyms = flet_key_event_to_vnc_keysyms(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if keysyms:
                if len(keysyms) == 1:
                    vnc.tap_key(keysyms[0])
                else:
                    vnc.send_combo(keysyms)
                return True
            return False

        # 6. SSH 交互终端快捷键与实时按键直通
        if tab.protocol == "ssh" and tab.ssh_session and tab.ssh_session.is_running:
            sess = tab.ssh_session
            if kn == "c" and shift and (ctrl or meta) and not alt:
                self._copy_text(sess.screen.render_text(tail_lines=220), "已复制终端屏幕内容")
                return True
            if kn == "v" and shift and (ctrl or meta) and not alt:
                self._paste_clipboard_to_ssh(sess)
                return True
            if kn == "l" and ctrl and not alt and not shift and not meta:
                sess.screen.clear_all()
                sess.send(b"\x0c")
                self._on_hub_session_activity(tab.tab_id)
                return True
            if self._local_input_focused:
                return False
            if tab.ssh_raw_kbd:
                raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
                if raw:
                    sess.send(raw)
                    return True

        return False

    # ── 左侧主机资产列表 ──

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
                                        font_family="Menlo,Consolas,monospace",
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

    # ── 多标签栏管理（切换 / 新开 / 关闭） ──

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

        # 若会话尚未连接，后台发起非阻塞建连
        if proto == "ssh" and entry.ssh_session and not entry.ssh_session.is_running:
            def _start_ssh() -> None:
                try:
                    entry.ssh_session.start()  # type: ignore[union-attr]
                except Exception as exc:
                    entry.ssh_session.screen.feed_text(f"\r\n[连接失败] {exc}\r\n")  # type: ignore[union-attr]
                self._on_hub_session_activity(entry.tab_id)

            threading.Thread(target=_start_ssh, daemon=True).start()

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

        return entry

    def _switch_tab(self, tab_id: str) -> None:
        if tab_id == self.OVERVIEW_TAB and self._immersive_mode:
            self.set_fullscreen(False, update=False)
        if self.hub.active_tab_id == tab_id:
            return
        # 切换离开 VNC 标签页时清空旧 Image Base64 引用，只保留当前可见标签图像在 Flutter 纹理缓存
        if self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self._local_input_focused = False
        self.hub.active_tab_id = tab_id
        self._render_tab_strip()
        self._render_active_stage(force_rebuild=True)
        self._safe_update()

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
            "vnc": ft.Icons.DESKTOP_MAC_OUTLINED,
            "rdp": ft.Icons.WINDOW_OUTLINED,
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

    # ── 会话增量事件响应（零整树重建，仅更新当前激活标签的画布或文本） ──

    def _on_hub_session_activity(self, tab_id: str) -> None:
        if self._disposed:
            return

        def _sync_ui() -> None:
            self._render_tab_strip()
            if tab_id != self.hub.active_tab_id:
                return
            tab = self.hub.get_tab(tab_id)
            if tab is None:
                return
            if tab.protocol == "ssh" and tab.ssh_session and self._ssh_screen_txt is not None:
                self._ssh_screen_txt.value = tab.ssh_session.screen.render_text(tail_lines=220) or "正在等待远程终端响应..."
                if self._ssh_status_pill is not None:
                    p = status_pill(tab.ssh_session.status_text, tone="success" if tab.ssh_session.is_running else "neutral")
                    self._ssh_status_pill.bgcolor = p.bgcolor
                    self._ssh_status_pill.content = p.content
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
            elif tab.protocol == "rdp":
                self._render_active_stage(force_rebuild=True)

        self._run_on_ui(_sync_ui)

    # ── 右侧舞台渲染（资产概览 / SSH 内嵌终端+文件 / VNC 实时远程桌面 / RDP 预检工作台） ──

    def _render_active_stage(self, *, force_rebuild: bool = False) -> None:
        active_id = self.hub.active_tab_id or self.OVERVIEW_TAB
        if not force_rebuild and self._mounted_stage_tab_id == active_id:
            return

        self._mounted_stage_tab_id = active_id
        self._ssh_screen_txt = None
        self._ssh_status_pill = None
        if self._vnc_image is not None:
            self._vnc_image.src = ""
        self._vnc_image = None
        self._vnc_status_pill = None

        if active_id == self.OVERVIEW_TAB:
            self.stage_host.content = self._build_overview_stage()
            return

        tab = self.hub.get_tab(active_id)
        if tab is None:
            self.hub.active_tab_id = self.OVERVIEW_TAB
            self.stage_host.content = self._build_overview_stage()
            return

        if tab.protocol == "ssh":
            self.stage_host.content = self._build_ssh_tab_stage(tab)
        elif tab.protocol == "vnc":
            self.stage_host.content = self._build_vnc_tab_stage(tab)
        else:
            self.stage_host.content = self._build_rdp_tab_stage(tab)

    # 1) 资产概览标签页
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
            "ssh": "打开内嵌交互终端",
            "vnc": "打开内嵌远程桌面",
            "rdp": "打开 RDP 会话标签页",
        }.get(proto, "打开内嵌会话")

        action_btns: list[ft.Control] = [
            ft.FilledButton(
                primary_label,
                icon=ft.Icons.OPEN_IN_BROWSER,
                on_click=lambda _, h=host: self.open_host_in_tab(h, reuse_existing=True),
            ),
            ft.OutlinedButton(
                "新开并行标签",
                icon=ft.Icons.ADD_TO_QUEUE,
                on_click=lambda _, h=host: self.open_host_in_tab(h, reuse_existing=False),
            ),
            ft.OutlinedButton(
                "系统外部打开",
                icon=ft.Icons.LAUNCH,
                tooltip="调用系统 iTerm2 / Terminal / Windows App / mstsc / 屏幕共享",
                on_click=lambda _, h=host: self._launch_external_client(h),
            ),
        ]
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

        info_rows: list[ft.Control] = [
            kv_row("连接端点", endpoint, label_width=105, on_copy=lambda _, v=endpoint: self._copy_text(v)),
            kv_row("所属分组", host.get("group") or "默认", label_width=105),
            kv_row("认证方式", "密码已加密存储" if host.get("password") else (f"私钥 ({host['key_path']})" if host.get("key_path") else "系统默认密钥 / 免密"), label_width=105),
        ]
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

    # 2) SSH 内嵌持久交互 PTY 终端 + 远程文件管理标签页
    def _build_ssh_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        sess = tab.ssh_session
        assert sess is not None

        self._ssh_status_pill = status_pill(sess.status_text, tone="success" if sess.is_running else "neutral")
        self._ssh_screen_txt = ft.Text(
            sess.screen.render_text(tail_lines=240) or "正在建立 SSH 交互终端会话...",
            size=12,
            font_family="Menlo,Consolas,monospace",
            color="#E6EDF3",
            selectable=True,
        )

        macros = [
            ("系统负载 (uptime/free)", "uptime && free -h 2>/dev/null || vm_stat | head -n 6"),
            ("磁盘空间 (df -h)", "df -h"),
            ("监听端口 (ss/netstat)", "ss -tulpn 2>/dev/null || netstat -an | head -n 20"),
            ("Docker 容器列表", "docker ps --format 'table {{.Names}}\\t{{.Status}}\\t{{.Ports}}'"),
            ("内存占用 Top 10", "ps aux --sort=-%mem 2>/dev/null | head -n 11 || ps aux -m | head -n 11"),
        ]
        macro_menu = ft.PopupMenuButton(
            tooltip="常用运维巡检宏命令",
            items=[
                ft.PopupMenuItem(content=lbl, icon=ft.Icons.BOLT, on_click=lambda _, c=cmd, s=sess: s.send_line(c))
                for lbl, cmd in macros
            ],
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                border_radius=6,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                content=ft.Row(
                    [ft.Icon(ft.Icons.BOLT, size=13), ft.Text("运维宏", size=11), ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=14)],
                    spacing=2,
                    tight=True,
                ),
            ),
        )
        key_menu = ft.PopupMenuButton(
            tooltip="发送终端控制键与剪贴板动作",
            items=[
                ft.PopupMenuItem(content="Ctrl+C (中断 SIGINT)", icon=ft.Icons.STOP_CIRCLE_OUTLINED, on_click=lambda _, s=sess: s.send_ctrl_c()),
                ft.PopupMenuItem(content="Ctrl+D (EOF / 退出)", icon=ft.Icons.LOGOUT, on_click=lambda _, s=sess: s.send_ctrl_d()),
                ft.PopupMenuItem(content="Ctrl+Z (挂起任务)", icon=ft.Icons.PAUSE_CIRCLE_OUTLINE, on_click=lambda _, s=sess: s.send(b"\x1a")),
                ft.PopupMenuItem(content="Ctrl+L (清屏)", icon=ft.Icons.CLEANING_SERVICES_OUTLINED, on_click=lambda _, s=sess: s.send(b"\x0c")),
                ft.PopupMenuItem(content="Tab (自动补全)", icon=ft.Icons.KEYBOARD_TAB, on_click=lambda _, s=sess: s.send(b"\t")),
                ft.PopupMenuItem(content="Esc (退出编辑态)", icon=ft.Icons.KEYBOARD_RETURN, on_click=lambda _, s=sess: s.send(b"\x1b")),
                ft.PopupMenuItem(content="粘贴本机剪贴板 (Ctrl+Shift+V)", icon=ft.Icons.CONTENT_PASTE, on_click=lambda _, s=sess: self._paste_clipboard_to_ssh(s)),
                ft.PopupMenuItem(content="复制屏幕输出 (Ctrl+Shift+C)", icon=ft.Icons.COPY, on_click=lambda _, s=sess: self._copy_text(s.screen.render_text(tail_lines=240), "已复制终端屏幕内容")),
            ],
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                border_radius=6,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                content=ft.Row(
                    [ft.Icon(ft.Icons.KEYBOARD, size=13), ft.Text("快捷键", size=11), ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=14)],
                    spacing=2,
                    tight=True,
                ),
            ),
        )

        def _toggle_ssh_raw(_=None) -> None:
            tab.ssh_raw_kbd = not tab.ssh_raw_kbd
            self._local_input_focused = False
            self._render_active_stage(force_rebuild=True)
            self._safe_update()

        raw_kbd_chip = ft.Container(
            padding=ft.Padding.symmetric(horizontal=7, vertical=3),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.16, ft.Colors.GREEN) if tab.ssh_raw_kbd else ft.Colors.SURFACE_CONTAINER_HIGH,
            ink=True,
            tooltip="开启后键盘按键、方向键、Tab、Esc、Ctrl+C 直接实时送入远程 PTY（可直接操作 vim / htop）",
            on_click=_toggle_ssh_raw,
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.KEYBOARD_ALT_OUTLINED, size=13, color=ft.Colors.GREEN if tab.ssh_raw_kbd else ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text("实时按键" if tab.ssh_raw_kbd else "行输入", size=11, color=ft.Colors.GREEN if tab.ssh_raw_kbd else ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=3,
                tight=True,
            ),
        )

        fs_controls: list[ft.Control] = (
            [
                self._build_fullscreen_tab_switcher(),
                ft.OutlinedButton(
                    "退出全屏",
                    icon=ft.Icons.FULLSCREEN_EXIT,
                    tooltip="退出全屏 (F11 / Ctrl+Shift+F)",
                    on_click=lambda _: self.set_fullscreen(False),
                ),
            ]
            if self._immersive_mode
            else [
                ft.IconButton(
                    icon=ft.Icons.OPEN_IN_FULL,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="应用内沉浸全屏 (Ctrl+Shift+F)",
                    on_click=lambda _: self.set_fullscreen(True, os_fullscreen=False),
                ),
                ft.IconButton(
                    icon=ft.Icons.FULLSCREEN,
                    icon_size=17,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="系统窗口真全屏 (F11)",
                    on_click=lambda _: self.set_fullscreen(True, os_fullscreen=True),
                ),
            ]
        )

        toolbar = ft.Row(
            [
                ft.Row(
                    [
                        self._ssh_status_pill,
                        raw_kbd_chip,
                        macro_menu,
                        key_menu,
                        ft.OutlinedButton(
                            "文件",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda _, tb=tab: self._toggle_ssh_file_panel(tb),
                        ),
                    ],
                    spacing=4,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.IconButton(
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="清空屏幕缓冲 (Ctrl+L)",
                    on_click=lambda _, s=sess, tid=tab.tab_id: (s.screen.clear_all(), s.send_line("clear"), self._on_hub_session_activity(tid)),
                ),
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="重新连接此终端",
                    on_click=lambda _, tb=tab: self._reconnect_ssh_tab(tb),
                ),
                *fs_controls,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        def _on_term_resize(e) -> None:
            w = float(getattr(e, "width", 0) or 0)
            h = float(getattr(e, "height", 0) or 0)
            if w > 240 and h > 120:
                cols = max(80, min(240, int((w - 18) / 7.3)))
                rows = max(20, min(90, int((h - 16) / 16.0)))
                if cols != sess.screen.cols or rows != sess.screen.rows:
                    sess.resize(cols, rows)

        term_screen_box = ft.Container(
            content=ft.Column(
                [self._ssh_screen_txt],
                scroll=ft.ScrollMode.AUTO,
                auto_scroll=True,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor="#0D1117",
            border_radius=7,
            border=ft.Border.all(1, "#30363D"),
            padding=8,
            expand=True,
            on_size_change=_on_term_resize,
        )

        cmd_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="输入交互命令按 Enter 发送（或开启上方「实时按键」直接操作 vim / 方向键 / Tab）",
                expand=True,
                dense=True,
                text_style=ft.TextStyle(font_family="Menlo,Consolas,monospace", size=12),
            )
        )

        def _submit_cmd(_=None) -> None:
            val = cmd_tf.value or ""
            cmd_tf.value = ""
            self._hist_cursor = len(sess.command_history) + 1
            sess.send_line(val)
            self._safe_update()

        def _step_hist(delta: int) -> None:
            hist = list(sess.command_history)
            if not hist:
                return
            self._hist_cursor = max(0, min(len(hist), self._hist_cursor + delta))
            cmd_tf.value = hist[self._hist_cursor] if self._hist_cursor < len(hist) else ""
            self._safe_update()

        cmd_tf.on_submit = _submit_cmd
        input_bar = ft.Row(
            [
                ft.Text("❯", size=13, weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY),
                cmd_tf,
                ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_UP, icon_size=16, width=26, height=26, padding=0, tooltip="上一条历史命令", on_click=lambda _: _step_hist(-1)),
                ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_DOWN, icon_size=16, width=26, height=26, padding=0, tooltip="下一条历史命令", on_click=lambda _: _step_hist(1)),
                ft.FilledButton("发送", icon=ft.Icons.SEND, on_click=_submit_cmd),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        term_col = ft.Column([toolbar, term_screen_box, input_bar], spacing=4, expand=True)
        if not tab.file_panel_visible:
            return term_col

        file_pane = self._build_ssh_file_browser(tab)
        return ResizableSplitRow(
            left=term_col,
            right=file_pane,
            page=self._page,
            initial_ratio=0.62,
            min_left_px=260,
            min_right_px=210,
            expand=True,
        )

    def _toggle_ssh_file_panel(self, tab: RemoteTabEntry) -> None:
        tab.file_panel_visible = not tab.file_panel_visible
        self._render_active_stage(force_rebuild=True)
        self._safe_update()
        if tab.file_panel_visible and not tab.remote_entries:
            self._load_remote_dir_async(tab, tab.remote_cwd or "~")

    def _build_ssh_file_browser(self, tab: RemoteTabEntry) -> ft.Control:
        path_tf = self._bind_local_focus(
            workspace_text_field(
                label="远程路径",
                value=tab.remote_cwd or "~",
                expand=True,
                dense=True,
                text_style=ft.TextStyle(font_family="Menlo,Consolas,monospace", size=11),
                on_submit=lambda e, tb=tab: self._load_remote_dir_async(tb, e.control.value or "~"),
            )
        )

        def _go_up(_=None) -> None:
            cur = (tab.remote_cwd or "/").rstrip("/")
            parent = str(Path(cur).parent) if cur and cur not in ("~", "/") else "/"
            self._load_remote_dir_async(tab, parent)

        entries_col = ft.Column(spacing=3, scroll=ft.ScrollMode.AUTO, expand=True)
        if not tab.remote_entries:
            entries_col.scroll = None
            entries_col.controls.append(
                empty_state_box(ft.Icons.FOLDER_OUTLINED, "点击刷新加载远程目录", "支持流式上传与下载任意大小文件", expand=True)
            )
        else:
            for ent in tab.remote_entries:
                is_d = ent["is_dir"]
                entries_col.controls.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=6, vertical=4),
                        border_radius=6,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        ink=True,
                        on_click=(
                            (lambda _, p=ent["path"], tb=tab: self._load_remote_dir_async(tb, p))
                            if is_d
                            else (lambda _, p=ent["path"], tb=tab: self._preview_remote_file(tb, p))
                        ),
                        content=ft.Row(
                            [
                                ft.Icon(
                                    ft.Icons.FOLDER if is_d else ft.Icons.INSERT_DRIVE_FILE_OUTLINED,
                                    size=15,
                                    color=ft.Colors.AMBER if is_d else ft.Colors.ON_SURFACE_VARIANT,
                                ),
                                ft.Text(ent["name"], size=11, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text("" if is_d else _human_size(ent["size"]), size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                *(
                                    []
                                    if is_d
                                    else [
                                        ft.IconButton(
                                            icon=ft.Icons.DOWNLOAD,
                                            icon_size=14,
                                            width=24,
                                            height=24,
                                            padding=0,
                                            tooltip="流式下载到本地",
                                            on_click=lambda _, e_it=ent, tb=tab: self._download_remote_file(tb, e_it),
                                        )
                                    ]
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        return workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            path_tf,
                            ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=16, tooltip="上级目录", on_click=_go_up),
                            ft.IconButton(
                                icon=ft.Icons.REFRESH,
                                icon_size=16,
                                tooltip="刷新目录",
                                on_click=lambda _, tb=tab: self._load_remote_dir_async(tb, path_tf.value or "~"),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.UPLOAD_FILE,
                                icon_size=16,
                                tooltip="上传本地文件到当前远程目录",
                                on_click=lambda _, tb=tab: self._upload_to_remote_dir(tb),
                            ),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    entries_col,
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=8,
        )

    def _load_remote_dir_async(self, tab: RemoteTabEntry, remote_dir: str) -> None:
        def _worker() -> None:
            try:
                res = SshRemoteFileService.list_dir(tab.host_item, remote_dir)
                tab.remote_cwd = res["cwd"]
                tab.remote_entries = res["entries"]
                self._run_on_ui(lambda: self._render_active_stage(force_rebuild=True))
            except Exception as exc:
                self._run_on_ui(lambda m=str(exc): self._snack(f"读取目录失败: {m}", error=True))

        threading.Thread(target=_worker, daemon=True).start()

    def _preview_remote_file(self, tab: RemoteTabEntry, remote_path: str) -> None:
        def _worker() -> None:
            try:
                txt = SshRemoteFileService.read_text_preview(tab.host_item, remote_path, max_bytes=32768)

                def _show() -> None:
                    dlg = ft.AlertDialog(
                        title=ft.Text(Path(remote_path).name, size=15),
                        content=ft.Container(
                            width=620,
                            height=420,
                            content=workspace_text_field(
                                value=txt,
                                multiline=True,
                                read_only=True,
                                expand=True,
                                text_style=ft.TextStyle(font_family="Menlo,Consolas,monospace", size=12),
                            ),
                        ),
                        actions=[
                            ft.TextButton("复制内容", on_click=lambda _: self._copy_text(txt)),
                            ft.TextButton("关闭", on_click=lambda _: self._page.pop_dialog()),
                        ],
                    )
                    self._page.show_dialog(dlg)

                self._run_on_ui(_show)
            except Exception as exc:
                self._run_on_ui(lambda m=str(exc): self._snack(f"预览失败: {m}", error=True))

        threading.Thread(target=_worker, daemon=True).start()

    def _download_remote_file(self, tab: RemoteTabEntry, ent: dict[str, Any]) -> None:
        if self._is_mock_page():
            return

        async def _pick_and_dl() -> None:
            dst_str = await save_file(self._page, dialog_title="保存远程文件", file_name=ent["name"])
            if not dst_str:
                return
            self._snack(f"正在流式下载 {ent['name']}...")
            try:
                nbytes = await asyncio.to_thread(
                    SshRemoteFileService.download_file, tab.host_item, ent["path"], Path(dst_str)
                )
                self._snack(f"下载完成 ({_human_size(nbytes)})")
                reveal_in_file_manager(Path(dst_str))
            except Exception as exc:
                self._snack(f"下载失败: {exc}", error=True)

        self._page.run_task(_pick_and_dl)

    def _upload_to_remote_dir(self, tab: RemoteTabEntry) -> None:
        if self._is_mock_page():
            return

        async def _pick_and_ul() -> None:
            picked = await pick_files(self._page, dialog_title="选择要上传的本地文件")
            if not picked:
                return
            local_p = Path(picked[0].path)
            remote_dst = f"{(tab.remote_cwd or '~').rstrip('/')}/{local_p.name}"
            self._snack(f"正在流式上传 {local_p.name}...")
            try:
                nbytes = await asyncio.to_thread(
                    SshRemoteFileService.upload_file, tab.host_item, local_p, remote_dst
                )
                self._snack(f"上传成功 ({_human_size(nbytes)})")
                self._load_remote_dir_async(tab, tab.remote_cwd or "~")
            except Exception as exc:
                self._snack(f"上传失败: {exc}", error=True)

        self._page.run_task(_pick_and_ul)

    def _reconnect_ssh_tab(self, tab: RemoteTabEntry) -> None:
        if tab.ssh_session:
            tab.ssh_session.close()
        from services.ssh_pty_service import SshPtySession
        tab.ssh_session = SshPtySession(tab.host_item, session_id=tab.tab_id)
        self.hub.attach_view_notifier(self._on_hub_session_activity)
        self._render_active_stage(force_rebuild=True)
        self._safe_update()
        threading.Thread(target=tab.ssh_session.start, daemon=True).start()

    # 3) VNC 内嵌实时远程桌面画布 + 键鼠控制标签页
    def _build_vnc_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        vnc = tab.vnc_session
        assert vnc is not None

        self._vnc_status_pill = status_pill(vnc.status_text, tone="success" if vnc.is_running else "info")
        init_uri = vnc.get_jpeg_data_uri(
            quality=82 if self._immersive_mode else 76,
            max_width=1920 if self._immersive_mode else 1360,
        )
        # 首帧未到达前保持 _vnc_image = None，首帧到达时自动挂载画布并进入零重建增量推流
        self._vnc_image = (
            ft.Image(
                src=init_uri,
                fit=ft.BoxFit.CONTAIN,
                gapless_playback=True,
                expand=True,
            )
            if init_uri
            else None
        )

        def _toggle_vnc_kbd(_=None) -> None:
            tab.vnc_kbd_capture = not tab.vnc_kbd_capture
            if tab.vnc_kbd_capture:
                self._local_input_focused = False
            self._render_active_stage(force_rebuild=True)
            self._safe_update()

        kbd_chip = ft.Container(
            padding=ft.Padding.symmetric(horizontal=7, vertical=3),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.16, ft.Colors.GREEN) if (tab.vnc_interactive and tab.vnc_kbd_capture) else ft.Colors.SURFACE_CONTAINER_HIGH,
            ink=True,
            tooltip="键盘快捷键直通开关：开启后 Ctrl+C/V/A/Z/S、Alt+Tab、F1~F12、方向键、Esc 等实时直发远程桌面",
            on_click=_toggle_vnc_kbd,
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.KEYBOARD if (tab.vnc_interactive and tab.vnc_kbd_capture) else ft.Icons.KEYBOARD_HIDE_OUTLINED,
                        size=13,
                        color=ft.Colors.GREEN if (tab.vnc_interactive and tab.vnc_kbd_capture) else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(
                        "键鼠直通" if (tab.vnc_interactive and tab.vnc_kbd_capture) else "仅浏览",
                        size=11,
                        color=ft.Colors.GREEN if (tab.vnc_interactive and tab.vnc_kbd_capture) else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=3,
                tight=True,
            ),
        )

        key_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="文本输入 ↵",
                width=112,
                dense=True,
                on_submit=lambda e, v=vnc: (
                    v.send_text(e.control.value or ""),
                    setattr(e.control, "value", ""),
                    self._safe_update(),
                ),
            )
        )

        combo_menu = ft.PopupMenuButton(
            tooltip="发送系统级组合快捷键与剪贴板同步",
            items=[
                ft.PopupMenuItem(
                    content="Ctrl + Alt + Del (解锁/安全菜单)",
                    icon=ft.Icons.SECURITY,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Delete"]]),
                ),
                ft.PopupMenuItem(
                    content="Alt + Tab (切换远程窗口)",
                    icon=ft.Icons.SWAP_HORIZ,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Tab"]]),
                ),
                ft.PopupMenuItem(
                    content="Win / Super 键 (远程开始菜单)",
                    icon=ft.Icons.WINDOW,
                    on_click=lambda _, v=vnc: v.tap_key(X11_KEYSYMS["Super_L"]),
                ),
                ft.PopupMenuItem(
                    content="Ctrl + Shift + Esc (任务管理器)",
                    icon=ft.Icons.MONITOR_HEART_OUTLINED,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], X11_KEYSYMS["Shift_L"], X11_KEYSYMS["Escape"]]),
                ),
                ft.PopupMenuItem(
                    content="Alt + F4 (关闭远程当前窗口)",
                    icon=ft.Icons.CLOSE,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Alt_L"], X11_KEYSYMS["F4"]]),
                ),
                ft.PopupMenuItem(
                    content="远程复制 Ctrl + C",
                    icon=ft.Icons.COPY,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], ord("c")]),
                ),
                ft.PopupMenuItem(
                    content="同步本机剪贴板并粘贴 (Ctrl+Shift+V)",
                    icon=ft.Icons.CONTENT_PASTE_GO,
                    on_click=lambda _, v=vnc: self._push_local_clipboard_to_vnc(v, also_paste=True),
                ),
                ft.PopupMenuItem(
                    content="拉取远程剪贴板到本机",
                    icon=ft.Icons.DOWNLOAD_DONE,
                    on_click=lambda _, v=vnc: self._pull_vnc_clipboard_to_local(v),
                ),
            ],
            content=ft.Container(
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                border_radius=6,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                content=ft.Row(
                    [ft.Icon(ft.Icons.TERMINAL, size=13), ft.Text("组合键", size=11), ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=14)],
                    spacing=2,
                    tight=True,
                ),
            ),
        )

        fs_controls: list[ft.Control] = (
            [
                self._build_fullscreen_tab_switcher(),
                ft.OutlinedButton(
                    "退出全屏",
                    icon=ft.Icons.FULLSCREEN_EXIT,
                    tooltip="退出全屏 (F11 / Ctrl+Shift+F)",
                    on_click=lambda _: self.set_fullscreen(False),
                ),
            ]
            if self._immersive_mode
            else [
                ft.IconButton(
                    icon=ft.Icons.OPEN_IN_FULL,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="应用内沉浸全屏 (Ctrl+Shift+F)",
                    on_click=lambda _: self.set_fullscreen(True, os_fullscreen=False),
                ),
                ft.IconButton(
                    icon=ft.Icons.FULLSCREEN,
                    icon_size=17,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="系统窗口真全屏 (F11)",
                    on_click=lambda _: self.set_fullscreen(True, os_fullscreen=True),
                ),
            ]
        )

        ctrl_bar = ft.Row(
            [
                ft.Row(
                    [
                        self._vnc_status_pill,
                        kbd_chip,
                        key_tf,
                        combo_menu,
                    ],
                    spacing=4,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.IconButton(icon=ft.Icons.CAMERA_ALT_OUTLINED, icon_size=15, width=28, height=28, padding=0, tooltip="保存高清远程桌面截图", on_click=lambda _, v=vnc: self._save_vnc_shot(v)),
                ft.IconButton(icon=ft.Icons.REFRESH, icon_size=15, width=28, height=28, padding=0, tooltip="请求全帧刷新 / 重连", on_click=lambda _, tb=tab: self._refresh_or_reconnect_vnc(tb)),
                ft.IconButton(icon=ft.Icons.LAUNCH, icon_size=15, width=28, height=28, padding=0, tooltip="用系统原生屏幕共享打开", on_click=lambda _, h=tab.host_item: self._launch_external_client(h)),
                *fs_controls,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        last_ptr = [max(0, vnc.width // 2), max(0, vnc.height // 2)]

        def _map_coords(local_x: float, local_y: float) -> tuple[int, int]:
            if vnc.width <= 0 or vnc.height <= 0:
                return 0, 0
            cw = max(100.0, self._vnc_canvas_w)
            ch = max(100.0, self._vnc_canvas_h)
            scale = min(cw / float(vnc.width), ch / float(vnc.height))
            disp_w = vnc.width * scale
            disp_h = vnc.height * scale
            off_x = (cw - disp_w) * 0.5
            off_y = (ch - disp_h) * 0.5
            rx = int((local_x - off_x) / max(1e-6, scale))
            ry = int((local_y - off_y) / max(1e-6, scale))
            return max(0, min(vnc.width - 1, rx)), max(0, min(vnc.height - 1, ry))

        def _on_tap_down(e: ft.TapEvent) -> None:
            self._local_input_focused = False
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            last_ptr[0], last_ptr[1] = x, y
            vnc.click_at(x, y, button=1)

        def _on_right_tap(e: ft.TapEvent) -> None:
            self._local_input_focused = False
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            last_ptr[0], last_ptr[1] = x, y
            vnc.click_at(x, y, button=4)

        def _on_pan_start(e: ft.DragStartEvent) -> None:
            self._local_input_focused = False
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            last_ptr[0], last_ptr[1] = x, y
            vnc.send_pointer(x, y, 1)

        def _on_pan_update(e: ft.DragUpdateEvent) -> None:
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            last_ptr[0], last_ptr[1] = x, y
            vnc.send_pointer(x, y, 1)

        def _on_pan_end(_: ft.DragEndEvent) -> None:
            if not tab.vnc_interactive or not vnc.is_running:
                return
            vnc.send_pointer(last_ptr[0], last_ptr[1], 0)

        def _on_scroll(e: ft.ScrollEvent) -> None:
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            dy = getattr(e.scroll_delta, "y", 0.0) if getattr(e, "scroll_delta", None) else 0.0
            if dy != 0:
                vnc.click_at(x, y, button=16 if dy > 0 else 8)

        canvas_gesture = ft.GestureDetector(
            on_tap_down=_on_tap_down,
            on_secondary_tap_down=_on_right_tap,
            on_pan_start=_on_pan_start,
            on_pan_update=_on_pan_update,
            on_pan_end=_on_pan_end,
            on_scroll=_on_scroll,
            expand=True,
            content=ft.Container(
                bgcolor="#0B0E14",
                border_radius=7,
                border=ft.Border.all(1, "#2A313C"),
                alignment=ft.Alignment.CENTER,
                expand=True,
                on_size_change=lambda e: (
                    setattr(self, "_vnc_canvas_w", float(e.width or 820.0)),
                    setattr(self, "_vnc_canvas_h", float(e.height or 500.0)),
                ),
                content=self._vnc_image if init_uri else empty_state_box(
                    ft.Icons.DESKTOP_WINDOWS_OUTLINED,
                    "正在连接远程 VNC 桌面..." if not vnc.last_error else "VNC 连接未就绪",
                    vnc.last_error or "连接成功后将在此实时渲染远程桌面画面，支持 F11 全屏、鼠标点击拖拽滚轮与键盘快捷键直通",
                    expand=True,
                ),
            ),
        )

        return ft.Column([ctrl_bar, canvas_gesture], spacing=4, expand=True)

    def _save_vnc_shot(self, vnc) -> None:
        try:
            out = Path(self.config_service.get_output_dir()) / f"vnc_shot_{int(time.time())}.png"
            saved = vnc.save_png_screenshot(out)
            self._snack(f"远程桌面截图已保存: {saved.name}")
            reveal_in_file_manager(saved)
        except Exception as exc:
            self._snack(f"保存截图失败: {exc}", error=True)

    def _refresh_or_reconnect_vnc(self, tab: RemoteTabEntry) -> None:
        vnc = tab.vnc_session
        if vnc and vnc.is_running:
            vnc.request_update(incremental=False)
            return
        if vnc:
            vnc.close()
        from services.vnc_rfb_service import RfbVncSession
        jump = self.service.get_host(tab.host_item["vnc_via_ssh_id"]) if tab.host_item.get("vnc_via_ssh_id") else None
        tab.vnc_session = RfbVncSession(tab.host_item, session_id=tab.tab_id, ssh_jump_host=jump)
        self.hub.attach_view_notifier(self._on_hub_session_activity)
        self._render_active_stage(force_rebuild=True)
        self._safe_update()
        threading.Thread(target=tab.vnc_session.connect, daemon=True).start()

    # 4) RDP X.224 / TLS / NLA 预检与跳板会话管控标签页
    def _build_rdp_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        rdp = tab.rdp_session
        assert rdp is not None
        info = rdp.inspect_result or {}
        ok = bool(info.get("ok"))
        cert = info.get("certificate") or {}
        opts = tab.host_item.get("rdp_options") or {}

        kpis = ft.Row(
            [
                metric_card(
                    "握手状态",
                    f"{info.get('tcp_rtt_ms', '-')} ms" if ok else ("检测中..." if not info else "不可达"),
                    info.get("security_mode") or (info.get("error", "")[:26] if info else "X.224 / CredSSP 探测"),
                    accent_color=ft.Colors.GREEN if ok else (ft.Colors.ERROR if info else None),
                    min_width=165,
                ),
                metric_card(
                    "远程计算机名",
                    cert.get("remote_computer_name") or "-",
                    f"{cert.get('tls_version', 'TLS')} · 有效期至 {cert.get('not_after', '-')}" if cert else "等待 TLS 证书提取",
                    min_width=180,
                ),
                metric_card(
                    "画面与外设重定向",
                    "全屏自适应" if opts.get("fullscreen", True) else f"{opts.get('width', 1920)}×{opts.get('height', 1080)}",
                    f"剪贴板: {'开' if opts.get('clipboard', True) else '关'} · 磁盘映射: {'开' if opts.get('drives') else '关'}",
                    min_width=165,
                ),
            ],
            spacing=8,
            run_spacing=8,
            wrap=True,
        )

        def _launch_managed(_=None) -> None:
            def _w() -> None:
                try:
                    _, msg = rdp.launch_native_client(self.service)
                    self._run_on_ui(lambda m=msg: (self._snack(m), self._render_active_stage(force_rebuild=True)))
                except Exception as exc:
                    self._run_on_ui(lambda e_m=str(exc): self._snack(f"启动 RDP 失败: {e_m}", error=True))

            threading.Thread(target=_w, daemon=True).start()

        def _reprobe(_=None) -> None:
            def _w() -> None:
                rdp.probe_handshake()
                self._on_hub_session_activity(tab.tab_id)

            threading.Thread(target=_w, daemon=True).start()

        actions = ft.Row(
            [
                ft.FilledButton("拉起 / 重连 RDP 桌面", icon=ft.Icons.DESKTOP_WINDOWS, on_click=_launch_managed),
                ft.OutlinedButton("重新握手预检", icon=ft.Icons.RADAR, on_click=_reprobe),
                ft.OutlinedButton("修改分辨率与参数", icon=ft.Icons.TUNE, on_click=lambda _, h=tab.host_item: self._open_host_dialog(h)),
                ft.OutlinedButton("导出 .rdp", icon=ft.Icons.SAVE_ALT, on_click=lambda _, h=tab.host_item: self._on_export_rdp(h)),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
        )

        details: list[ft.Control] = [
            kv_row("目标端点", f"{tab.host_item['host']}:{tab.host_item.get('port', 3389)}", label_width=125),
            kv_row("登录账号", tab.host_item.get("username") or "(连接时交互输入)", label_width=125),
        ]
        if rdp.is_tunnel_alive:
            details.append(kv_row("本地加密跳板隧道", f"127.0.0.1:{rdp.local_tunnel_port} (随本标签页自动托管与销毁)", label_width=125))
        if cert.get("sha256_prefix"):
            details.append(kv_row("TLS 证书指纹", cert["sha256_prefix"], label_width=125))
        if info.get("warning"):
            details.append(kv_row("安全层协商提示", info["warning"], label_width=125))
        if rdp.last_launch_message:
            details.append(kv_row("最近会话状态", rdp.last_launch_message, label_width=125))

        return ft.Column(
            [
                kpis,
                actions,
                ft.Divider(height=6),
                *details,
            ],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

    # ── 外部原生客户端兜底拉起 ──

    def _launch_external_client(self, host: dict[str, Any]) -> None:
        proto = host.get("protocol", "ssh")

        def _worker() -> None:
            if proto == "ssh":
                ok, msg = self.service.launch_ssh_terminal(host, preferred_terminal=self._terminal_pref)
            elif proto == "rdp":
                ok, msg = self.service.launch_rdp(host)
            else:
                ok, msg = self.service.launch_vnc(host)
            self._run_on_ui(lambda: self._snack(msg, error=not ok))

        threading.Thread(target=_worker, daemon=True).start()

    # ── 探活、导入导出、CRUD 对话框与 SSH 隧道面板 ──

    def _probe_single(self, host: dict[str, Any]) -> None:
        def _worker() -> None:
            res = self.service.probe_host(host["host"], host["port"])
            self._probe_results[host["id"]] = res
            msg = f"{host['name']} 在线 ({res['latency_ms']} ms)" if res["reachable"] else f"{host['name']} 不可达: {res['error']}"
            self._run_on_ui(lambda: (self._snack(msg, error=not res["reachable"]), self._refresh_hosts(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_probe_all(self, _=None) -> None:
        hosts = self.service.list_hosts(
            protocol=self.proto_filter.value or "all",
            query=self.search_tf.value or "",
        )
        if not hosts:
            self._snack("当前列表没有主机")
            return
        self._snack(f"正在并发探活 {len(hosts)} 台主机…")

        def _worker() -> None:
            results = self.service.probe_hosts(hosts)
            self._probe_results.update(results)
            online = sum(1 for r in results.values() if r.get("reachable"))
            self._run_on_ui(lambda: (self._snack(f"探活完成：{online}/{len(results)} 台在线"), self._refresh_hosts(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_import_ssh_config(self, _=None) -> None:
        res = self.service.import_ssh_config()
        if res.get("error"):
            self._snack(res["error"], error=True)
            return
        self._refresh_hosts(update=True)
        self._snack(f"已从 ~/.ssh/config 导入 {res['imported']} 台（跳过重复 {res['skipped']} 台）")

    def _on_import_rdp(self, _=None) -> None:
        if self._is_mock_page():
            return

        async def _pick() -> None:
            files = await pick_files(self._page, dialog_title="选择 .rdp 配置文件", allowed_extensions=["rdp"])
            if not files:
                return
            p = Path(files[0].path)
            item = self.service.parse_rdp_content(p.read_text(encoding="utf-8", errors="replace"), name_fallback=p.stem)
            if not item.get("host"):
                self._snack("未在 .rdp 文件中解析到主机地址", error=True)
                return
            saved = self.service.save_host(item)
            self._selected_host_id = saved["id"]
            self._refresh_hosts(update=True)
            self._snack(f"已导入 RDP 主机：{saved['name']}")

        self._page.run_task(_pick)

    def _on_export_rdp(self, host: dict[str, Any]) -> None:
        if self._is_mock_page():
            return

        async def _save() -> None:
            path_str = await save_file(
                self._page,
                dialog_title="导出 .rdp 配置文件",
                file_name=f"{host['name']}.rdp",
                allowed_extensions=["rdp"],
            )
            if not path_str:
                return
            out = self.service.export_rdp_file(host, Path(path_str))
            self._snack(f"已导出：{out}")

        self._page.run_task(_save)

    def _delete_host(self, host: dict[str, Any]) -> None:
        self.service.delete_host(host["id"])
        if self._selected_host_id == host["id"]:
            self._selected_host_id = None
        self._refresh_hosts(update=True)
        self._snack(f"已删除主机：{host['name']}")

    def _open_host_dialog(self, existing: Optional[dict[str, Any]]) -> None:
        is_edit = existing is not None
        h = existing or {}
        proto_val = h.get("protocol", "ssh")
        opts = h.get("rdp_options") or {}

        proto_dd = workspace_dropdown(
            label="协议",
            value=proto_val,
            width=120,
            options=[
                ft.dropdown.Option("ssh", "SSH"),
                ft.dropdown.Option("vnc", "VNC"),
                ft.dropdown.Option("rdp", "RDP"),
            ],
        )
        name_tf = workspace_text_field(label="显示名称", value=h.get("name", ""), expand=True)
        group_tf = workspace_text_field(label="分组", value=h.get("group", "默认"), width=125)
        host_tf = workspace_text_field(label="主机地址 / IP", value=h.get("host", ""), expand=True)
        port_tf = workspace_text_field(label="端口", value=str(h.get("port", DEFAULT_PORTS.get(proto_val, 22))), width=95)
        user_tf = workspace_text_field(label="用户名", value=h.get("username", ""), expand=True)
        pwd_tf = workspace_text_field(
            label="密码（本地加密保存，支持 SSH/VNC 内嵌直连）",
            value=h.get("password", ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )

        key_tf = workspace_text_field(label="私钥路径（如 ~/.ssh/id_ed25519）", value=h.get("key_path", ""))
        jump_tf = workspace_text_field(label="ProxyJump 跳板机（可选）", value=h.get("proxy_jump", ""))
        extra_tf = workspace_text_field(label="附加 SSH 参数（可选，如 -A）", value=h.get("extra_args", ""))
        ssh_box = ft.Column([key_tf, jump_tf, extra_tf], spacing=8, visible=(proto_val == "ssh"))

        ssh_hosts = self.service.list_hosts(protocol="ssh")
        via_ssh_dd = workspace_dropdown(
            label="经由 SSH 跳板机加密转发（可选，适用于内网 VNC / RDP）",
            value=h.get("vnc_via_ssh_id", ""),
            width=460,
            options=[ft.dropdown.Option("", "直连（不使用隧道）")]
            + [ft.dropdown.Option(sh["id"], f"{sh['name']} ({sh['host']})") for sh in ssh_hosts],
            visible=(proto_val in ("vnc", "rdp")),
        )

        rdp_domain_tf = workspace_text_field(label="域 Domain（可选）", value=opts.get("domain", ""), expand=True)
        rdp_gw_tf = workspace_text_field(label="RD 网关（可选）", value=opts.get("gateway", ""), expand=True)
        rdp_w_tf = workspace_text_field(label="宽度", value=str(opts.get("width", 1920)), width=110)
        rdp_h_tf = workspace_text_field(label="高度", value=str(opts.get("height", 1080)), width=110)
        rdp_full_cb = ft.Checkbox(label="全屏启动", value=bool(opts.get("fullscreen", True)))
        rdp_clip_cb = ft.Checkbox(label="共享剪贴板", value=bool(opts.get("clipboard", True)))
        rdp_drv_cb = ft.Checkbox(label="映射本地盘符", value=bool(opts.get("drives", False)))
        rdp_box = ft.Column(
            [
                ft.Row([rdp_domain_tf, rdp_gw_tf], spacing=8),
                ft.Row([rdp_w_tf, rdp_h_tf, rdp_full_cb], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([rdp_clip_cb, rdp_drv_cb], spacing=12),
            ],
            spacing=8,
            visible=(proto_val == "rdp"),
        )
        notes_tf = workspace_text_field(label="备注说明", value=h.get("notes", ""))

        def _on_proto_change(_) -> None:
            p = proto_dd.value or "ssh"
            if port_tf.value in ("22", "3389", "5900", ""):
                port_tf.value = str(DEFAULT_PORTS.get(p, 22))
            ssh_box.visible = (p == "ssh")
            via_ssh_dd.visible = (p in ("vnc", "rdp"))
            rdp_box.visible = (p == "rdp")
            if not self._is_mock_page():
                self._page.update()

        proto_dd.on_select = _on_proto_change

        def _save(_) -> None:
            try:
                saved = self.service.save_host(
                    {
                        "id": h.get("id", ""),
                        "protocol": proto_dd.value or "ssh",
                        "name": name_tf.value or "",
                        "group": group_tf.value or "默认",
                        "host": host_tf.value or "",
                        "port": int(port_tf.value or DEFAULT_PORTS.get(proto_dd.value or "ssh", 22)),
                        "username": user_tf.value or "",
                        "password": pwd_tf.value or "",
                        "key_path": key_tf.value or "",
                        "proxy_jump": jump_tf.value or "",
                        "extra_args": extra_tf.value or "",
                        "vnc_via_ssh_id": via_ssh_dd.value or "",
                        "rdp_options": {
                            "domain": rdp_domain_tf.value or "",
                            "gateway": rdp_gw_tf.value or "",
                            "width": int(rdp_w_tf.value or 1920),
                            "height": int(rdp_h_tf.value or 1080),
                            "fullscreen": bool(rdp_full_cb.value),
                            "clipboard": bool(rdp_clip_cb.value),
                            "drives": bool(rdp_drv_cb.value),
                            "smart_sizing": True,
                        },
                        "notes": notes_tf.value or "",
                    }
                )
                self._selected_host_id = saved["id"]
                self._page.pop_dialog()
                self._refresh_hosts(update=True)
                self._snack(f"已保存主机：{saved['name']}")
            except Exception as ex:
                self._snack(f"保存失败：{ex}", error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("编辑远程主机" if is_edit else "新建远程主机"),
            content=ft.Container(
                width=510,
                content=ft.Column(
                    controls=[
                        ft.Row([proto_dd, name_tf, group_tf], spacing=8),
                        ft.Row([host_tf, port_tf], spacing=8),
                        ft.Row([user_tf, pwd_tf], spacing=8),
                        ssh_box,
                        via_ssh_dd,
                        rdp_box,
                        notes_tf,
                    ],
                    spacing=10,
                    tight=True,
                    scroll=ft.ScrollMode.AUTO,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    def _refresh_tunnels(self, update: bool = True) -> None:
        tunnels = self.service.list_tunnels_with_status()
        self.tunnel_list_col.controls.clear()
        if not tunnels:
            self.tunnel_list_col.scroll = None
            self.tunnel_list_col.controls.append(
                empty_state_box(
                    ft.Icons.SWAP_HORIZ,
                    "暂无 SSH 独立端口转发配置",
                    "点击右上角「新建隧道」可创建本地转发 (-L)、远程转发 (-R) 或 SOCKS5 代理 (-D)",
                    expand=True,
                )
            )
        else:
            self.tunnel_list_col.scroll = ft.ScrollMode.AUTO
            mode_labels = {"local": "本地转发 -L", "remote": "远程转发 -R", "socks": "SOCKS5 -D"}
            for t in tunnels:
                running = t["running"]
                s_color = ft.Colors.GREEN if running else ft.Colors.ON_SURFACE_VARIANT
                status_txt = f"运行中 (PID {t['pid']} · {t['started_at']})" if running else "已停止"
                route_desc = (
                    f"{t['bind_host']}:{t['local_port']} → SOCKS5"
                    if t["mode"] == "socks"
                    else f"{t['bind_host']}:{t['local_port']} ⇄ {t['remote_host']}:{t['remote_port']}"
                )
                self.tunnel_list_col.controls.append(
                    ft.Container(
                        padding=10,
                        border_radius=8,
                        border=ft.Border.all(1, ft.Colors.GREEN if running else ft.Colors.OUTLINE_VARIANT),
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Text(t["name"], size=13, weight=ft.FontWeight.W_600),
                                                status_pill(mode_labels.get(t["mode"], t["mode"]), tone="info"),
                                                ft.Text(status_txt, size=11, color=s_color),
                                            ],
                                            spacing=6,
                                        ),
                                        ft.Text(f"经由：{t['ssh_host_name']}    映射：{route_desc}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=3,
                                    expand=True,
                                ),
                                ft.FilledButton(
                                    "停止" if running else "启动",
                                    icon=ft.Icons.STOP if running else ft.Icons.PLAY_ARROW,
                                    on_click=lambda _, tid=t["id"], run=running: self._toggle_tunnel(tid, run),
                                ),
                                ft.IconButton(icon=ft.Icons.COPY, tooltip="复制命令", on_click=lambda _, cmd=t["command_preview"]: self._copy_text(cmd)),
                                ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, tooltip="删除隧道", on_click=lambda _, tid=t["id"]: self._delete_tunnel(tid)),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
        if update:
            self._safe_update()

    def _toggle_tunnel(self, tunnel_id: str, currently_running: bool) -> None:
        if currently_running:
            self.service.stop_tunnel(tunnel_id)
            self._snack("隧道已停止")
            self._refresh_tunnels(update=True)
            return
        self._snack("正在启动 SSH 隧道…")

        def _worker() -> None:
            ok, msg = self.service.start_tunnel(tunnel_id)
            self._run_on_ui(lambda: (self._snack(msg, error=not ok), self._refresh_tunnels(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _delete_tunnel(self, tunnel_id: str) -> None:
        self.service.delete_tunnel(tunnel_id)
        self._refresh_tunnels(update=True)
        self._snack("已删除隧道")

    def _open_tunnel_dialog(self, existing: Optional[dict[str, Any]]) -> None:
        ssh_hosts = self.service.list_hosts(protocol="ssh")
        if not ssh_hosts:
            self._snack("请先新建至少一台 SSH 主机", error=True)
            return
        t = existing or {}
        name_tf = workspace_text_field(label="隧道名称", value=t.get("name", "本地数据库转发"))
        ssh_dd = workspace_dropdown(
            label="SSH 主机",
            value=t.get("ssh_host_id") or ssh_hosts[0]["id"],
            width=240,
            options=[ft.dropdown.Option(h["id"], f"{h['name']} ({h['host']})") for h in ssh_hosts],
        )
        mode_dd = workspace_dropdown(
            label="转发模式",
            value=t.get("mode", "local"),
            width=180,
            options=[
                ft.dropdown.Option("local", "本地转发 (-L)"),
                ft.dropdown.Option("remote", "远程转发 (-R)"),
                ft.dropdown.Option("socks", "SOCKS5 代理 (-D)"),
            ],
        )
        bind_tf = workspace_text_field(label="绑定地址", value=t.get("bind_host", "127.0.0.1"), width=150)
        lport_tf = workspace_text_field(label="本地端口", value=str(t.get("local_port", 13306)), width=120)
        rhost_tf = workspace_text_field(label="目标地址", value=t.get("remote_host", "127.0.0.1"), expand=True)
        rport_tf = workspace_text_field(label="目标端口", value=str(t.get("remote_port", 3306)), width=120)
        remote_row = ft.Row([rhost_tf, rport_tf], spacing=8, visible=(mode_dd.value != "socks"))
        mode_dd.on_select = lambda _: (setattr(remote_row, "visible", mode_dd.value != "socks"), self._page.update())

        def _save(_) -> None:
            try:
                self.service.save_tunnel(
                    {
                        "id": t.get("id", ""),
                        "name": name_tf.value or "",
                        "ssh_host_id": ssh_dd.value or "",
                        "mode": mode_dd.value or "local",
                        "bind_host": bind_tf.value or "127.0.0.1",
                        "local_port": int(lport_tf.value or 10808),
                        "remote_host": rhost_tf.value or "127.0.0.1",
                        "remote_port": int(rport_tf.value or 0) if mode_dd.value != "socks" else 0,
                    }
                )
                self._page.pop_dialog()
                self._refresh_tunnels(update=True)
                self._snack("已保存 SSH 隧道配置")
            except Exception as ex:
                self._snack(f"保存失败：{ex}", error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("新建 SSH 隧道"),
            content=ft.Container(
                width=460,
                content=ft.Column([name_tf, ft.Row([ssh_dd, mode_dd], spacing=8), ft.Row([bind_tf, lport_tf], spacing=8), remote_row], spacing=10, tight=True),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 退出与零泄漏销毁 ──

    def _on_back_click(self, _=None) -> None:
        if self._immersive_mode:
            self._apply_main_view_fullscreen(False, os_fullscreen=False, update=False)
            self._immersive_mode = False
            self._os_fullscreen = False
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        """退出远程连接视图时彻底恢复全屏导航状态并解绑 UI 回调与大图纹理引用，杜绝视图与状态泄漏。"""
        import gc

        if self._immersive_mode or self._os_fullscreen:
            self._apply_main_view_fullscreen(False, os_fullscreen=False, update=False)
            self._immersive_mode = False
            self._os_fullscreen = False
        self._disposed = True
        self.hub.detach_view_notifier()
        if self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self._ssh_screen_txt = None
        self._ssh_status_pill = None
        self._vnc_status_pill = None
        self._local_input_focused = False
        self.on_back = None
        self.content = None
        gc.collect()
