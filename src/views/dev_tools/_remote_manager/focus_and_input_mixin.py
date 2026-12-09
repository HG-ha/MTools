# -*- coding: utf-8 -*-
"""远程工作台：终端焦点陷阱、沉浸全屏切换、剪贴板桥接、滚动锁定与键盘事件分发。"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional
import flet as ft
from constants import PADDING_MEDIUM
from services.ssh_pty_service import SshRemoteFileService, flet_key_event_to_pty_bytes
from services.vnc_rfb_service import X11_KEYSYMS, flet_key_event_to_vnc_keysyms
from utils.lifecycle import is_control_mounted
from .common import _menu_item


class RemoteFocusInputMixin:
    """远程工作台：终端焦点陷阱、沉浸全屏切换、剪贴板桥接、滚动锁定与键盘事件分发。"""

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
