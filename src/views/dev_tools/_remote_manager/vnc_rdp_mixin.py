# -*- coding: utf-8 -*-
"""远程工作台：VNC 实时远程桌面操控、截图保存、RDP 握手预检与外部客户端拉起。"""

from __future__ import annotations

from pathlib import Path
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
    workspace_menu_item,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from services.remote_session_hub import RemoteSessionHub, RemoteTabEntry
from services.vnc_rfb_service import X11_KEYSYMS, flet_key_event_to_vnc_keysyms
from ._compat import reveal_in_file_manager
from .common import _menu_item


class RemoteVncRdpMixin:
    """远程工作台：VNC 实时远程桌面操控、截图保存、RDP 握手预检与外部客户端拉起。"""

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
