# -*- coding: utf-8 -*-
"""Docker 容器与镜像管理面板视图（零新增依赖：自动探测 Docker/OrbStack/Colima + 内嵌 60Hz 交互式容器终端 + 进程 Top + 容器文件浏览传输）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import posixpath
import threading
import time
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FALLBACK, MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
    ResizableSplitColumn,
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.docker_panel_service import DockerPanelService
from services.ssh_pty_service import SshPtySession, flet_key_event_to_pty_bytes
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.lifecycle import is_control_mounted


def _human_bytes(n: int) -> str:
    val = float(max(0, n))
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{int(val)} B" if u == "B" else f"{val:.1f} {u}"
        val /= 1024.0
    return f"{val:.1f} GB"


class DockerPanelView(ft.Container):
    """本地容器启停、内嵌交互终端 (docker exec -it)、进程 Top、容器文件管理、环境变量透视与实时日志流面板。"""

    def __init__(
        self,
        page: ft.Page,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(
            expand=True,
            padding=ft.Padding.only(
                left=PADDING_MEDIUM,
                right=PADDING_MEDIUM,
                top=PADDING_MEDIUM,
                bottom=PADDING_MEDIUM,
            ),
        )
        self._page = page
        self.on_back = on_back
        self.service = DockerPanelService()

        self._disposed = False
        self._modal_open = 0
        self._left_tab = "containers"
        self._detail_tab = "overview"  # overview | terminal | processes | files | env | json
        self._auto_log = False
        self._engine_available = False
        self._containers: list[dict[str, Any]] = []
        self._images: list[dict[str, Any]] = []
        self._selected_id: Optional[str] = None
        self._selected_inspect: Optional[dict[str, Any]] = None
        self._inspect_cache: dict[str, dict[str, Any]] = {}
        self._raw_logs: str = ""
        self._left_visible: bool = True
        self._logs_visible: bool = True

        # 容器进程与文件浏览状态
        self._top_data: Optional[dict[str, Any]] = None
        self._container_cwd: str = "/"
        self._container_entries: list[dict[str, Any]] = []

        # 内嵌容器交互终端 (docker exec -it) 多标签状态
        self._exec_tabs: list[dict[str, Any]] = []
        self._active_exec_tab_id: Optional[str] = None
        self._exec_tab_seq: int = 0
        self._exec_all_closed_cid: Optional[str] = None
        self._exec_pty: Optional[SshPtySession] = None
        self._exec_cid: Optional[str] = None
        self._exec_shell: str = "auto"
        self._exec_tab_strip_box: Optional[ft.Container] = None
        self._exec_shell_dd: Optional[ft.Dropdown] = None
        self._exec_txt: Optional[ft.Text] = None
        self._exec_span_pre: Optional[ft.TextSpan] = None
        self._exec_span_cur: Optional[ft.TextSpan] = None
        self._exec_span_post: Optional[ft.TextSpan] = None
        self._exec_scroll_col: Optional[ft.Column] = None
        self._exec_pinned_bottom: bool = True
        self._exec_last_lines: int = 0
        self._exec_ui_pending: bool = False
        self._exec_selected_text: str = ""
        self._term_kbd_listener: Optional[ft.KeyboardListener] = None
        self._local_input_focused: bool = False
        self._active_local_tf: Optional[ft.TextField] = None
        self._local_tfs: list[ft.TextField] = []
        self._last_keydown_ts: float = 0.0
        self._last_keydown_key: str = ""
        self._last_mods: tuple[bool, bool, bool, bool] = (False, False, False, False)

        self._build_ui()
        if not self._is_mock_page():
            self._page.run_task(self._refresh_all_async)
            self._page.run_task(self._auto_log_loop)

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

    def _show_snack(self, text: str, *, error: bool = False) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2200,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str, tip: str = "已复制到剪贴板") -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack(tip)

    # ── 模态弹窗与终端焦点护栏 ──

    def _is_exec_raw_active(self) -> bool:
        return bool(
            not self._disposed
            and self._modal_open == 0
            and self._detail_tab == "terminal"
            and self._exec_pty is not None
            and self._exec_pty.is_running
        )

    def _sync_tf_focus_gates(self, *, update_controls: bool = False) -> None:
        gate = self._is_exec_raw_active()
        for tf in list(self._local_tfs):
            want = (not gate) or (tf is self._active_local_tf)
            if tf.can_request_focus != want:
                tf.can_request_focus = want
                if update_controls and not self._is_mock_page() and is_control_mounted(tf):
                    try:
                        tf.update()
                    except Exception:
                        pass

    def _bind_local_tf(self, tf: ft.TextField) -> ft.TextField:
        self._local_tfs.append(tf)
        tf.always_call_on_tap = True
        if self._is_exec_raw_active():
            tf.can_request_focus = False

        def _on_click(_e) -> None:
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

        def _on_focus(_e) -> None:
            self._active_local_tf = tf
            self._local_input_focused = True

        def _on_leave(_e) -> None:
            if self._active_local_tf is tf:
                self._active_local_tf = None
            self._local_input_focused = self._active_local_tf is not None
            self._sync_tf_focus_gates(update_controls=True)
            if not self._local_input_focused and self._is_exec_raw_active():
                self._reclaim_exec_focus()

        tf.on_click = _on_click
        tf.on_focus = _on_focus
        tf.on_blur = _on_leave
        tf.on_tap_outside = _on_leave
        return tf

    def _reclaim_exec_focus(self, *, delay: float = 0.0) -> None:
        if self._disposed or self._is_mock_page() or self._local_input_focused or not self._is_exec_raw_active():
            return

        async def _task() -> None:
            if delay > 0:
                await asyncio.sleep(delay)
            if self._disposed or self._local_input_focused or not self._is_exec_raw_active():
                return
            kl = self._term_kbd_listener
            if kl is not None and is_control_mounted(kl):
                try:
                    await kl.focus()
                except Exception:
                    pass

        try:
            self._page.run_task(_task)
        except Exception:
            pass

    def _on_exec_key_repeat(self, e: ft.KeyRepeatEvent) -> None:
        if not self._is_exec_raw_active() or self._local_input_focused:
            return
        key = str(getattr(e, "key", "") or "")
        if not key:
            return
        if time.monotonic() - self._last_keydown_ts < 0.012 and key == self._last_keydown_key:
            return
        ctrl, alt, shift, meta = self._last_mods
        raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
        if raw and self._exec_pty is not None:
            self._exec_pinned_bottom = True
            self._exec_pty.send(raw)
            if key.lower() in ("tab", "arrow up", "arrow down", "arrow left", "arrow right", "up", "down", "left", "right"):
                self._reclaim_exec_focus()

    def handle_key_event(self, e: ft.KeyboardEvent) -> bool:
        """当 Docker 面板切到「交互终端」标签页时，实时接管按键、Tab 补全与剪贴板粘贴到容器 PTY。"""
        if not self._is_exec_raw_active():
            return False
        sess = self._exec_pty
        if sess is None:
            return False

        key = str(e.key or "")
        kn = key.lower()
        ctrl = bool(e.ctrl)
        alt = bool(e.alt)
        shift = bool(e.shift)
        meta = bool(e.meta)
        self._last_keydown_ts = time.monotonic()
        self._last_keydown_key = key
        self._last_mods = (ctrl, alt, shift, meta)

        if meta and kn == "k" and not shift and not alt:
            return False

        if kn == "c" and not alt and ((shift and (ctrl or meta)) or (meta and not ctrl and not shift and bool(self._exec_selected_text))):
            txt = self._exec_selected_text or sess.screen.render_text(tail_lines=400)
            self._page.run_task(self._copy_text, txt, "已复制容器终端内容")
            return True
        if kn == "v" and not alt and ((shift and (ctrl or meta)) or (meta and not ctrl and not shift)):
            self._paste_to_exec(sess)
            return True
        if kn == "l" and ctrl and not alt and not shift and not meta:
            self._exec_pinned_bottom = True
            sess.screen.clear_all()
            sess.send(b"\x0c")
            self._on_exec_pty_output()
            self._reclaim_exec_focus()
            return True

        if self._local_input_focused:
            if kn in ("escape", "esc") and self._active_local_tf is not None:
                self._active_local_tf = None
                self._local_input_focused = False
                self._sync_tf_focus_gates(update_controls=True)
                self._reclaim_exec_focus()
                return True
            return False

        raw = flet_key_event_to_pty_bytes(key, ctrl=ctrl, alt=alt, shift=shift, meta=meta)
        if raw:
            self._exec_selected_text = ""
            self._exec_pinned_bottom = True
            sess.send(raw)
            self._reclaim_exec_focus()
            return True
        return False

    def _paste_to_exec(self, sess: SshPtySession) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            txt = await ft.Clipboard().get()
            if txt:
                self._exec_pinned_bottom = True
                sess.send(txt)
            self._reclaim_exec_focus()

        self._page.run_task(_do)

    # ── UI 构建 ──

    def _build_ui(self) -> None:
        self.engine_pill = status_pill("探测守护进程...", tone="neutral")
        self.auto_log_switch = workspace_switch(
            value=False,
            scale=0.82,
            on_change=lambda _: setattr(self, "_auto_log", bool(self.auto_log_switch.value)),
        )

        self.toggle_left_btn = ft.IconButton(
            icon=ft.Icons.VIEW_SIDEBAR_OUTLINED,
            icon_size=17,
            width=30,
            height=30,
            padding=0,
            tooltip="收起/展开左侧容器列表",
            on_click=self._toggle_left_sidebar,
        )
        self.toggle_logs_btn = ft.IconButton(
            icon=ft.Icons.VERTICAL_SPLIT_OUTLINED,
            icon_size=17,
            width=30,
            height=30,
            padding=0,
            tooltip="收起/展开底部容器日志",
            on_click=self._toggle_bottom_logs,
        )

        header = tool_header(
            "Docker 面板",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.engine_pill,
                ft.Row(
                    [ft.Text("日志流 (2s)", size=12, color=ft.Colors.ON_SURFACE_VARIANT), self.auto_log_switch],
                    spacing=4,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.toggle_left_btn,
                self.toggle_logs_btn,
                ft.OutlinedButton(
                    content="拉取镜像",
                    icon=ft.Icons.CLOUD_DOWNLOAD_OUTLINED,
                    on_click=self._open_pull_image_dialog,
                ),
                ft.OutlinedButton(
                    content="刷新",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _: self._trigger_refresh(),
                ),
                ft.OutlinedButton(
                    content="清理镜像",
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    tooltip="清理悬空镜像 (docker image prune)",
                    on_click=self._on_prune_images,
                ),
            ],
        )

        # ── 左栏：容器 / 镜像列表 ──
        self.left_tabs, self._set_left_tab = segmented_tabs(
            [
                ("containers", "容器 (0)", ft.Icons.VIEW_IN_AR_OUTLINED),
                ("images", "镜像 (0)", ft.Icons.LAYERS_OUTLINED),
            ],
            "containers",
            self._on_switch_left_tab,
        )
        self.search_input = self._bind_local_tf(
            workspace_text_field(
                hint_text="搜索容器名、镜像或端口...",
                prefix_icon=ft.Icons.SEARCH,
                on_change=lambda _: self._render_left_list_and_update(),
            )
        )
        self.left_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.DIRECTIONS_BOAT_OUTLINED,
                    "正在检测本机 Docker 守护进程",
                    "自动支持 Docker Desktop、OrbStack、Colima 与 /var/run/docker.sock",
                    expand=True,
                )
            ],
            spacing=5,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Row([self.left_tabs], scroll=ft.ScrollMode.AUTO, expand=True),
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_DOUBLE_ARROW_LEFT_ROUNDED,
                                icon_size=16,
                                width=26,
                                height=26,
                                padding=0,
                                tooltip="收起左侧容器列表",
                                on_click=self._toggle_left_sidebar,
                            ),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.search_input,
                    self.left_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右上栏：容器详情 / 交互终端 / 进程 Top / 容器文件 / 环境变量 / JSON ──
        self.expand_left_chip = ft.IconButton(
            icon=ft.Icons.KEYBOARD_DOUBLE_ARROW_RIGHT_ROUNDED,
            icon_size=16,
            width=26,
            height=26,
            padding=0,
            visible=False,
            tooltip="展开左侧容器列表",
            on_click=self._toggle_left_sidebar,
        )
        self.expand_logs_chip = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.28, ft.Colors.SURFACE_CONTAINER_HIGH),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.22, ft.Colors.OUTLINE)),
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            ink=True,
            visible=False,
            tooltip="展开底部容器日志面板",
            on_click=self._toggle_bottom_logs,
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.KEYBOARD_ARROW_UP_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                    ft.Text("展开日志", size=11.5, color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_500),
                ],
                spacing=2,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.detail_title = ft.Text("未选择容器", size=13.5, weight=ft.FontWeight.W_600, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True)
        self.detail_tabs, self._set_detail_tab = segmented_tabs(
            [
                ("overview", "概览", ft.Icons.DASHBOARD_OUTLINED),
                ("terminal", "交互终端", ft.Icons.TERMINAL),
                ("processes", "进程 Top", ft.Icons.MONITOR_HEART_OUTLINED),
                ("files", "容器文件", ft.Icons.FOLDER_OPEN),
                ("env", "环境变量", ft.Icons.TUNE),
                ("json", "JSON", ft.Icons.DATA_OBJECT),
            ],
            "overview",
            self._on_switch_detail_tab,
        )
        self.detail_body_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.INFO_OUTLINE,
                    "选择左侧容器查看详情或进入交互终端",
                    "支持内嵌 60Hz 交互式 Shell (docker exec -it)、进程监控、容器文件导入导出与实时日志",
                    expand=True,
                )
            ],
            spacing=6,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        detail_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.expand_left_chip,
                            self.detail_title,
                            ft.Row([self.detail_tabs], scroll=ft.ScrollMode.AUTO),
                            self.expand_logs_chip,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.detail_body_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右下栏：容器实时日志控制台（36px 等高对齐过滤栏） ──
        self.tail_dd = workspace_dropdown(
            width=108,
            value="200",
            options=[
                ft.dropdown.Option("100", "尾 100 行"),
                ft.dropdown.Option("200", "尾 200 行"),
                ft.dropdown.Option("500", "尾 500 行"),
                ft.dropdown.Option("1000", "尾 1000 行"),
            ],
            on_select=lambda _: self._trigger_logs_reload(),
        )
        self.log_filter_input = self._bind_local_tf(
            workspace_text_field(
                hint_text="过滤日志关键词（如 ERROR / WARN）...",
                prefix_icon=ft.Icons.FILTER_ALT_OUTLINED,
                expand=True,
                on_change=lambda _: self._apply_log_filter(),
            )
        )
        self.log_output = ft.Text(
            "选择容器后在此显示 stdout / stderr 日志流",
            size=12,
            font_family=MONO_FONT_FAMILY,
            selectable=True,
        )
        self.log_scroll_col = ft.Column(
            controls=[self.log_output],
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=True,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.log_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.ARTICLE_OUTLINED, size=15, color=ft.Colors.PRIMARY),
                            ft.Text("容器日志", size=12.5, weight=ft.FontWeight.W_600),
                            self.log_filter_input,
                            self.tail_dd,
                            ft.IconButton(
                                icon=ft.Icons.COPY,
                                icon_size=15,
                                width=30,
                                height=30,
                                padding=0,
                                tooltip="复制当前日志",
                                on_click=lambda _: self._page.run_task(self._copy_text, self.log_output.value or ""),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED,
                                icon_size=17,
                                width=28,
                                height=28,
                                padding=0,
                                tooltip="收起容器日志",
                                on_click=self._toggle_bottom_logs,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=self.log_scroll_col,
                        bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                        border_radius=8,
                        padding=10,
                        expand=True,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        self.right_split = ResizableSplitColumn(
            top=detail_panel,
            bottom=self.log_panel,
            initial_ratio=0.58,
            min_top_px=180,
            min_bottom_px=125,
            expand=True,
        )

        self.workspace_split = ResizableSplitRow(
            left=self.left_pane,
            right=self.right_split,
            initial_ratio=0.34,
            min_left_px=230,
            min_right_px=340,
            expand=True,
        )
        workspace = self.workspace_split

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    def _set_engine_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.engine_pill.bgcolor = p.bgcolor
        self.engine_pill.content = p.content

    def _trigger_refresh(self) -> None:
        if not self._is_mock_page():
            self._page.run_task(self._refresh_all_async)

    def _trigger_logs_reload(self) -> None:
        if self._selected_id and not self._is_mock_page():
            self._page.run_task(self._load_selected_container_async, self._selected_id)

    async def _auto_log_loop(self) -> None:
        while not self._disposed:
            await asyncio.sleep(2.0)
            if self._disposed:
                break
            if self._auto_log and self._engine_available and self._selected_id and is_control_mounted(self):
                try:
                    tail_n = int(self.tail_dd.value or "200")
                    logs = await asyncio.to_thread(self.service.get_container_logs, self._selected_id, tail=tail_n)
                    self._raw_logs = logs
                    self._apply_log_filter(update_ui=True)
                except Exception:
                    pass

    async def _refresh_all_async(self) -> None:
        status = await asyncio.to_thread(self.service.probe_status)
        if not status.get("available"):
            self._engine_available = False
            self._containers = []
            self._images = []
            self._close_exec_pty()
            self._set_engine_pill("守护进程未运行", "warn")
            self._update_left_tab_labels()
            self.left_list_col.scroll = None
            self.left_list_col.controls = [
                empty_state_box(
                    ft.Icons.CLOUD_OFF_OUTLINED,
                    "未检测到运行中的 Docker 守护进程",
                    f"{status.get('reason') or ''}\n启动 Docker Desktop / OrbStack / Colima 后点击右上角「刷新」即可连接",
                    expand=True,
                )
            ]
            self._safe_update()
            return

        self._engine_available = True
        try:
            containers, images = await asyncio.gather(
                asyncio.to_thread(self.service.list_containers, all_containers=True),
                asyncio.to_thread(self.service.list_images),
            )
            self._containers = containers
            self._images = images
            running_cnt = sum(1 for c in containers if c.get("state") == "running")
            ver = status.get("version") or "Engine"
            self._set_engine_pill(f"v{ver} · {running_cnt}/{len(containers)} 运行中", "success")
            self._update_left_tab_labels()
            self._render_left_list()
            valid_ids = {c["id"] for c in containers}
            for stale_cid in {t["container_id"] for t in self._exec_tabs if t["container_id"] not in valid_ids}:
                self._close_exec_tabs_for_container(stale_cid)
            if self._selected_id and self._selected_id not in valid_ids:
                self._selected_id = None
                self._selected_inspect = None
            if self._containers and not self._selected_id:
                await self._load_selected_container_async(self._containers[0]["id"])
            elif self._selected_id:
                await self._load_selected_container_async(self._selected_id)
        except Exception as exc:
            self._set_engine_pill("读取失败", "error")
            self._show_snack(f"读取 Docker 信息失败：{exc}", error=True)
        self._safe_update()

    def _update_left_tab_labels(self) -> None:
        row = self.left_tabs.content
        labels = [f"容器 ({len(self._containers)})", f"镜像 ({len(self._images)})"]
        for idx, ctrl in enumerate(row.controls):
            if idx < len(labels) and isinstance(ctrl, ft.Container) and isinstance(ctrl.content, ft.Row):
                for sub in ctrl.content.controls:
                    if isinstance(sub, ft.Text):
                        sub.value = labels[idx]

    def _toggle_left_sidebar(self, _=None) -> None:
        self._left_visible = not self._left_visible
        self.left_pane.visible = self._left_visible
        self.expand_left_chip.visible = not self._left_visible
        self.workspace_split._sync_handle_visibility()
        self.workspace_split._apply_flex()
        self._safe_update()
        if self._detail_tab == "terminal":
            self._reclaim_exec_focus(delay=0.04)

    def _toggle_bottom_logs(self, _=None) -> None:
        self._logs_visible = not self._logs_visible
        self.log_panel.visible = self._logs_visible
        self.expand_logs_chip.visible = not self._logs_visible
        self.right_split._sync_handle_visibility()
        self.right_split._apply_flex()
        if self._logs_visible and self._selected_id and not self._raw_logs:
            self._trigger_logs_reload()
        self._safe_update()
        if self._detail_tab == "terminal":
            self._reclaim_exec_focus(delay=0.04)

    def _on_switch_left_tab(self, key: str) -> None:
        self._left_tab = key
        self._render_left_list_and_update()

    def _on_switch_detail_tab(self, key: str) -> None:
        self._detail_tab = key
        self._active_local_tf = None
        self._local_input_focused = False
        if key == "terminal" and self._selected_inspect and self._selected_inspect.get("running"):
            self._exec_all_closed_cid = None
            self._ensure_exec_pty_started(
                self._selected_inspect["id"],
                container_name=self._selected_inspect.get("name", ""),
            )
        elif key == "overview" and self._selected_id and not self._is_mock_page():
            self._page.run_task(self._refresh_stats_only_async, self._selected_id)
        elif key == "processes" and self._selected_id:
            self._trigger_load_processes()
        elif key == "files" and self._selected_id and not self._container_entries:
            self._trigger_load_container_dir(self._container_cwd or "/")
        self._render_detail_pane()
        self._sync_tf_focus_gates(update_controls=True)
        self._safe_update()
        if key == "terminal":
            self._reclaim_exec_focus(delay=0.04)

    def _jump_to_container_terminal(self, container_id: str) -> None:
        async def _go() -> None:
            self._detail_tab = "terminal"
            self._set_detail_tab("terminal")
            await self._load_selected_container_async(container_id)
            self._reclaim_exec_focus(delay=0.05)

        if not self._is_mock_page():
            self._page.run_task(_go)

    def _render_left_list_and_update(self) -> None:
        self._render_left_list()
        self._safe_update()

    def _render_left_list(self) -> None:
        if not self._engine_available:
            return
        kw = (self.search_input.value or "").strip().lower()
        if self._left_tab == "containers":
            items = [
                c
                for c in self._containers
                if not kw
                or kw in c["name"].lower()
                or kw in c["image"].lower()
                or kw in c["ports"].lower()
                or kw in c["id"].lower()
            ]
            if not items:
                self.left_list_col.scroll = None
                self.left_list_col.controls = [
                    empty_state_box(ft.Icons.INBOX_OUTLINED, "暂无容器", "本机暂无容器或无匹配搜索项", expand=True)
                ]
                return
            self.left_list_col.scroll = ft.ScrollMode.AUTO
            cards: list[ft.Control] = []
            for c in items:
                cid = c["id"]
                is_sel = (cid == self._selected_id)
                st_str = c.get("state", "")
                is_run = (st_str == "running")
                is_paused = (st_str == "paused")
                tone = "success" if is_run else ("warn" if is_paused else "neutral")
                act_buttons: list[ft.Control] = []
                if is_run:
                    act_buttons.extend(
                        [
                            ft.IconButton(
                                icon=ft.Icons.TERMINAL,
                                icon_size=14,
                                width=26,
                                height=26,
                                padding=0,
                                icon_color=ft.Colors.PRIMARY,
                                tooltip="打开容器交互终端 (docker exec -it)",
                                on_click=lambda _, i=cid: self._jump_to_container_terminal(i),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.RESTART_ALT,
                                icon_size=15,
                                width=26,
                                height=26,
                                padding=0,
                                tooltip="重启容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "restart"),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                                icon_size=15,
                                width=26,
                                height=26,
                                padding=0,
                                icon_color=ft.Colors.ERROR,
                                tooltip="停止容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "stop"),
                            ),
                        ]
                    )
                elif is_paused:
                    act_buttons.append(
                        ft.IconButton(
                            icon=ft.Icons.PLAY_ARROW,
                            icon_size=16,
                            width=26,
                            height=26,
                            padding=0,
                            icon_color=ft.Colors.AMBER,
                            tooltip="恢复暂停的容器",
                            on_click=lambda _, i=cid: self._on_container_action(i, "unpause"),
                        )
                    )
                else:
                    act_buttons.extend(
                        [
                            ft.IconButton(
                                icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
                                icon_size=16,
                                width=26,
                                height=26,
                                padding=0,
                                icon_color=ft.Colors.GREEN,
                                tooltip="启动容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "start"),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=15,
                                width=26,
                                height=26,
                                padding=0,
                                icon_color=ft.Colors.ERROR,
                                tooltip="删除已停止容器",
                                on_click=lambda _, i=cid: self._on_container_action(i, "remove"),
                            ),
                        ]
                    )

                cards.append(
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        status_pill(st_str, tone=tone),
                                        ft.Text(
                                            c["name"],
                                            size=12.5,
                                            weight=ft.FontWeight.W_600,
                                            expand=True,
                                            no_wrap=True,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                        ),
                                        *act_buttons,
                                    ],
                                    spacing=3,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    f"{c['image']}" + (f"  ·  {c['ports']}" if c.get("ports") else ""),
                                    size=10.5,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    font_family=MONO_FONT_FAMILY,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                        padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                        border_radius=8,
                        bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(
                            1,
                            ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                        ),
                        ink=True,
                        on_click=lambda _, i=cid: self._page.run_task(self._load_selected_container_async, i),
                    )
                )
            self.left_list_col.controls = cards
        else:
            items = [
                im
                for im in self._images
                if not kw or kw in im["repo_tag"].lower() or kw in im["id"].lower()
            ]
            if not items:
                self.left_list_col.scroll = None
                self.left_list_col.controls = [
                    empty_state_box(ft.Icons.LAYERS_CLEAR_OUTLINED, "暂无镜像", "点击右上角「拉取镜像」下载所需镜像", expand=True)
                ]
                return
            self.left_list_col.scroll = ft.ScrollMode.AUTO
            self.left_list_col.controls = [
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(
                                        im["repo_tag"],
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        font_family=MONO_FONT_FAMILY,
                                        expand=True,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    status_pill(im["size_human"], tone="info"),
                                    ft.IconButton(
                                        icon=ft.Icons.DELETE_OUTLINE,
                                        icon_size=14,
                                        width=24,
                                        height=24,
                                        padding=0,
                                        tooltip="删除镜像",
                                        on_click=lambda _, iid=im["id"]: self._on_remove_image(iid),
                                    ),
                                ],
                                spacing=4,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                f"ID: {im['id']}  ·  创建: {im['created']}",
                                size=10.5,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                font_family=MONO_FONT_FAMILY,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                )
                for im in items
            ]

    async def _refresh_stats_only_async(self, container_id: str) -> None:
        """后台非阻塞采样概览页 CPU/内存指标（避免 Docker /stats 阻塞容器切换与终端切换）。"""
        try:
            detail_stats = await asyncio.to_thread(self.service.inspect_container, container_id, include_stats=True)
            self._inspect_cache[container_id] = detail_stats
            if not self._disposed and self._selected_id == container_id:
                self._selected_inspect = detail_stats
                if self._detail_tab == "overview":
                    self._render_detail_pane()
                    self._safe_update()
        except Exception:
            pass

    async def _sync_bg_container_meta_and_logs(self, container_id: str) -> None:
        """切换终端标签后在后台静默同步新容器元数据与日志，不重建终端控件树、不打断输入焦点。"""
        try:
            tail_n = int(self.tail_dd.value or "200")
            if self._logs_visible:
                detail, logs = await asyncio.gather(
                    asyncio.to_thread(self.service.inspect_container, container_id, include_stats=False),
                    asyncio.to_thread(self.service.get_container_logs, container_id, tail=tail_n),
                )
            else:
                detail = await asyncio.to_thread(self.service.inspect_container, container_id, include_stats=False)
                logs = ""
            self._inspect_cache[container_id] = detail
            if self._disposed or self._selected_id != container_id:
                return
            self._selected_inspect = detail
            self.detail_title.value = f"{detail['name']} ({detail['id']})"
            if self._logs_visible:
                self._raw_logs = logs
                self._apply_log_filter(update_ui=False)
            self._safe_update()
        except Exception:
            pass

    async def _load_selected_container_async(self, container_id: str, *, preserve_tab_id: Optional[str] = None) -> None:
        switched_container = (container_id != self._selected_id)
        self._selected_id = container_id
        if switched_container:
            self._top_data = None
            self._container_cwd = "/"
            self._container_entries = []
            if not preserve_tab_id:
                self._exec_all_closed_cid = None
        self._render_left_list()

        # 若当前处于交互终端模式且点击的是运行中容器：0ms 立即切换/拉起终端，绝不等待后端请求
        fast_term_rendered = False
        c_summary = next((c for c in self._containers if c.get("id") == container_id), None)
        cached_ins = self._inspect_cache.get(container_id)
        if self._detail_tab == "terminal" and (
            (c_summary and c_summary.get("state") == "running")
            or (cached_ins and cached_ins.get("running"))
        ):
            cname = (c_summary or cached_ins or {}).get("name") or container_id[:12]
            fast_ins = cached_ins or {"id": container_id, "name": cname, "running": True, "state": "running"}
            self._selected_inspect = fast_ins
            self.detail_title.value = f"{cname} ({container_id})"
            if preserve_tab_id and any(t["id"] == preserve_tab_id for t in self._exec_tabs):
                self._active_exec_tab_id = preserve_tab_id
                self._sync_active_exec_ptr()
            elif self._exec_all_closed_cid != container_id:
                self._ensure_exec_pty_started(container_id, container_name=cname)
            if not self._refresh_mounted_terminal_inplace(fast_ins):
                self._render_detail_pane()
            self._sync_tf_focus_gates(update_controls=False)
            self._safe_update()
            self._reclaim_exec_focus(delay=0.02)
            fast_term_rendered = True

        try:
            tail_n = int(self.tail_dd.value or "200")
            if self._logs_visible:
                detail, logs = await asyncio.gather(
                    asyncio.to_thread(self.service.inspect_container, container_id, include_stats=False),
                    asyncio.to_thread(self.service.get_container_logs, container_id, tail=tail_n),
                )
            else:
                detail = await asyncio.to_thread(self.service.inspect_container, container_id, include_stats=False)
                logs = ""
            self._inspect_cache[container_id] = detail
            if self._selected_id != container_id:
                return
            self._selected_inspect = detail
            if self._logs_visible:
                self._raw_logs = logs
            self.detail_title.value = f"{detail['name']} ({detail['id']})"

            if not fast_term_rendered:
                if self._detail_tab == "terminal" and detail.get("running"):
                    if preserve_tab_id and any(t["id"] == preserve_tab_id for t in self._exec_tabs):
                        self._active_exec_tab_id = preserve_tab_id
                        self._sync_active_exec_ptr()
                    elif self._exec_all_closed_cid != detail["id"]:
                        self._ensure_exec_pty_started(detail["id"], container_name=detail.get("name", ""))
                elif self._detail_tab == "processes" and detail.get("running") and self._top_data is None:
                    self._trigger_load_processes()
                elif self._detail_tab == "files" and detail.get("running") and not self._container_entries:
                    self._trigger_load_container_dir(self._container_cwd or "/")
                self._render_detail_pane()

            if self._logs_visible:
                self._apply_log_filter(update_ui=False)
            if self._detail_tab == "overview" and detail.get("running") and not self._is_mock_page():
                self._page.run_task(self._refresh_stats_only_async, container_id)
        except Exception as exc:
            self._show_snack(f"加载容器详情失败：{exc}", error=True)
        self._sync_tf_focus_gates(update_controls=False)
        self._safe_update()

    # ── 内嵌容器交互终端 (docker exec -it) 多标签管理 ──

    def _resolve_container_name(self, container_id: str, hint_name: str = "") -> str:
        if hint_name:
            return hint_name
        if self._selected_inspect and self._selected_inspect.get("id") == container_id:
            nm = str(self._selected_inspect.get("name") or "").strip()
            if nm:
                return nm
        for c in self._containers:
            if c.get("id") == container_id:
                nm = str(c.get("name") or "").strip()
                if nm:
                    return nm
        return container_id[:12]

    def _sync_active_exec_ptr(self) -> Optional[dict[str, Any]]:
        active_tab = next((t for t in self._exec_tabs if t["id"] == self._active_exec_tab_id), None)
        if active_tab is None and self._exec_tabs:
            active_tab = self._exec_tabs[-1]
            self._active_exec_tab_id = active_tab["id"]
        if active_tab is not None:
            self._exec_pty = active_tab["pty"]
            self._exec_cid = active_tab["container_id"]
            self._exec_shell = active_tab["shell"]
        else:
            self._exec_active_reset()
        return active_tab

    def _clear_exec_canvas_refs(self) -> None:
        self._exec_tab_strip_box = None
        self._exec_shell_dd = None
        self._exec_txt = None
        self._exec_span_pre = None
        self._exec_span_cur = None
        self._exec_span_post = None
        self._exec_scroll_col = None
        self._term_kbd_listener = None

    def _exec_active_reset(self) -> None:
        self._active_exec_tab_id = None
        self._exec_pty = None
        self._exec_cid = None
        self._clear_exec_canvas_refs()

    def _refresh_mounted_terminal_inplace(self, ins: dict[str, Any]) -> bool:
        """在不销毁重建终端画布与键盘监听器的前提下，0ms 原地切换活动终端标签内容。"""
        if (
            self._detail_tab != "terminal"
            or self._exec_pty is None
            or self._exec_txt is None
            or self._exec_tab_strip_box is None
            or self._exec_span_pre is None
        ):
            return False
        self._exec_tab_strip_box.content = self._build_exec_tab_strip(ins)
        if self._exec_shell_dd is not None:
            self._exec_shell_dd.value = self._exec_shell
        self._exec_last_lines = self._apply_exec_spans()
        return True

    def _close_exec_pty(self) -> None:
        """关闭所有容器交互终端标签页（兼容旧单实例引用与 cleanup 测试契约）。"""
        seen_ptys: set[int] = set()
        for tab in list(self._exec_tabs):
            ps = tab.get("pty")
            if ps is not None and id(ps) not in seen_ptys:
                seen_ptys.add(id(ps))
                ps.set_ui_listener(None)
                ps.close()
        self._exec_tabs.clear()
        orphan = self._exec_pty
        self._exec_active_reset()
        if orphan is not None and id(orphan) not in seen_ptys:
            orphan.set_ui_listener(None)
            orphan.close()

    def _close_exec_tabs_for_container(self, container_id: str) -> None:
        kept: list[dict[str, Any]] = []
        for tab in self._exec_tabs:
            if tab["container_id"] == container_id:
                ps = tab.get("pty")
                if ps is not None:
                    ps.set_ui_listener(None)
                    ps.close()
            else:
                kept.append(tab)
        self._exec_tabs = kept
        if self._active_exec_tab_id and not any(t["id"] == self._active_exec_tab_id for t in self._exec_tabs):
            self._active_exec_tab_id = self._exec_tabs[-1]["id"] if self._exec_tabs else None
        self._sync_active_exec_ptr()

    def _close_exec_tab(self, tab_id: str) -> None:
        idx_hit = next((i for i, t in enumerate(self._exec_tabs) if t["id"] == tab_id), -1)
        if idx_hit < 0:
            return
        removed = self._exec_tabs.pop(idx_hit)
        ps = removed.get("pty")
        if ps is not None:
            ps.set_ui_listener(None)
            ps.close()
        if self._exec_tabs:
            if self._active_exec_tab_id == tab_id:
                next_tab = self._exec_tabs[min(idx_hit, len(self._exec_tabs) - 1)]
                self._switch_exec_tab(next_tab["id"])
                return
        else:
            self._exec_all_closed_cid = removed["container_id"]
            self._exec_active_reset()
        self._render_detail_pane()
        self._sync_tf_focus_gates(update_controls=True)
        self._safe_update()
        if self._exec_pty is not None:
            self._reclaim_exec_focus(delay=0.04)

    def _switch_exec_tab(self, tab_id: str) -> None:
        target = next((t for t in self._exec_tabs if t["id"] == tab_id), None)
        if target is None:
            return
        self._exec_all_closed_cid = None
        self._active_exec_tab_id = tab_id
        self._sync_active_exec_ptr()
        self._exec_pinned_bottom = True

        cid = target["container_id"]
        cname = target["container_name"]
        switched_container = (cid != self._selected_id)
        if switched_container:
            self._selected_id = cid
            self._top_data = None
            self._container_cwd = "/"
            self._container_entries = []
            self._selected_inspect = self._inspect_cache.get(cid) or {
                "id": cid,
                "name": cname,
                "running": True,
                "state": "running",
            }
            self.detail_title.value = f"{cname} ({cid})"
            self._render_left_list()

        ins_now = self._selected_inspect or {"id": cid, "name": cname, "running": True, "state": "running"}
        if not self._refresh_mounted_terminal_inplace(ins_now):
            self._render_detail_pane()
        self._sync_tf_focus_gates(update_controls=True)
        self._safe_update()
        self._reclaim_exec_focus(delay=0.02)

        if switched_container and not self._is_mock_page():
            self._page.run_task(self._sync_bg_container_meta_and_logs, cid)

    def _open_new_exec_tab(self, container_id: str, *, container_name: str = "", shell: Optional[str] = None) -> Optional[dict[str, Any]]:
        use_shell = shell if shell is not None else self._exec_shell
        try:
            argv = self.service.build_exec_pty_argv(container_id, shell=use_shell)
        except Exception as exc:
            self._show_snack(str(exc), error=True)
            return None

        self._exec_tab_seq += 1
        tab_id = f"dtab-{self._exec_tab_seq}"
        cname = self._resolve_container_name(container_id, container_name)
        same_cnt = sum(1 for t in self._exec_tabs if t["container_id"] == container_id) + 1
        # 计算本容器内未占用的最小序号
        used_nums = {int(t.get("seq_in_container", 0)) for t in self._exec_tabs if t["container_id"] == container_id}
        seq_num = 1
        while seq_num in used_nums:
            seq_num += 1
        _ = same_cnt

        sess = SshPtySession(
            {"name": f"docker-{cname}", "protocol": "ssh", "host": "localhost", "port": 0},
            session_id=f"dexec-{container_id}-{tab_id}",
            cols=100,
            rows=22,
            custom_argv=argv,
        )
        sess.set_ui_listener(lambda tid=tab_id: self._on_exec_tab_output(tid))
        tab_rec: dict[str, Any] = {
            "id": tab_id,
            "container_id": container_id,
            "container_name": cname,
            "seq_in_container": seq_num,
            "title": f"{cname} #{seq_num}",
            "shell": use_shell,
            "pty": sess,
        }
        self._exec_tabs.append(tab_rec)
        self._active_exec_tab_id = tab_id
        self._exec_all_closed_cid = None
        self._sync_active_exec_ptr()
        self._exec_pinned_bottom = True

        def _start() -> None:
            try:
                sess.start()
            except Exception as exc:
                sess.screen.feed_text(f"\r\n[启动容器终端失败] {exc}\r\n")
            self._on_exec_tab_output(tab_id)

        threading.Thread(target=_start, daemon=True, name=f"docker-pty-{tab_id}").start()
        return tab_rec

    def _ensure_exec_pty_started(
        self,
        container_id: str,
        *,
        container_name: str = "",
        force_restart: bool = False,
        force_new_tab: bool = False,
    ) -> None:
        if force_new_tab:
            self._open_new_exec_tab(container_id, container_name=container_name)
            return

        active = self._sync_active_exec_ptr()
        if force_restart and active is not None and active["container_id"] == container_id:
            # 原地重连当前活动标签页的 PTY（保留标签位置与序号）
            old_pty = active.get("pty")
            if old_pty is not None:
                old_pty.set_ui_listener(None)
                old_pty.close()
            try:
                argv = self.service.build_exec_pty_argv(container_id, shell=self._exec_shell)
            except Exception as exc:
                self._show_snack(str(exc), error=True)
                return
            tid = active["id"]
            sess = SshPtySession(
                {"name": f"docker-{active['container_name']}", "protocol": "ssh", "host": "localhost", "port": 0},
                session_id=f"dexec-{container_id}-{tid}-r",
                cols=100,
                rows=22,
                custom_argv=argv,
            )
            sess.set_ui_listener(lambda t_id=tid: self._on_exec_tab_output(t_id))
            active["pty"] = sess
            active["shell"] = self._exec_shell
            self._sync_active_exec_ptr()
            self._exec_pinned_bottom = True

            def _restart() -> None:
                try:
                    sess.start()
                except Exception as exc:
                    sess.screen.feed_text(f"\r\n[重连容器终端失败] {exc}\r\n")
                self._on_exec_tab_output(tid)

            threading.Thread(target=_restart, daemon=True, name=f"docker-pty-re-{tid}").start()
            return

        if active is not None and active["container_id"] == container_id:
            return
        existing = next((t for t in reversed(self._exec_tabs) if t["container_id"] == container_id), None)
        if existing is not None:
            self._active_exec_tab_id = existing["id"]
            self._sync_active_exec_ptr()
            return
        self._open_new_exec_tab(container_id, container_name=container_name)

    def _apply_exec_spans(self) -> int:
        sess = self._exec_pty
        if sess is None:
            return 0
        pre, cur_ch, post, total_lines = sess.screen.render_cursor_parts(tail_lines=150)
        if not pre and not post and not sess.is_running and sess._exit_code is None:
            pre = "正在进入容器交互式 Shell (docker exec -it)... "
            cur_ch = " "
        if self._exec_span_pre is not None and self._exec_span_cur is not None and self._exec_span_post is not None:
            self._exec_span_pre.text = pre
            if cur_ch == " " or (cur_ch == "" and sess.is_running):
                self._exec_span_cur.text = "\u00a0"
            else:
                self._exec_span_cur.text = cur_ch
            self._exec_span_post.text = post
        return total_lines

    def _on_exec_tab_output(self, tab_id: str) -> None:
        if tab_id != self._active_exec_tab_id:
            return
        self._on_exec_pty_output()

    def _on_exec_pty_output(self) -> None:
        if self._disposed or self._is_mock_page() or self._detail_tab != "terminal":
            return
        if self._exec_ui_pending:
            return
        self._exec_ui_pending = True

        async def _flush() -> None:
            self._exec_ui_pending = False
            if self._disposed or self._detail_tab != "terminal" or self._exec_txt is None:
                return
            total = self._apply_exec_spans()
            changed = total != self._exec_last_lines
            self._exec_last_lines = total
            if is_control_mounted(self._exec_txt):
                try:
                    self._exec_txt.update()
                except Exception:
                    pass
            col = self._exec_scroll_col
            if self._exec_pinned_bottom and col is not None and is_control_mounted(col):
                try:
                    await col.scroll_to(offset=-1, duration=0)
                    if changed:
                        await asyncio.sleep(0.016)
                        if not self._disposed and self._exec_pinned_bottom and is_control_mounted(col):
                            await col.scroll_to(offset=-1, duration=0)
                except Exception:
                    pass

        try:
            self._page.run_task(_flush)
        except Exception:
            self._exec_ui_pending = False

    def _build_exec_tab_strip(self, current_ins: dict[str, Any]) -> ft.Control:
        tab_pills: list[ft.Control] = []
        for tab in self._exec_tabs:
            tid = tab["id"]
            is_act = (tid == self._active_exec_tab_id)
            ps = tab.get("pty")
            alive = bool(ps is not None and getattr(ps, "is_running", False))
            dot_color = "#2EA043" if alive else "#8B949E"
            tab_pills.append(
                ft.Container(
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_act else ft.Colors.with_opacity(0.42, ft.Colors.SURFACE_CONTAINER_HIGH),
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if is_act else ft.Colors.with_opacity(0.22, ft.Colors.OUTLINE),
                    ),
                    border_radius=8,
                    padding=ft.Padding.only(left=10, right=4, top=4, bottom=4),
                    ink=True,
                    on_click=lambda _, t_id=tid: self._switch_exec_tab(t_id),
                    content=ft.Row(
                        controls=[
                            ft.Container(width=7, height=7, border_radius=4, bgcolor=dot_color),
                            ft.Text(
                                tab["title"],
                                size=12,
                                weight=ft.FontWeight.W_600 if is_act else ft.FontWeight.W_400,
                                color=ft.Colors.ON_PRIMARY_CONTAINER if is_act else ft.Colors.ON_SURFACE,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE_ROUNDED,
                                icon_size=13,
                                width=20,
                                height=20,
                                padding=0,
                                tooltip="关闭此终端标签",
                                on_click=lambda _, t_id=tid: self._close_exec_tab(t_id),
                            ),
                        ],
                        spacing=5,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        new_tab_btn = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.28, ft.Colors.SURFACE_CONTAINER_HIGH),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.22, ft.Colors.OUTLINE)),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=9, vertical=5),
            ink=True,
            tooltip=f"在 {current_ins.get('name') or current_ins['id']} 中新开一个并行终端标签",
            on_click=lambda _: (
                self._ensure_exec_pty_started(
                    current_ins["id"],
                    container_name=current_ins.get("name", ""),
                    force_new_tab=True,
                ),
                self._render_detail_pane(),
                self._sync_tf_focus_gates(update_controls=True),
                self._safe_update(),
                self._reclaim_exec_focus(delay=0.04),
            ),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ADD_ROUNDED, size=15, color=ft.Colors.PRIMARY),
                    ft.Text("新建终端", size=11.5, weight=ft.FontWeight.W_500, color=ft.Colors.PRIMARY),
                ],
                spacing=3,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        tab_pills.append(new_tab_btn)

        return ft.Row(
            controls=tab_pills,
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _build_exec_terminal_view(self, ins: dict[str, Any]) -> list[ft.Control]:
        if not ins.get("running"):
            self._clear_exec_canvas_refs()
            if self._exec_tabs:
                return [
                    self._build_exec_tab_strip(ins),
                    empty_state_box(
                        ft.Icons.POWER_OFF_OUTLINED,
                        "当前选中的容器未运行",
                        "请启动此容器，或点击上方其他运行中容器的终端标签继续操作",
                        button_label="立即启动容器",
                        button_icon=ft.Icons.PLAY_ARROW,
                        on_click=lambda _: self._on_container_action(ins["id"], "start"),
                        expand=True,
                    ),
                ]
            return [
                empty_state_box(
                    ft.Icons.POWER_OFF_OUTLINED,
                    "容器当前未运行",
                    "请先启动容器后再进入交互式 Shell",
                    button_label="立即启动容器",
                    button_icon=ft.Icons.PLAY_ARROW,
                    on_click=lambda _: self._on_container_action(ins["id"], "start"),
                    expand=True,
                )
            ]

        if self._exec_all_closed_cid == ins["id"] and not self._exec_tabs:
            self._clear_exec_canvas_refs()
            return [
                empty_state_box(
                    ft.Icons.TERMINAL_ROUNDED,
                    "所有交互终端标签已关闭",
                    f"点击下方按钮在 {ins.get('name') or ins['id']} 中打开新的交互终端",
                    button_label="新建容器终端",
                    button_icon=ft.Icons.ADD_ROUNDED,
                    on_click=lambda _: (
                        setattr(self, "_exec_all_closed_cid", None),
                        self._ensure_exec_pty_started(ins["id"], container_name=ins.get("name", ""), force_new_tab=True),
                        self._render_detail_pane(),
                        self._sync_tf_focus_gates(update_controls=True),
                        self._safe_update(),
                        self._reclaim_exec_focus(delay=0.04),
                    ),
                    expand=True,
                )
            ]

        self._ensure_exec_pty_started(ins["id"], container_name=ins.get("name", ""))
        sess = self._exec_pty
        if sess is None:
            self._clear_exec_canvas_refs()
            return [empty_state_box(ft.Icons.ERROR_OUTLINE, "无法创建容器 PTY 会话", "请确认本机已安装 docker CLI", expand=True)]

        active_cid = self._exec_cid or ins["id"]
        self._exec_span_pre = ft.TextSpan("")
        self._exec_span_cur = ft.TextSpan("\u00a0", style=ft.TextStyle(bgcolor="#E6EDF3", color="#0D1117"))
        self._exec_span_post = ft.TextSpan("")

        def _on_tap(_=None) -> None:
            self._active_local_tf = None
            self._local_input_focused = False
            self._sync_tf_focus_gates(update_controls=True)
            if not self._exec_selected_text:
                self._reclaim_exec_focus()

        self._exec_txt = ft.Text(
            spans=[self._exec_span_pre, self._exec_span_cur, self._exec_span_post],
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
            on_selection_change=lambda ev: setattr(self, "_exec_selected_text", str(getattr(ev, "selected_text", "") or "")),
            on_tap=_on_tap,
        )
        self._exec_last_lines = self._apply_exec_spans()

        shell_dd = workspace_dropdown(
            value=self._exec_shell,
            width=176,
            options=[
                ft.dropdown.Option("auto", "自动 (bash/ash/sh)"),
                ft.dropdown.Option("/bin/bash", "/bin/bash"),
                ft.dropdown.Option("/bin/sh", "/bin/sh"),
                ft.dropdown.Option("/bin/ash", "/bin/ash (Alpine)"),
            ],
            on_select=lambda e: (
                setattr(self, "_exec_shell", e.control.value or "auto"),
                self._ensure_exec_pty_started(
                    self._exec_cid or ins["id"],
                    container_name=self._resolve_container_name(self._exec_cid or ins["id"]),
                    force_restart=True,
                ),
                self._refresh_mounted_terminal_inplace(self._selected_inspect or ins) or self._render_detail_pane(),
                self._safe_update(),
                self._reclaim_exec_focus(delay=0.03),
            ),
        )
        self._exec_shell_dd = shell_dd

        top_guard = ft.KeyboardListener(
            include_semantics=False,
            on_key_repeat=self._on_exec_key_repeat,
            content=ft.Container(width=2, height=1),
        )
        anchors = [
            ft.KeyboardListener(
                autofocus=(i == 2),
                include_semantics=False,
                on_key_repeat=self._on_exec_key_repeat,
                content=ft.Container(width=2, height=1),
            )
            for i in range(5)
        ]
        self._term_kbd_listener = anchors[2]

        def _on_scroll(ev: ft.OnScrollEvent) -> None:
            try:
                self._exec_pinned_bottom = float(getattr(ev, "extent_after", 0.0) or 0.0) <= 28.0
            except Exception:
                pass

        self._exec_scroll_col = ft.Column(
            [self._exec_txt, ft.Container(height=6)],
            spacing=0,
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=False,
            on_scroll=_on_scroll,
            scroll_interval=60,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        def _on_resize(ev) -> None:
            w = float(getattr(ev, "width", 0) or 0)
            h = float(getattr(ev, "height", 0) or 0)
            if w > 200 and h > 80 and self._exec_pty is not None:
                cols = max(60, min(220, int((w - 22) / 7.55)))
                rows = max(8, min(80, int((h - 20) / 16.5)))
                if cols != self._exec_pty.screen.cols or rows != self._exec_pty.screen.rows:
                    self._exec_pty.resize(cols, rows)

        term_bar = ft.Row(
            [
                status_pill("实时按键直通", tone="success"),
                shell_dd,
                ft.OutlinedButton(
                    "重连 Shell",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _: (
                        self._ensure_exec_pty_started(
                            self._exec_cid or ins["id"],
                            container_name=self._resolve_container_name(self._exec_cid or ins["id"]),
                            force_restart=True,
                        ),
                        self._refresh_mounted_terminal_inplace(self._selected_inspect or ins) or self._render_detail_pane(),
                        self._safe_update(),
                        self._reclaim_exec_focus(delay=0.03),
                    ),
                ),
                ft.OutlinedButton(
                    "系统终端打开",
                    icon=ft.Icons.LAUNCH,
                    on_click=lambda _: self._open_ext_terminal(self._exec_cid or ins["id"]),
                ),
                ft.Container(expand=True),
                ft.IconButton(
                    icon=ft.Icons.CONTENT_PASTE,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="粘贴剪贴板 (⌘V / Ctrl+Shift+V)",
                    on_click=lambda _: self._exec_pty is not None and self._paste_to_exec(self._exec_pty),
                ),
                ft.IconButton(
                    icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                    icon_size=15,
                    width=28,
                    height=28,
                    padding=0,
                    tooltip="清屏 (Ctrl+L)",
                    on_click=lambda _: self._exec_pty is not None and (
                        self._exec_pty.screen.clear_all(),
                        self._exec_pty.send(b"\x0c"),
                        self._on_exec_pty_output(),
                        self._reclaim_exec_focus(),
                    ),
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        term_box = ft.GestureDetector(
            on_tap=_on_tap,
            expand=True,
            content=ft.Container(
                bgcolor="#0D1117",
                border_radius=7,
                border=ft.Border.all(1, "#30363D"),
                padding=ft.Padding.symmetric(horizontal=9, vertical=7),
                expand=True,
                on_size_change=_on_resize,
                content=ft.Column(
                    [top_guard, self._exec_scroll_col, ft.Row(anchors, spacing=0, tight=True)],
                    spacing=0,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
        )
        self._exec_tab_strip_box = ft.Container(content=self._build_exec_tab_strip(ins))
        return [self._exec_tab_strip_box, term_bar, term_box]

    def _open_ext_terminal(self, container_id: str) -> None:
        try:
            msg = self.service.open_external_container_terminal(container_id, shell=self._exec_shell)
            self._show_snack(msg)
        except Exception as exc:
            self._show_snack(str(exc), error=True)

    # ── 容器进程 Top 与容器文件浏览 ──

    def _trigger_load_processes(self) -> None:
        cid = self._selected_id
        if not cid or self._is_mock_page():
            return

        async def _load() -> None:
            try:
                self._top_data = await asyncio.to_thread(self.service.list_container_processes, cid)
                if self._detail_tab == "processes":
                    self._render_detail_pane()
                    self._safe_update()
            except Exception as exc:
                self._show_snack(f"读取容器进程失败：{exc}", error=True)

        self._page.run_task(_load)

    def _trigger_load_container_dir(self, target_dir: str) -> None:
        cid = self._selected_id
        if not cid or self._is_mock_page():
            return

        async def _load() -> None:
            try:
                res = await asyncio.to_thread(self.service.list_container_dir, cid, target_dir)
                self._container_cwd = res["cwd"]
                self._container_entries = res["entries"]
                if self._detail_tab == "files":
                    self._render_detail_pane()
                    self._safe_update()
            except Exception as exc:
                self._show_snack(f"读取容器目录失败：{exc}", error=True)

        self._page.run_task(_load)

    def _preview_container_file(self, container_id: str, cpath: str) -> None:
        async def _load() -> None:
            try:
                txt = await asyncio.to_thread(self.service.read_container_file, container_id, cpath)
                self._modal_open += 1
                dlg = workspace_dialog(
                    self._page,
                    title=f"容器文件预览 — {posixpath.basename(cpath)}",
                    icon=ft.Icons.DESCRIPTION_OUTLINED,
                    width=640,
                    height=420,
                    content=workspace_text_field(
                        value=txt,
                        multiline=True,
                        read_only=True,
                        expand=True,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
                    ),
                    actions=[
                        ft.OutlinedButton("复制内容", icon=ft.Icons.COPY, on_click=lambda _: self._page.run_task(self._copy_text, txt)),
                        ft.FilledTonalButton("关闭", on_click=lambda _: self._page.pop_dialog()),
                    ],
                )
                dlg.on_dismiss = lambda _: setattr(self, "_modal_open", max(0, self._modal_open - 1))
                self._page.show_dialog(dlg)
            except Exception as exc:
                self._show_snack(f"预览失败：{exc}", error=True)

        if not self._is_mock_page():
            self._page.run_task(_load)

    def _export_container_file(self, container_id: str, ent: dict[str, Any]) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            dst = await save_file(self._page, dialog_title="导出容器文件到本地", file_name=ent["name"])
            if not dst:
                return
            try:
                await asyncio.to_thread(self.service.copy_from_container, container_id, ent["path"], Path(dst))
                self._show_snack(f"已导出容器文件：{ent['name']}")
                reveal_in_file_manager(Path(dst))
            except Exception as exc:
                self._show_snack(f"导出失败：{exc}", error=True)

        self._page.run_task(_do)

    def _upload_into_container(self, container_id: str) -> None:
        if self._is_mock_page():
            return

        async def _do() -> None:
            picked = await pick_files(self._page, dialog_title="选择要复制进容器的本地文件")
            if not picked:
                return
            lp = Path(picked[0].path)
            dest = f"{(self._container_cwd or '/').rstrip('/')}/{lp.name}" if self._container_cwd != "/" else f"/{lp.name}"
            try:
                await asyncio.to_thread(self.service.copy_to_container, container_id, lp, dest)
                self._show_snack(f"已上传至容器：{dest}")
                self._trigger_load_container_dir(self._container_cwd or "/")
            except Exception as exc:
                self._show_snack(f"上传失败：{exc}", error=True)

        self._page.run_task(_do)

    # ── 右上详情区渲染 ──

    def _render_detail_pane(self) -> None:
        ins = self._selected_inspect
        if not ins:
            return
        st = ins.get("stats") or {}

        if self._detail_tab == "terminal":
            self.detail_body_col.scroll = None
            self.detail_body_col.controls = self._build_exec_terminal_view(ins)
            return

        self._clear_exec_canvas_refs()
        if self._detail_tab == "overview":
            action_row = ft.Row(
                [
                    *(
                        [
                            ft.FilledButton(
                                "进入交互终端",
                                icon=ft.Icons.TERMINAL,
                                on_click=lambda _, cid=ins["id"]: self._jump_to_container_terminal(cid),
                            ),
                            ft.OutlinedButton(
                                "系统终端打开",
                                icon=ft.Icons.LAUNCH,
                                on_click=lambda _, cid=ins["id"]: self._open_ext_terminal(cid),
                            ),
                            ft.OutlinedButton(
                                "重启",
                                icon=ft.Icons.RESTART_ALT,
                                on_click=lambda _, cid=ins["id"]: self._on_container_action(cid, "restart"),
                            ),
                            ft.OutlinedButton(
                                "暂停" if ins.get("state") != "paused" else "恢复",
                                icon=ft.Icons.PAUSE if ins.get("state") != "paused" else ft.Icons.PLAY_ARROW,
                                on_click=lambda _, cid=ins["id"], act=("pause" if ins.get("state") != "paused" else "unpause"): self._on_container_action(cid, act),
                            ),
                            ft.OutlinedButton(
                                "停止",
                                icon=ft.Icons.STOP_CIRCLE_OUTLINED,
                                on_click=lambda _, cid=ins["id"]: self._on_container_action(cid, "stop"),
                            ),
                        ]
                        if ins.get("running") or ins.get("state") == "paused"
                        else [
                            ft.FilledButton(
                                "启动容器",
                                icon=ft.Icons.PLAY_ARROW,
                                on_click=lambda _, cid=ins["id"]: self._on_container_action(cid, "start"),
                            ),
                            ft.OutlinedButton(
                                "删除容器",
                                icon=ft.Icons.DELETE_OUTLINE,
                                on_click=lambda _, cid=ins["id"]: self._on_container_action(cid, "remove"),
                            ),
                        ]
                    )
                ],
                spacing=6,
                run_spacing=6,
                wrap=True,
            )
            kpis = ft.Row(
                [
                    metric_card("运行状态", ins.get("state", "-"), f"重启 {ins.get('restart_count', 0)} 次", min_width=118),
                    metric_card("CPU 占用", f"{st.get('cpu_percent', 0.0):.2f}%", ins.get("image", ""), min_width=128),
                    metric_card(
                        "内存占用",
                        str(st.get("mem_used_human", "-")),
                        f"限额 {st.get('mem_limit_human', '-')}",
                        min_width=132,
                    ),
                    metric_card("容器 IP", str(ins.get("ip_address", "-")), "Bridge / Overlay", min_width=122),
                ],
                spacing=8,
                run_spacing=8,
                wrap=True,
            )
            rows: list[ft.Control] = [
                action_row,
                kpis,
                kv_row("镜像", ins.get("image", "-"), label_width=85, on_copy=lambda _, v=ins.get("image", ""): self._page.run_task(self._copy_text, v)),
                kv_row("端口映射", ", ".join(ins.get("ports") or []) or "无", label_width=85),
            ]
            for idx, m in enumerate(ins.get("mounts") or [], 1):
                rows.append(kv_row(f"挂载 #{idx}", m, label_width=85))
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = rows
            return

        if self._detail_tab == "processes":
            if not ins.get("running"):
                self.detail_body_col.scroll = None
                self.detail_body_col.controls = [empty_state_box(ft.Icons.POWER_OFF_OUTLINED, "容器未运行", "启动容器后可查看内部进程树", expand=True)]
                return
            td = self._top_data or {"titles": [], "processes": []}
            titles = td.get("titles") or []
            procs = td.get("processes") or []
            p_rows: list[ft.Control] = [
                ft.Row(
                    [
                        ft.Text(f"共 {len(procs)} 个容器内进程", size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True),
                        ft.OutlinedButton("刷新进程", icon=ft.Icons.REFRESH, on_click=lambda _: self._trigger_load_processes()),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
            if titles:
                p_rows.append(
                    ft.Text("  |  ".join(titles), size=11, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY)
                )
            for pr in procs:
                p_rows.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                        border_radius=5,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        content=ft.Text("  |  ".join(pr), size=11.5, font_family=MONO_FONT_FAMILY, selectable=True),
                    )
                )
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = p_rows
            return

        if self._detail_tab == "files":
            if not ins.get("running"):
                self.detail_body_col.scroll = None
                self.detail_body_col.controls = [empty_state_box(ft.Icons.POWER_OFF_OUTLINED, "容器未运行", "启动容器后可浏览与导入导出容器文件", expand=True)]
                return
            cpath_tf = self._bind_local_tf(
                workspace_text_field(
                    hint_text="容器内路径 (如 /app 或 /etc)",
                    value=self._container_cwd or "/",
                    expand=True,
                    text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=11.5),
                    on_submit=lambda e: self._trigger_load_container_dir(e.control.value or "/"),
                )
            )
            parent_dir = posixpath.dirname((self._container_cwd or "/").rstrip("/")) or "/"
            f_bar = ft.Row(
                [
                    cpath_tf,
                    ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=15, width=28, height=28, padding=0, tooltip="上级目录", on_click=lambda _, p=parent_dir: self._trigger_load_container_dir(p)),
                    ft.IconButton(icon=ft.Icons.REFRESH, icon_size=15, width=28, height=28, padding=0, tooltip="刷新目录", on_click=lambda _: self._trigger_load_container_dir(cpath_tf.value or "/")),
                    ft.OutlinedButton("上传文件到容器", icon=ft.Icons.UPLOAD_FILE, on_click=lambda _, cid=ins["id"]: self._upload_into_container(cid)),
                ],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            f_list = ft.Column(spacing=2, scroll=ft.ScrollMode.AUTO, expand=True)
            if not self._container_entries:
                f_list.scroll = None
                f_list.controls = [empty_state_box(ft.Icons.FOLDER_OUTLINED, "点击刷新读取容器目录", "支持在线查看配置文件与 docker cp 导入导出", expand=True)]
            else:
                for ent in self._container_entries:
                    is_d = bool(ent["is_dir"])
                    f_list.controls.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            border_radius=6,
                            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                            ink=True,
                            on_click=(
                                (lambda _, p=ent["path"]: self._trigger_load_container_dir(p))
                                if is_d
                                else (lambda _, cid=ins["id"], p=ent["path"]: self._preview_container_file(cid, p))
                            ),
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.FOLDER_ROUNDED if is_d else ft.Icons.DESCRIPTION_OUTLINED, size=15, color=ft.Colors.AMBER if is_d else ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text(ent["name"], size=11.5, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(ent.get("permissions", ""), size=10, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Text("" if is_d else _human_bytes(ent["size"]), size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.IconButton(
                                        icon=ft.Icons.DOWNLOAD,
                                        icon_size=14,
                                        width=24,
                                        height=24,
                                        padding=0,
                                        tooltip="导出到本地 (docker cp)",
                                        on_click=lambda _, cid=ins["id"], e_it=ent: self._export_container_file(cid, e_it),
                                    ),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        )
                    )
            self.detail_body_col.scroll = None
            self.detail_body_col.controls = [f_bar, f_list]
            return

        if self._detail_tab == "env":
            envs = ins.get("env") or []
            self.detail_body_col.scroll = ft.ScrollMode.AUTO
            self.detail_body_col.controls = [
                kv_row(
                    e.split("=", 1)[0],
                    e.split("=", 1)[1] if "=" in e else "",
                    label_width=150,
                    on_copy=lambda _, val=e: self._page.run_task(self._copy_text, val),
                )
                for e in envs
            ] or [empty_state_box(ft.Icons.TUNE, "无环境变量", "", expand=True)]
            return

        raw_str = json.dumps(ins.get("raw") or {}, ensure_ascii=False, indent=2)
        self.detail_body_col.scroll = ft.ScrollMode.AUTO
        self.detail_body_col.controls = [
            ft.Row(
                [
                    ft.Container(expand=True),
                    ft.TextButton(
                        content="复制完整 JSON",
                        icon=ft.Icons.COPY,
                        on_click=lambda _, s=raw_str: self._page.run_task(self._copy_text, s),
                    ),
                ]
            ),
            ft.Text(raw_str[:25000], size=11, font_family=MONO_FONT_FAMILY, selectable=True),
        ]

    def _apply_log_filter(self, *, update_ui: bool = True) -> None:
        kw = (self.log_filter_input.value or "").strip().lower()
        if not self._raw_logs:
            self.log_output.value = "(当前容器暂无日志输出)"
        elif not kw:
            self.log_output.value = self._raw_logs
        else:
            matched = [ln for ln in self._raw_logs.splitlines() if kw in ln.lower()]
            self.log_output.value = "\n".join(matched) if matched else f"(未匹配到包含 '{kw}' 的日志行)"
        if update_ui:
            self._safe_update()

    def _confirm_destructive(self, title: str, message: str, on_confirm: Callable[[], None], confirm_label: str = "确认删除") -> None:
        from utils.lifecycle import close_dialog

        dlg = None

        def _do_ok(_=None) -> None:
            close_dialog(self._page, dlg)
            on_confirm()

        def _do_cancel(_=None) -> None:
            close_dialog(self._page, dlg)

        dlg = workspace_dialog(
            self._page,
            title=title,
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=400,
            content=ft.Text(message, size=13),
            actions=[
                ft.TextButton("取消", on_click=_do_cancel),
                ft.FilledButton(confirm_label, bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_ok),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_container_action(self, container_id: str, action: str) -> None:
        def _exec() -> None:
            async def _do() -> None:
                try:
                    if action in ("stop", "remove"):
                        self._close_exec_tabs_for_container(container_id)
                    await asyncio.to_thread(self.service.container_action, container_id, action)
                    self._show_snack(f"容器 {container_id} 已执行 {action}")
                    await self._refresh_all_async()
                except Exception as exc:
                    self._show_snack(f"操作失败：{exc}", error=True)

            if not self._is_mock_page():
                self._page.run_task(_do)

        if action == "remove":
            self._confirm_destructive(
                "确认删除容器",
                f"确定要删除容器 {container_id} 吗？此操作不可撤销。",
                _exec,
            )
            return
        _exec()

    def _open_pull_image_dialog(self, _=None) -> None:
        if not self._engine_available:
            self._show_snack("Docker 守护进程未运行", error=True)
            return
        ref_tf = workspace_text_field(
            label="镜像名称与标签",
            hint_text="如 nginx:alpine 或 redis:7-alpine",
            autofocus=True,
        )

        def _do_pull(_=None) -> None:
            ref = (ref_tf.value or "").strip()
            if not ref:
                return
            from utils.lifecycle import close_dialog
            close_dialog(self._page, dlg)
            self._show_snack(f"正在后台拉取镜像 {ref}...")

            async def _task() -> None:
                try:
                    await asyncio.to_thread(self.service.pull_image, ref)
                    self._show_snack(f"镜像拉取完成：{ref}")
                    await self._refresh_all_async()
                except Exception as exc:
                    self._show_snack(f"拉取失败：{exc}", error=True)

            self._page.run_task(_task)

        ref_tf.on_submit = _do_pull
        self._modal_open += 1
        dlg = workspace_dialog(
            self._page,
            title="拉取 Docker 镜像 (docker pull)",
            icon=ft.Icons.CLOUD_DOWNLOAD_OUTLINED,
            width=440,
            content=ref_tf,
            actions=[
                ft.TextButton("取消", on_click=lambda _: __import__("utils.lifecycle", fromlist=["close_dialog"]).close_dialog(self._page, dlg)),
                ft.FilledButton("开始拉取", icon=ft.Icons.CLOUD_DOWNLOAD, on_click=_do_pull),
            ],
        )
        dlg.on_dismiss = lambda _: setattr(self, "_modal_open", max(0, self._modal_open - 1))
        self._page.show_dialog(dlg)

    def _on_remove_image(self, image_id: str) -> None:
        def _exec() -> None:
            async def _do() -> None:
                try:
                    await asyncio.to_thread(self.service.remove_image, image_id)
                    self._show_snack(f"已删除镜像 {image_id}")
                    await self._refresh_all_async()
                except Exception as exc:
                    self._show_snack(f"删除镜像失败：{exc}", error=True)

            if not self._is_mock_page():
                self._page.run_task(_do)

        self._confirm_destructive(
            "确认删除镜像",
            f"确定要删除镜像 {image_id} 吗？",
            _exec,
        )

    def _on_prune_images(self, e=None) -> None:
        if not self._engine_available:
            self._show_snack("Docker 守护进程未运行", error=True)
            return

        def _exec() -> None:
            async def _do() -> None:
                try:
                    res = await asyncio.to_thread(self.service.prune_dangling_images)
                    self._show_snack(f"已清理悬空镜像，释放空间：{res.get('reclaimed_human')}")
                    await self._refresh_all_async()
                except Exception as exc:
                    self._show_snack(f"清理失败：{exc}", error=True)

            if not self._is_mock_page():
                self._page.run_task(_do)

        self._confirm_destructive(
            "确认清理悬空镜像",
            "确定要清理所有悬空（dangling）Docker 镜像吗？",
            _exec,
            confirm_label="确认清理",
        )

    def get_keepalive_status(self) -> dict:
        alive_tabs = sum(1 for t in self._exec_tabs if t.get("pty") is not None and bool(getattr(t["pty"], "is_running", False)))
        pty_alive = alive_tabs > 0 or (self._exec_pty is not None and bool(getattr(self._exec_pty, "is_running", False)))
        detail_txt = f"{alive_tabs} 个容器终端标签运行中" if alive_tabs > 1 else ("容器交互终端运行中" if pty_alive else "")
        return {
            "active": pty_alive,
            "status": "running" if pty_alive else "idle",
            "detail": detail_txt,
        }

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self._disposed = True
        self._close_exec_pty()
        self._local_tfs.clear()
        self._active_local_tf = None
        self.on_back = None
        self.content = None
        gc.collect()
