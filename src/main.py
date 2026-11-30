# -*- coding: utf-8 -*-
"""MTools应用程序入口。

多功能桌面应用程序，集成了图片处理、音视频处理、编码转换、代码格式化等功能。
遵循Material Design设计原则，使用Flet框架开发。

还未优化...
"""

# 补丁，请勿删除
from utils import patch  # noqa: F401
import sys
import threading
import flet as ft

from constants import (
    APP_TITLE,
    APP_VERSION,
    OFFICIAL_QQ_GROUP,
    BACKGROUND_COLOR,
    BORDER_RADIUS_MEDIUM,
    CARD_BACKGROUND,
    DARK_BACKGROUND_COLOR,
    DARK_CARD_BACKGROUND,
    PADDING_SMALL,
    PRIMARY_COLOR,
    WINDOW_HEIGHT,
    WINDOW_WIDTH,
)
from services import ConfigService, GlobalHotkeyService, McpServerService
from views.main_view import MainView
from utils import logger
from components.app_theme import build_app_theme


def main(page: ft.Page) -> None:
    """应用主入口函数。
    
    配置页面属性并初始化主视图，使用路由系统管理页面导航。
    
    Args:
        page: Flet页面对象
    """
    # 加载配置
    config_service = ConfigService()
    
    # 初始化日志系统 - 根据配置决定是否启用文件日志
    save_logs = config_service.get_config_value("save_logs", False)
    if save_logs:
        logger.enable_file_logging()

    # 输出 patch.py 在启动早期收集的诊断信息（DLL 路径、预加载结果等）
    from utils.patch import _patch_diagnostics
    if _patch_diagnostics:
        for _msg in _patch_diagnostics:
            logger.debug("[patch] %s", _msg)
    
    saved_font = config_service.get_config_value("font_family", "System")
    saved_theme_color = config_service.get_config_value("theme_color", PRIMARY_COLOR)
    saved_theme_mode = config_service.get_config_value("theme_mode", "system")
    _is_macos = sys.platform == "darwin"

    # 配置页面属性
    page.title = APP_TITLE
    
    # 隐藏系统标题栏
    page.window.title_bar_hidden = True
    if _is_macos:
        # macOS: 保留原生交通灯按钮，外观更一致
        page.window.title_bar_buttons_hidden = False
    else:
        page.window.title_bar_buttons_hidden = True
    
    # 设置窗口最小大小
    page.window.min_width = WINDOW_WIDTH
    page.window.min_height = WINDOW_HEIGHT
    
    if _is_macos:
        # macOS 由系统 NSWindow 自动记忆窗口位置和大小，不手动干预
        page.window.width = WINDOW_WIDTH
        page.window.height = WINDOW_HEIGHT
    else:
        saved_left = config_service.get_config_value("window_left")
        saved_top = config_service.get_config_value("window_top")
        saved_width = config_service.get_config_value("window_width")
        saved_height = config_service.get_config_value("window_height")
        saved_maximized = config_service.get_config_value("window_maximized", False)

        page.window.width = saved_width if saved_width is not None else WINDOW_WIDTH
        page.window.height = saved_height if saved_height is not None else WINDOW_HEIGHT

        if saved_left is not None and saved_top is not None:
            page.window.left = saved_left
            page.window.top = saved_top

        if saved_maximized:
            page.window.maximized = True
    
    # 强调色保留用户选择，深浅主题的表面层次保持中性。
    page.theme = build_app_theme(saved_theme_color, saved_font)
    page.dark_theme = build_app_theme(saved_theme_color, saved_font, dark=True)

    # 应用用户设置的主题模式
    if saved_theme_mode == "light":
        page.theme_mode = ft.ThemeMode.LIGHT
    elif saved_theme_mode == "dark":
        page.theme_mode = ft.ThemeMode.DARK
    else:  # system 或其他
        page.theme_mode = ft.ThemeMode.SYSTEM
    
    # 设置页面布局
    page.padding = 0
    page.spacing = 0
    
    # 创建主视图实例（但不直接添加到页面）
    main_view: MainView = MainView(page)
    
    # 保存主视图引用到page，供路由处理器使用
    page._main_view_instance = main_view
    
    # 将主视图添加到页面（不使用 page.views，避免 page 引用丢失）
    page.add(main_view)
    
    # 设置路由变更处理器（仅用于管理内容切换逻辑）
    def route_change(e):
        """处理路由变更事件。"""
        if main_view._is_closing:
            return
        try:
            main_view.handle_route_change(page.route)
        except RuntimeError:
            pass  # Session closed
    
    page.on_route_change = route_change
    
    # 启动全局热键服务
    global_hotkey_service = GlobalHotkeyService(config_service, page)
    main_view.global_hotkey_service = global_hotkey_service  # 保存引用
    global_hotkey_service.start()

    # 启动内置 MCP 服务（若已在设置中启用）
    mcp_server_service = McpServerService(config_service)
    main_view.mcp_server_service = mcp_server_service
    if config_service.get_config_value("mcp_enabled", False):
        ok, msg = mcp_server_service.start()
        if ok:
            logger.info(msg)
        else:
            logger.warning("MCP 服务启动失败: %s", msg)
    
    # 导航到初始路由（根据配置决定显示推荐页还是图片处理页）
    show_recommendations = config_service.get_config_value("show_recommendations_page", True)
    initial_route = "/" if show_recommendations else "/image"
    
    async def push_initial_route():
        await page.push_route(initial_route)
    
    page.run_task(push_initial_route)
    
    # 应用窗口透明度（在首次路由后应用）
    if hasattr(main_view, '_pending_opacity'):
        page.window.opacity = main_view._pending_opacity
        page.update()
    
    # 应用背景图片（如果有配置）
    if hasattr(main_view, '_pending_bg_image') and main_view._pending_bg_image:
        main_view.apply_background(main_view._pending_bg_image, main_view._pending_bg_fit)
    
    # 启动时检查更新，方法留存
    # auto_check = config_service.get_config_value("auto_check_update", True)
    # if auto_check:
    #     _check_update_on_startup(page, config_service)

    # 清理残留的开机自启动注册表项和配置（功能已禁用）
    _cleanup_auto_start_registry()
    if config_service.get_config_value("auto_start", False):
        config_service.set_config_value("auto_start", False)

    # 首次使用或版本更新后提示官方群。同一版本只提示一次，
    # 这次就不叠加快捷方式 / Applications 弹窗。
    if _should_show_official_group(config_service):
        _show_official_group_notice(page, config_service)
    else:
        _check_desktop_shortcut(page, config_service)
        _check_macos_applications(page, config_service)

    def on_window_event(e):
        if _is_macos:
            main_view.title_bar.handle_mac_window_event(e.type)
        if not _is_macos:
            if e.type == ft.WindowEventType.MOVED:
                if not page.window.maximized:
                    if page.window.left is not None and page.window.top is not None:
                        config_service.set_config_value("window_left", page.window.left)
                        config_service.set_config_value("window_top", page.window.top)
            elif e.type == ft.WindowEventType.RESIZED:
                config_service.set_config_value("window_maximized", page.window.maximized)
                if not page.window.maximized:
                    if page.window.width is not None and page.window.height is not None:
                        config_service.set_config_value("window_width", page.window.width)
                        config_service.set_config_value("window_height", page.window.height)

        if e.type in (ft.WindowEventType.FOCUS, ft.WindowEventType.BLUR):
            try:
                if hasattr(main_view, 'title_bar') and main_view.title_bar:
                    main_view.title_bar.set_window_focused(e.type == ft.WindowEventType.FOCUS)
            except Exception:
                pass

    page.window.on_event = on_window_event
    
def _check_update_on_startup(page: ft.Page, config_service: ConfigService) -> None:
    """启动时检查更新。
    
    Args:
        page: Flet页面对象
        config_service: 配置服务实例
    """
    import threading
    from services import UpdateService, UpdateStatus
    from utils.file_utils import is_packaged_app
    
    # 开发环境跳过自动更新检查
    if not is_packaged_app():
        logger.debug("开发环境，跳过自动更新检查")
        return
    
    def check_update_task():
        try:
            # 等待界面完全加载
            import time
            time.sleep(2)
            
            update_service = UpdateService()
            update_info = update_service.check_update()
            
            # 只在有新版本时提示
            if update_info.status == UpdateStatus.UPDATE_AVAILABLE:
                # 检查是否跳过了这个版本
                skipped_version = config_service.get_config_value("skipped_version", "")
                if skipped_version == update_info.latest_version:
                    logger.info(f"跳过版本 {update_info.latest_version} 的更新提示")
                    return
                
                # 在主线程中显示提示
                def show_update_snackbar():
                    snackbar = ft.SnackBar(
                        content=ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.NEW_RELEASES, color=ft.Colors.ORANGE),
                                ft.Text(f"发现新版本 {update_info.latest_version}"),
                            ],
                            spacing=10,
                        ),
                        action=ft.SnackBarAction(label="查看", text_color=ft.Colors.ORANGE),
                        on_action=lambda _: _show_startup_update_dialog(page, config_service, update_info),
                        duration=3000,  # 3秒
                    )
                    page.show_dialog(snackbar)
                
                page.run_task(show_update_snackbar)
                
        except Exception as e:
            logger.error(f"启动时检查更新失败: {e}")
    
    thread = threading.Thread(target=check_update_task, daemon=True)
    thread.start()

def _show_startup_update_dialog(page: ft.Page, config_service: ConfigService, update_info) -> None:
    """显示启动时的更新对话框。
    
    Args:
        page: Flet页面对象
        config_service: 配置服务
        update_info: 更新信息
    """
    from services.auto_updater import AutoUpdater
    import threading
    import time
    
    release_notes = update_info.release_notes or "暂无更新说明"
    if len(release_notes) > 500:
        release_notes = release_notes[:500] + "..."
    
    # 创建进度条
    progress_bar = ft.ProgressBar(value=0, visible=False)
    progress_text = ft.Text("", size=12, visible=False)
    
    # 创建按钮
    auto_update_btn = ft.Button(
        content="立即更新",
        icon=ft.Icons.SYSTEM_UPDATE,
    )
    
    skip_btn = ft.TextButton(
        content="跳过此版本",
    )
    
    later_btn = ft.TextButton(
        content="稍后提醒",
    )
    
    # 创建对话框
    dialog = ft.AlertDialog(
        title=ft.Text(f"发现新版本 {update_info.latest_version}"),
        content=ft.Column(
            controls=[
                ft.Text("更新说明:", weight=ft.FontWeight.BOLD, size=14),
                ft.Container(
                    content=ft.Column(
                        controls=[
                            ft.Markdown(
                                value=release_notes,
                                selectable=True,
                                extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                                on_tap_link=lambda e: __import__('webbrowser').open(e.data),
                            ),
                        ],
                        scroll=ft.ScrollMode.AUTO,
                        expand=True,
                    ),
                    padding=PADDING_SMALL,
                    bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.ON_SURFACE),
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=BORDER_RADIUS_MEDIUM,
                    height=300,
                ),
                ft.Container(height=PADDING_SMALL),
                progress_bar,
                progress_text,
            ],
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        ),
        actions=[
            auto_update_btn,
            skip_btn,
            later_btn,
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    
    # 定义按钮事件处理
    def on_auto_update(_):
        auto_update_btn.disabled = True
        skip_btn.disabled = True
        later_btn.disabled = True
        
        progress_bar.visible = True
        progress_text.visible = True
        progress_text.value = "正在下载更新..."
        page.update()
        
        def download_and_apply_update():
            try:
                import asyncio
                updater = AutoUpdater()
                
                def progress_callback(downloaded: int, total: int):
                    if total > 0:
                        progress = downloaded / total
                        progress_bar.value = progress
                        downloaded_mb = downloaded / 1024 / 1024
                        total_mb = total / 1024 / 1024
                        progress_text.value = f"下载中: {downloaded_mb:.1f}MB / {total_mb:.1f}MB ({progress*100:.0f}%)"
                        page.update()
                
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                
                download_path = loop.run_until_complete(
                    updater.download_update(update_info.download_url, progress_callback)
                )
                
                progress_text.value = "正在解压更新..."
                progress_bar.value = None
                page.update()
                
                extract_dir = updater.extract_update(download_path)
                
                progress_text.value = "正在应用更新，应用即将重启..."
                page.update()
                
                time.sleep(1)
                
                # 定义优雅退出回调
                def exit_callback():
                    """优雅退出应用"""
                    try:
                        # 直接关闭窗口（启动时没有标题栏实例）
                        page.window.close()
                    except Exception as e:
                        logger.warning(f"优雅退出失败: {e}")
                        # 如果失败，让 apply_update 使用强制退出
                        raise
                
                updater.apply_update(extract_dir, exit_callback)
                
            except Exception as ex:
                logger.error(f"自动更新失败: {ex}")
                auto_update_btn.disabled = False
                skip_btn.disabled = False
                later_btn.disabled = False
                progress_bar.visible = False
                progress_text.value = f"更新失败: {str(ex)}"
                progress_text.color = ft.Colors.RED
                progress_text.visible = True
                page.update()
        
        threading.Thread(target=download_and_apply_update, daemon=True).start()
    
    def on_skip(_):
        config_service.set_config_value("skipped_version", update_info.latest_version)
        page.pop_dialog()
    
    def on_later(_):
        page.pop_dialog()

    auto_update_btn.on_click = on_auto_update
    skip_btn.on_click = on_skip
    later_btn.on_click = on_later
    
    page.show_dialog(dialog)


def _should_show_official_group(config_service: ConfigService) -> bool:
    """当前版本还没看过官方群说明时返回 True。"""
    seen = config_service.get_config_value("official_group_seen_version", "")
    return seen != APP_VERSION


def _show_official_group_notice(page: ft.Page, config_service: ConfigService) -> None:
    """首次打开或升级后提示官方群、无官网、不收费。"""

    def show_notice() -> None:
        import time

        time.sleep(1.5)
        if not _should_show_official_group(config_service):
            return

        def acknowledge(_=None) -> None:
            config_service.set_config_value("official_group_seen_version", APP_VERSION)
            page.pop_dialog()

        async def copy_group_number() -> None:
            await ft.Clipboard().set(OFFICIAL_QQ_GROUP)
            page.show_dialog(ft.SnackBar(content=ft.Text(f"已复制群号 {OFFICIAL_QQ_GROUP}")))

        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("官方交流群"),
            content=ft.Column(
                controls=[
                    ft.Text(f"QQ交流群：{OFFICIAL_QQ_GROUP}", size=16, weight=ft.FontWeight.W_500),
                    ft.Text(
                        "本软件没有官网，也不收费。\n"
                        "请勿轻信任何收费网站、付费客服或代下载。",
                        size=14,
                    ),
                ],
                tight=True,
                spacing=12,
            ),
            actions=[
                ft.Button(
                    "复制群号",
                    icon=ft.Icons.CONTENT_COPY,
                    on_click=lambda _: page.run_task(copy_group_number),
                ),
                ft.TextButton("我知道了", on_click=acknowledge),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dialog)

    threading.Thread(target=show_notice, daemon=True).start()


def _check_desktop_shortcut(page: ft.Page, config_service: ConfigService) -> None:
    """检查桌面快捷方式并提示用户。
    
    Args:
        page: Flet页面对象
        config_service: 配置服务实例
    """
    import threading
    import time
    from utils.file_utils import check_desktop_shortcut, create_desktop_shortcut
    
    def check_shortcut_task():
        try:
            # 等待界面完全加载
            time.sleep(2)
            
            # 检查桌面是否有快捷方式
            # 注意: check_desktop_shortcut() 在非 Windows 或开发环境下也会返回 True
            has_shortcut = check_desktop_shortcut()
            
            # 如果返回 True（有快捷方式或不需要检查），则不提示
            if has_shortcut:
                # 日志已在 check_desktop_shortcut 函数中输出，这里不再重复
                return
            
            # 检查用户是否选择了"不再提示"
            never_show = config_service.get_config_value("never_show_shortcut_prompt", False)
            if never_show:
                logger.debug("用户已选择不再提示快捷方式创建")
                return
            
            # 检查是否已经提示过（24小时内不重复提示）
            last_prompt_time = config_service.get_config_value("last_shortcut_prompt_time", 0)
            current_time = time.time()
            hours_24 = 24 * 60 * 60
            
            # 如果距离上次提示不到24小时，不再提示
            if current_time - last_prompt_time < hours_24:
                logger.debug("24小时内已提示过，跳过本次提示")
                return
            
            # 没有快捷方式，显示提示
            def show_shortcut_dialog():
                # 创建按钮
                create_btn = ft.Button(
                    content="立即创建",
                    icon=ft.Icons.ADD_TO_HOME_SCREEN,
                )
                
                later_btn = ft.TextButton(
                    content="稍后创建",
                )
                
                never_btn = ft.TextButton(
                    content="不再提示",
                )
                
                # 创建对话框
                dialog = ft.AlertDialog(
                    title=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.INFO_OUTLINE, color=ft.Colors.BLUE, size=24),
                            ft.Text("创建桌面快捷方式"),
                        ],
                        spacing=10,
                    ),
                    content=ft.Column(
                        controls=[
                            ft.Text(
                                "检测到桌面上还没有 MTools 的快捷方式。\n"
                                "创建快捷方式可以让您更方便地启动应用。",
                                size=14,
                            ),
                        ],
                        tight=True,
                        spacing=10,
                    ),
                    actions=[
                        create_btn,
                        later_btn,
                        never_btn,
                    ],
                    actions_alignment=ft.MainAxisAlignment.END,
                )
                
                # 按钮事件处理
                def on_create(_):
                    success, message = create_desktop_shortcut()
                    
                    # 如果创建成功，不再记录提示时间（因为已经有快捷方式了）
                    # 如果创建失败，记录提示时间，24小时后再提示
                    if not success:
                        config_service.set_config_value("last_shortcut_prompt_time", time.time())
                    
                    page.pop_dialog()
                    
                    # 显示结果提示
                    snackbar = ft.SnackBar(
                        content=ft.Row(
                            controls=[
                                ft.Icon(
                                    ft.Icons.CHECK_CIRCLE if success else ft.Icons.ERROR,
                                    color=ft.Colors.GREEN if success else ft.Colors.RED
                                ),
                                ft.Text(message),
                            ],
                            spacing=10,
                        ),
                        duration=3000,
                    )
                    page.show_dialog(snackbar)
                
                def on_later(_):
                    # 更新提示时间，24小时后再提示
                    config_service.set_config_value("last_shortcut_prompt_time", time.time())
                    page.pop_dialog()
                
                def on_never(_):
                    # 设置为永不提示（使用一个很大的时间戳）
                    config_service.set_config_value("never_show_shortcut_prompt", True)
                    page.pop_dialog()
                
                create_btn.on_click = on_create
                later_btn.on_click = on_later
                never_btn.on_click = on_never
                
                page.show_dialog(dialog)
            
            # 直接调用显示对话框（已经在后台线程中）
            show_shortcut_dialog()

        except Exception as e:
            import traceback
            logger.error(f"检查桌面快捷方式失败: {e}")
            logger.error(f"错误详情: {traceback.format_exc()}")
    
    # 在后台线程中执行检查
    thread = threading.Thread(target=check_shortcut_task, daemon=True)
    thread.start()


def _check_macos_applications(page: ft.Page, config_service: ConfigService) -> None:
    """macOS: 检查应用是否在 /Applications 下运行，否则提示用户移动。"""
    import sys
    if sys.platform != "darwin":
        return

    import threading
    import time
    from utils.file_utils import check_macos_applications_install

    def check_task():
        try:
            time.sleep(3)

            if check_macos_applications_install():
                return

            if config_service.get_config_value("never_show_applications_prompt", False):
                logger.debug("用户已选择不再提示 Applications 安装")
                return

            last_prompt = config_service.get_config_value("last_applications_prompt_time", 0)
            if time.time() - last_prompt < 86400:
                logger.debug("24h 内已提示过 Applications 安装")
                return

            config_service.set_config_value("last_applications_prompt_time", time.time())

            def on_ok(e):
                page.pop_dialog()

            def on_never(e):
                config_service.set_config_value("never_show_applications_prompt", True)
                page.pop_dialog()

            dialog = ft.AlertDialog(
                modal=False,
                title=ft.Text("建议安装到 Applications"),
                content=ft.Text(
                    "当前 MTools 不在 Applications 文件夹中运行。\n\n"
                    "建议将 MTools.app 拖动到 /Applications 文件夹，"
                    "以获得更好的体验：\n"
                    "  • 可在 Dock 中固定\n"
                    "  • 支持 Spotlight 搜索\n"
                    "  • 系统更新更兼容",
                ),
                actions=[
                    ft.TextButton("不再提示", on_click=on_never),
                    ft.TextButton("我知道了", on_click=on_ok),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            page.show_dialog(dialog)

        except Exception as e:
            import traceback
            logger.error(f"检查 macOS Applications 安装失败: {e}")
            logger.error(traceback.format_exc())

    threading.Thread(target=check_task, daemon=True).start()


def _cleanup_auto_start_registry() -> None:
    """清理注册表中残留的开机自启动项。"""
    if sys.platform != 'win32':
        return
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        )
        try:
            winreg.QueryValueEx(key, "MTools")
            winreg.DeleteValue(key, "MTools")
            logger.info("已清理残留的开机自启动注册表项")
        except FileNotFoundError:
            pass
        winreg.CloseKey(key)
    except Exception:
        pass


# 启动应用
if __name__ == "__main__":
    import sys
    import os
    import platform
    from pathlib import Path

    def _get_crash_log_path() -> Path:
        """获取崩溃日志路径（使用 ASCII 安全的系统目录）。"""
        system = platform.system()
        if system == "Windows":
            base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        elif system == "Darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path.home() / ".local" / "share"
        crash_dir = base / "MTools"
        crash_dir.mkdir(parents=True, exist_ok=True)
        return crash_dir / "crash.log"

    def _write_crash_log(exc: BaseException) -> None:
        """将崩溃信息写入日志文件。"""
        import traceback
        from datetime import datetime
        try:
            log_path = _get_crash_log_path()
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"\n{'='*60}\n")
                f.write(f"Crash at {datetime.now().isoformat()}\n")
                f.write(f"Python: {sys.version}\n")
                f.write(f"Executable: {sys.executable}\n")
                f.write(f"argv: {sys.argv}\n")
                f.write(f"CWD: {os.getcwd()}\n")
                f.write(f"PYTHONUTF8: {os.environ.get('PYTHONUTF8', 'not set')}\n")
                f.write(f"{'='*60}\n")
                traceback.print_exception(type(exc), exc, exc.__traceback__, file=f)
                f.write("\n")
        except Exception:
            pass

    try:
        # 获取 assets 目录路径（兼容源码运行和打包环境）
        assets_path = Path(__file__).parent / "assets"
        if not assets_path.exists():
            app_dir = Path(sys.argv[0]).parent
            for candidate in [app_dir / "src" / "assets", app_dir / "assets"]:
                if candidate.exists():
                    assets_path = candidate
                    break

        ft.run(main, assets_dir=str(assets_path))
    except Exception as _exc:
        _write_crash_log(_exc)
        raise
