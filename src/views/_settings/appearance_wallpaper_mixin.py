# -*- coding: utf-8 -*-
"""设置视图：深浅主题模式、组件毛玻璃透明度、必应/本地壁纸轮换与 RGB 主题色选择器。"""

from __future__ import annotations

from typing import Optional, List, Dict
import webbrowser
from utils import logger
import flet as ft
from components.app_theme import apply_page_themes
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
from constants.app_config import DEFAULT_COMPONENT_OPACITIES
from ._compat import pick_files


class SettingsAppearanceWallpaperMixin:
    """设置视图：深浅主题模式、组件毛玻璃透明度、必应/本地壁纸轮换与 RGB 主题色选择器。"""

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
        apply_page_themes(self._saved_page, self.config_service)
        self._saved_page.update()

    def _save_appearance_changes(self, event=None) -> None:
        self.config_service.save_config()
        apply_page_themes(self._saved_page, self.config_service)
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
            from utils.file_utils import is_safe_http_url
            wallpaper = self.bing_wallpapers[self.current_wallpaper_index]
            url = wallpaper["url"]
            
            if not is_safe_http_url(url):
                self._show_snackbar("壁纸下载链接协议不安全", ft.Colors.RED)
                return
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
                from utils.lifecycle import close_dialog as _safe_close_dialog
                _safe_close_dialog(page, getattr(self, 'color_picker_dialog', None))
        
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
            if page:
                apply_page_themes(page, self.config_service, accent=color_value.upper())
            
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
            if page:
                apply_page_themes(page, self.config_service, accent=clicked_color)
            
            self._refresh_theme_color_cards(clicked_color)

            # 更新整个页面（无需逐个卡片 update，page.update 会统一刷新）
            page = getattr(self, '_saved_page', self._page)
            if page:
                page.update()
            self._show_snackbar("主题色已更新", ft.Colors.GREEN)
        else:
            self._show_snackbar("主题色更新失败", ft.Colors.RED)
