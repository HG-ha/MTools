# -*- coding: utf-8 -*-
"""设置视图：全局快捷键录制、剪贴板监听与 macOS 辅助功能/录屏权限诊断。"""

from __future__ import annotations

from typing import Optional, List, Dict
import sys
import threading
from utils import logger
import flet as ft
from components.workspace_ui import workspace_dropdown, workspace_switch, workspace_text_field, workspace_panel


class SettingsHotkeyPermissionsMixin:
    """设置视图：全局快捷键录制、剪贴板监听与 macOS 辅助功能/录屏权限诊断。"""

    AVAILABLE_KEYS = [
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
        "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M",
        "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
    ]

    VK_CODES = {
        "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
        "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
        "A": 0x41, "B": 0x42, "C": 0x43, "D": 0x44, "E": 0x45, "F": 0x46,
        "G": 0x47, "H": 0x48, "I": 0x49, "J": 0x4A, "K": 0x4B, "L": 0x4C,
        "M": 0x4D, "N": 0x4E, "O": 0x4F, "P": 0x50, "Q": 0x51, "R": 0x52,
        "S": 0x53, "T": 0x54, "U": 0x55, "V": 0x56, "W": 0x57, "X": 0x58,
        "Y": 0x59, "Z": 0x5A,
        "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
        "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    }

    def _get_hotkey_display(self, config: dict) -> str:
        """获取快捷键显示文本（macOS 使用符号）。"""
        is_mac = sys.platform == 'darwin'
        parts = []
        if config.get("ctrl"):
            parts.append("⌃" if is_mac else "Ctrl")
        if config.get("alt"):
            parts.append("⌥" if is_mac else "Alt")
        if config.get("shift"):
            parts.append("⇧" if is_mac else "Shift")
        parts.append(config.get("key", ""))
        return "+".join(parts) if parts else "未设置"

    def _build_hotkey_section(self) -> ft.Container:
        """构建快捷功能设置部分。"""
        is_hotkey_supported = sys.platform in ("win32", "darwin")
        is_mac = sys.platform == "darwin"
        _ctrl_label = "⌃ Ctrl" if is_mac else "Ctrl"
        _alt_label = "⌥ Opt" if is_mac else "Alt"
        _shift_label = "⇧ Shift" if is_mac else "Shift"

        # 加载已保存的快捷键配置
        ocr_hotkey = self.config_service.get_config_value("ocr_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "Q"
        })
        ocr_hotkey_enabled = self.config_service.get_config_value("ocr_hotkey_enabled", True)
        
        screen_record_hotkey = self.config_service.get_config_value("screen_record_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "C"
        })
        screen_record_hotkey_enabled = self.config_service.get_config_value("screen_record_hotkey_enabled", True)

        ocr_translate_hotkey = self.config_service.get_config_value("ocr_translate_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "T"
        })
        ocr_translate_hotkey_enabled = self.config_service.get_config_value("ocr_translate_hotkey_enabled", True)
        ocr_translate_target = self.config_service.get_config_value("ocr_translate_target_lang", "zh-Hans")

        clipboard_hotkey = self.config_service.get_config_value("clipboard_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "V"
        })
        clipboard_hotkey_enabled = self.config_service.get_config_value("clipboard_hotkey_enabled", True)
        clipboard_monitor_enabled = self.config_service.get_config_value("clipboard_monitor_enabled", True)
        clipboard_auto_paste = self.config_service.get_config_value("clipboard_auto_paste", True)

        notepad_hotkey = self.config_service.get_config_value("notepad_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "N"
        })
        notepad_hotkey_enabled = self.config_service.get_config_value("notepad_hotkey_enabled", True)
        
        # OCR 快捷键开关
        self.ocr_hotkey_switch = workspace_switch(
            value=ocr_hotkey_enabled and is_hotkey_supported,
            on_change=lambda e: self._on_hotkey_enabled_change("ocr", e),
            disabled=not is_hotkey_supported,
        )
        
        # OCR 快捷键配置
        self.ocr_ctrl_cb = ft.Checkbox(label=_ctrl_label, value=ocr_hotkey.get("ctrl", True), 
                                        on_change=lambda e: self._on_hotkey_change("ocr"), 
                                        disabled=not is_hotkey_supported or not ocr_hotkey_enabled)
        self.ocr_alt_cb = ft.Checkbox(label=_alt_label, value=ocr_hotkey.get("alt", False),
                                       on_change=lambda e: self._on_hotkey_change("ocr"), 
                                       disabled=not is_hotkey_supported or not ocr_hotkey_enabled)
        self.ocr_shift_cb = ft.Checkbox(label=_shift_label, value=ocr_hotkey.get("shift", True),
                                         on_change=lambda e: self._on_hotkey_change("ocr"), 
                                         disabled=not is_hotkey_supported or not ocr_hotkey_enabled)
        self.ocr_key_dropdown = workspace_dropdown(
            value=ocr_hotkey.get("key", "Q"),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            on_select=lambda e: self._on_hotkey_change("ocr"),
            width=80,
            dense=True,
            disabled=not is_hotkey_supported or not ocr_hotkey_enabled,
        )
        
        
        # 录屏快捷键开关
        self.record_hotkey_switch = workspace_switch(
            value=screen_record_hotkey_enabled and is_hotkey_supported,
            on_change=lambda e: self._on_hotkey_enabled_change("screen_record", e),
            disabled=not is_hotkey_supported,
        )
        
        # 录屏快捷键配置
        self.record_ctrl_cb = ft.Checkbox(label=_ctrl_label, value=screen_record_hotkey.get("ctrl", True),
                                           on_change=lambda e: self._on_hotkey_change("screen_record"), 
                                           disabled=not is_hotkey_supported or not screen_record_hotkey_enabled)
        self.record_alt_cb = ft.Checkbox(label=_alt_label, value=screen_record_hotkey.get("alt", False),
                                          on_change=lambda e: self._on_hotkey_change("screen_record"), 
                                          disabled=not is_hotkey_supported or not screen_record_hotkey_enabled)
        self.record_shift_cb = ft.Checkbox(label=_shift_label, value=screen_record_hotkey.get("shift", True),
                                            on_change=lambda e: self._on_hotkey_change("screen_record"), 
                                            disabled=not is_hotkey_supported or not screen_record_hotkey_enabled)
        self.record_key_dropdown = workspace_dropdown(
            value=screen_record_hotkey.get("key", "C"),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            on_select=lambda e: self._on_hotkey_change("screen_record"),
            width=80,
            dense=True,
            disabled=not is_hotkey_supported or not screen_record_hotkey_enabled,
        )

        # OCR 截图翻译快捷键开关与配置
        self.ocr_tr_hotkey_switch = workspace_switch(
            value=ocr_translate_hotkey_enabled and is_hotkey_supported,
            on_change=lambda e: self._on_hotkey_enabled_change("ocr_translate", e),
            disabled=not is_hotkey_supported,
        )
        self.ocr_tr_ctrl_cb = ft.Checkbox(
            label=_ctrl_label, value=ocr_translate_hotkey.get("ctrl", True),
            on_change=lambda e: self._on_hotkey_change("ocr_translate"),
            disabled=not is_hotkey_supported or not ocr_translate_hotkey_enabled,
        )
        self.ocr_tr_alt_cb = ft.Checkbox(
            label=_alt_label, value=ocr_translate_hotkey.get("alt", False),
            on_change=lambda e: self._on_hotkey_change("ocr_translate"),
            disabled=not is_hotkey_supported or not ocr_translate_hotkey_enabled,
        )
        self.ocr_tr_shift_cb = ft.Checkbox(
            label=_shift_label, value=ocr_translate_hotkey.get("shift", True),
            on_change=lambda e: self._on_hotkey_change("ocr_translate"),
            disabled=not is_hotkey_supported or not ocr_translate_hotkey_enabled,
        )
        self.ocr_tr_key_dropdown = workspace_dropdown(
            value=ocr_translate_hotkey.get("key", "T"),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            on_select=lambda e: self._on_hotkey_change("ocr_translate"),
            width=80,
            dense=True,
            disabled=not is_hotkey_supported or not ocr_translate_hotkey_enabled,
        )
        self.ocr_tr_lang_dropdown = workspace_dropdown(
            value=ocr_translate_target,
            options=[
                ft.dropdown.Option("zh-Hans", "简体中文"),
                ft.dropdown.Option("zh-Hant", "繁体中文"),
                ft.dropdown.Option("en", "英语"),
                ft.dropdown.Option("ja", "日语"),
                ft.dropdown.Option("ko", "韩语"),
            ],
            on_select=lambda e: self._on_ocr_translate_lang_change(e),
            width=116,
            dense=True,
            disabled=not is_hotkey_supported or not ocr_translate_hotkey_enabled,
        )

        # 剪贴板历史全局呼出快捷键开关与配置（类 Win+V 浮窗）
        self.clipboard_hotkey_switch = workspace_switch(
            value=clipboard_hotkey_enabled and is_hotkey_supported,
            on_change=lambda e: self._on_hotkey_enabled_change("clipboard", e),
            disabled=not is_hotkey_supported,
        )
        self.clipboard_ctrl_cb = ft.Checkbox(
            label=_ctrl_label, value=clipboard_hotkey.get("ctrl", True),
            on_change=lambda e: self._on_hotkey_change("clipboard"),
            disabled=not is_hotkey_supported or not clipboard_hotkey_enabled,
        )
        self.clipboard_alt_cb = ft.Checkbox(
            label=_alt_label, value=clipboard_hotkey.get("alt", False),
            on_change=lambda e: self._on_hotkey_change("clipboard"),
            disabled=not is_hotkey_supported or not clipboard_hotkey_enabled,
        )
        self.clipboard_shift_cb = ft.Checkbox(
            label=_shift_label, value=clipboard_hotkey.get("shift", True),
            on_change=lambda e: self._on_hotkey_change("clipboard"),
            disabled=not is_hotkey_supported or not clipboard_hotkey_enabled,
        )
        self.clipboard_key_dropdown = workspace_dropdown(
            value=clipboard_hotkey.get("key", "V"),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            on_select=lambda e: self._on_hotkey_change("clipboard"),
            width=80,
            dense=True,
            disabled=not is_hotkey_supported or not clipboard_hotkey_enabled,
        )
        self.clipboard_monitor_cb = ft.Checkbox(
            label="后台自动记录",
            value=bool(clipboard_monitor_enabled),
            on_change=self._on_clipboard_monitor_change,
        )
        self.clipboard_auto_paste_cb = ft.Checkbox(
            label="选中自动粘贴",
            value=bool(clipboard_auto_paste),
            on_change=self._on_clipboard_auto_paste_change,
        )

        # 随手记事本全局呼出快捷键开关与配置
        self.notepad_hotkey_switch = workspace_switch(
            value=notepad_hotkey_enabled and is_hotkey_supported,
            on_change=lambda e: self._on_hotkey_enabled_change("notepad", e),
            disabled=not is_hotkey_supported,
        )
        self.notepad_ctrl_cb = ft.Checkbox(
            label=_ctrl_label, value=notepad_hotkey.get("ctrl", True),
            on_change=lambda e: self._on_hotkey_change("notepad"),
            disabled=not is_hotkey_supported or not notepad_hotkey_enabled,
        )
        self.notepad_alt_cb = ft.Checkbox(
            label=_alt_label, value=notepad_hotkey.get("alt", False),
            on_change=lambda e: self._on_hotkey_change("notepad"),
            disabled=not is_hotkey_supported or not notepad_hotkey_enabled,
        )
        self.notepad_shift_cb = ft.Checkbox(
            label=_shift_label, value=notepad_hotkey.get("shift", True),
            on_change=lambda e: self._on_hotkey_change("notepad"),
            disabled=not is_hotkey_supported or not notepad_hotkey_enabled,
        )
        self.notepad_key_dropdown = workspace_dropdown(
            value=notepad_hotkey.get("key", "N"),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            on_select=lambda e: self._on_hotkey_change("notepad"),
            width=80,
            dense=True,
            disabled=not is_hotkey_supported or not notepad_hotkey_enabled,
        )

        def shortcut_row(switch, name, shortcut, fields):
            for f in fields:
                if isinstance(f, ft.Checkbox):
                    f.visual_density = ft.VisualDensity.COMPACT
            switch.label = name
            summary = ft.Text(self._get_hotkey_display(shortcut), size=12,
                              color=ft.Colors.PRIMARY if switch.value else ft.Colors.ON_SURFACE_VARIANT)
            options = ft.Row([ft.Row([field], tight=True) for field in fields],
                             spacing=4, run_spacing=6, wrap=True, visible=switch.value,
                             vertical_alignment=ft.CrossAxisAlignment.CENTER,
                             col={"xs": 12, "md": 8})
            row = ft.ResponsiveRow([
                ft.Row([switch, summary], spacing=8, wrap=True,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER,
                       col={"xs": 12, "md": 4}),
                options,
            ], spacing=8, run_spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)
            return row, summary, options

        ocr, self.ocr_hotkey_label, self.ocr_config_row = shortcut_row(
            self.ocr_hotkey_switch, "OCR 截图识别", ocr_hotkey,
            [self.ocr_ctrl_cb, self.ocr_alt_cb, self.ocr_shift_cb,
             self.ocr_key_dropdown],
        )
        record, self.record_hotkey_label, self.record_config_row = shortcut_row(
            self.record_hotkey_switch, "屏幕录制", screen_record_hotkey,
            [self.record_ctrl_cb, self.record_alt_cb, self.record_shift_cb, self.record_key_dropdown],
        )
        ocr_tr, self.ocr_tr_hotkey_label, self.ocr_tr_config_row = shortcut_row(
            self.ocr_tr_hotkey_switch, "OCR 截图翻译", ocr_translate_hotkey,
            [self.ocr_tr_ctrl_cb, self.ocr_tr_alt_cb, self.ocr_tr_shift_cb,
             self.ocr_tr_key_dropdown, self.ocr_tr_lang_dropdown],
        )
        clipboard_row, self.clipboard_hotkey_label, self.clipboard_config_row = shortcut_row(
            self.clipboard_hotkey_switch, "剪贴板历史浮窗", clipboard_hotkey,
            [self.clipboard_ctrl_cb, self.clipboard_alt_cb, self.clipboard_shift_cb,
             self.clipboard_key_dropdown, self.clipboard_monitor_cb, self.clipboard_auto_paste_cb],
        )
        notepad_row, self.notepad_hotkey_label, self.notepad_config_row = shortcut_row(
            self.notepad_hotkey_switch, "随手记事本浮窗", notepad_hotkey,
            [self.notepad_ctrl_cb, self.notepad_alt_cb, self.notepad_shift_cb,
             self.notepad_key_dropdown],
        )
        return ft.Container(ft.Column([
            ft.Text("全局快捷键", size=16, weight=ft.FontWeight.W_600),
            ft.Text("全局快捷键仅支持 Windows 和 macOS。", size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT, visible=not is_hotkey_supported),
            ocr, record, ocr_tr, clipboard_row, notepad_row,
        ], spacing=8))

    def _build_macos_permissions_section(self) -> ft.Container:
        """构建独立的「系统权限」标签页内容：悬浮拖入授权助手 + 同名/旧版冲突检测与清理 + 全 7 项权限状态。"""
        from utils.macos_permissions import get_responsible_app_info

        info = get_responsible_app_info()
        self._mac_perm_list_col = ft.Column(spacing=10)
        self._mac_conflict_col = ft.Column(spacing=6)
        self._refresh_macos_permissions_rows(update=False)
        self._refresh_macos_conflict_card(update=False)

        hero_actions: list[ft.Control] = [
            ft.FilledButton(
                "启动悬浮拖入授权助手",
                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                tooltip="弹出置顶于系统设置之上的悬浮卡片，按住应用图标直接拖入右侧权限列表，授权后自动变绿",
                on_click=lambda e: self._on_open_drag_perm_helper(),
            ),
        ]
        if info.get("is_dev"):
            hero_actions.append(
                ft.OutlinedButton(
                    "定位执行文件",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    tooltip="在 Finder 中定位当前 Python 可执行文件",
                    on_click=self._on_macos_reveal_executable,
                )
            )
        hero_actions.append(
            ft.OutlinedButton(
                "登录项设置",
                icon=ft.Icons.POWER_SETTINGS_NEW,
                tooltip="打开 macOS 登录项与后台扩展设置（管理开机自启动）",
                on_click=lambda e: self._on_macos_request_permission("login_items"),
            )
        )
        hero_actions.append(
            ft.TextButton(
                "刷新状态",
                icon=ft.Icons.REFRESH,
                on_click=lambda e: self._refresh_macos_permissions_rows(update=True, notify=True),
            )
        )

        hero_card = ft.Container(
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.PRIMARY),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.28, ft.Colors.PRIMARY)),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.DRAG_INDICATOR_ROUNDED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("最简授权方式：悬浮窗一键拖入", size=13.5, weight=ft.FontWeight.W_600, expand=True),
                            ft.Row(hero_actions, spacing=6, tight=True),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "点击「启动悬浮拖入授权助手」会同时打开 macOS 系统设置并在屏幕右侧常驻一张置顶浮卡；"
                        "按住浮卡中的应用图标直接拖进左侧隐私列表并勾选开关即可，授权生效后浮卡会自动变绿。",
                        size=11.5,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(
                        info.get("hint") or "",
                        size=11.5,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=6,
            ),
        )

        conflict_card = ft.Container(
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=17, color=ft.Colors.AMBER),
                            ft.Text("同名应用 / 旧版 MTools 冲突排查与 TCC 清理", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.OutlinedButton(
                                "重置旧版 MTools 权限记录",
                                icon=ft.Icons.RESTART_ALT,
                                tooltip="执行 tccutil reset All com.hgha.mtools，仅清除旧版 MTools 残留签名记录，不影响其他软件",
                                on_click=self._on_macos_reset_tcc,
                            ),
                            ft.TextButton(
                                "重新扫描",
                                icon=ft.Icons.SEARCH,
                                on_click=lambda e: self._refresh_macos_conflict_card(update=True, notify=True),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._mac_conflict_col,
                ],
                spacing=8,
            ),
        )

        perm_list_card = ft.Container(
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.VERIFIED_USER_OUTLINED, size=17, color=ft.Colors.PRIMARY),
                            ft.Text("全部功能所需 macOS 隐私权限", size=13, weight=ft.FontWeight.W_600, expand=True),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    self._mac_perm_list_col,
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    ft.Text(
                        "按需管理员提权说明：GitHub 加速写入 /etc/hosts、软件自动更新等操作会在执行时弹出 macOS 原生密码/触控 ID 框，无需提前预授权。",
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=8,
            ),
        )

        return ft.Container(
            ft.Column(
                [hero_card, conflict_card, perm_list_card],
                spacing=10,
            )
        )

    def _refresh_macos_conflict_card(self, *, update: bool = True, notify: bool = False) -> None:
        if not hasattr(self, "_mac_conflict_col"):
            return
        from utils.macos_permissions import detect_macos_app_conflicts, reveal_path_in_finder

        res = detect_macos_app_conflicts(use_spotlight=True)
        ctrls: list[ft.Control] = []

        if res.get("is_translocated"):
            ctrls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    border_radius=6,
                    bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.RED),
                    content=ft.Text(
                        "警告：当前应用正从 macOS 临时随机路径（App Translocation）运行，权限无法持久化，请先移入「应用程序」目录后重启。",
                        size=11.5,
                        color=ft.Colors.RED_300,
                    ),
                )
            )

        conflicts = res.get("conflicts") or []
        if conflicts:
            for item in conflicts:
                tag_txt = "其他同名应用" if item.get("kind") == "other_vendor_same_name" else "旧版 / 其它副本"
                tag_col = ft.Colors.RED if item.get("kind") == "other_vendor_same_name" else ft.Colors.AMBER
                ver = f" v{item['version']}" if item.get("version") else ""
                p_str = str(item.get("path") or "")
                ctrls.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        border_radius=7,
                        bgcolor=ft.Colors.with_opacity(0.10, tag_col),
                        border=ft.Border.all(0.75, ft.Colors.with_opacity(0.32, tag_col)),
                        content=ft.Row(
                            controls=[
                                ft.Column(
                                    controls=[
                                        ft.Row(
                                            [
                                                ft.Text(f"{item.get('name', 'MTools')}{ver}", size=12, weight=ft.FontWeight.W_600),
                                                ft.Container(
                                                    padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                                                    border_radius=6,
                                                    bgcolor=ft.Colors.with_opacity(0.18, tag_col),
                                                    content=ft.Text(tag_txt, size=10, weight=ft.FontWeight.W_600, color=tag_col),
                                                ),
                                                ft.Text(item.get("bundle_id") or "", size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                                            ],
                                            spacing=6,
                                            tight=True,
                                        ),
                                        ft.Text(f"{p_str}  ·  {item.get('reason', '')}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                                ft.TextButton(
                                    "Finder 定位",
                                    on_click=lambda e, target=p_str: reveal_path_in_finder(target),
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
        else:
            ctrls.append(
                ft.Text(
                    "未扫描到多余的同名或旧版 MTools.app 副本。如升级版本后遇到「开关已开但仍提示无权限」，"
                    "请先点击右侧「重置旧版 MTools 权限记录」，或在系统设置列表中选中旧条目点左下角「-」号移除后再拖入。",
                    size=11.5,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )

        if conflicts or res.get("is_adhoc_signed"):
            ctrls.append(
                ft.Text(
                    "处理建议：如果系统设置里已有旧版或同名 MTools 且开关勾选无效，请先点击「重置旧版 MTools 权限记录」（或在系统设置选中旧项点左下角「-」减号彻底删除），再用上方悬浮助手将正确图标拖入授权。",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )

        self._mac_conflict_col.controls = ctrls
        if update:
            try:
                self._page.update()
            except Exception:
                pass
        if notify:
            n = len(conflicts)
            self._show_snackbar(
                f"扫描完成：发现 {n} 个可能冲突的同名/旧版应用" if n else "扫描完成：未发现冲突的同名或旧版 MTools 应用",
                ft.Colors.ORANGE if n else ft.Colors.GREEN,
            )

    def _on_open_drag_perm_helper(self, pane: Optional[str] = None) -> None:
        from utils.macos_permission_helper import show_macos_permission_helper
        from utils.macos_permissions import get_all_macos_permissions

        target_pane = pane
        if not target_pane:
            for item in get_all_macos_permissions():
                if item.get("supports_drag") and item.get("granted") is False:
                    target_pane = str(item.get("pane") or "accessibility")
                    break
            target_pane = target_pane or "accessibility"

        def _on_helper_closed() -> None:
            async def _refresh_ui() -> None:
                try:
                    self._refresh_macos_permissions_rows(update=True, notify=False)
                except Exception:
                    pass
            page = getattr(self, "_page", None)
            if page is not None and hasattr(page, "run_task"):
                try:
                    page.run_task(_refresh_ui)
                    return
                except Exception:
                    pass
            try:
                self._refresh_macos_permissions_rows(update=True, notify=False)
            except Exception:
                pass

        if show_macos_permission_helper(target_pane, auto_open_settings=True, on_close=_on_helper_closed):
            self._show_snackbar("已启动置顶「拖入授权助手」并打开系统设置，按住图标直接拖入即可", ft.Colors.BLUE)

    def _on_macos_reset_tcc(self, e=None) -> None:
        from utils.macos_permissions import reset_macos_tcc_permission

        ok, msg = reset_macos_tcc_permission("all")
        self._refresh_macos_permissions_rows(update=True, notify=False)
        self._show_snackbar(msg, ft.Colors.GREEN if ok else ft.Colors.ORANGE)

    def _refresh_macos_permissions_rows(self, *, update: bool = True, notify: bool = False) -> None:
        if not hasattr(self, "_mac_perm_list_col"):
            return
        from utils.macos_permissions import get_all_macos_permissions

        items = get_all_macos_permissions()
        rows: list[ft.Control] = []
        for item in items:
            granted = item.get("granted")
            is_opt = bool(item.get("optional"))
            if granted is True:
                badge_text = "已授权"
                badge_color = ft.Colors.GREEN
            elif granted is False and not is_opt:
                badge_text = "未授权"
                badge_color = ft.Colors.AMBER
            elif granted is False and is_opt:
                badge_text = "可选开启"
                badge_color = ft.Colors.ON_SURFACE_VARIANT
            else:
                badge_text = "按需配置"
                badge_color = ft.Colors.ON_SURFACE_VARIANT

            badge = ft.Container(
                padding=ft.Padding.symmetric(horizontal=7, vertical=2),
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.14, badge_color),
                border=ft.Border.all(0.75, ft.Colors.with_opacity(0.35, badge_color)),
                content=ft.Text(badge_text, size=10.5, weight=ft.FontWeight.W_600, color=badge_color),
            )
            pane = str(item.get("pane") or "")
            tools_txt = str(item.get("tools") or "")
            detail_txt = str(item.get("detail") or "")
            sub_line = f"涉及功能：{tools_txt}  ·  {detail_txt}" if tools_txt else detail_txt

            row_btns: list[ft.Control] = []
            if item.get("supports_drag") and granted is not True:
                row_btns.append(
                    ft.FilledTonalButton(
                        "拖入授权",
                        icon=ft.Icons.DRAG_INDICATOR_ROUNDED,
                        on_click=lambda e, p=pane: self._on_open_drag_perm_helper(p),
                    )
                )
            row_btns.append(
                ft.OutlinedButton(
                    "已就绪" if granted is True else str(item.get("action_label") or "打开设置"),
                    on_click=lambda e, p=pane: self._on_macos_request_permission(p),
                    disabled=bool(granted is True),
                )
            )
            rows.append(
                ft.Row(
                    controls=[
                        ft.Column(
                            controls=[
                                ft.Row(
                                    [ft.Text(item["title"], size=12.5, weight=ft.FontWeight.W_500), badge],
                                    spacing=6,
                                    tight=True,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(sub_line, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Row(row_btns, spacing=6, tight=True),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
        self._mac_perm_list_col.controls = rows
        if update:
            try:
                self._page.update()
            except Exception:
                pass
        if notify:
            detectable = [x for x in items if x.get("granted") is not None and not x.get("optional")]
            granted_cnt = sum(1 for x in detectable if x.get("granted") is True)
            self._show_snackbar(
                f"已刷新 macOS 权限状态（核心可检测权限已授权 {granted_cnt}/{len(detectable)} 项）",
                ft.Colors.GREEN if detectable and granted_cnt == len(detectable) else ft.Colors.BLUE,
            )

    def _on_macos_request_permission(self, pane: str) -> None:
        from utils.macos_permissions import bundle_declares_usage_description, request_macos_permission

        labels = {
            "screen_recording": "屏幕录制",
            "accessibility": "辅助功能",
            "camera": "摄像头",
            "microphone": "麦克风",
            "automation": "自动化（控制终端）",
            "local_network": "本地网络",
            "full_disk_access": "完全磁盘访问",
            "files_and_folders": "文件与文件夹",
            "notifications": "桌面通知",
            "login_items": "登录项与扩展",
        }
        title = labels.get(pane, pane)

        if pane == "camera" and not bundle_declares_usage_description("NSCameraUsageDescription"):
            self._show_snackbar(
                "当前已安装的 MTools.app 外壳缺少摄像头权限声明（增量更新不会替换外层 Info.plist），请更新完整安装包后即可弹出系统摄像头授权",
                ft.Colors.ORANGE,
            )
            return

        def _worker() -> None:
            res = request_macos_permission(pane, open_settings=True)
            if res is True:
                msg = f"{title}权限已就绪"
                col = ft.Colors.GREEN
            elif res is False:
                msg = f"已请求「{title}」授权并打开系统设置，勾选后请点击「刷新状态」"
                col = ft.Colors.ORANGE
            else:
                msg = f"已为您打开 macOS「{title}」系统设置"
                col = ft.Colors.BLUE
            async def _apply_result() -> None:
                self._refresh_macos_permissions_rows(update=True, notify=False)
                self._show_snackbar(msg, col)
            page = getattr(self, "_page", None)
            if page is not None and hasattr(page, "run_task"):
                try:
                    page.run_task(_apply_result)
                    return
                except Exception:
                    pass
            self._refresh_macos_permissions_rows(update=True, notify=False)
            self._show_snackbar(msg, col)

        threading.Thread(target=_worker, daemon=True, name=f"mac-perm-{pane}").start()

    def _on_macos_reveal_executable(self, e=None) -> None:
        from utils.macos_permissions import reveal_executable_in_finder

        if reveal_executable_in_finder():
            self._show_snackbar("已在 Finder 中定位执行文件，可直接拖入 macOS 隐私权限列表", ft.Colors.BLUE)

    def _on_ocr_translate_lang_change(self, e) -> None:
        if hasattr(self, "ocr_tr_lang_dropdown") and self.ocr_tr_lang_dropdown.value:
            self.config_service.set_config_value("ocr_translate_target_lang", self.ocr_tr_lang_dropdown.value)
            self.config_service.save_config()

    def _on_clipboard_monitor_change(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_monitor_enabled", enabled)
        self.config_service.save_config()
        try:
            svc = getattr(self._page, "_clipboard_history_service", None)
            if svc is not None:
                if enabled:
                    svc.start_monitoring()
                else:
                    svc.stop_monitoring()
        except Exception as ex:
            logger.warning(f"切换后台剪贴板监听失败: {ex}")

    def _on_clipboard_auto_paste_change(self, e) -> None:
        enabled = bool(e.control.value)
        self.config_service.set_config_value("clipboard_auto_paste", enabled)
        self.config_service.save_config()
        if enabled and sys.platform == "darwin":
            from utils.macos_permissions import can_auto_paste_macos

            if not can_auto_paste_macos():
                self._refresh_macos_permissions_rows(update=True, notify=False)
                self._show_snackbar(
                    "已开启自动粘贴；请切换到顶部「系统权限」标签页一键拖入授予辅助功能权限后生效",
                    ft.Colors.ORANGE,
                )

    def _on_hotkey_change(self, hotkey_type: str) -> None:
        """处理快捷键变化。"""
        if hotkey_type == "ocr":
            config = {
                "ctrl": self.ocr_ctrl_cb.value,
                "alt": self.ocr_alt_cb.value,
                "shift": self.ocr_shift_cb.value,
                "key": self.ocr_key_dropdown.value,
            }
            self.config_service.set_config_value("ocr_hotkey", config)
            if hasattr(self, 'ocr_hotkey_label'):
                self.ocr_hotkey_label.value = self._get_hotkey_display(config)
        elif hotkey_type == "screen_record":
            config = {
                "ctrl": self.record_ctrl_cb.value,
                "alt": self.record_alt_cb.value,
                "shift": self.record_shift_cb.value,
                "key": self.record_key_dropdown.value,
            }
            self.config_service.set_config_value("screen_record_hotkey", config)
            if hasattr(self, 'record_hotkey_label'):
                self.record_hotkey_label.value = self._get_hotkey_display(config)
        elif hotkey_type == "ocr_translate":
            config = {
                "ctrl": self.ocr_tr_ctrl_cb.value,
                "alt": self.ocr_tr_alt_cb.value,
                "shift": self.ocr_tr_shift_cb.value,
                "key": self.ocr_tr_key_dropdown.value,
            }
            self.config_service.set_config_value("ocr_translate_hotkey", config)
            if hasattr(self, 'ocr_tr_hotkey_label'):
                self.ocr_tr_hotkey_label.value = self._get_hotkey_display(config)
        elif hotkey_type == "clipboard":
            config = {
                "ctrl": self.clipboard_ctrl_cb.value,
                "alt": self.clipboard_alt_cb.value,
                "shift": self.clipboard_shift_cb.value,
                "key": self.clipboard_key_dropdown.value,
            }
            self.config_service.set_config_value("clipboard_hotkey", config)
            if hasattr(self, 'clipboard_hotkey_label'):
                self.clipboard_hotkey_label.value = self._get_hotkey_display(config)
        elif hotkey_type == "notepad":
            config = {
                "ctrl": self.notepad_ctrl_cb.value,
                "alt": self.notepad_alt_cb.value,
                "shift": self.notepad_shift_cb.value,
                "key": self.notepad_key_dropdown.value,
            }
            self.config_service.set_config_value("notepad_hotkey", config)
            if hasattr(self, 'notepad_hotkey_label'):
                self.notepad_hotkey_label.value = self._get_hotkey_display(config)
        
        self.config_service.save_config()
        
        # 重启全局热键服务以应用新配置
        self._restart_global_hotkey_service()
        
        try:
            self._page.update()
        except Exception:
            pass

    def _restart_global_hotkey_service(self) -> None:
        """重启全局热键服务。"""
        try:
            # 尝试从 main_view 获取全局热键服务
            if self._page and self._page.controls:
                main_view = self._page.controls[0]
                if hasattr(main_view, 'global_hotkey_service'):
                    service = main_view.global_hotkey_service
                    if service:
                        # 检查是否有任一功能启用
                        ocr_enabled = self.config_service.get_config_value("ocr_hotkey_enabled", True)
                        record_enabled = self.config_service.get_config_value("screen_record_hotkey_enabled", True)
                        ocr_tr_enabled = self.config_service.get_config_value("ocr_translate_hotkey_enabled", True)
                        clipboard_enabled = self.config_service.get_config_value("clipboard_hotkey_enabled", True)
                        notepad_enabled = self.config_service.get_config_value("notepad_hotkey_enabled", True)
                        
                        if ocr_enabled or record_enabled or ocr_tr_enabled or clipboard_enabled or notepad_enabled:
                            service.restart()
                            logger.info("全局热键服务已重启")
                        else:
                            service.stop()
                            logger.info("全局热键服务已停止")
        except Exception as ex:
            logger.warning(f"重启全局热键服务失败: {ex}")

    def _on_hotkey_enabled_change(self, func_type: str, e) -> None:
        """处理快捷功能开关变化。
        
        Args:
            func_type: 功能类型，"ocr" 或 "screen_record"
            e: 事件对象
        """
        enabled = e.control.value
        config_key = f"{func_type}_hotkey_enabled"
        self.config_service.set_config_value(config_key, enabled)
        self.config_service.save_config()
        
        if func_type == "ocr":
            # 更新 OCR 相关控件状态
            if hasattr(self, 'ocr_ctrl_cb'):
                self.ocr_ctrl_cb.disabled = not enabled
                self.ocr_alt_cb.disabled = not enabled
                self.ocr_shift_cb.disabled = not enabled
                self.ocr_key_dropdown.disabled = not enabled
            if hasattr(self, 'ocr_config_row'):
                self.ocr_config_row.visible = enabled
            if hasattr(self, 'ocr_hotkey_label'):
                self.ocr_hotkey_label.color = ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT
        elif func_type == "screen_record":
            # 更新录屏相关控件状态
            if hasattr(self, 'record_ctrl_cb'):
                self.record_ctrl_cb.disabled = not enabled
                self.record_alt_cb.disabled = not enabled
                self.record_shift_cb.disabled = not enabled
                self.record_key_dropdown.disabled = not enabled
            if hasattr(self, 'record_config_row'):
                self.record_config_row.visible = enabled
            if hasattr(self, 'record_hotkey_label'):
                self.record_hotkey_label.color = ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT
        elif func_type == "ocr_translate":
            if hasattr(self, 'ocr_tr_ctrl_cb'):
                self.ocr_tr_ctrl_cb.disabled = not enabled
                self.ocr_tr_alt_cb.disabled = not enabled
                self.ocr_tr_shift_cb.disabled = not enabled
                self.ocr_tr_key_dropdown.disabled = not enabled
                self.ocr_tr_lang_dropdown.disabled = not enabled
            if hasattr(self, 'ocr_tr_config_row'):
                self.ocr_tr_config_row.visible = enabled
            if hasattr(self, 'ocr_tr_hotkey_label'):
                self.ocr_tr_hotkey_label.color = ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT
        elif func_type == "clipboard":
            if hasattr(self, 'clipboard_ctrl_cb'):
                self.clipboard_ctrl_cb.disabled = not enabled
                self.clipboard_alt_cb.disabled = not enabled
                self.clipboard_shift_cb.disabled = not enabled
                self.clipboard_key_dropdown.disabled = not enabled
            if hasattr(self, 'clipboard_config_row'):
                self.clipboard_config_row.visible = enabled
            if hasattr(self, 'clipboard_hotkey_label'):
                self.clipboard_hotkey_label.color = ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT
        elif func_type == "notepad":
            if hasattr(self, 'notepad_ctrl_cb'):
                self.notepad_ctrl_cb.disabled = not enabled
                self.notepad_alt_cb.disabled = not enabled
                self.notepad_shift_cb.disabled = not enabled
                self.notepad_key_dropdown.disabled = not enabled
            if hasattr(self, 'notepad_config_row'):
                self.notepad_config_row.visible = enabled
            if hasattr(self, 'notepad_hotkey_label'):
                self.notepad_hotkey_label.color = ft.Colors.PRIMARY if enabled else ft.Colors.ON_SURFACE_VARIANT
        
        # 重启热键服务
        self._restart_global_hotkey_service()
        
        try:
            self._page.update()
        except Exception:
            pass
