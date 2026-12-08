# -*- coding: utf-8 -*-
"""剪贴板历史（文字 + 图片）与智能内容路由视图模块。"""

from __future__ import annotations

from pathlib import Path
import shutil
import sys
from typing import Callable, List, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    segmented_tabs,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.platform_productivity_service import ClipboardHistoryService
from utils.lifecycle import is_control_mounted
from utils.tool_handoff import send_to_tool


class ClipboardHistoryView(ft.Container):
    """类 Win+V 全局剪贴板历史管理：同时支持文字与图片后台自动记录、极简全局浮窗、筛选置顶与跨工具一键流转。"""

    AVAILABLE_KEYS = [
        "V", "B", "G", "H", "J", "K", "L", "M", "N", "P", "R", "S", "U", "W", "X", "Y", "Z",
        "A", "C", "D", "E", "F", "I", "O", "Q", "T",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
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
        self._kind_filter: str = "all"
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
            "后台自动收录复制的文字与截图/图片；任意软件内按全局快捷键即呼出极简浮窗一键粘贴",
            self._on_back_click,
            actions=[
                self.hotkey_badge,
                ft.OutlinedButton("修改快捷键", icon=ft.Icons.KEYBOARD, on_click=self._open_hotkey_dialog),
                ft.FilledTonalButton("立即呼出浮窗", icon=ft.Icons.OPEN_IN_NEW, on_click=self._on_launch_popup),
            ],
        )

        self.monitor_switch = workspace_switch(
            label="后台自动记录（文字+图片）",
            value=monitor_enabled,
            on_change=self._on_toggle_monitor,
        )
        self.auto_paste_switch = workspace_switch(
            label="选中自动粘贴",
            value=auto_paste,
            on_change=self._on_toggle_auto_paste,
        )

        self.filter_tabs, self._set_filter_tab = segmented_tabs(
            [
                ("all", "全部", None),
                ("text", "文字", ft.Icons.SHORT_TEXT_ROUNDED),
                ("image", "图片", ft.Icons.IMAGE_OUTLINED),
                ("pinned", "已置顶", ft.Icons.PUSH_PIN_OUTLINED),
            ],
            "all",
            self._on_filter_change,
        )

        self.search_input = workspace_text_field(
            label="搜索剪贴板（文字内容或图片尺寸）",
            value="",
            expand=True,
            dense=True,
            on_change=lambda e: self._refresh_list(),
        )
        self.list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)

        # 右侧：文本编辑详情 + 图片高清预览双态容器
        self.detail_field = workspace_text_field(
            label="文本内容（也可直接粘贴文本到此并点击「入库识别」）",
            multiline=True,
            expand=True,
            on_change=lambda e: self._refresh_actions(),
        )

        self.image_preview_ctrl = ft.Image(
            src="",
            fit=ft.BoxFit.CONTAIN,
            border_radius=8,
        )
        self.image_meta_txt = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        def _open_clip_preview(_=None) -> None:
            src = self.image_preview_ctrl.src
            if not src:
                return
            from components.media_previewer import open_image_preview
            open_image_preview(
                self._page,
                src,
                title="剪贴板图片预览",
                subtitle=self.image_meta_txt.value or "",
            )

        self.image_preview_box = ft.Container(
            visible=False,
            expand=True,
            padding=12,
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.IMAGE_OUTLINED, size=16, color=ft.Colors.PRIMARY),
                            self.image_meta_txt,
                            ft.Container(expand=True),
                            ft.OutlinedButton(
                                "大图预览",
                                icon=ft.Icons.ZOOM_IN_ROUNDED,
                                on_click=_open_clip_preview,
                            ),
                            ft.FilledTonalButton(
                                "复制图片",
                                icon=ft.Icons.COPY,
                                on_click=self._on_copy_selected_image,
                            ),
                            ft.OutlinedButton(
                                "另存为 PNG",
                                icon=ft.Icons.DOWNLOAD_OUTLINED,
                                on_click=self._on_save_image_click,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=self.image_preview_ctrl,
                        alignment=ft.Alignment.CENTER,
                        expand=True,
                        ink=True,
                        border_radius=8,
                        tooltip="点击全屏查看大图（支持缩放与旋转）",
                        on_click=_open_clip_preview,
                    ),
                ],
                spacing=10,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        self.actions_row = ft.Row(
            spacing=6,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        status_bar = ft.Row(
            controls=[
                ft.Row(
                    [
                        ft.Row([self.monitor_switch], tight=True),
                        ft.Row([self.auto_paste_switch], tight=True),
                    ],
                    spacing=14,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.filter_tabs,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        need_mac_ax = sys.platform == "darwin" and not ClipboardHistoryService.can_auto_paste()
        mac_host_hint = ""
        mac_is_dev = False
        if sys.platform == "darwin":
            try:
                from utils.macos_permissions import get_responsible_app_info
                mac_info = get_responsible_app_info()
                mac_host_hint = mac_info.get("hint") or ""
                mac_is_dev = bool(mac_info.get("is_dev"))
            except Exception:
                pass
        perm_actions: list[ft.Control] = [
            ft.FilledButton(
                "悬浮拖入授权",
                icon=ft.Icons.DRAG_INDICATOR_ROUNDED,
                tooltip="弹出置顶拖入助手，按住图标直接拖进 macOS 辅助功能列表",
                on_click=self._on_open_drag_perm_helper,
            ),
            ft.OutlinedButton(
                "系统设置",
                icon=ft.Icons.LOCK_OPEN_ROUNDED,
                on_click=self._on_request_paste_perm,
            ),
        ]
        perm_actions.append(ft.TextButton("刷新状态", on_click=self._on_recheck_paste_perm))
        perm_desc = (
            "权限说明：全局快捷键呼出悬浮窗、自由拖动与复制图文均免权限；但开启「选中自动粘贴」模拟 ⌘+V 需授予 macOS「辅助功能」权限（未授权时点击浮窗条目会自动复制，手动按 ⌘+V 即可）。"
            + (f"\n{mac_host_hint}" if mac_host_hint else "")
        )
        self.perm_banner = ft.Container(
            visible=need_mac_ax,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.AMBER),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.38, ft.Colors.AMBER)),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.PRIVACY_TIP_OUTLINED, size=17, color=ft.Colors.AMBER),
                    ft.Text(
                        perm_desc,
                        size=11.5,
                        expand=True,
                    ),
                    ft.Row(perm_actions, spacing=6, tight=True),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        toolbar = ft.Row(
            controls=[
                self.search_input,
                ft.FilledButton("采集当前剪贴板", icon=ft.Icons.CONTENT_PASTE, on_click=self._on_capture),
                ft.OutlinedButton("导入图片", icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, on_click=self._on_pick_image_click),
                ft.OutlinedButton("入库文本", icon=ft.Icons.ADD_TASK, on_click=self._on_add_manual),
                ft.OutlinedButton("清理未置顶", icon=ft.Icons.CLEANING_SERVICES, on_click=self._on_clear_unpinned),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        right_col = ft.Column(
            controls=[
                ft.Text("一键流转到匹配工具（自动带入文字或图片文件）", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                self.actions_row,
                self.detail_field,
                self.image_preview_box,
            ],
            expand=True,
            spacing=8,
        )

        self.content = ft.Column(
            controls=[
                header,
                status_bar,
                self.perm_banner,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.list_col, expand=1),
                    workspace_panel(right_col, expand=2),
                    page=self._page,
                    initial_ratio=0.36,
                ),
            ],
            expand=True,
            spacing=8,
        )
        self._refresh_list()

    def add_files(self, files: List[Path]) -> None:
        """支持直接拖入图片或文本文件收录进剪贴板历史。"""
        added_entry: Optional[dict] = None
        count = 0
        for fp in files or []:
            p = Path(fp)
            if not p.is_file():
                continue
            if p.suffix.lower() in ClipboardHistoryService.IMAGE_FILE_EXTS:
                ent = self.service.add_image_entry(p)
            else:
                try:
                    txt = p.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
                ent = self.service.add_entry(txt)
            if ent is not None:
                added_entry = ent
                count += 1
        if added_entry is not None:
            self._select(added_entry)
            self._refresh_list()
            self._page.show_dialog(ft.SnackBar(ft.Text(f"已导入 {count} 项到剪贴板历史"), duration=1800))

    def _on_filter_change(self, kind_key: str) -> None:
        self._kind_filter = str(kind_key or "all")
        self._refresh_list()

    def _on_service_changed(self) -> None:
        """后台监听收录新剪贴板条目时实时刷新列表。"""
        page = self._page
        if page is None or self.content is None:
            return
        if hasattr(page, "run_task") and type(page).__name__ != "MagicMock":
            try:
                page.run_task(self._refresh_ui_async)
                return
            except Exception:
                pass
        try:
            self._refresh_list()
        except Exception:
            pass

    async def _refresh_ui_async(self) -> None:
        if self.content is not None:
            self._refresh_list()

    def _on_toggle_monitor(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_monitor_enabled", enabled)
        self.config_service.save_config()
        if enabled:
            self.service.start_monitoring()
            msg = "已开启后台自动记录剪贴板（文字 + 图片）"
        else:
            self.service.stop_monitoring()
            msg = "已暂停后台自动记录剪贴板"
        try:
            from services.active_tools_service import ActiveToolsManager
            ActiveToolsManager.instance().refresh_now(force=True)
        except Exception:
            pass
        self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=1800))

    def _on_toggle_auto_paste(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_auto_paste", enabled)
        self.config_service.save_config()
        if enabled and sys.platform == "darwin" and not ClipboardHistoryService.can_auto_paste():
            self.perm_banner.visible = True
            self._page.show_dialog(
                ft.SnackBar(
                    ft.Text("已开启选中自动粘贴；请点击上方「去授权自动粘贴」授予 macOS 辅助功能权限以允许模拟 ⌘+V"),
                    duration=3000,
                )
            )
        self._safe_update()

    def _on_request_paste_perm(self, e=None) -> None:
        trusted = ClipboardHistoryService.request_auto_paste_permission(open_settings=True)
        self.perm_banner.visible = sys.platform == "darwin" and not trusted
        if trusted:
            self._page.show_dialog(ft.SnackBar(ft.Text("辅助功能权限已就绪，点击浮窗条目即可自动粘贴"), duration=2000))
        else:
            self._page.show_dialog(
                ft.SnackBar(
                    ft.Text("已为您打开系统「隐私与安全性 -> 辅助功能」，勾选当前应用后点「刷新状态」即可生效"),
                    duration=3200,
                )
            )
        self._safe_update()

    def _on_recheck_paste_perm(self, e=None) -> None:
        trusted = ClipboardHistoryService.can_auto_paste()
        self.perm_banner.visible = sys.platform == "darwin" and not trusted
        msg = "辅助功能权限已生效，自动粘贴可用" if trusted else "尚未检测到辅助功能授权，请在系统设置中开启后重试（源码模式下若刚开启可能需要重启应用）"
        self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2600))
        self._safe_update()

    def _on_open_drag_perm_helper(self, e=None) -> None:
        from utils.macos_permission_helper import show_macos_permission_helper

        if show_macos_permission_helper("accessibility", auto_open_settings=True):
            self._page.show_dialog(
                ft.SnackBar(
                    ft.Text("已启动置顶「拖入授权助手」并打开辅助功能设置，按住图标直接拖入即可"),
                    duration=2800,
                )
            )

    def _on_reveal_executable(self, e=None) -> None:
        from utils.macos_permissions import reveal_executable_in_finder

        if reveal_executable_in_finder():
            self._page.show_dialog(
                ft.SnackBar(
                    ft.Text("已在 Finder 中定位执行文件，可直接拖入「隐私与安全性 -> 辅助功能」列表"),
                    duration=2800,
                )
            )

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

        en_sw = workspace_switch(label="启用系统级全局呼出快捷键", value=cur_enabled)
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
                width=410,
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
                            "支持 Windows 与 macOS 系统级全局快捷键：在任意软件按下呼出浮窗，再按一次或按 Esc 收起。",
                            size=11.5,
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
            payload = self.service.read_system_clipboard_payload()
            entry = None
            if payload and payload.get("kind") == "image":
                entry = self.service.add_image_entry(payload["image"])
            elif payload and payload.get("text"):
                entry = self.service.add_entry(str(payload["text"]))
            else:
                clip_txt = await ft.Clipboard().get()
                if clip_txt:
                    entry = self.service.add_entry(clip_txt)

            if not entry:
                self._page.show_dialog(ft.SnackBar(ft.Text("当前系统剪贴板为空"), duration=2000))
                return
            self._select(entry)
            self._refresh_list()
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"读取剪贴板失败: {exc}"), duration=2500))

    def _on_pick_image_click(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._pick_image_async)

    async def _pick_image_async(self) -> None:
        try:
            files = await ft.FilePicker().pick_files(
                allow_multiple=True,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp", "gif"],
            )
            if files:
                paths = [Path(f.path) for f in files if getattr(f, "path", None)]
                self.add_files(paths)
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"导入图片失败: {exc}"), duration=2200))

    def _on_save_image_click(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._save_image_async)

    async def _save_image_async(self) -> None:
        if not self._selected or self._selected.get("kind") != "image":
            return
        src = Path(self._selected.get("image_path") or "")
        if not src.is_file():
            return
        try:
            save_path = await ft.FilePicker().save_file(
                file_name=f"clipboard_{self._selected.get('id', 'image')}.png",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["png"],
            )
            if save_path:
                dst = Path(save_path)
                if not dst.suffix:
                    dst = dst.with_suffix(".png")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                self._page.show_dialog(ft.SnackBar(ft.Text(f"图片已保存至: {dst}"), duration=2200))
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"保存图片失败: {exc}"), duration=2200))

    def _on_copy_selected_image(self, e=None) -> None:
        if self._selected and self._selected.get("kind") == "image":
            ok = self.service.copy_entry_and_mark(self._selected)
            msg = "图片已复制回系统剪贴板，可直接粘贴" if ok else "复制图片到剪贴板失败"
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=1800))

    def _on_add_manual(self, e=None) -> None:
        entry = self.service.add_entry(self.detail_field.value or "")
        if entry:
            self._select(entry)
            self._refresh_list()

    def _on_clear_unpinned(self, e=None) -> None:
        n = self.service.clear_unpinned()
        if self._selected and not self._selected.get("pinned"):
            self._selected = None
            self.image_preview_box.visible = False
            self.detail_field.visible = True
            self.detail_field.value = ""
        self._refresh_list()
        self._page.show_dialog(ft.SnackBar(ft.Text(f"已清理 {n} 条未置顶记录"), duration=2000))

    def _refresh_list(self) -> None:
        self.auto_paste_switch.value = bool(self.config_service.get_config_value("clipboard_auto_paste", True))
        if hasattr(self, "perm_banner"):
            self.perm_banner.visible = sys.platform == "darwin" and not ClipboardHistoryService.can_auto_paste()
        entries = self.service.list_entries(self.search_input.value or "", kind=self._kind_filter)
        self.list_col.controls.clear()
        sel_id = self._selected.get("id") if self._selected else None

        for it in entries:
            is_sel = it.get("id") == sel_id
            is_pin = bool(it.get("pinned"))
            is_img = it.get("kind") == "image"
            pin_icon = ft.Icons.PUSH_PIN if is_pin else ft.Icons.PUSH_PIN_OUTLINED

            leading_ctrl: ft.Control
            if is_img and it.get("thumb_path") and Path(it["thumb_path"]).is_file():
                leading_ctrl = ft.Container(
                    width=52,
                    height=38,
                    border_radius=6,
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    content=ft.Image(
                        src=it["thumb_path"],
                        width=52,
                        height=38,
                        fit=ft.BoxFit.COVER,
                    ),
                )
            else:
                leading_ctrl = ft.Icon(
                    ft.Icons.IMAGE_OUTLINED if is_img else ft.Icons.NOTES_ROUNDED,
                    size=18,
                    color=ft.Colors.PRIMARY if is_img else ft.Colors.ON_SURFACE_VARIANT,
                )

            self.list_col.controls.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else None,
                    border=ft.Border.all(
                        1.2 if is_sel else 1,
                        ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                    ),
                    on_click=lambda e, item=it: self._select(item),
                    content=ft.Row(
                        controls=[
                            leading_ctrl,
                            ft.Column(
                                [
                                    ft.Text(
                                        it.get("preview") or "",
                                        max_lines=2,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                        size=12.5,
                                        weight=ft.FontWeight.W_600 if is_img else ft.FontWeight.W_400,
                                    ),
                                    ft.Text(it.get("created_at") or "", size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                expand=True,
                                spacing=2,
                            ),
                            ft.IconButton(
                                icon=pin_icon,
                                icon_size=16,
                                icon_color=ft.Colors.AMBER if is_pin else None,
                                tooltip="置顶/取消置顶",
                                on_click=lambda e, eid=it["id"]: self._toggle_pin(eid),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.COPY,
                                icon_size=16,
                                tooltip="复制回系统剪贴板",
                                on_click=lambda e, item=it: self._trigger_copy_item(item),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=16,
                                tooltip="删除",
                                on_click=lambda e, eid=it["id"]: self._delete_item(eid),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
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
                            ft.Text("暂无匹配的剪贴板记录", size=13, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "开启「后台自动记录」后，复制任意文字或截图均会自动收录",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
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
        if item.get("kind") == "image":
            self.detail_field.visible = False
            self.image_preview_box.visible = True
            self.image_preview_ctrl.src = item.get("image_path") or ""
            self.image_meta_txt.value = f"{item.get('preview', '图片')}   ·   收录于 {item.get('created_at', '')}"
        else:
            self.image_preview_box.visible = False
            self.detail_field.visible = True
            self.detail_field.value = item.get("content") or ""
        self._refresh_actions()
        self._refresh_list()

    def _refresh_actions(self) -> None:
        self.actions_row.controls.clear()
        if self._selected and self._selected.get("kind") == "image":
            img_path = self._selected.get("image_path") or ""
            acts = self._selected.get("actions") or self.service.detect_smart_image_actions(
                int(self._selected.get("image_width") or 0),
                int(self._selected.get("image_height") or 0),
            )
            for a in acts:
                self.actions_row.controls.append(
                    ft.FilledTonalButton(
                        a["label"],
                        tooltip=a["reason"],
                        icon=ft.Icons.ARROW_FORWARD,
                        on_click=lambda e, tid=a["tool_id"], p=img_path: send_to_tool(
                            self._page, tid, files=[Path(p)]
                        ),
                    )
                )
            self._safe_update()
            return

        txt = self.detail_field.value or ""
        local_img_p = ClipboardHistoryService._extract_image_path_from_text(txt, allow_any_existing_path=True)
        if local_img_p is not None:
            self.actions_row.controls.append(
                ft.FilledButton(
                    "识别并转为图片条目",
                    icon=ft.Icons.IMAGE_OUTLINED,
                    tooltip="将该本地图片路径读取入库为可直接预览与粘贴的图片记录",
                    on_click=lambda e, p=local_img_p: self._convert_path_entry_to_image(p),
                )
            )
        acts = self.service.detect_smart_actions(txt)
        for a in acts:
            self.actions_row.controls.append(
                ft.FilledTonalButton(
                    a["label"],
                    tooltip=a["reason"],
                    icon=ft.Icons.ARROW_FORWARD,
                    on_click=lambda e, tid=a["tool_id"]: send_to_tool(self._page, tid, text=self.detail_field.value or ""),
                )
            )
        if txt.strip():
            self.actions_row.controls.append(
                ft.OutlinedButton(
                    "存入随手记事本",
                    icon=ft.Icons.EDIT_NOTE_ROUNDED,
                    on_click=lambda e: send_to_tool(self._page, "others.notepad", text=self.detail_field.value or ""),
                )
            )
            self.actions_row.controls.append(
                ft.OutlinedButton(
                    "设为定时提醒",
                    icon=ft.Icons.ALARM_ADD_OUTLINED,
                    on_click=lambda e: send_to_tool(self._page, "others.reminder", text=self.detail_field.value or ""),
                )
            )
        if not self.actions_row.controls:
            self.actions_row.controls.append(
                ft.Text("选中文字或图片条目后，自动展示可一键流转的目标工具", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
            )
        self._safe_update()

    def _convert_path_entry_to_image(self, img_path: Path) -> None:
        old_id = self._selected.get("id") if self._selected else None
        ent = self.service.add_image_entry(img_path)
        if ent is not None:
            if old_id and old_id != ent.get("id"):
                self.service.delete_entry(old_id)
            self._select(ent)
            self._page.show_dialog(ft.SnackBar(ft.Text("已将本地图片路径转为图片条目"), duration=1800))

    def _toggle_pin(self, eid: str) -> None:
        self.service.toggle_pin(eid)
        self._refresh_list()

    def _delete_item(self, eid: str) -> None:
        if self._selected and self._selected.get("id") == eid:
            self._selected = None
            self.image_preview_box.visible = False
            self.detail_field.visible = True
            self.detail_field.value = ""
        self.service.delete_entry(eid)
        self._refresh_list()

    def _trigger_copy_item(self, item: dict) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._copy_item_async, item)
        else:
            self.service.copy_entry_and_mark(item)

    async def _copy_item_async(self, item: dict) -> None:
        ok = self.service.copy_entry_and_mark(item)
        if not ok and item.get("kind", "text") == "text":
            await ft.Clipboard().set(item.get("content") or "")
            ok = True
        label = "图片已复制回剪贴板" if item.get("kind") == "image" else "文本已复制回剪贴板"
        self._page.show_dialog(ft.SnackBar(ft.Text(label if ok else "复制失败"), duration=1500))

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page and is_control_mounted(self._page):
                self._page.update()
            elif self._page and type(self._page).__name__ == "MagicMock":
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
