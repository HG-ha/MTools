# -*- coding: utf-8 -*-
"""设置视图模块。

提供应用设置界面，包括数据目录设置、主题设置等。
等待后续优化...
"""

from pathlib import Path
from typing import Optional, List, Dict
import threading
import os
import sys
import platform
import webbrowser
from utils import logger
from utils.file_utils import get_system_fonts, pick_files, get_directory_path, save_file

import flet as ft
from components.workspace_ui import workspace_dropdown, workspace_switch, workspace_text_field, workspace_panel
from components.surface import COMPONENT_SURFACES, SurfaceContainer, SurfaceTextField, SurfaceDropdown, normalized_opacity
import httpx

from constants import (
    APP_VERSION,
    BUILD_CUDA_VARIANT,
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PRIMARY_COLOR,
)
from services import ConfigService, UpdateService, UpdateInfo, UpdateStatus
from services.auto_updater import AutoUpdater
from constants import APP_DESCRIPTION, OFFICIAL_QQ_GROUP
from constants.app_config import DEFAULT_COMPONENT_OPACITIES


def get_full_version_string() -> str:
    """获取完整的版本字符串（包含 CUDA 变体信息）。
    
    Returns:
        完整版本字符串，例如：
        - "0.0.2-beta" (标准版)
        - "0.0.2-beta (CUDA)" (CUDA版)
        - "0.0.2-beta (CUDA Full)" (CUDA Full版)
    """
    version = APP_VERSION
    
    if BUILD_CUDA_VARIANT == 'cuda':
        return f"{version} (CUDA)"
    elif BUILD_CUDA_VARIANT == 'cuda_full':
        return f"{version} (CUDA Full)"
    else:
        return version


class SettingsView(ft.Container):
    """设置视图类。
    
    提供应用设置功能，包括：
    - 数据存储目录设置
    - 默认/自定义目录切换
    - 目录浏览和选择
    """

    def __init__(self, page: ft.Page, config_service: ConfigService) -> None:
        """初始化设置视图。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例
        """
        super().__init__()
        self._page: ft.Page = page
        self._saved_page: ft.Page = page  # 保存页面引用,防止在布局重建后丢失
        self.config_service: ConfigService = config_service
        page._surface_config = config_service
        self.expand: bool = True
        # 左右边距使用 PADDING_LARGE
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 必应壁纸相关变量
        self.bing_wallpapers: List[Dict] = []  # 存储8张壁纸信息
        self.current_wallpaper_index: int = 0  # 当前壁纸索引
        self.auto_switch_timer: Optional[threading.Timer] = None  # 自动切换定时器
        
        # 恢复自定义字体（如果之前已设置）- 提前调用以验证字体有效性
        self._restore_custom_font()
        
        # 创建UI组件
        self._build_ui()
        
        self._building_sections = False

        # 恢复自动切换状态（如果之前已启用）
        self._restore_auto_switch_state()
        
        # 初始化文件选择器
        self._init_file_picker()

    def _init_file_picker(self) -> None:
        """初始化文件选择器（由 MainView 统一挂载共享实例）。"""
        pass
    
    def _safe_page_update(self) -> None:
        """安全更新页面，避免会话关闭时抛出异常。"""
        page = getattr(self, "_saved_page", self._page)
        if not page:
            return
        # 设置页未显示时不触发全局刷新，避免拖慢其他界面交互
        if getattr(page, "route", "") != "/settings":
            return
        try:
            page.update()
        except RuntimeError:
            pass
    
    def _restore_custom_font(self) -> None:
        """恢复自定义字体（在初始化时调用）。"""
        try:
            custom_font_file = self.config_service.get_config_value("custom_font_file", None)
            
            if custom_font_file:
                from pathlib import Path
                font_path = Path(custom_font_file)
                
                # 获取字体名称
                font_name = font_path.stem
                custom_font_key = f"CustomFont_{font_name}"
                
                # 检查当前使用的字体是否是这个自定义字体
                current_font = self.config_service.get_config_value("font_family", "System")
                is_using_custom_font = current_font == custom_font_key
                
                if font_path.exists():
                    # 将字体添加到页面（即使当前不使用，也加载以便切换时可用；重新赋值 dict 以触发 Flet 1.0 脏属性同步）
                    fonts_map = dict(getattr(self._page, "fonts", None) or {})
                    fonts_map[custom_font_key] = str(font_path)
                    self._page.fonts = fonts_map
                    # 不在 init 阶段调用 page.update()，让外部统一刷新
                    
                    # 只有当前正在使用这个自定义字体时，才记录恢复日志
                    if is_using_custom_font:
                        logger.info(f"成功恢复自定义字体: {custom_font_file}")
                else:
                    logger.warning(f"自定义字体文件不存在: {custom_font_file}")
                    # 清除无效的字体配置
                    self.config_service.set_config_value("custom_font_file", None)
                    
                    # 如果当前字体设置了这个自定义字体，重置为系统默认
                    if is_using_custom_font:
                        self.config_service.set_config_value("font_family", "System")
                        logger.info("因自定义字体文件丢失，已重置为系统默认字体")
                    
        except Exception as e:
            logger.error(f"恢复自定义字体失败: {e}")
    
    def _restore_auto_switch_state(self) -> None:
        """恢复自动切换状态（在初始化时调用）。"""
        auto_switch_enabled = self.config_service.get_config_value("wallpaper_auto_switch", False)
        current_bg = self.config_service.get_config_value("background_image", None)
        
        # 检查当前背景是否是必应壁纸URL（包含bing.com）
        is_bing_wallpaper = current_bg and isinstance(current_bg, str) and "bing.com" in current_bg.lower()
        
        if auto_switch_enabled or is_bing_wallpaper:
            # 如果启用了自动切换，或者当前使用的是必应壁纸，则自动获取壁纸列表
            # 使用异步任务获取，避免阻塞UI启动
            async def async_fetch_wallpapers():
                import asyncio
                wallpapers = await asyncio.to_thread(self._fetch_bing_wallpaper)
                if wallpapers:
                    self.bing_wallpapers = wallpapers
                    
                    # 尝试找到当前壁纸在列表中的位置
                    if is_bing_wallpaper:
                        for i, wp in enumerate(wallpapers):
                            if wp["url"] == current_bg:
                                self.current_wallpaper_index = i
                                break
                    
                    # 更新UI
                    self._update_wallpaper_info_ui()
                    
                    # 如果启用了自动切换，启动定时器
                    if auto_switch_enabled:
                        interval = self.config_service.get_config_value("wallpaper_switch_interval", 30)
                        self._start_auto_switch(interval)
            
            self._page.run_task(async_fetch_wallpapers)
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        self._deferred_section_plan = []

        def section(builder):
            placeholder = self._build_deferred_section_placeholder("加载中…")
            self._deferred_section_plan.append((placeholder, builder))
            return placeholder

        def storage_and_performance():
            return ft.ResponsiveRow([
                ft.Column([
                    section(self._build_data_dir_section),
                    section(self._build_output_settings_section),
                    section(self._build_storage_cleanup_section),
                ], spacing=8, col={"xs": 12, "lg": 6}),
                ft.Column([section(self._build_gpu_acceleration_section), section(self._build_performance_optimization_section)],
                          spacing=8, col={"xs": 12, "lg": 6}),
            ], breakpoints={"xs": 0, "lg": 880}, spacing=24, run_spacing=12,
               vertical_alignment=ft.CrossAxisAlignment.START)

        group_builders: dict[str, list] = {
            "通用": [self._build_interface_section, self._build_hotkey_section, self._build_about_section],
        }
        if sys.platform == "darwin":
            group_builders["系统权限"] = [self._build_macos_permissions_section]
        group_builders.update({
            "外观": [self._build_theme_mode_section, self._build_theme_color_section,
                   self._build_appearance_section, self._build_font_section],
            "壁纸": [self._build_wallpaper_section],
            "存储与性能": [],
            "MCP 服务": [self._build_mcp_section],
        })
        groups = {}
        for index, (name, builders) in enumerate(group_builders.items()):
            first = len(self._deferred_section_plan)
            groups[name] = [storage_and_performance()] if name == "存储与性能" else [section(b) for b in builders]
            for placeholder, _ in self._deferred_section_plan[first:]:
                placeholder.data = index
        self._active_settings_tab = 0
        pages = [
            ft.Column(controls, key=f"settings-{name}", scroll=ft.ScrollMode.AUTO, spacing=8,
                      horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
            for name, controls in groups.items()
        ]

        self.content = ft.Tabs(
            length=len(groups), expand=True, on_change=self._on_settings_tab_change,
            content=ft.Column([
                ft.Row([
                    ft.Text("设置", size=20, weight=ft.FontWeight.W_600),
                    ft.TabBar(
                        tabs=[ft.Tab(label=name, height=38) for name in groups],
                        expand=True, tab_alignment=ft.TabAlignment.START,
                        divider_color=ft.Colors.TRANSPARENT,
                    ),
                    ft.TextButton("扩展管理", icon=ft.Icons.EXTENSION_OUTLINED,
                                  on_click=self._open_extension_manager),
                    ft.TextButton("模型管理", icon=ft.Icons.INVENTORY_2_OUTLINED,
                                  on_click=self._open_model_manager),
                ], spacing=12),
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                ft.TabBarView(controls=pages, expand=True),
            ], spacing=8, expand=True),
        )

    def _open_model_manager(self, _):
        from components.model_manager import show_model_manager
        show_model_manager(self._page, self.config_service)

    def _open_extension_manager(self, _):
        from components.extension_manager import show_extension_manager
        show_extension_manager(self._page, self.config_service)

    def _build_deferred_section_placeholder(self, text: str) -> ft.Container:
        return ft.Container(ft.Row([
            ft.ProgressRing(width=16, height=16, stroke_width=2),
            ft.Text(text, size=13),
        ], spacing=8))

    def did_mount(self) -> None:
        self._schedule_deferred_sections_build()

    def _on_settings_tab_change(self, event) -> None:
        self._active_settings_tab = event.control.selected_index
        self._schedule_deferred_sections_build()

    def _schedule_deferred_sections_build(self) -> None:
        if self._building_sections or not self._deferred_section_plan:
            return
        self._building_sections = True

        async def build_sections():
            import asyncio
            try:
                while self._saved_page.route == "/settings":
                    pending = next((item for item in self._deferred_section_plan
                                    if item[0].data == self._active_settings_tab), None)
                    if pending is None:
                        break
                    self._deferred_section_plan.remove(pending)
                    placeholder, builder = pending
                    try:
                        self._apply_section_to_placeholder(placeholder, await asyncio.to_thread(builder))
                    except Exception as ex:
                        logger.error(f"构建设置分区失败: {builder.__name__}, error={ex}")
                        self._set_section_load_failed(placeholder, "该分区加载失败")
                    if self._saved_page.route == "/settings" and self.parent is not None:
                        placeholder.update()
                    await asyncio.sleep(0)
            finally:
                self._building_sections = False

        self._saved_page.run_task(build_sections)

    def _apply_section_to_placeholder(self, target: ft.Container, section: ft.Container) -> None:
        """把实际分区样式与内容应用到占位容器。"""
        target.content = section.content
        target.bgcolor = None
        target.border = None
        target.border_radius = None
        target.padding = ft.Padding.symmetric(vertical=4)
        target.margin = section.margin
        target.alignment = section.alignment
    
    def _set_section_load_failed(self, target: ft.Container, text: str) -> None:
        """设置分区加载失败占位。"""
        target.content = ft.Row(
            controls=[
                ft.Icon(ft.Icons.ERROR_OUTLINE, color=ft.Colors.ERROR, size=18),
                ft.Text(text, size=13, color=ft.Colors.ERROR),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        target.border = ft.Border.all(1, ft.Colors.ERROR_CONTAINER)
        target.padding = PADDING_MEDIUM
    
    def _build_theme_mode_section(self) -> ft.Container:
        modes = [("system", "跟随系统"), ("light", "浅色"), ("dark", "深色")]
        group = ft.RadioGroup(
            value=self.config_service.get_config_value("theme_mode", "system"),
            content=ft.Row([ft.Radio(value=value, label=name) for value, name in modes], spacing=12),
            on_change=lambda e: self._on_theme_mode_container_click(e.control.value),
        )
        self.theme_mode_group = group
        return ft.Container(ft.Row([
            ft.Text("主题模式", size=13, width=90), group,
        ], spacing=8))

    def _on_theme_mode_container_click(self, mode: str) -> None:
        """主题模式容器点击事件处理。
        
        Args:
            mode: 主题模式 ("system", "light", "dark")
        """
        # 保存到配置
        if self.config_service.set_config_value("theme_mode", mode):
            # 通过 _saved_page 获取页面引用(因为 self._page 可能在布局重建后失效)
            page = getattr(self, '_saved_page', self._page)
            # 立即应用主题模式
            if page:
                if mode == "system":
                    page.theme_mode = ft.ThemeMode.SYSTEM
                elif mode == "light":
                    page.theme_mode = ft.ThemeMode.LIGHT
                else:  # dark
                    page.theme_mode = ft.ThemeMode.DARK
            
            if page:
                main_view = getattr(page, "_main_view", None)
                if main_view is not None:
                    main_view.title_bar._update_theme_icon()
                page.update()
            self._show_snackbar(f"已切换到{self._get_mode_name(mode)}", ft.Colors.GREEN)
        else:
            self._show_snackbar("主题模式更新失败", ft.Colors.RED)
    
    def _get_mode_name(self, mode: str) -> str:
        """获取主题模式的中文名称。
        
        Args:
            mode: 主题模式
        
        Returns:
            中文名称
        """
        mode_names = {
            "system": "跟随系统",
            "light": "浅色模式",
            "dark": "深色模式",
        }
        return mode_names.get(mode, mode)
    
    # ========== 快捷功能相关 ==========
    
    # 可用的主键列表
    AVAILABLE_KEYS = [
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
        "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M",
        "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
    ]
    
    # Windows 虚拟键码映射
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
        _ctrl_label = "⌃ Control" if is_mac else "Ctrl"
        _alt_label = "⌥ Option" if is_mac else "Alt"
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
            width=140,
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
            switch.label = name
            summary = ft.Text(self._get_hotkey_display(shortcut), size=12,
                              color=ft.Colors.PRIMARY if switch.value else ft.Colors.ON_SURFACE_VARIANT)
            options = ft.Row([ft.Row([field], tight=True) for field in fields],
                             spacing=6, run_spacing=6, wrap=True, visible=switch.value,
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
        from utils.macos_permissions import request_macos_permission

        res = request_macos_permission(pane, open_settings=True)
        labels = {
            "screen_recording": "屏幕录制",
            "accessibility": "辅助功能",
            "microphone": "麦克风",
            "automation": "自动化（控制终端）",
            "local_network": "本地网络",
            "full_disk_access": "完全磁盘访问",
            "files_and_folders": "文件与文件夹",
            "notifications": "桌面通知",
            "login_items": "登录项与扩展",
        }
        title = labels.get(pane, pane)
        if res is True:
            msg = f"{title}权限已就绪"
            col = ft.Colors.GREEN
        elif res is False:
            msg = f"已请求「{title}」授权并打开系统设置，勾选后请点击「刷新状态」"
            col = ft.Colors.ORANGE
        else:
            msg = f"已为您打开 macOS「{title}」系统设置"
            col = ft.Colors.BLUE
        self._refresh_macos_permissions_rows(update=True, notify=False)
        self._show_snackbar(msg, col)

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
    
    
    
    def _build_data_dir_section(self) -> ft.Container:
        """构建数据目录设置部分。
        
        Returns:
            数据目录设置容器
        """
        # 分区标题
        section_title: ft.Text = ft.Text(
            "数据存储",
            size=16,
            weight=ft.FontWeight.W_600,
        )
        
        # 当前数据目录显示
        current_dir: Path = self.config_service.get_data_dir()
        default_dir: Path = self.config_service._get_default_data_dir()
        
        # 实际检查目录是否为默认目录
        is_custom: bool = (current_dir != default_dir)
        
        # 如果配置与实际不符，更新配置
        config_is_custom = self.config_service.get_config_value("use_custom_dir", False)
        if config_is_custom != is_custom:
            self.config_service.set_config_value("use_custom_dir", is_custom)
        
        self.data_dir_text: ft.Text = ft.Text(
            str(current_dir),
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            selectable=True,
        )
        self.models_dir_text = ft.Text(
            f"模型目录：{self.config_service.get_models_dir()}", size=12,
            color=ft.Colors.ON_SURFACE_VARIANT, selectable=True,
        )
        
        # 目录类型单选按钮
        self.dir_type_radio: ft.RadioGroup = ft.RadioGroup(
            content=ft.Row(
                controls=[
                    ft.Radio(
                        value="default",
                        label="默认路径",
                    ),
                    ft.Radio(
                        value="custom",
                        label="自定义路径",
                    ),
                ],
                tight=True, spacing=PADDING_MEDIUM,
            ),
            value="custom" if is_custom else "default",
            on_change=self._on_dir_type_change,
        )
        
        # 浏览按钮
        browse_button: ft.Button = ft.Button(
            content="浏览...",
            icon=ft.Icons.FOLDER_OPEN,
            on_click=self._on_browse_click,
            disabled=not is_custom,
        )
        
        self.browse_button: ft.Button = browse_button
        
        # 打开目录按钮
        open_dir_button: ft.OutlinedButton = ft.OutlinedButton(
            content="打开数据目录",
            icon=ft.Icons.FOLDER,
            on_click=self._on_open_dir_click,
        )
        
        return ft.Container(ft.Column([
            section_title,
            ft.Row([self.dir_type_radio, browse_button, open_dir_button], spacing=10, wrap=True),
            self.data_dir_text,
            self.models_dir_text,
            ft.Text("模型、处理结果和临时文件共用数据目录。请选择空间充足的独立目录。",
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.Divider(height=12, color=ft.Colors.OUTLINE_VARIANT),
            ft.Row([
                ft.Text("配置备份", size=16, weight=ft.FontWeight.W_600),
                ft.OutlinedButton("导出配置", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_export_config),
                ft.OutlinedButton("导入配置", icon=ft.Icons.DOWNLOAD, on_click=self._on_import_config),
            ], spacing=12, wrap=True),
            ft.Text("配置导出为明文 JSON，可用于备份或迁移。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=6))

    def _build_output_settings_section(self) -> ft.Container:
        """构建输出文件设置部分。
        
        Returns:
            输出文件设置容器
        """
        # 分区标题
        section_title: ft.Text = ft.Text(
            "输出文件",
            size=16,
            weight=ft.FontWeight.W_600,
        )
        
        # 获取当前设置
        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        
        # 文件已存在时添加序号选项
        self.add_sequence_checkbox = ft.Checkbox(
            label="文件已存在时添加序号（不覆盖原文件）",
            value=add_sequence,
            on_change=self._on_add_sequence_change,
        )
        
        return ft.Container(ft.Column([
            section_title, self.add_sequence_checkbox,
            ft.Text("关闭时，所有工具会覆盖同名输出文件。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=4))

    def _on_add_sequence_change(self, e: ft.ControlEvent) -> None:
        """文件已存在时添加序号选项变更。"""
        self.config_service.set_config_value("output_add_sequence", e.control.value)

    @staticmethod
    def _format_storage_size(num_bytes: int) -> str:
        """格式化字节数为易读容量字符串。"""
        val = max(0, int(num_bytes))
        if val < 1024:
            return f"{val} B"
        if val < 1024 * 1024:
            return f"{val / 1024:.1f} KB"
        if val < 1024 * 1024 * 1024:
            return f"{val / (1024 * 1024):.2f} MB"
        return f"{val / (1024 * 1024 * 1024):.2f} GB"

    def scan_storage_usage(self) -> dict:
        """扫描当前数据目录的分类占用与可安全清理项（跳过活跃/暂停中的下载任务）。"""
        import os
        import re

        data_dir = self.config_service.get_data_dir()
        models_dir = (
            self.config_service.get_models_dir()
            if hasattr(self.config_service, "get_models_dir")
            else (data_dir / "models")
        )
        temp_dir = (
            self.config_service.get_temp_dir()
            if hasattr(self.config_service, "get_temp_dir")
            else (data_dir / "temp")
        )
        tools_dir = data_dir / "tools"
        output_dir = (
            self.config_service.get_output_dir()
            if hasattr(self.config_service, "get_output_dir")
            else (data_dir / "output")
        )
        local_ai_dir = data_dir / "local_ai"

        protected_part_dirs: set[Path] = set()
        has_active_store_job = False
        try:
            from services.gguf_model_service import GgufModelService
            gguf_svc = GgufModelService.instance(self.config_service)
            for model_id, task in list(gguf_svc.tasks.items()):
                if task.state in ("queued", "downloading", "paused"):
                    repo_id = model_id.rsplit(":", 1)[0]
                    slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
                    protected_part_dirs.add((gguf_svc.models_root / slug).resolve())
        except Exception:
            pass

        try:
            from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store
            from services.extension_store import get_extension_store
            ms = get_model_store(self.config_service)
            es = get_extension_store(self.config_service)
            if any(j.state in ACTIVE_DOWNLOAD_STATES for j in [*ms.jobs.copy().values(), *es.jobs.copy().values()]):
                has_active_store_job = True
        except Exception:
            pass

        def _dir_size(root: Path) -> int:
            total = 0
            try:
                for dirpath, _, filenames in os.walk(root):
                    for fn in filenames:
                        fp = Path(dirpath) / fn
                        try:
                            if not fp.is_symlink():
                                total += fp.stat().st_size
                        except OSError:
                            pass
            except OSError:
                pass
            return total

        formal_models_bytes = 0
        model_cache_bytes = 0
        temp_bytes = 0
        temp_items: list[tuple[Path, int]] = []
        model_cache_items: list[tuple[Path, int]] = []

        if models_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(models_dir, topdown=True):
                cur_dir = Path(dirpath)
                if ".coreml_cache" in dirnames:
                    dirnames.remove(".coreml_cache")
                    cml_dir = cur_dir / ".coreml_cache"
                    sz = _dir_size(cml_dir)
                    model_cache_bytes += sz
                    model_cache_items.append((cml_dir, sz))

                resolved_cur = cur_dir.resolve()
                is_protected_dir = any(
                    resolved_cur == pdir or pdir in resolved_cur.parents
                    for pdir in protected_part_dirs
                )

                for fn in filenames:
                    if fn == ".DS_Store":
                        continue
                    fp = cur_dir / fn
                    try:
                        if fp.is_symlink():
                            continue
                        sz = fp.stat().st_size
                    except OSError:
                        continue

                    lower_fn = fn.lower()
                    if lower_fn.endswith(".optimized.onnx") or ".cml_fused_" in lower_fn:
                        model_cache_bytes += sz
                        model_cache_items.append((fp, sz))
                    elif lower_fn.endswith((".part", ".tmp", ".download")):
                        if not is_protected_dir and not has_active_store_job:
                            temp_bytes += sz
                            temp_items.append((fp, sz))
                        else:
                            formal_models_bytes += sz
                    else:
                        formal_models_bytes += sz

        if temp_dir.is_dir():
            try:
                for child in temp_dir.iterdir():
                    if child.name == ".DS_Store":
                        continue
                    try:
                        sz = _dir_size(child) if child.is_dir() and not child.is_symlink() else child.stat().st_size
                    except OSError:
                        continue
                    temp_bytes += sz
                    temp_items.append((child, sz))
            except OSError:
                pass

        tools_bytes = 0
        if tools_dir.is_dir():
            for dirpath, _, filenames in os.walk(tools_dir):
                cur_dir = Path(dirpath)
                for fn in filenames:
                    if fn == ".DS_Store":
                        continue
                    fp = cur_dir / fn
                    try:
                        if fp.is_symlink():
                            continue
                        sz = fp.stat().st_size
                    except OSError:
                        continue
                    if fn.lower().endswith((".part", ".tmp", ".download")) and not has_active_store_job:
                        temp_bytes += sz
                        temp_items.append((fp, sz))
                    else:
                        tools_bytes += sz

        output_bytes = _dir_size(output_dir) if output_dir.is_dir() else 0
        local_ai_bytes = _dir_size(local_ai_dir) if local_ai_dir.is_dir() else 0

        return {
            "data_dir": data_dir,
            "formal_models_bytes": formal_models_bytes,
            "tools_bytes": tools_bytes,
            "output_bytes": output_bytes,
            "local_ai_bytes": local_ai_bytes,
            "temp_bytes": temp_bytes,
            "model_cache_bytes": model_cache_bytes,
            "reclaimable_bytes": temp_bytes + model_cache_bytes,
            "temp_items": temp_items,
            "model_cache_items": model_cache_items,
        }

    def cleanup_storage_caches(
        self,
        *,
        clean_temp: bool = True,
        clean_model_cache: bool = True,
    ) -> dict:
        """执行安全的缓存与残留清理，绝不触碰已安装模型、活跃/暂停续传分片、对话记录与输出目录。"""
        import shutil

        before = self.scan_storage_usage()
        targets: list[tuple[Path, int]] = []
        if clean_temp:
            targets.extend(before["temp_items"])
        if clean_model_cache:
            targets.extend(before["model_cache_items"])

        freed_bytes = 0
        removed_count = 0
        for path, est_size in targets:
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                elif path.exists() or path.is_symlink():
                    path.unlink(missing_ok=True)
                if not path.exists():
                    freed_bytes += est_size
                    removed_count += 1
            except OSError:
                pass

        try:
            temp_dir_restore = (
                self.config_service.get_temp_dir()
                if hasattr(self.config_service, "get_temp_dir")
                else (before["data_dir"] / "temp")
            )
            temp_dir_restore.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        after = self.scan_storage_usage()
        return {
            "freed_bytes": freed_bytes,
            "removed_count": removed_count,
            "after": after,
        }

    def _apply_storage_stats_to_ui(self, stats: dict) -> None:
        if not hasattr(self, "storage_summary_text"):
            return
        fmt = self._format_storage_size
        reclaim = stats["reclaimable_bytes"]
        self.storage_reclaimable_badge.value = (
            f"可释放缓存 {fmt(reclaim)}" if reclaim > 0 else "当前无冗余缓存"
        )
        self.storage_reclaimable_badge.color = (
            ft.Colors.PRIMARY if reclaim > 0 else ft.Colors.ON_SURFACE_VARIANT
        )
        self.storage_summary_text.value = (
            f"可清理明细：临时文件与中断残留分片 {fmt(stats['temp_bytes'])} · "
            f"模型编译与优化缓存 {fmt(stats['model_cache_bytes'])}\n"
            f"常驻数据占用：正式模型 {fmt(stats['formal_models_bytes'])} · "
            f"扩展组件 {fmt(stats['tools_bytes'])} · "
            f"对话与生成产物 {fmt(stats['local_ai_bytes'])} · "
            f"输出目录 {fmt(stats['output_bytes'])}"
        )
        has_any_cache = reclaim > 0
        if hasattr(self, "clean_all_cache_btn"):
            self.clean_all_cache_btn.disabled = not has_any_cache
        if hasattr(self, "clean_temp_cache_btn"):
            self.clean_temp_cache_btn.disabled = stats["temp_bytes"] <= 0
        if hasattr(self, "clean_model_cache_btn"):
            self.clean_model_cache_btn.disabled = stats["model_cache_bytes"] <= 0
        page = getattr(self, "_saved_page", self._page)
        if page:
            try:
                page.update()
            except Exception:
                pass

    def _refresh_storage_stats_async(self, _e=None) -> None:
        import threading

        if hasattr(self, "storage_reclaimable_badge"):
            self.storage_reclaimable_badge.value = "正在统计..."

        def _worker():
            try:
                stats = self.scan_storage_usage()
                self._apply_storage_stats_to_ui(stats)
            except Exception as ex:
                logger.warning("统计存储空间失败: %s", ex)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_storage_cleanup_async(self, *, clean_temp: bool, clean_model_cache: bool, label: str) -> None:
        import threading

        for attr in ("clean_all_cache_btn", "clean_temp_cache_btn", "clean_model_cache_btn"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.disabled = True
        page = getattr(self, "_saved_page", self._page)
        if page:
            try:
                page.update()
            except Exception:
                pass

        def _worker():
            try:
                res = self.cleanup_storage_caches(clean_temp=clean_temp, clean_model_cache=clean_model_cache)
                self._apply_storage_stats_to_ui(res["after"])
                if res["removed_count"] > 0:
                    freed_txt = self._format_storage_size(res["freed_bytes"])
                    self._show_snackbar(
                        f"{label}完成：已清理 {res['removed_count']} 项，释放 {freed_txt}",
                        ft.Colors.GREEN,
                    )
                else:
                    self._show_snackbar("当前没有需要清理的缓存项", ft.Colors.BLUE)
            except Exception as ex:
                logger.error("清理缓存失败: %s", ex)
                self._show_snackbar(f"清理失败: {ex}", ft.Colors.RED)
                self._refresh_storage_stats_async()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_open_output_dir_click(self, _e: ft.ControlEvent) -> None:
        """打开输出文件目录。"""
        import subprocess
        output_dir = self.config_service.get_output_dir()
        try:
            system = platform.system()
            if system == "Windows":
                subprocess.run(["explorer", str(output_dir)])
            elif system == "Darwin":
                subprocess.run(["open", str(output_dir)])
            else:
                subprocess.run(["xdg-open", str(output_dir)])
        except Exception as ex:
            self._show_snackbar(f"打开输出目录失败: {ex}", ft.Colors.RED)

    def _build_storage_cleanup_section(self) -> ft.Container:
        """构建空间占用统计与安全缓存清理面板。"""
        self.storage_reclaimable_badge = ft.Text(
            "正在统计...",
            size=12,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.storage_summary_text = ft.Text(
            "正在扫描数据目录各分区占用...",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            selectable=True,
        )
        self.clean_all_cache_btn = ft.FilledTonalButton(
            content="一键清理全部缓存",
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=True, clean_model_cache=True, label="全部缓存清理"
            ),
        )
        self.clean_temp_cache_btn = ft.OutlinedButton(
            content="仅清临时与残留分片",
            icon=ft.Icons.DELETE_SWEEP_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=True, clean_model_cache=False, label="临时与残留分片清理"
            ),
        )
        self.clean_model_cache_btn = ft.OutlinedButton(
            content="清理模型编译缓存",
            icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
            on_click=lambda _: self._run_storage_cleanup_async(
                clean_temp=False, clean_model_cache=True, label="模型编译缓存清理"
            ),
        )
        refresh_btn = ft.OutlinedButton(
            content="刷新统计",
            icon=ft.Icons.REFRESH_ROUNDED,
            on_click=self._refresh_storage_stats_async,
        )
        open_output_btn = ft.OutlinedButton(
            content="打开输出目录",
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            on_click=self._on_open_output_dir_click,
        )

        self._refresh_storage_stats_async()

        return ft.Container(ft.Column([
            ft.Divider(height=12, color=ft.Colors.OUTLINE_VARIANT),
            ft.Row([
                ft.Text("空间占用与缓存清理", size=16, weight=ft.FontWeight.W_600),
                self.storage_reclaimable_badge,
            ], spacing=10, wrap=True),
            self.storage_summary_text,
            ft.Row([
                self.clean_all_cache_btn,
                self.clean_temp_cache_btn,
                self.clean_model_cache_btn,
                refresh_btn,
                open_output_btn,
            ], spacing=8, run_spacing=6, wrap=True),
            ft.Text(
                "仅清理 temp 临时文件、已中断废弃的 .part/.tmp 分片与模型编译缓存（.coreml_cache / .optimized.onnx），不会删除已安装模型、暂停中的下载任务、对话记录或输出目录文件。",
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
        ], spacing=6))
    
    def _get_gpu_device_options(self) -> list:
        """获取可用的GPU设备选项列表。
        
        根据当前的加速方式（CUDA/DirectML/CoreML）返回对应的设备列表：
        - CUDA: 只显示 NVIDIA GPU（因为 CUDA 只能看到 NVIDIA 设备）
        - DirectML: 显示所有 GPU，但设备选择不生效
        - 其他: 显示所有检测到的 GPU
        
        Returns:
            GPU设备选项列表
        """
        from utils import get_available_compute_devices, get_primary_provider
        
        gpu_options = []
        primary_provider = get_primary_provider()
        
        try:
            # 获取计算设备信息（硬件 + ONNX Runtime Provider）
            compute_info = get_available_compute_devices()
            gpus = compute_info.get("gpus", [])
            
            # CUDA 模式：使用 nvidia-smi 获取准确的 CUDA 设备列表
            if primary_provider == "CUDA":
                from utils import get_cuda_devices
                cuda_gpus = get_cuda_devices()
                
                if cuda_gpus:
                    for gpu in cuda_gpus:
                        cuda_idx = gpu.get("index", 0)
                        name = gpu.get("name", "Unknown GPU")
                        display_text = f"🎮 CUDA {cuda_idx}: {name}"
                        gpu_options.append(ft.dropdown.Option(str(cuda_idx), display_text))
                    return gpu_options
                else:
                    # 没有检测到 NVIDIA GPU，但用户使用的是 CUDA 版本
                    # 显示提示选项，程序会自动回退到 CPU
                    return [
                        ft.dropdown.Option("0", "⚠️ 未检测到 NVIDIA GPU (将使用 CPU)"),
                    ]
            
            # 其他模式：显示所有 GPU
            for gpu in gpus:
                index = gpu.get("index", 0)
                name = gpu.get("name", "Unknown GPU")
                acceleration = gpu.get("acceleration", [])
                
                # 构建显示文本
                if acceleration:
                    accel_text = "/".join(acceleration)
                    display_text = f"🎮 GPU {index}: {name} ({accel_text})"
                else:
                    display_text = f"🎮 GPU {index}: {name} (CPU 回退)"
                
                gpu_options.append(ft.dropdown.Option(str(index), display_text))
            
            if gpu_options:
                return gpu_options
                
        except Exception as e:
            logger.warning(f"获取 GPU 设备列表失败: {e}")
        
        # 后备选项（如果检测失败）
        return [
            ft.dropdown.Option("0", "🎮 GPU 0 (默认)"),
        ]
    
    def _build_appearance_section(self) -> ft.Container:
        current = self.config_service.get_config_value("window_opacity", 1.0)
        self.opacity_value_text = ft.Text(f"{current:.0%}", size=12, width=42, text_align=ft.TextAlign.END)
        self.opacity_slider = ft.Slider(
            min=0.3, max=1, divisions=14, value=current, expand=True,
            on_change=self._on_opacity_change,
            on_change_end=self._save_appearance_changes,
        )
        return ft.Container(ft.Column([
            ft.Row([
                ft.Text("窗口不透明度", size=13, width=90), self.opacity_slider, self.opacity_value_text,
            ], spacing=8),
            self._build_component_opacity_section(),
        ], spacing=4))

    def _build_wallpaper_section(self) -> ft.Container:
        current_bg_image = self.config_service.get_config_value("background_image", None)
        current_bg_fit = self.config_service.get_config_value("background_image_fit", "cover")
        # 背景图片设置
        # 如果当前背景是必应壁纸，显示友好的提示文本
        bg_text_display = current_bg_image if current_bg_image else "未设置"
        if current_bg_image and isinstance(current_bg_image, str) and "bing.com" in current_bg_image.lower():
            bg_text_display = "必应壁纸"  # 先显示"必应壁纸"，等信息加载后再更新具体标题
        
        self.bg_image_text = ft.Text(
            bg_text_display,
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
        
        bg_image_row = ft.Row(
            controls=[
                ft.Text("当前壁纸", size=13),
                self.bg_image_text,
                ft.IconButton(
                    icon=ft.Icons.FOLDER_OPEN,
                    tooltip="选择背景图片",
                    on_click=self._on_pick_bg_image,
                ),
                ft.IconButton(
                    icon=ft.Icons.CLEAR,
                    tooltip="清除背景图片",
                    on_click=self._on_clear_bg_image,
                ),
            ],
            spacing=PADDING_SMALL,
        )
        
        # 背景图片适应模式
        self.bg_fit_dropdown = workspace_dropdown(
            width=280,
            value=current_bg_fit,
            options=[
                ft.dropdown.Option("cover", "覆盖 - 填满窗口(可能裁剪)"),
                ft.dropdown.Option("contain", "适应 - 完整显示(可能留白)"),
                ft.dropdown.Option("fill", "拉伸 - 填满窗口(可能变形)"),
                ft.dropdown.Option("none", "原始尺寸 - 不缩放"),
            ],
            dense=True,
            on_select=self._on_bg_fit_change,
        )
        
        bg_fit_row = ft.Row(
            controls=[
                ft.Text("适应模式", size=13),
                self.bg_fit_dropdown,
            ],
            spacing=PADDING_SMALL,
        )
        
        # 创建壁纸计数和信息文本控件
        self.wallpaper_count_text = ft.Text(
            "0 / 0",
            size=12,
            weight=ft.FontWeight.W_500,
        )
        
        self.wallpaper_info_text = ft.Text(
            "点击「获取壁纸」从必应获取精美壁纸",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        
        self.switch_interval_text = ft.Text(
            f"{self.config_service.get_config_value('wallpaper_switch_interval', 30)} 分钟",
            size=12,
        )
        
        bg_image_row.col = {"xs": 12, "md": 7}
        bg_fit_row.col = {"xs": 12, "md": 5}
        self.bg_fit_dropdown.width = None
        self.bg_fit_dropdown.expand = True
        bg_image_container = ft.Column([
            ft.Text("背景图片", size=16, weight=ft.FontWeight.W_600),
            ft.ResponsiveRow([bg_image_row, bg_fit_row], spacing=16, run_spacing=4,
                             vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row([
                ft.Text("必应壁纸", size=16, weight=ft.FontWeight.W_600),
                ft.TextButton("获取壁纸", icon=ft.Icons.CLOUD_DOWNLOAD, on_click=self._on_random_wallpaper),
                ft.IconButton(icon=ft.Icons.ARROW_BACK, tooltip="上一张", on_click=self._previous_wallpaper),
                self.wallpaper_count_text,
                ft.IconButton(icon=ft.Icons.ARROW_FORWARD, tooltip="下一张", on_click=self._next_wallpaper),
                ft.IconButton(icon=ft.Icons.DOWNLOAD, tooltip="下载当前壁纸", on_click=self._on_download_wallpaper),
            ], spacing=4, wrap=True),
            self.wallpaper_info_text,
            ft.Row([
                workspace_switch(label="自动切换", value=self.config_service.get_config_value("wallpaper_auto_switch", False),
                                 on_change=self._on_auto_switch_change),
                ft.Slider(min=5, max=120, divisions=23, expand=True,
                          value=self.config_service.get_config_value("wallpaper_switch_interval", 30),
                          label="{value}分钟", on_change=self._on_switch_interval_change),
                self.switch_interval_text,
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=6)

        # ── 背景透明度控制区域 ──
        has_bg = bool(current_bg_image)

        self._bg_titlebar_switch = workspace_switch(
            label="标题栏透明",
            value=self.config_service.get_config_value("bg_titlebar_transparent", True),
            on_change=self._on_bg_titlebar_switch,
        )
        self._bg_titlebar_slider = ft.Slider(
            min=0.1, max=0.9, divisions=16,
            value=self.config_service.get_config_value("bg_titlebar_opacity", 0.55),
            on_change=self._on_bg_titlebar_opacity,
            on_change_end=self._save_appearance_changes,
        )
        self._bg_titlebar_label = ft.Text(
            f"{int(self.config_service.get_config_value('bg_titlebar_opacity', 0.55) * 100)}%",
            size=12, width=40, text_align=ft.TextAlign.END,
        )

        self._bg_navbar_switch = workspace_switch(
            label="导航栏透明",
            value=self.config_service.get_config_value("bg_navbar_transparent", True),
            on_change=self._on_bg_navbar_switch,
        )
        self._bg_navbar_slider = ft.Slider(
            min=0.1, max=0.9, divisions=16,
            value=self.config_service.get_config_value("bg_navbar_opacity", 0.25),
            on_change=self._on_bg_navbar_opacity,
            on_change_end=self._save_appearance_changes,
        )
        self._bg_navbar_label = ft.Text(
            f"{int(self.config_service.get_config_value('bg_navbar_opacity', 0.25) * 100)}%",
            size=12, width=40, text_align=ft.TextAlign.END,
        )

        self._bg_content_switch = workspace_switch(
            label="内容区透明",
            value=self.config_service.get_config_value("bg_content_transparent", True),
            on_change=self._on_bg_content_switch,
        )
        self._bg_content_slider = ft.Slider(
            min=0.1, max=0.9, divisions=16,
            value=self.config_service.get_config_value("bg_content_opacity", 0.10),
            on_change=self._on_bg_content_opacity,
            on_change_end=self._save_appearance_changes,
        )
        self._bg_content_label = ft.Text(
            f"{int(self.config_service.get_config_value('bg_content_opacity', 0.10) * 100)}%",
            size=12, width=40, text_align=ft.TextAlign.END,
        )

        # 根据开关状态决定滑块是否可交互
        self._bg_titlebar_slider.disabled = not self._bg_titlebar_switch.value
        self._bg_navbar_slider.disabled = not self._bg_navbar_switch.value
        self._bg_content_slider.disabled = not self._bg_content_switch.value

        def _build_opacity_row(switch, label, slider):
            slider.expand = True
            return ft.Row([ft.Container(switch, width=155), slider, label], spacing=8)

        self._bg_opacity_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("背景透明度", size=14, weight=ft.FontWeight.W_500),
                    ft.Text(
                        "设置背景图片时，可让各区域变半透明以显示背景",
                        size=11, color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    _build_opacity_row(self._bg_titlebar_switch, self._bg_titlebar_label, self._bg_titlebar_slider),
                    _build_opacity_row(self._bg_navbar_switch, self._bg_navbar_label, self._bg_navbar_slider),
                    _build_opacity_row(self._bg_content_switch, self._bg_content_label, self._bg_content_slider),
                ],
                spacing=PADDING_SMALL,
            ),
            visible=has_bg,
        )

        return ft.Container(ft.Column([bg_image_container, self._bg_opacity_section], spacing=12))

    def _build_component_opacity_section(self) -> ft.Control:
        self._component_opacity_sliders = {}
        self._component_opacity_labels = {}
        panel = workspace_panel(ft.Text("工作面板", size=13), height=38, alignment=ft.Alignment.CENTER_LEFT)
        panel.padding = ft.Padding.symmetric(horizontal=12)
        previews = {
            "card": SurfaceContainer(
                ft.Row([ft.Icon(ft.Icons.WIDGETS_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                        ft.Text("工具卡片", size=13)], spacing=8),
                surface_role="card", bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT), border_radius=8,
                height=38, padding=ft.Padding.symmetric(horizontal=12),
            ),
            "panel": panel,
            # Preview the fields directly against the page background: a filled
            # panel behind them otherwise masks their independent alpha value.
            "input": ft.Row([
                workspace_text_field(hint_text="输入框预览", height=38, expand=True,
                                     content_padding=ft.Padding.symmetric(horizontal=10, vertical=6)),
                workspace_dropdown(
                    value="preview", height=38, expand=True,
                    options=[ft.DropdownOption("preview", "下拉框预览"),
                             ft.DropdownOption("option", "另一个选项")],
                ),
            ], spacing=8),
        }
        self._component_opacity_previews = previews
        rows = []
        for role, (key, label) in COMPONENT_SURFACES.items():
            default = DEFAULT_COMPONENT_OPACITIES[key]
            value = normalized_opacity(self.config_service.get_config_value(key, default), default)
            percentage = ft.Text(f"{value:.0%}", size=12, width=40, text_align=ft.TextAlign.END)
            slider = ft.Slider(
                min=0, max=1, divisions=20, value=value, expand=True,
                on_change=lambda e, role=role: self._on_component_opacity_change(role, e),
                on_change_end=self._save_appearance_changes,
            )
            self._component_opacity_sliders[role] = slider
            self._component_opacity_labels[role] = percentage
            rows.extend([
                ft.Row([ft.Text(label, width=106, size=13), slider, percentage],
                       spacing=4, col={"xs": 12, "md": 7}),
                ft.Container(previews[role], col={"xs": 12, "md": 5}),
            ])
        return ft.Column([
            ft.Row([
                ft.Text("组件背景不透明度", size=14, weight=ft.FontWeight.W_500, expand=True),
                ft.TextButton("恢复默认", icon=ft.Icons.RESTART_ALT,
                              on_click=self._reset_component_opacity),
            ]),
            ft.Text("只调节组件背景，0% 为全透明。",
                    size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            ft.ResponsiveRow(rows, breakpoints={"xs": 0, "md": 700},
                             spacing=16, run_spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=8)

    def _on_component_opacity_change(self, role, e) -> None:
        key = COMPONENT_SURFACES[role][0]
        value = normalized_opacity(e.control.value, DEFAULT_COMPONENT_OPACITIES[key])
        self.config_service.config[key] = value
        self._component_opacity_labels[role].value = f"{value:.0%}"
        preview = self._component_opacity_previews[role]
        def apply(control):
            if isinstance(control, (SurfaceContainer, SurfaceTextField, SurfaceDropdown)):
                control.apply_background_opacity(value)
            if isinstance(control, (ft.Row, ft.Column)):
                for child in control.controls:
                    apply(child)
        apply(preview)
        self._saved_page.update(self._component_opacity_labels[role], preview)

    def _save_appearance_changes(self, event=None) -> None:
        self.config_service.save_config()
        main_view = getattr(self._saved_page, "_main_view", None)
        if main_view is not None and hasattr(main_view, "refresh_category_surfaces"):
            main_view.refresh_category_surfaces()
        self._saved_page.update()

    def _reset_component_opacity(self, _=None) -> None:
        for role, (key, _label) in COMPONENT_SURFACES.items():
            value = DEFAULT_COMPONENT_OPACITIES[key]
            self.config_service.config[key] = value
            self._component_opacity_sliders[role].value = value
            self._component_opacity_labels[role].value = f"{value:.0%}"
        self._save_appearance_changes()
    
    def _on_opacity_change(self, e: ft.ControlEvent) -> None:
        """透明度改变事件。"""
        value = e.control.value
        self.opacity_value_text.value = f"{int(value * 100)}%"
        
        # 保存配置
        self.config_service.config["window_opacity"] = value
        
        # 使用保存的页面引用
        page = getattr(self, '_saved_page', self._page)
        if not page:
            return
        
        # 立即应用透明度 - 使用 window.opacity
        page.window.opacity = value
        
        # 同时更新各区域透明度
        if hasattr(page, '_main_view'):
            mv = page._main_view
            has_bg = bool(self.config_service.get_config_value("background_image", None))
            if has_bg:
                mv._apply_bg_opacity_from_config()
            else:
                if hasattr(mv, 'navigation_container'):
                    mv.navigation_container.bgcolor = ft.Colors.with_opacity(1.0, ft.Colors.SURFACE)
                if hasattr(mv, 'title_bar'):
                    mv.title_bar.bgcolor = ft.Colors.with_opacity(0.95 * value, ft.Colors.SURFACE_CONTAINER_LOW)
        
        targets = [page.window, self.opacity_value_text]
        if hasattr(page, "_main_view"):
            targets.append(page._main_view.title_bar)
        page.update(*targets)
    
    # ── 背景各区域透明度事件 ──

    def _refresh_bg_opacity(self) -> None:
        """读取配置并刷新各区域透明度。"""
        page = getattr(self, '_saved_page', self._page)
        if page and hasattr(page, '_main_view'):
            page._main_view._apply_bg_opacity_from_config()
            targets = [page._main_view.title_bar, page._main_view.navigation_container,
                       page._main_view.content_bg]
            targets.extend(getattr(self, name) for name in (
                "_bg_titlebar_label", "_bg_navbar_label", "_bg_content_label",
                "_bg_titlebar_slider", "_bg_navbar_slider", "_bg_content_slider"
            ) if hasattr(self, name))
            page.update(*targets)

    def _on_bg_titlebar_switch(self, e: ft.ControlEvent) -> None:
        on = e.control.value
        self.config_service.set_config_value("bg_titlebar_transparent", on)
        self._bg_titlebar_slider.disabled = not on
        self._refresh_bg_opacity()

    def _on_bg_titlebar_opacity(self, e: ft.ControlEvent) -> None:
        v = e.control.value
        self._bg_titlebar_label.value = f"{int(v * 100)}%"
        self.config_service.config["bg_titlebar_opacity"] = v
        self._refresh_bg_opacity()

    def _on_bg_navbar_switch(self, e: ft.ControlEvent) -> None:
        on = e.control.value
        self.config_service.set_config_value("bg_navbar_transparent", on)
        self._bg_navbar_slider.disabled = not on
        self._refresh_bg_opacity()

    def _on_bg_navbar_opacity(self, e: ft.ControlEvent) -> None:
        v = e.control.value
        self._bg_navbar_label.value = f"{int(v * 100)}%"
        self.config_service.config["bg_navbar_opacity"] = v
        self._refresh_bg_opacity()

    def _on_bg_content_switch(self, e: ft.ControlEvent) -> None:
        on = e.control.value
        self.config_service.set_config_value("bg_content_transparent", on)
        self._bg_content_slider.disabled = not on
        self._refresh_bg_opacity()

    def _on_bg_content_opacity(self, e: ft.ControlEvent) -> None:
        v = e.control.value
        self._bg_content_label.value = f"{int(v * 100)}%"
        self.config_service.config["bg_content_opacity"] = v
        self._refresh_bg_opacity()

    async def _on_pick_bg_image(self, e: ft.ControlEvent) -> None:
        """选择背景图片。"""
        result = await pick_files(
            self._page,
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            dialog_title="选择背景图片"
        )
        if result and len(result) > 0:
            image_path = result[0].path
            self.bg_image_text.value = image_path
            
            # 保存配置
            self.config_service.set_config_value("background_image", image_path)
            
            # 立即应用背景图片
            self._apply_background_image(image_path, self.bg_fit_dropdown.value)
            
            # 更新页面
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
    
    def _on_clear_bg_image(self, e: ft.ControlEvent) -> None:
        """清除背景图片事件。"""
        self.bg_image_text.value = "未设置"
        
        # 保存配置
        self.config_service.set_config_value("background_image", None)
        
        # 清除背景图片
        self._apply_background_image(None, None)
        
        # 更新页面
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.update()
    
    def _on_bg_fit_change(self, e: ft.ControlEvent) -> None:
        """背景图片适应模式改变事件。"""
        fit_mode = e.control.value
        
        # 保存配置
        self.config_service.set_config_value("background_image_fit", fit_mode)
        
        # 重新应用背景图片
        bg_image = self.config_service.get_config_value("background_image", None)
        if bg_image:
            self._apply_background_image(bg_image, fit_mode)
    
    def _apply_background_image(self, image_path: Optional[str], fit_mode: Optional[str]) -> None:
        """应用背景图片。"""
        # 通过 _saved_page 获取页面引用(因为 self._page 可能在布局重建后失效)
        page = getattr(self, '_saved_page', self._page)
        
        if not page:
            return
            
        # 应用背景图片
        if hasattr(page, '_main_view') and hasattr(page._main_view, 'apply_background'):
            page._main_view.apply_background(image_path, fit_mode)
            
        # 显示/隐藏透明度控制区域
        if hasattr(self, '_bg_opacity_section'):
            self._bg_opacity_section.visible = bool(image_path)

        page.window.opacity = self.config_service.get_config_value("window_opacity", 1.0)

        page.update()

    def _fetch_bing_wallpaper(self, n: int = 8) -> Optional[List[Dict]]:
        """使用 httpx 从必应壁纸 API 获取最近 n 张壁纸的信息。

        Args:
            n: 获取最近 n 张壁纸（默认8）

        Returns:
            壁纸信息列表，每项包含 url、title、copyright 等字段，失败时返回 None
        """
        try:
            api = f"https://www.bing.com/HPImageArchive.aspx?format=js&n={n}&mkt=zh-CN"
            resp = httpx.get(api, timeout=10.0)
            resp.raise_for_status()
            data = resp.json()
            images = data.get("images", [])
            if not images:
                return None
            
            # 处理图片URL，确保是完整的URL
            wallpapers = []
            for img in images:
                url = img.get("url", "")
                if url:
                    # 如果是相对路径，拼接主域名
                    if not url.startswith("http"):
                        url = "https://www.bing.com" + url
                    wallpapers.append({
                        "url": url,
                        "title": img.get("title", ""),
                        "copyright": img.get("copyright", ""),
                        "startdate": img.get("startdate", ""),
                    })
            
            return wallpapers if wallpapers else None
        except Exception:
            return None

    def _on_random_wallpaper(self, e: ft.ControlEvent) -> None:
        """事件处理：从必应获取随机壁纸并应用。"""
        # 显示提示
        self._show_snackbar("正在从必应获取壁纸...", ft.Colors.BLUE)

        # 直接同步请求（请求较快），若担心阻塞可改为后台线程
        wallpapers = self._fetch_bing_wallpaper()
        if wallpapers:
            # 保存壁纸列表
            self.bing_wallpapers = wallpapers
            self.current_wallpaper_index = 0
            
            # 应用第一张壁纸
            self._apply_wallpaper(0)
            
            # 更新UI
            self._update_wallpaper_info_ui()
            
            self._show_snackbar(f"已获取{len(wallpapers)}张必应壁纸", ft.Colors.GREEN)
            
            # 如果自动切换已启用，启动定时器
            auto_switch_enabled = self.config_service.get_config_value("wallpaper_auto_switch", False)
            if auto_switch_enabled:
                interval = self.config_service.get_config_value("wallpaper_switch_interval", 30)
                self._start_auto_switch(interval)
        else:
            self._show_snackbar("获取壁纸失败，请检查网络或稍后重试", ft.Colors.RED)
    
    def _apply_wallpaper(self, index: int) -> None:
        """应用指定索引的壁纸。
        
        Args:
            index: 壁纸索引
        """
        if not self.bing_wallpapers or index < 0 or index >= len(self.bing_wallpapers):
            return
        
        wallpaper = self.bing_wallpapers[index]
        url = wallpaper["url"]
        
        # 更新UI文本（背景图片显示友好的标题）
        try:
            self.bg_image_text.value = f"必应壁纸: {wallpaper['title']}"
            # 使用 page.update() 而不是控件的 update()
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
        except Exception:
            pass
        
        # 保存配置
        self.config_service.set_config_value("background_image", url)
        self.current_wallpaper_index = index
        
        # 立即应用
        self._apply_background_image(url, self.bg_fit_dropdown.value)
    
    def _next_wallpaper(self, e: Optional[ft.ControlEvent] = None) -> None:
        """切换到下一张壁纸。"""
        if not self.bing_wallpapers:
            self._show_snackbar("请先获取必应壁纸", ft.Colors.ORANGE)
            return
        
        self.current_wallpaper_index = (self.current_wallpaper_index + 1) % len(self.bing_wallpapers)
        self._apply_wallpaper(self.current_wallpaper_index)
        self._update_wallpaper_info_ui()
    
    def _previous_wallpaper(self, e: Optional[ft.ControlEvent] = None) -> None:
        """切换到上一张壁纸。"""
        if not self.bing_wallpapers:
            self._show_snackbar("请先获取必应壁纸", ft.Colors.ORANGE)
            return
        
        self.current_wallpaper_index = (self.current_wallpaper_index - 1) % len(self.bing_wallpapers)
        self._apply_wallpaper(self.current_wallpaper_index)
        self._update_wallpaper_info_ui()
    
    def _update_wallpaper_info_ui(self) -> None:
        """更新壁纸信息UI。"""
        if not self.bing_wallpapers:
            return
        
        try:
            wallpaper = self.bing_wallpapers[self.current_wallpaper_index]
            
            # 更新壁纸计数显示
            if hasattr(self, 'wallpaper_count_text'):
                self.wallpaper_count_text.value = f"{self.current_wallpaper_index + 1} / {len(self.bing_wallpapers)}"
            
            # 更新壁纸信息
            if hasattr(self, 'wallpaper_info_text'):
                self.wallpaper_info_text.value = f"{wallpaper['title']}\n{wallpaper['copyright']}"
            
            # 更新背景图片文本显示（显示友好的标题而不是URL）
            if hasattr(self, 'bg_image_text'):
                self.bg_image_text.value = f"必应壁纸: {wallpaper['title']}"
            
            # 使用 page.update() 统一更新，避免在后台线程中直接调用控件的 update()
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
        except Exception as e:
            # 如果更新失败，至少确保不显示"加载中"
            logger.error(f"更新壁纸UI信息失败: {e}")
            if hasattr(self, 'bg_image_text'):
                # 如果更新失败，显示通用的"必应壁纸"
                if "加载中" in self.bg_image_text.value or self.bg_image_text.value.startswith("http"):
                    self.bg_image_text.value = "必应壁纸"
                    try:
                        page = getattr(self, '_saved_page', self._page)
                        if page:
                            page.update()
                    except Exception:
                        pass
    
    def _on_download_wallpaper(self, e: Optional[ft.ControlEvent] = None) -> None:
        """下载当前壁纸到浏览器。"""
        if not self.bing_wallpapers:
            self._show_snackbar("请先获取必应壁纸", ft.Colors.ORANGE)
            return
        
        try:
            import webbrowser
            wallpaper = self.bing_wallpapers[self.current_wallpaper_index]
            url = wallpaper["url"]
            
            # 在浏览器中打开壁纸URL
            webbrowser.open(url)
            self._show_snackbar("已在浏览器中打开壁纸下载页面", ft.Colors.GREEN)
        except Exception as ex:
            self._show_snackbar(f"打开浏览器失败: {str(ex)}", ft.Colors.RED)
    
    def _on_auto_switch_change(self, e: ft.ControlEvent) -> None:
        """自动切换开关改变事件。"""
        enabled = e.control.value
        self.config_service.set_config_value("wallpaper_auto_switch", enabled)
        
        if enabled:
            # 启动自动切换
            interval = self.config_service.get_config_value("wallpaper_switch_interval", 30)
            self._start_auto_switch(interval)
            self._show_snackbar(f"已启用自动切换壁纸，间隔{interval}分钟", ft.Colors.GREEN)
        else:
            # 停止自动切换
            self._stop_auto_switch()
            self._show_snackbar("已关闭自动切换壁纸", ft.Colors.ORANGE)
    
    def _on_switch_interval_change(self, e: ft.ControlEvent) -> None:
        """切换间隔改变事件。"""
        interval = int(e.control.value)
        self.config_service.set_config_value("wallpaper_switch_interval", interval)
        
        # 如果自动切换已启用，重新启动定时器
        if self.config_service.get_config_value("wallpaper_auto_switch", False):
            self._start_auto_switch(interval)
        
        # 更新显示
        if hasattr(self, 'switch_interval_text'):
            self.switch_interval_text.value = f"{interval} 分钟"
            try:
                self._page.update()
            except Exception:
                pass
    
    def _start_auto_switch(self, interval_minutes: int) -> None:
        """启动自动切换定时器。
        
        Args:
            interval_minutes: 切换间隔（分钟）
        """
        # 先停止现有定时器
        self._stop_auto_switch()
        
        # 使用代数计数器来安全地取消旧的异步任务
        self._auto_switch_generation = getattr(self, '_auto_switch_generation', 0) + 1
        current_gen = self._auto_switch_generation
        
        async def switch_task():
            import asyncio
            await asyncio.sleep(interval_minutes * 60)
            # 仅当代数未变（未被 stop 或新 start 取消）时才执行
            if getattr(self, '_auto_switch_generation', -1) == current_gen:
                if self.bing_wallpapers:
                    self._next_wallpaper()
                # 递归调用，继续下一次定时
                self._start_auto_switch(interval_minutes)
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.run_task(switch_task)
    
    def _stop_auto_switch(self) -> None:
        """停止自动切换定时器。"""
        # 递增代数计数器，使所有正在等待的异步定时任务失效
        self._auto_switch_generation = getattr(self, '_auto_switch_generation', 0) + 1
        if self.auto_switch_timer:
            self.auto_switch_timer.cancel()
            self.auto_switch_timer = None
    
    def _build_interface_section(self) -> ft.Container:
        get = self.config_service.get_config_value
        self.recommendations_switch = workspace_switch(label="显示推荐工具页面",
            value=get("show_recommendations_page", True), on_change=self._on_recommendations_switch_change)
        self.local_ai_switch = workspace_switch(label="显示本地模型页面",
            value=get("show_local_ai_page", True), on_change=self._on_local_ai_switch_change)
        self.save_logs_switch = workspace_switch(label="保存日志到文件",
            value=get("save_logs", False), on_change=self._on_save_logs_switch_change)
        self.show_weather_switch = workspace_switch(label="标题栏显示天气",
            value=get("show_weather", True), on_change=self._on_show_weather_switch_change)
        self.minimize_to_tray_switch = workspace_switch(label="关闭窗口时收起到菜单栏" if sys.platform == "darwin" else "关闭窗口时最小化到托盘",
            value=get("minimize_to_tray", False), on_change=self._on_minimize_to_tray_switch_change)
        from services.auto_start_service import AutoStartService
        self.auto_start_service = AutoStartService()
        startup_registered = False
        try:
            startup_registered = self.auto_start_service.is_enabled()
            if self.auto_start_service.supported() and bool(get("auto_start", False)) != bool(startup_registered):
                self.config_service.set_config_value("auto_start", bool(startup_registered))
        except OSError as exc:
            logger.warning("读取开机自启动状态失败: %s", exc)
        self.auto_start_switch = workspace_switch(
            label="开机自启动" if self.auto_start_service.supported() else "开机自启动（仅 Windows / macOS）",
            value=startup_registered, disabled=not self.auto_start_service.supported(),
            tooltip="登录 macOS 后自动启动当前应用" if sys.platform == "darwin" else
                    "登录 Windows 后自动启动 MTools；若在系统启动应用中禁用，需在系统中重新启用",
            on_change=self._on_auto_start_switch_change)
        switches = [self.recommendations_switch, self.local_ai_switch, self.show_weather_switch,
                    self.minimize_to_tray_switch, self.save_logs_switch, self.auto_start_switch]
        self.tool_display_mode_dropdown = workspace_dropdown(
            label="工具展示模式",
            value=get("tool_display_mode", "grid"),
            width=190,
            dense=True,
            options=[
                ft.dropdown.Option(key="grid", text="卡片网格视图"),
                ft.dropdown.Option(key="list", text="紧凑列表视图"),
            ],
            on_select=self._on_tool_display_mode_change,
        )
        self.custom_terminal_field = workspace_text_field(
            label="默认终端模拟器（可选）",
            hint_text="留空自动探测；Linux/Wayland 可填 kitty / alacritty / foot 等",
            value=get("custom_terminal_command", ""),
            width=360,
            dense=True,
            on_change=self._on_custom_terminal_change,
        )
        return ft.Container(ft.Column([
            ft.Text("界面与启动", size=16, weight=ft.FontWeight.W_600),
            ft.ResponsiveRow([ft.Container(switch, col={"xs": 12, "sm": 6, "lg": 4}) for switch in switches],
                             run_spacing=4, spacing=8),
            ft.Row([
                self.tool_display_mode_dropdown,
                self.custom_terminal_field,
            ], spacing=12, run_spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row([
                ft.TextButton("重置窗口位置和大小", icon=ft.Icons.RESTORE,
                              on_click=self._on_reset_window_position),
                ft.TextButton("创建桌面快捷方式", icon=ft.Icons.SHORTCUT,
                              visible=platform.system() == "Windows" and sys.argv[0].endswith(".exe"),
                              on_click=self._on_create_desktop_shortcut),
            ], wrap=True),
        ], spacing=8))

    def _on_tool_display_mode_change(self, e: ft.ControlEvent) -> None:
        mode = (e.control.value or "grid").strip()
        main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        if main_view is not None and hasattr(main_view, "apply_tool_display_mode"):
            main_view.apply_tool_display_mode(mode)
        else:
            self.config_service.set_config_value("tool_display_mode", mode)
        label_str = "紧凑列表视图" if mode == "list" else "卡片网格视图"
        self._show_snackbar(f"已切换为{label_str}（也可点击右上角标题栏图标随时切换）", ft.Colors.GREEN)

    def _on_custom_terminal_change(self, e: ft.ControlEvent) -> None:
        val = (e.control.value or "").strip()
        self.config_service.set_config_value("custom_terminal_command", val)

    def _get_mcp_server_service(self):
        """从主视图获取 MCP 服务实例。"""
        try:
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            if main_view is not None:
                return getattr(main_view, "mcp_server_service", None)
            if self._page and self._page.controls:
                main_view = self._page.controls[0]
                return getattr(main_view, "mcp_server_service", None)
        except Exception:
            pass
        return None

    def _get_mcp_endpoint_url(self) -> str:
        """获取当前 MCP 连接地址（运行中或预期地址）。"""
        service = self._get_mcp_server_service()
        if service and service.is_running:
            return service.get_endpoint_url()
        host = self.config_service.get_config_value("mcp_host", "127.0.0.1")
        port = self.config_service.get_config_value("mcp_port", 8765)
        return f"http://{host}:{port}/mcp"

    def _build_mcp_cursor_config(self, url: str) -> str:
        """生成 Cursor / MCP 客户端配置 JSON。"""
        import json
        return json.dumps(
            {"mcpServers": {"mtools": {"url": url}}},
            ensure_ascii=False,
            indent=2,
        )

    def _update_mcp_status_ui(self) -> None:
        """刷新 MCP 状态与连接信息显示。"""
        if not hasattr(self, "mcp_status_text"):
            return
        service = self._get_mcp_server_service()
        enabled = self.config_service.get_config_value("mcp_enabled", False)
        if hasattr(self, "mcp_switch"):
            self.mcp_switch.value = enabled
        if enabled and service and service.is_running:
            status = "运行中"
            note = service.get_port_fallback_note()
            if note:
                status = f"{status}（{note}）"
            self.mcp_status_text.value = status
            self.mcp_status_text.color = ft.Colors.GREEN
            self.mcp_endpoint_text.value = service.get_endpoint_url()
        elif enabled:
            err = service.get_last_error() if service else None
            self.mcp_status_text.value = err or "已启用，但服务未运行"
            self.mcp_status_text.color = ft.Colors.ORANGE
            self.mcp_endpoint_text.value = self._get_mcp_endpoint_url()
        else:
            self.mcp_status_text.value = "未启用"
            self.mcp_status_text.color = ft.Colors.ON_SURFACE_VARIANT
            self.mcp_endpoint_text.value = ""
        if hasattr(self, "mcp_connection_settings"):
            self.mcp_connection_settings.visible = enabled
        if hasattr(self, "mcp_port_field"):
            self.mcp_port_field.disabled = not enabled
        if hasattr(self, "mcp_config_field"):
            url = self.mcp_endpoint_text.value
            self.mcp_config_field.value = self._build_mcp_cursor_config(url) if url else ""
            self.mcp_config_field.disabled = not url

    def _restart_mcp_service(self) -> None:
        """根据配置重启 MCP 服务。"""
        service = self._get_mcp_server_service()
        if not service:
            return
        try:
            ok, msg = service.sync_with_config()
            if ok:
                logger.info(msg)
            else:
                logger.info(msg)
        except Exception as ex:
            logger.warning("MCP 服务同步失败: %s", ex)

    def _build_mcp_section(self) -> ft.Container:
        """构建 MCP 服务设置部分。"""
        mcp_enabled = self.config_service.get_config_value("mcp_enabled", False)
        mcp_port = int(self.config_service.get_config_value("mcp_port", 8765))

        self.mcp_switch = workspace_switch(
            label="启用 MCP 服务",
            value=mcp_enabled,
            on_change=self._on_mcp_switch_change,
        )

        self.mcp_status_text = ft.Text(
            "",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        self.mcp_port_field = workspace_text_field(
            label="监听端口",
            value=str(mcp_port),
            width=160,
            keyboard_type=ft.KeyboardType.NUMBER,
            disabled=not mcp_enabled,
            on_submit=self._on_mcp_port_change,
            on_blur=self._on_mcp_port_change,
        )

        self.mcp_endpoint_text = ft.Text(
            "",
            size=12,
            selectable=True,
            color=ft.Colors.PRIMARY,
        )

        self.mcp_config_field = workspace_text_field(
            label="Cursor / MCP 客户端配置",
            multiline=True,
            min_lines=6,
            max_lines=8,
            read_only=True,
            text_size=12,
        )

        self.mcp_connection_settings = ft.Column([
            ft.Row([
                self.mcp_port_field,
                self.mcp_endpoint_text,
                ft.IconButton(icon=ft.Icons.CONTENT_COPY, tooltip="复制连接地址", on_click=self._on_mcp_copy_url),
            ], spacing=10, wrap=True),
            ft.Row([
                ft.Text("客户端配置", size=16, weight=ft.FontWeight.W_600),
                ft.TextButton("复制配置", icon=ft.Icons.CONTENT_COPY, on_click=self._on_mcp_copy_config),
            ], spacing=10),
            self.mcp_config_field,
            ft.Text("将配置粘贴到客户端后，调用 mtools_status 验证连接。仓库中的 skills/mtools 提供工具用法。",
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=6)
        self._update_mcp_status_ui()
        return ft.Container(ft.Column([
            ft.Row([self.mcp_switch, self.mcp_status_text], wrap=True, spacing=12),
            ft.Text("允许 Cursor、OpenClaw 等客户端通过本地服务调用 MTools 工具。",
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            self.mcp_connection_settings,
        ], spacing=8))

    def _on_mcp_switch_change(self, e: ft.ControlEvent) -> None:
        """MCP 服务开关变化。"""
        enabled = bool(e.control.value)
        self.config_service.set_config_value("mcp_enabled", enabled)
        self.config_service.save_config()
        self._restart_mcp_service()
        self._update_mcp_status_ui()
        status = "已启用" if enabled else "已关闭"
        color = ft.Colors.GREEN if enabled else ft.Colors.ON_SURFACE_VARIANT
        self._show_snackbar(f"MCP 服务{status}", color)
        try:
            self._page.update()
        except Exception:
            pass

    def _on_mcp_port_change(self, e: ft.ControlEvent) -> None:
        """MCP 端口变更。"""
        raw = (e.control.value or "").strip()
        try:
            port = int(raw)
            if port < 1024 or port > 65535:
                raise ValueError("端口范围应为 1024-65535")
        except ValueError:
            self._show_snackbar("端口号无效，请输入 1024-65535 之间的整数", ft.Colors.RED)
            e.control.value = str(self.config_service.get_config_value("mcp_port", 8765))
            return

        if port == int(self.config_service.get_config_value("mcp_port", 8765)):
            return

        self.config_service.set_config_value("mcp_port", port)
        self.config_service.save_config()
        if self.config_service.get_config_value("mcp_enabled", False):
            self._restart_mcp_service()
        self._update_mcp_status_ui()
        self._show_snackbar(f"MCP 端口已设为 {port}", ft.Colors.GREEN)
        try:
            self._page.update()
        except Exception:
            pass

    async def _on_mcp_copy_url(self, _e: ft.ControlEvent) -> None:
        """复制 MCP 连接地址到剪贴板。"""
        url = self.mcp_endpoint_text.value if hasattr(self, "mcp_endpoint_text") else self._get_mcp_endpoint_url()
        if not url:
            self._show_snackbar("暂无可用连接地址", ft.Colors.ORANGE)
            return
        try:
            await ft.Clipboard().set(url)
            self._show_snackbar("连接地址已复制", ft.Colors.GREEN)
        except Exception:
            self._show_snackbar(url, ft.Colors.BLUE)

    async def _on_mcp_copy_config(self, _e: ft.ControlEvent) -> None:
        """复制 Cursor MCP 配置 JSON 到剪贴板。"""
        config = ""
        if hasattr(self, "mcp_config_field") and self.mcp_config_field.value:
            config = self.mcp_config_field.value
        else:
            url = self._get_mcp_endpoint_url()
            if url:
                config = self._build_mcp_cursor_config(url)
        if not config:
            self._show_snackbar("请先启用 MCP 服务", ft.Colors.ORANGE)
            return
        try:
            await ft.Clipboard().set(config)
            self._show_snackbar("Cursor 配置已复制", ft.Colors.GREEN)
        except Exception:
            self._show_snackbar("复制失败，请手动选中配置文本", ft.Colors.ORANGE)
    
    def _on_recommendations_switch_change(self, e: ft.ControlEvent) -> None:
        """推荐工具页面开关改变事件。"""
        enabled = e.control.value
        if self.config_service.set_config_value("show_recommendations_page", enabled):
            # 立即更新推荐工具页面显示状态
            if hasattr(self._page, '_main_view'):
                self._page._main_view.update_recommendations_visibility(enabled)
            
            status = "已显示" if enabled else "已隐藏"
            self._show_snackbar(f"推荐工具页面{status}", ft.Colors.GREEN)
        else:
            self._show_snackbar("设置更新失败", ft.Colors.RED)

    def _on_local_ai_switch_change(self, e: ft.ControlEvent) -> None:
        """侧边栏本地模型页面开关改变事件。"""
        enabled = bool(e.control.value)
        if self.config_service.set_config_value("show_local_ai_page", enabled):
            if hasattr(self._page, "_main_view"):
                self._page._main_view.update_local_ai_visibility(enabled)
            status = "已显示" if enabled else "已隐藏"
            self._show_snackbar(f"本地模型入口{status}", ft.Colors.GREEN)
        else:
            self._show_snackbar("设置更新失败", ft.Colors.RED)
    
    def _on_save_logs_switch_change(self, e: ft.ControlEvent) -> None:
        """日志保存开关改变事件。"""
        from utils import logger
        
        enabled = e.control.value
        if self.config_service.set_config_value("save_logs", enabled):
            # 立即启用或禁用文件日志
            if enabled:
                logger.enable_file_logging()
                import os
                if os.name == 'nt':
                    log_path = os.path.join(os.environ.get("APPDATA", ""), "MTools", "logs")
                else:
                    log_path = os.path.join(str(Path.home()), ".local", "share", "MTools", "logs")
                self._show_snackbar(f"日志保存已启用，日志文件: {log_path}", ft.Colors.GREEN)
            else:
                logger.disable_file_logging()
                self._show_snackbar("日志保存已禁用", ft.Colors.GREEN)
        else:
            self._show_snackbar("设置更新失败", ft.Colors.RED)
    
    def _on_show_weather_switch_change(self, e: ft.ControlEvent) -> None:
        """天气显示开关改变事件。"""
        enabled = e.control.value
        if self.config_service.set_config_value("show_weather", enabled):
            # 立即更新天气显示状态
            if hasattr(self._page, '_main_view') and hasattr(self._page._main_view, 'title_bar'):
                self._page._main_view.title_bar.set_weather_visibility(enabled)
            
            status = "已显示" if enabled else "已隐藏"
            self._show_snackbar(f"天气信息{status}", ft.Colors.GREEN)
        else:
            self._show_snackbar("设置更新失败", ft.Colors.RED)
    
    def _on_minimize_to_tray_switch_change(self, e: ft.ControlEvent) -> None:
        """最小化到托盘开关改变事件。"""
        enabled = e.control.value
        if self.config_service.set_config_value("minimize_to_tray", enabled):
            # 立即更新托盘功能状态
            if hasattr(self._page, '_main_view') and hasattr(self._page._main_view, 'title_bar'):
                self._page._main_view.title_bar.set_minimize_to_tray(enabled)
            
            status = "已启用" if enabled else "已禁用"
            self._show_snackbar(f"{self.minimize_to_tray_switch.label}{status}", ft.Colors.GREEN)
        else:
            self._show_snackbar("设置更新失败", ft.Colors.RED)
    
    def _on_auto_start_switch_change(self, e: ft.ControlEvent) -> None:
        """Update the user startup entry; preserve the old state on failure."""
        enabled = bool(e.control.value)
        service = self.auto_start_service
        previous_setting = self.config_service.get_config_value("auto_start", False)
        previous = None
        changed = False
        try:
            previous = service.registered_command()
            service.set_enabled(enabled)
            changed = True
            if not self.config_service.set_config_value("auto_start", enabled):
                # ConfigService changes its in-memory dict before saving.
                self.config_service.set_config_value("auto_start", previous_setting)
                raise RuntimeError("配置保存失败")
        except Exception as exc:
            if changed:
                try:
                    service.restore(previous)
                except Exception as restore_error:
                    logger.error("恢复开机启动项失败: %s", restore_error)
            try:
                e.control.value = service.is_enabled()
            except OSError:
                e.control.value = bool(previous)
            self._page.update()
            self._show_snackbar(f"设置开机自启动失败：{exc}", ft.Colors.RED)
            return
        self._show_snackbar("开机自启动已启用，下次登录系统后生效" if enabled else "开机自启动已关闭", ft.Colors.GREEN)

    def _build_gpu_acceleration_section(self) -> ft.Container:
        """构建GPU加速设置部分，包括高级参数配置。"""

        # 标题与当前配置
        section_title = ft.Text(
            "GPU加速",
            size=16,
            weight=ft.FontWeight.W_600,
        )

        import platform as _platform
        _is_macos = _platform.system() == "Darwin"
        _is_apple_silicon = _is_macos and "arm" in (_platform.machine() or "").lower()
        gpu_enabled = self.config_service.get_config_value(
            "gpu_acceleration",
            (not _is_macos) or _is_apple_silicon,
        )
        gpu_memory_limit = self.config_service.get_config_value("gpu_memory_limit", 8192)
        gpu_device_id = self.config_service.get_config_value("gpu_device_id", 0)
        enable_memory_arena = self.config_service.get_config_value("gpu_enable_memory_arena", False)

        # GPU开关（Intel Mac 禁用，Apple Silicon 支持 Metal / CoreML / VideoToolbox 全链路加速）
        if _is_macos and not _is_apple_silicon:
            gpu_enabled = False
            self.gpu_acceleration_switch = workspace_switch(
                label="启用GPU加速",
                value=False,
                disabled=True,
            )
            status_text = ft.Text(
                "Intel macOS 当前使用 CPU 推理。",
                size=12,
                color=ft.Colors.ON_SURFACE_VARIANT,
            )
        elif _is_apple_silicon:
            self.gpu_acceleration_switch = workspace_switch(
                label="启用GPU加速",
                value=bool(gpu_enabled),
                on_change=self._on_gpu_acceleration_change,
            )
            status_text = ft.Text(
                "检测到 GPU 加速支持: Apple Metal / CoreML（本地大模型、图像/视频超分、插帧与硬编解码统一生效）",
                size=12,
                color=ft.Colors.GREEN,
            )
        else:
            self.gpu_acceleration_switch = workspace_switch(
                label="启用GPU加速",
                value=gpu_enabled,
                on_change=self._on_gpu_acceleration_change,
            )

            # 检测ONNX Runtime的GPU支持（用于AI功能：智能抠图、人声分离）
            try:
                import onnxruntime as ort
                available_providers = ort.get_available_providers()
                
                gpu_providers = []
                if 'CUDAExecutionProvider' in available_providers:
                    gpu_providers.append("NVIDIA CUDA")
                if 'DmlExecutionProvider' in available_providers:
                    gpu_providers.append("DirectML")
                if 'ROCMExecutionProvider' in available_providers:
                    gpu_providers.append("AMD ROCm")
                
                if gpu_providers:
                    provider_text = "、".join(gpu_providers)
                    status_text = ft.Text(
                        f"检测到GPU加速支持: {provider_text}",
                        size=12,
                        color=ft.Colors.GREEN,
                    )
                else:
                    status_text = ft.Text(
                        "未检测到GPU加速支持，将使用CPU模式",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    )
            except Exception:
                status_text = ft.Text(
                    "未检测到GPU加速支持，将使用CPU模式",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )

        # macOS 不显示高级参数，直接返回简化版
        if _is_macos:
            return ft.Container(ft.Row([self.gpu_acceleration_switch, status_text], wrap=True, spacing=12))

        # 高级设置控件
        self.gpu_memory_value_text = ft.Text(
            f"{gpu_memory_limit} MB",
            size=13,
            text_align=ft.TextAlign.END,
            width=80,
        )

        self.gpu_memory_slider = ft.Slider(
            min=512,
            max=24576,  # 24GB
            divisions=47,  # (24576-512)/512 ≈ 47，每512MB一个刻度
            value=gpu_memory_limit,
            label=None,
            on_change=self._on_gpu_memory_dragging,
            on_change_end=self._on_gpu_memory_change,
        )

        # GPU 内存限制说明（DirectML 不支持内存限制）
        self.gpu_memory_hint = ft.Text(
            "⚠️ 此设置限制 ONNX 内存池大小，不包括模型权重和 cuDNN 工作空间。\n"
            "如遇显存不足，请降低此值或处理较小尺寸的图片。DirectML 版本不支持此设置。",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        # 动态检测GPU设备数量
        gpu_device_options = self._get_gpu_device_options()

        # 检查 Provider 模式和 CUDA 设备可用性
        from utils import get_primary_provider, get_cuda_devices
        primary_provider = get_primary_provider()
        is_directml = primary_provider == "DirectML"
        is_cuda = primary_provider == "CUDA"
        cuda_available = bool(get_cuda_devices()) if is_cuda else False
        
        # 确定是否禁用 GPU 设备选择
        disable_gpu_select = is_directml or (is_cuda and not cuda_available)
        
        self.gpu_device_dropdown = workspace_dropdown(
            label="GPU设备",
            hint_text="在多GPU系统中选择一个设备" if not disable_gpu_select else (
                "DirectML 模式不支持设备选择" if is_directml else "未检测到 NVIDIA GPU"
            ),
            value=str(gpu_device_id) if cuda_available or not is_cuda else "0",
            options=gpu_device_options,
            on_select=self._on_gpu_device_change,
            disabled=disable_gpu_select,
        )
        
        # GPU 设备选择提示
        if is_directml:
            hint_text = (
                "DirectML 不支持设备选择，默认使用 Windows 设置中的首要 GPU。\n"
                "如需切换 GPU，请在 Windows 设置 > 显示 > 图形 中配置应用程序的 GPU 首选项。"
            )
            hint_color = ft.Colors.ORANGE
        elif is_cuda and not cuda_available:
            hint_text = (
                "您使用的是 CUDA 版本，但未检测到 NVIDIA GPU。程序将自动使用 CPU 运行。\n"
                "如需 GPU 加速，请确保安装了 NVIDIA 显卡和驱动，或下载 DirectML 普通版本。"
            )
            hint_color = ft.Colors.ORANGE
        else:
            hint_text = "CUDA/ROCm 支持多 GPU 选择，可在此指定使用的 GPU 设备。"
            hint_color = ft.Colors.ON_SURFACE_VARIANT
        
        self.gpu_device_hint = ft.Text(
            hint_text,
            size=11,
            color=hint_color,
        )

        self.memory_arena_switch = workspace_switch(
            label="启用内存池优化",
            value=enable_memory_arena,
            on_change=self._on_memory_arena_change,
        )

        self.gpu_memory_slider.expand = True
        advanced_content = ft.Column(
            controls=[
                ft.Row([ft.Text("GPU 内存限制", width=100), self.gpu_memory_slider, self.gpu_memory_value_text]),
                self.gpu_memory_hint,
                self.gpu_device_dropdown,
                self.gpu_device_hint,
                self.memory_arena_switch,
            ],
            spacing=16,
        )

        self.gpu_advanced_title = ft.Text(
            "高级参数",
            size=14,
            weight=ft.FontWeight.W_500,
        )

        self.gpu_advanced_container = ft.Container(advanced_content, visible=gpu_enabled)
        self.gpu_advanced_title.visible = gpu_enabled

        info_text = ft.Text(
            "启用GPU加速可显著提升图像与视频处理速度。建议根据实际GPU显存设置限制，推荐为总显存的60-80%。",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    section_title,
                    ft.Container(height=6),
                    self.gpu_acceleration_switch,
                    ft.Container(height=4),
                    status_text,
                    ft.Container(height=6),
                    self.gpu_advanced_title,
                    ft.Container(height=4),
                    self.gpu_advanced_container,
                    ft.Container(height=4),
                    info_text,
                ],
                spacing=0,
            ),
            padding=PADDING_LARGE,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
    
    def _build_performance_optimization_section(self) -> ft.Container:
        """构建性能优化设置部分。"""
        
        # 获取当前配置
        cpu_threads = self.config_service.get_config_value("onnx_cpu_threads", 0)
        execution_mode = self.config_service.get_config_value("onnx_execution_mode", "sequential")
        _default_model_cache = platform.system() == "Darwin" and "arm" in (platform.machine() or "").lower()
        enable_model_cache = self.config_service.get_config_value("onnx_enable_model_cache", _default_model_cache)
        
        # CPU线程数设置
        self.cpu_threads_value_text = ft.Text(
            f"{cpu_threads if cpu_threads > 0 else '自动'}",
            size=13,
            text_align=ft.TextAlign.END,
            width=80,
        )
        
        self.cpu_threads_slider = ft.Slider(
            min=0,
            max=16,
            divisions=16,
            value=cpu_threads,
            expand=True,
            on_change=self._on_cpu_threads_change,
        )
        
        self.execution_mode_radio = ft.RadioGroup(
            content=ft.Row([
                ft.Radio(value="sequential", label="顺序执行（省内存）"),
                ft.Radio(value="parallel", label="并行执行（多核）"),
            ], tight=True, spacing=10),
            value=execution_mode, on_change=self._on_execution_mode_change,
        )
        self.model_cache_switch = workspace_switch(
            label="将编译与优化后的模型缓存到磁盘", value=enable_model_cache, on_change=self._on_model_cache_change,
        )
        cache_hint = (
            "缓存在对应模型同级目录（macOS Apple Silicon Metal 编译缓存位于 .coreml_cache/，ONNX 图优化缓存为 .optimized.onnx），首次运行生成，后续启动直接加载复用。"
            if platform.system() == "Darwin"
            else "缓存在对应模型同级目录（生成 .optimized.onnx 图优化缓存），首次运行写入磁盘，后续启动直接加载复用。"
        )
        return ft.Container(ft.Column([
            ft.Text("CPU 推理与模型编译缓存", size=16, weight=ft.FontWeight.W_600),
            ft.Row([ft.Text("执行模式", size=13, width=100), self.execution_mode_radio], wrap=True),
            ft.Row([ft.Text("推理线程数", size=13, width=100), self.cpu_threads_slider, self.cpu_threads_value_text]),
            ft.Text("线程数为 0 时自动检测。并行执行会增加内存占用。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            self.model_cache_switch,
            ft.Text(cache_hint, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=4))

    def _on_gpu_acceleration_change(self, e: ft.ControlEvent) -> None:
        """GPU加速开关改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        enabled = e.control.value
        self.config_service.set_config_value("gpu_acceleration_user_set", True)
        if self.config_service.set_config_value("gpu_acceleration", enabled):
            status = "已启用" if enabled else "已禁用"
            self._show_snackbar(f"GPU加速{status}，下次处理或加载模型时生效", ft.Colors.GREEN)
            if hasattr(self, "gpu_advanced_container"):
                self._update_gpu_controls_state(enabled)
        else:
            self._show_snackbar("GPU加速设置更新失败", ft.Colors.RED)
    
    def _on_gpu_memory_dragging(self, e: ft.ControlEvent) -> None:
        """GPU内存限制拖动中事件处理（实时更新文本显示）。
        
        Args:
            e: 控件事件对象
        """
        memory_limit = int(e.control.value)
        self.gpu_memory_value_text.value = f"{memory_limit} MB"
        try:
            self.gpu_memory_value_text.update()
        except Exception:
            pass

    def _on_gpu_memory_change(self, e: ft.ControlEvent) -> None:
        """GPU内存限制拖动结束事件处理（保存配置并提示）。
        
        Args:
            e: 控件事件对象
        """
        memory_limit = int(e.control.value)
        self.gpu_memory_value_text.value = f"{memory_limit} MB"
        if self.config_service.set_config_value("gpu_memory_limit", memory_limit):
            self._show_snackbar(f"GPU内存限制已设置为 {memory_limit} MB，下次处理时生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("GPU内存限制设置更新失败", ft.Colors.RED)
    
    def _on_gpu_device_change(self, e: ft.ControlEvent) -> None:
        """GPU设备ID改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        device_id = int(e.control.value)
        if self.config_service.set_config_value("gpu_device_id", device_id):
            self._show_snackbar(f"GPU设备已设置为 GPU {device_id}，下次处理时生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("GPU设备设置更新失败", ft.Colors.RED)
    
    def _on_memory_arena_change(self, e: ft.ControlEvent) -> None:
        """内存池优化开关改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        enabled = e.control.value
        if self.config_service.set_config_value("gpu_enable_memory_arena", enabled):
            status = "已启用" if enabled else "已禁用"
            self._show_snackbar(f"内存池优化{status}，下次处理时生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("内存池优化设置更新失败", ft.Colors.RED)
    
    def _on_cpu_threads_change(self, e: ft.ControlEvent) -> None:
        """CPU线程数改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        threads = int(e.control.value)
        if self.config_service.set_config_value("onnx_cpu_threads", threads):
            self.cpu_threads_value_text.value = f"{threads if threads > 0 else '自动'}"
            try:
                self._page.update()
            except Exception:
                pass
            
            display_text = f"自动检测" if threads == 0 else f"{threads} 个线程"
            self._show_snackbar(f"CPU推理线程数已设置为 {display_text}", ft.Colors.GREEN)
        else:
            self._show_snackbar("CPU线程数设置更新失败", ft.Colors.RED)
    
    def _on_execution_mode_change(self, e: ft.ControlEvent) -> None:
        """执行模式改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        mode = e.control.value
        if self.config_service.set_config_value("onnx_execution_mode", mode):
            mode_text = "顺序执行" if mode == "sequential" else "并行执行"
            self._show_snackbar(f"执行模式已设置为 {mode_text}", ft.Colors.GREEN)
        else:
            self._show_snackbar("执行模式设置更新失败", ft.Colors.RED)
    
    def _on_model_cache_change(self, e: ft.ControlEvent) -> None:
        """模型缓存开关改变事件处理。
        
        Args:
            e: 控件事件对象
        """
        enabled = e.control.value
        self.config_service.set_config_value("onnx_model_cache_user_set", True)
        if self.config_service.set_config_value("onnx_enable_model_cache", enabled):
            status = "已启用" if enabled else "已禁用"
            hint = "（首次推理生成缓存，后续启动直接复用）" if enabled else ""
            self._show_snackbar(f"模型编译与优化缓存{status}{hint}", ft.Colors.GREEN)
        else:
            self._show_snackbar("模型缓存设置更新失败", ft.Colors.RED)

    def _update_gpu_controls_state(self, enabled: bool) -> None:
        """根据GPU加速开关更新高级参数控件的可用状态。"""

        self.gpu_advanced_title.visible = enabled
        self.gpu_advanced_container.visible = enabled

        try:
            self._page.update()
        except Exception:
            pass
    
    def _build_theme_color_section(self) -> ft.Container:
        """构建主题色设置部分。
        
        Returns:
            主题色设置容器
        """
        # 预定义的主题色
        theme_colors = [
            (PRIMARY_COLOR, "蓝色", "默认"),
            ("#637C70", "灰绿色", "沉稳"),
            ("#667EEA", "蓝紫色", "柔和"),
            ("#6366F1", "靛蓝色", "科技感"),
            ("#8B5CF6", "紫色", "优雅"),
            ("#EC4899", "粉红色", "活力"),
            ("#F43F5E", "玫瑰红", "激情"),
            ("#D2D5E1", "浅灰蓝", "柔和"),
            ("#F97316", "橙色", "温暖"),
            ("#F59E0B", "琥珀色", "明亮"),
            ("#10B981", "绿色", "清新"),
            ("#14B8A6", "青色", "自然"),
            ("#06B6D4", "天蓝色", "清爽"),
            ("#0EA5E9", "天空蓝", "开阔"),
            ("#6B7280", "灰色", "稳重"),
            ("#1F2937", "深灰", "专业"),
            ("#000000", "黑色", "经典"),
        ]
        
        # 获取当前主题色
        current_theme_color = self.config_service.get_config_value("theme_color", PRIMARY_COLOR)
        
        self.theme_color_cards = []
        for color, name, desc in theme_colors:
            r, g, b = self._hex_to_rgb(color)
            dark_check = 0.299 * r + 0.587 * g + 0.114 * b > 145
            swatch = ft.Container(
                ft.Icon(ft.Icons.CHECK, color=ft.Colors.BLACK if dark_check else ft.Colors.WHITE, size=16),
                width=30, height=30, bgcolor=color, alignment=ft.Alignment.CENTER, border_radius=15,
                data=color, tooltip=f"{name} · {desc} · {color}", ink=True, on_click=self._on_theme_color_click,
            )
            self.theme_color_cards.append(ft.Semantics(content=swatch, label=name, button=True))

        self.custom_color_button = ft.TextButton("自定义", icon=ft.Icons.PALETTE_OUTLINED,
                                                 on_click=self._open_color_picker)
        self._refresh_theme_color_cards(current_theme_color)
        return ft.Container(ft.Row([
            ft.Text("主题颜色", size=13, width=90),
            ft.Row([*self.theme_color_cards, self.custom_color_button], expand=True,
                   wrap=True, spacing=4, run_spacing=4),
        ], spacing=8))

    def _refresh_theme_color_cards(self, color: str) -> None:
        selected_preset = False
        for item in self.theme_color_cards:
            card = item.content
            selected = card.data.upper() == color.upper()
            item.selected = selected
            selected_preset |= selected
            card.border = ft.Border.all(2 if selected else 1,
                                        ft.Colors.ON_SURFACE if selected else ft.Colors.OUTLINE_VARIANT)
            card.content.visible = selected
        self.custom_color_button.icon = ft.Icons.PALETTE_OUTLINED if selected_preset else ft.Icons.CHECK
        self.custom_color_button.tooltip = "选择自定义主题色" if selected_preset else f"当前自定义颜色 {color}"

    def _hex_to_rgb(self, hex_color: str) -> tuple:
        """将十六进制颜色转换为RGB值。
        
        Args:
            hex_color: 十六进制颜色值（如#667EEA）
        
        Returns:
            RGB元组 (r, g, b)
        """
        hex_color = hex_color.lstrip('#')
        return tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
    
    def _rgb_to_hex(self, r: int, g: int, b: int) -> str:
        """将RGB值转换为十六进制颜色。
        
        Args:
            r: 红色值 (0-255)
            g: 绿色值 (0-255)
            b: 蓝色值 (0-255)
        
        Returns:
            十六进制颜色值（如#667EEA）
        """
        return f"#{r:02x}{g:02x}{b:02x}".upper()
    
    def _open_color_picker(self, e: ft.ControlEvent) -> None:
        """打开调色盘对话框。
        
        Args:
            e: 控件事件对象
        """
        # 当前主题色
        current_color_hex = self.config_service.get_config_value("theme_color", PRIMARY_COLOR)
        current_color_rgb = self._hex_to_rgb(current_color_hex)
        
        # 颜色预览框
        preview_box = ft.Container(
            width=100,
            height=100,
            bgcolor=current_color_hex,
            border_radius=12,
            border=ft.Border.all(2, ft.Colors.OUTLINE),
        )
        
        # RGB文本显示
        rgb_text = ft.Text(
            f"RGB({current_color_rgb[0]}, {current_color_rgb[1]}, {current_color_rgb[2]})",
            size=14,
            weight=ft.FontWeight.W_500,
        )
        
        # 颜色代码输入框
        color_input = workspace_text_field(
            label="颜色代码",
            hint_text="#667EEA",
            value=current_color_hex,
            width=200,
        )
        
        # RGB 滑块
        r_slider = ft.Slider(
            min=0,
            max=255,
            divisions=255,
            value=current_color_rgb[0],
            label="{value}",
            on_change=lambda e: self._update_color_preview_in_dialog(
                int(r_slider.value),
                int(g_slider.value),
                int(b_slider.value),
                preview_box,
                rgb_text,
                color_input
            ),
        )
        
        g_slider = ft.Slider(
            min=0,
            max=255,
            divisions=255,
            value=current_color_rgb[1],
            label="{value}",
            on_change=lambda e: self._update_color_preview_in_dialog(
                int(r_slider.value),
                int(g_slider.value),
                int(b_slider.value),
                preview_box,
                rgb_text,
                color_input
            ),
        )
        
        b_slider = ft.Slider(
            min=0,
            max=255,
            divisions=255,
            value=current_color_rgb[2],
            label="{value}",
            on_change=lambda e: self._update_color_preview_in_dialog(
                int(r_slider.value),
                int(g_slider.value),
                int(b_slider.value),
                preview_box,
                rgb_text,
                color_input
            ),
        )
        
        # 常用颜色预设
        preset_colors = [
            (PRIMARY_COLOR, "蓝色", "默认"),
            ("#637C70", "灰绿色", "沉稳"),
            ("#667EEA", "蓝紫色", "柔和"),
            ("#6366F1", "靛蓝色", "科技感"),
            ("#8B5CF6", "紫色", "优雅"),
            ("#EC4899", "粉红色", "活力"),
            ("#F43F5E", "玫瑰红", "激情"),
            ("#EF4444", "红色", "热烈"),
            ("#F97316", "橙色", "温暖"),
            ("#F59E0B", "琥珀色", "明亮"),
            ("#10B981", "绿色", "清新"),
            ("#14B8A6", "青色", "自然"),
            ("#06B6D4", "天蓝色", "清爽"),
            ("#0EA5E9", "天空蓝", "开阔"),
            ("#6B7280", "灰色", "稳重"),
            ("#1F2937", "深灰", "专业"),
            ("#000000", "黑色", "经典"),
            ("#FFFFFF", "白色", "纯净"),
        ]
        
        preset_buttons = []
        for hex_color, name, desc in preset_colors:
            rgb = self._hex_to_rgb(hex_color)
            preset_buttons.append(
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Container(
                                width=50,
                                height=50,
                                bgcolor=hex_color,
                                border_radius=8,
                                border=ft.Border.all(2, ft.Colors.OUTLINE),
                                ink=True,
                                on_click=lambda e, c=hex_color, r=rgb[0], g=rgb[1], b=rgb[2]: self._apply_preset_color(
                                    c, r, g, b, r_slider, g_slider, b_slider, preview_box, rgb_text, color_input
                                ),
                            ),
                            ft.Text(name, size=10, text_align=ft.TextAlign.CENTER),
                        ],
                        spacing=4,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=4,
                )
            )
        
        # 颜色输入框变化事件
        def on_color_input_change(e: ft.ControlEvent):
            color_value = e.control.value.strip()
            if color_value and not color_value.startswith("#"):
                color_value = "#" + color_value
            
            # 验证颜色格式并更新
            import re
            if re.match(r'^#[0-9A-Fa-f]{6}$', color_value):
                rgb = self._hex_to_rgb(color_value)
                r_slider.value = rgb[0]
                g_slider.value = rgb[1]
                b_slider.value = rgb[2]
                self._update_color_preview_in_dialog(
                    rgb[0], rgb[1], rgb[2], preview_box, rgb_text, color_input
                )
        
        color_input.on_change = on_color_input_change
        
        # 对话框内容
        dialog_content = ft.Container(
            content=ft.Column(
                controls=[
                    # 预览区域
                    ft.Row(
                        controls=[
                            preview_box,
                            ft.Column(
                                controls=[
                                    rgb_text,
                                    color_input,
                                    ft.Text("调整RGB值或输入颜色代码", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                        ],
                        spacing=PADDING_LARGE,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                    ft.Divider(),
                    # RGB滑块
                    ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Text("R:", width=20, color=ft.Colors.RED),
                                    ft.Container(content=r_slider, expand=True),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                            ft.Row(
                                controls=[
                                    ft.Text("G:", width=20, color=ft.Colors.GREEN),
                                    ft.Container(content=g_slider, expand=True),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                            ft.Row(
                                controls=[
                                    ft.Text("B:", width=20, color=ft.Colors.BLUE),
                                    ft.Container(content=b_slider, expand=True),
                                ],
                                spacing=PADDING_SMALL,
                            ),
                        ],
                        spacing=PADDING_SMALL,
                    ),
                    ft.Divider(),
                    # 常用颜色
                    ft.Text("常用颜色:", size=12, weight=ft.FontWeight.W_500),
                    ft.Row(
                        controls=preset_buttons,
                        wrap=True,
                        spacing=PADDING_SMALL,
                        run_spacing=PADDING_SMALL,
                    ),
                ],
                spacing=PADDING_MEDIUM,
                scroll=ft.ScrollMode.AUTO,
            ),
            width=500,
            height=500,
        )
        
        # 创建对话框
        def close_dialog(apply: bool = False):
            if apply:
                color_value = color_input.value.strip()
                if color_value:
                    self._apply_custom_color(color_value)
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.pop_dialog()
        
        self.color_picker_dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("选择自定义颜色"),
            content=dialog_content,
            actions=[
                ft.TextButton("取消", on_click=lambda e: close_dialog(False)),
                ft.Button("应用", on_click=lambda e: close_dialog(True)),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(self.color_picker_dialog)
    
    def _update_color_preview_in_dialog(
        self,
        r: int,
        g: int,
        b: int,
        preview_box: ft.Container,
        rgb_text: ft.Text,
        color_input: ft.TextField
    ) -> None:
        """更新对话框中的颜色预览。
        
        Args:
            r: 红色值
            g: 绿色值
            b: 蓝色值
            preview_box: 预览框容器
            rgb_text: RGB文本控件
            color_input: 颜色输入框
        """
        hex_color = self._rgb_to_hex(r, g, b)
        preview_box.bgcolor = hex_color
        rgb_text.value = f"RGB({r}, {g}, {b})"
        color_input.value = hex_color
        try:
            self._page.update()
        except Exception:
            pass
    
    def _apply_preset_color(
        self,
        hex_color: str,
        r: int,
        g: int,
        b: int,
        r_slider: ft.Slider,
        g_slider: ft.Slider,
        b_slider: ft.Slider,
        preview_box: ft.Container,
        rgb_text: ft.Text,
        color_input: ft.TextField
    ) -> None:
        """应用预设颜色。
        
        Args:
            hex_color: 十六进制颜色值
            r: 红色值
            g: 绿色值
            b: 蓝色值
            r_slider: R滑块
            g_slider: G滑块
            b_slider: B滑块
            preview_box: 预览框容器
            rgb_text: RGB文本控件
            color_input: 颜色输入框
        """
        r_slider.value = r
        g_slider.value = g
        b_slider.value = b
        self._update_color_preview_in_dialog(r, g, b, preview_box, rgb_text, color_input)
    
    
    def _apply_custom_color(self, color_value: str) -> None:
        """应用自定义颜色。
        
        Args:
            color_value: 颜色值
        """
        # 确保以#开头
        if not color_value.startswith("#"):
            color_value = "#" + color_value
        
        # 验证颜色格式
        import re
        if not re.match(r'^#[0-9A-Fa-f]{6}$', color_value):
            self._show_snackbar("颜色格式错误，请使用#RRGGBB格式（如#667EEA）", ft.Colors.RED)
            return
        
        # 保存并应用颜色
        if self.config_service.set_config_value("theme_color", color_value.upper()):
            # 通过 _saved_page 获取页面引用(因为 self._page 可能在布局重建后失效)
            page = getattr(self, '_saved_page', self._page)
            # 立即更新页面主题色
            if page and page.theme:
                page.theme.color_scheme_seed = color_value
            if page and page.dark_theme:
                page.dark_theme.color_scheme_seed = color_value
            
            self._refresh_theme_color_cards(color_value)

            # 更新整个页面（无需逐个卡片 update，page.update 会统一刷新）
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
            self._show_snackbar(f"自定义主题色已应用: {color_value}", ft.Colors.GREEN)
        else:
            self._show_snackbar("主题色更新失败", ft.Colors.RED)
    
    def _on_theme_color_click(self, e: ft.ControlEvent) -> None:
        """主题色卡片点击事件处理。
        
        Args:
            e: 控件事件对象
        """
        clicked_color: str = e.control.data
        current_color = self.config_service.get_config_value("theme_color", PRIMARY_COLOR)
        
        if clicked_color == current_color:
            return  # 已选中，无需更新
        
        # 保存主题色设置
        if self.config_service.set_config_value("theme_color", clicked_color):
            # 通过 _saved_page 获取页面引用(因为 self._page 可能在布局重建后失效)
            page = getattr(self, '_saved_page', self._page)
            # 立即更新页面主题色
            if page and page.theme:
                page.theme.color_scheme_seed = clicked_color
            if page and page.dark_theme:
                page.dark_theme.color_scheme_seed = clicked_color
            
            self._refresh_theme_color_cards(clicked_color)

            # 更新整个页面（无需逐个卡片 update，page.update 会统一刷新）
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
            self._show_snackbar("主题色已更新", ft.Colors.GREEN)
        else:
            self._show_snackbar("主题色更新失败", ft.Colors.RED)
    
    def _build_font_section(self) -> ft.Container:
        """构建字体设置部分。
        
        Returns:
            字体设置容器
        """
        # 获取系统已安装的字体列表（保存为实例变量）
        self.system_fonts = get_system_fonts()
        
        # 获取当前字体
        current_font = self.config_service.get_config_value("font_family", "System")
        current_scale = self.config_service.get_config_value("font_scale", 1.0)
        
        # 确保当前字体在列表中（如果不在，添加它）
        font_keys = [font[0] for font in self.system_fonts]
        if current_font and current_font not in font_keys:
            # 只有当 current_font 有效时才添加
            self.system_fonts.insert(1, (current_font, current_font))
        
        # 获取当前字体的显示名称
        current_font_display = current_font
        for font_key, font_name in self.system_fonts:
            if font_key == current_font:
                current_font_display = font_name
                break
        
        # 当前字体显示文本
        self.current_font_text = ft.Text(
            current_font_display,
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        
        # 字体选择区域（重新设计为卡片样式）
        self.font_selector_tile = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Container(
                        content=ft.Icon(ft.Icons.FONT_DOWNLOAD_OUTLINED, size=24, color=ft.Colors.PRIMARY),
                        padding=10,
                        bgcolor=ft.Colors.with_opacity(0.1, ft.Colors.PRIMARY),
                        border_radius=8,
                    ),
                    ft.Container(width=12),
                    ft.Column(
                        controls=[
                            ft.Text("字体系列", size=15, weight=ft.FontWeight.W_500),
                            self.current_font_text,
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=20, color=ft.Colors.OUTLINE),
                ],
                alignment=ft.MainAxisAlignment.START,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            ink=True,
            on_click=self._open_font_selector_dialog,
        )
        
        # 字体大小滑块
        self.font_scale_text = ft.Text(
            f"{int(current_scale * 100)}%",
            size=13,
            weight=ft.FontWeight.W_500,
        )
        
        self.font_scale_slider = ft.Slider(
            min=80,
            max=150,
            divisions=14,
            value=current_scale * 100,
            label="{value}%",
            on_change=self._on_font_scale_change,
        )
        
        # 预览文本
        from components.app_theme import resolve_effective_font_family
        base_preview_size = 16
        preview_size = int(base_preview_size * current_scale)
        self.font_preview_text = ft.Text(
            "字体预览文本 Font Preview Text 0123456789",
            size=preview_size,
            font_family=resolve_effective_font_family(current_font),
        )
        
        self.font_scale_slider.expand = True
        self.font_selector_tile.padding = ft.Padding.symmetric(horizontal=10, vertical=4)
        return ft.Container(ft.Column([
            ft.Text("字体", size=16, weight=ft.FontWeight.W_600),
            ft.ResponsiveRow([
                ft.Container(self.font_selector_tile, col={"xs": 12, "md": 5}),
                ft.Row([ft.Text("字号", size=13), self.font_scale_slider, self.font_scale_text],
                       col={"xs": 12, "md": 7}),
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            self.font_preview_text,
            ft.Text("更改字体后需重启应用才能完全生效", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=4))

    def _build_about_section(self) -> ft.Container:
        """构建关于部分。
        
        Returns:
            关于部分容器
        """
        # 更新状态显示组件
        self.update_status_text: ft.Text = ft.Text(
            "",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
            visible=False,
        )
        
        self.update_status_icon: ft.Icon = ft.Icon(
            ft.Icons.INFO_OUTLINE,
            size=16,
            color=ft.Colors.ON_SURFACE_VARIANT,
            visible=False,
        )
        
        # 更新按钮（当有新版本时显示）
        self.update_download_button: ft.TextButton = ft.TextButton(
            "查看更新",
            icon=ft.Icons.SYSTEM_UPDATE,
            visible=False,
            on_click=self._on_open_download_page,
            tooltip="查看更新详情并选择更新方式",
        )
        
        # 更新状态行
        self.update_status_row: ft.Row = ft.Row(
            controls=[
                self.update_status_icon,
                self.update_status_text,
                self.update_download_button,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        
        # 检查更新按钮
        self.check_update_button: ft.OutlinedButton = ft.OutlinedButton(
            content="检查更新",
            icon=ft.Icons.REFRESH,
            on_click=self._on_check_update,
            tooltip="检查是否有新版本",
        )
        
        # 检查更新进度指示器
        self.update_progress: ft.ProgressRing = ft.ProgressRing(
            width=16,
            height=16,
            stroke_width=2,
            visible=False,
        )
        
        # 启动时自动检测更新开关
        auto_check_update = self.config_service.get_config_value("auto_check_update", True)
        self.auto_check_update_switch = workspace_switch(
            label="启动时自动检测更新",
            value=auto_check_update,
            on_change=self._on_auto_check_update_change,
        )
        
        return ft.Container(ft.Column([
            ft.Row([
                ft.Text("MTools", size=20, weight=ft.FontWeight.W_600),
                ft.Text(get_full_version_string(), size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                self.check_update_button, self.update_progress,
            ], spacing=10, wrap=True),
            self.update_status_row,
            self.auto_check_update_switch,
            ft.Text(APP_DESCRIPTION, size=14),
            ft.Row([
                ft.Text("作者  一铭", size=13),
                ft.Text(f"QQ 交流群  {OFFICIAL_QQ_GROUP}", size=13, selectable=True),
            ], spacing=16, wrap=True),
            ft.Row([
                ft.TextButton("国内下载页", icon=ft.Icons.LINK,
                              on_click=lambda e: webbrowser.open("https://openlist.wer.plus/MTools")),
                ft.TextButton("GitHub", icon=ft.Icons.LINK,
                              on_click=lambda e: webbrowser.open("https://github.com/HG-ha/MTools")),
            ], spacing=8, wrap=True),
        ], spacing=6))

    def _on_check_update(self, e: ft.ControlEvent) -> None:
        """检查更新按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        # 显示进度指示器
        self.update_progress.visible = True
        self.check_update_button.disabled = True
        self.update_status_text.visible = False
        self.update_status_icon.visible = False
        self.update_download_button.visible = False
        
        # 更新 UI
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.update()
        
        # 在异步任务中检查更新
        async def check_update_task():
            import asyncio
            try:
                update_service = UpdateService()
                update_info = await asyncio.to_thread(update_service.check_update)
                
                # 在主线程中更新UI
                self._update_check_result(update_info)
            except Exception as ex:
                logger.error(f"检查更新出错: {ex}")
                self._update_check_result(UpdateInfo(
                    status=UpdateStatus.ERROR,
                    current_version=APP_VERSION,
                    error_message=f"检查更新出错: {str(ex)}",
                ))
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.run_task(check_update_task)
    
    def _update_check_result(self, update_info: UpdateInfo) -> None:
        """更新检查结果到UI。
        
        Args:
            update_info: 更新信息对象
        """
        # 保存更新信息用于下载
        self._latest_update_info = update_info
        
        # 隐藏进度指示器
        self.update_progress.visible = False
        self.check_update_button.disabled = False
        
        # 根据状态更新UI
        if update_info.status == UpdateStatus.UP_TO_DATE:
            self.update_status_icon.name = ft.Icons.CHECK_CIRCLE_OUTLINE
            self.update_status_icon.color = ft.Colors.GREEN
            self.update_status_text.value = "已是最新版本"
            self.update_status_text.color = ft.Colors.GREEN
            self.update_download_button.visible = False
            
        elif update_info.status == UpdateStatus.UPDATE_AVAILABLE:
            self.update_status_icon.name = ft.Icons.NEW_RELEASES
            self.update_status_icon.color = ft.Colors.ORANGE
            self.update_status_text.value = f"发现新版本: {update_info.latest_version}"
            self.update_status_text.color = ft.Colors.ORANGE
            self.update_download_button.visible = True
            
        elif update_info.status == UpdateStatus.ERROR:
            self.update_status_icon.name = ft.Icons.ERROR_OUTLINE
            self.update_status_icon.color = ft.Colors.RED
            self.update_status_text.value = update_info.error_message or "检查更新失败"
            self.update_status_text.color = ft.Colors.RED
            self.update_download_button.visible = False
        
        self.update_status_icon.visible = True
        self.update_status_text.visible = True
        
        # 使用保存的页面引用更新 UI
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.update()
    
    def _on_open_download_page(self, e: ft.ControlEvent) -> None:
        """打开下载页面或开始自动更新。
        
        Args:
            e: 控件事件对象
        """
        if not hasattr(self, '_latest_update_info') or not self._latest_update_info:
            return
        
        update_info = self._latest_update_info
        
        # 如果有下载链接，显示对话框让用户选择
        if update_info.download_url:
            self._show_update_dialog(update_info)
        else:
            # 没有下载链接，打开浏览器
            import webbrowser
            url = update_info.release_url or "https://github.com/HG-ha/MTools/releases"
            webbrowser.open(url)
    
    def _show_update_dialog(self, update_info: UpdateInfo) -> None:
        """显示更新对话框。
        
        Args:
            update_info: 更新信息
        """
        # 完整保留更新说明，支持自由滚动浏览
        release_notes = (update_info.release_notes or "").strip() or "暂无更新说明"
        
        # 创建进度条
        progress_bar = ft.ProgressBar(value=0, visible=False)
        progress_text = ft.Text("", size=12, visible=False)
        
        # 创建按钮
        auto_update_btn = ft.Button(
            content="自动更新",
            icon=ft.Icons.SYSTEM_UPDATE,
            on_click=lambda _: self._start_auto_update(
                update_info, 
                dialog, 
                auto_update_btn, 
                manual_btn, 
                progress_bar, 
                progress_text
            ),
        )
        
        manual_btn = ft.OutlinedButton(
            content="手动下载",
            icon=ft.Icons.OPEN_IN_BROWSER,
            on_click=lambda _: self._open_release_page(update_info, dialog),
        )
        
        cancel_btn = ft.TextButton(
            content="取消",
            on_click=lambda _: self._close_dialog(dialog),
        )
        
        # 创建对话框（单层 ListView 避免外层与内层嵌套滚动冲突）
        dialog = ft.AlertDialog(
            title=ft.Text(f"发现新版本 {update_info.latest_version}"),
            content=ft.Container(
                width=540,
                content=ft.Column(
                    controls=[
                        ft.Text("更新说明:", weight=ft.FontWeight.BOLD, size=14),
                        ft.Container(
                            content=ft.ListView(
                                controls=[
                                    ft.Markdown(
                                        value=release_notes,
                                        selectable=True,
                                        extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                                        on_tap_link=lambda e: webbrowser.open(e.data),
                                    ),
                                ],
                                padding=ft.Padding.all(12),
                                spacing=4,
                            ),
                            bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.ON_SURFACE),
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=BORDER_RADIUS_MEDIUM,
                            width=540,
                            height=360,
                        ),
                        ft.Container(height=PADDING_SMALL),
                        progress_bar,
                        progress_text,
                    ],
                    tight=True,
                    spacing=6,
                ),
            ),
            actions=[
                auto_update_btn,
                manual_btn,
                cancel_btn,
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(dialog)
    
    def _start_auto_update(
        self, 
        update_info: UpdateInfo,
        dialog: ft.AlertDialog,
        auto_btn: ft.Button,
        manual_btn: ft.OutlinedButton,
        progress_bar: ft.ProgressBar,
        progress_text: ft.Text
    ) -> None:
        """开始自动更新。
        
        Args:
            update_info: 更新信息
            dialog: 对话框
            auto_btn: 自动更新按钮
            manual_btn: 手动下载按钮
            progress_bar: 进度条
            progress_text: 进度文本
        """
        # 禁用按钮
        auto_btn.disabled = True
        manual_btn.disabled = True
        
        # 显示进度条
        progress_bar.visible = True
        progress_text.visible = True
        progress_text.value = "正在下载更新..."
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.update()
        
        # 在异步任务中下载和安装更新
        async def update_task():
            try:
                import asyncio
                updater = AutoUpdater()
                
                # 定义进度回调（从 download_update 的异步上下文中调用，安全更新UI）
                def progress_callback(downloaded: int, total: int):
                    if total > 0:
                        progress = downloaded / total
                        async def _update_dl_progress():
                            progress_bar.value = progress
                            downloaded_mb = downloaded / 1024 / 1024
                            total_mb = total / 1024 / 1024
                            progress_text.value = f"下载中: {downloaded_mb:.1f}MB / {total_mb:.1f}MB ({progress*100:.0f}%)"
                            if page:
                                page.update()
                        try:
                            if page:
                                page.run_task(_update_dl_progress)
                        except Exception:
                            pass
                
                # 下载更新
                download_path = await updater.download_update(update_info.download_url, progress_callback)
                
                # 解压
                progress_text.value = "正在解压更新..."
                progress_bar.value = None  # 不确定进度
                if page:
                    page.update()
                
                extract_dir = await asyncio.to_thread(updater.extract_update, download_path)
                
                # 应用更新
                progress_text.value = "正在应用更新，应用即将重启..."
                if page:
                    page.update()
                
                await asyncio.sleep(1)  # 让用户看到提示
                
                # 定义优雅退出回调
                def exit_callback():
                    """使用标题栏的关闭方法优雅退出"""
                    try:
                        # 获取主视图
                        from views.main_view import MainView
                        main_view = getattr(page, 'main_view', None)
                        if main_view and hasattr(main_view, 'title_bar'):
                            # 使用标题栏的关闭方法（force=True 强制退出，不最小化到托盘）
                            main_view.title_bar._close_window(None, force=True)
                        else:
                            # 后备：直接关闭窗口
                            page.window.close()
                    except Exception as e:
                        logger.warning(f"优雅退出失败: {e}")
                        # 如果失败，让 apply_update 使用强制退出
                        raise
                
                # 应用更新会退出应用
                await asyncio.to_thread(updater.apply_update, extract_dir, exit_callback)
                
            except Exception as ex:
                logger.error(f"自动更新失败: {ex}")
                
                # 恢复按钮状态
                auto_btn.disabled = False
                manual_btn.disabled = False
                progress_bar.visible = False
                progress_text.visible = False
                
                # 显示错误信息
                progress_text.value = f"更新失败: {str(ex)}"
                progress_text.color = ft.Colors.RED
                progress_text.visible = True
                
                if page:
                    page.update()
        
        if page:
            page.run_task(update_task)
    
    def _open_release_page(self, update_info: UpdateInfo, dialog: ft.AlertDialog) -> None:
        """打开 Release 页面。
        
        Args:
            update_info: 更新信息
            dialog: 对话框
        """
        import webbrowser
        url = update_info.release_url or "https://github.com/HG-ha/MTools/releases"
        webbrowser.open(url)
        self._close_dialog(dialog)
    
    def _close_dialog(self, dialog: ft.AlertDialog) -> None:
        """关闭对话框。
        
        Args:
            dialog: 要关闭的对话框
        """
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.pop_dialog()
    
    def _on_auto_check_update_change(self, e: ft.ControlEvent) -> None:
        """自动检测更新开关状态变化事件。
        
        Args:
            e: 控件事件对象
        """
        self.config_service.set_config_value("auto_check_update", e.control.value)
        
        # 如果关闭自动检测，同时清除跳过的版本记录
        if not e.control.value:
            self.config_service.set_config_value("skipped_version", "")
        
        self._show_snackbar(
            "已开启启动时自动检测更新" if e.control.value else "已关闭启动时自动检测更新",
            ft.Colors.GREEN
        )
    
    def _refresh_storage_location(self, update=True):
        self.data_dir_text.value = str(self.config_service.get_data_dir())
        self.models_dir_text.value = f"模型目录：{self.config_service.get_models_dir()}"
        if update:
            self.data_dir_text.update()
            self.models_dir_text.update()
        if hasattr(self, "storage_summary_text"):
            self._refresh_storage_stats_async()

    def _storage_change_available(self):
        from services.model_store import ACTIVE_DOWNLOAD_STATES, get_model_store
        store = get_model_store(self.config_service)
        from services.extension_store import get_extension_store
        extension_store = get_extension_store(self.config_service)
        from services.gguf_model_service import GgufModelService
        gguf_tasks = GgufModelService.instance(self.config_service).tasks.copy().values()
        has_active_gguf = any(t.state in ("queued", "downloading") for t in gguf_tasks)
        if has_active_gguf or any(job.state in ACTIVE_DOWNLOAD_STATES for job in [*store.jobs.copy().values(), *extension_store.jobs.copy().values()]):
            is_custom = self.config_service.get_data_dir() != self.config_service._get_default_data_dir()
            self.dir_type_radio.value = "custom" if is_custom else "default"
            self.browse_button.disabled = not is_custom
            self._page.update()
            self._show_snackbar("请先等待模型或扩展安装完成，或在管理界面取消任务后，再更改数据目录。", ft.Colors.ORANGE)
            return False
        try:
            from services.local_ai_engine_service import LocalAiEngineService
            LocalAiEngineService.instance(self.config_service).shutdown_all()
        except Exception:
            pass
        return True

    def _on_dir_type_change(self, e: ft.ControlEvent) -> None:
        """目录类型切换事件处理。
        
        Args:
            e: 控件事件对象
        """
        is_custom: bool = e.control.value == "custom"
        
        if not is_custom:
            if not self._storage_change_available():
                return
            # 切换到默认目录
            old_dir = self.config_service.get_data_dir()
            default_dir = self.config_service._get_default_data_dir()
            
            # 如果新旧目录相同，不做任何操作
            if old_dir == default_dir:
                # 重置单选按钮为自定义（因为当前已经是默认目录）
                self.dir_type_radio.value = "custom"
                self.browse_button.disabled = False
                self.dir_type_radio.update()
                self.browse_button.update()
                self._show_snackbar("当前已经是默认目录", ft.Colors.ORANGE)
                return
            
            # 更新浏览按钮状态
            self.browse_button.disabled = True
            self.browse_button.update()
            
            # 检查旧目录是否有数据
            has_old_data = self.config_service.check_data_exists(old_dir)
            
            if has_old_data:
                # 有数据，询问是否迁移
                self._show_migrate_dialog(old_dir, default_dir)
            else:
                # 没有数据，直接切换
                if self.config_service.reset_to_default_dir():
                    self._refresh_storage_location()
                    # 单选按钮已经在用户点击时更新了，这里不需要再更新
                    self._show_snackbar("已切换到默认数据目录", ft.Colors.GREEN)
                else:
                    # 切换失败，恢复单选按钮状态
                    self.dir_type_radio.value = "custom"
                    self.browse_button.disabled = False
                    self.dir_type_radio.update()
                    self.browse_button.update()
                    self._show_snackbar("切换失败", ft.Colors.RED)
        else:
            # 切换到自定义路径
            self.browse_button.disabled = False
            self.browse_button.update()
    
    async def _on_browse_click(self, e: ft.ControlEvent) -> None:
        """浏览按钮点击事件处理。
        
        Args:
            e: 控件事件对象
        """
        if not self._storage_change_available():
            return
        folder_path = await get_directory_path(self._page, dialog_title="选择数据存储目录")
        if folder_path:
            # 检查是否需要迁移数据
            old_dir = self.config_service.get_data_dir()
            new_dir = Path(folder_path)
            
            # 如果新旧目录相同，不做任何操作
            if old_dir == new_dir:
                self._show_snackbar("新目录与当前目录相同", ft.Colors.ORANGE)
                return
            
            # 检查旧目录是否有数据
            has_old_data = self.config_service.check_data_exists(old_dir)
            
            if has_old_data:
                # 有数据，询问是否迁移
                self._show_migrate_dialog(old_dir, new_dir)
            else:
                # 没有数据，直接更改目录
                if self.config_service.set_data_dir(folder_path, is_custom=True):
                    self._refresh_storage_location()
                    
                    # 更新单选按钮状态
                    default_dir = self.config_service._get_default_data_dir()
                    is_custom_dir = (new_dir != default_dir)
                    self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                    self.browse_button.disabled = not is_custom_dir
                    self.dir_type_radio.update()
                    self.browse_button.update()
                    
                    self._show_snackbar("数据目录已更新", ft.Colors.GREEN)
                else:
                    self._show_snackbar("更新数据目录失败", ft.Colors.RED)
    
    def _show_migrate_dialog(self, old_dir: Path, new_dir: Path) -> None:
        """显示数据迁移确认对话框。
        
        Args:
            old_dir: 旧数据目录
            new_dir: 新数据目录
        """
        def on_migrate(e):
            """选择迁移数据"""
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.pop_dialog()
            # 显示迁移进度对话框
            self._show_migrate_progress_dialog(old_dir, new_dir)
        
        def on_no_migrate(e):
            """不迁移数据"""
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.pop_dialog()
            # 直接更改目录
            if self.config_service.set_data_dir(str(new_dir), is_custom=True):
                self._refresh_storage_location()
                
                # 更新单选按钮状态
                default_dir = self.config_service._get_default_data_dir()
                is_custom_dir = (new_dir != default_dir)
                self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                self.browse_button.disabled = not is_custom_dir
                self.dir_type_radio.update()
                self.browse_button.update()
                
                self._show_snackbar("数据目录已更新（未迁移旧数据）", ft.Colors.ORANGE)
            else:
                self._show_snackbar("更新数据目录失败", ft.Colors.RED)
        
        def on_cancel(e):
            """取消操作"""
            self._page.pop_dialog()
            
            # 恢复单选按钮状态（因为用户取消了操作）
            current_dir = self.config_service.get_data_dir()
            default_dir = self.config_service._get_default_data_dir()
            is_custom_dir = (current_dir != default_dir)
            self.dir_type_radio.value = "custom" if is_custom_dir else "default"
            self.browse_button.disabled = not is_custom_dir
            self.dir_type_radio.update()
            self.browse_button.update()
        
        dialog = ft.AlertDialog(
            title=ft.Text("发现旧数据", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Text(
                            "旧数据目录中包含数据，是否迁移到新目录？",
                            size=14,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Container(
                            content=ft.Column(
                                controls=[
                                    ft.Text("旧目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(old_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Container(height=PADDING_SMALL),
                                    ft.Text("新目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(new_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=PADDING_SMALL // 2,
                            ),
                            padding=PADDING_MEDIUM,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=BORDER_RADIUS_MEDIUM,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.BLUE),
                                ft.Text(
                                    "建议迁移数据以保留工具、模型等",
                                    size=12,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                    ],
                    spacing=0,
                    tight=True,
                ),
                width=500,
            ),
            actions=[
                ft.TextButton("取消", on_click=on_cancel),
                ft.TextButton("不迁移", on_click=on_no_migrate),
                ft.Button(
                    content="迁移数据",
                    on_click=on_migrate,
                    style=ft.ButtonStyle(
                        bgcolor=ft.Colors.PRIMARY,
                        color=ft.Colors.ON_PRIMARY,
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(dialog)
    
    def _show_migrate_progress_dialog(self, old_dir: Path, new_dir: Path) -> None:
        """显示数据迁移进度对话框。
        
        Args:
            old_dir: 旧数据目录
            new_dir: 新数据目录
        """
        progress_bar = ft.ProgressBar(width=400, value=0)
        progress_text = ft.Text("准备迁移...", size=14)
        
        dialog = ft.AlertDialog(
            title=ft.Text("正在迁移数据", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        progress_text,
                        ft.Container(height=PADDING_MEDIUM),
                        progress_bar,
                    ],
                    spacing=0,
                    tight=True,
                ),
                width=500,
            ),
            actions=[],  # 迁移时不显示按钮
        )
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.show_dialog(dialog)
        
        # 在异步任务中执行迁移
        async def migrate_task():
            import asyncio
            
            def progress_callback(current, total, message):
                """进度回调 - 通过 run_task 安全地更新UI"""
                async def _update_migrate_progress():
                    progress_bar.value = current / total if total > 0 else 0
                    progress_text.value = message
                    try:
                        _page = getattr(self, '_saved_page', self._page)
                        if _page:
                            _page.update()
                    except Exception:
                        pass
                try:
                    _page = getattr(self, '_saved_page', self._page)
                    if _page:
                        _page.run_task(_update_migrate_progress)
                except Exception:
                    pass
            
            # 执行迁移
            success, message = await asyncio.to_thread(
                self.config_service.migrate_data,
                old_dir, new_dir, progress_callback
            )
            
            # 关闭进度对话框
            try:
                _page = getattr(self, '_saved_page', self._page)
                if _page:
                    _page.pop_dialog()
            except Exception:
                pass
            
            if success:
                # 更新配置
                if self.config_service.set_data_dir(str(new_dir), is_custom=True):
                    self._refresh_storage_location(update=False)
                    
                    # 更新单选按钮状态
                    default_dir = self.config_service._get_default_data_dir()
                    is_custom_dir = (new_dir != default_dir)
                    self.dir_type_radio.value = "custom" if is_custom_dir else "default"
                    self.browse_button.disabled = not is_custom_dir
                    
                    _page = getattr(self, '_saved_page', self._page)
                    if _page:
                        _page.update()
                    
                    self._show_snackbar(f"✓ {message}", ft.Colors.GREEN)
                    
                    # 询问是否删除旧数据
                    await asyncio.sleep(0.5)  # 稍微延迟一下，让用户看到成功消息
                    self._show_delete_old_data_dialog(old_dir)
                else:
                    self._show_snackbar("更新配置失败", ft.Colors.RED)
            else:
                self._show_snackbar(f"✗ {message}", ft.Colors.RED)
        
        page = getattr(self, '_saved_page', self._page)
        if page:
            page.run_task(migrate_task)
    
    def _show_delete_old_data_dialog(self, old_dir: Path) -> None:
        """显示删除旧数据确认对话框。
        
        Args:
            old_dir: 旧数据目录
        """
        def on_delete(e):
            """删除旧数据"""
            self._page.pop_dialog()
            
            # 在异步任务中执行删除
            async def delete_task():
                import asyncio
                try:
                    import shutil
                    
                    if not old_dir.exists():
                        self._show_snackbar("旧目录不存在", ft.Colors.ORANGE)
                        return
                    
                    # 删除旧数据目录中的内容，但保留配置文件
                    _config_keep = {"config.json", "config.json.bak", "config.dat"}
                    def _do_delete():
                        count = 0
                        for item in old_dir.iterdir():
                            if item.name in _config_keep:
                                continue
                            try:
                                if item.is_dir():
                                    shutil.rmtree(item)
                                else:
                                    item.unlink()
                                count += 1
                            except Exception as e:
                                logger.error(f"删除 {item.name} 失败: {e}")
                        return count
                    
                    deleted_count = await asyncio.to_thread(_do_delete)
                    
                    if deleted_count > 0:
                        self._show_snackbar(f"已删除 {deleted_count} 项旧数据（保留了配置文件）", ft.Colors.GREEN)
                    else:
                        self._show_snackbar("没有需要删除的数据", ft.Colors.ORANGE)
                except Exception as e:
                    self._show_snackbar(f"删除失败: {str(e)}", ft.Colors.RED)
            
            self._page.run_task(delete_task)
        
        def on_keep(e):
            """保留旧数据"""
            self._page.pop_dialog()
            self._show_snackbar("已保留旧数据", ft.Colors.BLUE)
        
        dialog = ft.AlertDialog(
            title=ft.Text("删除旧数据？", size=18, weight=ft.FontWeight.W_600),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Text(
                            "数据已成功迁移到新目录。",
                            size=14,
                        ),
                        ft.Text(
                            "是否删除旧目录中的数据以释放磁盘空间？",
                            size=14,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Container(
                            content=ft.Column(
                                controls=[
                                    ft.Text("旧目录:", size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(str(old_dir), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=PADDING_SMALL // 2,
                            ),
                            padding=PADDING_MEDIUM,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=BORDER_RADIUS_MEDIUM,
                        ),
                        ft.Container(height=PADDING_MEDIUM),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.BLUE),
                                ft.Text(
                                    "将保留配置文件",
                                    size=12,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                        ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.WARNING_AMBER, size=16, color=ft.Colors.ORANGE),
                                ft.Text(
                                    "删除后无法恢复，请确认数据已成功迁移",
                                    size=12,
                                    color=ft.Colors.ORANGE,
                                ),
                            ],
                            spacing=PADDING_SMALL,
                        ),
                    ],
                    spacing=PADDING_SMALL // 2,
                    tight=True,
                ),
                width=500,
            ),
            actions=[
                ft.TextButton("保留", on_click=on_keep),
                ft.Button(
                    content="删除",
                    on_click=on_delete,
                    style=ft.ButtonStyle(
                        bgcolor=ft.Colors.ORANGE,
                        color=ft.Colors.WHITE,
                    ),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        self._page.show_dialog(dialog)
    
    def _on_export_config(self, e: ft.ControlEvent) -> None:
        """导出配置为明文 JSON 文件。"""
        async def _do_export():
            result = await save_file(
                self._page,
                dialog_title="导出配置文件",
                file_name="mtools_config.json",
                allowed_extensions=["json"],
            )
            if not result:
                return
            path = Path(result)
            if self.config_service.export_config(path):
                self._show_snackbar(f"配置已导出到 {path.name}", ft.Colors.GREEN)
            else:
                self._show_snackbar("导出失败", ft.Colors.RED)

        self._page.run_task(_do_export)

    def _on_import_config(self, e: ft.ControlEvent) -> None:
        """从明文 JSON 文件导入配置。"""
        async def _do_import():
            result = await pick_files(
                self._page,
                dialog_title="选择配置文件",
                allowed_extensions=["json"],
            )
            if not result:
                return
            path = Path(result[0].path)
            if self.config_service.import_config(path):
                self._show_snackbar("配置已导入，部分设置需重启后生效", ft.Colors.GREEN)
            else:
                self._show_snackbar("导入失败，请检查文件格式", ft.Colors.RED)

        self._page.run_task(_do_import)

    def _on_open_dir_click(self, e: ft.ControlEvent) -> None:
        """打开目录按钮点击事件处理。
        
        Args:
            e: 控件事件对象
        """
        import subprocess
        import platform
        
        data_dir: Path = self.config_service.get_data_dir()
        
        try:
            system: str = platform.system()
            if system == "Windows":
                subprocess.run(["explorer", str(data_dir)])
            elif system == "Darwin":
                subprocess.run(["open", str(data_dir)])
            else:
                subprocess.run(["xdg-open", str(data_dir)])
        except Exception as ex:
            self._show_snackbar(f"打开目录失败: {ex}", ft.Colors.RED)
    
    def _create_font_tile(self, font_key: str, font_display: str) -> ft.Container:
        """创建字体列表项。
        
        Args:
            font_key: 字体键名
            font_display: 字体显示名
            
        Returns:
            字体列表项容器
        """
        current_font = self.config_service.get_config_value("font_family", "System")
        is_selected = font_key == current_font
        
        return ft.Container(
            content=ft.Row(
                controls=[
                    # 左侧：字体信息
                    ft.Column(
                        controls=[
                            ft.Text(
                                font_display,
                                size=14,
                                weight=ft.FontWeight.BOLD if is_selected else ft.FontWeight.NORMAL,
                                color=ft.Colors.PRIMARY if is_selected else ft.Colors.ON_SURFACE,
                            ),
                            ft.Text(
                                "The quick brown fox jumps over the lazy dog",
                                size=13,
                                font_family=font_key,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=4,
                        expand=True,
                    ),
                    # 右侧：选中标记
                    ft.Icon(
                        ft.Icons.CHECK_CIRCLE,
                        color=ft.Colors.PRIMARY,
                        size=24,
                        visible=is_selected,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            padding=ft.Padding.all(12),
            ink=True,
            on_click=lambda e, fk=font_key, fd=font_display: self._apply_font_selection(fk, fd),
            border=ft.Border.all(1, ft.Colors.PRIMARY if is_selected else ft.Colors.TRANSPARENT),
            border_radius=BORDER_RADIUS_MEDIUM,
            bgcolor=ft.Colors.with_opacity(0.1, ft.Colors.PRIMARY) if is_selected else ft.Colors.with_opacity(0.02, ft.Colors.ON_SURFACE),
        )

    def _open_font_selector_dialog(self, e: ft.ControlEvent) -> None:
        """打开字体选择对话框。
        
        Args:
            e: 控件事件对象
        """
        # 确保文件选择器在页面overlay中
        if hasattr(self, 'font_file_picker') and self.font_file_picker not in self._page.overlay:
            self._page.overlay.append(self.font_file_picker)
            self._page.update()
        
        # 搜索框
        search_field = workspace_text_field(
            hint_text="搜索字体...",
            prefix_icon=ft.Icons.SEARCH,
            on_change=lambda e: self._filter_font_list(e.control.value),
            expand=True,
            height=40,
            content_padding=10,
            border_radius=BORDER_RADIUS_MEDIUM,
            text_size=14,
        )
        
        # 导入文件按钮
        import_btn = ft.Button(
            "导入字体文件",
            icon=ft.Icons.UPLOAD_FILE,
            on_click=self._pick_font_file,
            style=ft.ButtonStyle(
                padding=ft.Padding.symmetric(horizontal=16, vertical=0),
                shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            ),
            height=40,
        )
        
        # 初始化分页相关变量
        self.filtered_fonts = self.system_fonts
        self.current_page = 0
        self.PAGE_SIZE = 15  # 每页显示15个字体
        
        # 字体列表列
        self.font_list_column = ft.Column(
            controls=[],
            spacing=4,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        
        # 翻页控制组件
        self._page_info_text = ft.Text("0 / 0", size=12)
        
        self.first_page_btn = ft.IconButton(
            ft.Icons.FIRST_PAGE,
            on_click=lambda e: self._goto_first_page(),
            disabled=True,
            tooltip="首页",
            icon_size=20,
        )
        
        self.prev_page_btn = ft.IconButton(
            ft.Icons.CHEVRON_LEFT,
            on_click=lambda e: self._change_font_page(-1),
            disabled=True,
            tooltip="上一页",
            icon_size=20,
        )
        
        self.next_page_btn = ft.IconButton(
            ft.Icons.CHEVRON_RIGHT,
            on_click=lambda e: self._change_font_page(1),
            disabled=True,
            tooltip="下一页",
            icon_size=20,
        )
        
        self.last_page_btn = ft.IconButton(
            ft.Icons.LAST_PAGE,
            on_click=lambda e: self._goto_last_page(),
            disabled=True,
            tooltip="尾页",
            icon_size=20,
        )
        
        # 字体列表容器
        font_list_container = ft.Container(
            content=self.font_list_column,
            expand=True,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=4,
            bgcolor=ft.Colors.with_opacity(0.01, ft.Colors.ON_SURFACE),
        )
        
        # 对话框内容
        dialog_content = ft.Container(
            width=600,
            height=700,
            padding=PADDING_MEDIUM,
            content=ft.Column(
                controls=[
                    # 标题栏
                    ft.Row(
                        controls=[
                            ft.Text("选择字体", size=20, weight=ft.FontWeight.W_600),
                            ft.IconButton(ft.Icons.CLOSE, on_click=lambda e: self._close_font_selector_dialog()),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    ft.Container(height=10),
                    
                    # 搜索栏和导入按钮
                    ft.Row(
                        controls=[
                            search_field,
                            import_btn,
                        ],
                        spacing=10,
                    ),
                    ft.Container(height=10),
                    ft.Text(f"共 {len(self.system_fonts)} 个字体", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Container(height=5),
                    
                    # 列表区域
                    font_list_container,
                    
                    # 底部区域（分页）
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                self.first_page_btn,
                                self.prev_page_btn,
                                self._page_info_text,
                                self.next_page_btn,
                                self.last_page_btn,
                            ],
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                        padding=ft.Padding.only(top=PADDING_SMALL),
                    ),
                ],
                spacing=0,
            )
        )
        
        # 创建对话框
        self.font_selector_dialog = ft.AlertDialog(
            content=dialog_content,
            modal=True, # 模态对话框
            shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            content_padding=0,
        )
        
        # 显示对话框
        self._page.show_dialog(self.font_selector_dialog)
        
        # 初始加载第一页数据
        self._update_font_page()
    
    def _change_font_page(self, delta: int) -> None:
        """切换字体列表页码。
        
        Args:
            delta: 页码变化值（+1 或 -1）
        """
        new_page = self.current_page + delta
        max_page = max(0, (len(self.filtered_fonts) - 1) // self.PAGE_SIZE)
        
        if 0 <= new_page <= max_page:
            self.current_page = new_page
            self._update_font_page()
            
    def _goto_first_page(self) -> None:
        """跳转到第一页。"""
        self.current_page = 0
        self._update_font_page()
        
    def _goto_last_page(self) -> None:
        """跳转到最后一页。"""
        total_fonts = len(self.filtered_fonts)
        total_pages = max(1, (total_fonts + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.current_page = max(0, total_pages - 1)
        self._update_font_page()
            
    def _update_font_page(self) -> None:
        """更新当前页的字体列表。"""
        start_index = self.current_page * self.PAGE_SIZE
        end_index = start_index + self.PAGE_SIZE
        
        # 获取当前页的字体
        current_batch = self.filtered_fonts[start_index:end_index]
        
        # 创建控件
        new_tiles = [self._create_font_tile(font[0], font[1]) for font in current_batch]
        self.font_list_column.controls = new_tiles
        self.font_list_column.update()
        
        # 更新分页信息
        total_fonts = len(self.filtered_fonts)
        total_pages = max(1, (total_fonts + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._page_info_text.value = f"{self.current_page + 1} / {total_pages}"
        self._page_info_text.update()
        
        # 更新按钮状态
        is_first = self.current_page <= 0
        is_last = self.current_page >= total_pages - 1
        
        self.first_page_btn.disabled = is_first
        self.prev_page_btn.disabled = is_first
        self.next_page_btn.disabled = is_last
        self.last_page_btn.disabled = is_last
        
        self.first_page_btn.update()
        self.prev_page_btn.update()
        self.next_page_btn.update()
        self.last_page_btn.update()
    
    def _filter_font_list(self, search_text: str) -> None:
        """过滤字体列表。
        
        Args:
            search_text: 搜索文本
        """
        search_text = search_text.lower().strip()
        
        if not search_text:
            # 显示所有字体
            self.filtered_fonts = self.system_fonts
        else:
            # 根据搜索文本过滤
            self.filtered_fonts = [
                font for font in self.system_fonts
                if search_text in font[0].lower() or search_text in font[1].lower()
            ]
        
        # 重置到第一页
        self.current_page = 0
        self._update_font_page()
    
    def _apply_font_selection(self, font_key: str, font_display: str) -> None:
        """应用选中的字体。
        
        Args:
            font_key: 字体键名
            font_display: 字体显示名
        """
        # 保存字体设置
        if self.config_service.set_config_value("font_family", font_key):
            # 更新当前字体显示
            self.current_font_text.value = font_display
            self.current_font_text.update()
            
            from components.app_theme import resolve_effective_font_family
            eff_font = resolve_effective_font_family(font_key)
            # 更新预览文本字体
            self.font_preview_text.font_family = eff_font
            self.font_preview_text.update()
            
            # 尝试更新页面字体（部分生效）
            if self._page.theme:
                self._page.theme.font_family = eff_font
            if self._page.dark_theme:
                self._page.dark_theme.font_family = eff_font
            self._page.update()
            
            # 关闭对话框
            self._close_font_selector_dialog()
            
            self._show_snackbar("字体已更新，重启应用后完全生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("字体更新失败", ft.Colors.RED)
    
    def _close_font_selector_dialog(self) -> None:
        """关闭字体选择对话框。"""
        if hasattr(self, 'font_selector_dialog'):
            self._page.pop_dialog()
    
    async def _pick_font_file(self) -> None:
        """打开文件选择器选择字体文件。"""
        result = await pick_files(
            self._page,
            dialog_title="选择字体文件",
            allowed_extensions=["ttf", "otf", "ttc", "woff", "woff2"],
            allow_multiple=False,
        )
        if result and len(result) > 0:
            file_path = result[0].path
            self._load_custom_font_file(file_path)
    
    def _load_custom_font_file(self, file_path: str) -> None:
        """加载自定义字体文件。
        
        Args:
            file_path: 字体文件路径
        """
        try:
            from pathlib import Path
            import shutil
            
            font_file = Path(file_path)
            if not font_file.exists():
                self._show_snackbar("字体文件不存在", ft.Colors.RED)
                return
            
            # 获取字体文件名（不含扩展名）
            font_name = font_file.stem
            
            # 创建自定义字体目录
            # 将字体文件保存在数据目录下的 custom_fonts 子目录中
            data_dir = self.config_service.get_data_dir()
            custom_fonts_dir = data_dir / "custom_fonts"
            custom_fonts_dir.mkdir(parents=True, exist_ok=True)
            
            # 复制字体文件到自定义字体目录
            dest_font_file = custom_fonts_dir / font_file.name
            shutil.copy2(font_file, dest_font_file)
            
            # 保存字体文件路径到配置
            self.config_service.set_config_value("custom_font_file", str(dest_font_file))
            
            # 在Flet中注册字体
            try:
                # 为字体创建一个唯一名称
                custom_font_key = f"CustomFont_{font_name}"
                
                # 将字体添加到页面（重新赋值 dict 以触发 Flet 1.0 脏属性同步）
                fonts_map = dict(getattr(self._page, "fonts", None) or {})
                fonts_map[custom_font_key] = str(dest_font_file)
                self._page.fonts = fonts_map
                
                # 应用字体
                self._apply_font_selection(custom_font_key, f"{font_name} (自定义)")
                
                logger.info(f"成功加载字体文件: {file_path}")
                
            except Exception as e:
                logger.error(f"注册字体失败: {e}")
                self._show_snackbar(f"注册字体失败: {e}", ft.Colors.RED)
                
        except Exception as e:
            logger.error(f"加载字体文件失败: {e}")
            self._show_snackbar(f"加载字体文件失败: {e}", ft.Colors.RED)
    
    def _on_font_change(self, e: ft.ControlEvent) -> None:
        """字体更改事件处理。
        
        Args:
            e: 控件事件对象
        """
        selected_font = e.control.value
        
        # 保存字体设置
        if self.config_service.set_config_value("font_family", selected_font):
            # 更新预览文本字体
            self.font_preview_text.font_family = selected_font
            self.font_preview_text.update()
            
            # 尝试更新页面字体（部分生效）
            if self._page.theme:
                self._page.theme.font_family = selected_font
            if self._page.dark_theme:
                self._page.dark_theme.font_family = selected_font
            self._page.update()
            
            self._show_snackbar("字体已更新，重启应用后完全生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("字体更新失败", ft.Colors.RED)
    
    def _on_font_scale_change(self, e: ft.ControlEvent) -> None:
        """字体大小更改事件处理。
        
        Args:
            e: 控件事件对象
        """
        scale_percent = int(e.control.value)
        scale = scale_percent / 100.0
        
        # 更新文本显示
        self.font_scale_text.value = f"字体大小: {scale_percent}%"
        self.font_scale_text.update()
        
        # 保存字体大小设置
        if self.config_service.set_config_value("font_scale", scale):
            # 更新预览文本大小
            base_size = 16
            new_size = int(base_size * scale)
            self.font_preview_text.size = new_size
            self.font_preview_text.update()
            
            self._show_snackbar(f"字体大小已设置为 {scale_percent}%，重启应用后完全生效", ft.Colors.GREEN)
        else:
            self._show_snackbar("字体大小更新失败", ft.Colors.RED)
    
    async def _on_reset_window_position(self, e: ft.ControlEvent) -> None:
        """恢复默认尺寸并将窗口放回可用工作区中央。"""
        from utils.window_geometry import configure_window

        self.config_service.config.update(
            window_left=None, window_top=None, window_width=None, window_height=None,
            window_maximized=False,
        )
        self.config_service.save_config()
        if not self._page.web:
            if self._page.window.maximized or self._page.window.full_screen:
                await self._page.window.wait_until_ready_to_show()
                self._page.window.full_screen = False
                self._page.window.maximized = False
            placed = configure_window(self._page)
            self._page.update()
            if not placed:
                await self._page.window.center()

        self._show_snackbar("窗口位置和大小已重置为默认值", ft.Colors.GREEN)
    
    def _on_create_desktop_shortcut(self, e: ft.ControlEvent) -> None:
        """创建桌面快捷方式。
        
        Args:
            e: 控件事件对象
        """
        from utils.file_utils import create_desktop_shortcut
        
        # 调用工具函数创建快捷方式
        success, message = create_desktop_shortcut()
        
        # 显示结果
        color = ft.Colors.GREEN if success else (ft.Colors.BLUE if "已存在" in message else ft.Colors.ORANGE)
        self._show_snackbar(message, color)
    
    def _show_snackbar(self, message: str, color: str) -> None:
        """显示提示消息。
        
        Args:
            message: 消息内容
            color: 消息颜色
        """
        try:
            snackbar: ft.SnackBar = ft.SnackBar(
                content=ft.Text(message),
                bgcolor=color,
                duration=2000,
            )
            # 使用保存的页面引用作为回退（有时候 self._page 在后台线程中为 None）
            page = getattr(self, '_saved_page', None) or getattr(self, 'page', None)
            if not page:
                return
            # 显示 snackbar
            try:
                page.show_dialog(snackbar)
            except Exception:
                # 如果 overlay 不可用或在后台线程中引发错误，则尝试安全地设置一个简单替代：
                # 将消息打印到控制台（避免抛出未捕获异常）
                logger.error(f"Snackbar show failed: {message}")
        except Exception:
            # 最后兜底，避免线程未捕获异常终止程序
            try:
                logger.error(f"_show_snackbar error: {message}")
            except Exception:
                pass

