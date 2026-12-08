# -*- coding: utf-8 -*-
"""主视图模块。

提供应用的主界面，包含导航栏和各功能视图的切换。
"""

import sys
import threading
import webbrowser
from typing import Optional, TYPE_CHECKING

import flet as ft

from utils.file_utils import wrap_dropzone

from components import CustomTitleBar, ToolInfo, ToolSearchDialog
from components.surface import SurfaceContainer
from components.workspace_ui import workspace_text_field
from constants import (
    APP_VERSION,
    BUILD_CUDA_VARIANT,
    DOWNLOAD_URL_CHINA,
    DOWNLOAD_URL_GITHUB,
    NAVIGATION_RAIL_WIDTH,
)
from services import ConfigService, UpdateService, UpdateStatus
from utils.tool_registry import register_all_tools
from utils import get_all_tools


class _PersistentViewRouter:
    """将高频分类视图常驻在隔离的 Stack 槽位中，切换与返回仅翻转 visible。

    对外保留与 ``ft.Container`` 相同的 ``content`` / ``opacity`` 接口，
    让所有现有视图（``self.parent_container.content = ...``）与拖放分发无需修改即可受益：
    - 分类网格（推荐/图片/媒体/开发/其他）标记 ``_keep_mounted = True`` 且 ``is_isolated() -> True``
    - 首次访问时懒挂载一次；后续切换或从工具页返回仅切换 ``visible``，
      避免每次重复 diff/销毁/重建 300–560 个卡片控件，且主线程 ``page.update()`` 跳过隐藏网格。
    """

    def __init__(self) -> None:
        self._tool_slot = ft.Container(expand=True, visible=False)
        self._stack = ft.Stack(controls=[self._tool_slot], expand=True)
        self.host = ft.Container(
            content=self._stack,
            expand=True,
            alignment=ft.Alignment.TOP_LEFT,
            width=float('inf'),
            height=float('inf'),
            opacity=1.0,
        )
        self._slots: dict[int, ft.Container] = {}
        self._mounted_views: dict[int, ft.Control] = {}
        self._active_slot: Optional[ft.Container] = None
        self._active_view: Optional[ft.Control] = None

    @property
    def content(self) -> Optional[ft.Control]:
        return self._active_view

    @content.setter
    def content(self, view: Optional[ft.Control]) -> None:
        if view is self._active_view:
            if view is None and self._active_slot is not None:
                self._active_slot.visible = False
                self._active_slot = None
            return

        # 隐藏上一个槽位；若之前是临时工具视图，卸载以释放内存
        if self._active_slot is not None:
            self._active_slot.visible = False
            if self._active_slot is self._tool_slot:
                self._tool_slot.content = None

        self._active_view = view
        if view is None:
            self._active_slot = None
            return

        if getattr(view, "_keep_mounted", False):
            vid = id(view)
            slot = self._slots.get(vid)
            if slot is None:
                slot = ft.Container(content=view, expand=True, visible=True)
                self._slots[vid] = slot
                self._mounted_views[vid] = view
                # 放在 tool_slot 之前，保证子工具层始终在顶层
                self._stack.controls.insert(len(self._stack.controls) - 1, slot)
            else:
                slot.visible = True
            self._active_slot = slot
        else:
            self._tool_slot.content = view
            self._tool_slot.visible = True
            self._active_slot = self._tool_slot

    @property
    def opacity(self) -> float:
        return self.host.opacity

    @opacity.setter
    def opacity(self, value: float) -> None:
        self.host.opacity = value

    def refresh_mounted_views(self) -> None:
        """通知所有已常驻的隔离分类视图刷新外观（如设置中调整卡片透明度后）。"""
        for view in list(self._mounted_views.values()):
            try:
                if getattr(view, "page", None) is not None:
                    view.update()
            except Exception:
                pass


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
if TYPE_CHECKING:
    from services import EncodingService, FFmpegService, ImageService
    from views.ai.local_ai_view import LocalAiView
    from views.media.media_view import MediaView
    from views.dev_tools.dev_tools_view import DevToolsView
    from views.others.others_view import OthersView
    from views.image.image_view import ImageView
    from views.settings_view import SettingsView
    from views.recommendations_view import RecommendationsView


class MainView(ft.Column):
    """主视图类。
    
    提供应用的主界面布局，包含：
    - 自定义标题栏
    - 侧边导航栏
    - 内容区域
    - 功能视图切换
    """

    def __init__(self, page: ft.Page, config_service: Optional[ConfigService] = None) -> None:
        """初始化主视图。
        
        Args:
            page: Flet页面对象
        """
        super().__init__()
        self._page: ft.Page = page  # Flet 1.0: page 是只读属性，用 _page 存储
        self.expand: bool = True
        self.spacing: int = 0
        
        # 创建服务（重型服务按需懒加载，避免冷启动提前导入 OpenCV / FFmpeg）
        self.config_service: ConfigService = config_service or ConfigService()
        page._surface_config = self.config_service
        from components.workspace_ui import set_tool_display_mode
        set_tool_display_mode(self.config_service.get_config_value("tool_display_mode", "grid"))
        self._image_service: Optional["ImageService"] = None
        self._encoding_service: Optional["EncodingService"] = None
        self._ffmpeg_service: Optional["FFmpegService"] = None
        
        # 创建自定义标题栏（传递配置服务以保存窗口状态）
        self.title_bar: CustomTitleBar = CustomTitleBar(page, self.config_service)
        
        # 创建内容容器（稍后创建视图时需要）
        self.content_container: Optional[ft.Container] = None
        
        # 创建各功能视图
        self.recommendations_view: Optional["RecommendationsView"] = None  # 推荐视图
        self.image_view: Optional["ImageView"] = None
        self.dev_tools_view: Optional["DevToolsView"] = None
        self.media_view: Optional["MediaView"] = None  # 统一的媒体处理视图
        self.others_view: Optional["OthersView"] = None
        self.local_ai_view: Optional["LocalAiView"] = None
        self.settings_view: Optional["SettingsView"] = None  # 懒加载，首次打开时创建
        
        # 创建UI组件
        self._build_ui()
        
        # 保存主视图引用到page，供设置视图调用
        self._page._main_view = self
        
        # 关闭标记：防止关闭过程中后台任务继续操作 page
        self._is_closing: bool = False
        self._immersive_fullscreen: bool = False
        self._os_fullscreen_active: bool = False
        
        # 保存透明度配置，延迟到页面加载后应用
        self._pending_opacity = self.config_service.get_config_value("window_opacity", 1.0)
        
        # 保存背景图片配置，延迟到页面加载后应用
        self._pending_bg_image = self.config_service.get_config_value("background_image", None)
        self._pending_bg_fit = self.config_service.get_config_value("background_image_fit", "cover")
        
        # 路由打开任务序号：用于取消过期的异步打开请求
        self._route_open_ticket: int = 0
        
        # 启动时自动检测更新（如果配置允许）
        auto_check_update = self.config_service.get_config_value("auto_check_update", True)
        if auto_check_update:
            self._check_update_on_startup()

    @property
    def image_service(self) -> "ImageService":
        if self._image_service is None:
            from services import ImageService
            self._image_service = ImageService(self.config_service)
        return self._image_service

    @property
    def encoding_service(self) -> "EncodingService":
        if self._encoding_service is None:
            from services import EncodingService
            self._encoding_service = EncodingService()
        return self._encoding_service

    @property
    def ffmpeg_service(self) -> "FFmpegService":
        if self._ffmpeg_service is None:
            from services import FFmpegService
            self._ffmpeg_service = FFmpegService(self.config_service)
        return self._ffmpeg_service

    def refresh_category_surfaces(self) -> None:
        """刷新已常驻的隔离分类卡片层表面样式（供设置页调整卡片透明度后调用）。"""
        if hasattr(self.content_container, "refresh_mounted_views"):
            self.content_container.refresh_mounted_views()
        
    def _on_files_dropped(self, e) -> None:
        """处理 flet-dropzone 拖放事件 - 分发文件到当前视图。"""
        from utils import logger
        from utils.file_utils import dropped_file_paths
        
        logger.info(f"Dropzone: on_dropped 触发, event={e}")
        logger.info(f"Dropzone: e.files={getattr(e, 'files', 'N/A')}, e.data={getattr(e, 'data', 'N/A')}")
        
        files = dropped_file_paths(e)
        if not files:
            logger.warning("Dropzone: 没有收到文件")
            return
        
        logger.info(f"Dropzone: 收到 {len(files)} 个文件: {files}")
        
        def dispatch():
            # 获取当前显示的视图
            current_view = self.content_container.content
            
            # 1. 如果当前视图直接支持 add_files（工具界面）
            if hasattr(current_view, 'add_files'):
                current_view.add_files(files)
                return
            
            # 2. 如果当前视图是分类视图，且有子视图正在显示
            if hasattr(current_view, 'current_sub_view') and current_view.current_sub_view:
                sub_view = current_view.current_sub_view
                if hasattr(sub_view, 'add_files'):
                    sub_view.add_files(files)
                    return
            
            # 备用：显示提示
            self._show_drop_hint("当前页面不支持文件拖放")
        
        self._page.run_thread(dispatch)
    
    def _show_drop_hint(self, message: str) -> None:
        """显示拖放提示。"""
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            duration=2000,
        )
        self._page.show_dialog(snackbar)
    
    def _build_nav_destinations(self) -> list[ft.NavigationRailDestination]:
        """根据配置构建左侧导航栏目的地列表。"""
        destinations: list[ft.NavigationRailDestination] = []
        if self.show_recommendations:
            destinations.append(
                ft.NavigationRailDestination(
                    icon=ft.Icons.LIGHTBULB_OUTLINE,
                    selected_icon=ft.Icons.LIGHTBULB,
                    label="推荐工具",
                )
            )
        destinations.extend([
            ft.NavigationRailDestination(
                icon=ft.Icons.IMAGE_OUTLINED,
                selected_icon=ft.Icons.IMAGE_ROUNDED,
                label="图片处理",
            ),
            ft.NavigationRailDestination(
                icon=ft.Icons.PERM_MEDIA_OUTLINED,
                selected_icon=ft.Icons.PERM_MEDIA_ROUNDED,
                label="媒体处理",
            ),
            ft.NavigationRailDestination(
                icon=ft.Icons.DEVELOPER_MODE_OUTLINED,
                selected_icon=ft.Icons.DEVELOPER_MODE_ROUNDED,
                label="开发工具",
            ),
            ft.NavigationRailDestination(
                icon=ft.Icons.EXTENSION_OUTLINED,
                selected_icon=ft.Icons.EXTENSION_ROUNDED,
                label="其他工具",
            ),
        ])
        if self.show_local_ai:
            destinations.append(
                ft.NavigationRailDestination(
                    icon=ft.Icons.AUTO_AWESOME_OUTLINED,
                    selected_icon=ft.Icons.AUTO_AWESOME,
                    label="本地模型",
                )
            )
        return destinations

    def _build_ui(self) -> None:
        """构建用户界面。"""
        # 检查是否显示推荐工具页面与本地模型页面
        show_recommendations = self.config_service.get_config_value("show_recommendations_page", True)
        show_local_ai = self.config_service.get_config_value("show_local_ai_page", True)
        self.show_recommendations = show_recommendations
        self.show_local_ai = show_local_ai

        destinations = self._build_nav_destinations()

        # 创建导航栏
        self.navigation_rail: ft.NavigationRail = ft.NavigationRail(
            selected_index=0,
            label_type=ft.NavigationRailLabelType.ALL,
            min_width=NAVIGATION_RAIL_WIDTH,
            min_extended_width=176,
            group_alignment=-0.9,
            expand=True,
            destinations=destinations,
            on_change=self._on_navigation_change,
            bgcolor=ft.Colors.TRANSPARENT,
        )
        
        # 保留右下角的搜索入口，用紧凑的中性样式减少对内容的遮挡。
        self.search_entry = SurfaceContainer(
            surface_role="card",
            key="search_fab",
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SEARCH, size=15),
                    ft.Text("搜索", size=12, weight=ft.FontWeight.W_500),
                ],
                spacing=4,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            width=64,
            height=28,
            border_radius=7,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            right=10,
            bottom=10,
            tooltip="搜索工具 (⌘K / Ctrl+K)",
            on_click=self._open_search,
            ink=True,
        )

        # 设置按钮（放在导航栏底部）
        self.settings_button_container: ft.Container = ft.Container(
            content=ft.IconButton(
                icon=ft.Icons.SETTINGS_OUTLINED,
                icon_size=20,
                tooltip="设置",
                on_click=self._open_settings,
            ),
            alignment=ft.Alignment.CENTER,
            padding=ft.Padding.symmetric(vertical=4),  # 减小垂直padding
            width=NAVIGATION_RAIL_WIDTH,  # 与导航栏宽度一致
            bgcolor=ft.Colors.TRANSPARENT,  # 设为透明,与导航栏一致
        )
        
        # 导航栏区域（导航栏 + 设置按钮）
        navigation_column: ft.Column = ft.Column(
            controls=[
                self.navigation_rail,
                self.settings_button_container,
            ],
            spacing=0,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            expand=True,
        )
        
        # 导航栏容器（添加阴影效果，背景半透明以显示背景图）
        self.navigation_container: ft.Container = ft.Container(
            content=navigation_column,
            bgcolor=ft.Colors.with_opacity(1.0, ft.Colors.SURFACE),
            shadow=ft.BoxShadow(
                spread_radius=0,
                blur_radius=10,
                color=ft.Colors.with_opacity(0.05, ft.Colors.BLACK),
                offset=ft.Offset(2, 0),
            ),
        )
        
        # 创建内容容器（隔离常驻分类槽位路由器，切换/返回零重建）
        self.content_container = _PersistentViewRouter()
        
        # 注册所有工具（需要在创建视图前注册）
        register_all_tools()
        
        # 创建推荐视图（首页需要立即创建）
        from views.recommendations_view import RecommendationsView

        self.recommendations_view = RecommendationsView(
            self._page,
            self.config_service,
            on_tool_click=self._open_tool_by_id,
        )
        
        # 懒加载：主视图在需要时才创建，减少启动内存占用
        # 注意：不再在启动时创建所有视图
        
        # 设置初始内容（如果显示推荐页则使用推荐页，否则按需创建图片处理页）
        show_recommendations = self.config_service.get_config_value("show_recommendations_page", True)
        if show_recommendations:
            self.content_container.content = self.recommendations_view
        else:
            # 按需创建图片视图
            from views.image.image_view import ImageView

            self.image_view = ImageView(
                self._page, 
                self.config_service, 
                self.image_service, 
                self.content_container,
            )
            self.content_container.content = self.image_view
        
        # 注册键盘快捷键（同时挂在 page._global_keyboard_handler 防止子视图覆盖后丢失）
        self._active_search_dialog: Optional[ToolSearchDialog] = None
        self._page._global_keyboard_handler = self._on_keyboard
        self._page.on_keyboard_event = self._on_keyboard
        
        # 用 flet-dropzone 包裹内容区域以支持文件拖放（仅打包环境启用，源码模式自动降级）
        self.dropzone_wrapper = wrap_dropzone(
            self.content_container.host,
            on_dropped=self._on_files_dropped,
            expand=True,
        )
        # 设置页常驻层：切换设置时仅显隐，减少大组件树反复替换造成的卡顿
        self.settings_layer = ft.Container(
            visible=False,
            expand=True,
        )
        self.content_stack = ft.Stack(
            controls=[
                self.dropzone_wrapper,
                self.settings_layer,
            ],
            expand=True,
        )
        self.content_bg = ft.Container(
            expand=True,
        )
        # 背景作为独立叶节点，调整透明度时无需遍历内部工具和设置控件。
        content_area = ft.Stack([self.content_bg, self.content_stack], expand=True)
        
        # 主内容区域（导航栏 + 内容）
        main_content: ft.Row = ft.Row(
            controls=[
                self.navigation_container,
                content_area,
            ],
            spacing=0,
            expand=True,
        )
        
        # 组装主视图（标题栏 + 主内容）
        self.controls = [
            self.title_bar,
            main_content,
        ]

        self._page.overlay.append(self.search_entry)
        
        # 共享 FilePicker：Flet 0.84 中 FilePicker 是 Service，需注册到 page.services
        shared_fp = ft.FilePicker()
        self._page.services.append(shared_fp)
        self._page._shared_file_picker = shared_fp

        # 若用户开启了「随软件启动自动开启 GitHub 后台加速」，后台非阻塞拉起常驻代理单例
        if type(self._page).__name__ != "MagicMock" and self.config_service.get_config_value("github_accel_auto_start", False):
            def _auto_start_gh_accel() -> None:
                try:
                    from services.github_accel_service import LocalGithubAccelProxy

                    inst = LocalGithubAccelProxy.instance()
                    if not inst.is_running:
                        saved_p = int(self.config_service.get_config_value("github_accel_port", 18443) or 18443)
                        inst.start("127.0.0.1", saved_p)
                except Exception:
                    pass

            import threading as _th

            _th.Thread(target=_auto_start_gh_accel, name="mtools-gh-accel-autostart", daemon=True).start()

        # 初始化全局工具保活管理器并连接标题栏活动芯片
        from services.active_tools_service import ActiveToolsManager

        active_mgr = ActiveToolsManager.instance()
        active_mgr.attach(self._page, self, self.config_service)
        if getattr(self, "title_bar", None) is not None and hasattr(self.title_bar, "set_active_tools"):
            active_mgr.add_listener(self.title_bar.set_active_tools)
    
    def _get_or_create_image_view(self) -> "ImageView":
        """获取或创建图片视图（懒加载）。"""
        if self.image_view is None:
            from views.image.image_view import ImageView

            self.image_view = ImageView(
                self._page, 
                self.config_service, 
                self.image_service, 
                self.content_container,
            )
        return self.image_view
    
    def _get_or_create_media_view(self) -> "MediaView":
        """获取或创建媒体视图（懒加载）。"""
        if self.media_view is None:
            from views.media.media_view import MediaView

            self.media_view = MediaView(
                self._page, 
                self.config_service, 
                self.content_container,
            )
        return self.media_view
    
    def _get_or_create_dev_tools_view(self) -> "DevToolsView":
        """获取或创建开发工具视图（懒加载）。"""
        if self.dev_tools_view is None:
            from views.dev_tools.dev_tools_view import DevToolsView

            self.dev_tools_view = DevToolsView(
                self._page, 
                self.config_service, 
                self.encoding_service, 
                self.content_container,
            )
        return self.dev_tools_view
    
    def _get_or_create_others_view(self) -> "OthersView":
        """获取或创建其他工具视图（懒加载）。"""
        if self.others_view is None:
            from views.others.others_view import OthersView

            self.others_view = OthersView(
                self._page, 
                self.config_service, 
                self.content_container,
            )
        return self.others_view

    def _get_or_create_local_ai_view(self) -> "LocalAiView":
        """获取或创建本地大模型创作视图（懒加载且常驻槽位）。"""
        if self.local_ai_view is None:
            from views.ai.local_ai_view import LocalAiView

            self.local_ai_view = LocalAiView(
                self._page,
                self.config_service,
            )
        return self.local_ai_view
    
    def _safe_go(self, route: str) -> None:
        """安全的路由跳转，关闭过程中不再操作 page。"""
        if self._is_closing:
            return
        
        async def _push():
            try:
                if self._page.route == route:
                    # 路由相同时（如从子工具返回列表后再点同一工具），强制重新触发路由打开
                    self._last_route = None
                    self.handle_route_change(route)
                else:
                    await self._page.push_route(route)
            except RuntimeError:
                pass  # Session closed
        
        self._page.run_task(_push)
    
    def _show_route_loading(self, title: str) -> None:
        """显示路由级加载占位，降低切换时的卡顿感。"""
        self._hide_settings_layer()
        self.content_container.content = ft.Container(
            content=ft.Column(
                controls=[
                    ft.ProgressRing(width=28, height=28, stroke_width=3),
                    ft.Text(title),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=12,
            ),
            expand=True,
            alignment=ft.Alignment.CENTER,
        )
        self._page.update()
    
    def _schedule_route_open(self, route: str, ticket: int, loading_title: str, open_fn) -> None:
        """打开目标路由视图：直接切换避免多余 loading 帧与双重整页重绘。"""
        self._hide_settings_layer()

        def _deliver_handoff() -> None:
            pending_text = getattr(self, "_pending_handoff_text", None)
            pending_files = getattr(self, "_pending_handoff_files", None)
            if pending_text is not None or pending_files is not None:
                self._pending_handoff_text = None
                self._pending_handoff_files = None
                target = self.content_container.content
                if pending_text:
                    from utils.tool_handoff import apply_text_to_view
                    apply_text_to_view(target, pending_text)
                if pending_files and hasattr(target, "add_files"):
                    target.add_files(pending_files)
                self._page.update()

        # 设置页等超大初次构造仍保留轻量 loading 提示，普通工具直接瞬时打开
        if route == "/settings" and self.settings_view is None:
            self._show_route_loading(loading_title)

            async def open_later():
                import asyncio
                await asyncio.sleep(0.01)
                if self._is_closing or ticket != self._route_open_ticket or self._page.route != route:
                    return
                open_fn()
                _deliver_handoff()

            self._page.run_task(open_later)
            return

        if self._is_closing or ticket != self._route_open_ticket:
            return
        open_fn()
        _deliver_handoff()
    
    def _open_settings_view(self) -> None:
        """打开设置页面。"""
        if self.settings_view is None:
            from views.settings_view import SettingsView
            self.settings_view = SettingsView(self._page, self.config_service)
        self._show_settings_layer()
        self._page.update()
    
    def set_immersive_fullscreen(
        self,
        enabled: bool,
        *,
        os_fullscreen: bool = False,
        update: bool = True,
    ) -> None:
        """进入或退出沉浸全屏模式（隐藏左侧导航栏、浮动搜索入口，可选同时触发系统原生窗口全屏）。"""
        self._immersive_fullscreen = bool(enabled)
        if getattr(self, "navigation_container", None) is not None:
            self.navigation_container.visible = not enabled
        if getattr(self, "search_entry", None) is not None:
            self.search_entry.visible = not enabled
        if getattr(self, "title_bar", None) is not None:
            self.title_bar.visible = not (enabled and os_fullscreen)

        try:
            win = getattr(self._page, "window", None)
            if win is not None:
                if enabled and os_fullscreen:
                    self._os_fullscreen_active = True
                    win.full_screen = True
                elif self._os_fullscreen_active:
                    self._os_fullscreen_active = False
                    win.full_screen = False
        except Exception:
            pass

        if update:
            try:
                self._page.update()
            except Exception:
                pass

    def _show_settings_layer(self) -> None:
        """显示设置常驻层。"""
        if self._immersive_fullscreen:
            self.set_immersive_fullscreen(False, update=False)
        if self.settings_view is None:
            return
        # 延迟挂载：仅在进入设置页时把大组件树挂回页面
        if self.content_container.content is not None:
            from components.model_controls import ModelToolView
            if (
                isinstance(self.content_container.content, ModelToolView)
                and not getattr(self.content_container.content, "_model_task_active", False)
            ):
                self.content_container.content = None
        self.settings_layer.content = self.settings_view
        self.settings_layer.visible = True
        self.dropzone_wrapper.visible = False
    
    def _hide_settings_layer(self) -> None:
        """隐藏设置常驻层并显示主内容层。"""
        self.settings_layer.visible = False
        # 卸载设置层内容，避免后续任意 page.update 都遍历巨大设置组件树
        self.settings_layer.content = None
        self.dropzone_wrapper.visible = True
    
    def handle_route_change(self, route: str) -> None:
        """处理路由变更。
        
        Args:
            route: 路由路径，如 "/", "/image", "/media", "/image/compress" 等
        
        注意：为了兼容桌面应用，不使用 page.views 栈，
        而是直接更新 content_container 的内容。
        这样可以避免 Flet 路由系统导致的 page 引用丢失问题。
        """
        # 使用保存的页面引用
        page = self._page
        if not page or self._is_closing:
            return
        
        # 防止重复处理相同路由
        if hasattr(self, '_last_route') and self._last_route == route:
            return
        self._last_route = route
        if self._immersive_fullscreen:
            self.set_immersive_fullscreen(False, update=False)
        
        # 新路由到来，递增任务序号，取消之前未执行的打开任务
        self._route_open_ticket += 1
        current_ticket = self._route_open_ticket
        
        # 解析路由
        parts = route.strip("/").split("/") if route.strip("/") else []
        if not parts or parts[0] != "settings":
            self._hide_settings_layer()
        
        # 根据路由路径确定要显示的内容和导航栏选中项
        if not parts or parts[0] == "":
            # 根路径 "/" - 推荐页
            if self.show_recommendations:
                self.content_container.content = self.recommendations_view
                self.navigation_rail.selected_index = 0
                self.show_search_button(update=False)
                # 刷新推荐列表
                if hasattr(self.recommendations_view, 'refresh'):
                    self.recommendations_view.refresh()
            else:
                # 如果不显示推荐页，重定向到图片处理
                self._last_route = None  # 清除记录，允许重定向
                self._safe_go("/image")
                return
        
        elif parts[0] == "image":
            # 图片处理路由
            offset = 0 if self.show_recommendations else -1
            self.navigation_rail.selected_index = 1 + offset
            
            view = self._get_or_create_image_view()
            
            if len(parts) == 1:
                # 只有 "/image"，尝试恢复之前的工具子视图
                if hasattr(view, 'current_sub_view') and view.current_sub_view:
                    # 有之前打开的工具，恢复它
                    self.content_container.content = view.current_sub_view
                    self.hide_search_button(update=False)
                else:
                    # 没有之前打开的工具，显示主视图
                    self.content_container.content = view
                    self.show_search_button(update=False)
            else:
                # 有子路径，如 "/image/compress"
                tool_name = "/".join(parts[1:])
                if hasattr(view, 'open_tool'):
                    self._schedule_route_open(
                        route=route,
                        ticket=current_ticket,
                        loading_title=f"正在打开图片工具: {tool_name}",
                        open_fn=lambda: view.open_tool(tool_name),
                    )
                self.hide_search_button(update=False)
        
        elif parts[0] == "media":
            # 媒体处理路由
            offset = 0 if self.show_recommendations else -1
            self.navigation_rail.selected_index = 2 + offset
            
            view = self._get_or_create_media_view()
            
            if len(parts) == 1:
                # 只有 "/media"，尝试恢复之前的工具子视图
                if hasattr(view, 'current_sub_view') and view.current_sub_view:
                    # 有之前打开的工具，恢复它
                    self.content_container.content = view.current_sub_view
                    self.hide_search_button(update=False)
                else:
                    # 没有之前打开的工具，显示主视图
                    self.content_container.content = view
                    self.show_search_button(update=False)
            else:
                # 有子路径，如 "/media/video_compress"
                sub_view_name = parts[1]
                if hasattr(view, '_open_view'):
                    self._schedule_route_open(
                        route=route,
                        ticket=current_ticket,
                        loading_title=f"正在打开媒体工具: {sub_view_name}",
                        open_fn=lambda: view._open_view(sub_view_name),
                    )
                self.hide_search_button(update=False)
        
        elif parts[0] == "dev":
            # 开发工具路由
            offset = 0 if self.show_recommendations else -1
            self.navigation_rail.selected_index = 3 + offset
            
            view = self._get_or_create_dev_tools_view()
            
            if len(parts) == 1:
                # 只有 "/dev"，尝试恢复之前的工具子视图
                if hasattr(view, 'current_sub_view') and view.current_sub_view:
                    # 有之前打开的工具，恢复它
                    self.content_container.content = view.current_sub_view
                    self.hide_search_button(update=False)
                else:
                    # 没有之前打开的工具，显示主视图
                    self.content_container.content = view
                    self.show_search_button(update=False)
            else:
                # 有子路径，如 "/dev/json_viewer"
                tool_name = "/".join(parts[1:])
                if hasattr(view, 'open_tool'):
                    self._schedule_route_open(
                        route=route,
                        ticket=current_ticket,
                        loading_title=f"正在打开开发工具: {tool_name}",
                        open_fn=lambda: view.open_tool(tool_name),
                    )
                self.hide_search_button(update=False)
        
        elif parts[0] == "others":
            # 其他工具路由
            offset = 0 if self.show_recommendations else -1
            self.navigation_rail.selected_index = 4 + offset
            
            view = self._get_or_create_others_view()
            
            if len(parts) == 1:
                # 只有 "/others"，尝试恢复之前的工具子视图
                if hasattr(view, 'current_sub_view') and view.current_sub_view:
                    # 有之前打开的工具，恢复它
                    self.content_container.content = view.current_sub_view
                    self.hide_search_button(update=False)
                else:
                    # 没有之前打开的工具，显示主视图
                    self.content_container.content = view
                    self.show_search_button(update=False)
            else:
                # 有子路径，如 "/others/weather"
                tool_name = "/".join(parts[1:])
                if hasattr(view, 'open_tool'):
                    self._schedule_route_open(
                        route=route,
                        ticket=current_ticket,
                        loading_title=f"正在打开其他工具: {tool_name}",
                        open_fn=lambda: view.open_tool(tool_name),
                    )
                self.hide_search_button(update=False)

        elif parts[0] == "ai":
            # 本地模型创作中心路由
            offset = 0 if self.show_recommendations else -1
            self.navigation_rail.selected_index = (5 + offset) if self.show_local_ai else None
            view = self._get_or_create_local_ai_view()
            self.content_container.content = view
            self.hide_search_button(update=False)
            pending_text = getattr(self, "_pending_handoff_text", None)
            pending_files = getattr(self, "_pending_handoff_files", None)
            if pending_text is not None or pending_files is not None:
                self._pending_handoff_text = None
                self._pending_handoff_files = None
                if pending_text and hasattr(view, "apply_handoff_text"):
                    view.apply_handoff_text(pending_text)
                if pending_files and hasattr(view, "add_files"):
                    view.add_files(pending_files)

        elif parts[0] == "settings":
            # 设置页面路由（懒加载）
            self.navigation_rail.selected_index = None
            self.hide_search_button(update=False)
            if self.settings_view is None:
                self._schedule_route_open(
                    route=route,
                    ticket=current_ticket,
                    loading_title="正在打开设置...",
                    open_fn=self._open_settings_view,
                )
            else:
                self._show_settings_layer()
        
        else:
            # 未知路由，重定向到首页
            self._last_route = None  # 清除记录，允许重定向
            if self.show_recommendations:
                self._safe_go("/")
            else:
                self._safe_go("/image")
            return
        
        # 更新页面
        page.update()
    
    def _on_navigation_change(self, e: ft.ControlEvent) -> None:
        """导航变更事件处理（使用路由系统）。
        
        Args:
            e: 控件事件对象
        """
        selected_index: int = e.control.selected_index
        
        # 使用保存的页面引用
        page = self._page
        if not page:
            return
        
        # 如果当前在设置页，先立即卸载设置层的巨大控件树，
        # 避免 Flet 自动 page.update() 时序列化整棵设置树导致卡顿
        if self.settings_layer.visible:
            self._hide_settings_layer()
        
        # 如果没有显示推荐页面，所有索引需要偏移
        offset = 0 if self.show_recommendations else -1
        
        # 根据选中的索引导航到对应路由
        if selected_index == 0 and self.show_recommendations:
            # 推荐页
            self._safe_go("/")
        elif selected_index == 1 + offset:
            # 图片处理
            self._safe_go("/image")
        elif selected_index == 2 + offset:
            # 媒体处理
            self._safe_go("/media")
        elif selected_index == 3 + offset:
            # 开发工具
            self._safe_go("/dev")
        elif selected_index == 4 + offset:
            # 其他工具
            self._safe_go("/others")
        elif self.show_local_ai and selected_index == 5 + offset:
            # 本地模型
            self._safe_go("/ai")
    
    def _open_tool_by_id(self, tool_id: str) -> None:
        """根据工具ID打开工具（使用路由导航）。
        
        Args:
            tool_id: 工具ID，格式如 "image.compress", "audio.format"
        """
        # 解析工具ID（使用次数由对应分类视图打开工具时统一记录，避免重复写配置）
        parts = tool_id.split(".")
        if len(parts) < 2:
            return
        
        category = parts[0]
        tool_name = ".".join(parts[1:])  # 支持多级，如 "puzzle.merge"
        
        # 使用保存的页面引用
        page = self._page
        if not page:
            return
        
        # 保存待处理的文件（如果有）
        if hasattr(page, '_pending_drop_files'):
            # 待处理文件会在路由处理时被对应视图处理
            pass
        
        # 根据分类构建路由路径
        if category == "image":
            self._safe_go(f"/image/{tool_name}")
        elif category == "audio":
            # 音频工具映射到媒体视图的子路径
            audio_tool_map = {
                "format": "audio_format",
                "compress": "audio_compress",
                "speed": "audio_speed",
                "vocal_extraction": "vocal_extraction",
                "to_text": "audio_to_text",
                "edit": "audio_edit",
                "effects": "audio_effects",
                "split_track": "audio_split",
            }
            sub_view = audio_tool_map.get(tool_name, tool_name)
            self._safe_go(f"/media/{sub_view}")
        elif category == "video":
            # 视频工具映射到媒体视图的子路径
            video_tool_map = {
                "compress": "video_compress",
                "convert": "video_convert",
                "extract_audio": "video_extract_audio",
                "repair": "video_repair",
                "speed": "video_speed",
                "vocal_separation": "video_vocal_separation",
                "watermark": "video_watermark",
                "enhance": "video_enhance",
                "interpolation": "video_interpolation",
                "subtitle": "video_subtitle",
                "subtitle_remove": "subtitle_remove",
                "depth": "video_depth",
                "silence_remove": "silence_remove",
                "trim_merge": "video_trim_merge",
                "to_gif": "video_to_gif",
                "media_info": "media_info",
                "subtitle_tool": "subtitle_tool",
                "transform": "video_transform",
                "bgm_mix": "video_bgm_mix",
                "contact_sheet": "video_contact_sheet",
                "compose_fx": "video_compose_fx",
            }
            sub_view = video_tool_map.get(tool_name, tool_name)
            self._safe_go(f"/media/{sub_view}")
        elif category == "dev":
            self._safe_go(f"/dev/{tool_name}")
        elif category == "others":
            self._safe_go(f"/others/{tool_name}")
        elif category == "ai":
            self._safe_go("/ai")

    def open_tool_with_payload(self, tool_id: str, *, text: Optional[str] = None, files: Optional[list] = None) -> None:
        """打开目标工具并自动注入文本或文件（供剪贴板智能路由与跨工具一键流转使用）。"""
        self._pending_handoff_text = text
        self._pending_handoff_files = files
        self._last_route = None
        self._open_tool_by_id(tool_id)
    
    def apply_tool_display_mode(self, mode: str) -> None:
        """切换全部分类页的工具展示模式（'grid' 卡片网格 | 'list' 紧凑列表）并立即生效。"""
        from components.workspace_ui import apply_tool_display_mode_to_tree, set_tool_display_mode
        eff_mode = "list" if mode == "list" else "grid"
        set_tool_display_mode(eff_mode)
        self.config_service.set_config_value("tool_display_mode", eff_mode)
        if getattr(self, "title_bar", None) is not None and hasattr(self.title_bar, "sync_view_mode_icon"):
            self.title_bar.sync_view_mode_icon(eff_mode)
        if getattr(self, "content_container", None) is not None:
            mounted = list(getattr(self.content_container, "_mounted_views", {}).values())
            for view in mounted:
                apply_tool_display_mode_to_tree(view, eff_mode)
            active = getattr(self.content_container, "content", None)
            if active is not None and active not in mounted:
                apply_tool_display_mode_to_tree(active, eff_mode)
            self.content_container.refresh_mounted_views()
        try:
            self._page.update()
        except Exception:
            pass

    def _open_search(self, e: ft.ControlEvent = None) -> None:
        """打开搜索对话框。"""
        # 从全局注册表获取工具并转换为ToolInfo
        tools_metadata = get_all_tools()
        tools = [
            ToolInfo(
                name="本地大模型",
                description="官方 GGUF 对话推理、深度思考、多模态看图 OCR、极速文生图与模型市场",
                category="本地模型",
                keywords=[
                    "大模型", "本地模型", "ai", "llm", "gguf", "llama", "llama.cpp",
                    "qwen", "deepseek", "minicpm", "文生图", "图生图", "多模态", "看图", "ocr",
                ],
                icon=ft.Icons.AUTO_AWESOME,
                on_click=lambda: self._safe_go("/ai"),
            )
        ]
        for metadata in tools_metadata:
            if sys.platform != "win32" and metadata.tool_id == "others.windows_update":
                continue
            # 获取图标对象
            icon = getattr(ft.Icons, metadata.icon, ft.Icons.HELP_OUTLINE)
            
            tool_info = ToolInfo(
                name=metadata.name,
                description=metadata.description,
                category=metadata.category,
                keywords=metadata.keywords,
                icon=icon,
                on_click=lambda tid=metadata.tool_id: self._open_tool_by_id(tid),
            )
            tools.append(tool_info)
        
        search_dialog = ToolSearchDialog(self._page, tools, self.config_service)
        self._active_search_dialog = search_dialog
        self._page.show_dialog(search_dialog)

    def _navigate_back_current_tool(self) -> bool:
        """从当前打开的子工具返回上一级分类页（供 ⌘[ / Alt+← 调用）。"""
        active = self.content_container.content if self.content_container else None
        if active is not None and not getattr(active, "_keep_mounted", False):
            for fn_name in ("_on_back_click", "on_back"):
                fn = getattr(active, fn_name, None)
                if callable(fn):
                    try:
                        fn()
                        return True
                    except TypeError:
                        try:
                            fn(None)
                            return True
                        except Exception:
                            pass
        return False

    def _on_keyboard(self, e: ft.KeyboardEvent) -> None:
        """键盘事件处理。"""
        # 若全局搜索面板已打开，优先响应 ↑ / ↓ / Escape 导航
        if getattr(self, "_active_search_dialog", None) is not None:
            if self._active_search_dialog.handle_key_event(e):
                return

        # 若当前打开的工具视图支持实时键盘接管（如远程连接 VNC/SSH 全屏与快捷键直通），优先交给工具处理
        settings_layer = getattr(self, "settings_layer", None)
        content_container = getattr(self, "content_container", None)
        if not getattr(settings_layer, "visible", False) and content_container is not None:
            active = content_container.content
            target = getattr(active, "current_sub_view", None) or active
            handler = getattr(target, "handle_key_event", None)
            if callable(handler):
                try:
                    if handler(e):
                        return
                except Exception:
                    pass

        # Windows/Linux 使用 Ctrl+K，macOS 使用 ⌘K。
        if e.key.upper() == "K" and (e.ctrl or e.meta) and not e.shift and not e.alt:
            self._open_search()
            return

        # 子工具一键返回分类页：macOS ⌘[ 或 Windows/Linux Alt+Arrow Left
        if (e.meta and e.key == "[" and not e.shift and not e.alt) or (
            e.alt and (e.key or "").lower() in ("arrow left", "left") and not e.ctrl and not e.meta
        ):
            if self._navigate_back_current_tool():
                return
        # 应用内剪贴板历史快捷键兜底（Linux 或系统热键未激活时依然可用）
        if self.config_service.get_config_value("clipboard_hotkey_enabled", True):
            cb_cfg = self.config_service.get_config_value(
                "clipboard_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "V"}
            )
            want_key = str(cb_cfg.get("key", "V")).upper()
            want_ctrl = bool(cb_cfg.get("ctrl", True))
            want_alt = bool(cb_cfg.get("alt", False))
            want_shift = bool(cb_cfg.get("shift", True))
            if (
                e.key.upper() == want_key
                and bool(e.ctrl) == want_ctrl
                and bool(e.alt) == want_alt
                and bool(e.shift) == want_shift
            ):
                gh = getattr(self, "global_hotkey_service", None)
                # 如果全局原生热键监听未运行，直接走应用内快选弹窗（避免重复弹出）
                if gh is None or not getattr(gh, "is_running", False):
                    self.open_clipboard_quick_picker()
                    return

        # 应用内随手记事本快捷键兜底（Linux 或系统热键未激活时直达记事本）
        if self.config_service.get_config_value("notepad_hotkey_enabled", True):
            np_cfg = self.config_service.get_config_value(
                "notepad_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "N"}
            )
            want_np_key = str(np_cfg.get("key", "N")).upper()
            if (
                e.key.upper() == want_np_key
                and bool(e.ctrl) == bool(np_cfg.get("ctrl", True))
                and bool(e.alt) == bool(np_cfg.get("alt", False))
                and bool(e.shift) == bool(np_cfg.get("shift", True))
            ):
                gh = getattr(self, "global_hotkey_service", None)
                if gh is None or not getattr(gh, "is_running", False):
                    self._open_tool_by_id("others.notepad")
                    return

    def open_clipboard_quick_picker(self) -> None:
        """打开应用内类 Win+V 剪贴板历史快速选择弹窗（支持搜索、单击复制与直达工具）。"""
        from services.platform_productivity_service import ClipboardHistoryService

        svc = getattr(self, "clipboard_history_service", None) or getattr(self._page, "_clipboard_history_service", None)
        if svc is None:
            svc = ClipboardHistoryService(self.config_service)
            self.clipboard_history_service = svc
            self._page._clipboard_history_service = svc

        try:
            svc.capture_system_clipboard_once()
        except Exception:
            pass

        list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, height=340)
        search_tf = workspace_text_field(
            hint_text="搜索剪贴板（文字或图片）…",
            dense=True,
            autofocus=True,
            prefix_icon=ft.Icons.SEARCH,
        )

        dlg: Optional[ft.AlertDialog] = None

        def _pick_item(item: dict) -> None:
            svc.copy_entry_and_mark(item)
            if dlg is not None:
                self._page.pop_dialog()
            label = "图片已复制到剪贴板" if item.get("kind") == "image" else "文本已复制到剪贴板"
            self._page.show_dialog(ft.SnackBar(ft.Text(label), duration=1500))

        def _open_full(e=None) -> None:
            if dlg is not None:
                self._page.pop_dialog()
            self._open_tool_by_id("others.clipboard_history")

        def _render(query: str = "") -> None:
            entries = svc.list_entries(query)[:40]
            list_col.controls.clear()
            for idx, it in enumerate(entries):
                badge = "★" if it.get("pinned") else (str(idx + 1) if idx < 9 else "·")
                is_img = it.get("kind") == "image"
                sub_meta = (
                    it["created_at"][5:16]
                    if is_img
                    else f"{it['created_at'][5:16]} · {len(it.get('content', ''))} 字"
                )
                row_items: list[ft.Control] = [
                    ft.Container(
                        width=24,
                        height=24,
                        alignment=ft.Alignment.CENTER,
                        border_radius=5,
                        bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.AMBER if it.get("pinned") else ft.Colors.ON_SURFACE),
                        content=ft.Text(badge, size=11, weight=ft.FontWeight.W_600),
                    ),
                ]
                if is_img and it.get("thumb_path") and Path(it["thumb_path"]).is_file():
                    row_items.append(
                        ft.Image(src=it["thumb_path"], width=48, height=34, fit=ft.BoxFit.COVER, border_radius=5)
                    )
                row_items.append(
                    ft.Column(
                        controls=[
                            ft.Text(it["preview"], max_lines=2, overflow=ft.TextOverflow.ELLIPSIS, size=12),
                            ft.Text(sub_meta, size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        expand=True,
                        spacing=2,
                    )
                )
                list_col.controls.append(
                    ft.Container(
                        padding=10,
                        border_radius=8,
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.14, ft.Colors.ON_SURFACE)),
                        ink=True,
                        on_click=lambda e, item=it: _pick_item(item),
                        content=ft.Row(
                            controls=row_items,
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            if not entries:
                list_col.controls.append(
                    ft.Text("暂无剪贴板历史，复制文字或截图即可自动收录", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
                )
            try:
                self._page.update()
            except Exception:
                pass

        search_tf.on_change = lambda e: _render(search_tf.value or "")
        _render("")

        dlg = ft.AlertDialog(
            title=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CONTENT_PASTE_GO, size=20),
                    ft.Text("剪贴板历史", size=16, weight=ft.FontWeight.W_600, expand=True),
                    ft.TextButton("完整管理 ↗", on_click=_open_full),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Container(
                width=460,
                content=ft.Column([search_tf, list_col], spacing=10, tight=True),
            ),
            actions=[ft.TextButton("关闭", on_click=lambda e: self._page.pop_dialog())],
        )
        self._page.show_dialog(dlg)
    
    def show_search_button(self, update: bool = True) -> None:
        """显示搜索按钮（局部更新避免触发整页 diff）。"""
        if self.search_entry:
            if self.search_entry.visible is True:
                return
            self.search_entry.visible = True
            if update and self._page:
                try:
                    self.search_entry.update()
                except Exception:
                    self._page.update()
    
    def hide_search_button(self, update: bool = True) -> None:
        """隐藏搜索按钮（局部更新避免触发整页 diff）。"""
        if self.search_entry:
            if self.search_entry.visible is False:
                return
            self.search_entry.visible = False
            if update and self._page:
                try:
                    self.search_entry.update()
                except Exception:
                    self._page.update()
    
    def navigate_to_screen_record(self) -> None:
        """导航到屏幕录制工具（供全局热键调用，使用路由）。"""
        try:
            # 使用保存的页面引用
            page = self._page
            if page:
                self._safe_go("/media/screen_record")
        except Exception as ex:
            from utils import logger
            logger.error(f"导航到屏幕录制失败: {ex}")
    
    def update_recommendations_visibility(self, show: bool) -> None:
        """更新推荐工具页面的显示状态（使用路由系统）。"""
        if self.show_recommendations == show:
            return
        page = self._page
        if not page:
            return
        current_route = page.route or ""
        self.show_recommendations = show
        self.navigation_rail.destinations = self._build_nav_destinations()

        if not show and (not current_route or current_route == "/"):
            self._safe_go("/image")
        elif (
            show
            and not current_route.startswith("/image")
            and not current_route.startswith("/media")
            and not current_route.startswith("/dev")
            and not current_route.startswith("/others")
            and not current_route.startswith("/ai")
            and not current_route.startswith("/settings")
        ):
            self._safe_go("/")
        else:
            self._last_route = None
            self.handle_route_change(current_route)

    def update_local_ai_visibility(self, show: bool) -> None:
        """更新左侧导航栏「本地模型」入口的显示状态。"""
        if self.show_local_ai == show:
            return
        page = self._page
        if not page:
            return
        current_route = page.route or ""
        self.show_local_ai = show
        self.navigation_rail.destinations = self._build_nav_destinations()

        if not show and current_route.startswith("/ai"):
            self._safe_go("/" if self.show_recommendations else "/image")
        else:
            self._last_route = None
            self.handle_route_change(current_route)
    
    def _switch_content_with_animation(self, new_content):
        """带动画切换内容
        
        Args:
            new_content: 新的内容控件
        """
        # 淡出当前内容
        self.content_container.opacity = 0
        self._page.update()
        
        # 使用异步任务实现非阻塞动画
        async def switch_content():
            import asyncio
            await asyncio.sleep(0.15)  # 等待淡出动画完成
            self.content_container.content = new_content
            await asyncio.sleep(0.05)  # 短暂延迟
            self.content_container.opacity = 1.0
            self._page.update()
        
        self._page.run_task(switch_content)
    
    
    def _open_settings(self, e: ft.ControlEvent) -> None:
        """打开设置视图（使用路由导航）。
        
        Args:
            e: 控件事件对象
        """
        page = self._page
        if page:
            self._safe_go("/settings")

    def _check_update_on_startup(self) -> None:
        """启动时在后台检测更新。"""
        async def delayed_check():
            import asyncio
            await asyncio.sleep(2)
            try:
                from utils import logger
                logger.info("[Update] 开始检查更新...")
                
                update_service = UpdateService()
                update_info = await asyncio.to_thread(update_service.check_update)
                
                logger.info(f"[Update] 检查结果: {update_info.status.value}")
                
                # 只在有新版本时提示
                if update_info.status == UpdateStatus.UPDATE_AVAILABLE:
                    logger.info(f"[Update] 发现新版本: {update_info.latest_version}")
                    # 在主线程中显示更新对话框
                    self._show_update_dialog(update_info)
                elif update_info.status == UpdateStatus.ERROR:
                    logger.warning(f"[Update] 检查更新失败: {update_info.error_message}")
            except Exception as e:
                # 记录错误但不打扰用户
                from utils import logger
                logger.error(f"[Update] 检查更新时发生异常: {e}", exc_info=True)
        
        self._page.run_task(delayed_check)
    
    def _show_update_dialog(self, update_info) -> None:
        """显示更新提示对话框（带自动更新功能）。
        
        Args:
            update_info: 更新信息对象
        """
        from services.auto_updater import AutoUpdater
        import time
        
        # 检查是否跳过了这个版本
        skipped_version = self.config_service.get_config_value("skipped_version", "")
        if skipped_version == update_info.latest_version:
            return  # 用户已选择跳过此版本
        
        # 完整保留更新日志内容，在可滚动容器中展示
        release_notes = (update_info.release_notes or "").strip() or "暂无更新说明"
        
        # 创建进度条
        progress_bar = ft.ProgressBar(value=0, visible=False)
        progress_text = ft.Text("", size=12, visible=False)
        
        # 创建按钮
        auto_update_btn = ft.Button(
            content="立即更新",
            icon=ft.Icons.SYSTEM_UPDATE,
        )
        
        manual_download_btn = ft.OutlinedButton(
            content="手动下载",
            icon=ft.Icons.OPEN_IN_BROWSER,
        )
        
        skip_btn = ft.TextButton(
            content="跳过此版本",
        )
        
        later_btn = ft.TextButton(
            content="稍后提醒",
        )
        
        # 创建对话框（单层 ListView 保障完整日志流畅滚动）
        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text(f"发现新版本 {update_info.latest_version}"),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        ft.Text(
                            f"当前版本: {get_full_version_string()}  →  最新版本: {update_info.latest_version}",
                            size=14,
                            weight=ft.FontWeight.W_500,
                        ),
                        ft.Container(height=6),
                        ft.Text("更新内容:", size=13, weight=ft.FontWeight.W_500),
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
                            border_radius=8,
                            width=540,
                            height=360,
                        ),
                        ft.Container(height=6),
                        progress_bar,
                        progress_text,
                    ],
                    spacing=4,
                    tight=True,
                ),
                width=540,
            ),
            actions=[
                auto_update_btn,
                manual_download_btn,
                skip_btn,
                later_btn,
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        
        # 定义按钮事件处理
        def on_auto_update(e):
            """自动更新"""
            import sys as _sys
            from utils import is_admin, request_admin_restart

            # macOS: 更新脚本通过 osascript 自行提权，无需预先检查管理员
            # Windows: 需要 UAC 提权
            if _sys.platform != "darwin" and not is_admin():
                admin_dialog = ft.AlertDialog(
                    modal=True,
                    title=ft.Text("需要管理员权限"),
                    content=ft.Column(
                        controls=[
                            ft.Text("自动更新需要管理员权限才能正确替换程序文件。"),
                            ft.Text(""),
                            ft.Text("请选择：", weight=ft.FontWeight.W_500),
                            ft.Text("• 点击「以管理员身份重启」自动提权重启"),
                            ft.Text("• 或手动右键程序 → 以管理员身份运行"),
                        ],
                        tight=True,
                        spacing=4,
                    ),
                    actions=[
                        ft.FilledButton(
                            "以管理员身份重启",
                            icon=ft.Icons.ADMIN_PANEL_SETTINGS,
                            on_click=lambda _: request_admin_restart(),
                        ),
                        ft.TextButton(
                            "取消",
                            on_click=lambda _: self._page.pop_dialog(),
                        ),
                    ],
                    actions_alignment=ft.MainAxisAlignment.END,
                )
                self._page.show_dialog(admin_dialog)
                return
            
            auto_update_btn.disabled = True
            manual_download_btn.disabled = True
            skip_btn.disabled = True
            later_btn.disabled = True
            
            progress_bar.visible = True
            progress_text.visible = True
            progress_text.value = "正在下载更新..."
            self._page.update()
            
            async def update_task():
                try:
                    import asyncio
                    from utils import logger
                    
                    updater = AutoUpdater()
                    
                    def progress_callback(downloaded: int, total: int):
                        if total > 0:
                            progress = downloaded / total
                            async def _update_dl_progress():
                                progress_bar.value = progress
                                downloaded_mb = downloaded / 1024 / 1024
                                total_mb = total / 1024 / 1024
                                progress_text.value = f"下载中: {downloaded_mb:.1f}MB / {total_mb:.1f}MB ({progress*100:.0f}%)"
                                self._page.update()
                            try:
                                self._page.run_task(_update_dl_progress)
                            except Exception:
                                pass
                    
                    download_path = await updater.download_update(update_info.download_url, progress_callback)
                    
                    progress_text.value = "正在解压更新..."
                    progress_bar.value = None
                    self._page.update()
                    
                    extract_dir = await asyncio.to_thread(updater.extract_update, download_path)
                    
                    progress_text.value = "正在应用更新，应用即将重启..."
                    self._page.update()
                    
                    await asyncio.sleep(1)
                    
                    # 定义优雅退出回调
                    def exit_callback():
                        """使用标题栏的关闭方法优雅退出"""
                        try:
                            # 使用当前视图的标题栏关闭方法（force=True 强制退出，不最小化到托盘）
                            if hasattr(self, 'title_bar') and self.title_bar:
                                self.title_bar._close_window(None, force=True)
                            else:
                                # 后备：直接关闭窗口
                                self._page.window.close()
                        except Exception as e:
                            logger.warning(f"优雅退出失败: {e}")
                            # 如果失败，让 apply_update 使用强制退出
                            raise
                    
                    await asyncio.to_thread(updater.apply_update, extract_dir, exit_callback)
                    
                except Exception as ex:
                    logger.error(f"自动更新失败: {ex}")
                    auto_update_btn.disabled = False
                    manual_download_btn.disabled = False
                    skip_btn.disabled = False
                    later_btn.disabled = False
                    progress_bar.visible = False
                    progress_text.value = f"更新失败: {str(ex)}"
                    progress_text.color = ft.Colors.RED
                    progress_text.visible = True
                    self._page.update()
            
            self._page.run_task(update_task)
        
        def on_manual_download(e):
            """手动下载 - 显示下载选项"""
            self._page.pop_dialog()
            
            # 显示下载选项对话框
            download_dialog = ft.AlertDialog(
                modal=True,
                title=ft.Text("选择下载方式"),
                content=ft.Text("请选择合适的下载渠道"),
                actions=[
                    ft.FilledButton(
                        "国内镜像（推荐）",
                        icon=ft.Icons.ROCKET_LAUNCH,
                        on_click=lambda _: self._open_china_download(update_info, download_dialog),
                    ),
                    ft.OutlinedButton(
                        "GitHub Release",
                        icon=ft.Icons.DOWNLOAD,
                        on_click=lambda _: self._open_github_download(download_dialog),
                    ),
                    ft.TextButton(
                        "取消",
                        on_click=lambda _: self._close_download_dialog(download_dialog),
                    ),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            
            self._page.show_dialog(download_dialog)
        
        def on_skip(e):
            """跳过此版本"""
            self.config_service.set_config_value("skipped_version", update_info.latest_version)
            self._page.pop_dialog()
        
        def on_later(e):
            """稍后提醒"""
            self._page.pop_dialog()
        
        auto_update_btn.on_click = on_auto_update
        manual_download_btn.on_click = on_manual_download
        skip_btn.on_click = on_skip
        later_btn.on_click = on_later
        
        self._page.show_dialog(dialog)
    
    def _open_china_download(self, update_info, dialog):
        """打开国内镜像下载"""
        self._page.pop_dialog()
        
        version = update_info.latest_version
        if not version.startswith('v'):
            version = f'v{version}'
        url = f"{DOWNLOAD_URL_CHINA}/{version}"
        webbrowser.open(url)
    
    def _open_github_download(self, dialog):
        """打开GitHub下载"""
        self._page.pop_dialog()
        webbrowser.open(DOWNLOAD_URL_GITHUB)
    
    def _close_download_dialog(self, dialog):
        """关闭下载对话框"""
        self._page.pop_dialog()
    
    def _apply_bg_opacity_from_config(self) -> None:
        """根据配置更新标题栏、导航栏、内容区的透明度。"""
        has_bg = hasattr(self, '_bg_wrapper')
        cs = self.config_service

        if has_bg:
            if cs.get_config_value("bg_titlebar_transparent", True):
                t_op = cs.get_config_value("bg_titlebar_opacity", 0.55)
            else:
                t_op = 0.95
            self.title_bar.bgcolor = ft.Colors.with_opacity(
                t_op, ft.Colors.SURFACE_CONTAINER_LOW
            )

            if cs.get_config_value("bg_navbar_transparent", True):
                n_op = cs.get_config_value("bg_navbar_opacity", 0.25)
            else:
                n_op = 1.0
            self.navigation_container.bgcolor = ft.Colors.with_opacity(
                n_op, ft.Colors.SURFACE
            )

            if cs.get_config_value("bg_content_transparent", True):
                c_op = cs.get_config_value("bg_content_opacity", 0.10)
            else:
                c_op = 1.0
            self.content_bg.bgcolor = ft.Colors.with_opacity(
                c_op, ft.Colors.SURFACE
            )
        else:
            self.title_bar.bgcolor = ft.Colors.with_opacity(
                0.95, ft.Colors.SURFACE_CONTAINER_LOW
            )
            self.navigation_container.bgcolor = ft.Colors.with_opacity(
                1.0, ft.Colors.SURFACE
            )
            self.content_bg.bgcolor = None

    def apply_background(self, image_path: Optional[str], fit_mode: Optional[str], *, update: bool = True) -> None:
        """应用背景图片到主界面。

        使用 Container + DecorationImage 作为背景层，覆盖整个窗口
        （包括标题栏和导航栏），各层通过半透明 bgcolor 让背景透出。

        Args:
            image_path: 背景图片路径，None表示清除背景
            fit_mode: 图片适应模式 (cover, contain, fill, none)
        """
        if image_path:
            fit_map = {
                "cover": ft.BoxFit.COVER,
                "contain": ft.BoxFit.CONTAIN,
                "fill": ft.BoxFit.FILL,
                "none": ft.BoxFit.NONE,
            }
            fit = fit_map.get(fit_mode, ft.BoxFit.COVER)

            if not hasattr(self, '_bg_wrapper'):
                self._original_controls = list(self.controls)

                self._bg_decoration = ft.DecorationImage(
                    src=image_path,
                    fit=fit,
                    opacity=0.20,
                )

                # 用一个 Container 包裹全部原始内容，Container 自带背景图
                self._bg_wrapper = ft.Container(
                    content=ft.Column(
                        controls=self._original_controls,
                        spacing=0,
                        expand=True,
                    ),
                    image=self._bg_decoration,
                    expand=True,
                    padding=0,
                )

                self.controls = [self._bg_wrapper]
                self._apply_bg_opacity_from_config()
                if self._page and update:
                    self._page.update()
            else:
                self._bg_decoration.src = image_path
                self._bg_decoration.fit = fit
                self._apply_bg_opacity_from_config()
                if self._page and update:
                    self._page.update()
        else:
            if hasattr(self, '_bg_wrapper') and hasattr(self, '_original_controls'):
                self.controls = self._original_controls

                delattr(self, '_bg_wrapper')
                delattr(self, '_bg_decoration')
                delattr(self, '_original_controls')

                self._apply_bg_opacity_from_config()
                if self._page and update:
                    self._page.update()
