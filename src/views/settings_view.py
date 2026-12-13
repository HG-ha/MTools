# -*- coding: utf-8 -*-
"""设置视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, List, Dict
import threading
import sys
from utils import logger
import flet as ft
from constants import (
    APP_VERSION,
    BUILD_CUDA_VARIANT,
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PRIMARY_COLOR,
)
from components.workspace_ui import WorkspaceActionPill, segmented_tabs
from services import ConfigService, UpdateService, UpdateInfo, UpdateStatus
from views._settings.appearance_wallpaper_mixin import SettingsAppearanceWallpaperMixin
from views._settings.hotkey_permissions_mixin import SettingsHotkeyPermissionsMixin
from views._settings.storage_mixin import SettingsStorageMixin
from views._settings.system_gpu_mcp_mixin import SettingsSystemGpuMcpMixin
from utils.file_utils import get_system_fonts, pick_files, get_directory_path, save_file
from views._settings.font_update_about_mixin import SettingsFontUpdateAboutMixin, get_full_version_string


class SettingsView(
    SettingsAppearanceWallpaperMixin,
    SettingsHotkeyPermissionsMixin,
    SettingsStorageMixin,
    SettingsSystemGpuMcpMixin,
    SettingsFontUpdateAboutMixin,
    ft.Container,
):
    """设置视图类，提供应用各项全局配置与管理面板。"""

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
        tab_icons = {
            "通用": ft.Icons.TUNE_ROUNDED,
            "系统权限": ft.Icons.VERIFIED_USER_OUTLINED,
            "外观": ft.Icons.PALETTE_OUTLINED,
            "壁纸": ft.Icons.WALLPAPER_ROUNDED,
            "存储与性能": ft.Icons.SPEED_ROUNDED,
            "MCP 服务": ft.Icons.HUB_OUTLINED,
        }
        groups = {}
        group_names = list(group_builders.keys())
        for index, (name, builders) in enumerate(group_builders.items()):
            first = len(self._deferred_section_plan)
            groups[name] = [storage_and_performance()] if name == "存储与性能" else [section(b) for b in builders]
            for placeholder, _ in self._deferred_section_plan[first:]:
                placeholder.data = index
        self._active_settings_tab = 0
        self._settings_group_names = group_names
        self._settings_pages = [
            ft.Column(
                controls,
                key=f"settings-{name}",
                scroll=ft.ScrollMode.AUTO,
                spacing=8,
                expand=True,
                visible=(idx == 0),
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
            for idx, (name, controls) in enumerate(groups.items())
        ]

        tab_items = [(str(idx), name, tab_icons.get(name)) for idx, name in enumerate(group_names)]
        self.settings_tabs, self._set_settings_tab = segmented_tabs(
            tab_items,
            "0",
            self._on_settings_key_select,
        )
        self.ext_mgr_btn = WorkspaceActionPill(
            "扩展管理",
            ft.Icons.EXTENSION_OUTLINED,
            self._open_extension_manager,
            tooltip="扩展管理（FFmpeg / llama.cpp / sd.cpp 等运行组件）",
        )
        self.model_mgr_btn = WorkspaceActionPill(
            "模型管理",
            ft.Icons.INVENTORY_2_OUTLINED,
            self._open_model_manager,
            tooltip="模型管理（ONNX 与本地 AI 模型文件）",
        )

        header_bar = ft.Container(
            on_size_change=self._on_settings_header_resize,
            content=ft.Row(
                [
                    ft.Text("设置", size=18, weight=ft.FontWeight.W_600, no_wrap=True),
                    self.settings_tabs,
                    ft.Container(expand=True),
                    self.ext_mgr_btn,
                    self.model_mgr_btn,
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        # 按当前窗口初始宽度预计算紧凑状态，避免首帧闪烁或裁切
        init_page_w = (
            getattr(self._page, "width", None)
            or getattr(getattr(self._page, "window", None), "width", None)
            or 1040
        )
        self._apply_settings_header_width(max(360.0, float(init_page_w) - 110.0), do_update=False)

        self.content = ft.Column(
            [
                header_bar,
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                *self._settings_pages,
            ],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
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

    def _apply_settings_header_width(self, header_w: float, *, do_update: bool = True) -> None:
        compact_btns = header_w < 830.0
        c1 = self.ext_mgr_btn.set_compact(compact_btns, do_update=do_update)
        c2 = self.model_mgr_btn.set_compact(compact_btns, do_update=do_update)
        right_btns_px = 76.0 if compact_btns else 196.0
        title_px = 52.0
        tabs_avail = max(140.0, header_w - title_px - right_btns_px - 24.0)
        c3 = self.settings_tabs.set_available_width(tabs_avail, do_update=do_update)
        if do_update and (c1 or c2 or c3):
            self._safe_page_update()

    def _on_settings_header_resize(self, e) -> None:
        w = float(getattr(e, "width", 0) or 0)
        if w > 120:
            self._apply_settings_header_width(w, do_update=True)

    def _on_settings_key_select(self, key: str) -> None:
        try:
            idx = int(key)
        except (TypeError, ValueError):
            idx = 0
        self._switch_settings_tab(idx)

    def select_group_by_name(self, name: str) -> bool:
        """按分组名称切换设置页顶部分段标签（例如 'MCP 服务'、'存储与性能'）。"""
        names = getattr(self, "_settings_group_names", None) or []
        if name in names:
            self._switch_settings_tab(names.index(name))
            return True
        return False

    def _switch_settings_tab(self, index: int) -> None:
        if not hasattr(self, "_settings_pages"):
            self._active_settings_tab = index
            self._schedule_deferred_sections_build()
            return
        idx = max(0, min(len(self._settings_pages) - 1, int(index)))
        self._active_settings_tab = idx
        if hasattr(self, "_set_settings_tab"):
            self._set_settings_tab(str(idx))
        for i, page_col in enumerate(self._settings_pages):
            page_col.visible = (i == idx)
        self._schedule_deferred_sections_build()
        self._safe_page_update()

    def _on_settings_tab_change(self, event) -> None:
        idx = getattr(getattr(event, "control", None), "selected_index", 0)
        self._switch_settings_tab(int(idx or 0))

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
