# -*- coding: utf-8 -*-
"""设置视图：全局字体与缩放选择、关于页面、版本检查与自动热更新。"""

from __future__ import annotations

from pathlib import Path
import webbrowser
from utils import logger
import flet as ft
from components.workspace_ui import workspace_dropdown, workspace_switch, workspace_text_field, workspace_panel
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
from ._compat import pick_files, get_system_fonts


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


class SettingsFontUpdateAboutMixin:
    """设置视图：全局字体与缩放选择、关于页面、版本检查与自动热更新。"""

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
