# -*- coding: utf-8 -*-
"""功能卡片组件模块。

提供可复用的功能卡片组件，具有现代化的设计效果。
"""

import weakref
from typing import Callable, List, Optional, Union

import flet as ft
from components.surface import SurfaceContainer
from utils.lifecycle import is_control_mounted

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


_LIVE_CARDS: "weakref.WeakSet[FeatureCard]" = weakref.WeakSet()


def iter_live_cards() -> List["FeatureCard"]:
    """返回当前存活在内存中的 FeatureCard 实例列表。"""
    return list(_LIVE_CARDS)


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
        self._last_run_sig: Optional[tuple] = None
        self._base_border = None

        # 构建卡片
        self._build_card()
        _LIVE_CARDS.add(self)
        self._sync_initial_running_state()
    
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
            expand=bool(self.is_pinned and not self.tool_id),
        )
        # 仅在没有右上角快捷置顶按钮（无 tool_id）时保留标题内静态图钉，避免收藏后出现两个图钉
        self.pin_icon: Optional[ft.Icon] = (
            ft.Icon(ft.Icons.PUSH_PIN, size=14, color=ft.Colors.PRIMARY)
            if (self.is_pinned and not self.tool_id) else None
        )
        self._header_control: ft.Control = (
            ft.Row(controls=[self.title_text, self.pin_icon], spacing=4)
            if (self.is_pinned and self.pin_icon is not None)
            else (
                ft.Container(content=self.title_text, padding=ft.Padding.only(right=18))
                if self.tool_id
                else self.title_text
            )
        )
        self._desc_text = ft.Text(
            self.card_description, size=12, color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._run_dot = ft.Container(width=6, height=6, border_radius=3, bgcolor=ft.Colors.GREEN)
        self._run_label = ft.Text("运行中", size=10, weight=ft.FontWeight.W_600, color=ft.Colors.GREEN)
        self._run_badge = ft.Container(
            content=ft.Row(
                controls=[self._run_dot, self._run_label],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.GREEN),
            margin=ft.Margin.only(right=24) if self.tool_id else None,
            visible=False,
        )
        self._chevron_icon = ft.Icon(
            ft.Icons.CHEVRON_RIGHT, size=16, color=ft.Colors.OUTLINE, visible=False,
        )
        self._hover_pin_btn: Optional[ft.Container] = None
        if self.tool_id:
            self._hover_pin_icon = ft.Icon(
                ft.Icons.PUSH_PIN if self.is_pinned else ft.Icons.PUSH_PIN_OUTLINED,
                size=14,
                color=ft.Colors.PRIMARY if self.is_pinned else ft.Colors.ON_SURFACE_VARIANT,
            )
            self._hover_pin_btn = ft.Container(
                content=self._hover_pin_icon,
                width=24,
                height=24,
                border_radius=12,
                alignment=ft.Alignment.CENTER,
                tooltip="取消置顶" if self.is_pinned else "置顶到首页",
                opacity=1.0 if self.is_pinned else 0.0,
                ignore_interactions=not self.is_pinned,
                animate_opacity=140,
                right=6,
                top=6,
                on_click=self._on_hover_pin_click,
            )
        self._details_col = ft.Column(controls=[
            self._header_control,
            self._desc_text,
        ], spacing=5, expand=True)
        row_controls: list[ft.Control] = [self._icon_box, self._details_col, self._run_badge, self._chevron_icon]
        self._row_content = ft.Row(
            controls=row_controls,
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.padding = 0
        self._padded_body = ft.Container(
            content=self._row_content,
            padding=16,
            expand=True,
        )
        inner_body: ft.Control = (
            ft.Stack(
                controls=[self._padded_body, self._hover_pin_btn],
                expand=True,
            )
            if self._hover_pin_btn is not None
            else self._padded_body
        )
        self.content = (
            ft.GestureDetector(content=inner_body, on_secondary_tap_up=self._on_right_click)
            if self.tool_id else inner_body
        )
        self.on_hover = self._on_card_hover if self.tool_id else None
        self.width = 280
        self.height = 96
        self.border_radius = 12
        self.bgcolor = ft.Colors.SURFACE_CONTAINER_LOW
        self._base_border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
        self.border = self._base_border
        self.ink = bool(self.click_handler)
        self.on_click = self.click_handler
        self.margin = self.card_margin
        self._display_mode = "grid"
        resolved_key = self.card_key or self.tool_id
        if resolved_key:
            self.key = resolved_key

    def _sync_initial_running_state(self) -> None:
        if not self.tool_id:
            return
        try:
            from services.active_tools_service import ActiveToolsManager
            mgr = ActiveToolsManager.instance()
            snap = mgr.last_snapshot()
            info = next((x for x in snap if x.tool_id == self.tool_id), None)
            self.set_running_state(info, is_pinned=mgr.is_pinned(self.tool_id), update=False)
        except Exception:
            pass

    def set_running_state(
        self,
        info: Optional[object],
        *,
        is_pinned: bool = False,
        update: bool = True,
    ) -> None:
        """更新卡片的后台运行状态角标与边框高亮（仅在状态变化时刷新）。"""
        if info is not None:
            status = getattr(info, "status", "running")
            label = getattr(info, "badge_text", None) or "运行中"
            if status == "running":
                accent = ft.Colors.GREEN
            elif status == "done":
                accent = ft.Colors.PRIMARY
            else:
                accent = ft.Colors.SECONDARY
            visible = True
        elif is_pinned:
            status = "pinned"
            label = "后台常驻"
            accent = ft.Colors.SECONDARY
            visible = True
        else:
            status = "idle"
            label = ""
            accent = None
            visible = False

        sig = (visible, status, label)
        if sig == self._last_run_sig:
            return
        self._last_run_sig = sig

        self._run_badge.visible = visible
        if visible and accent is not None:
            self._run_dot.bgcolor = accent
            self._run_label.value = label
            self._run_label.color = accent
            self._run_badge.bgcolor = ft.Colors.with_opacity(0.14, accent)
            self.border = ft.Border.all(
                1.2,
                ft.Colors.with_opacity(0.55 if status == "running" else 0.42, accent),
            )
        else:
            self.border = self._base_border or ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)

        if update and is_control_mounted(self):
            try:
                self.update()
            except Exception:
                pass

    def apply_display_mode(self, mode: str) -> None:
        """在卡片网格模式 ('grid') 与紧凑列表模式 ('list') 之间原地切换外观。"""
        is_list = (mode == "list")
        self._display_mode = "list" if is_list else "grid"
        if is_list:
            self.height = 48
            self.padding = 0
            self._padded_body.padding = ft.Padding.symmetric(horizontal=12, vertical=6)
            if self._hover_pin_btn is not None:
                self._hover_pin_btn.right = 28
                self._hover_pin_btn.top = 12
            self._run_badge.margin = ft.Margin.only(right=28) if self._hover_pin_btn is not None else None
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
            self._padded_body.padding = ft.Padding.only(left=12, right=12 if self._hover_pin_btn is None else 36, top=6, bottom=6)
        else:
            self.height = 96
            self.padding = 0
            self._padded_body.padding = 16
            if self._hover_pin_btn is not None:
                self._hover_pin_btn.right = 6
                self._hover_pin_btn.top = 6
            self._run_badge.margin = ft.Margin.only(right=24) if self._hover_pin_btn is not None else None
            self.border_radius = 12
            self._icon_box.width = 42
            self._icon_box.height = 42
            self._icon_box.border_radius = 11
            self._icon_inner.size = 22
            self.title_text.size = 15
            self.title_text.expand = bool(self.is_pinned and self._hover_pin_btn is None)
            self._desc_text.size = 12
            self._desc_text.max_lines = 2
            self._desc_text.expand = False
            self._header_control = (
                ft.Row(controls=[self.title_text, self.pin_icon], spacing=4)
                if self.is_pinned and self.pin_icon is not None
                else (
                    ft.Container(content=self.title_text, padding=ft.Padding.only(right=18))
                    if self._hover_pin_btn is not None
                    else self.title_text
                )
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
        
        def close_menu(ev=None):
            active_menu = getattr(self, "_active_context_menu", None)
            if active_menu is not None and self.page and active_menu in self.page.overlay:
                self.page.overlay.remove(active_menu)
                self._active_context_menu = None
                try:
                    self.page.update()
                except Exception:
                    pass
            elif menu_container in (self.page.overlay if self.page else []):
                self.page.overlay.remove(menu_container)
                self._active_context_menu = None
                try:
                    self.page.update()
                except Exception:
                    pass

        # 若此前已有未关闭的右键菜单，先移除避免 overlay 泄漏
        prev_menu = getattr(self, "_active_context_menu", None)
        if prev_menu is not None and prev_menu in self.page.overlay:
            self.page.overlay.remove(prev_menu)
            self._active_context_menu = None
        global_prev = getattr(self.page, "_feature_card_context_menu", None)
        if global_prev is not None and global_prev in self.page.overlay:
            self.page.overlay.remove(global_prev)
            self.page._feature_card_context_menu = None
        
        def on_menu_click(ev):
            close_menu(ev)
            self._toggle_pin(ev)

        from services.active_tools_service import ActiveToolsManager
        keepalive_mgr = ActiveToolsManager.instance()
        is_keepalive_pinned = bool(self.tool_id and keepalive_mgr.is_pinned(self.tool_id))
        keepalive_text = "取消后台常驻" if is_keepalive_pinned else "退出后保持后台运行"
        keepalive_icon = ft.Icons.LOCK_OPEN_ROUNDED if is_keepalive_pinned else ft.Icons.LAYERS_ROUNDED

        def on_keepalive_click(ev):
            close_menu(ev)
            if self.tool_id:
                keepalive_mgr.set_pinned(self.tool_id, not is_keepalive_pinned)

        # 创建菜单项（推荐置顶 + 后台常驻开关）
        menu_item = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(menu_icon, size=17, color=ft.Colors.AMBER if not self.is_pinned else ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(menu_text, size=13),
                ],
                spacing=10,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            on_click=on_menu_click,
            on_hover=lambda ev: self._menu_item_hover(ev, menu_item),
            border_radius=8,
        )

        keepalive_item = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(
                        keepalive_icon,
                        size=17,
                        color=ft.Colors.PRIMARY if not is_keepalive_pinned else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(keepalive_text, size=13),
                ],
                spacing=10,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            on_click=on_keepalive_click,
            on_hover=lambda ev: self._menu_item_hover(ev, keepalive_item),
            border_radius=8,
        )

        # 菜单容器（定位在鼠标位置附近）
        menu_card = ft.Container(
            content=ft.Column(controls=[menu_item, keepalive_item], spacing=2, tight=True),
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
        
        self._active_context_menu = menu_container
        self.page._feature_card_context_menu = menu_container
        self.page.overlay.append(menu_container)
        self.page.update()
    
    def _menu_item_hover(self, e: ft.HoverEvent, item: ft.Container) -> None:
        """菜单项悬停效果。"""
        if e.data == "true":
            item.bgcolor = ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)
        else:
            item.bgcolor = None
        if is_control_mounted(item):
            try:
                item.update()
            except Exception:
                pass
        elif is_control_mounted(self):
            try:
                self.page.update()
            except Exception:
                pass
    
    def _on_card_hover(self, e: ft.HoverEvent) -> None:
        """悬停卡片时显示快捷置顶按钮（避免用户必须发现右键菜单）。"""
        if self._hover_pin_btn is None:
            return
        is_hovered = str(e.data).lower() == "true"
        active = is_hovered or self.is_pinned
        target_opacity = 1.0 if active else 0.0
        target_ignore = not active
        if self._hover_pin_btn.opacity != target_opacity or self._hover_pin_btn.ignore_interactions != target_ignore:
            self._hover_pin_btn.opacity = target_opacity
            self._hover_pin_btn.ignore_interactions = target_ignore
            if is_control_mounted(self):
                try:
                    self._hover_pin_btn.update()
                except Exception:
                    pass

    def _on_hover_pin_click(self, e) -> None:
        self._toggle_pin(e)

    def _toggle_pin(self, e) -> None:
        """切换置顶状态。"""
        if not self.tool_id:
            return
        
        self.is_pinned = not self.is_pinned
        if self._hover_pin_btn is None:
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
        else:
            self._hover_pin_icon.icon = ft.Icons.PUSH_PIN if self.is_pinned else ft.Icons.PUSH_PIN_OUTLINED
            self._hover_pin_icon.color = ft.Colors.PRIMARY if self.is_pinned else ft.Colors.ON_SURFACE_VARIANT
            self._hover_pin_btn.tooltip = "取消置顶" if self.is_pinned else "置顶到首页"
            self._hover_pin_btn.opacity = 1.0 if self.is_pinned else 0.0
            self._hover_pin_btn.ignore_interactions = not self.is_pinned
        
        # 调用回调通知父组件
        if self.on_pin_change:
            self.on_pin_change(self.tool_id, self.is_pinned)
        
        if is_control_mounted(self):
            try:
                self.update()
            except Exception:
                try:
                    self.page.update()
                except Exception:
                    pass

