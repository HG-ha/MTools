# -*- coding: utf-8 -*-
"""软件内多标签远程工作台视图（SSH 持久 PTY 终端 + 远程文件浏览传输 / VNC 实时桌面操控 / RDP 握手预检与跳板托管）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import posixpath
import shlex
import sys
import threading
import time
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
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.ipmi_bmc_service import (
    BOOT_DEVICES,
    POWER_ACTIONS,
    build_bmc_web_url,
    build_ipmitool_command,
)
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from services.serial_port_service import (
    FLOW_LABELS,
    LINE_ENDINGS,
    PARITY_LABELS,
    STANDARD_BAUDRATES,
    list_serial_ports,
)
from services.ssh_pty_service import SshRemoteFileService, flet_key_event_to_pty_bytes
from services.vnc_rfb_service import X11_KEYSYMS, flet_key_event_to_vnc_keysyms
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.lifecycle import is_control_mounted


_PROTO_COLORS = {
    "ssh": ft.Colors.BLUE,
    "ftp": ft.Colors.TEAL,
    "rdp": ft.Colors.INDIGO,
    "vnc": ft.Colors.PURPLE,
    "ipmi": ft.Colors.ORANGE,
    "serial": ft.Colors.CYAN,
}


def _human_size(n: int) -> str:
    val = float(max(0, n))
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{int(val)} B" if u == "B" else f"{val:.1f} {u}"
        val /= 1024.0
    return f"{val:.1f} GB"


def _menu_item(content: str, *, icon=None, shortcut: str = "", danger: bool = False, on_click=None) -> ft.PopupMenuItem:
    return workspace_menu_item(content, icon=icon, shortcut=shortcut, danger=danger, on_click=on_click)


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
        self._modal_dialog_open: int = 0
        self._active_local_tf: Optional[ft.TextField] = None
        self._stage_local_tfs: list[ft.TextField] = []
        self._selected_host_id: Optional[str] = None
        self._probe_results: dict[str, dict[str, Any]] = {}
        self._terminal_pref = "auto"
        self._hist_cursor: int = 0

        # 当前活跃标签页动态局部刷新控件引用（切换标签或销毁时立即释放，避免重绘整棵树）
        self._mounted_stage_tab_id: Optional[str] = None
        self._term_kbd_listener: Optional[ft.KeyboardListener] = None
        self._ssh_screen_txt: Optional[ft.Text] = None
        self._ssh_span_pre: Optional[ft.TextSpan] = None
        self._ssh_span_cur: Optional[ft.TextSpan] = None
        self._ssh_span_post: Optional[ft.TextSpan] = None
        self._ssh_scroll_col: Optional[ft.Column] = None
        self._ssh_pinned_bottom: bool = True
        self._ssh_last_line_count: int = 0
        self._ssh_last_status: Optional[tuple[bool, str]] = None
        self._ssh_selected_text: str = ""
        self._ssh_ui_flush_pending: bool = False
        self._last_keydown_ts: float = 0.0
        self._last_keydown_key: str = ""
        self._last_mods: tuple[bool, bool, bool, bool] = (False, False, False, False)
        self._ssh_status_pill: Optional[ft.Container] = None
        self._ftp_status_pill: Optional[ft.Container] = None
        self._file_browser_host: Optional[ft.Container] = None
        self._file_entries_col: Optional[ft.Column] = None
        self._file_count_txt: Optional[ft.Text] = None
        self._ctx_menu_layer: Optional[ft.Control] = None
        self._vnc_image: Optional[ft.Image] = None
        self._vnc_status_pill: Optional[ft.Container] = None
        self._vnc_canvas_w: float = 820.0
        self._vnc_canvas_h: float = 500.0
        # IPMI SOL 交互终端叶子节点引用（与 SSH 共用零整树重建快通道）
        self._ipmi_sol_screen_txt: Optional[ft.Text] = None
        self._ipmi_sol_span_pre: Optional[ft.TextSpan] = None
        self._ipmi_sol_span_cur: Optional[ft.TextSpan] = None
        self._ipmi_sol_span_post: Optional[ft.TextSpan] = None
        self._ipmi_sol_scroll_col: Optional[ft.Column] = None
        self._ipmi_sol_pinned_bottom: bool = True
        self._ipmi_sol_last_line_count: int = 0
        self._ipmi_sol_selected_text: str = ""
        self._ipmi_sol_ui_flush_pending: bool = False
        self._ipmi_sol_last_state: Optional[tuple[bool, str, str]] = None
        # Serial 串口交互终端叶子节点引用
        self._serial_screen_txt: Optional[ft.Text] = None
        self._serial_span_pre: Optional[ft.TextSpan] = None
        self._serial_span_cur: Optional[ft.TextSpan] = None
        self._serial_span_post: Optional[ft.TextSpan] = None
        self._serial_scroll_col: Optional[ft.Column] = None
        self._serial_counters_txt: Optional[ft.Text] = None
        self._serial_pinned_bottom: bool = True
        self._serial_last_line_count: int = 0
        self._serial_selected_text: str = ""
        self._serial_ui_flush_pending: bool = False
        self._serial_last_state: Optional[tuple[bool, str, bool]] = None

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

    def _dismiss_context_menu(self, *, update: bool = True) -> None:
        layer = self._ctx_menu_layer
        self._ctx_menu_layer = None
        if layer is None or self._is_mock_page():
            return
        try:
            if layer in self._page.overlay:
                self._page.overlay.remove(layer)
                if update:
                    self._page.update()
        except Exception:
            pass
        if update:
            self._reclaim_terminal_focus(delay=0.02)

    def _show_context_menu(
        self,
        global_x: float,
        global_y: float,
        items: list[Optional[tuple[str, Any, Callable[[], None], bool]]],
    ) -> None:
        """在鼠标右键坐标弹出紧凑桌面级上下文菜单（点击空白处或按 Esc 自动收起）。"""
        if self._disposed or self._is_mock_page():
            return
        self._dismiss_context_menu(update=False)

        rows: list[ft.Control] = []
        item_count = 0
        for spec in items:
            if spec is None:
                rows.append(ft.Divider(height=5, thickness=1))
                continue
            label, icon, action_cb, is_danger = spec
            item_count += 1
            fg = ft.Colors.ERROR if is_danger else ft.Colors.ON_SURFACE
            ic_fg = ft.Colors.ERROR if is_danger else ft.Colors.ON_SURFACE_VARIANT
            rows.append(
                ft.Container(
                    height=28,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=0),
                    border_radius=5,
                    ink=True,
                    on_click=lambda _, fn=action_cb: (self._dismiss_context_menu(), fn()),
                    content=ft.Row(
                        [
                            ft.Icon(icon, size=14, color=ic_fg),
                            ft.Text(label, size=12, color=fg, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                        ],
                        spacing=7,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        win_w = float(getattr(self._page, "width", 0) or getattr(getattr(self._page, "window", None), "width", 1100) or 1100)
        win_h = float(getattr(self._page, "height", 0) or getattr(getattr(self._page, "window", None), "height", 740) or 740)
        menu_w = 196.0
        est_h = item_count * 29.0 + 18.0
        left = max(8.0, min(win_w - menu_w - 12.0, float(global_x)))
        top = max(8.0, min(win_h - est_h - 12.0, float(global_y)))

        menu_card = ft.Container(
            left=left,
            top=top,
            width=menu_w,
            padding=ft.Padding.symmetric(horizontal=4, vertical=4),
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            shadow=ft.BoxShadow(
                blur_radius=16,
                color=ft.Colors.with_opacity(0.32, ft.Colors.BLACK),
                offset=ft.Offset(0, 4),
            ),
            content=ft.Column(rows, spacing=1, tight=True),
        )
        backdrop = ft.GestureDetector(
            on_tap_down=lambda _: self._dismiss_context_menu(),
            on_secondary_tap_down=lambda _: self._dismiss_context_menu(),
            expand=True,
            content=ft.Container(expand=True, bgcolor=ft.Colors.TRANSPARENT),
        )
        layer = ft.Stack([backdrop, menu_card], expand=True)
        self._ctx_menu_layer = layer
        try:
            self._page.overlay.append(layer)
            self._page.update()
        except Exception:
            self._ctx_menu_layer = None

    def _show_modal_dialog(self, dlg: ft.AlertDialog) -> None:
        """弹出模态对话框期间自动暂停终端全局按键劫持与焦点回收，关闭后自动恢复终端焦点。"""
        if self._disposed:
            return
        self._modal_dialog_open += 1
        closed_once = [False]
        orig_dismiss = dlg.on_dismiss

        def _on_closed(e=None) -> None:
            if closed_once[0]:
                return
            closed_once[0] = True
            self._modal_dialog_open = max(0, self._modal_dialog_open - 1)
            if callable(orig_dismiss) and e is not None:
                orig_dismiss(e)
            if self._modal_dialog_open == 0 and not self._disposed:
                self._sync_local_tf_focus_gates(update_controls=True)
                self._reclaim_terminal_focus(delay=0.03)

        dlg.on_dismiss = _on_closed
        dlg.data = _on_closed
        self._page.show_dialog(dlg)

    def _pop_modal_dialog(self, dlg: Optional[ft.AlertDialog] = None) -> None:
        self._page.pop_dialog()
        cb = getattr(dlg, "data", None) if dlg is not None else None
        if callable(cb):
            cb(None)
        elif self._modal_dialog_open > 0:
            self._modal_dialog_open = max(0, self._modal_dialog_open - 1)
            if self._modal_dialog_open == 0 and not self._disposed:
                self._sync_local_tf_focus_gates(update_controls=True)
                self._reclaim_terminal_focus(delay=0.03)

    def _is_raw_capture_active(self) -> bool:
        """当前是否处于需要锁定键盘焦点的 SSH 实时按键或 VNC 键鼠直通态。"""
        if self._disposed or self._modal_dialog_open > 0 or self._top_mode != "workspace":
            return False
        active_id = self.hub.active_tab_id
        if not active_id or active_id == self.OVERVIEW_TAB:
            return False
        tab = self.hub.get_tab(active_id)
        if tab is None:
            return False
        if tab.protocol == "ssh":
            return bool(tab.ssh_raw_kbd and tab.ssh_session is not None)
        if tab.protocol == "vnc":
            return bool(tab.vnc_interactive and tab.vnc_kbd_capture and tab.vnc_session is not None)
        if tab.protocol == "ipmi":
            return bool(tab.ipmi_sub_tab == "sol" and tab.ipmi_session is not None and tab.ipmi_session.sol_active)
        if tab.protocol == "serial":
            return bool(
                tab.serial_view_mode == "terminal"
                and tab.serial_raw_kbd
                and tab.serial_session is not None
                and tab.serial_session.is_running
            )
        return False

    def _sync_local_tf_focus_gates(self, *, update_controls: bool = False) -> None:
        """在实时终端激活时屏蔽辅助搜索框/路径框的键盘 Tab 遍历焦点，仅在鼠标主动点击时放开。"""
        gate = self._is_raw_capture_active()
        candidates: list[Optional[ft.TextField]] = [getattr(self, "search_tf", None), *self._stage_local_tfs]
        for tf in candidates:
            if tf is None:
                continue
            want_focusable = (not gate) or (tf is self._active_local_tf)
            if tf.can_request_focus != want_focusable:
                tf.can_request_focus = want_focusable
                if update_controls and not self._is_mock_page() and is_control_mounted(tf):
                    try:
                        tf.update()
                    except Exception:
                        pass

    def _reclaim_terminal_focus(self, *, delay: float = 0.0) -> None:
        """将 Flutter 焦点立即拉回终端内部的无视觉焦点锚点，彻底阻断 Tab / 方向键 / 空格误触界面按钮。"""
        if (
            self._disposed
            or self._is_mock_page()
            or self._local_input_focused
            or self._modal_dialog_open > 0
            or not self._is_raw_capture_active()
        ):
            return

        async def _focus_task() -> None:
            if delay > 0:
                await asyncio.sleep(delay)
            if (
                self._disposed
                or self._local_input_focused
                or self._modal_dialog_open > 0
                or not self._is_raw_capture_active()
            ):
                return
            kl = self._term_kbd_listener
            if kl is not None and is_control_mounted(kl):
                try:
                    await kl.focus()
                except Exception:
                    pass

        try:
            self._page.run_task(_focus_task)
        except Exception:
            pass

    def _build_focus_trap_strip(self) -> tuple[ft.KeyboardListener, ft.Row]:
        """构造环绕终端视图的 1+5 透明无语义焦点护栏，使同步 Tab / Shift+Tab 永远落在隐形锚点内。"""
        top_guard = ft.KeyboardListener(
            include_semantics=False,
            on_key_repeat=self._on_term_key_repeat,
            content=ft.Container(width=2, height=1),
        )
        anchors = [
            ft.KeyboardListener(
                autofocus=(idx == 2),
                include_semantics=False,
                on_key_repeat=self._on_term_key_repeat,
                content=ft.Container(width=2, height=1),
            )
            for idx in range(5)
        ]
        self._term_kbd_listener = anchors[2]
        return top_guard, ft.Row(anchors, spacing=0, tight=True)

    def _bind_local_focus(self, tf: ft.TextField, *, stage_scoped: bool = True, allow_tab_focus: bool = False) -> ft.TextField:
        """标记本地输入框焦点状态：默认屏蔽键盘 Tab 误入，鼠标点击时自动开启焦点并在失焦后归还终端。"""
        if stage_scoped and not allow_tab_focus:
            self._stage_local_tfs.append(tf)
        orig_focus = tf.on_focus
        orig_blur = tf.on_blur
        orig_click = tf.on_click
        orig_outside = tf.on_tap_outside

        if not allow_tab_focus:
            tf.always_call_on_tap = True
            if self._is_raw_capture_active():
                tf.can_request_focus = False

        def _on_click(e) -> None:
            self._active_local_tf = tf
            self._local_input_focused = True
            if not tf.can_request_focus:
                tf.can_request_focus = True
                if not self._is_mock_page() and is_control_mounted(tf):
                    try:
                        tf.update()
                        self._page.run_task(tf.focus)
                    except Exception:
                        pass
            if callable(orig_click):
                orig_click(e)

        def _on_f(e) -> None:
            self._active_local_tf = tf
            self._local_input_focused = True
            if callable(orig_focus):
                orig_focus(e)

        def _leave(e, cb) -> None:
            if self._active_local_tf is tf:
                self._active_local_tf = None
            self._local_input_focused = self._active_local_tf is not None
            if callable(cb):
                cb(e)
            if not allow_tab_focus:
                self._sync_local_tf_focus_gates(update_controls=True)
            if not self._local_input_focused and self._is_raw_capture_active():
                self._reclaim_terminal_focus()

        if not allow_tab_focus:
            tf.on_click = _on_click
        tf.on_focus = _on_f
        tf.on_blur = lambda e: _leave(e, orig_blur)
        tf.on_tap_outside = lambda e: _leave(e, orig_outside)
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
                        _menu_item("导入 ~/.ssh/config", icon=ft.Icons.TERMINAL, on_click=self._on_import_ssh_config),
                        _menu_item("导入 .rdp 文件", icon=ft.Icons.DESKTOP_WINDOWS, on_click=self._on_import_rdp),
                        _menu_item("并发探活全部主机", icon=ft.Icons.NETWORK_CHECK, on_click=self._on_probe_all),
                    ],
                ),
                ft.FilledButton("新建主机", icon=ft.Icons.ADD, on_click=lambda _: self._open_host_dialog(None)),
            ],
        )

        # ── 左栏：主机资产列表 ──
        self.proto_filter = workspace_dropdown(
            value="all",
            width=88,
            options=[
                ft.dropdown.Option("all", "全部"),
                ft.dropdown.Option("ssh", "SSH"),
                ft.dropdown.Option("ftp", "FTP"),
                ft.dropdown.Option("vnc", "VNC"),
                ft.dropdown.Option("rdp", "RDP"),
                ft.dropdown.Option("ipmi", "IPMI"),
                ft.dropdown.Option("serial", "串口"),
            ],
            on_select=lambda _: self._refresh_hosts(),
        )
        self.search_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="搜索主机 / IP",
                expand=True,
                dense=True,
                on_change=lambda _: self._refresh_hosts(),
            ),
            stage_scoped=False,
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
        self._sync_local_tf_focus_gates(update_controls=False)
        self._safe_update()
        if is_ws:
            self._reclaim_terminal_focus(delay=0.03)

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
                _menu_item(
                    f"{mark}[{t.protocol.upper()}] {t.title}",
                    on_click=lambda _, tid=t.tab_id: self._switch_tab(tid),
                )
            )
        items.append(
            _menu_item(
                "返回主机资产概览",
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
                self._ssh_pinned_bottom = True
                sess.send(txt)
            self._reclaim_terminal_focus()

        self._page.run_task(_do)

    def _paste_clipboard_to_sol(self, ipmi_sess) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            txt = await ft.Clipboard().get()
            if txt:
                self._ipmi_sol_pinned_bottom = True
                ipmi_sess.send_sol(str(txt).encode("utf-8", errors="ignore"))
            self._reclaim_terminal_focus()

        self._page.run_task(_do)

    def _apply_sol_screen_spans(self, ipmi_sess) -> int:
        pre, cur_ch, post, total_lines = ipmi_sess.sol_screen.render_cursor_parts(tail_lines=160)
        if not pre and not post and not ipmi_sess.sol_active:
            pre = "IPMI SOL 串口终端尚未启动，点击上方「启动 SOL」即可建立带外串口连接（查看 BIOS / GRUB / 系统串口输出）。"
            cur_ch = ""
        if (
            self._ipmi_sol_span_pre is not None
            and self._ipmi_sol_span_cur is not None
            and self._ipmi_sol_span_post is not None
        ):
            self._ipmi_sol_span_pre.text = pre
            self._ipmi_sol_span_cur.text = "\u00a0" if cur_ch == " " else cur_ch
            self._ipmi_sol_span_post.text = post
        elif self._ipmi_sol_screen_txt is not None:
            self._ipmi_sol_screen_txt.value = pre + ("\u00a0" if cur_ch == " " else cur_ch) + post
        return total_lines

    async def _scroll_sol_to_bottom_async(self, *, confirm_next_frame: bool = False) -> None:
        col = self._ipmi_sol_scroll_col
        if col is None or not self._ipmi_sol_pinned_bottom or self._disposed or self._is_mock_page():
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
                and self._ipmi_sol_pinned_bottom
                and self._ipmi_sol_scroll_col is col
                and is_control_mounted(col)
            ):
                try:
                    await col.scroll_to(offset=-1, duration=0)
                except Exception:
                    pass

    def _on_sol_scroll(self, e: ft.OnScrollEvent) -> None:
        try:
            after = float(getattr(e, "extent_after", 0.0) or 0.0)
            self._ipmi_sol_pinned_bottom = after <= 28.0
        except Exception:
            pass

    def _paste_clipboard_to_serial(self, ser_sess) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            txt = await ft.Clipboard().get()
            if txt:
                self._serial_pinned_bottom = True
                try:
                    ser_sess.send_payload(str(txt), as_hex=False, append_eol=False)
                except Exception as exc:
                    self._snack(f"串口粘贴发送失败: {exc}", error=True)
            self._reclaim_terminal_focus()

        self._page.run_task(_do)

    def _apply_serial_screen_spans(self, ser_sess) -> int:
        pre, cur_ch, post, total_lines = ser_sess.screen.render_cursor_parts(tail_lines=160)
        if not pre and not post and not ser_sess.is_running:
            pre = f"串口 {ser_sess.device} ({ser_sess.frame_spec}) 尚未打开，点击上方「打开串口」即可开始通信。"
            cur_ch = ""
        if (
            self._serial_span_pre is not None
            and self._serial_span_cur is not None
            and self._serial_span_post is not None
        ):
            self._serial_span_pre.text = pre
            self._serial_span_cur.text = "\u00a0" if cur_ch == " " else cur_ch
            self._serial_span_post.text = post
        elif self._serial_screen_txt is not None:
            self._serial_screen_txt.value = pre + ("\u00a0" if cur_ch == " " else cur_ch) + post
        if self._serial_counters_txt is not None:
            self._serial_counters_txt.value = f"RX {ser_sess.rx_bytes} B · TX {ser_sess.tx_bytes} B"
        return total_lines

    async def _scroll_serial_to_bottom_async(self, *, confirm_next_frame: bool = False) -> None:
        col = self._serial_scroll_col
        if col is None or not self._serial_pinned_bottom or self._disposed or self._is_mock_page():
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
                and self._serial_pinned_bottom
                and self._serial_scroll_col is col
                and is_control_mounted(col)
            ):
                try:
                    await col.scroll_to(offset=-1, duration=0)
                except Exception:
                    pass

    def _on_serial_scroll(self, e: ft.OnScrollEvent) -> None:
        try:
            after = float(getattr(e, "extent_after", 0.0) or 0.0)
            self._serial_pinned_bottom = after <= 28.0
        except Exception:
            pass

    def _on_term_key_repeat(self, e: ft.KeyRepeatEvent) -> None:
        """处理长按按键连续触发（如长按 Backspace 删除、长按方向键或 j/k 在 vim 中连续滚动）。"""
        if self._disposed or self._modal_dialog_open > 0 or self._local_input_focused or self._top_mode != "workspace":
            return
        key = str(getattr(e, "key", "") or "")
        if not key:
            return
        now = time.monotonic()
        if now - self._last_keydown_ts < 0.012 and key == self._last_keydown_key:
            return
        active_id = self.hub.active_tab_id
        tab = self.hub.get_tab(active_id) if active_id else None
        if tab is None:
            return
        ctrl, alt, shift, meta = self._last_mods
        kn = key.lower()
        need_reclaim = kn in ("tab", "arrow up", "arrow down", "arrow left", "arrow right", "up", "down", "left", "right", "space", " ", "enter", "return", "escape", "esc")

        if tab.protocol == "ssh" and tab.ssh_raw_kbd and tab.ssh_session and tab.ssh_session.is_running:
            raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if raw:
                self._ssh_pinned_bottom = True
                tab.ssh_session.send(raw)
                if need_reclaim:
                    self._reclaim_terminal_focus()
        elif tab.protocol == "vnc" and tab.vnc_interactive and tab.vnc_kbd_capture and tab.vnc_session and tab.vnc_session.is_running:
            keysyms = flet_key_event_to_vnc_keysyms(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if keysyms:
                if len(keysyms) == 1:
                    tab.vnc_session.tap_key(keysyms[0])
                else:
                    tab.vnc_session.send_combo(keysyms)
                if need_reclaim:
                    self._reclaim_terminal_focus()
        elif tab.protocol == "ipmi" and tab.ipmi_sub_tab == "sol" and tab.ipmi_session and tab.ipmi_session.sol_active:
            raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if raw:
                self._ipmi_sol_pinned_bottom = True
                tab.ipmi_session.send_sol(raw)
                if need_reclaim:
                    self._reclaim_terminal_focus()
        elif (
            tab.protocol == "serial"
            and tab.serial_view_mode == "terminal"
            and tab.serial_raw_kbd
            and tab.serial_session
            and tab.serial_session.is_running
        ):
            raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if raw:
                self._serial_pinned_bottom = True
                try:
                    tab.serial_session.send_bytes(raw)
                except Exception:
                    pass
                if need_reclaim:
                    self._reclaim_terminal_focus()

    def handle_key_event(self, e: ft.KeyboardEvent) -> bool:
        """处理远程会话全屏快捷键、多标签切换快捷键以及 VNC/SSH 实时按键直通。"""
        if self._disposed or self._modal_dialog_open > 0:
            return False

        key = str(e.key or "")
        kn = key.lower()
        if self._ctx_menu_layer is not None and kn in ("escape", "esc"):
            self._dismiss_context_menu()
            return True
        ctrl = bool(e.ctrl)
        alt = bool(e.alt)
        shift = bool(e.shift)
        meta = bool(e.meta)
        self._last_keydown_ts = time.monotonic()
        self._last_keydown_key = key
        self._last_mods = (ctrl, alt, shift, meta)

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
                self._reclaim_terminal_focus()
                return True
            return False

        # 6. SSH 交互终端快捷键与实时按键直通
        if tab.protocol == "ssh" and tab.ssh_session and tab.ssh_session.is_running:
            sess = tab.ssh_session
            # 复制：Ctrl+Shift+C / ⌘+Shift+C，或 macOS 下已框选文本时按 ⌘C
            if kn == "c" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift and bool(self._ssh_selected_text))
            ):
                if self._ssh_selected_text:
                    self._copy_text(self._ssh_selected_text, "已复制终端选中内容")
                else:
                    self._copy_text(sess.screen.render_text(tail_lines=500), "已复制终端屏幕内容")
                return True
            # 粘贴：Ctrl+Shift+V / ⌘+Shift+V，以及 macOS 原生直觉 ⌘V
            if kn == "v" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift)
            ):
                self._paste_clipboard_to_ssh(sess)
                return True
            if kn == "l" and ctrl and not alt and not shift and not meta:
                self._ssh_pinned_bottom = True
                sess.screen.clear_all()
                sess.send(b"\x0c")
                self._on_hub_session_activity(tab.tab_id)
                self._reclaim_terminal_focus()
                return True
            if self._local_input_focused:
                # 在搜索框/路径框内按 Esc 一键退出输入框并把焦点还给终端
                if kn in ("escape", "esc") and self._active_local_tf is not None and tab.ssh_raw_kbd:
                    self._active_local_tf = None
                    self._local_input_focused = False
                    self._sync_local_tf_focus_gates(update_controls=True)
                    self._reclaim_terminal_focus()
                    return True
                return False
            if tab.ssh_raw_kbd:
                raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
                if raw:
                    self._ssh_selected_text = ""
                    self._ssh_pinned_bottom = True
                    sess.send(raw)
                    self._reclaim_terminal_focus()
                    return True

        # 7. IPMI SOL 交互式串口终端实时按键直通
        if tab.protocol == "ipmi" and tab.ipmi_sub_tab == "sol" and tab.ipmi_session and tab.ipmi_session.sol_active:
            ipmi = tab.ipmi_session
            if kn == "c" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift and bool(self._ipmi_sol_selected_text))
            ):
                if self._ipmi_sol_selected_text:
                    self._copy_text(self._ipmi_sol_selected_text, "已复制 SOL 选中内容")
                else:
                    self._copy_text(ipmi.sol_screen.render_text(tail_lines=500), "已复制 SOL 终端内容")
                return True
            if kn == "v" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift)
            ):
                self._paste_clipboard_to_sol(ipmi)
                return True
            if kn == "l" and ctrl and not alt and not shift and not meta:
                self._ipmi_sol_pinned_bottom = True
                ipmi.sol_screen.clear_all()
                ipmi.send_sol(b"\x0c")
                self._on_hub_session_activity(tab.tab_id)
                self._reclaim_terminal_focus()
                return True
            if self._local_input_focused:
                if kn in ("escape", "esc") and self._active_local_tf is not None:
                    self._active_local_tf = None
                    self._local_input_focused = False
                    self._sync_local_tf_focus_gates(update_controls=True)
                    self._reclaim_terminal_focus()
                    return True
                return False
            raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
            if raw:
                self._ipmi_sol_selected_text = ""
                self._ipmi_sol_pinned_bottom = True
                ipmi.send_sol(raw)
                self._reclaim_terminal_focus()
                return True

        # 8. Serial 串口交互终端实时按键直通
        if (
            tab.protocol == "serial"
            and tab.serial_view_mode == "terminal"
            and tab.serial_session
            and tab.serial_session.is_running
        ):
            ser = tab.serial_session
            if kn == "c" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift and bool(self._serial_selected_text))
            ):
                if self._serial_selected_text:
                    self._copy_text(self._serial_selected_text, "已复制串口选中内容")
                else:
                    self._copy_text(ser.screen.render_text(tail_lines=500), "已复制串口终端内容")
                return True
            if kn == "v" and not alt and (
                (shift and (ctrl or meta))
                or (meta and not ctrl and not shift)
            ):
                self._paste_clipboard_to_serial(ser)
                return True
            if kn == "l" and ctrl and not alt and not shift and not meta:
                self._serial_pinned_bottom = True
                ser.screen.clear_all()
                try:
                    ser.send_bytes(b"\x0c")
                except Exception:
                    pass
                self._on_hub_session_activity(tab.tab_id)
                self._reclaim_terminal_focus()
                return True
            if self._local_input_focused:
                if kn in ("escape", "esc") and self._active_local_tf is not None and tab.serial_raw_kbd:
                    self._active_local_tf = None
                    self._local_input_focused = False
                    self._sync_local_tf_focus_gates(update_controls=True)
                    self._reclaim_terminal_focus()
                    return True
                return False
            if tab.serial_raw_kbd:
                raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
                if raw:
                    self._serial_selected_text = ""
                    self._serial_pinned_bottom = True
                    try:
                        ser.send_bytes(raw)
                    except Exception:
                        pass
                    self._reclaim_terminal_focus()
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

    # ── 会话增量事件响应（零整树重建，仅更新当前激活标签的画布或文本） ──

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

    # ── 右侧舞台渲染（资产概览 / SSH 内嵌终端+文件 / VNC 实时远程桌面 / RDP 预检工作台） ──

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

    # 2) SSH 内嵌持久交互 PTY 终端 + 远程文件管理标签页
    def _build_ssh_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        sess = tab.ssh_session
        assert sess is not None

        self._ssh_pinned_bottom = True
        self._ssh_last_status = (sess.is_running, sess.status_text)
        self._ssh_status_pill = status_pill(sess.status_text, tone="success" if sess.is_running else "neutral")

        self._ssh_span_pre = ft.TextSpan("")
        self._ssh_span_cur = ft.TextSpan(
            "\u00a0",
            style=ft.TextStyle(bgcolor="#E6EDF3", color="#0D1117"),
        )
        self._ssh_span_post = ft.TextSpan("")

        def _on_sel_change(e: ft.TextSelectionChangeEvent) -> None:
            self._ssh_selected_text = str(getattr(e, "selected_text", "") or "")

        def _on_term_tap(_=None) -> None:
            self._active_local_tf = None
            self._local_input_focused = False
            self._sync_local_tf_focus_gates(update_controls=True)
            if not self._ssh_selected_text:
                self._reclaim_terminal_focus()

        self._ssh_screen_txt = ft.Text(
            spans=[self._ssh_span_pre, self._ssh_span_cur, self._ssh_span_post],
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
            on_selection_change=_on_sel_change,
            on_tap=_on_term_tap,
        )
        self._ssh_last_line_count = self._apply_ssh_screen_spans(sess)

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
                _menu_item(
                    lbl,
                    icon=ft.Icons.BOLT,
                    on_click=lambda _, c=cmd, s=sess: (
                        setattr(self, "_ssh_pinned_bottom", True),
                        s.send_line(c),
                        self._reclaim_terminal_focus(delay=0.02),
                    ),
                )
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
                _menu_item("中断当前进程 (SIGINT)", shortcut="Ctrl+C", icon=ft.Icons.STOP_CIRCLE_OUTLINED, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send_ctrl_c(), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("发送 EOF / 退出", shortcut="Ctrl+D", icon=ft.Icons.LOGOUT, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send_ctrl_d(), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("挂起任务", shortcut="Ctrl+Z", icon=ft.Icons.PAUSE_CIRCLE_OUTLINE, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send(b"\x1a"), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("清空终端屏幕", shortcut="Ctrl+L", icon=ft.Icons.CLEANING_SERVICES_OUTLINED, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send(b"\x0c"), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("自动补全", shortcut="Tab", icon=ft.Icons.KEYBOARD_TAB, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send(b"\t"), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("退出编辑模式", shortcut="Esc", icon=ft.Icons.KEYBOARD_RETURN, on_click=lambda _, s=sess: (setattr(self, "_ssh_pinned_bottom", True), s.send(b"\x1b"), self._reclaim_terminal_focus(delay=0.02))),
                _menu_item("粘贴剪贴板", shortcut="⌘V / Ctrl+Shift+V", icon=ft.Icons.CONTENT_PASTE, on_click=lambda _, s=sess: self._paste_clipboard_to_ssh(s)),
                _menu_item("复制屏幕内容", shortcut="Ctrl+Shift+C", icon=ft.Icons.COPY, on_click=lambda _, s=sess: (self._copy_text(s.screen.render_text(tail_lines=500), "已复制终端屏幕内容"), self._reclaim_terminal_focus(delay=0.02))),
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

        cmd_tf_ref: list[ft.TextField] = []

        def _toggle_ssh_raw(_=None) -> None:
            tab.ssh_raw_kbd = not tab.ssh_raw_kbd
            self._active_local_tf = None
            self._local_input_focused = False
            self._render_active_stage(force_rebuild=True)
            self._sync_local_tf_focus_gates(update_controls=True)
            self._safe_update()
            if tab.ssh_raw_kbd:
                self._reclaim_terminal_focus(delay=0.04)
            elif cmd_tf_ref and not self._is_mock_page():
                async def _focus_cmd() -> None:
                    await asyncio.sleep(0.04)
                    if cmd_tf_ref and is_control_mounted(cmd_tf_ref[0]):
                        try:
                            await cmd_tf_ref[0].focus()
                        except Exception:
                            pass

                self._page.run_task(_focus_cmd)

        raw_kbd_chip = ft.Container(
            padding=ft.Padding.symmetric(horizontal=7, vertical=3),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.16, ft.Colors.GREEN) if tab.ssh_raw_kbd else ft.Colors.SURFACE_CONTAINER_HIGH,
            ink=True,
            tooltip="默认实时交互模式：键盘按键、方向键、Tab 补全、Esc、Ctrl+C 直接实时送入远程终端（点击可切换为底部行输入模式）",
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
                    on_click=lambda _, s=sess, tid=tab.tab_id: (
                        setattr(self, "_ssh_pinned_bottom", True),
                        s.screen.clear_all(),
                        s.send_line("clear"),
                        self._on_hub_session_activity(tid),
                        self._reclaim_terminal_focus(delay=0.02),
                    ),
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
            if w > 220 and h > 100:
                cols = max(60, min(240, int((w - 22) / 7.55)))
                rows = max(10, min(90, int((h - 22) / 16.5)))
                if cols != sess.screen.cols or rows != sess.screen.rows:
                    sess.resize(cols, rows)

        top_focus_guard, bottom_focus_trap = self._build_focus_trap_strip()
        self._ssh_scroll_col = ft.Column(
            [self._ssh_screen_txt, ft.Container(height=6)],
            spacing=0,
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=False,
            on_scroll=self._on_ssh_scroll,
            scroll_interval=60,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        term_screen_box = ft.GestureDetector(
            on_tap=_on_term_tap,
            expand=True,
            content=ft.Container(
                content=ft.Column(
                    [top_focus_guard, self._ssh_scroll_col, bottom_focus_trap],
                    spacing=0,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                bgcolor="#0D1117",
                border_radius=7,
                border=ft.Border.all(1, "#30363D"),
                padding=ft.Padding.symmetric(horizontal=9, vertical=7),
                expand=True,
                on_size_change=_on_term_resize,
            ),
        )

        term_children: list[ft.Control] = [toolbar, term_screen_box]
        if not tab.ssh_raw_kbd:
            cmd_tf = self._bind_local_focus(
                workspace_text_field(
                    hint_text="行输入模式：输入命令按 Enter 发送（点击上方「行输入」可切回实时交互终端）",
                    expand=True,
                    dense=True,
                    text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
                ),
                allow_tab_focus=True,
            )
            cmd_tf_ref.append(cmd_tf)

            def _submit_cmd(_=None) -> None:
                val = cmd_tf.value or ""
                cmd_tf.value = ""
                self._hist_cursor = len(sess.command_history) + 1
                self._ssh_pinned_bottom = True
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
                    ft.Text(">", size=13, weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY, font_family=MONO_FONT_FAMILY),
                    cmd_tf,
                    ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_UP, icon_size=16, width=26, height=26, padding=0, tooltip="上一条历史命令", on_click=lambda _: _step_hist(-1)),
                    ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_DOWN, icon_size=16, width=26, height=26, padding=0, tooltip="下一条历史命令", on_click=lambda _: _step_hist(1)),
                    ft.FilledButton("发送", icon=ft.Icons.SEND, on_click=_submit_cmd),
                ],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            term_children.append(input_bar)

        if not self._is_mock_page():
            try:
                self._page.run_task(self._scroll_ssh_to_bottom_async, confirm_next_frame=True)
            except Exception:
                pass

        term_col = ft.Column(term_children, spacing=4, expand=True)
        if not tab.file_panel_visible:
            return term_col

        file_pane = self._mount_file_browser_host(tab)
        return ResizableSplitRow(
            left=term_col,
            right=file_pane,
            page=self._page,
            initial_ratio=0.60,
            min_left_px=260,
            min_right_px=250,
            expand=True,
        )

    # 2.5) FTP / FTPS 专属内嵌文件管理工作台标签页
    def _build_ftp_tab_stage(self, tab: RemoteTabEntry) -> ft.Control:
        ftp = tab.ftp_session
        assert ftp is not None
        tone = "success" if ftp.is_running else ("error" if ftp.last_error else "neutral")
        self._ftp_status_pill = status_pill(ftp.status_text, tone=tone)
        opts = tab.host_item.get("ftp_options") or {}
        endpoint = f"{'ftps' if opts.get('tls') else 'ftp'}://{tab.host_item.get('host')}:{tab.host_item.get('port', 21)}"

        top_bar = ft.Row(
            [
                self._ftp_status_pill,
                ft.Text(
                    endpoint,
                    size=11.5,
                    font_family=MONO_FONT_FAMILY,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    expand=True,
                    no_wrap=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.OutlinedButton(
                    "重新连接",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _, tb=tab: self._reconnect_ftp_tab(tb),
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return ft.Column(
            [
                top_bar,
                self._mount_file_browser_host(tab),
            ],
            spacing=6,
            expand=True,
        )

    def _reconnect_ftp_tab(self, tab: RemoteTabEntry) -> None:
        if tab.ftp_session is None:
            return

        def _worker() -> None:
            try:
                tab.ftp_session.connect()  # type: ignore[union-attr]
                tab.dir_cache.clear()
                self._on_hub_session_activity(tab.tab_id)
                self._load_remote_dir_async(tab, tab.remote_cwd or "/", force_network=True)
            except Exception as exc:
                self._run_on_ui(lambda m=str(exc): self._snack(f"FTP 重连失败: {m}", error=True))
                self._on_hub_session_activity(tab.tab_id)

        threading.Thread(target=_worker, daemon=True).start()

    def _toggle_ssh_file_panel(self, tab: RemoteTabEntry) -> None:
        tab.file_panel_visible = not tab.file_panel_visible
        self._render_active_stage(force_rebuild=True)
        self._safe_update()
        self._reclaim_terminal_focus(delay=0.04)
        if tab.file_panel_visible and not tab.remote_entries:
            self._load_remote_dir_async(tab, tab.remote_cwd or "~")

    # ── 专业远程文件管理器（SSH ControlMaster 复用 + FTP 持久会话 + 0ms 目录缓存 + 右键菜单 + 在线编辑） ──

    def _mount_file_browser_host(self, tab: RemoteTabEntry) -> ft.Container:
        self._file_browser_host = ft.Container(
            content=self._build_remote_file_browser(tab),
            expand=True,
        )
        return self._file_browser_host

    def _refresh_file_browser_only(self, tab: RemoteTabEntry) -> None:
        """仅局部刷新右侧/FTP 文件管理器容器，绝不重建左侧 SSH 终端节点（零闪烁、零丢焦）。"""
        if self._disposed or tab.tab_id != self.hub.active_tab_id:
            return
        host = self._file_browser_host
        if host is None:
            return
        self._stage_local_tfs.clear()
        host.content = self._build_remote_file_browser(tab)
        self._sync_local_tf_focus_gates(update_controls=False)
        if not self._is_mock_page() and is_control_mounted(host):
            try:
                host.update()
                return
            except Exception:
                pass
        self._safe_update()

    def _remote_fs_ops(self, tab: RemoteTabEntry):
        """统一适配 SSH 与 FTP 两种底层远程文件操作接口。"""
        is_ftp = tab.protocol == "ftp"
        ftp = tab.ftp_session

        class _Ops:
            @staticmethod
            def list_dir(path: str) -> dict[str, Any]:
                if is_ftp:
                    if ftp is None:
                        raise RuntimeError("FTP 会话未初始化")
                    return ftp.list_dir(path)
                return SshRemoteFileService.list_dir(tab.host_item, path)

            @staticmethod
            def read_text(path: str) -> str:
                if is_ftp:
                    assert ftp is not None
                    return ftp.read_text_preview(path, max_bytes=131072)
                return SshRemoteFileService.read_text_preview(tab.host_item, path, max_bytes=131072)

            @staticmethod
            def write_text(path: str, text: str) -> int:
                if is_ftp:
                    assert ftp is not None
                    return ftp.write_text_file(path, text)
                return SshRemoteFileService.write_text_file(tab.host_item, path, text)

            @staticmethod
            def mkdir(path: str) -> None:
                if is_ftp:
                    assert ftp is not None
                    ftp.mkdir(path)
                else:
                    SshRemoteFileService.mkdir(tab.host_item, path)

            @staticmethod
            def touch(path: str) -> None:
                if is_ftp:
                    assert ftp is not None
                    ftp.create_empty_file(path)
                else:
                    SshRemoteFileService.create_empty_file(tab.host_item, path)

            @staticmethod
            def rename(old_p: str, new_p: str) -> None:
                if is_ftp:
                    assert ftp is not None
                    ftp.rename(old_p, new_p)
                else:
                    SshRemoteFileService.rename(tab.host_item, old_p, new_p)

            @staticmethod
            def chmod(path: str, mode: str) -> None:
                if is_ftp:
                    assert ftp is not None
                    ftp.chmod(path, mode)
                else:
                    SshRemoteFileService.chmod(tab.host_item, path, mode)

            @staticmethod
            def delete(path: str, is_dir: bool) -> None:
                if is_ftp:
                    assert ftp is not None
                    ftp.delete(path, is_dir=is_dir)
                else:
                    SshRemoteFileService.delete(tab.host_item, path, is_dir=is_dir)

            @staticmethod
            def download(remote_p: str, local_p: Path) -> int:
                if is_ftp:
                    assert ftp is not None
                    return ftp.download_file(remote_p, local_p)
                return SshRemoteFileService.download_file(tab.host_item, remote_p, local_p)

            @staticmethod
            def upload(local_p: Path, remote_p: str) -> int:
                if is_ftp:
                    assert ftp is not None
                    return ftp.upload_file(local_p, remote_p)
                return SshRemoteFileService.upload_file(tab.host_item, local_p, remote_p)

        return _Ops

    def _build_remote_file_browser(self, tab: RemoteTabEntry) -> ft.Control:
        default_root = "/" if tab.protocol == "ftp" else "~"
        cur_cwd = tab.remote_cwd or default_root

        path_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="输入远程路径回车跳转",
                value=cur_cwd,
                expand=True,
                text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=11.5),
                on_submit=lambda e, tb=tab: self._load_remote_dir_async(tb, e.control.value or default_root, force_network=True),
            )
        )
        filter_tf = self._bind_local_focus(
            workspace_text_field(
                hint_text="筛选文件名...",
                value=tab.file_filter,
                width=128,
                on_change=lambda e, tb=tab: self._on_filter_remote_files(tb, e.control.value or ""),
            )
        )

        def _go_up(_=None) -> None:
            c = (tab.remote_cwd or "/").rstrip("/")
            parent = posixpath.dirname(c) if c and c not in ("~", "/") else "/"
            self._load_remote_dir_async(tab, parent or "/")

        def _toggle_hidden(_=None) -> None:
            tab.show_hidden_files = not tab.show_hidden_files
            self._refresh_file_browser_only(tab)

        # 面包屑可点击路径导航条
        crumbs: list[ft.Control] = []
        if cur_cwd.startswith("/"):
            crumbs.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                    border_radius=4,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    ink=True,
                    on_click=lambda _, tb=tab: self._load_remote_dir_async(tb, "/"),
                    content=ft.Text("/", size=11, font_family=MONO_FONT_FAMILY, weight=ft.FontWeight.W_600),
                )
            )
            segs = [s for s in cur_cwd.split("/") if s]
            acc = ""
            for seg in segs[-5:]:
                acc = f"{cur_cwd[:cur_cwd.find(seg) + len(seg)]}" if len(segs) > 5 else f"{acc}/{seg}"
                crumbs.append(ft.Text("›", size=11, color=ft.Colors.ON_SURFACE_VARIANT))
                crumbs.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                        border_radius=4,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        ink=True,
                        on_click=lambda _, target=acc, tb=tab: self._load_remote_dir_async(tb, target),
                        content=ft.Text(seg, size=11, font_family=MONO_FONT_FAMILY, no_wrap=True),
                    )
                )

        # 过滤条目列表
        kw = (tab.file_filter or "").strip().lower()
        visible_entries = [
            ent
            for ent in tab.remote_entries
            if (tab.show_hidden_files or not ent["name"].startswith("."))
            and (not kw or kw in ent["name"].lower())
        ]

        def _entry_menu_specs(ent: dict[str, Any]) -> list[Optional[tuple[str, Any, Callable[[], None], bool]]]:
            is_d = bool(ent["is_dir"])
            p = ent["path"]
            specs: list[Optional[tuple[str, Any, Callable[[], None], bool]]] = []
            if is_d:
                specs.append(("打开文件夹", ft.Icons.FOLDER_OPEN, lambda target=p: self._load_remote_dir_async(tab, target), False))
                if tab.protocol == "ssh" and tab.ssh_session and tab.ssh_session.is_running:
                    specs.append(
                        (
                            "在终端中 cd 到此目录",
                            ft.Icons.TERMINAL,
                            lambda target=p: (
                                setattr(self, "_ssh_pinned_bottom", True),
                                tab.ssh_session.send_line(f"cd {shlex.quote(target)}"),  # type: ignore[union-attr]
                                self._reclaim_terminal_focus(delay=0.02),
                            ),
                            False,
                        )
                    )
            else:
                specs.append(("查看 / 在线编辑", ft.Icons.EDIT_NOTE, lambda target=p: self._preview_remote_file(tab, target), False))
                specs.append(("下载到本地...", ft.Icons.DOWNLOAD, lambda item=ent: self._download_remote_file(tab, item), False))
            specs.extend(
                [
                    None,
                    ("重命名...", ft.Icons.DRIVE_FILE_RENAME_OUTLINE, lambda item=ent: self._prompt_rename_remote(tab, item), False),
                    ("修改权限 (chmod)...", ft.Icons.LOCK_OUTLINE, lambda item=ent: self._prompt_chmod_remote(tab, item), False),
                    ("复制完整路径", ft.Icons.COPY, lambda target=p: self._copy_text(target, f"已复制路径: {target}"), False),
                    None,
                    ("删除文件夹..." if is_d else "删除文件...", ft.Icons.DELETE_OUTLINE, lambda item=ent: self._confirm_delete_remote(tab, item), True),
                ]
            )
            return specs

        def _blank_menu_specs() -> list[Optional[tuple[str, Any, Callable[[], None], bool]]]:
            specs: list[Optional[tuple[str, Any, Callable[[], None], bool]]] = [
                ("刷新当前目录", ft.Icons.REFRESH, lambda: self._load_remote_dir_async(tab, tab.remote_cwd or default_root, force_network=True), False),
                ("返回上级目录", ft.Icons.ARROW_UPWARD, _go_up, False),
                None,
                ("新建文件夹...", ft.Icons.CREATE_NEW_FOLDER_OUTLINED, lambda: self._prompt_create_remote(tab, is_dir=True), False),
                ("新建空文件...", ft.Icons.NOTE_ADD_OUTLINED, lambda: self._prompt_create_remote(tab, is_dir=False), False),
                ("上传本地文件...", ft.Icons.UPLOAD_FILE, lambda: self._upload_to_remote_dir(tab), False),
            ]
            if tab.protocol == "ssh" and tab.ssh_session and tab.ssh_session.is_running and cur_cwd:
                specs.extend(
                    [
                        None,
                        (
                            "终端 cd 到当前目录",
                            ft.Icons.TERMINAL,
                            lambda target=cur_cwd: (
                                setattr(self, "_ssh_pinned_bottom", True),
                                tab.ssh_session.send_line(f"cd {shlex.quote(target)}"),  # type: ignore[union-attr]
                                self._reclaim_terminal_focus(delay=0.02),
                            ),
                            False,
                        ),
                    ]
                )
            return specs

        entries_col = ft.Column(spacing=2, scroll=ft.ScrollMode.AUTO, expand=True)
        self._file_entries_col = entries_col

        def _populate_entries_col() -> int:
            cur_kw = (tab.file_filter or "").strip().lower()
            vis = [
                ent
                for ent in tab.remote_entries
                if (tab.show_hidden_files or not ent["name"].startswith("."))
                and (not cur_kw or cur_kw in ent["name"].lower())
            ]
            entries_col.controls.clear()
            if not vis:
                entries_col.scroll = None
                empty_title = "正在加载远程目录..." if tab.file_loading else ("无匹配文件" if tab.remote_entries else "目录为空或尚未加载")
                empty_hint = "右键点击此处可新建文件/文件夹或上传本地文件，也可点击右上角刷新"
                entries_col.controls.append(
                    empty_state_box(ft.Icons.FOLDER_OUTLINED, empty_title, empty_hint, expand=True)
                )
                return 0
            entries_col.scroll = ft.ScrollMode.AUTO
            for ent in vis:
                is_d = bool(ent["is_dir"])
                perms = str(ent.get("permissions") or "")
                mtime = str(ent.get("mtime") or "")
                meta_txt = (mtime if is_d else f"{_human_size(ent['size'])}  {mtime}").strip()

                row_card = ft.Container(
                    padding=ft.Padding.symmetric(horizontal=7, vertical=4),
                    border_radius=6,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    ink=True,
                    tooltip=f"{ent['path']}  [{perms}]  (右键打开操作菜单)",
                    on_click=(
                        (lambda _, p=ent["path"], tb=tab: self._load_remote_dir_async(tb, p))
                        if is_d
                        else (lambda _, p=ent["path"], tb=tab: self._preview_remote_file(tb, p))
                    ),
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.FOLDER_ROUNDED if is_d else (ft.Icons.LINK if ent.get("is_link") else ft.Icons.DESCRIPTION_OUTLINED),
                                size=15,
                                color=ft.Colors.AMBER if is_d else ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Column(
                                [
                                    ft.Text(ent["name"], size=11.5, weight=ft.FontWeight.W_500 if is_d else ft.FontWeight.W_400, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(
                                        f"{perms}  {meta_txt}".strip(),
                                        size=9.5,
                                        font_family=MONO_FONT_FAMILY,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                                spacing=0,
                                tight=True,
                                expand=True,
                            ),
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
                                        tooltip="下载到本地",
                                        on_click=lambda _, e_it=ent, tb=tab: self._download_remote_file(tb, e_it),
                                    )
                                ]
                            ),
                            ft.GestureDetector(
                                on_tap_down=lambda ev, e_it=ent: self._show_context_menu(
                                    ev.global_position.x, ev.global_position.y, _entry_menu_specs(e_it)
                                ),
                                content=ft.Container(
                                    width=22,
                                    height=22,
                                    border_radius=4,
                                    alignment=ft.Alignment.CENTER,
                                    tooltip="更多操作",
                                    content=ft.Icon(ft.Icons.MORE_HORIZ, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                                ),
                            ),
                        ],
                        spacing=5,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
                entries_col.controls.append(
                    ft.GestureDetector(
                        on_secondary_tap_down=lambda ev, e_it=ent: self._show_context_menu(
                            ev.global_position.x, ev.global_position.y, _entry_menu_specs(e_it)
                        ),
                        content=row_card,
                    )
                )
            return len(vis)

        vis_cnt = _populate_entries_col()
        entries_col.data = _populate_entries_col

        body_area = ft.GestureDetector(
            on_secondary_tap_down=lambda ev: self._show_context_menu(
                ev.global_position.x, ev.global_position.y, _blank_menu_specs()
            ),
            expand=True,
            content=ft.Container(content=entries_col, expand=True),
        )

        self._file_count_txt = ft.Text(
            f"共 {vis_cnt} 项"
            + (f"（已过滤，总计 {len(tab.remote_entries)} 项）" if vis_cnt != len(tab.remote_entries) else "")
            + (" · 正在同步..." if tab.file_loading else ""),
            size=10.5,
            color=ft.Colors.ON_SURFACE_VARIANT,
            expand=True,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        status_footer = ft.Row(
            [
                self._file_count_txt,
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                    border_radius=4,
                    bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY) if tab.show_hidden_files else ft.Colors.SURFACE_CONTAINER_HIGH,
                    ink=True,
                    tooltip="显示 / 隐藏以 . 开头的隐藏文件",
                    on_click=_toggle_hidden,
                    content=ft.Text(
                        "显示隐藏" if tab.show_hidden_files else "不含隐藏",
                        size=10,
                        color=ft.Colors.PRIMARY if tab.show_hidden_files else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        top_controls: list[ft.Control] = [
            ft.Row(
                [
                    path_tf,
                    ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=15, width=28, height=28, padding=0, tooltip="上级目录", on_click=_go_up),
                    ft.IconButton(
                        icon=ft.Icons.REFRESH,
                        icon_size=15,
                        width=28,
                        height=28,
                        padding=0,
                        tooltip="刷新目录",
                        on_click=lambda _, tb=tab: self._load_remote_dir_async(tb, path_tf.value or default_root, force_network=True),
                    ),
                ],
                spacing=3,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Row(
                [
                    ft.Row(crumbs, spacing=2, scroll=ft.ScrollMode.AUTO, expand=True) if crumbs else ft.Container(expand=True),
                    filter_tf,
                    ft.IconButton(
                        icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                        icon_size=15,
                        width=27,
                        height=27,
                        padding=0,
                        tooltip="新建文件夹",
                        on_click=lambda _, tb=tab: self._prompt_create_remote(tb, is_dir=True),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.NOTE_ADD_OUTLINED,
                        icon_size=15,
                        width=27,
                        height=27,
                        padding=0,
                        tooltip="新建文件",
                        on_click=lambda _, tb=tab: self._prompt_create_remote(tb, is_dir=False),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.UPLOAD_FILE,
                        icon_size=15,
                        width=27,
                        height=27,
                        padding=0,
                        tooltip="上传本地文件到当前目录",
                        on_click=lambda _, tb=tab: self._upload_to_remote_dir(tb),
                    ),
                ],
                spacing=3,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]
        if tab.file_loading:
            top_controls.append(ft.ProgressBar(height=2, border_radius=1))

        return workspace_panel(
            ft.Column(
                [
                    *top_controls,
                    body_area,
                    status_footer,
                ],
                spacing=5,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=8,
        )

    def _on_filter_remote_files(self, tab: RemoteTabEntry, keyword: str) -> None:
        tab.file_filter = keyword
        col = self._file_entries_col
        repop = getattr(col, "data", None) if col is not None else None
        if col is not None and callable(repop):
            cnt = repop()
            if self._file_count_txt is not None:
                self._file_count_txt.value = (
                    f"共 {cnt} 项"
                    + (f"（已过滤，总计 {len(tab.remote_entries)} 项）" if cnt != len(tab.remote_entries) else "")
                    + (" · 正在同步..." if tab.file_loading else "")
                )
                if not self._is_mock_page() and is_control_mounted(self._file_count_txt):
                    self._file_count_txt.update()
            if not self._is_mock_page() and is_control_mounted(col):
                col.update()
            return
        self._refresh_file_browser_only(tab)

    def _load_remote_dir_async(self, tab: RemoteTabEntry, remote_dir: str, *, force_network: bool = False) -> None:
        target = (remote_dir or ("/" if tab.protocol == "ftp" else "~")).strip()
        # 1) 命中目录缓存时 0ms 瞬时切换展示，同时后台静默校验最新列表
        cached = tab.dir_cache.get(target)
        if cached is not None and not force_network:
            tab.remote_cwd = target
            tab.remote_entries = list(cached)
            tab.file_loading = True
            self._refresh_file_browser_only(tab)
        else:
            tab.file_loading = True
            self._refresh_file_browser_only(tab)

        ops = self._remote_fs_ops(tab)

        def _worker() -> None:
            try:
                res = ops.list_dir(target)
                resolved = res["cwd"]
                entries = res["entries"]
                tab.remote_cwd = resolved
                tab.remote_entries = entries
                if len(tab.dir_cache) > 64:
                    tab.dir_cache.clear()
                tab.dir_cache[resolved] = list(entries)
                tab.dir_cache[target] = list(entries)
                tab.file_loading = False
                self._run_on_ui(lambda: self._refresh_file_browser_only(tab))
            except Exception as exc:
                tab.file_loading = False
                self._run_on_ui(
                    lambda m=str(exc): (
                        self._refresh_file_browser_only(tab),
                        self._snack(f"读取目录失败: {m}", error=True),
                    )
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _preview_remote_file(self, tab: RemoteTabEntry, remote_path: str) -> None:
        ops = self._remote_fs_ops(tab)

        def _worker() -> None:
            try:
                txt = ops.read_text(remote_path)

                def _show() -> None:
                    editor_tf = workspace_text_field(
                        value=txt,
                        multiline=True,
                        read_only=False,
                        expand=True,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
                    )

                    def _save_remote(_=None) -> None:
                        new_content = editor_tf.value if editor_tf.value is not None else ""

                        def _save_worker() -> None:
                            try:
                                nbytes = ops.write_text(remote_path, new_content)
                                tab.dir_cache.pop(tab.remote_cwd, None)
                                self._run_on_ui(
                                    lambda nb=nbytes: (
                                        self._pop_modal_dialog(dlg),
                                        self._snack(f"已保存到远程文件 ({_human_size(nb)})"),
                                        self._load_remote_dir_async(tab, tab.remote_cwd, force_network=True),
                                    )
                                )
                            except Exception as exc:
                                self._run_on_ui(lambda m=str(exc): self._snack(f"保存失败: {m}", error=True))

                        threading.Thread(target=_save_worker, daemon=True).start()

                    dlg = ft.AlertDialog(
                        title=ft.Text(f"查看 / 编辑 — {posixpath.basename(remote_path)}", size=14, weight=ft.FontWeight.W_600),
                        content=ft.Container(
                            width=680,
                            height=450,
                            content=ft.Column(
                                [
                                    ft.Text(remote_path, size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                                    editor_tf,
                                ],
                                spacing=6,
                                expand=True,
                            ),
                        ),
                        actions=[
                            ft.TextButton("复制全文", on_click=lambda _: self._copy_text(editor_tf.value or "")),
                            ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                            ft.FilledButton("保存到远程", icon=ft.Icons.SAVE, on_click=_save_remote),
                        ],
                    )
                    self._show_modal_dialog(dlg)

                self._run_on_ui(_show)
            except Exception as exc:
                self._run_on_ui(lambda m=str(exc): self._snack(f"读取远程文件失败: {m}", error=True))

        threading.Thread(target=_worker, daemon=True).start()

    def _prompt_create_remote(self, tab: RemoteTabEntry, *, is_dir: bool) -> None:
        name_tf = workspace_text_field(
            label="文件夹名称" if is_dir else "文件名称",
            hint_text="如 logs 或 config.yaml",
            autofocus=True,
        )
        ops = self._remote_fs_ops(tab)

        def _do_create(_=None) -> None:
            nm = (name_tf.value or "").strip().strip("/")
            if not nm:
                return
            base = (tab.remote_cwd or "/").rstrip("/")
            full_p = f"{base}/{nm}" if base else f"/{nm}"

            def _w() -> None:
                try:
                    if is_dir:
                        ops.mkdir(full_p)
                    else:
                        ops.touch(full_p)
                    tab.dir_cache.pop(tab.remote_cwd, None)
                    self._run_on_ui(
                        lambda: (
                            self._pop_modal_dialog(dlg),
                            self._snack(f"已创建: {nm}"),
                            self._load_remote_dir_async(tab, tab.remote_cwd, force_network=True),
                        )
                    )
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"创建失败: {m}", error=True))

            threading.Thread(target=_w, daemon=True).start()

        name_tf.on_submit = _do_create
        dlg = ft.AlertDialog(
            title=ft.Text("新建远程文件夹" if is_dir else "新建远程空文件", size=15),
            content=ft.Container(width=360, content=name_tf),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("创建", on_click=_do_create),
            ],
        )
        self._show_modal_dialog(dlg)

    def _prompt_rename_remote(self, tab: RemoteTabEntry, ent: dict[str, Any]) -> None:
        name_tf = workspace_text_field(label="新名称", value=ent["name"], autofocus=True)
        ops = self._remote_fs_ops(tab)

        def _do_rename(_=None) -> None:
            nm = (name_tf.value or "").strip().strip("/")
            if not nm or nm == ent["name"]:
                self._pop_modal_dialog(dlg)
                return
            parent = posixpath.dirname(ent["path"].rstrip("/"))
            new_p = f"{parent}/{nm}" if parent and parent != "/" else f"/{nm}"

            def _w() -> None:
                try:
                    ops.rename(ent["path"], new_p)
                    tab.dir_cache.pop(tab.remote_cwd, None)
                    self._run_on_ui(
                        lambda: (
                            self._pop_modal_dialog(dlg),
                            self._snack(f"已重命名为: {nm}"),
                            self._load_remote_dir_async(tab, tab.remote_cwd, force_network=True),
                        )
                    )
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"重命名失败: {m}", error=True))

            threading.Thread(target=_w, daemon=True).start()

        name_tf.on_submit = _do_rename
        dlg = ft.AlertDialog(
            title=ft.Text(f"重命名 — {ent['name']}", size=15),
            content=ft.Container(width=360, content=name_tf),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("确定", on_click=_do_rename),
            ],
        )
        self._show_modal_dialog(dlg)

    def _prompt_chmod_remote(self, tab: RemoteTabEntry, ent: dict[str, Any]) -> None:
        default_mode = "755" if ent.get("is_dir") else "644"
        mode_tf = workspace_text_field(label="八进制权限 (如 755 / 644 / 600)", value=default_mode, autofocus=True)
        ops = self._remote_fs_ops(tab)

        def _set_preset(val: str) -> None:
            mode_tf.value = val
            if not self._is_mock_page() and is_control_mounted(mode_tf):
                mode_tf.update()

        def _do_chmod(_=None) -> None:
            mv = (mode_tf.value or "").strip()
            if not mv:
                return

            def _w() -> None:
                try:
                    ops.chmod(ent["path"], mv)
                    tab.dir_cache.pop(tab.remote_cwd, None)
                    self._run_on_ui(
                        lambda: (
                            self._pop_modal_dialog(dlg),
                            self._snack(f"已修改权限为 {mv}"),
                            self._load_remote_dir_async(tab, tab.remote_cwd, force_network=True),
                        )
                    )
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"修改权限失败: {m}", error=True))

            threading.Thread(target=_w, daemon=True).start()

        mode_tf.on_submit = _do_chmod
        presets = ft.Row(
            [
                ft.OutlinedButton("755 (可执行/目录)", on_click=lambda _: _set_preset("755")),
                ft.OutlinedButton("644 (普通文件)", on_click=lambda _: _set_preset("644")),
                ft.OutlinedButton("600 (仅所有者)", on_click=lambda _: _set_preset("600")),
            ],
            spacing=6,
            wrap=True,
        )
        dlg = ft.AlertDialog(
            title=ft.Text(f"修改权限 — {ent['name']}", size=15),
            content=ft.Container(
                width=400,
                content=ft.Column(
                    [
                        ft.Text(f"当前权限: {ent.get('permissions', '-')}", size=12, font_family=MONO_FONT_FAMILY),
                        mode_tf,
                        presets,
                    ],
                    spacing=8,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("应用", on_click=_do_chmod),
            ],
        )
        self._show_modal_dialog(dlg)

    def _confirm_delete_remote(self, tab: RemoteTabEntry, ent: dict[str, Any]) -> None:
        is_d = bool(ent.get("is_dir"))
        ops = self._remote_fs_ops(tab)

        def _do_del(_=None) -> None:
            def _w() -> None:
                try:
                    ops.delete(ent["path"], is_dir=is_d)
                    tab.dir_cache.pop(tab.remote_cwd, None)
                    self._run_on_ui(
                        lambda: (
                            self._pop_modal_dialog(dlg),
                            self._snack(f"已删除: {ent['name']}"),
                            self._load_remote_dir_async(tab, tab.remote_cwd, force_network=True),
                        )
                    )
                except Exception as exc:
                    self._run_on_ui(lambda m=str(exc): self._snack(f"删除失败: {m}", error=True))

            threading.Thread(target=_w, daemon=True).start()

        dlg = ft.AlertDialog(
            title=ft.Text("确认删除远程文件夹" if is_d else "确认删除远程文件", size=15),
            content=ft.Container(
                width=380,
                content=ft.Text(
                    f"确定要永久删除 {'文件夹及其所有子内容' if is_d else '文件'} 「{ent['path']}」吗？此操作不可撤销。",
                    size=12.5,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("确认删除", style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR), on_click=_do_del),
            ],
        )
        self._show_modal_dialog(dlg)

    def _download_remote_file(self, tab: RemoteTabEntry, ent: dict[str, Any]) -> None:
        if self._is_mock_page():
            return
        ops = self._remote_fs_ops(tab)

        async def _pick_and_dl() -> None:
            dst_str = await save_file(self._page, dialog_title="保存远程文件", file_name=ent["name"])
            if not dst_str:
                return
            self._snack(f"正在流式下载 {ent['name']}...")
            try:
                nbytes = await asyncio.to_thread(ops.download, ent["path"], Path(dst_str))
                self._snack(f"下载完成 ({_human_size(nbytes)})")
                reveal_in_file_manager(Path(dst_str))
            except Exception as exc:
                self._snack(f"下载失败: {exc}", error=True)

        self._page.run_task(_pick_and_dl)

    def _upload_to_remote_dir(self, tab: RemoteTabEntry) -> None:
        if self._is_mock_page():
            return
        ops = self._remote_fs_ops(tab)

        async def _pick_and_ul() -> None:
            picked = await pick_files(self._page, dialog_title="选择要上传的本地文件")
            if not picked:
                return
            local_p = Path(picked[0].path)
            base = (tab.remote_cwd or ("/" if tab.protocol == "ftp" else "~")).rstrip("/")
            remote_dst = f"{base}/{local_p.name}" if base else f"/{local_p.name}"
            self._snack(f"正在流式上传 {local_p.name}...")
            try:
                nbytes = await asyncio.to_thread(ops.upload, local_p, remote_dst)
                tab.dir_cache.pop(tab.remote_cwd, None)
                self._snack(f"上传成功 ({_human_size(nbytes)})")
                self._load_remote_dir_async(tab, tab.remote_cwd or base or "/", force_network=True)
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
        self._reclaim_terminal_focus(delay=0.04)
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
                _menu_item(
                    "Ctrl + Alt + Del (解锁/安全菜单)",
                    icon=ft.Icons.SECURITY,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Delete"]]),
                ),
                _menu_item(
                    "Alt + Tab (切换远程窗口)",
                    icon=ft.Icons.SWAP_HORIZ,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Tab"]]),
                ),
                _menu_item(
                    "Win / Super 键 (远程开始菜单)",
                    icon=ft.Icons.WINDOW,
                    on_click=lambda _, v=vnc: v.tap_key(X11_KEYSYMS["Super_L"]),
                ),
                _menu_item(
                    "Ctrl + Shift + Esc (任务管理器)",
                    icon=ft.Icons.MONITOR_HEART_OUTLINED,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], X11_KEYSYMS["Shift_L"], X11_KEYSYMS["Escape"]]),
                ),
                _menu_item(
                    "Alt + F4 (关闭远程当前窗口)",
                    icon=ft.Icons.CLOSE,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Alt_L"], X11_KEYSYMS["F4"]]),
                ),
                _menu_item(
                    "远程复制 Ctrl + C",
                    icon=ft.Icons.COPY,
                    on_click=lambda _, v=vnc: v.send_combo([X11_KEYSYMS["Control_L"], ord("c")]),
                ),
                _menu_item(
                    "同步本机剪贴板并粘贴 (Ctrl+Shift+V)",
                    icon=ft.Icons.CONTENT_PASTE_GO,
                    on_click=lambda _, v=vnc: self._push_local_clipboard_to_vnc(v, also_paste=True),
                ),
                _menu_item(
                    "拉取远程剪贴板到本机",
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
            self._active_local_tf = None
            self._local_input_focused = False
            self._sync_local_tf_focus_gates(update_controls=True)
            self._reclaim_terminal_focus()
            if not tab.vnc_interactive or not vnc.is_running or e.local_position is None:
                return
            x, y = _map_coords(e.local_position.x, e.local_position.y)
            last_ptr[0], last_ptr[1] = x, y
            vnc.click_at(x, y, button=1)

        def _on_right_tap(e: ft.TapEvent) -> None:
            self._active_local_tf = None
            self._local_input_focused = False
            self._sync_local_tf_focus_gates(update_controls=True)
            self._reclaim_terminal_focus()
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

        vnc_top_guard, vnc_bottom_trap = self._build_focus_trap_strip()
        return ft.Column([ctrl_bar, vnc_top_guard, canvas_gesture, vnc_bottom_trap], spacing=4, expand=True)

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

    # 5) IPMI / Redfish BMC 带外管理工作台标签页（电源 / 传感器 / SEL 日志 / SOL 串口终端）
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
                    ft.Row([f_tabs, ft.Container(expand=True), q_tf], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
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

    # 6) Serial 串口交互终端与 HEX/ASCII 协议调试标签页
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
                status_pill(sess.status_text, tone=conn_tone),
                mode_tabs,
                raw_chip,
                dtr_sw,
                rts_sw,
                ft.Container(expand=True),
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
            wrap=True,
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
                        hex_sw,
                        echo_sw,
                        ft.Container(expand=True),
                        ft.Text("定时循环 (ms)", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                        ms_tf,
                        ft.OutlinedButton(
                            "停止循环" if sess.cyclic_active else "循环发送",
                            icon=ft.Icons.STOP if sess.cyclic_active else ft.Icons.REPEAT,
                            on_click=_toggle_cyclic,
                        ),
                    ],
                    spacing=8,
                    wrap=True,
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

    # ── 外部原生客户端兜底拉起 ──

    def _launch_external_client(self, host: dict[str, Any]) -> None:
        proto = host.get("protocol", "ssh")

        def _worker() -> None:
            if proto == "ssh":
                ok, msg = self.service.launch_ssh_terminal(host, preferred_terminal=self._terminal_pref)
            elif proto == "rdp":
                ok, msg = self.service.launch_rdp(host)
            elif proto == "ipmi":
                ok, msg = self.service.launch_bmc_web(host)
            else:
                ok, msg = self.service.launch_vnc(host)
            self._run_on_ui(lambda: self._snack(msg, error=not ok))

        threading.Thread(target=_worker, daemon=True).start()

    # ── 探活、导入导出、CRUD 对话框与 SSH 隧道面板 ──

    def _probe_single(self, host: dict[str, Any]) -> None:
        def _worker() -> None:
            res = self.service.probe_host_item(host)
            self._probe_results[host["id"]] = res
            tr = f" · {res['transport'].upper()}" if res.get("transport") else ""
            msg = f"{host['name']} 在线 ({res['latency_ms']} ms{tr})" if res["reachable"] else f"{host['name']} 不可达: {res['error']}"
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
        ftp_opts = h.get("ftp_options") or {}
        ipmi_opts = h.get("ipmi_options") or {}
        serial_opts = h.get("serial_options") or {}

        proto_dd = workspace_dropdown(
            label="协议",
            value=proto_val,
            width=136,
            options=[
                ft.dropdown.Option("ssh", "SSH"),
                ft.dropdown.Option("ftp", "FTP / FTPS"),
                ft.dropdown.Option("vnc", "VNC"),
                ft.dropdown.Option("rdp", "RDP"),
                ft.dropdown.Option("ipmi", "IPMI / BMC"),
                ft.dropdown.Option("serial", "串口 / Serial"),
            ],
        )
        name_tf = workspace_text_field(label="显示名称", value=h.get("name", ""), expand=True)
        group_tf = workspace_text_field(label="分组", value=h.get("group", "默认"), width=125)
        host_tf = workspace_text_field(
            label="串口设备路径（如 /dev/cu.usbserial-* / COM3）" if proto_val == "serial" else "主机地址 / IP",
            value=h.get("host", ""),
            expand=True,
        )
        port_tf = workspace_text_field(
            label="波特率" if proto_val == "serial" else "端口",
            value=str(h.get("port", DEFAULT_PORTS.get(proto_val, 22))),
            width=105,
        )
        user_tf = workspace_text_field(label="用户名", value=h.get("username", ""), expand=True)
        pwd_tf = workspace_text_field(
            label="密码（本地加密保存）",
            value=h.get("password", ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )
        auth_row = ft.Row([user_tf, pwd_tf], spacing=8, visible=(proto_val != "serial"))

        key_tf = workspace_text_field(label="私钥路径（如 ~/.ssh/id_ed25519）", value=h.get("key_path", ""), width=float("inf"))
        jump_tf = workspace_text_field(label="ProxyJump 跳板机（可选）", value=h.get("proxy_jump", ""), width=float("inf"))
        extra_tf = workspace_text_field(label="附加 SSH 参数（可选，如 -A）", value=h.get("extra_args", ""), width=float("inf"))
        ssh_box = ft.Column([key_tf, jump_tf, extra_tf], spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH, visible=(proto_val == "ssh"))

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
        ftp_init_dir_tf = workspace_text_field(label="初始远程目录", value=str(ftp_opts.get("initial_dir") or "/"), expand=True)
        ftp_enc_dd = workspace_dropdown(
            label="文件名编码",
            value=str(ftp_opts.get("encoding") or "auto"),
            width=165,
            options=[
                ft.dropdown.Option("auto", "自动 (UTF-8 / GBK)"),
                ft.dropdown.Option("utf-8", "UTF-8"),
                ft.dropdown.Option("gbk", "GBK / GB18030"),
            ],
        )
        ftp_pasv_cb = ft.Checkbox(label="被动模式 (PASV)", value=bool(ftp_opts.get("passive", True)))
        ftp_tls_cb = ft.Checkbox(label="显式 TLS 加密 (FTPS)", value=bool(ftp_opts.get("tls", False)))
        ftp_box = ft.Column(
            [
                ft.Row([ftp_init_dir_tf, ftp_enc_dd], spacing=8),
                ft.Row([ftp_pasv_cb, ftp_tls_cb], spacing=12),
            ],
            spacing=8,
            visible=(proto_val == "ftp"),
        )
        ipmi_tr_dd = workspace_dropdown(
            label="传输引擎",
            value=str(ipmi_opts.get("transport") or "auto"),
            width=182,
            options=[
                ft.dropdown.Option("auto", "自动 (IPMI / Redfish)"),
                ft.dropdown.Option("ipmi2", "IPMI 2.0 (UDP)"),
                ft.dropdown.Option("redfish", "Redfish (HTTPS)"),
            ],
        )
        ipmi_suite_dd = workspace_dropdown(
            label="加密套件",
            value=str(ipmi_opts.get("cipher_suite") or "auto"),
            width=174,
            options=[
                ft.dropdown.Option("auto", "自动协商 (17 / 3)"),
                ft.dropdown.Option("17", "Suite 17 (SHA256)"),
                ft.dropdown.Option("3", "Suite 3 (SHA1)"),
                ft.dropdown.Option("1", "Suite 1 (无加密)"),
            ],
        )
        ipmi_priv_dd = workspace_dropdown(
            label="权限级别",
            value=str(ipmi_opts.get("privilege") or "admin"),
            width=138,
            options=[
                ft.dropdown.Option("admin", "管理员 (Admin)"),
                ft.dropdown.Option("operator", "操作员 (Oper)"),
                ft.dropdown.Option("user", "只读 (User)"),
            ],
        )
        ipmi_rf_port_tf = workspace_text_field(
            label="Redfish 端口",
            value=str(ipmi_opts.get("redfish_port") or 443),
            width=120,
        )
        ipmi_web_tf = workspace_text_field(
            label="BMC Web / KVM 地址（可选，默认 https://<IP>）",
            value=str(ipmi_opts.get("web_url") or ""),
            expand=True,
        )
        ipmi_tls_sw = workspace_switch(
            label="校验 Redfish HTTPS 证书（自签名 BMC 建议关闭）",
            value=bool(ipmi_opts.get("verify_tls", False)),
        )
        ipmi_box = ft.Column(
            [
                ft.Row([ipmi_tr_dd, ipmi_suite_dd, ipmi_priv_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([ipmi_rf_port_tf, ipmi_web_tf], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ipmi_tls_sw,
            ],
            spacing=8,
            visible=(proto_val == "ipmi"),
        )

        def _build_port_options(ports_list: list[dict[str, Any]]) -> list[ft.dropdown.Option]:
            if not ports_list:
                return [ft.dropdown.Option("", "未检测到已插入的串口设备（可手动输入路径）")]
            return [
                ft.dropdown.Option(p["device"], f"{p['name']} — {p['description']}")
                for p in ports_list
            ]

        detected_ports = list_serial_ports() if proto_val == "serial" else []
        serial_pick_dd = workspace_dropdown(
            label="快速选择本机已检测串口",
            value=h.get("host", "") if any(p["device"] == h.get("host", "") for p in detected_ports) else "",
            expand=True,
            options=_build_port_options(detected_ports),
        )

        def _on_pick_serial_port(_) -> None:
            dev = str(serial_pick_dd.value or "").strip()
            if dev:
                host_tf.value = dev
                if not (name_tf.value or "").strip():
                    name_tf.value = Path(dev).name if "/" in dev else dev
                if not self._is_mock_page():
                    self._page.update()

        serial_pick_dd.on_select = _on_pick_serial_port

        def _rescan_serial_ports(_=None) -> None:
            found = list_serial_ports()
            serial_pick_dd.options = _build_port_options(found)
            if found and not (host_tf.value or "").strip():
                serial_pick_dd.value = found[0]["device"]
                host_tf.value = found[0]["device"]
                if not (name_tf.value or "").strip():
                    name_tf.value = found[0]["name"]
            if not self._is_mock_page():
                self._page.update()
            self._snack(f"已扫描到 {len(found)} 个串口设备" if found else "未检测到串口设备，可手动填写设备路径")

        serial_baud_dd = workspace_dropdown(
            label="波特率",
            value=str(serial_opts.get("baudrate") or (h.get("port") if proto_val == "serial" else 115200)),
            width=128,
            options=[ft.dropdown.Option(str(b), f"{b}") for b in STANDARD_BAUDRATES],
            on_select=lambda e: (setattr(port_tf, "value", str(e.control.value or "115200")), not self._is_mock_page() and self._page.update()),
        )
        serial_bs_dd = workspace_dropdown(
            label="数据位",
            value=str(serial_opts.get("bytesize") or 8),
            width=96,
            options=[ft.dropdown.Option(str(x), f"{x} bit") for x in (8, 7, 6, 5)],
        )
        serial_par_dd = workspace_dropdown(
            label="校验位",
            value=str(serial_opts.get("parity") or "N"),
            width=136,
            options=[ft.dropdown.Option(k, v) for k, v in PARITY_LABELS.items()],
        )
        serial_sb_dd = workspace_dropdown(
            label="停止位",
            value=str(serial_opts.get("stopbits") or 1),
            width=118,
            options=[ft.dropdown.Option("1", "1 bit"), ft.dropdown.Option("2", "2 bit")],
        )
        serial_flow_dd = workspace_dropdown(
            label="流控",
            value=str(serial_opts.get("flow_control") or "none"),
            width=176,
            options=[ft.dropdown.Option(k, v) for k, v in FLOW_LABELS.items()],
        )
        serial_eol_dd = workspace_dropdown(
            label="默认行尾符",
            value=str(serial_opts.get("line_ending") or "crlf"),
            width=162,
            options=[ft.dropdown.Option(k, v[1]) for k, v in LINE_ENDINGS.items()],
        )
        serial_enc_dd = workspace_dropdown(
            label="字符编码",
            value=str(serial_opts.get("encoding") or "utf-8"),
            width=148,
            options=[
                ft.dropdown.Option("utf-8", "UTF-8"),
                ft.dropdown.Option("gbk", "GBK"),
                ft.dropdown.Option("ascii", "ASCII"),
            ],
        )
        serial_box = ft.Column(
            [
                ft.Row(
                    [serial_pick_dd, ft.OutlinedButton("扫描串口", icon=ft.Icons.USB, on_click=_rescan_serial_ports)],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row([serial_baud_dd, serial_bs_dd, serial_par_dd, serial_sb_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([serial_flow_dd, serial_eol_dd, serial_enc_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ],
            spacing=8,
            visible=(proto_val == "serial"),
        )
        notes_tf = workspace_text_field(label="备注说明", value=h.get("notes", ""), width=float("inf"))

        def _on_proto_change(_) -> None:
            p = proto_dd.value or "ssh"
            if port_tf.value in ("22", "21", "3389", "5900", "623", "115200", ""):
                port_tf.value = str(DEFAULT_PORTS.get(p, 22))
            host_tf.label = "串口设备路径（如 /dev/cu.usbserial-* / COM3）" if p == "serial" else "主机地址 / IP"
            port_tf.label = "波特率" if p == "serial" else "端口"
            auth_row.visible = (p != "serial")
            ssh_box.visible = (p == "ssh")
            ftp_box.visible = (p == "ftp")
            ipmi_box.visible = (p == "ipmi")
            serial_box.visible = (p == "serial")
            via_ssh_dd.visible = (p in ("vnc", "rdp"))
            rdp_box.visible = (p == "rdp")
            if p == "serial":
                found = list_serial_ports()
                serial_pick_dd.options = _build_port_options(found)
                if found and not (host_tf.value or "").strip():
                    serial_pick_dd.value = found[0]["device"]
                    host_tf.value = found[0]["device"]
            if not self._is_mock_page():
                self._page.update()

        proto_dd.on_select = _on_proto_change

        def _save(_) -> None:
            try:
                eff_proto = proto_dd.value or "ssh"
                eff_baud = int(port_tf.value or serial_baud_dd.value or 115200) if eff_proto == "serial" else int(serial_baud_dd.value or 115200)
                saved = self.service.save_host(
                    {
                        "id": h.get("id", ""),
                        "protocol": eff_proto,
                        "name": name_tf.value or "",
                        "group": group_tf.value or "默认",
                        "host": host_tf.value or "",
                        "port": eff_baud if eff_proto == "serial" else int(port_tf.value or DEFAULT_PORTS.get(eff_proto, 22)),
                        "username": user_tf.value or "",
                        "password": pwd_tf.value or "",
                        "key_path": key_tf.value or "",
                        "proxy_jump": jump_tf.value or "",
                        "extra_args": extra_tf.value or "",
                        "vnc_via_ssh_id": via_ssh_dd.value or "",
                        "ftp_options": {
                            "initial_dir": ftp_init_dir_tf.value or "/",
                            "encoding": ftp_enc_dd.value or "auto",
                            "passive": bool(ftp_pasv_cb.value),
                            "tls": bool(ftp_tls_cb.value),
                        },
                        "ipmi_options": {
                            "transport": ipmi_tr_dd.value or "auto",
                            "cipher_suite": ipmi_suite_dd.value or "auto",
                            "privilege": ipmi_priv_dd.value or "admin",
                            "redfish_port": int(ipmi_rf_port_tf.value or 443),
                            "verify_tls": bool(ipmi_tls_sw.value),
                            "web_url": ipmi_web_tf.value or "",
                        },
                        "serial_options": {
                            "baudrate": eff_baud,
                            "bytesize": int(serial_bs_dd.value or 8),
                            "parity": serial_par_dd.value or "N",
                            "stopbits": int(serial_sb_dd.value or 1),
                            "flow_control": serial_flow_dd.value or "none",
                            "line_ending": serial_eol_dd.value or "crlf",
                            "encoding": serial_enc_dd.value or "utf-8",
                            "local_echo": bool(serial_opts.get("local_echo", False)),
                            "hex_send": bool(serial_opts.get("hex_send", False)),
                            "dtr": bool(serial_opts.get("dtr", True)),
                            "rts": bool(serial_opts.get("rts", True)),
                        },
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
                self._pop_modal_dialog(dlg)
                self._refresh_hosts(update=True)
                self._snack(f"已保存主机：{saved['name']}")
            except Exception as ex:
                self._snack(f"保存失败：{ex}", error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("编辑远程主机" if is_edit else "新建远程主机"),
            content=ft.Container(
                width=520,
                content=ft.Column(
                    controls=[
                        ft.Row([proto_dd, name_tf, group_tf], spacing=8),
                        ft.Row([host_tf, port_tf], spacing=8),
                        auth_row,
                        ssh_box,
                        ftp_box,
                        ipmi_box,
                        serial_box,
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
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        self._show_modal_dialog(dlg)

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
                self._pop_modal_dialog(dlg)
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
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        self._show_modal_dialog(dlg)

    # ── 退出与零泄漏销毁 ──

    def get_keepalive_status(self) -> dict:
        try:
            tabs = self.hub.list_tabs() or []
        except Exception:
            tabs = []
        return {
            "active": bool(tabs),
            "status": "running" if tabs else "idle",
            "detail": f"{len(tabs)} 个连接会话" if tabs else "",
        }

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
        self._dismiss_context_menu(update=False)
        self._disposed = True
        self.hub.detach_view_notifier()
        if self._vnc_image is not None:
            self._vnc_image.src = ""
            self._vnc_image = None
        self._ssh_screen_txt = None
        self._ssh_span_pre = None
        self._ssh_span_cur = None
        self._ssh_span_post = None
        self._ssh_scroll_col = None
        self._term_kbd_listener = None
        self._stage_local_tfs.clear()
        self._active_local_tf = None
        self._ssh_status_pill = None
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
        self._local_input_focused = False
        self.on_back = None
        self.content = None
        gc.collect()
