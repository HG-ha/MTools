# -*- coding: utf-8 -*-
"""远程工作台：SSH 持久 PTY 交互终端、FTP/FTPS 面板与远程文件系统浏览/传输/权限管理。"""

from __future__ import annotations

import asyncio
from pathlib import Path
import posixpath
import shlex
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
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from services.ssh_pty_service import SshRemoteFileService, flet_key_event_to_pty_bytes
from utils.lifecycle import is_control_mounted
from ._compat import pick_files, save_file, reveal_in_file_manager
from .common import _human_size, _menu_item


class RemoteSshFtpSftpMixin:
    """远程工作台：SSH 持久 PTY 交互终端、FTP/FTPS 面板与远程文件系统浏览/传输/权限管理。"""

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
