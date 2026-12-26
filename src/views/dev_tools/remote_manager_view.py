# -*- coding: utf-8 -*-
"""软件内多标签远程工作台视图（SSH 持久 PTY 终端 + 远程文件浏览传输 / VNC 实时桌面操控 / RDP / IPMI / 串口）。"""

from __future__ import annotations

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
    workspace_menu_item,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from utils.lifecycle import close_dialog, is_control_mounted
from views.dev_tools._remote_manager.common import _PROTO_COLORS, _human_size, _menu_item
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from views.dev_tools._remote_manager.focus_and_input_mixin import RemoteFocusInputMixin
from views.dev_tools._remote_manager.session_tabs_mixin import RemoteSessionTabsMixin
from views.dev_tools._remote_manager.ssh_ftp_sftp_mixin import RemoteSshFtpSftpMixin
from views.dev_tools._remote_manager.vnc_rdp_mixin import RemoteVncRdpMixin
from views.dev_tools._remote_manager.ipmi_serial_mixin import RemoteIpmiSerialMixin
from views.dev_tools._remote_manager.dialogs_tunnels_mixin import RemoteDialogsTunnelsMixin


class RemoteManagerView(
    RemoteFocusInputMixin,
    RemoteSessionTabsMixin,
    RemoteSshFtpSftpMixin,
    RemoteVncRdpMixin,
    RemoteIpmiSerialMixin,
    RemoteDialogsTunnelsMixin,
    ft.Container,
):
    """对标 MobaXterm / Termius 的应用内多标签远程工作台。"""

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
        close_dialog(self._page)
        cb = getattr(dlg, "data", None) if dlg is not None else None
        if callable(cb):
            cb(None)
        elif self._modal_dialog_open > 0:
            self._modal_dialog_open = max(0, self._modal_dialog_open - 1)
            if self._modal_dialog_open == 0 and not self._disposed:
                self._sync_local_tf_focus_gates(update_controls=True)
                self._reclaim_terminal_focus(delay=0.03)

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
                ft.OutlinedButton(
                    "导入 SSH 配置",
                    icon=ft.Icons.FILE_OPEN_OUTLINED,
                    tooltip="从 ~/.ssh/config 或自定义 OpenSSH 配置文件可视化勾选导入主机",
                    on_click=self._on_import_ssh_config,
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
