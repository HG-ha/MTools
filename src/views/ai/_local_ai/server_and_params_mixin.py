# -*- coding: utf-8 -*-
"""本地 AI 视图：本地 OpenAI/Ollama API 网关、外部 MCP 挂载、自启策略与引擎参数调优。"""

from __future__ import annotations

import threading
import webbrowser
from typing import Any, Optional
import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.extension_manager import show_extension_manager
from components.surface import SurfaceContainer
from components.workspace_ui import (
    workspace_dialog,
    workspace_switch,
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from services.auto_start_service import AutoStartService
from services.local_ai_agent_harness import (
    ConfirmationTicket,
    LocalAgentHarness,
    build_cua_driver_mcp_preset,
    detect_cua_driver_binary,
)
from services.local_ai_api_server import LocalAiApiServer, build_model_api_spec
from services.local_ai_engine_service import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    LocalAiEngineService,
    _enrich_record_gguf_meta,
    format_ctx_label,
    format_max_tokens_label,
    parse_ctx_size_input,
    parse_max_tokens_input,
    format_web_search_prompt,
    probe_audio_duration_seconds,
    probe_media_dimensions,
    resolve_adaptive_media_dimensions,
    search_web_context,
)
from utils.lifecycle import close_dialog
from .helpers import CAPABILITY_META, _friendly_model_name


class LocalAiServerParamsMixin:
    """本地 AI 视图：本地 OpenAI/Ollama API 网关、外部 MCP 挂载、自启策略与引擎参数调优。"""

    def _build_server_pane(self) -> ft.Container:
        srv_cfg = self.api_server.get_config()
        lp = self.engine_service.get_launch_params()
        auto_svc = AutoStartService()

        self.api_status_pill = status_pill("未开启", tone="neutral")
        self.api_toggle_btn = ft.FilledButton(
            "开启 API 服务",
            icon=ft.Icons.PLAY_ARROW_ROUNDED,
            on_click=self._on_toggle_api_server,
        )
        self.api_port_tf = workspace_text_field(
            label="服务监听端口",
            value=str(srv_cfg.get("port", 11435)),
            width=135,
        )
        self.api_lan_switch = workspace_switch(
            label="允许局域网其他设备访问 (0.0.0.0)",
            value=bool(srv_cfg.get("allow_lan", False)),
            on_change=self._on_toggle_api_lan,
        )
        self.api_key_tf = workspace_text_field(
            label="访问密钥 API Key（留空自动生成随机密钥）",
            hint_text="外部调用需携带 Bearer 密钥",
            value=str(srv_cfg.get("api_key", "")),
            password=True,
            can_reveal_password=True,
            width=260,
        )
        self.api_endpoint_txt = ft.Text(
            f"OpenAI 兼容地址：{self.api_server.base_url}   |   Ollama 兼容地址：{self.api_server.base_url[:-3]}",
            size=12,
            selectable=True,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        api_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.HUB_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("本地开放 API 接口服务", size=15, weight=ft.FontWeight.W_600),
                            self.api_status_pill,
                            ft.Container(expand=True),
                            self.api_toggle_btn,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.api_port_tf,
                            self.api_key_tf,
                            self.api_lan_switch,
                            ft.OutlinedButton(
                                "应用端口与密钥",
                                icon=ft.Icons.CHECK_ROUNDED,
                                on_click=self._on_save_api_server_settings,
                            ),
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.api_endpoint_txt,
                    ft.Row(
                        controls=[
                            ft.FilledTonalButton(
                                "API 文档与模型参数",
                                icon=ft.Icons.MENU_BOOK_ROUNDED,
                                tooltip="在应用内查看任意已安装模型的开放接口、支持的全部自定义参数、默认值与代码示例",
                                on_click=lambda _: self._open_api_docs_dialog(),
                            ),
                            ft.OutlinedButton(
                                "浏览器打开 /docs",
                                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                tooltip="在浏览器打开离线交互式 API 文档页面（若服务未启动会自动开启）",
                                on_click=self._on_open_browser_api_docs,
                            ),
                            ft.OutlinedButton(
                                "复制接口地址",
                                icon=ft.Icons.CONTENT_COPY_ROUNDED,
                                on_click=lambda _: self._saved_page.run_task(self._copy_text, self.api_server.base_url),
                            ),
                            ft.OutlinedButton(
                                "复制调用示例",
                                icon=ft.Icons.CODE_ROUNDED,
                                on_click=self._on_copy_curl_snippet,
                            ),
                        ],
                        spacing=8,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
        )

        # 卡片 2：服务自启与内存驻留策略（系统开机自启统一收口至全局「设置 -> 通用」）
        self.auto_api_switch = workspace_switch(
            label="打开软件时自动启动本地 API 服务",
            value=bool(srv_cfg.get("auto_start_server", False)),
            on_change=self._on_save_startup_policy,
        )
        self.os_boot_status_txt = ft.Text(
            self._format_os_boot_status(),
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.auto_model_dropdown = workspace_dropdown(
            label="启动时自动预热常驻模型",
            width=292,
            value=str(srv_cfg.get("auto_load_model_id", "")),
            options=[ft.dropdown.Option("", "不预热（收到提问或请求时按需加载）")],
            on_select=self._on_save_startup_policy,
        )
        self.keep_alive_dropdown = workspace_dropdown(
            label="空闲自动释放内存时间 (Keep Alive)",
            width=210,
            value=str(lp.get("keep_alive_minutes", 15)),
            options=[
                ft.dropdown.Option("5", "5 分钟无对话自动释放"),
                ft.dropdown.Option("15", "15 分钟无对话自动释放"),
                ft.dropdown.Option("30", "30 分钟无对话自动释放"),
                ft.dropdown.Option("-1", "常驻内存（不自动释放）"),
            ],
            on_select=self._on_save_keep_alive,
        )
        _saved_inf_to = str(int(self.config_service.get_config_value("local_ai_inference_timeout_minutes", 0) or 0))
        _inf_to_opts = ("0", "10", "30", "60", "120", "240")
        self.inference_timeout_dropdown = workspace_dropdown(
            label="推理超时上限",
            width=210,
            value=_saved_inf_to if _saved_inf_to in _inf_to_opts else "0",
            options=[
                ft.dropdown.Option("0", "不限时（推荐，可手动取消）"),
                ft.dropdown.Option("10", "10 分钟"),
                ft.dropdown.Option("30", "30 分钟"),
                ft.dropdown.Option("60", "60 分钟"),
                ft.dropdown.Option("120", "120 分钟"),
                ft.dropdown.Option("240", "240 分钟"),
            ],
            on_select=self._on_save_inference_timeout,
        )

        autostart_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.ROCKET_LAUNCH_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("服务自启与内存驻留策略", size=15, weight=ft.FontWeight.W_600),
                        ],
                        spacing=8,
                    ),
                    ft.Row(
                        controls=[
                            self.auto_api_switch,
                            self.os_boot_status_txt,
                            ft.TextButton(
                                "前往通用设置",
                                icon=ft.Icons.SETTINGS_OUTLINED,
                                on_click=self._on_open_general_settings,
                                tooltip="前往「设置 -> 通用 -> 界面与启动」统一管理 MTools 开机自启动",
                            ),
                        ],
                        spacing=14,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[self.auto_model_dropdown, self.keep_alive_dropdown, self.inference_timeout_dropdown],
                        spacing=12,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
            ),
        )

        # 卡片 3：模型默认启动与推理参数
        _ctx_presets = ("-1", "0", "4096", "8192", "16384", "32768", "65536", "131072", "262144", "524288", "1048576")
        saved_ctx_str = str(lp["ctx_size"])
        ctx_is_custom = saved_ctx_str not in _ctx_presets
        self.param_ctx_dropdown = workspace_dropdown(
            label="默认上下文长度 (Context)",
            width=235,
            value="custom" if ctx_is_custom else saved_ctx_str,
            options=[
                ft.dropdown.Option("-1", "跟随模型 · 按需扩展"),
                ft.dropdown.Option("0", "固定使用模型原生上限"),
                ft.dropdown.Option("4096", "4K (省内存)"),
                ft.dropdown.Option("8192", "8K"),
                ft.dropdown.Option("16384", "16K"),
                ft.dropdown.Option("32768", "32K"),
                ft.dropdown.Option("65536", "64K"),
                ft.dropdown.Option("131072", "128K (长文档)"),
                ft.dropdown.Option("262144", "256K (超长上下文)"),
                ft.dropdown.Option("524288", "512K"),
                ft.dropdown.Option("1048576", "1M (百万上下文)"),
                ft.dropdown.Option("custom", "自定义任意长度…"),
            ],
            on_select=lambda _: self._on_ctx_preset_change(),
        )
        self.param_ctx_custom_tf = workspace_text_field(
            label="自定义上下文",
            hint_text="如 96k / 200000",
            value=saved_ctx_str if ctx_is_custom else "131072",
            width=145,
            visible=ctx_is_custom,
        )
        _max_tok_presets = ("0", "1024", "2048", "4096", "8192", "16384", "32768")
        saved_mtok_int = int(lp.get("max_tokens", 4096))
        saved_mtok_str = "0" if saved_mtok_int <= 0 else str(saved_mtok_int)
        mtok_is_custom = saved_mtok_str not in _max_tok_presets
        self.param_max_tokens_dropdown = workspace_dropdown(
            label="默认最大输出 (Output Tokens)",
            width=232,
            value="custom" if mtok_is_custom else saved_mtok_str,
            options=[
                ft.dropdown.Option("1024", "1K (1024 · 简短)"),
                ft.dropdown.Option("2048", "2K (2048 · 常规)"),
                ft.dropdown.Option("4096", "4K (4096 · 推荐日常/思考)"),
                ft.dropdown.Option("8192", "8K (8192 · 长文/代码)"),
                ft.dropdown.Option("16384", "16K (16384 · 深度推理)"),
                ft.dropdown.Option("32768", "32K (32768 · 超长输出)"),
                ft.dropdown.Option("0", "自动不限 (填满上下文余量)"),
                ft.dropdown.Option("custom", "自定义输出 Token 数…"),
            ],
            on_select=lambda _: self._on_max_tokens_preset_change(),
        )
        self.param_max_tokens_custom_tf = workspace_text_field(
            label="自定义最大输出",
            hint_text="如 6000 / 12k",
            value=saved_mtok_str if mtok_is_custom else "6144",
            width=135,
            visible=mtok_is_custom,
        )
        ngl_init = int(lp.get("n_gpu_layers", -1))
        ngl_preset = self.engine_service.resolve_compute_policy()["device_mode"]

        self.param_ngl_dropdown = workspace_dropdown(
            label="计算设备（对话 / 生图 / 视频 / 语音通用）",
            width=235,
            value=ngl_preset,
            options=[
                ft.dropdown.Option("auto", "跟随软件全局设置 (默认)"),
                ft.dropdown.Option("gpu", "强制显卡 GPU 加速"),
                ft.dropdown.Option("cpu", "强制纯 CPU 运行"),
                ft.dropdown.Option("custom", "自定义显卡加载层数"),
            ],
            on_select=lambda _: self._on_ngl_preset_change(),
        )
        self.param_ngl_custom_tf = workspace_text_field(
            label="自定义层数",
            value=str(max(1, ngl_init)) if ngl_preset == "custom" else "24",
            width=105,
            visible=ngl_preset == "custom",
        )
        bk_options = self.ext_store.backend_options("llama_cpp")
        cur_bk = self.ext_store.get_backend_preference("llama_cpp")
        self.param_backend_dropdown = workspace_dropdown(
            label="推理引擎硬件后端",
            width=215,
            value=cur_bk if any(k == cur_bk for k, _ in bk_options) else (bk_options[0][0] if bk_options else "auto"),
            options=[ft.dropdown.Option(val, lbl) for val, lbl in bk_options],
            disabled=len(bk_options) <= 1,
            on_select=self._on_engine_backend_change,
        )
        self.open_ext_mgr_btn = ft.OutlinedButton(
            "管理加速组件",
            icon=ft.Icons.EXTENSION_OUTLINED,
            tooltip="查看、切换或更新 llama.cpp 与 stable-diffusion.cpp 硬件加速组件",
            on_click=lambda _: show_extension_manager(self._saved_page, self.config_service) if self._saved_page else None,
        )
        self.compute_policy_txt = ft.Text(
            self._format_compute_policy_summary(),
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.param_kv_dropdown = workspace_dropdown(
            label="KV 缓存精度",
            width=185,
            value=str(lp.get("kv_cache_type", "f16")),
            options=[
                ft.dropdown.Option("f16", "标准无损 (F16)"),
                ft.dropdown.Option("q8_0", "均衡省内存 (Q8_0)"),
                ft.dropdown.Option("q4_0", "极致省内存 (Q4_0)"),
            ],
        )
        self.param_parallel_dropdown = workspace_dropdown(
            label="并发请求槽位",
            width=135,
            value=str(lp.get("parallel", 1)),
            options=[
                ft.dropdown.Option("1", "单路 (1)"),
                ft.dropdown.Option("2", "双路并发 (2)"),
                ft.dropdown.Option("4", "四路并发 (4)"),
            ],
        )
        self.param_threads_tf = workspace_text_field(
            label="CPU 线程数（0=自动）",
            value=str(lp.get("threads", 0)),
            width=145,
        )
        self.param_temp_tf = workspace_text_field(
            label="默认温度 (0~2)",
            value=str(lp.get("temperature", 0.7)),
            width=125,
        )
        self.param_fa_switch = workspace_switch(
            label="开启 Flash Attention 加速",
            value=bool(lp.get("flash_attn", True)),
        )
        self.param_extra_tf = workspace_text_field(
            label="附加自定义启动参数（高阶可选，直接透传给 llama-server）",
            hint_text="例如：--rope-scale 2 --no-mmap",
            value=str(lp.get("extra_args", "")),
        )
        self.param_hf_mirror_tf = workspace_text_field(
            label="HuggingFace 国内加速镜像地址（魔搭无同名模型时自动启用）",
            hint_text="默认 https://hf-mirror.com",
            value=str(self.config_service.get_config_value("local_ai_hf_mirror", "") or self.gguf_service.get_hf_mirror_url()),
        )

        params_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=14,
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.TUNE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                            ft.Text("模型默认启动与推理参数", size=15, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            ft.FilledButton(
                                "保存参数设置",
                                icon=ft.Icons.SAVE_OUTLINED,
                                on_click=self._on_save_launch_params,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.compute_policy_txt,
                    ft.Row(
                        controls=[
                            self.param_ngl_dropdown,
                            self.param_ngl_custom_tf,
                            self.param_backend_dropdown,
                            self.open_ext_mgr_btn,
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.param_ctx_dropdown,
                            self.param_ctx_custom_tf,
                            self.param_max_tokens_dropdown,
                            self.param_max_tokens_custom_tf,
                            self.param_kv_dropdown,
                            self.param_parallel_dropdown,
                            self.param_threads_tf,
                            self.param_temp_tf,
                            self.param_fa_switch,
                        ],
                        spacing=10,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.param_extra_tf,
                    self.param_hf_mirror_tf,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        return ft.Container(
            content=workspace_panel(
                ft.Column(
                    controls=[api_card, autostart_card, params_card],
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                expand=True,
            ),
            expand=True,
        )

    def _refresh_server_pane_ui(self) -> None:
        srv_cfg = self.api_server.get_config()
        running = self.api_server.is_running
        pill = status_pill(
            f"运行中 · 端口 {self.api_server._bound_port}" if running else "未开启",
            tone="ok" if running else "neutral",
        )
        self.api_status_pill.bgcolor = pill.bgcolor
        self.api_status_pill.content = pill.content
        self.api_toggle_btn.content = "停止 API 服务" if running else "开启 API 服务"
        self.api_toggle_btn.icon = ft.Icons.STOP_ROUNDED if running else ft.Icons.PLAY_ARROW_ROUNDED

        lan_note = f"   |   局域网：{self.api_server.lan_base_url}" if srv_cfg.get("allow_lan") else ""
        self.api_endpoint_txt.value = (
            f"OpenAI 接口：{self.api_server.base_url}   |   Ollama 接口：{self.api_server.base_url[:-3]}   |   离线文档：{self.api_server.docs_url}{lan_note}"
        )

        # 刷新自启预热模型列表
        chat_models = [
            m for m in self.gguf_service.list_installed_models()
            if str(m.get("capability") or "chat") in ("chat", "vision", "svg")
        ]
        opts = [ft.dropdown.Option("", "不预热（收到提问或请求时按需加载）")]
        for m in chat_models:
            opts.append(ft.dropdown.Option(m["id"], _friendly_model_name(str(m.get("title") or m["id"]))))
        self.auto_model_dropdown.options = opts
        cur_auto = str(srv_cfg.get("auto_load_model_id") or "")
        self.auto_model_dropdown.value = cur_auto if any(o.key == cur_auto for o in opts) else ""
        if hasattr(self, "os_boot_status_txt"):
            self.os_boot_status_txt.value = self._format_os_boot_status()
        if hasattr(self, "_render_external_mcp_list"):
            self._render_external_mcp_list()

    def _parse_api_port(self) -> int:
        raw = (self.api_port_tf.value or "").strip()
        if not raw:
            port_val = 11435
            self.api_port_tf.value = str(port_val)
            return port_val
        try:
            port_val = int(raw)
        except ValueError as exc:
            raise ValueError("端口必须为 1024 ~ 65535 之间的整数") from exc
        if port_val <= 0:
            raise ValueError("端口不能为 0 或负数，请输入 1024 ~ 65535 之间的整数")
        clamped = max(1024, min(65535, port_val))
        if clamped != port_val:
            self.api_port_tf.value = str(clamped)
            self._toast(f"端口已自动调整为有效范围：{clamped}")
        return clamped

    def _restart_api_server_safely(self, *, port_val: int, lan_val: bool, old_port: int, old_lan: bool) -> str:
        """重启 API 服务；若新端口或地址绑定失败则尽量回滚至原监听参数，避免运行中服务被意外关闭。"""
        self.api_server.stop()
        try:
            return self.api_server.start(port=port_val, allow_lan=lan_val)
        except Exception:
            try:
                self.api_server.start(port=old_port, allow_lan=old_lan)
            except Exception:
                pass
            raise

    def _on_toggle_api_server(self, e=None) -> None:
        try:
            if self.api_server.is_running:
                self.api_server.stop()
                self._toast("已停止本地开放 API 服务")
            else:
                port_val = self._parse_api_port()
                lan_val = bool(self.api_lan_switch.value)
                key_val = (self.api_key_tf.value or "").strip()
                url = self.api_server.start(port=port_val, allow_lan=lan_val)
                self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
                self.api_key_tf.value = str(self.api_server.get_config().get("api_key") or "")
                self._toast(f"本地开放 API 服务已启动：{url}")
            self._refresh_server_pane_ui()
            self._safe_update()
        except ValueError as exc:
            self._toast(f"端口格式有误：{exc}", error=True)
        except OSError as exc:
            self._toast(f"端口绑定失败（可能被占用）：{exc}", error=True)
        except Exception as exc:
            self._toast(f"启动服务失败：{exc}", error=True)

    def _on_toggle_api_lan(self, e=None) -> None:
        srv_cfg = self.api_server.get_config()
        old_lan = bool(srv_cfg.get("allow_lan", False))
        old_port = int(getattr(self.api_server, "_bound_port", 0) or srv_cfg.get("port", 11435) or 11435)
        lan_val = bool(self.api_lan_switch.value)
        try:
            if self.api_server.is_running and lan_val != old_lan:
                self._restart_api_server_safely(
                    port_val=old_port,
                    lan_val=lan_val,
                    old_port=old_port,
                    old_lan=old_lan,
                )
            self.api_server.save_config({"allow_lan": lan_val})
            self._refresh_server_pane_ui()
            self._toast("已开启局域网访问" if lan_val else "已切换为仅本机访问")
            self._safe_update()
        except OSError as exc:
            self.api_lan_switch.value = old_lan
            self._refresh_server_pane_ui()
            self._safe_update()
            self._toast(f"切换监听地址失败：{exc}", error=True)
        except Exception as exc:
            self.api_lan_switch.value = old_lan
            self._refresh_server_pane_ui()
            self._safe_update()
            self._toast(f"保存局域网设置失败：{exc}", error=True)

    def _on_save_api_server_settings(self, e=None) -> None:
        try:
            srv_cfg = self.api_server.get_config()
            old_lan = bool(srv_cfg.get("allow_lan", False))
            old_port = int(getattr(self.api_server, "_bound_port", 0) or srv_cfg.get("port", 11435) or 11435)
            port_val = self._parse_api_port()
            lan_val = bool(self.api_lan_switch.value)
            key_val = (self.api_key_tf.value or "").strip()
            if self.api_server.is_running and (port_val != old_port or lan_val != old_lan):
                self._restart_api_server_safely(
                    port_val=port_val,
                    lan_val=lan_val,
                    old_port=old_port,
                    old_lan=old_lan,
                )
            self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
            self.api_key_tf.value = str(self.api_server.get_config().get("api_key") or "")
            self._refresh_server_pane_ui()
            self._toast("已更新 API 服务配置")
            self._safe_update()
        except ValueError as exc:
            self._toast(f"端口格式有误：{exc}", error=True)
        except OSError as exc:
            self._refresh_server_pane_ui()
            self._safe_update()
            self._toast(f"端口绑定失败（已尽量保持原服务）：{exc}", error=True)
        except Exception as exc:
            self._refresh_server_pane_ui()
            self._safe_update()
            self._toast(f"保存 API 服务配置失败：{exc}", error=True)

    def _on_copy_curl_snippet(self, e=None) -> None:
        base = self.api_server.base_url
        key = (self.api_key_tf.value or "").strip()
        models = self.gguf_service.list_installed_models()
        chosen = next((m for m in models if m.get("id") == self._selected_model_id), models[0] if models else None)
        if chosen is not None:
            spec = build_model_api_spec(
                chosen,
                base_url=base,
                api_key=key,
                launch_params=self.engine_service.get_launch_params(str(chosen.get("id") or "")),
            )
            snippet = spec["examples"]["curl"]
        else:
            auth_line = f'  -H "Authorization: Bearer {key}" \\\n' if key else ""
            snippet = (
                f'curl {base}/chat/completions \\\n'
                f'  -H "Content-Type: application/json" \\\n'
                f'{auth_line}'
                f'  -d \'{{"model": "local-model", "messages": [{{"role": "user", "content": "你好"}}], "stream": false}}\''
            )
        if self._saved_page:
            self._saved_page.run_task(self._copy_text, snippet)

    def _on_open_browser_api_docs(self, e=None) -> None:
        try:
            if not self.api_server.is_running:
                port_val = self._parse_api_port()
                lan_val = bool(self.api_lan_switch.value)
                key_val = (self.api_key_tf.value or "").strip()
                self.api_server.start(port=port_val, allow_lan=lan_val)
                self.api_server.save_config({"port": port_val, "allow_lan": lan_val, "api_key": key_val})
                self.api_key_tf.value = str(self.api_server.get_config().get("api_key") or "")
                self._refresh_server_pane_ui()
                self._safe_update()
            webbrowser.open(self.api_server.docs_url)
        except ValueError as exc:
            self._toast(f"端口格式有误：{exc}", error=True)
        except OSError as exc:
            self._toast(f"端口绑定失败：{exc}", error=True)
        except Exception as exc:
            self._toast(f"打开文档页面失败：{exc}", error=True)

    def _open_api_docs_dialog(self, model_id: str = "") -> None:
        """应用内交互式 API 文档与按模型参数自省速查弹窗。"""
        if not self._saved_page:
            return
        models = self.gguf_service.list_installed_models()
        if not models:
            self._toast("请先在「模型广场」安装至少一款模型后查看专属 API 参数")
            return

        init_id = model_id or self._selected_model_id or str(models[0]["id"])
        if not any(m["id"] == init_id for m in models):
            init_id = str(models[0]["id"])

        state: dict[str, Any] = {"model_id": init_id, "tab": "params", "spec": {}}

        model_dd = workspace_dropdown(
            label="选择要查看 API 参数的已安装模型",
            width=360,
            value=init_id,
            options=[
                ft.dropdown.Option(
                    str(m["id"]),
                    f"{_friendly_model_name(str(m.get('title') or m['id']))} ({CAPABILITY_META.get(str(m.get('capability') or 'chat'), CAPABILITY_META['chat'])[0]})",
                )
                for m in models
            ],
        )

        traits_row = ft.Row(spacing=6, run_spacing=6, wrap=True)
        notes_col = ft.Column(spacing=3, tight=True)
        body_host = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        tab_btns: dict[str, ft.Control] = {}

        def _render_spec() -> None:
            rec = next((m for m in models if m["id"] == state["model_id"]), models[0])
            key_val = (self.api_key_tf.value or "").strip() if hasattr(self, "api_key_tf") else str(self.api_server.get_config().get("api_key") or "")
            spec = build_model_api_spec(
                rec,
                base_url=self.api_server.base_url,
                api_key=key_val,
                launch_params=self.engine_service.get_launch_params(str(rec["id"])),
            )
            state["spec"] = spec

            traits_row.controls = [
                status_pill(f"{t['label']}: {t['value']}", tone="info" if idx == 0 else "neutral")
                for idx, t in enumerate(spec.get("traits") or [])
            ]
            notes_col.controls = [
                ft.Text(f"• {n}", size=11, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
                for n in (spec.get("notes") or [])
            ]
            notes_col.visible = bool(spec.get("notes"))

            cur_tab = state["tab"]
            for k, btn in tab_btns.items():
                is_sel = k == cur_tab
                btn.style = ft.ButtonStyle(
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    color=ft.Colors.ON_PRIMARY_CONTAINER if is_sel else ft.Colors.ON_SURFACE_VARIANT,
                )

            if cur_tab == "params":
                rows: list[ft.Control] = []
                for p in spec.get("supported_parameters") or []:
                    req_pill = status_pill("必填" if p.get("required") else "选填", tone="warn" if p.get("required") else "neutral")
                    rows.append(
                        ft.Container(
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=8,
                            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                            content=ft.Column(
                                controls=[
                                    ft.Row(
                                        controls=[
                                            ft.Text(str(p["name"]), size=13, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
                                            status_pill(str(p["type"]), tone="neutral"),
                                            req_pill,
                                            ft.Text(f"默认/推荐: {p['default']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                            ft.Text(f"范围: {p['range']}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ],
                                        spacing=8,
                                        run_spacing=4,
                                        wrap=True,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(str(p["description"]), size=12, color=ft.Colors.ON_SURFACE, selectable=True),
                                ],
                                spacing=4,
                                tight=True,
                            ),
                        )
                    )
                body_host.controls = rows
            else:
                code_map = {
                    "curl": ("cURL 终端请求示例（已预填当前模型与服务地址）", spec["examples"]["curl"]),
                    "python": ("Python 调用示例（已预填当前模型与推荐参数）", spec["examples"]["python"]),
                    "inspect": (
                        "通过 HTTP 接口实时自省该模型支持的全部参数（JSON Schema）",
                        f"# 1. OpenAI 扩展模型详情与参数表：\n{spec['examples']['inspect_curl']}\n\n"
                        f"# 2. Ollama 兼容模型参数自省：\ncurl {self.api_server.base_url[:-3]}/api/show \\\n"
                        f'  -H "Content-Type: application/json" \\\n'
                        f"  -d '{{\"model\": \"{spec['model_id']}\"}}'",
                    ),
                }
                caption, code_txt = code_map.get(cur_tab, code_map["curl"])
                body_host.controls = [
                    ft.Row(
                        controls=[
                            ft.Text(caption, size=12, weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            ft.FilledTonalButton(
                                "复制代码",
                                icon=ft.Icons.CONTENT_COPY_ROUNDED,
                                on_click=lambda _, txt=code_txt: self._saved_page.run_task(self._copy_text, txt),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=12,
                        content=ft.Text(code_txt, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    ),
                ]

        def _switch_tab(tab_key: str) -> None:
            state["tab"] = tab_key
            _render_spec()
            self._safe_update(dlg)

        def _on_pick_model(_e=None) -> None:
            state["model_id"] = str(model_dd.value or init_id)
            _render_spec()
            self._safe_update(dlg)

        model_dd.on_select = _on_pick_model

        for t_key, t_lbl, t_ico in (
            ("params", "支持参数列表", ft.Icons.TUNE_ROUNDED),
            ("curl", "cURL 示例", ft.Icons.TERMINAL_ROUNDED),
            ("python", "Python 示例", ft.Icons.CODE_ROUNDED),
            ("inspect", "参数自省接口", ft.Icons.DATA_OBJECT_ROUNDED),
        ):
            tab_btns[t_key] = ft.TextButton(
                t_lbl,
                icon=t_ico,
                on_click=lambda _, k=t_key: _switch_tab(k),
            )

        _render_spec()

        dlg = workspace_dialog(
            self._saved_page,
            title="开放 API 接口文档与模型参数速查",
            icon=ft.Icons.MENU_BOOK_ROUNDED,
            width=780,
            height=520,
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            model_dd,
                            ft.OutlinedButton(
                                "浏览器打开完整 /docs",
                                icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                on_click=self._on_open_browser_api_docs,
                            ),
                        ],
                        spacing=10,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    traits_row,
                    notes_col,
                    ft.Row(controls=list(tab_btns.values()), spacing=6, run_spacing=4, wrap=True),
                    ft.Divider(height=1),
                    body_host,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("关闭", on_click=lambda _: close_dialog(self._saved_page, dlg)),
            ],
        )
        self._saved_page.show_dialog(dlg)

    @staticmethod
    def _format_os_boot_status() -> str:
        svc = AutoStartService()
        if not svc.supported():
            return "软件开机自启：当前系统不支持"
        try:
            on = bool(svc.is_enabled())
        except Exception:
            on = False
        return f"跟随全局「设置 -> 通用 -> 开机自启动」（当前：{'已开启' if on else '未开启'}）"

    def _on_open_general_settings(self, e=None) -> None:
        mv = getattr(self._saved_page, "_main_view", None) if self._saved_page else None
        if mv is not None and hasattr(mv, "_safe_go"):
            mv._safe_go("/settings")

    def _on_save_startup_policy(self, e=None) -> None:
        self.api_server.save_config(
            {
                "auto_start_server": bool(self.auto_api_switch.value),
                "auto_load_model_id": str(self.auto_model_dropdown.value or ""),
            }
        )
        self._toast("已保存自启动策略")

    def _on_save_keep_alive(self, e=None) -> None:
        try:
            ka_val = int(str(self.keep_alive_dropdown.value or "15").strip())
        except (TypeError, ValueError):
            ka_val = 15
        self.engine_service.save_global_launch_params({"keep_alive_minutes": ka_val})
        self._toast("已设为常驻内存（不自动释放）" if ka_val < 0 else f"已设置空闲 {ka_val} 分钟自动释放内存")

    def _on_save_inference_timeout(self, e=None) -> None:
        try:
            mins = max(0, int(str(self.inference_timeout_dropdown.value or "0").strip()))
        except (TypeError, ValueError):
            mins = 0
        self.config_service.set_config_value("local_ai_inference_timeout_minutes", mins)
        self._toast("已设为不限时推理（可随时手动取消）" if mins == 0 else f"已设置推理超时上限为 {mins} 分钟")

    def _format_compute_policy_summary(self) -> str:
        comp = self.engine_service.resolve_compute_policy()
        mode_map = {
            "auto": (
                "智能显存+内存动态调度（按空闲显存自动分配 GPU 层数，溢出层自动回退系统内存）"
                if comp["global_gpu_acceleration"]
                else "跟随全局「设置 -> GPU加速」（当前全局已关闭，走纯 CPU）"
            ),
            "gpu": "强制显卡全量加载（忽略全局开关，尝试将全部层载入显存）",
            "cpu": "强制纯 CPU 推理（零显存占用）",
            "custom": f"GPU + CPU 混合推理（显卡固定加载 {comp['effective_ngl']} 层）",
        }
        mode_desc = mode_map.get(str(comp["device_mode"]), "")
        if comp["llama_backend"] == "cpu":
            mode_desc = "对话引擎使用 CPU 后端"
        device_note = f" · 显卡 #{comp['gpu_device_id']}" if comp["llama_use_gpu"] and int(comp["gpu_device_id"]) > 0 else ""
        policy = f"全局策略：{mode_desc}{device_note}  |  后端偏好：{str(comp['llama_backend']).upper()}"
        loaded = self.engine_service.loaded_model or {}
        runtime = str(loaded.get("llama_device_summary") or "")
        if loaded.get("llama_context_size"):
            parts = [runtime, f"当前每路 {format_ctx_label(loaded['llama_context_size'])}"]
            if loaded.get("llama_native_context"):
                parts.append(f"模型上限 {format_ctx_label(loaded['llama_native_context'])}")
            runtime = " · ".join(filter(None, parts))
        return f"{policy}\n当前模型：{runtime}" if runtime else policy

    def _on_engine_backend_change(self, e=None) -> None:
        new_bk = str(self.param_backend_dropdown.value or "auto")
        self.ext_store.set_backend_preference("llama_cpp", new_bk)
        sd_valid = {k for k, _ in self.ext_store.backend_options("sd_cpp")}
        if new_bk in sd_valid:
            self.ext_store.set_backend_preference("sd_cpp", new_bk)
        self.compute_policy_txt.value = self._format_compute_policy_summary()
        self._safe_update()
        self._toast(f"已将推理后端偏好切换为 {new_bk.upper()}；如已安装旧后端，可点击「管理加速组件」重装对应版本")

    def _on_ctx_preset_change(self) -> None:
        self.param_ctx_custom_tf.visible = self.param_ctx_dropdown.value == "custom"
        self._safe_update()

    def _on_max_tokens_preset_change(self) -> None:
        self.param_max_tokens_custom_tf.visible = self.param_max_tokens_dropdown.value == "custom"
        self._safe_update()

    def _on_ngl_preset_change(self) -> None:
        self.param_ngl_custom_tf.visible = self.param_ngl_dropdown.value == "custom"
        self._safe_update()

    def _on_save_launch_params(self, e=None) -> None:
        try:
            ctx_sel = str(self.param_ctx_dropdown.value or "-1")
            if ctx_sel == "custom":
                ctx_val = parse_ctx_size_input(self.param_ctx_custom_tf.value, default=131072)
            else:
                ctx_val = parse_ctx_size_input(ctx_sel, default=8192)
            mtok_sel = str(self.param_max_tokens_dropdown.value or "4096")
            if mtok_sel == "custom":
                mtok_val = parse_max_tokens_input(self.param_max_tokens_custom_tf.value, default=4096)
            else:
                mtok_val = parse_max_tokens_input(mtok_sel, default=4096)
            dev_sel = str(self.param_ngl_dropdown.value or "auto")
            if dev_sel == "custom":
                raw_ngl = int((self.param_ngl_custom_tf.value or "24").strip())
                ngl_val = max(1, min(999, raw_ngl))
                if ngl_val != raw_ngl:
                    self.param_ngl_custom_tf.value = str(ngl_val)
                    self._toast(f"自定义显卡层数已调整为有效范围：{ngl_val}")
                dev_mode = "custom"
            elif dev_sel == "cpu":
                ngl_val = 0
                dev_mode = "cpu"
            elif dev_sel == "gpu":
                ngl_val = -1
                dev_mode = "gpu"
            else:
                ngl_val = -1
                dev_mode = "auto"
            threads_val = max(0, int((self.param_threads_tf.value or "0").strip()))
            temp_val = max(0.0, min(2.0, float((self.param_temp_tf.value or "0.7").strip())))
            self.engine_service.save_global_launch_params(
                {
                    "ctx_size": ctx_val,
                    "max_tokens": mtok_val,
                    "device_mode": dev_mode,
                    "n_gpu_layers": ngl_val,
                    "kv_cache_type": str(self.param_kv_dropdown.value or "f16"),
                    "parallel": int(self.param_parallel_dropdown.value or "1"),
                    "threads": threads_val,
                    "temperature": temp_val,
                    "flash_attn": bool(self.param_fa_switch.value),
                    "extra_args": (self.param_extra_tf.value or "").strip(),
                    "keep_alive_minutes": int(self.keep_alive_dropdown.value or "15"),
                }
            )
            self._refresh_max_tokens_chip_label()
            hf_mirror_val = (self.param_hf_mirror_tf.value or "").strip() or "https://hf-mirror.com"
            if not hf_mirror_val.startswith(("http://", "https://")):
                hf_mirror_val = f"https://{hf_mirror_val}"
            self.config_service.set_config_value("local_ai_hf_mirror", hf_mirror_val.rstrip("/"))
            self.compute_policy_txt.value = self._format_compute_policy_summary()
            self._safe_update()
            self._toast("已保存启动参数，下次对话时按需重新加载模型")
        except Exception as exc:
            self._toast(f"参数格式有误：{exc}", error=True)

    def _open_model_params_dialog(self, model_record: dict[str, Any]) -> None:
        if not self._saved_page:
            return
        mid = model_record["id"]
        ov = self.engine_service.get_model_override(mid)
        clean_title = _friendly_model_name(str(model_record.get("title") or mid))

        cur_cap = str(model_record.get("capability") or "chat")
        cap_dd = workspace_dropdown(
            label="模型主模态（默认结合 GGUF 二进制头与附属编码器自动识别）",
            width=260,
            value=cur_cap,
            options=[
                ft.dropdown.Option("chat", "文本对话 (文字输入 -> 文字输出)"),
                ft.dropdown.Option("vision", "视觉多模态 (文字/图片/视频输入 -> 文字输出)"),
                ft.dropdown.Option("image_gen", "图片生成 (文字/图片输入 -> 图片输出)"),
                ft.dropdown.Option("video_gen", "视频生成 (文字/图片输入 -> 视频输出)"),
                ft.dropdown.Option("tts", "语音生成 (文字/语音输入 -> 语音输出)"),
                ft.dropdown.Option("music_gen", "音乐创作 (文字输入 -> 音乐输出)"),
                ft.dropdown.Option("svg", "矢量图 (图转 SVG / 文生 SVG)"),
            ],
        )
        meta = _enrich_record_gguf_meta(model_record)
        native_ctx = int(meta.get("context_length") or 0)
        dyn_ctx_opts: list[ft.dropdown.Option] = [
            ft.dropdown.Option("", "跟随全局默认"),
            ft.dropdown.Option("-1", "跟随模型 · 按需扩展"),
            ft.dropdown.Option("0", "固定使用模型原生上限"),
        ]
        dyn_ctx_keys: set[str] = {"", "-1", "0"}
        std_tiers = [2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576]
        if native_ctx > 0:
            for t in std_tiers:
                if t < native_ctx:
                    dyn_ctx_opts.append(ft.dropdown.Option(str(t), format_ctx_label(t)))
                    dyn_ctx_keys.add(str(t))
            dyn_ctx_opts.append(
                ft.dropdown.Option(str(native_ctx), f"模型原生上限 ({format_ctx_label(native_ctx)})")
            )
            dyn_ctx_keys.add(str(native_ctx))
        else:
            for t in std_tiers[1:]:
                dyn_ctx_opts.append(ft.dropdown.Option(str(t), format_ctx_label(t)))
                dyn_ctx_keys.add(str(t))
        dyn_ctx_opts.append(ft.dropdown.Option("custom", "自定义任意长度…"))

        ov_ctx_raw = str(ov.get("ctx_size", "")) if "ctx_size" in ov else ""
        ov_is_custom = bool(ov_ctx_raw) and (ov_ctx_raw not in dyn_ctx_keys)
        custom_ctx_tf = workspace_text_field(
            label="自定义上下文 (支持填 96k / 262144 等)",
            hint_text=f"如 {native_ctx or 131072}",
            value=ov_ctx_raw if ov_is_custom else str(native_ctx or 131072),
            width=225,
            visible=ov_is_custom,
        )

        def _on_dlg_ctx_change(_e=None) -> None:
            custom_ctx_tf.visible = ctx_dd.value == "custom"
            if self._saved_page:
                self._saved_page.update()

        ctx_dd = workspace_dropdown(
            label="专属上下文长度",
            width=215,
            value="custom" if ov_is_custom else ov_ctx_raw,
            options=dyn_ctx_opts,
            on_select=_on_dlg_ctx_change,
        )
        kv_dd = workspace_dropdown(
            label="专属 KV 缓存精度",
            width=205,
            value=str(ov.get("kv_cache_type", "")),
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("f16", "标准 F16"),
                ft.dropdown.Option("q8_0", "省内存 Q8_0"),
                ft.dropdown.Option("q4_0", "极致省内存 Q4_0"),
            ],
        )
        _dlg_mtok_keys = {"", "0", "1024", "2048", "4096", "8192", "16384", "32768"}
        ov_mtok_raw = ("0" if int(ov["max_tokens"]) <= 0 else str(int(ov["max_tokens"]))) if "max_tokens" in ov else ""
        ov_mtok_custom = bool(ov_mtok_raw) and (ov_mtok_raw not in _dlg_mtok_keys)
        custom_mtok_tf = workspace_text_field(
            label="自定义最大输出 (如 6000 / 12k)",
            hint_text="如 6144",
            value=ov_mtok_raw if ov_mtok_custom else "6144",
            width=210,
            visible=ov_mtok_custom,
        )

        def _on_dlg_mtok_change(_e=None) -> None:
            custom_mtok_tf.visible = mtok_dd.value == "custom"
            if self._saved_page:
                self._saved_page.update()

        mtok_dd = workspace_dropdown(
            label="专属最大输出 (Output Tokens)",
            width=225,
            value="custom" if ov_mtok_custom else ov_mtok_raw,
            options=[
                ft.dropdown.Option("", "跟随全局默认"),
                ft.dropdown.Option("1024", "1K (1024)"),
                ft.dropdown.Option("2048", "2K (2048)"),
                ft.dropdown.Option("4096", "4K (4096 · 推荐)"),
                ft.dropdown.Option("8192", "8K (8192)"),
                ft.dropdown.Option("16384", "16K (16384)"),
                ft.dropdown.Option("32768", "32K (32768)"),
                ft.dropdown.Option("0", "自动不限 (填满上下文)"),
                ft.dropdown.Option("custom", "自定义输出长度…"),
            ],
            on_select=_on_dlg_mtok_change,
        )
        ctx_hint_txt = ft.Text(
            (
                f"检测到该模型原生训练最大上下文为 {format_ctx_label(native_ctx)}（{native_ctx:,} tokens）。"
                "按需模式在对话变长时重新加载并扩容。固定大窗口会占用更多内存，可能降低生成速度。"
            )
            if native_ctx > 0
            else "支持直接填写数字（如 131072）或 k/m 简写（如 128k、1m）。",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        ngl_tf = workspace_text_field(
            label="专属 GPU 层数（留空跟随全局，-1 全量 GPU，0 纯 CPU）",
            value="" if "n_gpu_layers" not in ov else str(ov["n_gpu_layers"]),
        )
        extra_tf = workspace_text_field(
            label="专属附加启动参数（选填）",
            hint_text="如 --rope-scale 2",
            value=str(ov.get("extra_args", "")),
        )

        def _save(_e) -> None:
            try:
                new_cap = str(cap_dd.value or cur_cap)
                # 保留通过本地 API 配置、此对话框未提供编辑入口的参数。
                new_ov = dict(ov)
                for field in ("ctx_size", "max_tokens", "kv_cache_type", "extra_args"):
                    new_ov.pop(field, None)
                if ctx_dd.value == "custom":
                    new_ov["ctx_size"] = parse_ctx_size_input(custom_ctx_tf.value, default=native_ctx or 131072)
                elif ctx_dd.value != "" and ctx_dd.value is not None:
                    new_ov["ctx_size"] = parse_ctx_size_input(ctx_dd.value, default=8192)
                if mtok_dd.value == "custom":
                    new_ov["max_tokens"] = parse_max_tokens_input(custom_mtok_tf.value, default=4096)
                elif mtok_dd.value != "" and mtok_dd.value is not None:
                    new_ov["max_tokens"] = parse_max_tokens_input(mtok_dd.value, default=4096)
                if kv_dd.value:
                    new_ov["kv_cache_type"] = str(kv_dd.value)
                layers_text = (ngl_tf.value or "").strip()
                if layers_text != str(ov.get("n_gpu_layers", "")):
                    new_ov.pop("device_mode", None)
                    new_ov.pop("n_gpu_layers", None)
                    if layers_text:
                        layers = int(layers_text)
                        if layers < -1:
                            raise ValueError("GPU 层数应为 -1、0 或正整数")
                        new_ov["n_gpu_layers"] = layers
                if (extra_tf.value or "").strip():
                    new_ov["extra_args"] = extra_tf.value.strip()
                if new_cap != cur_cap:
                    self.gguf_service.update_installed_model_capability(mid, new_cap)
                    if self._selected_model_id == mid:
                        self._sync_composer_for_capability()
                        self._render_current_conversation()
                self.engine_service.save_model_override(mid, new_ov)
                self._refresh_max_tokens_chip_label()
                self._render_installed_list()
                close_dialog(self._saved_page, dlg)
                self._safe_update()
                self._toast(f"已保存「{clean_title}」的模型设置")
            except Exception as exc:
                self._toast(f"上下文或参数格式有误：{exc}", error=True)

        def _reset(_e) -> None:
            self.engine_service.save_model_override(mid, {})
            self._refresh_max_tokens_chip_label()
            self._render_installed_list()
            close_dialog(self._saved_page, dlg)
            self._safe_update()
            self._toast("已恢复为全局默认参数")

        dlg = workspace_dialog(
            self._saved_page,
            title=f"模型设置 · {clean_title}",
            icon=ft.Icons.TUNE_ROUNDED,
            width=480,
            content=ft.Column(
                controls=[
                    cap_dd,
                    ft.Row([ctx_dd, custom_ctx_tf, kv_dd], spacing=10, run_spacing=8, wrap=True),
                    ft.Row([mtok_dd, custom_mtok_tf], spacing=10, run_spacing=8, wrap=True),
                    ctx_hint_txt,
                    ngl_tf,
                    extra_tf,
                ],
                spacing=10,
                tight=True,
            ),
            actions=[
                *([ft.TextButton(
                    "会话用量与摘要",
                    on_click=lambda _: (close_dialog(self._saved_page, dlg), self._show_context_details(self._current_session())),
                )] if mid == self._selected_model_id and cur_cap in ("chat", "vision") else []),
                ft.TextButton("恢复默认", on_click=_reset),
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("保存", on_click=_save),
            ],
        )
        self._saved_page.show_dialog(dlg)
