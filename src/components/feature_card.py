# -*- coding: utf-8 -*-
"""功能卡片组件模块。

提供可复用的功能卡片组件，具有现代化的设计效果。
"""

from typing import Callable, Optional, Union

import flet as ft
from components.surface import SurfaceContainer

from constants import (
    BORDER_RADIUS_LARGE,
    CARD_ELEVATION,
    CARD_HOVER_ELEVATION,
    GRADIENT_END,
    GRADIENT_START,
    ICON_SIZE_LARGE,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PRIMARY_COLOR,
)


class FeatureCard(SurfaceContainer):
    """功能卡片组件类。
    
    提供美观的功能卡片，包含：
    - 图标和标题
    - 描述文本
    - 悬停效果
    - 点击事件支持
    - 右键菜单支持（置顶/取消置顶）
    """

    def __init__(
        self,
        icon: str,
        title: str,
        description: str,
        on_click: Optional[Callable] = None,
        gradient_colors: Optional[tuple[str, str]] = None,
        margin: Optional[Union[int, float, ft.Margin]] = None,
        tool_id: Optional[str] = None,
        is_pinned: bool = False,
        on_pin_change: Optional[Callable[[str, bool], None]] = None,
        card_key: Optional[str] = None,
    ) -> None:
        """初始化功能卡片。
        
        Args:
            icon: 图标名称
            title: 卡片标题
            description: 卡片描述
            on_click: 点击事件回调函数
            gradient_colors: 渐变色元组(起始色, 结束色)，为None则不使用渐变
            margin: 外边距，可以是整数或 ft.Margin 对象，默认四边外边距为8
            tool_id: 工具ID（用于置顶功能）
            is_pinned: 是否已置顶
            on_pin_change: 置顶状态变化回调 (tool_id, is_pinned) -> None
            card_key: 测试用稳定标识；缺省时使用 tool_id
        """
        super().__init__(surface_role="card")
        self.icon_name: str = icon
        self.card_title: str = title
        self.card_description: str = description
        self.click_handler: Optional[Callable] = on_click
        self.gradient_colors: Optional[tuple[str, str]] = gradient_colors
        self.card_margin: Union[int, float, ft.Margin] = margin if margin is not None else 0
        self.tool_id: Optional[str] = tool_id
        self.card_key: Optional[str] = card_key
        self.is_pinned: bool = is_pinned
        self.on_pin_change: Optional[Callable[[str, bool], None]] = on_pin_change
        
        # 构建卡片
        self._build_card()
    
    def _build_card(self) -> None:
        """构建紧凑的工具入口，保留拖放与置顶行为（支持网格卡片与紧凑列表双模式切换）。"""
        icon_color = ft.Colors.PRIMARY
        self._icon_inner = ft.Icon(self.icon_name, size=22, color=icon_color)
        self._icon_box = ft.Container(
            content=self._icon_inner,
            width=42, height=42, border_radius=11,
            bgcolor=ft.Colors.with_opacity(0.13, icon_color),
            alignment=ft.Alignment.CENTER,
        )
        self.title_text = ft.Text(
            self.card_title, size=15, weight=ft.FontWeight.W_600,
            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
            expand=self.is_pinned,
        )
        self.pin_icon: Optional[ft.Icon] = (
            ft.Icon(ft.Icons.PUSH_PIN, size=14, color=ft.Colors.PRIMARY)
            if self.is_pinned else None
        )
        self._header_control: ft.Control = (
            ft.Row(controls=[self.title_text, self.pin_icon], spacing=4)
            if self.is_pinned else self.title_text
        )
        self._desc_text = ft.Text(
            self.card_description, size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._chevron_icon = ft.Icon(
            ft.Icons.CHEVRON_RIGHT, size=16, color=ft.Colors.OUTLINE, visible=False,
        )
        self._details_col = ft.Column(controls=[
            self._header_control,
            self._desc_text,
        ], spacing=5, expand=True)
        self._row_content = ft.Row(
            controls=[self._icon_box, self._details_col, self._chevron_icon],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.padding = 16
        self.content = (
            ft.GestureDetector(content=self._row_content, on_secondary_tap_up=self._on_right_click)
            if self.tool_id else self._row_content
        )
        self.width = 280
        self.height = 96
        self.border_radius = 12
        self.bgcolor = ft.Colors.SURFACE_CONTAINER_LOW
        self.border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
        self.ink = bool(self.click_handler)
        self.on_click = self.click_handler
        self.margin = self.card_margin
        self._display_mode = "grid"
        resolved_key = self.card_key or self.tool_id
        if resolved_key:
            self.key = resolved_key

    def apply_display_mode(self, mode: str) -> None:
        """在卡片网格模式 ('grid') 与紧凑列表模式 ('list') 之间原地切换外观。"""
        is_list = (mode == "list")
        self._display_mode = "list" if is_list else "grid"
        if is_list:
            self.height = 48
            self.padding = ft.Padding.symmetric(horizontal=12, vertical=6)
            self.border_radius = 9
            self._icon_box.width = 30
            self._icon_box.height = 30
            self._icon_box.border_radius = 8
            self._icon_inner.size = 17
            self.title_text.size = 13
            self.title_text.expand = False
            self._desc_text.size = 12
            self._desc_text.max_lines = 1
            self._desc_text.expand = True
            inline_controls: list[ft.Control] = [self.title_text]
            if self.pin_icon is not None:
                inline_controls.append(self.pin_icon)
            inline_controls.append(ft.Text("·", size=12, color=ft.Colors.OUTLINE))
            inline_controls.append(self._desc_text)
            self._details_col.controls = [
                ft.Row(
                    controls=inline_controls,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
            self._details_col.alignment = ft.MainAxisAlignment.CENTER
            self._row_content.spacing = 10
            self._row_content.vertical_alignment = ft.CrossAxisAlignment.CENTER
            self._chevron_icon.visible = True
        else:
            self.height = 96
            self.padding = 16
            self.border_radius = 12
            self._icon_box.width = 42
            self._icon_box.height = 42
            self._icon_box.border_radius = 11
            self._icon_inner.size = 22
            self.title_text.size = 15
            self.title_text.expand = self.is_pinned
            self._desc_text.size = 12
            self._desc_text.max_lines = 2
            self._desc_text.expand = False
            self._header_control = (
                ft.Row(controls=[self.title_text, self.pin_icon], spacing=4)
                if self.is_pinned and self.pin_icon is not None else self.title_text
            )
            self._details_col.controls = [self._header_control, self._desc_text]
            self._details_col.alignment = ft.MainAxisAlignment.START
            self._row_content.spacing = 12
            self._row_content.vertical_alignment = ft.CrossAxisAlignment.START
            self._chevron_icon.visible = False

    def _on_right_click(self, e: ft.TapEvent) -> None:
        """右键点击事件处理（显示上下文菜单）。
        
        Args:
            e: 点击事件对象
        """
        if not self.page or not self.tool_id:
            return
        
        # 显示上下文菜单
        self._show_context_menu(e)
    
    def _show_context_menu(self, e: ft.TapEvent) -> None:
        """显示上下文菜单。
        
        Args:
            e: 点击事件对象
        """
        if not self.page:
            return
        
        # 菜单项文本和图标
        if self.is_pinned:
            menu_text = "取消置顶"
            menu_icon = ft.Icons.PUSH_PIN_OUTLINED
        else:
            menu_text = "置顶到推荐"
            menu_icon = ft.Icons.PUSH_PIN
        
        # 获取点击位置
        local_x = e.local_position.x if hasattr(e, 'local_position') else 0
        local_y = e.local_position.y if hasattr(e, 'local_position') else 0
        
        def close_menu(ev):
            if menu_container in self.page.overlay:
                self.page.overlay.remove(menu_container)
                self.page.update()
        
        def on_menu_click(ev):
            close_menu(ev)
            self._toggle_pin(ev)
        
        # 创建菜单项
        menu_item = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(menu_icon, size=18, color=ft.Colors.AMBER if not self.is_pinned else ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(menu_text, size=14),
                ],
                spacing=10,
            ),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            on_click=on_menu_click,
            on_hover=lambda e: self._menu_item_hover(e, menu_item),
            border_radius=8,
        )
        
        # 菜单容器（定位在鼠标位置附近）
        menu_card = ft.Container(
            content=menu_item,
            bgcolor=ft.Colors.SURFACE,  # 跟随主题
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=8,
            padding=4,
            shadow=ft.BoxShadow(
                spread_radius=0,
                blur_radius=8,
                color=ft.Colors.with_opacity(0.2, ft.Colors.BLACK),
                offset=ft.Offset(0, 4),
            ),
        )
        
        # 透明遮罩层，点击关闭菜单
        menu_container = ft.Stack(
            controls=[
                ft.GestureDetector(
                    content=ft.Container(
                        expand=True,
                        bgcolor=ft.Colors.TRANSPARENT,
                    ),
                    on_tap=close_menu,
                    on_secondary_tap=close_menu,
                ),
                ft.Container(
                    content=menu_card,
                    left=e.global_position.x if hasattr(e, 'global_position') else 200,
                    top=e.global_position.y if hasattr(e, 'global_position') else 200,
                ),
            ],
            expand=True,
        )
        
        self.page.overlay.append(menu_container)
        self.page.update()
    
    def _menu_item_hover(self, e: ft.HoverEvent, item: ft.Container) -> None:
        """菜单项悬停效果。"""
        if e.data == "true":
            item.bgcolor = ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)
        else:
            item.bgcolor = None
        if self.page:
            self.page.update()
    
    def _toggle_pin(self, e) -> None:
        """切换置顶状态。"""
        if not self.tool_id:
            return
        
        self.is_pinned = not self.is_pinned
        self.title_text.expand = self.is_pinned
        if self.is_pinned:
            if self.pin_icon is None:
                self.pin_icon = ft.Icon(ft.Icons.PUSH_PIN, size=14, color=ft.Colors.PRIMARY)
            else:
                self.pin_icon.visible = True
            self._details_col.controls[0] = ft.Row(
                controls=[self.title_text, self.pin_icon], spacing=4
            )
        else:
            if self.pin_icon is not None:
                self.pin_icon.visible = False
            self._details_col.controls[0] = self.title_text
        
        # 调用回调通知父组件
        if self.on_pin_change:
            self.on_pin_change(self.tool_id, self.is_pinned)
        
        if self.page:
            try:
                self.update()
            except Exception:
                self.page.update()

