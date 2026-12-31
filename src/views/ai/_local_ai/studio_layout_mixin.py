# -*- coding: utf-8 -*-
"""本地 AI 视图：顶层导航与对话工作台、模型市场、已安装管理面板 UI 构建。"""

from __future__ import annotations

import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import (
    WORKSPACE_CONTROL_HEIGHT,
    WorkspaceActionPill,
    workspace_switch,
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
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
from ._compat import reveal_in_file_manager
from .helpers import ROLE_PRESETS


class LocalAiStudioLayoutMixin:
    """本地 AI 视图：顶层导航与对话工作台、模型市场、已安装管理面板 UI 构建。"""

    def _build_ui(self) -> None:
        self._last_top_bar_width: float = 0.0
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("studio", "对话创作", ft.Icons.AUTO_AWESOME_OUTLINED),
                ("media", "媒体库", ft.Icons.PERM_MEDIA_OUTLINED),
                ("market", "模型广场", ft.Icons.STOREFRONT_OUTLINED),
                ("installed", "我的模型", ft.Icons.STORAGE_OUTLINED),
                ("mcp", "MCP 工具", ft.Icons.EXTENSION_OUTLINED),
                ("server", "服务设置", ft.Icons.TUNE_ROUNDED),
            ],
            "studio",
            self._on_mode_change,
        )

        self.model_dropdown = workspace_dropdown(
            width=212,
            height=WORKSPACE_CONTROL_HEIGHT,
            fixed_width=True,
            text_size=12.5,
            hint_text="选择模型",
            options=[],
            visible=False,
            on_select=self._on_model_select,
        )

        # 顶栏实时下载进度胶囊（跨标签页随时可见，点击直达「我的模型」管理下载）
        self._top_dl_icon = ft.Icon(ft.Icons.DOWNLOADING_ROUNDED, size=14, color=ft.Colors.ON_PRIMARY_CONTAINER)
        self._top_dl_txt = ft.Text(
            "",
            size=11,
            weight=ft.FontWeight.W_600,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
            no_wrap=True,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.top_dl_pill_btn = SurfaceContainer(
            surface_role="card",
            height=30,
            visible=False,
            ink=True,
            border_radius=15,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            tooltip="点击前往「我的模型」查看进度、暂停或续传下载",
            on_click=lambda _: self._switch_to_mode("installed"),
            content=ft.Row(
                [self._top_dl_icon, self._top_dl_txt],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self._init_gen_queue_ui_controls()

        # 仅当模型常驻内存时才显示「释放内存」按钮，跟随自定义外观且窄窗口自动折叠文字
        self.load_btn = WorkspaceActionPill(
            "释放内存",
            ft.Icons.POWER_SETTINGS_NEW_ROUNDED,
            self._on_toggle_load_click,
            tooltip="关闭后台运行中的模型并释放占用的电脑内存",
            visible=False,
        )

        self.toggle_sidebar_icon_btn = ft.IconButton(
            icon=ft.Icons.VIEW_SIDEBAR_OUTLINED,
            icon_size=16,
            width=34,
            height=34,
            padding=0,
            tooltip="收起 / 展开历史对话侧栏",
            on_click=self._on_toggle_sidebar,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=6),
                bgcolor=ft.Colors.TRANSPARENT,
                color=ft.Colors.PRIMARY,
                padding=0,
            ),
        )
        self.toggle_sidebar_btn = SurfaceContainer(
            surface_role="input",
            width=WORKSPACE_CONTROL_HEIGHT,
            height=WORKSPACE_CONTROL_HEIGHT,
            border_radius=7,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            alignment=ft.Alignment.CENTER,
            content=self.toggle_sidebar_icon_btn,
        )

        self.top_bar = ft.Container(
            height=36,
            on_size_change=self._on_top_bar_resize,
            content=ft.Row(
                controls=[
                    self.mode_tabs,
                    ft.Container(
                        content=ft.Row(
                            controls=[
                                self.top_queue_pill_btn,
                                self.top_dl_pill_btn,
                                self.model_dropdown,
                                self.load_btn,
                                self.toggle_sidebar_btn,
                            ],
                            spacing=6,
                            scroll=ft.ScrollMode.AUTO,
                            alignment=ft.MainAxisAlignment.END,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        expand=True,
                        alignment=ft.Alignment.CENTER_RIGHT,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.studio_pane = self._build_studio_pane()
        self.media_pane = self._build_media_pane()
        self.market_pane = self._build_market_pane()
        self.installed_pane = self._build_installed_pane()
        self.mcp_pane = self._build_mcp_pane()
        self.server_pane = self._build_server_pane()
        self.media_pane.visible = False
        self.market_pane.visible = False
        self.installed_pane.visible = False
        self.mcp_pane.visible = False
        self.server_pane.visible = False

        self.content = ft.Column(
            controls=[
                self.top_bar,
                self.studio_pane,
                self.media_pane,
                self.market_pane,
                self.installed_pane,
                self.mcp_pane,
                self.server_pane,
            ],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def _on_top_bar_resize(self, e) -> None:
        try:
            w = float(getattr(e, "width", 0) or 0)
        except (TypeError, ValueError):
            return
        if w <= 0:
            return
        self._last_top_bar_width = w
        self._apply_top_bar_responsive_layout(do_update=True)

    def _apply_top_bar_responsive_layout(self, *, do_update: bool = False) -> bool:
        w = float(getattr(self, "_last_top_bar_width", 0.0) or 0.0)
        if w <= 0:
            return False
        narrow = w < 830.0
        changed = self.load_btn.set_compact(narrow, do_update=do_update)
        target_dd_w = 160 if narrow else 212
        if self.model_dropdown.width != target_dd_w:
            self.model_dropdown.width = target_dd_w
            changed = True
            if do_update:
                self._safe_update(self.model_dropdown)

        right_w = 0.0
        if self.toggle_sidebar_btn.visible:
            right_w += 38.0
        if self.model_dropdown.visible:
            right_w += float(self.model_dropdown.width or 212) + 8.0
        if self.load_btn.visible:
            right_w += 40.0 if self.load_btn.is_compact else 94.0
        if self.top_dl_pill_btn.visible:
            right_w += 210.0
        if getattr(self, "top_queue_pill_btn", None) is not None and self.top_queue_pill_btn.visible:
            right_w += 180.0
        both_pills = self.top_dl_pill_btn.visible and (
            getattr(self, "top_queue_pill_btn", None) is not None and self.top_queue_pill_btn.visible
        )
        if both_pills and w < 1290.0:
            if self.load_btn.set_compact(True, do_update=do_update):
                changed = True
            target_dd_w = min(target_dd_w, 152)
            if self.model_dropdown.width != target_dd_w:
                self.model_dropdown.width = target_dd_w
                changed = True
                if do_update:
                    self._safe_update(self.model_dropdown)
        avail_tabs = max(140.0, w - right_w - 16.0)
        tabs_changed = self.mode_tabs.set_available_width(avail_tabs, do_update=do_update)
        return changed or tabs_changed

    def _build_studio_pane(self) -> ft.Container:
        self.role_dropdown = workspace_dropdown(
            label="助手角色",
            expand=True,
            value=self._role_key,
            options=[ft.dropdown.Option(k, v[0]) for k, v in ROLE_PRESETS.items()],
            on_select=self._on_role_change,
        )

        self.session_list_col = ft.Column(
            spacing=5,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        clear_sessions_btn = SurfaceContainer(
            surface_role="input",
            width=34,
            height=34,
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            alignment=ft.Alignment.CENTER,
            content=ft.IconButton(
                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                icon_size=15.5,
                width=32,
                height=32,
                padding=0,
                tooltip="清空历史记录",
                on_click=self._on_clear_all_sessions,
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=7),
                    bgcolor=ft.Colors.TRANSPARENT,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    padding=0,
                ),
            ),
        )

        self.session_sidebar = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.FilledTonalButton(
                                "新建对话",
                                icon=ft.Icons.ADD_COMMENT_OUTLINED,
                                height=34,
                                expand=True,
                                style=ft.ButtonStyle(
                                    shape=ft.RoundedRectangleBorder(radius=8),
                                    padding=ft.Padding.symmetric(horizontal=10, vertical=0),
                                ),
                                on_click=self._on_new_session,
                            ),
                            clear_sessions_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row([self.role_dropdown], spacing=0),
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.45, ft.Colors.OUTLINE_VARIANT)),
                    self.session_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            width=212,
        )

        self.welcome_box = ft.Container(expand=True, alignment=ft.Alignment.CENTER)
        self._chat_previous = ft.IconButton(
            ft.Icons.KEYBOARD_ARROW_UP_ROUNDED, tooltip="查看更早的消息", icon_size=18,
            width=30, height=30, padding=0, on_click=lambda _: self._move_chat_window(-1),
        )
        self._chat_next = ft.IconButton(
            ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED, tooltip="查看更新的消息", icon_size=18,
            width=30, height=30, padding=0, on_click=lambda _: self._move_chat_window(1),
        )
        self._chat_range = ft.Text(size=11, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        self._chat_latest = ft.TextButton(
            "回到最新", icon=ft.Icons.VERTICAL_ALIGN_BOTTOM_ROUNDED,
            height=30, on_click=lambda _: self._move_chat_window(0),
        )
        self._chat_nav = ft.Row(
            [self._chat_previous, self._chat_range, self._chat_next, self._chat_latest],
            alignment=ft.MainAxisAlignment.CENTER, spacing=4, visible=False,
        )
        # 使用有界 Column 以支持高度不同的 Markdown、媒体气泡按 ScrollKey 定位。
        self.messages_col = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=False,
            scroll_interval=60,
            on_scroll=self._handle_chat_scroll,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # 附件预览条
        self.attachments_row = ft.Row(spacing=6, run_spacing=4, wrap=True, visible=False)

        self._fixed_img_size_opts: tuple[tuple[str, str], ...] = (
            ("512x512", "512 × 512 (1:1 快速)"),
            ("768x768", "768 × 768 (1:1 标准)"),
            ("1024x1024", "1024 × 1024 (1:1 高清)"),
            ("1024x576", "1024 × 576 (16:9 横屏)"),
            ("1280x720", "1280 × 720 (16:9 720P)"),
            ("576x1024", "576 × 1024 (9:16 竖屏)"),
            ("720x1280", "720 × 1280 (9:16 竖版高清)"),
            ("896x672", "896 × 672 (4:3 横版)"),
            ("672x896", "672 × 896 (3:4 竖版)"),
            ("1344x768", "1344 × 768 (宽幅海报)"),
            ("custom", "自定义宽高 (px)…"),
        )
        self._fixed_vid_size_opts: tuple[tuple[str, str], ...] = (
            ("480x272", "480 × 272 (16:9 极速预览)"),
            ("640x368", "640 × 368 (16:9 轻量横屏)"),
            ("832x480", "832 × 480 (16:9 480P 标准)"),
            ("1280x720", "1280 × 720 (16:9 720P 高清)"),
            ("272x480", "272 × 480 (9:16 极速竖屏)"),
            ("480x832", "480 × 832 (9:16 480P 竖屏)"),
            ("720x1280", "720 × 1280 (9:16 720P 竖屏)"),
            ("512x512", "512 × 512 (1:1 方形)"),
            ("768x768", "768 × 768 (1:1 高清方形)"),
            ("custom", "自定义宽高 (px)…"),
        )
        self._fixed_vid_dur_opts: tuple[tuple[str, str], ...] = (
            ("0.5", "约 0.5 秒（极速试镜）"),
            ("1.0", "1 秒（推荐短片）"),
            ("2.0", "2 秒（标准动态）"),
            ("3.0", "3 秒（较长镜头）"),
            ("5.0", "5 秒（长镜头）"),
            ("custom", "自定义秒数…"),
        )
        def _load_choice(key: str, allowed: set[str], default: str) -> str:
            raw = str(self.config_service.get_config_value(key, default) or "").strip()
            return raw if raw in allowed else default

        def _load_text(key: str, default: str) -> str:
            raw = str(self.config_service.get_config_value(key, default) or "").strip()
            return raw or default

        _img_size_keys = {k for k, _ in self._fixed_img_size_opts}
        _vid_size_keys = {k for k, _ in self._fixed_vid_size_opts}
        _vid_dur_keys = {k for k, _ in self._fixed_vid_dur_opts}
        _img_step_keys = {"4", "8", "20", "28", "40", "custom"}
        _img_strength_keys = {"0.45", "0.65", "0.72", "0.85"}
        _img_fmt_keys = {"png", "jpg", "webp"}
        _vid_step_keys = {"10", "15", "25", "35"}
        _vid_fmt_keys = {"mp4", "mov", "mkv", "webm", "gif", "webp"}

        self._saved_t2i_res: str = _load_choice("local_ai_img_res", _img_size_keys, "768x768")
        self._saved_t2v_res: str = _load_choice("local_ai_vid_res", _vid_size_keys, "480x272")
        self._saved_t2v_dur: str = _load_choice("local_ai_vid_dur", _vid_dur_keys, "1.0")
        _init_img_steps = _load_choice("local_ai_img_steps", _img_step_keys, "8")
        _init_img_strength = _load_choice("local_ai_img_strength", _img_strength_keys, "0.72")
        _init_img_fmt = _load_choice("local_ai_img_format", _img_fmt_keys, "png")
        _init_vid_steps = _load_choice("local_ai_vid_steps", _vid_step_keys, "15")
        _init_vid_fmt = _load_choice("local_ai_vid_format", _vid_fmt_keys, "mp4")

        # AI 绘画工具栏（挂载参考图后在下拉框中动态开放「跟随原图尺寸」，不强行覆盖当前已选参数）
        self.aspect_dropdown = workspace_dropdown(
            label="图像分辨率",
            width=216,
            value=self._saved_t2i_res,
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts],
            on_select=self._on_img_resolution_change,
        )
        self.img_custom_w_tf = workspace_text_field(
            label="宽(px)",
            hint_text="1024",
            value=_load_text("local_ai_img_custom_w", "1024"),
            width=84,
            visible=self._saved_t2i_res == "custom",
            on_blur=self._on_img_custom_dim_commit,
            on_submit=self._on_img_custom_dim_commit,
        )
        self.img_custom_h_tf = workspace_text_field(
            label="高(px)",
            hint_text="1024",
            value=_load_text("local_ai_img_custom_h", "1024"),
            width=84,
            visible=self._saved_t2i_res == "custom",
            on_blur=self._on_img_custom_dim_commit,
            on_submit=self._on_img_custom_dim_commit,
        )
        self.steps_dropdown = workspace_dropdown(
            label="采样步数",
            width=156,
            value=_init_img_steps,
            options=[
                ft.dropdown.Option("4", "4 步 (Turbo 极速)"),
                ft.dropdown.Option("8", "8 步 (蒸馏快速)"),
                ft.dropdown.Option("20", "20 步 (标准采样)"),
                ft.dropdown.Option("28", "28 步 (精细采样)"),
                ft.dropdown.Option("40", "40 步 (高精慢绘)"),
                ft.dropdown.Option("custom", "自定义步数…"),
            ],
            on_select=self._on_img_steps_change,
        )
        self.img_custom_steps_tf = workspace_text_field(
            label="步数",
            hint_text="25",
            value=_load_text("local_ai_img_custom_steps", "25"),
            width=76,
            visible=_init_img_steps == "custom",
            on_blur=self._on_img_custom_steps_commit,
            on_submit=self._on_img_custom_steps_commit,
        )
        self.init_img_btn = ft.OutlinedButton(
            "参考图",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传参考图片生成新画面",
            on_click=self._on_pick_init_image,
        )
        self.img_strength_dropdown = workspace_dropdown(
            label="重绘幅度",
            width=158,
            value=_init_img_strength,
            visible=False,
            disabled=True,
            options=[
                ft.dropdown.Option("0.45", "0.45 (保留原构图)"),
                ft.dropdown.Option("0.65", "0.65 (均衡重绘)"),
                ft.dropdown.Option("0.72", "0.72 (推荐幅度)"),
                ft.dropdown.Option("0.85", "0.85 (大幅重构)"),
            ],
            on_select=self._on_img_strength_change,
        )
        self.img_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=136,
            value=_init_img_fmt,
            options=[
                ft.dropdown.Option("png", "PNG (无损)"),
                ft.dropdown.Option("jpg", "JPG (高画质)"),
                ft.dropdown.Option("webp", "WebP (轻量)"),
            ],
            on_select=self._on_img_format_change,
        )
        self.img_ref_hint_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.image_gen_bar = ft.Row(
            controls=[
                self.aspect_dropdown,
                self.img_custom_w_tf,
                self.img_custom_h_tf,
                self.steps_dropdown,
                self.img_custom_steps_tf,
                self.img_format_dropdown,
                self.init_img_btn,
                self.img_strength_dropdown,
                self.img_ref_hint_txt,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 视频工具栏（挂载参考素材后在下拉框中动态开放「跟随参考比例 / 时长」，不强行覆盖当前已选参数）
        self.video_aspect_dropdown = workspace_dropdown(
            label="视频分辨率",
            width=256,
            value=self._saved_t2v_res,
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts],
            on_select=self._on_vid_resolution_change,
        )
        self.vid_custom_w_tf = workspace_text_field(
            label="宽(px)",
            hint_text="832",
            value=_load_text("local_ai_vid_custom_w", "832"),
            width=84,
            visible=self._saved_t2v_res == "custom",
            on_blur=self._on_vid_custom_dim_commit,
            on_submit=self._on_vid_custom_dim_commit,
        )
        self.vid_custom_h_tf = workspace_text_field(
            label="高(px)",
            hint_text="480",
            value=_load_text("local_ai_vid_custom_h", "480"),
            width=84,
            visible=self._saved_t2v_res == "custom",
            on_blur=self._on_vid_custom_dim_commit,
            on_submit=self._on_vid_custom_dim_commit,
        )
        self.video_frames_dropdown = workspace_dropdown(
            label="视频时长",
            width=184,
            value=self._saved_t2v_dur,
            options=[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts],
            on_select=self._on_video_duration_change,
        )
        self.video_custom_sec_tf = workspace_text_field(
            label="自定义(秒)",
            hint_text="如 1.5",
            value=_load_text("local_ai_vid_custom_sec", "2.5"),
            width=88,
            visible=self._saved_t2v_dur == "custom",
            on_blur=self._on_vid_custom_sec_commit,
            on_submit=self._on_vid_custom_sec_commit,
        )
        self.video_steps_dropdown = workspace_dropdown(
            label="采样步数",
            width=142,
            value=_init_vid_steps,
            options=[
                ft.dropdown.Option("10", "10 步 (快速)"),
                ft.dropdown.Option("15", "15 步 (推荐)"),
                ft.dropdown.Option("25", "25 步 (精细)"),
                ft.dropdown.Option("35", "35 步 (高精)"),
            ],
            on_select=self._on_video_steps_change,
        )
        self.video_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=154,
            value=_init_vid_fmt,
            options=[
                ft.dropdown.Option("mp4", "MP4 (通用)"),
                ft.dropdown.Option("mov", "MOV (苹果/剪辑)"),
                ft.dropdown.Option("mkv", "MKV (无损封装)"),
                ft.dropdown.Option("webm", "WebM (VP9 网页)"),
                ft.dropdown.Option("gif", "GIF (动图)"),
                ft.dropdown.Option("webp", "WebP (轻量动图)"),
            ],
            on_select=self._on_video_format_change,
        )
        self.video_init_btn = ft.OutlinedButton(
            "首帧图片",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传首帧图片生成动态视频",
            on_click=self._on_pick_init_image,
        )
        self.video_end_btn = ft.OutlinedButton(
            "尾帧图片",
            icon=ft.Icons.FILTER_FRAMES_OUTLINED,
            tooltip="上传结尾画面图片（首尾帧过渡生成视频）",
            visible=False,
            on_click=self._on_pick_end_image,
        )
        self.video_ref_vid_btn = ft.OutlinedButton(
            "参考视频",
            icon=ft.Icons.VIDEO_LIBRARY_OUTLINED,
            tooltip="上传参考视频或动作控制视频（后台自动对齐帧率与安全时长）",
            visible=False,
            on_click=self._on_pick_ref_videos,
        )
        self.video_ref_aud_btn = ft.OutlinedButton(
            "参考音频",
            icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
            tooltip="上传参考音频或人物驱动语音（后台自动转标准 WAV）",
            visible=False,
            on_click=self._on_pick_ref_audios,
        )
        self.vid_ref_hint_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self.video_gen_bar = ft.Row(
            controls=[
                self.video_aspect_dropdown,
                self.vid_custom_w_tf,
                self.vid_custom_h_tf,
                self.video_frames_dropdown,
                self.video_custom_sec_tf,
                self.video_steps_dropdown,
                self.video_format_dropdown,
                self.video_init_btn,
                self.video_end_btn,
                self.video_ref_vid_btn,
                self.video_ref_aud_btn,
                self.vid_ref_hint_txt,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 语音合成与零样本声音克隆工具栏（支持显式/自定义采样率、格式、保调语速与克隆音色）
        self.tts_lang_dropdown = workspace_dropdown(
            label="语种",
            width=114,
            value="",
            options=[
                ft.dropdown.Option("", "自动识别"),
                ft.dropdown.Option("zh", "中文"),
                ft.dropdown.Option("en", "英文"),
                ft.dropdown.Option("yue", "粤语"),
                ft.dropdown.Option("ja", "日文"),
                ft.dropdown.Option("ko", "韩文"),
                ft.dropdown.Option("fr", "法语"),
                ft.dropdown.Option("de", "德语"),
            ],
        )
        self.tts_sr_dropdown = workspace_dropdown(
            label="采样率",
            width=176,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生采样率 (默认)"),
                ft.dropdown.Option("16000", "16000 Hz (16kHz 语音)"),
                ft.dropdown.Option("22050", "22050 Hz (22.05kHz)"),
                ft.dropdown.Option("24000", "24000 Hz (24kHz 人声)"),
                ft.dropdown.Option("44100", "44100 Hz (44.1kHz CD级)"),
                ft.dropdown.Option("48000", "48000 Hz (48kHz 影视级)"),
                ft.dropdown.Option("custom", "自定义采样率…"),
            ],
            on_select=self._on_tts_sr_change,
        )
        self.tts_custom_sr_tf = workspace_text_field(
            label="采样率(Hz)",
            value="32000",
            width=96,
            visible=False,
            tooltip="输入自定义采样率（8000 ~ 192000 Hz）",
        )
        self.tts_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=158,
            value="wav",
            options=[
                ft.dropdown.Option("wav", "WAV (无损 PCM)"),
                ft.dropdown.Option("mp3", "MP3 (320kbps)"),
                ft.dropdown.Option("flac", "FLAC (无损压缩)"),
                ft.dropdown.Option("m4a", "M4A (AAC 256k)"),
            ],
        )
        self.tts_speed_dropdown = workspace_dropdown(
            label="语速",
            width=150,
            value="1.0",
            options=[
                ft.dropdown.Option("0.75", "0.75x (慢速)"),
                ft.dropdown.Option("0.9", "0.9x (舒缓)"),
                ft.dropdown.Option("1.0", "1.0x (标准原速)"),
                ft.dropdown.Option("1.15", "1.15x (轻快)"),
                ft.dropdown.Option("1.25", "1.25x (快速)"),
                ft.dropdown.Option("1.5", "1.5x (倍速)"),
                ft.dropdown.Option("custom", "自定义倍速…"),
            ],
            on_select=self._on_tts_speed_change,
        )
        self.tts_custom_speed_tf = workspace_text_field(
            label="倍速",
            value="1.1",
            width=76,
            visible=False,
            tooltip="输入自定义语速倍率（0.5 ~ 2.0，自动保调不变声）",
        )
        self.tts_voice_dropdown = workspace_dropdown(
            label="预置音色",
            width=236,
            value="",
            options=[
                ft.dropdown.Option("", "自动匹配默认音色"),
                ft.dropdown.Option("__custom__", "自定义音色代号…"),
            ],
            on_select=self._on_tts_voice_select,
        )
        self.delete_voice_preset_btn = ft.IconButton(
            ft.Icons.DELETE_OUTLINE_ROUNDED,
            icon_size=18,
            visible=False,
            tooltip="从常用音色库移除当前选中音色",
            on_click=self._on_delete_selected_voice_preset,
        )
        self.tts_voice_tf = workspace_text_field(
            label="自定义音色代号",
            hint_text="如 af_heart / default",
            width=165,
            visible=False,
        )
        self.pick_speaker_btn = ft.OutlinedButton(
            "上传参考人声（克隆音色）",
            icon=ft.Icons.MIC_NONE_ROUNDED,
            tooltip="上传一段 3~15 秒清晰 WAV/MP3 人声样本，即可离线克隆该声音朗读下方文字",
            on_click=self._on_pick_speaker_audio,
        )
        self.save_voice_preset_btn = ft.OutlinedButton(
            "存入音色库",
            icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
            visible=False,
            tooltip="将当前参考人声保存到本地常用音色库，供所有克隆语音模型下拉直接选用",
            on_click=lambda _: self._open_save_voice_preset_dialog(),
        )
        self.tts_ref_text_tf = workspace_text_field(
            label="参考音频原台词（选填，提升克隆还原度）",
            hint_text="填写参考音频里说的原话…",
            width=240,
            visible=False,
        )
        self.tts_bar = ft.Row(
            controls=[
                self.tts_lang_dropdown,
                self.tts_sr_dropdown,
                self.tts_custom_sr_tf,
                self.tts_format_dropdown,
                self.tts_speed_dropdown,
                self.tts_custom_speed_tf,
                self.tts_voice_dropdown,
                self.delete_voice_preset_btn,
                self.tts_voice_tf,
                self.pick_speaker_btn,
                self.save_voice_preset_btn,
                self.tts_ref_text_tf,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # AI 音乐词曲编配工具栏（支持显式/自定义时长、采样率、声道与导出格式）
        self.music_dur_dropdown = workspace_dropdown(
            label="音乐时长",
            width=172,
            value="15",
            options=[
                ft.dropdown.Option("6", "6 秒 (短小动机)"),
                ft.dropdown.Option("15", "15 秒 (推荐片段)"),
                ft.dropdown.Option("30", "30 秒 (标准乐段)"),
                ft.dropdown.Option("60", "60 秒 (完整主副歌)"),
                ft.dropdown.Option("90", "90 秒 (长曲编排)"),
                ft.dropdown.Option("custom", "自定义时长(秒)…"),
            ],
            on_select=self._on_music_dur_change,
        )
        self.music_custom_dur_tf = workspace_text_field(
            label="时长(秒)",
            value="20",
            width=84,
            visible=False,
            tooltip="输入目标音乐时长（3 ~ 180 秒）",
        )
        self.music_sr_dropdown = workspace_dropdown(
            label="采样率",
            width=178,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生采样率 (默认)"),
                ft.dropdown.Option("32000", "32000 Hz (32kHz)"),
                ft.dropdown.Option("44100", "44100 Hz (44.1kHz CD级)"),
                ft.dropdown.Option("48000", "48000 Hz (48kHz 母带级)"),
                ft.dropdown.Option("custom", "自定义采样率…"),
            ],
            on_select=self._on_music_sr_change,
        )
        self.music_custom_sr_tf = workspace_text_field(
            label="采样率(Hz)",
            value="48000",
            width=96,
            visible=False,
            tooltip="输入自定义采样率（8000 ~ 192000 Hz）",
        )
        self.music_channels_dropdown = workspace_dropdown(
            label="声道",
            width=136,
            value="0",
            options=[
                ft.dropdown.Option("0", "原生声道 (默认)"),
                ft.dropdown.Option("2", "立体声 (2.0 ch)"),
                ft.dropdown.Option("1", "单声道 (1.0 ch)"),
            ],
        )
        self.music_format_dropdown = workspace_dropdown(
            label="输出格式",
            width=158,
            value="wav",
            options=[
                ft.dropdown.Option("wav", "WAV (无损 PCM)"),
                ft.dropdown.Option("mp3", "MP3 (320kbps)"),
                ft.dropdown.Option("flac", "FLAC (无损压缩)"),
                ft.dropdown.Option("m4a", "M4A (AAC 256k)"),
            ],
        )
        self.music_spec_row = ft.Row(
            controls=[
                self.music_dur_dropdown,
                self.music_custom_dur_tf,
                self.music_sr_dropdown,
                self.music_custom_sr_tf,
                self.music_channels_dropdown,
                self.music_format_dropdown,
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.music_tags_tf = workspace_text_field(
            label="曲风与乐器编配",
            hint_text="例如：Genre: acoustic pop, warm female vocal, guitar and piano, 96 BPM",
            value="Genre: acoustic pop, warm vocal, fingerstyle guitar and soft piano, 96 BPM",
        )
        self.music_bar = ft.Column(
            controls=[self.music_spec_row, self.music_tags_tf],
            spacing=6,
            tight=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # 图转矢量 SVG（如 Unlimited-SVG）专用工具栏
        self.svg_temp_dropdown = workspace_dropdown(
            label="重绘风格",
            width=240,
            value="0.0",
            options=[
                ft.dropdown.Option("0.0", "精准还原 (图标/线稿/图表 · T=0)"),
                ft.dropdown.Option("0.3", "均衡重绘 (扁平插画 · T=0.3)"),
                ft.dropdown.Option("0.6", "自然变化 (照片/复杂画面 · T=0.6)"),
            ],
        )
        self.svg_pick_img_btn = ft.OutlinedButton(
            "选择待矢量化图片",
            icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip="上传或更换需要重绘为 SVG 矢量图的图片（支持 PNG/JPG/WebP/BMP）",
            on_click=self._on_pick_images,
        )
        self.svg_img2svg_bar = ft.Row(
            controls=[
                self.svg_temp_dropdown,
                self.svg_pick_img_btn,
                ft.Text(
                    "单图直转 · 自动白底合成并对齐 2048×2048 画布",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 主输入框
        self.prompt_input = workspace_text_field(
            hint_text="输入问题，或直接粘贴、拖入图片与文档…",
            text_size=13,
            hint_style=ft.TextStyle(
                size=12,
                color=ft.Colors.with_opacity(0.58, ft.Colors.ON_SURFACE_VARIANT),
            ),
            multiline=True,
            min_lines=2,
            max_lines=5,
            shift_enter=True,
            on_submit=self._on_send_click,
            on_paste_files=self._on_prompt_paste_files,
            border=ft.NoInputBorder(),
            filled=False,
            content_padding=ft.Padding.symmetric(horizontal=6, vertical=4),
        )

        # 输入框底部简洁操作栏（统一 28px 胶囊尺寸，窄窗口下可横向滑动绝不挤压发送键）
        _attach_pill_style = ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=14),
            padding=ft.Padding.symmetric(horizontal=9, vertical=0),
            visual_density=ft.VisualDensity.COMPACT,
            text_style=ft.TextStyle(size=11.5),
            icon_size=14.5,
        )
        self.attach_img_btn = ft.TextButton(
            "图片",
            icon=ft.Icons.IMAGE_OUTLINED,
            height=28,
            style=_attach_pill_style,
            on_click=self._on_pick_images,
            tooltip="添加图片进行问答或文字提取",
        )
        self.attach_audio_btn = ft.TextButton(
            "语音",
            icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
            height=28,
            style=_attach_pill_style,
            on_click=self._on_pick_omni_audios,
            visible=False,
            tooltip="添加语音片段供全模态模型听取理解",
        )
        self.attach_doc_btn = ft.TextButton(
            "文档",
            icon=ft.Icons.ATTACH_FILE_ROUNDED,
            height=28,
            style=_attach_pill_style,
            on_click=self._on_pick_docs,
            tooltip="添加 PDF、Word 或文本文档进行阅读总结",
        )
        self.ocr_quick_btn = ft.TextButton(
            "提取表格文字",
            icon=ft.Icons.TABLE_CHART_OUTLINED,
            height=28,
            style=_attach_pill_style,
            on_click=self._on_quick_vl_ocr,
            visible=False,
            tooltip="自动识别图片中的文字与表格内容",
        )

        self._think_icon = ft.Icon(
            ft.Icons.PSYCHOLOGY_ROUNDED,
            size=15,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT,
        )
        self._think_label = ft.Text(
            "深度思考",
            size=11,
            weight=ft.FontWeight.W_600 if self._enable_thinking else ft.FontWeight.W_400,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT,
        )
        self.think_chip = SurfaceContainer(
            surface_role="card",
            content=ft.Row([self._think_icon, self._think_label], spacing=4, tight=True),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=14,
            padding=ft.Padding.symmetric(horizontal=9, vertical=4),
            ink=True,
            tooltip="开启后模型会先梳理思路再作答，适合复杂问题",
            on_click=self._on_toggle_thinking,
        )

        self._web_icon = ft.Icon(
            ft.Icons.LANGUAGE_ROUNDED,
            size=15,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT,
        )
        self._web_label = ft.Text(
            "按需联网" if self._enable_web_search else "联网搜索",
            size=11,
            weight=ft.FontWeight.W_600 if self._enable_web_search else ft.FontWeight.W_400,
            color=ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT,
        )
        self.web_search_chip = SurfaceContainer(
            surface_role="card",
            content=ft.Row([self._web_icon, self._web_label], spacing=4, tight=True),
            bgcolor=ft.Colors.PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=14,
            padding=ft.Padding.symmetric(horizontal=9, vertical=4),
            ink=True,
            tooltip="开启后仅在明确要求搜索、复查或询问最新版本、实时天气等信息时联网。点击可切换。",
            on_click=self._on_toggle_web_search,
        )

        self._context_label = ft.Text(size=11, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        self.context_chip = SurfaceContainer(
            surface_role="card",
            content=ft.Row([
                self._context_label,
                ft.Icon(ft.Icons.TUNE_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=14, padding=ft.Padding.symmetric(horizontal=10, vertical=4),
            ink=True, on_click=self._on_context_settings,
        )
        init_max_tok = int(self.engine_service.get_launch_params(self._selected_model_id).get("max_tokens", 4096))
        self._max_tokens_label = ft.Text(
            f"输出 {format_max_tokens_label(init_max_tok)}",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )
        self.max_tokens_menu = ft.PopupMenuButton(
            tooltip="设置单次回复最大输出长度 (Output Tokens)",
            padding=0,
            content=SurfaceContainer(
                surface_role="card",
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.SHORT_TEXT_ROUNDED, size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                        self._max_tokens_label,
                        ft.Icon(ft.Icons.ARROW_DROP_DOWN_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=3,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=14,
                padding=ft.Padding.only(left=9, right=6, top=4, bottom=4),
            ),
            items=[
                ft.PopupMenuItem(content="1024 (1K · 简短快答)", on_click=lambda _: self._on_quick_select_max_tokens(1024)),
                ft.PopupMenuItem(content="2048 (2K · 常规回复)", on_click=lambda _: self._on_quick_select_max_tokens(2048)),
                ft.PopupMenuItem(content="4096 (4K · 推荐日常/思考)", on_click=lambda _: self._on_quick_select_max_tokens(4096)),
                ft.PopupMenuItem(content="8192 (8K · 长文/完整代码)", on_click=lambda _: self._on_quick_select_max_tokens(8192)),
                ft.PopupMenuItem(content="16384 (16K · 深度长推理)", on_click=lambda _: self._on_quick_select_max_tokens(16384)),
                ft.PopupMenuItem(content="32768 (32K · 超长输出)", on_click=lambda _: self._on_quick_select_max_tokens(32768)),
                ft.PopupMenuItem(content="自动不限（填满可用上下文余量）", on_click=lambda _: self._on_quick_select_max_tokens(0)),
                ft.PopupMenuItem(content="自定义精确 Token 数…", on_click=lambda _: self._open_custom_max_tokens_dialog()),
            ],
        )

        self.send_btn = ft.FilledButton(
            "发送",
            icon=ft.Icons.ARROW_UPWARD_ROUNDED,
            height=32,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=9),
                padding=ft.Padding.symmetric(horizontal=14, vertical=0),
            ),
            on_click=self._on_send_click,
        )
        self.stop_btn = ft.FilledTonalButton(
            "停止",
            icon=ft.Icons.STOP_ROUNDED,
            height=32,
            visible=False,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=9),
                padding=ft.Padding.symmetric(horizontal=14, vertical=0),
            ),
            on_click=self._on_stop_click,
        )

        composer_card = SurfaceContainer(
            surface_role="input",
            content=ft.Column(
                controls=[
                    self.image_gen_bar,
                    self.video_gen_bar,
                    self.tts_bar,
                    self.music_bar,
                    self.svg_img2svg_bar,
                    self.attachments_row,
                    self.prompt_input,
                    ft.Divider(height=1, color=ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
                    ft.Row(
                        controls=[
                            ft.Container(
                                expand=True,
                                content=ft.Row(
                                    controls=[
                                        self.think_chip,
                                        self.web_search_chip,
                                        self.max_tokens_menu,
                                        self.context_chip,
                                        self.attach_img_btn,
                                        self.attach_audio_btn,
                                        self.attach_doc_btn,
                                        self.ocr_quick_btn,
                                    ],
                                    spacing=5,
                                    scroll=ft.ScrollMode.AUTO,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            ),
                            self.send_btn,
                            self.stop_btn,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=ft.Padding.only(left=12, right=10, top=8, bottom=8),
        )

        main_stage = workspace_panel(
            ft.Column(
                controls=[
                    self.welcome_box,
                    self._chat_nav,
                    self.messages_col,
                    composer_card,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        return ft.Container(
            content=ft.Row(
                controls=[self.session_sidebar, main_stage],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

    def _build_market_pane(self) -> ft.Container:
        self.market_cat_tabs, _ = segmented_tabs(
            [
                ("all", "全部", None),
                ("chat", "文本对话", None),
                ("vision", "视觉多模态", None),
                ("image_gen", "图片生成", None),
                ("video_gen", "视频生成", None),
                ("tts", "语音生成", None),
                ("music_gen", "音乐创作", None),
                ("svg", "矢量图标", None),
            ],
            "all",
            self._on_market_cat_change,
        )

        self._clear_search_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED,
            icon_size=13,
            width=20,
            height=20,
            padding=0,
            visible=False,
            tooltip="清空搜索词",
            on_click=self._on_clear_market_search,
        )
        self.market_search_tf = ft.TextField(
            hint_text="搜索关键词，或直接粘贴 org/repo 与仓库链接…",
            hint_style=ft.TextStyle(
                size=12,
                color=ft.Colors.with_opacity(0.58, ft.Colors.ON_SURFACE_VARIANT),
            ),
            text_size=12,
            expand=True,
            dense=True,
            border=ft.NoInputBorder(),
            filled=False,
            content_padding=ft.Padding.symmetric(horizontal=2, vertical=8),
            on_change=self._on_market_search_change,
            on_submit=lambda e: self._refresh_market_feed(force=True),
            on_focus=lambda e: self._set_market_search_focus(True),
            on_blur=lambda e: self._set_market_search_focus(False),
        )
        self.market_search_box = SurfaceContainer(
            surface_role="input",
            width=242,
            height=WORKSPACE_CONTROL_HEIGHT,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SEARCH_ROUNDED, size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.market_search_tf,
                    self._clear_search_btn,
                ],
                spacing=5,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.market_sort_dropdown = workspace_dropdown(
            width=116,
            height=WORKSPACE_CONTROL_HEIGHT,
            text_size=12.5,
            content_padding=ft.Padding.only(left=10, right=4, top=0, bottom=0),
            value=self._market_sort,
            tooltip="切换模型广场排序维度",
            options=[
                ft.dropdown.Option("trending", "实时热榜"),
                ft.dropdown.Option("latest", "最新更新"),
                ft.dropdown.Option("downloads", "下载最多"),
                ft.dropdown.Option("curated", "官方精选"),
            ],
            on_select=self._on_market_sort_change,
        )
        self.market_search_btn = WorkspaceActionPill(
            "搜索",
            ft.Icons.SEARCH_ROUNDED,
            lambda e: self._refresh_market_feed(force=True),
            tooltip="联网检索 ModelScope 与 HuggingFace 模型",
        )
        self.market_search_btn.height = 34
        self.market_search_btn.border_radius = 8
        self.market_refresh_btn = WorkspaceActionPill(
            "刷新",
            ft.Icons.REFRESH_ROUNDED,
            lambda e: self._refresh_market_feed(force=True),
            tooltip="立即刷新双源最新社区模型列表",
        )
        self.market_refresh_btn.height = 34
        self.market_refresh_btn.border_radius = 8

        filter_bar = ft.Container(
            on_size_change=self._on_market_filter_bar_resize,
            content=ft.Row(
                controls=[
                    self.market_cat_tabs,
                    ft.Container(expand=True),
                    self.market_sort_dropdown,
                    self.market_search_box,
                    self.market_search_btn,
                    self.market_refresh_btn,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        hw = self.gguf_service.hardware_info()
        hw_banner = SurfaceContainer(
            surface_role="card",
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.MEMORY_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                    ft.Text(
                        f"本机硬件检测：{hw['device_summary']}（扣除系统占用后安全可用约 {hw['hybrid_budget_gb']} GB） · 建议选择常驻权重 {hw['recommend_max_file_gb']} GB 以内、标有「本机流畅」的模型",
                        size=12,
                        color=ft.Colors.ON_SURFACE,
                        expand=True,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        )

        self.repo_list_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            on_scroll=self._on_repo_list_scroll,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_panel = workspace_panel(self.repo_list_col, expand=True)

        self.variant_empty_box = empty_state_box(
            ft.Icons.CLOUD_DOWNLOAD_OUTLINED,
            "选择左侧模型查看可下载版本",
            "系统会自动根据你的电脑配置推荐最流畅的版本",
            expand=True,
        )
        self.variant_detail_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_panel = workspace_panel(
            ft.Column(
                controls=[self.variant_empty_box, self.variant_detail_col],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    filter_bar,
                    hw_banner,
                    ResizableSplitRow(
                        left_panel,
                        right_panel,
                        initial_ratio=0.44,
                        min_ratio=0.30,
                        max_ratio=0.65,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    def _build_installed_pane(self) -> ft.Container:
        self.disk_usage_pill = status_pill("已安装 0 款模型", tone="neutral")

        toolbar = ft.Row(
            controls=[
                self.disk_usage_pill,
                ft.FilledTonalButton(
                    "导入本地模型",
                    icon=ft.Icons.FILE_OPEN_OUTLINED,
                    on_click=self._on_import_local_gguf,
                ),
                ft.OutlinedButton(
                    "检查模型更新",
                    icon=ft.Icons.UPDATE_ROUNDED,
                    on_click=self._on_check_model_updates,
                ),
                ft.OutlinedButton(
                    "打开存储文件夹",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda e: reveal_in_file_manager(self.gguf_service.models_root),
                ),
            ],
            spacing=8,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.installed_empty_box = empty_state_box(
            ft.Icons.STORAGE_OUTLINED,
            "还没有下载本地模型",
            "前往「模型广场」挑选一款适合你的模型即可离线使用",
            button_label="去模型广场挑选",
            button_icon=ft.Icons.STOREFRONT_OUTLINED,
            on_click=lambda e: self._switch_to_mode("market"),
            expand=True,
        )
        self.installed_list_col = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    toolbar,
                    workspace_panel(
                        ft.Column(
                            controls=[self.installed_empty_box, self.installed_list_col],
                            spacing=6,
                            expand=True,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                        expand=True,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    def _on_market_filter_bar_resize(self, e) -> None:
        try:
            w = float(getattr(e, "width", 0) or 0)
        except (TypeError, ValueError):
            return
        if w <= 0:
            return
        narrow = w < 960.0
        ultra_narrow = w < 780.0
        self.market_search_btn.set_compact(narrow, do_update=True)
        self.market_refresh_btn.set_compact(narrow, do_update=True)
        target_sort_w = 104 if ultra_narrow else (108 if narrow else 116)
        if self.market_sort_dropdown.width != target_sort_w:
            self.market_sort_dropdown.width = target_sort_w
            self._safe_update(self.market_sort_dropdown)
        target_sb_w = 152 if ultra_narrow else (178 if narrow else 242)
        if self.market_search_box.width != target_sb_w:
            self.market_search_box.width = target_sb_w
            self._safe_update(self.market_search_box)
        btns_w = 78.0 if narrow else 152.0
        avail_cat = max(130.0, w - float(target_sb_w) - float(target_sort_w) - btns_w - 32.0)
        self.market_cat_tabs.set_available_width(avail_cat, do_update=True)

    def _switch_to_mode(self, mode: str) -> None:
        self._set_mode_tab(mode)
        self._on_mode_change(mode)

    def _on_mode_change(self, mode: str) -> None:
        if mode == self._active_mode and getattr(self, f"{mode}_pane", None) is not None and getattr(self, f"{mode}_pane").visible:
            return
        self._active_mode = mode
        self.studio_pane.visible = mode == "studio"
        self.media_pane.visible = mode == "media"
        self.market_pane.visible = mode == "market"
        self.installed_pane.visible = mode == "installed"
        self.mcp_pane.visible = mode == "mcp"
        self.server_pane.visible = mode == "server"
        self.toggle_sidebar_btn.visible = mode == "studio"
        self.model_dropdown.visible = bool(self.model_dropdown.options) and (mode == "studio")
        self._refresh_top_status()
        self._apply_top_bar_responsive_layout(do_update=False)

        if mode == "media":
            self._refresh_media_library()
        elif mode == "market":
            self._render_market_repo_list()
            if not self._market_synced_once:
                self._market_synced_once = True
                self._refresh_market_feed(force=False)
            elif self._selected_repo and not self._inspected_repo_data:
                self._inspect_repo_async(self._selected_repo)
        elif mode == "installed":
            self._render_installed_list()
        elif mode == "mcp":
            self._render_external_mcp_list()
            self._render_mcp_detail_pane()
        elif mode == "server":
            self._refresh_server_pane_ui()
        else:
            self._render_current_conversation()

        self._safe_update()

    def _on_toggle_sidebar(self, e=None) -> None:
        self.session_sidebar.visible = not self.session_sidebar.visible
        if hasattr(self, "toggle_sidebar_icon_btn"):
            self.toggle_sidebar_icon_btn.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=6),
                bgcolor=ft.Colors.TRANSPARENT,
                color=ft.Colors.PRIMARY if self.session_sidebar.visible else ft.Colors.ON_SURFACE_VARIANT,
                padding=0,
            )
        self._safe_update()
