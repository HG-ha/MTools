# -*- coding: utf-8 -*-
"""剪贴板历史与智能内容路由视图模块。"""

from __future__ import annotations

import sys
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.platform_productivity_service import ClipboardHistoryService
from utils.tool_handoff import send_to_tool


class ClipboardHistoryView(ft.Container):
    """类 Win+V 全局剪贴板历史管理：支持后台自动监听、自定义全局快捷键呼出浮窗、置顶检索与智能内容路由。"""

    AVAILABLE_KEYS = [
        "V", "B", "G", "H", "J", "K", "L", "M", "N", "P", "R", "S", "U", "W", "X", "Y", "Z",
        "A", "C", "D", "E", "F", "I", "O", "Q", "T",
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    ]

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        shared = getattr(page, "_clipboard_history_service", None)
        if shared is not None:
            self.service: ClipboardHistoryService = shared
        else:
            self.service = ClipboardHistoryService(self.config_service)
            try:
                page._clipboard_history_service = self.service
            except Exception:
                pass

        self._selected: Optional[dict] = None
        self._build_ui()
        self.service.add_listener(self._on_service_changed)

    def _hotkey_display(self) -> str:
        cfg = self.config_service.get_config_value(
            "clipboard_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "V"}
        )
        is_mac = sys.platform == "darwin"
        parts = []
        if cfg.get("ctrl"):
            parts.append("⌃" if is_mac else "Ctrl")
        if cfg.get("alt"):
            parts.append("⌥" if is_mac else "Alt")
        if cfg.get("shift"):
            parts.append("⇧" if is_mac else "Shift")
        parts.append(str(cfg.get("key", "V")).upper())
        return "+".join(parts)

    def _build_ui(self) -> None:
        hotkey_enabled = bool(self.config_service.get_config_value("clipboard_hotkey_enabled", True))
        monitor_enabled = bool(self.config_service.get_config_value("clipboard_monitor_enabled", True))
        auto_paste = bool(self.config_service.get_config_value("clipboard_auto_paste", True))

        self.hotkey_badge = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            border_radius=8,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            content=ft.Text(
                f"全局呼出: {self._hotkey_display()}" + ("" if hotkey_enabled else " (已关闭)"),
                size=12,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.ON_PRIMARY_CONTAINER,
            ),
        )

        header = tool_header(
            "剪贴板历史",
            "类 Win+V 后台自动记录与随处快捷键呼出浮窗；支持实时搜索、置顶、自动粘贴，并一键发送到对应工具",
            self._on_back_click,
            actions=[
                self.hotkey_badge,
                ft.OutlinedButton("修改快捷键", icon=ft.Icons.KEYBOARD, on_click=self._open_hotkey_dialog),
                ft.FilledTonalButton("立即呼出浮窗", icon=ft.Icons.OPEN_IN_NEW, on_click=self._on_launch_popup),
            ],
        )

        self.monitor_switch = ft.Switch(
            label="后台自动记录",
            value=monitor_enabled,
            on_change=self._on_toggle_monitor,
        )
        self.auto_paste_switch = ft.Switch(
            label="选中自动粘贴",
            value=auto_paste,
            on_change=self._on_toggle_auto_paste,
        )

        self.search_input = workspace_text_field(
            label="搜索剪贴板历史",
            value="",
            expand=True,
            dense=True,
            on_change=lambda e: self._refresh_list(),
        )
        self.list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        self.detail_field = workspace_text_field(
            label="剪贴板内容（也可直接粘贴到此并点「入库识别」）",
            multiline=True,
            expand=True,
            on_change=lambda e: self._refresh_actions(),
        )
        self.actions_row = ft.Row(spacing=6, run_spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

        status_bar = ft.Row(
            controls=[
                ft.Row([self.monitor_switch], tight=True),
                ft.Row([self.auto_paste_switch], tight=True),
                ft.Text(
                    "按全局快捷键可在任意应用弹出快捷浮窗（设置 → 全局快捷键）",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=14,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        toolbar = ft.Row(
            controls=[
                self.search_input,
                ft.FilledButton("采集当前剪贴板", icon=ft.Icons.CONTENT_PASTE, on_click=self._on_capture),
                ft.OutlinedButton("入库识别", icon=ft.Icons.ADD_TASK, on_click=self._on_add_manual),
                ft.OutlinedButton("清理未置顶", icon=ft.Icons.CLEANING_SERVICES, on_click=self._on_clear_unpinned),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        right_col = ft.Column(
            controls=[
                ft.Text("智能识别推荐工具（点击直达并自动填充内容）", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                self.actions_row,
                self.detail_field,
            ],
            expand=True,
            spacing=8,
        )

        self.content = ft.Column(
            controls=[
                header,
                status_bar,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.list_col, expand=1),
                    workspace_panel(right_col, expand=2),
                    page=self._page,
                    initial_ratio=0.35,
                ),
            ],
            expand=True,
            spacing=8,
        )
        self._refresh_list()

    def _on_service_changed(self) -> None:
        """后台监听收录新剪贴板条目时实时刷新列表（线程安全调度到 Flet 事件循环）。"""
        page = self._page
        if page is None or self.content is None:
            return
        if hasattr(page, "run_task"):
            async def _refresh_ui():
                if self.content is not None:
                    self._refresh_list()
            try:
                page.run_task(_refresh_ui)
                return
            except Exception:
                pass
        try:
            self._refresh_list()
        except Exception:
            pass

    def _on_toggle_monitor(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_monitor_enabled", enabled)
        self.config_service.save_config()
        if enabled:
            self.service.start_monitoring()
            msg = "已开启后台自动记录剪贴板"
        else:
            self.service.stop_monitoring()
            msg = "已暂停后台自动记录剪贴板"
        self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=1800))

    def _on_toggle_auto_paste(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_auto_paste", enabled)
        self.config_service.save_config()

    def _on_launch_popup(self, e=None) -> None:
        main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        gh = getattr(main_view, "global_hotkey_service", None) if main_view is not None else None
        if gh is not None and hasattr(gh, "trigger_clipboard_popup"):
            gh.trigger_clipboard_popup()
        elif main_view is not None and hasattr(main_view, "open_clipboard_quick_picker"):
            main_view.open_clipboard_quick_picker()
        else:
            self._page.show_dialog(ft.SnackBar(ft.Text("当前测试上下文未挂载全局浮窗服务"), duration=2000))

    def _open_hotkey_dialog(self, e=None) -> None:
        is_mac = sys.platform == "darwin"
        cur = self.config_service.get_config_value(
            "clipboard_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "V"}
        )
        cur_enabled = bool(self.config_service.get_config_value("clipboard_hotkey_enabled", True))

        en_sw = ft.Switch(label="启用全局呼出快捷键", value=cur_enabled)
        cb_ctrl = ft.Checkbox(label="⌃ Control" if is_mac else "Ctrl", value=bool(cur.get("ctrl", True)))
        cb_alt = ft.Checkbox(label="⌥ Option" if is_mac else "Alt", value=bool(cur.get("alt", False)))
        cb_shift = ft.Checkbox(label="⇧ Shift" if is_mac else "Shift", value=bool(cur.get("shift", True)))
        key_dd = workspace_dropdown(
            label="按键",
            value=str(cur.get("key", "V")).upper(),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            width=110,
            dense=True,
        )
        preview_txt = ft.Text("", size=12, color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_600)

        def _update_preview(_=None) -> None:
            parts = []
            if cb_ctrl.value:
                parts.append("⌃" if is_mac else "Ctrl")
            if cb_alt.value:
                parts.append("⌥" if is_mac else "Alt")
            if cb_shift.value:
                parts.append("⇧" if is_mac else "Shift")
            parts.append(str(key_dd.value or "V").upper())
            preview_txt.value = "当前组合: " + "+".join(parts)
            try:
                self._page.update()
            except Exception:
                pass

        cb_ctrl.on_change = _update_preview
        cb_alt.on_change = _update_preview
        cb_shift.on_change = _update_preview
        key_dd.on_select = _update_preview
        _update_preview()

        def _save(_=None) -> None:
            if not (cb_ctrl.value or cb_alt.value or cb_shift.value):
                self._page.show_dialog(ft.SnackBar(ft.Text("请至少勾选一个修饰键（Ctrl/Alt/Shift）"), duration=2200))
                return
            new_cfg = {
                "ctrl": bool(cb_ctrl.value),
                "alt": bool(cb_alt.value),
                "shift": bool(cb_shift.value),
                "key": str(key_dd.value or "V").upper(),
            }
            self.config_service.set_config_value("clipboard_hotkey_enabled", bool(en_sw.value))
            self.config_service.set_config_value("clipboard_hotkey", new_cfg)
            self.config_service.save_config()

            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            gh = getattr(main_view, "global_hotkey_service", None) if main_view is not None else None
            if gh is not None:
                gh.restart()

            self.hotkey_badge.content.value = (
                f"全局呼出: {self._hotkey_display()}" + ("" if en_sw.value else " (已关闭)")
            )
            self._page.pop_dialog()
            self._page.show_dialog(ft.SnackBar(ft.Text(f"剪贴板快捷键已保存为 {self._hotkey_display()}"), duration=2200))
            self._safe_update()

        dlg = ft.AlertDialog(
            title=ft.Text("自定义剪贴板历史全局快捷键", size=16, weight=ft.FontWeight.W_600),
            content=ft.Container(
                width=400,
                content=ft.Column(
                    controls=[
                        en_sw,
                        ft.Row(
                            controls=[
                                ft.Row([cb_ctrl], tight=True),
                                ft.Row([cb_alt], tight=True),
                                ft.Row([cb_shift], tight=True),
                                key_dd,
                            ],
                            spacing=8,
                            run_spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        preview_txt,
                        ft.Text(
                            "macOS 需在「系统设置 → 隐私与安全性 → 辅助功能」授予权限后方可在其他应用内全局呼出。",
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._page.pop_dialog()),
                ft.FilledButton("保存并生效", on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    async def _on_capture(self, e=None) -> None:
        try:
            clip_txt = self.service.read_system_clipboard()
            if not clip_txt:
                clip_txt = await ft.Clipboard().get()
            if not clip_txt:
                self._page.show_dialog(ft.SnackBar(ft.Text("当前剪贴板为空"), duration=2000))
                return
            entry = self.service.add_entry(clip_txt)
            if entry:
                self._select(entry)
                self._refresh_list()
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"读取剪贴板失败: {exc}"), duration=2500))

    def _on_add_manual(self, e=None) -> None:
        entry = self.service.add_entry(self.detail_field.value or "")
        if entry:
            self._select(entry)
            self._refresh_list()

    def _on_clear_unpinned(self, e=None) -> None:
        n = self.service.clear_unpinned()
        self._refresh_list()
        self._page.show_dialog(ft.SnackBar(ft.Text(f"已清理 {n} 条未置顶记录"), duration=2000))

    def _refresh_list(self) -> None:
        entries = self.service.list_entries(self.search_input.value or "")
        self.list_col.controls.clear()
        for it in entries:
            pin_icon = ft.Icons.PUSH_PIN if it.get("pinned") else ft.Icons.PUSH_PIN_OUTLINED
            self.list_col.controls.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                    on_click=lambda e, item=it: self._select(item),
                    content=ft.Row(
                        controls=[
                            ft.Column(
                                [
                                    ft.Text(it["preview"], max_lines=2, overflow=ft.TextOverflow.ELLIPSIS, size=12),
                                    ft.Text(it["created_at"], size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                expand=True,
                                spacing=2,
                            ),
                            ft.IconButton(icon=pin_icon, icon_size=16, tooltip="置顶/取消置顶", on_click=lambda e, eid=it["id"]: self._toggle_pin(eid)),
                            ft.IconButton(icon=ft.Icons.COPY, icon_size=16, tooltip="复制", on_click=lambda e, c=it["content"]: self._page.run_task(self._copy_item, c)),
                            ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, icon_size=16, tooltip="删除", on_click=lambda e, eid=it["id"]: self._delete_item(eid)),
                        ],
                        spacing=2,
                    ),
                )
            )
        if not entries:
            self.list_col.scroll = None
            self.list_col.controls.append(
                ft.Container(
                    expand=True,
                    alignment=ft.Alignment.CENTER,
                    padding=16,
                    content=ft.Column(
                        [
                            ft.Icon(ft.Icons.CONTENT_PASTE_OUTLINED, size=34, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("暂无剪贴板记录", size=13, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("开启「后台自动记录」或点击「采集当前剪贴板」", size=11, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
                        ],
                        spacing=6,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        else:
            self.list_col.scroll = ft.ScrollMode.AUTO
        self._safe_update()

    def _select(self, item: dict) -> None:
        self._selected = item
        self.detail_field.value = item["content"]
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        txt = self.detail_field.value or ""
        acts = self.service.detect_smart_actions(txt)
        self.actions_row.controls.clear()
        for a in acts:
            self.actions_row.controls.append(
                ft.FilledTonalButton(
                    a["label"],
                    tooltip=a["reason"],
                    icon=ft.Icons.ARROW_FORWARD,
                    on_click=lambda e, tid=a["tool_id"]: send_to_tool(self._page, tid, text=self.detail_field.value or ""),
                )
            )
        if not acts:
            self.actions_row.controls.append(ft.Text("输入或选中内容后自动推荐匹配工具", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        self._safe_update()

    def _toggle_pin(self, eid: str) -> None:
        self.service.toggle_pin(eid)
        self._refresh_list()

    def _delete_item(self, eid: str) -> None:
        self.service.delete_entry(eid)
        self._refresh_list()

    async def _copy_item(self, text: str) -> None:
        if not self.service.copy_and_mark(text):
            await ft.Clipboard().set(text)
        self._page.show_dialog(ft.SnackBar(ft.Text("已复制回剪贴板"), duration=1500))

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        try:
            self.service.remove_listener(self._on_service_changed)
        except Exception:
            pass
        self.on_back = None
        self.content = None
