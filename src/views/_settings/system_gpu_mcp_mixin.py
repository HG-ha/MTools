# -*- coding: utf-8 -*-
"""设置视图：界面工作台布局、Streamable HTTP MCP 服务、开机自启与 GPU/ONNX 硬件加速。"""

from __future__ import annotations

from pathlib import Path
import os
import sys
import platform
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


class SettingsSystemGpuMcpMixin:
    """设置视图：界面工作台布局、Streamable HTTP MCP 服务、开机自启与 GPU/ONNX 硬件加速。"""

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
        try:
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            tb = getattr(main_view, "title_bar", None)
            if tb is not None and hasattr(tb, "sync_mcp_indicator"):
                tb.sync_mcp_indicator()
        except Exception:
            pass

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
