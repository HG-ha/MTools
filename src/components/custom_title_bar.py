# -*- coding: utf-8 -*-
"""自定义标题栏组件模块。

提供自定义标题栏，包含窗口控制、主题切换等功能。
"""

import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

import flet as ft
import flet.canvas as cv
from components.workspace_ui import workspace_text_field
from PIL import Image, ImageDraw
from pystray import Icon, Menu, MenuItem

from constants import (
    APP_TITLE,
    BORDER_RADIUS_SMALL,
    GRADIENT_END,
    GRADIENT_START,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services import ConfigService
from services.weather_service import WeatherService
from utils.lifecycle import is_control_mounted
from utils.window_geometry import save_window_state


def _get_icon_path() -> str:
    """获取应用图标的 Flet assets 相对路径（用于 ft.Image）。
    
    Returns:
        相对于 assets_dir 的路径
    """
    return "icon.png"


def _get_icon_abs_path() -> str:
    """获取应用图标的绝对文件路径（用于 pystray 等需要文件路径的场景）。
    
    Returns:
        图标文件的绝对路径
    """
    # 尝试从源代码目录查找
    path = Path(__file__).parent.parent / "assets" / "icon.png"
    if path.exists():
        return str(path)
    
    # 打包环境：从 exe 所在目录查找
    app_dir = Path(sys.argv[0]).parent
    for p in [app_dir / "src" / "assets" / "icon.png", app_dir / "assets" / "icon.png"]:
        if p.exists():
            return str(p)
    
    return "icon.png"


class CustomTitleBar(ft.Container):
    """自定义标题栏类。
    
    提供现代化的自定义标题栏，包含：
    - 应用图标和标题
    - 窗口拖动区域
    - 主题切换按钮
    - 窗口控制按钮（最小化、最大化、关闭）
    """

    def __init__(self, page: ft.Page, config_service: Optional[ConfigService] = None) -> None:
        """初始化自定义标题栏。
        
        Args:
            page: Flet页面对象
            config_service: 配置服务实例（用于保存窗口状态）
        """
        super().__init__()
        self._page: ft.Page = page
        self.config_service: Optional[ConfigService] = config_service
        
        # 初始化天气服务
        self.weather_service: WeatherService = WeatherService()
        self.weather_data: Optional[dict] = None
        
        # 托盘图标相关
        self._tray_controller = None
        self.tray_icon: Optional[Icon] = None
        self.minimize_to_tray: bool = False  # 是否启用最小化到托盘
        
        # 获取天气显示和托盘配置
        if self.config_service:
            self.show_weather: bool = self.config_service.get_config_value("show_weather", True)
            self.minimize_to_tray = self.config_service.get_config_value("minimize_to_tray", False)
        else:
            self.show_weather = True
        
        # 构建标题栏
        self._build_title_bar()
        
        # 初始化系统托盘（开启收起到托盘或启用 MCP 服务时挂载托盘图标）
        mcp_on = bool(self.config_service and self.config_service.get_config_value("mcp_enabled", False))
        if self.minimize_to_tray or mcp_on:
            self._setup_tray_icon()
        
        # 异步加载天气数据（如果启用）
        if self.show_weather:
            self._page.run_task(self._load_weather_data)
    
    def _get_page(self) -> Optional[ft.Page]:
        """获取页面引用（带容错）。
        
        Returns:
            页面对象，如果不存在则返回 None
        """
        return self._page
    
    # ── macOS 交通灯按钮辅助 ──────────────────────────────────────
    # 原生 macOS 交通灯参数
    _MAC_DOT_SIZE = 12  # 圆点直径
    _MAC_DOT_SPACING = 8  # 圆点间距（中心距 ≈ 20px）
    # 符号颜色：原生使用半透明深色，悬停时可见
    _MAC_SYM_COLOR = ft.Colors.with_opacity(0.5, "#4C0F10")  # 偏暖的深色，更接近原生

    # 原生颜色配置：(正常背景, 深色边框, 悬停加深背景)
    _MAC_COLORS = {
        "close":    ("#FF5F57", "#E0443E", "#FF3B30"),
        "minimize": ("#FFBD2E", "#DEA123", "#FF9500"),
        "maximize": ("#28C840", "#1AAB29", "#00C853"),
    }
    # 失焦状态颜色
    _MAC_INACTIVE_BG = "#DCDCDC"
    _MAC_INACTIVE_BORDER = "#C8C8C8"

    @staticmethod
    def _mac_close_shapes() -> list:
        """关闭按钮符号：× 两条交叉线（居中于 12×12 画布）。"""
        s = CustomTitleBar._MAC_DOT_SIZE
        p = ft.Paint(
            color=CustomTitleBar._MAC_SYM_COLOR, stroke_width=1.2,
            style=ft.PaintingStyle.STROKE,
            stroke_cap=ft.StrokeCap.ROUND, anti_alias=True,
        )
        # 在 12×12 中绘制，留 3.5px 边距
        inset = 3.5
        return [
            cv.Line(inset, inset, s - inset, s - inset, paint=p),
            cv.Line(s - inset, inset, inset, s - inset, paint=p),
        ]

    @staticmethod
    def _mac_minimize_shapes() -> list:
        """最小化按钮符号：— 一条水平线（居中于 12×12 画布）。"""
        s = CustomTitleBar._MAC_DOT_SIZE
        p = ft.Paint(
            color=CustomTitleBar._MAC_SYM_COLOR, stroke_width=1.4,
            style=ft.PaintingStyle.STROKE,
            stroke_cap=ft.StrokeCap.ROUND, anti_alias=True,
        )
        mid_y = s / 2
        inset = 3.0
        return [cv.Line(inset, mid_y, s - inset, mid_y, paint=p)]

    @staticmethod
    def _mac_maximize_shapes() -> list:
        """最大化/全屏按钮符号：两个对角三角形（居中于 12×12 画布）。"""
        s = CustomTitleBar._MAC_DOT_SIZE
        p = ft.Paint(
            color=CustomTitleBar._MAC_SYM_COLOR,
            style=ft.PaintingStyle.FILL, anti_alias=True,
        )
        # 略微收缩以在圆内居中
        inset = 3.0
        far = s - inset
        return [
            # 左上角三角
            cv.Path(elements=[
                cv.Path.MoveTo(inset, inset),
                cv.Path.LineTo(inset, far - 1),
                cv.Path.LineTo(far - 1, inset),
                cv.Path.Close(),
            ], paint=p),
            # 右下角三角
            cv.Path(elements=[
                cv.Path.MoveTo(far, far),
                cv.Path.LineTo(far, inset + 1),
                cv.Path.LineTo(inset + 1, far),
                cv.Path.Close(),
            ], paint=p),
        ]

    def _build_mac_traffic_lights(self) -> ft.GestureDetector:
        """构建 macOS 交通灯按钮组。

        模拟原生行为：
        - 正常状态：彩色圆点 + 微妙深色边框
        - 窗口失焦：统一灰色空心圆
        - 悬停整组：显示所有符号
        - 悬停单个：该按钮颜色加深
        - 无 Material 水波纹和 tooltip
        """
        _SIZE = self._MAC_DOT_SIZE

        # (颜色 key, 符号构建方法, 点击回调)
        _BTNS = [
            ("close", self._mac_close_shapes, self._close_window),
            ("minimize", self._mac_minimize_shapes, self._minimize_window),
            ("maximize", self._mac_maximize_shapes, self._toggle_fullscreen),
        ]

        canvases: list[cv.Canvas] = []
        dot_containers: list[ft.Container] = []
        click_targets: list[ft.Container] = []

        for color_key, shape_fn, handler in _BTNS:
            bg, border_color, _hover_bg = self._MAC_COLORS[color_key]

            symbol_canvas = cv.Canvas(
                shapes=shape_fn(),
                width=_SIZE, height=_SIZE,
                visible=False,
            )
            canvases.append(symbol_canvas)

            # 圆点容器：带边框实现原生立体感
            dot = ft.Container(
                content=symbol_canvas,
                width=_SIZE, height=_SIZE,
                bgcolor=bg,
                border_radius=_SIZE / 2,
                border=ft.Border.all(0.5, border_color),
                clip_behavior=ft.ClipBehavior.HARD_EDGE,
            )
            dot_containers.append(dot)

            # 点击区域：略大于圆点便于点击，无水波纹、无 tooltip
            click_target = ft.Container(
                content=dot,
                width=_SIZE + 4,
                height=_SIZE + 4,
                alignment=ft.Alignment.CENTER,
                bgcolor=ft.Colors.TRANSPARENT,
                border_radius=(_SIZE + 4) / 2,
                on_click=handler,
                ink=False,
            )
            click_targets.append(click_target)

        self.fullscreen_button = click_targets[2]
        self._mac_canvases = canvases
        self._mac_dot_containers = dot_containers
        self._mac_is_hovered = False
        self._mac_is_focused = True  # 假设初始为聚焦状态

        def _apply_focus_state():
            """根据聚焦/失焦状态更新圆点外观。"""
            for i, (color_key, _, _) in enumerate(_BTNS):
                dot = dot_containers[i]
                if self._mac_is_focused:
                    bg, border_color, _ = self._MAC_COLORS[color_key]
                    dot.bgcolor = bg
                    dot.border = ft.Border.all(0.5, border_color)
                else:
                    # 失焦：灰色空心圆
                    dot.bgcolor = self._MAC_INACTIVE_BG
                    dot.border = ft.Border.all(0.5, self._MAC_INACTIVE_BORDER)

        def _on_enter(e):
            """鼠标进入整组区域：显示所有符号。"""
            self._mac_is_hovered = True
            for c in canvases:
                c.visible = True
            try:
                self._page.update()
            except Exception:
                pass

        def _on_exit(e):
            """鼠标离开整组区域：隐藏所有符号，恢复正常颜色。"""
            self._mac_is_hovered = False
            for c in canvases:
                c.visible = False
            # 恢复所有按钮为正常颜色
            for i, (color_key, _, _) in enumerate(_BTNS):
                if self._mac_is_focused:
                    bg, border_color, _ = self._MAC_COLORS[color_key]
                    dot_containers[i].bgcolor = bg
                    dot_containers[i].border = ft.Border.all(0.5, border_color)
            try:
                self._page.update()
            except Exception:
                pass

        def _make_dot_enter(idx: int, color_key: str):
            """创建单个按钮的鼠标进入处理器：加深该按钮颜色。"""
            def _handler(e):
                if self._mac_is_focused:
                    _, _, hover_bg = self._MAC_COLORS[color_key]
                    dot_containers[idx].bgcolor = hover_bg
                    dot_containers[idx].border = ft.Border.all(0.5, hover_bg)
                    try:
                        self._page.update()
                    except Exception:
                        pass
            return _handler

        def _make_dot_exit(idx: int, color_key: str):
            """创建单个按钮的鼠标离开处理器：恢复正常颜色。"""
            def _handler(e):
                if self._mac_is_focused:
                    bg, border_color, _ = self._MAC_COLORS[color_key]
                    dot_containers[idx].bgcolor = bg
                    dot_containers[idx].border = ft.Border.all(0.5, border_color)
                    try:
                        self._page.update()
                    except Exception:
                        pass
            return _handler

        # 为每个点击目标添加悬停检测
        hover_detectors: list[ft.GestureDetector] = []
        for i, (color_key, _, _) in enumerate(_BTNS):
            detector = ft.GestureDetector(
                content=click_targets[i],
                on_enter=_make_dot_enter(i, color_key),
                on_exit=_make_dot_exit(i, color_key),
            )
            hover_detectors.append(detector)

        # 保存 _apply_focus_state 以便外部调用
        self._mac_apply_focus_state = _apply_focus_state

        return ft.GestureDetector(
            content=ft.Container(
                content=ft.Row(
                    controls=hover_detectors,
                    spacing=self._MAC_DOT_SPACING,
                    alignment=ft.MainAxisAlignment.START,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.only(left=7, right=10, top=0, bottom=0),
            ),
            on_enter=_on_enter,
            on_exit=_on_exit,
        )

    def _on_titlebar_search_click(self, e: ft.ControlEvent = None) -> None:
        """从标题栏打开全局智能搜索面板。"""
        mv = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        if mv is not None and hasattr(mv, "_open_search"):
            mv._open_search(e)

    def sync_view_mode_icon(self, mode: str) -> None:
        """同步标题栏工具展示模式切换按钮的图标与提示。"""
        if hasattr(self, "view_mode_icon") and self.view_mode_icon is not None:
            is_list = (mode == "list")
            self.view_mode_icon.icon = ft.Icons.GRID_VIEW_ROUNDED if is_list else ft.Icons.VIEW_LIST_ROUNDED
            self.view_mode_icon.tooltip = "切换为卡片网格视图" if is_list else "切换为紧凑列表视图"

    def _toggle_tool_display_mode(self, e: ft.ControlEvent = None) -> None:
        """一键切换工具分类页的卡片网格 / 紧凑列表显示模式。"""
        cur = self.config_service.get_config_value("tool_display_mode", "grid") if self.config_service else "grid"
        next_mode = "list" if cur != "list" else "grid"
        main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        if main_view is not None and hasattr(main_view, "apply_tool_display_mode"):
            main_view.apply_tool_display_mode(next_mode)
        else:
            if self.config_service:
                self.config_service.set_config_value("tool_display_mode", next_mode)
            from components.workspace_ui import set_tool_display_mode
            set_tool_display_mode(next_mode)
            self.sync_view_mode_icon(next_mode)
            try:
                self._page.update()
            except Exception:
                pass

    def set_window_focused(self, focused: bool) -> None:
        """设置窗口聚焦状态，更新交通灯外观。

        Args:
            focused: 窗口是否处于聚焦状态
        """
        if sys.platform != "darwin":
            return
        self._mac_is_focused = focused
        if hasattr(self, "_mac_apply_focus_state"):
            self._mac_apply_focus_state()
            # 失焦时隐藏符号
            if not focused and hasattr(self, "_mac_canvases"):
                for c in self._mac_canvases:
                    c.visible = False
            try:
                self._page.update()
            except Exception:
                pass

    def _build_title_bar(self) -> None:
        """构建标题栏UI（macOS / Windows 自适应布局）。"""
        is_mac = sys.platform == "darwin"

        # ── 拖拽区域：应用图标 + 标题（macOS 不显示左上角图标） ──
        self._last_mcp_running_badge: Optional[bool] = None
        title_controls = []
        if not is_mac:
            title_controls.append(ft.Image(
                src=_get_icon_path(),
                width=22, height=22,
                fit=ft.BoxFit.CONTAIN,
            ))
            title_controls.append(ft.Container(width=PADDING_SMALL))
        self.title_text = ft.Text(
            APP_TITLE,
            size=13,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.ON_SURFACE,
            visible=False,
        )
        title_controls.append(self.title_text)

        drag_area: ft.WindowDragArea = ft.WindowDragArea(
            content=ft.GestureDetector(
                content=ft.Container(
                    content=ft.Row(controls=title_controls, spacing=0),
                    expand=True,
                    alignment=ft.Alignment.CENTER_LEFT,
                ),
                on_double_tap=self._toggle_maximize,
            ),
            expand=True,
        )
        
        # ── 天气 + 主题切换（两端通用，始终在右侧） ──
        self.weather_icon: ft.Icon = ft.Icon(
            icon=ft.Icons.WB_CLOUDY,
            size=18,
            color=ft.Colors.ON_SURFACE,
        )
        
        self.weather_text: ft.Text = ft.Text(
            value="加载中...",
            size=12,
            color=ft.Colors.ON_SURFACE,
        )
        
        self.weather_container: ft.Container = ft.Container(
            content=ft.Row(
                controls=[
                    self.weather_icon,
                    self.weather_text,
                ],
                spacing=4,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=8),
            tooltip="天气信息",
            visible=self.show_weather,
            opacity=1.0,
            scale=1.0,
            animate_opacity=200,
            animate_scale=ft.Animation(200, ft.AnimationCurve.EASE_OUT),
        )
        
        cur_mode = self.config_service.get_config_value("tool_display_mode", "grid") if self.config_service else "grid"
        self.view_mode_icon: ft.IconButton = ft.IconButton(
            icon=ft.Icons.GRID_VIEW_ROUNDED if cur_mode == "list" else ft.Icons.VIEW_LIST_ROUNDED,
            icon_color=ft.Colors.ON_SURFACE,
            icon_size=18,
            tooltip="切换为卡片网格视图" if cur_mode == "list" else "切换为紧凑列表视图",
            on_click=self._toggle_tool_display_mode,
            style=ft.ButtonStyle(
                padding=4 if is_mac else 10,
            ),
        )

        self.theme_icon: ft.IconButton = ft.IconButton(
            icon=ft.Icons.LIGHT_MODE_OUTLINED,
            icon_color=ft.Colors.ON_SURFACE,
            icon_size=18,
            tooltip="切换主题",
            on_click=self._toggle_theme,
            style=ft.ButtonStyle(
                padding=4 if is_mac else 10,
            ),
        )

        self.search_entry = ft.Container(
            key="search_fab",
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SEARCH_ROUNDED, size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(
                        "搜索工具…",
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(
                        "⌘K" if is_mac else "Ctrl+K",
                        size=9.5,
                        color=ft.Colors.OUTLINE,
                    ),
                ],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            height=20 if is_mac else 22,
            padding=ft.Padding.symmetric(horizontal=9),
            margin=ft.Margin.only(right=6),
            border_radius=10 if is_mac else 11,
            bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE),
            border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
            tooltip="全局搜索与剪贴板直达 (⌘K / Ctrl+K)",
            ink=True,
            on_click=self._on_titlebar_search_click,
            visible=True,
        )

        # ── 后台活动工具指示胶囊（仅在存在运行中/常驻/已完成工具时显示，保持与标题栏等高精简） ──
        self._active_tools_sig: Optional[tuple] = None
        self.active_tools_dot = ft.Container(
            width=5,
            height=5,
            border_radius=2.5,
            bgcolor=ft.Colors.GREEN,
        )
        self.active_tools_label = ft.Text(
            "",
            size=10,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.GREEN,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.active_tools_chip: ft.Container = ft.Container(
            content=ft.Row(
                controls=[self.active_tools_dot, self.active_tools_label],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            height=18 if is_mac else 20,
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.symmetric(horizontal=6, vertical=0),
            margin=ft.Margin.only(right=4),
            border_radius=9 if is_mac else 10,
            bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.GREEN),
            border=ft.Border.all(0.75, ft.Colors.with_opacity(0.28, ft.Colors.GREEN)),
            tooltip="查看并管理后台活动工具",
            ink=True,
            on_click=self._open_active_tools_panel,
            visible=False,
        )
        
        # ── 窗口控制按钮（平台差异） ──
        self.window_buttons: list[ft.IconButton] = []
        if is_mac:
            # macOS: 使用原生交通灯，左侧留空占位（约 70px）
            traffic_light_spacer = ft.Container(width=70)

            right_section = ft.Row(
                controls=[
                    self.search_entry,
                    self.active_tools_chip,
                    self.weather_container,
                    self.view_mode_icon,
                    self.theme_icon,
                ],
                spacing=0,
                alignment=ft.MainAxisAlignment.END,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            title_bar_content = ft.Row(
                controls=[traffic_light_spacer, drag_area, right_section],
                spacing=0,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        else:
            # Windows：最小化 / 最大化 / 关闭 在右侧
            minimize_button = ft.IconButton(
                icon=ft.Icons.HORIZONTAL_RULE,
                icon_color=ft.Colors.ON_SURFACE,
                icon_size=18,
                tooltip="最小化",
                on_click=self._minimize_window,
                style=ft.ButtonStyle(padding=10),
            )
            self.maximize_button = ft.IconButton(
                icon=ft.Icons.CROP_SQUARE,
                icon_color=ft.Colors.ON_SURFACE,
                icon_size=18,
                tooltip="最大化",
                on_click=self._toggle_maximize,
                style=ft.ButtonStyle(padding=10),
            )
            close_button = ft.IconButton(
                icon=ft.Icons.CLOSE,
                icon_color=ft.Colors.ON_SURFACE,
                icon_size=18,
                tooltip="关闭",
                on_click=self._close_window,
                style=ft.ButtonStyle(padding=10),
                hover_color=ft.Colors.with_opacity(0.2, ft.Colors.RED),
            )
            self.window_buttons = [minimize_button, self.maximize_button, close_button]

            right_section = ft.Row(
                controls=[
                    self.search_entry,
                    self.active_tools_chip,
                    self.weather_container,
                    self.view_mode_icon,
                    self.theme_icon,
                    minimize_button,
                    self.maximize_button,
                    close_button,
                ],
                spacing=0,
                alignment=ft.MainAxisAlignment.END,
            )

            title_bar_content = ft.Row(
                controls=[drag_area, right_section],
                spacing=0,
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            )
        
        # ── 配置容器属性 ──
        self.content = title_bar_content
        self.height = 30 if is_mac else 36
        if is_mac:
            from utils.file_utils import is_packaged_app
            # flet build 产物的 NSWindow 交通灯位置比 flet run 偏高，
            # 需要额外 bottom padding 将内容上移以对齐（仅编译后生效）
            # mac_bottom = 4 if is_packaged_app() else 0
            mac_bottom = 0
            self.padding = ft.Padding.only(
                left=PADDING_MEDIUM, right=PADDING_MEDIUM, bottom=mac_bottom
            )
        else:
            # Keep the resize strip outside the title row's horizontal padding
            # and above WindowDragArea, including both top corners.
            from components.window_resize import TopResizeArea
            self.padding = 0
            self.top_resize_area = TopResizeArea(self._page)
            self.content = ft.Stack([
                ft.Container(title_bar_content, padding=ft.Padding.symmetric(
                    horizontal=PADDING_MEDIUM), left=0, right=0, top=0, bottom=0),
                self.top_resize_area,
            ], expand=True)
        self.bgcolor = ft.Colors.SURFACE_CONTAINER_LOW
        
        # 初始化主题图标
        self._update_theme_icon()

    def _open_active_tools_panel(self, e: Optional[ft.ControlEvent] = None) -> None:
        """点击标题栏活动胶囊时展开/收起后台活动工具面板。"""
        from components.active_tools_panel import toggle_active_tools_panel

        target_page = (getattr(e, "page", None) if e is not None else None) or getattr(self, "_page", None)
        if target_page is not None:
            toggle_active_tools_panel(target_page)

    def set_active_tools(self, snap: list) -> None:
        """根据 ActiveToolsManager 快照更新标题栏「正在活动的工具」精简指示胶囊。"""
        if not snap:
            sig = (False, "", "", "")
            if sig == self._active_tools_sig:
                return
            self._active_tools_sig = sig
            self.active_tools_chip.visible = False
        else:
            running_n = sum(1 for item in snap if getattr(item, "status", "") == "running")
            done_n = sum(1 for item in snap if getattr(item, "status", "") == "done")
            first = snap[0]
            if running_n > 0:
                accent = ft.Colors.GREEN
                if len(snap) == 1:
                    prog = getattr(first, "progress", None)
                    label = (
                        f"{first.name} {int(max(0.0, min(1.0, float(prog))) * 100)}%"
                        if prog is not None
                        else f"{first.name}"
                    )
                else:
                    label = f"{running_n} 运行中"
            elif done_n > 0:
                accent = ft.Colors.PRIMARY
                label = f"{first.name} 完成" if len(snap) == 1 else f"{len(snap)} 活动"
            else:
                accent = ft.Colors.SECONDARY
                label = f"{first.name}" if len(snap) == 1 else f"{len(snap)} 常驻"

            tip_parts = [f"{it.name}({getattr(it, 'badge_text', '')})" for it in snap[:4]]
            if len(snap) > 4:
                tip_parts.append(f"等 {len(snap)} 项")
            tooltip = " · ".join(tip_parts) + " — 点击管理后台活动工具"

            sig = (True, label, str(accent), tooltip)
            if sig == self._active_tools_sig:
                return
            self._active_tools_sig = sig

            self.active_tools_dot.bgcolor = accent
            self.active_tools_label.value = label
            self.active_tools_label.color = accent
            self.active_tools_chip.bgcolor = ft.Colors.with_opacity(0.10, accent)
            self.active_tools_chip.border = ft.Border.all(
                0.75, ft.Colors.with_opacity(0.28, accent)
            )
            self.active_tools_chip.tooltip = tooltip
            self.active_tools_chip.visible = True

        if is_control_mounted(self.active_tools_chip):
            try:
                self.active_tools_chip.update()
            except Exception:
                pass
    
    def _toggle_theme(self, e: ft.ControlEvent) -> None:
        """切换主题模式。
        
        Args:
            e: 控件事件对象
        """
        page = self._get_page()
        if not page:
            return
        
        dark = page.theme_mode == ft.ThemeMode.DARK or (
            page.theme_mode == ft.ThemeMode.SYSTEM and page.platform_brightness == ft.Brightness.DARK
        )
        mode = ft.ThemeMode.LIGHT if dark else ft.ThemeMode.DARK
        page.theme_mode = mode
        self._update_theme_icon()
        main_view = getattr(page, "_main_view", None)
        settings = getattr(main_view, "settings_view", None)
        if settings is not None and hasattr(settings, "theme_mode_group"):
            settings.theme_mode_group.value = mode.value
        page.update()
        if self.config_service:
            self.config_service.set_config_value("theme_mode", mode.value)

    def _update_theme_icon(self) -> None:
        """更新主题图标。"""
        page = self._get_page()
        if not page:
            return
            
        dark = page.theme_mode == ft.ThemeMode.DARK or (
            page.theme_mode == ft.ThemeMode.SYSTEM and page.platform_brightness == ft.Brightness.DARK
        )
        if not dark:
            self.theme_icon.icon = ft.Icons.LIGHT_MODE_OUTLINED
            self.theme_icon.tooltip = "切换到深色模式"
        else:
            self.theme_icon.icon = ft.Icons.DARK_MODE_OUTLINED
            self.theme_icon.tooltip = "切换到浅色模式"
    
    def _minimize_window(self, e: ft.ControlEvent) -> None:
        """最小化窗口。
        
        Args:
            e: 控件事件对象
        """
        page = self._get_page()
        if not page:
            return
            
        page.window.minimized = True
        page.update()
    
    def _toggle_maximize(self, e: ft.ControlEvent = None) -> None:
        """切换最大化/还原窗口。
        
        Args:
            e: 控件事件对象（可选，支持双击调用）
        """
        self._page.window.maximized = not self._page.window.maximized
        self._page.update()
        
        # 更新按钮图标
        self._update_maximize_button()
        
        # 保存最大化状态
        if self.config_service:
            self.config_service.set_config_value("window_maximized", self._page.window.maximized)
    
    def _toggle_fullscreen(self, e: ft.ControlEvent = None) -> None:
        """切换全屏模式（macOS 绿色交通灯按钮）。

        Args:
            e: 控件事件对象（可选）
        """
        self._page.window.full_screen = not self._page.window.full_screen
        self._page.update()
        # 更新 tooltip
        try:
            self.fullscreen_button.tooltip = "退出全屏" if self._page.window.full_screen else "全屏"
            self.fullscreen_button.update()
        except Exception:
            pass

    def _update_maximize_button(self) -> None:
        """根据窗口当前状态更新最大化/还原按钮图标（仅 Windows）。"""
        try:
            if not hasattr(self, 'maximize_button'):
                return  # macOS 上无最大化按钮
            is_max = self._page.window.maximized
            self.maximize_button.icon = ft.Icons.FILTER_NONE if is_max else ft.Icons.CROP_SQUARE
            self.maximize_button.tooltip = "还原" if is_max else "最大化"
            self.maximize_button.update()
        except Exception:
            pass  # 忽略更新错误
    
    def _create_tray_icon_image(self, *, mcp_running: bool = False) -> Image.Image:
        """创建托盘图标图像（当 MCP 运行中时自动叠加右上角高对比小绿点）。"""
        from components.tray_menu import compose_tray_icon_image

        return compose_tray_icon_image(
            _get_icon_abs_path(),
            mcp_running=mcp_running,
            size=64,
        )

    def _get_tray_mcp_service(self):
        main = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        return getattr(main, "mcp_server_service", None)

    def _open_mcp_settings_from_menu(self, *_args) -> None:
        """从系统托盘/菜单栏右键菜单直达「设置 -> MCP 服务」。"""
        self._show_window_from_tray()

        async def _go_mcp_tab():
            import asyncio

            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            if main_view is None:
                return
            if hasattr(main_view, "_safe_go"):
                main_view._safe_go("/settings")
            else:
                await self._page.push_route("/settings")
            settings = getattr(main_view, "settings_view", None)
            for _ in range(30):
                if settings is not None:
                    break
                await asyncio.sleep(0.05)
                settings = getattr(main_view, "settings_view", None)
            if settings is not None:
                if hasattr(settings, "select_group_by_name"):
                    settings.select_group_by_name("MCP 服务")
                self._page.update()

        try:
            self._page.run_task(_go_mcp_tab)
        except Exception:
            pass

    def sync_mcp_indicator(self) -> None:
        """同步系统托盘 / macOS 菜单栏图标的右上角 MCP 运行小绿点与右键菜单状态（不修改窗口内标题栏图标）。"""
        svc = self._get_tray_mcp_service()
        running = bool(svc and svc.is_running)
        if running and self.tray_icon is None:
            self._setup_tray_icon()
        bp_fn = getattr(svc, "get_bound_port", None) if svc else None
        gp_fn = getattr(svc, "get_port", None) if svc else None
        port = ((bp_fn() if callable(bp_fn) else None) or (gp_fn() if callable(gp_fn) else None)) if running else None
        tip = (f"{APP_TITLE} · MCP 运行中 (:{port})" if port else f"{APP_TITLE} · MCP 运行中") if running else APP_TITLE

        if self.tray_icon is not None and self._last_mcp_running_badge != running:
            self._last_mcp_running_badge = running
            try:
                if sys.platform == "darwin":
                    if hasattr(self.tray_icon, "set_mcp_running"):
                        self.tray_icon.set_mcp_running(running, tooltip=tip)
                else:
                    self.tray_icon.icon = self._create_tray_icon_image(mcp_running=running)
                    self.tray_icon.title = tip
            except Exception:
                pass
            self._refresh_tray_menu()
        elif self.tray_icon is None:
            self._last_mcp_running_badge = running

    def _open_clipboard_from_tray(self, icon=None, item=None) -> None:
        """从系统托盘/菜单栏呼出剪贴板历史浮窗。"""
        try:
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            gh = getattr(main_view, "global_hotkey_service", None) if main_view is not None else None
            if gh is not None and hasattr(gh, "trigger_clipboard_popup"):
                gh.trigger_clipboard_popup()
                return
            self._show_window_from_tray()
            if main_view is not None and hasattr(main_view, "open_clipboard_quick_picker"):
                async def _open_picker():
                    main_view.open_clipboard_quick_picker()
                self._page.run_task(_open_picker)
        except Exception:
            pass

    def _tray_entries(self):
        from components.tray_menu import TrayAction
        return [TrayAction("show", "显示窗口", self._show_window_from_tray),
                TrayAction("clipboard", "剪贴板历史", self._open_clipboard_from_tray), None,
                *self._tray_controller.entries(), None,
                TrayAction("quit", "退出应用", self._exit_app_from_tray)]

    def _refresh_tray_menu(self):
        icon = self.tray_icon
        if icon is None:
            return
        try:
            if sys.platform == "darwin":
                icon.refresh_menu()
            else:
                icon.menu = Menu(*(Menu.SEPARATOR if entry is None else MenuItem(
                    entry.label, entry.action,
                    enabled=entry.enabled, checked=(lambda _item, checked=entry.checked: checked)
                    if entry.checked is not None else None, default=entry.key == "show")
                    for entry in self._tray_entries()))
                icon.update_menu()
        except Exception as exc:
            from utils import logger
            logger.debug(f"刷新托盘菜单失败：{exc}")

    def _tray_mcp_changed(self):
        self.sync_mcp_indicator()
        self._refresh_tray_menu()
        async def update_settings():
            main = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            settings = getattr(main, "settings_view", None)
            if settings is not None:
                settings._update_mcp_status_ui()
                self._page.update()
        self._page.run_task(update_settings)

    def _copy_tray_mcp_endpoint(self, text):
        async def copy():
            await ft.Clipboard().set(text)
        self._page.run_task(copy)

    def _tray_mcp_error(self, message):
        self._show_window_from_tray()
        self._page.show_dialog(ft.SnackBar(ft.Text(message)))

    def _watch_tray_status(self, icon):
        previous = None
        while self.tray_icon is icon:
            self.sync_mcp_indicator()
            signature = tuple((e.key, e.label, e.enabled, e.checked) if e else None for e in self._tray_entries())
            if signature != previous:
                previous = signature
                self._refresh_tray_menu()
            threading.Event().wait(1)

    def _setup_tray_icon(self) -> None:
        """设置系统托盘图标。"""
        if self.tray_icon is not None:
            return  # 已经初始化过了
        
        try:
            from components.tray_menu import McpTrayController
            svc = self._get_tray_mcp_service()
            is_mcp_on = bool(svc and svc.is_running)
            self._last_mcp_running_badge = is_mcp_on
            self._tray_controller = McpTrayController(
                self.config_service,
                self._get_tray_mcp_service,
                self._page.run_task,
                self._copy_tray_mcp_endpoint,
                self._tray_mcp_error,
                self._tray_mcp_changed,
                open_settings=self._open_mcp_settings_from_menu,
            )
            if sys.platform == "darwin":
                from components.macos_tray import MacMenuBarItem
                from utils import logger

                async def enable_close_event():
                    page = self._page
                    page.window.prevent_close = self._mac_tray_ready()
                    page.update()

                self.tray_icon = MacMenuBarItem(
                    _get_icon_abs_path(), self._show_window_from_tray, self._exit_app_from_tray,
                    lambda: self._page.run_task(enable_close_event),
                    lambda exc: logger.error(f"菜单栏图标创建失败: {exc}"),
                    menu_provider=self._tray_entries,
                    mcp_running=is_mcp_on,
                )
                threading.Thread(target=self._watch_tray_status, args=(self.tray_icon,), daemon=True).start()
                return

            # 创建托盘图标图像（MCP 运行中时自带右上角小绿点）
            icon_image = self._create_tray_icon_image(mcp_running=is_mcp_on)
            init_tip = (
                f"{APP_TITLE} · MCP 运行中 (:{svc.get_bound_port() or svc.get_port()})"
                if is_mcp_on and svc
                else APP_TITLE
            )
            self.tray_icon = Icon(APP_TITLE, icon_image, init_tip, Menu())
            self._refresh_tray_menu()
            threading.Thread(target=self._watch_tray_status, args=(self.tray_icon,), daemon=True).start()

            # 在单独的线程中运行托盘图标
            tray_thread = threading.Thread(target=self.tray_icon.run, daemon=True)
            tray_thread.start()
            
        except Exception as e:
            from utils import logger
            logger.error(f"设置系统托盘失败: {e}")
            self.tray_icon = None
    
    # ── 托盘 ↔ 窗口 切换 ──────────────────────────────────────
    # SW_HIDE / window.visible=False → Flutter 停止渲染 → 恢复后白屏
    # skip_task_bar → Windows 上无效 (flet#6302)
    # WS_EX_TOOLWINDOW + minimized → 左下角留缩略图
    #
    # 最终方案：opacity=0 + minimized + WS_EX_TOOLWINDOW
    #   opacity=0  → 窗口透明，Flutter 继续渲染
    #   minimized  → 不占屏幕
    #   TOOLWINDOW → 不占任务栏
    #   三合一 = 完全不可见，但渲染不中断

    _tray_saved_opacity: float = 1.0

    @staticmethod
    def _win32_set_taskbar_visible(visible: bool) -> None:
        if sys.platform != 'win32':
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, APP_TITLE)
            if not hwnd:
                return
            GWL_EXSTYLE = -20
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if visible:
                style = (style | 0x00040000) & ~0x00000080  # +APPWINDOW -TOOLWINDOW
            else:
                style = (style & ~0x00040000) | 0x00000080  # -APPWINDOW +TOOLWINDOW
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)  # NOMOVE|NOSIZE|NOZORDER|FRAMECHANGED
        except Exception:
            pass

    def _mac_tray_ready(self) -> bool:
        return sys.platform == "darwin" and self.minimize_to_tray and bool(getattr(self.tray_icon, "ready", False))

    def handle_mac_window_event(self, event_type):
        if self._mac_tray_ready() and event_type == ft.WindowEventType.CLOSE:
            self._hide_to_tray()

    def _show_window_from_tray(self, icon=None, item=None) -> None:
        """从托盘恢复窗口。"""
        self._win32_set_taskbar_visible(True)

        async def _restore():
            try:
                self._page.window.minimized = False
                if sys.platform == "darwin":
                    self._page.window.visible = True
                else:
                    self._page.window.opacity = self._tray_saved_opacity
                self._page.window.focused = True
                self._page.update()
                if sys.platform == "darwin":
                    await self._page.window.to_front()
            except Exception:
                pass
        try:
            if self._mac_tray_ready():
                self.tray_icon.show_window(lambda: self._page.run_task(_restore))
            else:
                self._page.run_task(_restore)
        except Exception:
            pass

    def _hide_to_tray(self) -> None:
        """隐藏窗口到托盘（opacity=0 + minimized + 任务栏隐藏）。"""
        async def _hide():
            try:
                if sys.platform == "darwin":
                    self._page.window.visible = False
                    self._page.update()
                    return
                self._tray_saved_opacity = self._page.window.opacity or 1.0
                self._page.window.opacity = 0.0
                self._page.window.minimized = True
                self._page.update()
            except Exception:
                pass
        try:
            if self._mac_tray_ready():
                self.tray_icon.hide_window(lambda: self._page.run_task(_hide))
            else:
                self._page.run_task(_hide)
        except Exception:
            pass
        self._win32_set_taskbar_visible(False)

    def _exit_app_from_tray(self, icon=None, item=None) -> None:
        """从托盘退出应用。"""
        try:
            if self.tray_icon:
                self.tray_icon.stop()
                self.tray_icon = None
        except Exception:
            pass

        async def _quit():
            try:
                self._close_window(None, force=True)
            except Exception:
                import sys as _sys
                _sys.exit(0)

        try:
            self._page.run_task(_quit)
        except Exception:
            import sys as _sys
            _sys.exit(0)
    
    def set_minimize_to_tray(self, enabled: bool) -> None:
        """设置是否启用最小化到托盘。
        
        Args:
            enabled: 是否启用
        """
        self.minimize_to_tray = enabled
        
        if enabled:
            # 启用托盘功能
            if self.tray_icon is None:
                self._setup_tray_icon()
            elif sys.platform == "darwin" and self._mac_tray_ready():
                self._page.window.prevent_close = True
                self._page.update()
        else:
            if sys.platform == "darwin":
                self._page.window.prevent_close = False
                self._page.update()
            # 禁用收起到托盘时，若 MCP 服务仍在运行则保留托盘状态指示，否则移除托盘图标
            svc = self._get_tray_mcp_service()
            if not (svc and svc.is_running) and self.tray_icon:
                self.tray_icon.stop()
                self.tray_icon = None
    
    def _close_window(self, e: Optional[ft.ControlEvent], force: bool = False) -> None:
        """关闭窗口。
        
        Args:
            e: 控件事件对象
            force: 是否强制退出（True时忽略托盘设置，直接退出应用）
        """
        # 如果启用了托盘功能且不是强制退出，则隐藏到托盘而不是关闭
        if not force and self.minimize_to_tray and self.tray_icon and (sys.platform != "darwin" or self._mac_tray_ready()):
            self._hide_to_tray()
            return
        
        page = self._get_page()
        if not page:
            os._exit(0)
        
        # 防止重复触发关闭流程
        if getattr(self, "_closing_started", False):
            return
        self._closing_started = True
        
        # 退出前主动卸载托盘图标，避免 Windows 任务栏残留幽灵图标
        try:
            if self.tray_icon is not None:
                self.tray_icon.stop()
                self.tray_icon = None
        except Exception:
            pass
        
        # 启动保底线程：若清理或 destroy 阻塞未能退出，强制终止
        threading.Thread(target=lambda: (threading.Event().wait(1.5), os._exit(0)), daemon=True).start()
        
        # 保存窗口状态并停止后台剪贴板监听
        try:
            if self.config_service:
                save_window_state(page.window, self.config_service)
            clip_svc = getattr(page, "_clipboard_history_service", None)
            if clip_svc is not None and hasattr(clip_svc, "stop_monitoring"):
                clip_svc.stop_monitoring()
            from services.remote_manager_service import RemoteManagerService
            from utils.lifecycle import AppLifecycleRegistry
            RemoteManagerService.stop_all_tunnels()
            AppLifecycleRegistry.shutdown_all()
        except Exception:
            pass
        
        # 异步销毁 Flutter 窗口（窗口关闭后 Flet 会自行结束进程）
        async def _do_destroy():
            try:
                await page.window.destroy()
            except Exception:
                os._exit(0)
        page.run_task(_do_destroy)
    
    async def _load_weather_data(self):
        """加载天气数据"""
        try:
            # 显示加载状态
            self.weather_text.value = "加载中..."
            self.weather_icon.icon = ft.Icons.REFRESH
            self._page.update()
            
            # 获取用户设置的城市
            preferred_city = None
            if self.config_service:
                preferred_city = self.config_service.get_config_value("weather_city", None)
            
            # 获取天气数据
            weather = await self.weather_service.get_current_location_weather(preferred_city)
            
            if weather:
                self.weather_data = weather
                # 更新显示
                temp = weather.get('temperature')
                condition = weather.get('condition', '未知')
                icon_name = weather.get('icon', 'WB_CLOUDY')
                
                if temp is not None:
                    self.weather_text.value = f"{temp}°C"
                else:
                    self.weather_text.value = condition
                
                # 更新图标
                self.weather_icon.icon = getattr(ft.Icons, icon_name, ft.Icons.WB_CLOUDY)
                
                # 更新 tooltip
                location = weather.get('location', '未知')
                feels_like = weather.get('feels_like')
                humidity = weather.get('humidity')
                
                tooltip_parts = [f"{location}: {condition}"]
                if temp is not None:
                    tooltip_parts.append(f"温度: {temp}°C")
                if feels_like is not None:
                    tooltip_parts.append(f"体感: {feels_like}°C")
                if humidity is not None:
                    tooltip_parts.append(f"湿度: {humidity}%")
                
                self.weather_container.tooltip = "\n".join(tooltip_parts)
            else:
                self.weather_text.value = "获取失败"
                self.weather_icon.icon = ft.Icons.ERROR_OUTLINE
                self.weather_container.tooltip = "天气数据获取失败"
            
            self._page.update()
            
        except Exception as e:
            self.weather_text.value = "加载失败"
            self.weather_icon.icon = ft.Icons.ERROR_OUTLINE
            self.weather_container.tooltip = f"错误: {str(e)}"
            self._page.update()
    
    def _show_city_dialog(self, e: ft.ControlEvent = None):
        """显示城市设置对话框"""
        # 获取当前设置的城市
        current_city = ""
        if self.config_service:
            current_city = self.config_service.get_config_value("weather_city", "")
        
        # 创建输入框
        city_input = workspace_text_field(
            label="城市名称",
            hint_text="例如: 北京、上海、广州",
            value=current_city,
            autofocus=True,
        )
        
        def save_city(e):
            city = city_input.value.strip()
            if city:
                # 保存到配置
                if self.config_service:
                    self.config_service.set_config_value("weather_city", city)
                # 关闭对话框
                from utils.lifecycle import close_dialog as _safe_close_dialog
                _safe_close_dialog(self._page, dialog)
                # 重新加载天气
                self._page.run_task(self._load_weather_data)
            else:
                city_input.error = "请输入城市名称"
                self._page.update()
        
        def clear_city(e):
            # 清除城市设置，使用自动定位
            if self.config_service:
                self.config_service.set_config_value("weather_city", "")
            from utils.lifecycle import close_dialog as _safe_close_dialog
            _safe_close_dialog(self._page, dialog)
            # 重新加载天气
            self._page.run_task(self._load_weather_data)
        
        def close_dialog(e):
            from utils.lifecycle import close_dialog as _safe_close_dialog
            _safe_close_dialog(self._page, dialog)
        
        # 创建对话框
        dialog = ft.AlertDialog(
            title=ft.Text("设置天气城市"),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        city_input,
                        ft.Text(
                            "提示: 留空则自动根据 IP 定位",
                            size=12,
                            color=ft.Colors.GREY_600,
                        ),
                    ],
                    tight=True,
                    spacing=10,
                ),
                width=300,
            ),
            actions=[
                ft.TextButton("清除并自动定位", on_click=clear_city),
                ft.TextButton("取消", on_click=close_dialog),
                ft.FilledButton("确定", on_click=save_city),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        self._page.show_dialog(dialog)
    
    def set_weather_visibility(self, visible: bool) -> None:
        """设置天气显示状态
        
        Args:
            visible: 是否显示天气
        """
        self.show_weather = visible
        
        page = self._get_page()
        if not page:
            return
        
        if visible:
            # 显示天气：先设为可见但透明，然后淡入+缩放
            self.weather_container.visible = True
            self.weather_container.opacity = 0
            self.weather_container.scale = 0.8
            page.update()
            
            # 使用定时器实现非阻塞动画
            import threading
            def show_animation():
                import time
                time.sleep(0.05)
                self.weather_container.opacity = 1.0
                self.weather_container.scale = 1.0
                p = self._get_page()
                if p:
                    p.update()
            
            timer = threading.Timer(0.001, show_animation)
            timer.daemon = True
            timer.start()
            
            # 如果还没有加载数据，则加载
            if self.weather_data is None:
                page.run_task(self._load_weather_data)
        else:
            # 隐藏天气：淡出+缩小
            self.weather_container.opacity = 0
            self.weather_container.scale = 0.8
            page.update()
            
            # 使用定时器延迟隐藏
            import threading
            def hide_animation():
                import time
                time.sleep(0.2)
                self.weather_container.visible = False
                p = self._get_page()
                if p:
                    p.update()
            
            timer = threading.Timer(0.001, hide_animation)
            timer.daemon = True
            timer.start()

