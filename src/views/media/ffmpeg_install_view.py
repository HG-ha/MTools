# -*- coding: utf-8 -*-
"""FFmpeg安装提示视图模块。

为音频/视频处理工具提供统一的FFmpeg安装提示界面。
"""

import asyncio
from typing import Callable, Optional

import flet as ft
from components.workspace_ui import tool_header

from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_XLARGE,
)
from services import FFmpegService


class FFmpegInstallView(ft.Container):
    """FFmpeg安装提示视图类。
    
    为需要FFmpeg的工具提供统一的安装提示和自动安装界面。
    """

    def __init__(
        self,
        page: ft.Page,
        ffmpeg_service: FFmpegService,
        on_installed: Optional[Callable] = None,
        on_back: Optional[Callable] = None,
        tool_name: str = "此工具"
    ) -> None:
        """初始化FFmpeg安装提示视图。
        
        Args:
            page: Flet页面对象
            ffmpeg_service: FFmpeg服务实例
            on_installed: 安装成功后的回调函数
            on_back: 返回按钮回调函数
            tool_name: 工具名称（用于提示信息）
        """
        super().__init__()
        self._page: ft.Page = page
        self.ffmpeg_service: FFmpegService = ffmpeg_service
        self.on_installed: Optional[Callable] = on_installed
        self.on_back: Optional[Callable] = on_back
        self.tool_name: str = tool_name
        
        self.expand: bool = True
        # 设置 padding，由视图自己管理间距
        self.padding: ft.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM
        )
        
        # 构建界面
        self._build_ui()
    
    def _build_ui(self) -> None:
        """构建用户界面。"""
        header = tool_header("FFmpeg 安装", "", self._on_back_click)

        # 下载进度控件
        self.download_progress_bar = ft.ProgressBar(value=0, visible=False, width=400)
        self.download_progress_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, visible=False)
        
        # 自动安装按钮
        self.auto_install_button = ft.Button(
            "自动安装 FFmpeg",
            icon=ft.Icons.DOWNLOAD,
            on_click=self._on_auto_install_ffmpeg,
            style=ft.ButtonStyle(
                bgcolor=ft.Colors.PRIMARY,
                color=ft.Colors.ON_PRIMARY,
            ),
        )
        
        # 手动安装按钮
        manual_install_button = ft.TextButton(
            "查看手动安装教程",
            icon=ft.Icons.OPEN_IN_BROWSER,
            on_click=lambda e: self._open_ffmpeg_guide(),
        )
        
        # 主要内容区域（居中显示）
        main_content = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Icon(ft.Icons.DOWNLOAD, size=40, color=ft.Colors.ORANGE),
                    ft.Text("FFmpeg 未安装", size=20, weight=ft.FontWeight.BOLD, ),
                    ft.Container(height=PADDING_MEDIUM),
                    ft.Text(
                        f"{self.tool_name}需要 FFmpeg 支持",
                        size=14,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Text(
                        "点击下方按钮自动下载并安装到软件目录（约100MB）",
                        size=13,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=PADDING_LARGE),
                    self.auto_install_button,
                    ft.TextButton("扩展管理", icon=ft.Icons.EXTENSION_OUTLINED, on_click=self._open_extensions),
                    manual_install_button,
                    ft.Container(height=PADDING_MEDIUM),
                    self.download_progress_bar,
                    self.download_progress_text,
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=PADDING_SMALL,
            ),
            expand=True,
            alignment=ft.Alignment.CENTER,
        )
        
        # 组装视图（与 VideoCompressView 结构一致）
        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(),
                main_content,
            ],
            spacing=0,
            expand=True,
        )
    
    def _open_extensions(self, _=None):
        from components.extension_manager import show_extension_manager
        from services import ConfigService
        config = self.ffmpeg_service.config_service or ConfigService()
        show_extension_manager(self._page, config, 'ffmpeg')

    def _open_ffmpeg_guide(self) -> None:
        """打开FFmpeg安装教程。"""
        import webbrowser
        webbrowser.open("https://ffmpeg.org/download.html")
    
    def _on_back_click(self, e: ft.ControlEvent) -> None:
        """返回按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        if self.on_back:
            self.on_back(e)
    
    def _on_auto_install_ffmpeg(self, e: ft.ControlEvent) -> None:
        """自动安装FFmpeg按钮点击事件。
        
        Args:
            e: 控件事件对象
        """
        # 禁用安装按钮
        self.auto_install_button.disabled = True
        self.download_progress_bar.visible = True
        self.download_progress_text.visible = True
        self.download_progress_bar.value = 0
        self.download_progress_text.value = "准备下载..."
        
        try:
            self._page.update()
        except Exception:
            pass
        
        # 启动异步下载任务
        self._page.run_task(self._download_ffmpeg_async)
    
    async def _download_ffmpeg_async(self) -> None:
        """异步下载FFmpeg（轮询模式）。"""
        from services.extension_store import get_extension_store
        from services.model_store import ACTIVE_DOWNLOAD_STATES
        from services import ConfigService
        config = self.ffmpeg_service.config_service or ConfigService()
        try:
            job = get_extension_store(config).start('ffmpeg')
            while job.state in ACTIVE_DOWNLOAD_STATES:
                self.download_progress_bar.value = job.progress
                self.download_progress_text.value = job.message
                self._page.update(self.download_progress_bar, self.download_progress_text)
                await asyncio.sleep(.25)
            success, message = job.state == 'complete', job.message
        except Exception as exc:
            success, message = False, str(exc)

        if success:
            self.download_progress_text.value = "✓ " + message
            self._show_snackbar("FFmpeg 安装成功！", ft.Colors.GREEN)
            
            await asyncio.sleep(1)
            
            if self.on_installed:
                self.on_installed()
        else:
            self.download_progress_text.value = "✗ " + message
            self.auto_install_button.disabled = False
            self._show_snackbar(f"安装失败: {message}", ft.Colors.RED)
            
            try:
                self._page.update()
            except Exception:
                pass
    
    def _show_snackbar(self, message: str, color: str) -> None:
        """显示提示消息。
        
        Args:
            message: 消息内容
            color: 消息颜色
        """
        snackbar = ft.SnackBar(
            content=ft.Text(message),
            bgcolor=color,
            duration=3000,
        )
        self._page.show_dialog(snackbar)

