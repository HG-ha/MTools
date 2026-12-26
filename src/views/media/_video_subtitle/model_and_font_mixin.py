# -*- coding: utf-8 -*-
"""视频配字幕视图：语音识别/VAD/人声分离模型状态管理、字体选择器与字幕翻译。"""

from __future__ import annotations

from pathlib import Path
import flet as ft
from services.model_store import vocal_model_path
from components.workspace_ui import workspace_dropdown, workspace_text_field
from constants import (
    BORDER_RADIUS_MEDIUM,
    PADDING_MEDIUM,
    PADDING_SMALL,
    PADDING_LARGE,
    WHISPER_MODELS,
    SENSEVOICE_MODELS,
    DEFAULT_WHISPER_MODEL_KEY,
    DEFAULT_SENSEVOICE_MODEL_KEY,
    DEFAULT_VAD_MODEL_KEY,
    DEFAULT_VOCAL_MODEL_KEY,
    VAD_MODELS,
    VOCAL_SEPARATION_MODELS,
    SenseVoiceModelInfo,
    WhisperModelInfo,
)
from utils import format_file_size, logger, get_unique_path
from utils.lifecycle import close_dialog
from ._compat import pick_files


class VideoSubtitleModelFontMixin:
    """视频配字幕视图：语音识别/VAD/人声分离模型状态管理、字体选择器与字幕翻译。"""

    def _on_engine_change(self, e: ft.ControlEvent) -> None:
        """语音识别引擎变更。"""
        new_engine = e.control.value
        if new_engine == self.current_engine:
            return
        
        self.current_engine = new_engine
        # 保存引擎选择
        self.config_service.set_config_value("video_subtitle_engine", new_engine)
        
        # 更新模型下拉列表
        if new_engine == "whisper":
            self.model_dropdown.options = [
                ft.dropdown.Option(key=k, text=v.display_name)
                for k, v in WHISPER_MODELS.items()
            ]
            self.current_model_key = DEFAULT_WHISPER_MODEL_KEY
            self.current_model = WHISPER_MODELS[self.current_model_key]
        else:
            self.model_dropdown.options = [
                ft.dropdown.Option(key=k, text=v.display_name)
                for k, v in SENSEVOICE_MODELS.items()
            ]
            self.current_model_key = DEFAULT_SENSEVOICE_MODEL_KEY
            self.current_model = SENSEVOICE_MODELS[self.current_model_key]
        
        self.model_dropdown.value = self.current_model_key
        self.model_loaded = False
        
        self._init_model_status()
        self._page.update()

    def _on_model_change(self, e: ft.ControlEvent) -> None:
        """模型选择变更。"""
        new_key = e.control.value
        if new_key == self.current_model_key:
            return
        
        self.current_model_key = new_key
        if self.current_engine == "whisper":
            self.current_model = WHISPER_MODELS[new_key]
        else:
            self.current_model = SENSEVOICE_MODELS[new_key]
        
        self.model_loaded = False
        self._init_model_status()

    def _check_all_model_files_exist(self) -> bool:
        """检查当前模型的所有必需文件是否存在。"""
        model_dir = self.speech_service.get_model_dir(self.current_model_key)
        
        # 根据模型类型检查文件
        if isinstance(self.current_model, SenseVoiceModelInfo):
            # SenseVoice/Paraformer 单文件结构: model.onnx 和 tokens.txt
            model_path = model_dir / self.current_model.model_filename
            tokens_path = model_dir / self.current_model.tokens_filename
            return model_path.exists() and tokens_path.exists()
        
        elif isinstance(self.current_model, WhisperModelInfo):
            # Whisper/Paraformer encoder-decoder 结构: encoder + decoder + tokens
            encoder_path = model_dir / self.current_model.encoder_filename
            decoder_path = model_dir / self.current_model.decoder_filename
            config_path = model_dir / self.current_model.config_filename
            
            all_exist = encoder_path.exists() and decoder_path.exists() and config_path.exists()
            
            # 检查外部权重文件（如果需要）
            if hasattr(self.current_model, 'encoder_weights_filename') and self.current_model.encoder_weights_filename:
                weights_path = model_dir / self.current_model.encoder_weights_filename
                all_exist = all_exist and weights_path.exists()
            if hasattr(self.current_model, 'decoder_weights_filename') and self.current_model.decoder_weights_filename:
                weights_path = model_dir / self.current_model.decoder_weights_filename
                all_exist = all_exist and weights_path.exists()
            
            return all_exist
        
        return False

    def _init_model_status(self) -> None:
        """初始化模型状态。"""
        all_exist = self._check_all_model_files_exist()
        
        if all_exist:
            if self.model_loaded:
                self.model_status_icon.icon = ft.Icons.CHECK_CIRCLE
                self.model_status_icon.color = ft.Colors.GREEN
                self.model_status_text.value = "模型已加载"
                self.model_status_text.color = ft.Colors.GREEN
            else:
                self.model_status_icon.icon = ft.Icons.DOWNLOAD_DONE
                self.model_status_icon.color = ft.Colors.ON_SURFACE_VARIANT
                self.model_status_text.value = f"已下载 ({self.current_model.size_mb}MB)"
                self.model_status_text.color = ft.Colors.ON_SURFACE_VARIANT
        else:
            self.model_status_icon.icon = ft.Icons.CLOUD_DOWNLOAD
            self.model_status_icon.color = ft.Colors.ORANGE
            self.model_status_text.value = f"模型未下载 ({self.current_model.size_mb}MB)"
            self.model_status_text.color = ft.Colors.ORANGE
        
        self._update_process_button()
        
        try:
            self._page.update()
        except Exception:
            pass

    def _init_vad_status(self) -> None:
        """初始化VAD模型状态。"""
        vad_model_info = VAD_MODELS[DEFAULT_VAD_MODEL_KEY]
        model_dir = self.vad_service.get_model_dir(DEFAULT_VAD_MODEL_KEY)
        model_path = model_dir / vad_model_info.filename
        
        if model_path.exists():
            if self.vad_loaded:
                self.vad_status_icon.icon = ft.Icons.CHECK_CIRCLE
                self.vad_status_icon.color = ft.Colors.GREEN
                self.vad_status_text.value = "已加载"
            else:
                self.vad_status_icon.icon = ft.Icons.CHECK_CIRCLE
                self.vad_status_icon.color = ft.Colors.GREEN
                self.vad_status_text.value = "已下载"
                
        else:
            self.vad_status_icon.icon = ft.Icons.CLOUD_DOWNLOAD
            self.vad_status_icon.color = ft.Colors.ORANGE
            self.vad_status_text.value = f"未下载 ({vad_model_info.size_mb}MB)"

    def _init_vocal_status(self) -> None:
        """初始化人声分离模型状态。"""
        vocal_model_info = VOCAL_SEPARATION_MODELS[self.current_vocal_model_key]
        model_path = vocal_model_path(self.config_service, vocal_model_info.filename)
        
        if model_path.exists():
            if self.vocal_loaded:
                self.vocal_status_icon.icon = ft.Icons.CHECK_CIRCLE
                self.vocal_status_icon.color = ft.Colors.GREEN
                self.vocal_status_text.value = "已加载"
            else:
                self.vocal_status_icon.icon = ft.Icons.CHECK_CIRCLE
                self.vocal_status_icon.color = ft.Colors.GREEN
                self.vocal_status_text.value = "已下载"
                
        else:
            self.vocal_status_icon.icon = ft.Icons.CLOUD_DOWNLOAD
            self.vocal_status_icon.color = ft.Colors.ORANGE
            self.vocal_status_text.value = f"未下载 ({vocal_model_info.size_mb}MB)"

    def _on_vad_change(self, e: ft.ControlEvent) -> None:
        """VAD 选项变更事件。"""
        self.use_vad = e.control.value
        self.config_service.set_config_value("video_subtitle_use_vad", self.use_vad)
        self.speech_service.set_use_vad(self.use_vad)

    def _on_vocal_change(self, e: ft.ControlEvent) -> None:
        """人声分离选项变更事件。"""
        self.use_vocal_separation = e.control.value
        self.config_service.set_config_value("video_subtitle_use_vocal_separation", self.use_vocal_separation)
        self.vocal_model_dropdown.disabled = not self.use_vocal_separation
        self._page.update()

    def _on_vocal_model_change(self, e: ft.ControlEvent) -> None:
        """人声分离模型选择变更事件。"""
        self.current_vocal_model_key = e.control.value
        self.config_service.set_config_value("video_subtitle_vocal_model_key", self.current_vocal_model_key)
        self._init_vocal_status()

    def _on_ai_fix_change(self, e: ft.ControlEvent) -> None:
        """AI 修复选项变更事件。"""
        self.use_ai_fix = e.control.value
        self.config_service.set_config_value("video_subtitle_use_ai_fix", self.use_ai_fix)
        self.ai_fix_base_url_field.disabled = not self.use_ai_fix
        self.ai_fix_api_key_field.disabled = not self.use_ai_fix
        self.ai_fix_model_field.disabled = not self.use_ai_fix
        # 翻译引擎提示依赖 AI 配置状态，同步刷新
        self._refresh_translate_engine_hint()
        self._page.update()

    def _on_ai_fix_config_change(self, e: ft.ControlEvent) -> None:
        """AI 修复配置（Base URL / API Key / 模型）变更事件。"""
        self.ai_fix_base_url = (self.ai_fix_base_url_field.value or "").strip()
        self.ai_fix_api_key = (self.ai_fix_api_key_field.value or "").strip()
        self.ai_fix_model = (self.ai_fix_model_field.value or "").strip()
        self.config_service.set_config_value("video_subtitle_ai_fix_base_url", self.ai_fix_base_url)
        self.config_service.set_config_value("video_subtitle_ai_fix_api_key", self.ai_fix_api_key)
        self.config_service.set_config_value("video_subtitle_ai_fix_model", self.ai_fix_model)
        self.ai_fix_service.set_config(
            base_url=self.ai_fix_base_url,
            api_key=self.ai_fix_api_key,
            model=self.ai_fix_model,
        )
        # 翻译引擎提示依赖 AI 配置状态，同步刷新
        self._refresh_translate_engine_hint()

    def _on_punctuation_change(self, e: ft.ControlEvent) -> None:
        """标点恢复选项变更事件。"""
        self.use_punctuation = e.control.value
        self.config_service.set_config_value("video_subtitle_use_punctuation", self.use_punctuation)
        self.speech_service.use_punctuation = self.use_punctuation

    def _on_subtitle_split_change(self, e: ft.ControlEvent) -> None:
        """字幕标点分段选项变更事件。"""
        self.subtitle_split_by_punctuation = e.control.value
        self.config_service.set_config_value("video_subtitle_split_by_punctuation", self.subtitle_split_by_punctuation)
        self.speech_service.set_subtitle_settings(split_by_punctuation=self.subtitle_split_by_punctuation)

    def _on_subtitle_length_change(self, e: ft.ControlEvent) -> None:
        """字幕最大长度变更事件。"""
        self.subtitle_max_length = int(e.control.value)
        self.config_service.set_config_value("video_subtitle_max_length", self.subtitle_max_length)
        self.speech_service.set_subtitle_settings(max_length=self.subtitle_max_length)
        self.subtitle_length_text.value = f"每段最大 {self.subtitle_max_length} 字"
        try:
            self._page.update()
        except Exception:
            pass

    def _on_subtitle_keep_punct_change(self, e: ft.ControlEvent) -> None:
        """保留结尾标点选项变更事件。"""
        self.subtitle_keep_ending_punctuation = e.control.value
        self.config_service.set_config_value("video_subtitle_keep_ending_punctuation", self.subtitle_keep_ending_punctuation)
        self.speech_service.set_subtitle_settings(keep_ending_punctuation=self.subtitle_keep_ending_punctuation)

    async def _load_vad_model_async(self) -> None:
        """异步加载 VAD 模型。"""
        import asyncio
        try:
            vad_model_info = VAD_MODELS[DEFAULT_VAD_MODEL_KEY]
            model_dir = self.vad_service.get_model_dir(DEFAULT_VAD_MODEL_KEY)
            model_path = model_dir / vad_model_info.filename
            
            def _do_load():
                self.vad_service.load_model(
                    model_path,
                    threshold=vad_model_info.threshold,
                    min_silence_duration=vad_model_info.min_silence_duration,
                    min_speech_duration=vad_model_info.min_speech_duration,
                    window_size=vad_model_info.window_size
                )

            await asyncio.to_thread(_do_load)
            
            self.vad_loaded = True
            self.speech_service.set_use_vad(True)
            self.vad_status_icon.icon = ft.Icons.CHECK_CIRCLE
            self.vad_status_icon.color = ft.Colors.GREEN
            self.vad_status_text.value = "已加载"
            self._page.update()
            
        except Exception as ex:
            self.vad_status_text.value = f"加载失败: {ex}"
            self.vad_status_icon.color = ft.Colors.ERROR
            self._page.update()

    async def _load_vocal_model_async(self) -> None:
        """异步加载人声分离模型。"""
        import asyncio
        try:
            vocal_model_info = VOCAL_SEPARATION_MODELS[self.current_vocal_model_key]
            model_path = vocal_model_path(self.config_service, vocal_model_info.filename)
            
            def _do_load():
                self.vocal_service.load_model(
                    model_path,
                    invert_output=vocal_model_info.invert_output
                )

            await asyncio.to_thread(_do_load)
            
            self.vocal_loaded = True
            self.vocal_status_icon.icon = ft.Icons.CHECK_CIRCLE
            self.vocal_status_icon.color = ft.Colors.GREEN
            self.vocal_status_text.value = "已加载"
            self._page.update()
            
        except Exception as ex:
            self.vocal_status_text.value = f"加载失败: {ex}"
            self.vocal_status_icon.color = ft.Colors.ERROR
            self._page.update()

    def _open_font_selector_dialog(self, e: ft.ControlEvent = None) -> None:
        """打开字体选择对话框。"""
        # 分页参数
        self.font_page_size = 20
        self.font_current_page = 0
        self.filtered_fonts = list(self.system_fonts)
        
        # 搜索框
        self.font_search_field = workspace_text_field(
            hint_text="搜索字体...",
            prefix_icon=ft.Icons.SEARCH,
            on_change=self._filter_font_list,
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
            on_click=lambda _: self._page.run_task(self._pick_font_file),
            style=ft.ButtonStyle(
                padding=ft.Padding.symmetric(horizontal=16, vertical=0),
                shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            ),
        )
        
        # 字体列表容器
        self.font_list_column = ft.Column(
            controls=[],
            spacing=0,
            scroll=ft.ScrollMode.AUTO,
        )
        
        font_list_container = ft.Container(
            content=self.font_list_column,
            height=280,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            padding=4,
        )
        
        # 分页控制
        self.font_page_info = ft.Text("", size=12)
        self.font_prev_btn = ft.IconButton(
            ft.Icons.CHEVRON_LEFT,
            on_click=lambda e: self._change_font_page(-1),
        )
        self.font_next_btn = ft.IconButton(
            ft.Icons.CHEVRON_RIGHT,
            on_click=lambda e: self._change_font_page(1),
        )
        
        # 预览区域
        self.dialog_font_preview = ft.Container(
            content=ft.Text(
                "字幕预览 Subtitle Preview 123",
                size=18,
                weight=ft.FontWeight.W_500,
                font_family=self.current_font_key,
                color=ft.Colors.WHITE,
            ),
            bgcolor=ft.Colors.BLACK_54,
            padding=ft.Padding.symmetric(horizontal=PADDING_MEDIUM, vertical=PADDING_SMALL),
            border_radius=BORDER_RADIUS_MEDIUM,
        )
        
        # 对话框内容
        dialog_content = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("选择字体", size=18, weight=ft.FontWeight.W_600),
                            ft.IconButton(ft.Icons.CLOSE, on_click=lambda e: self._close_font_selector_dialog()),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    ),
                    ft.Container(height=8),
                    ft.Row(
                        controls=[self.font_search_field, import_btn],
                        spacing=10,
                    ),
                    ft.Container(height=8),
                    ft.Text(f"共 {len(self.system_fonts)} 个字体", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Container(height=4),
                    font_list_container,
                    ft.Row(
                        controls=[
                            self.font_prev_btn,
                            self.font_page_info,
                            self.font_next_btn,
                        ],
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                    ft.Container(height=8),
                    ft.Text("预览效果:", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.dialog_font_preview,
                ],
                spacing=0,
            ),
            padding=PADDING_MEDIUM,
            width=500,
        )
        
        # 创建对话框
        self.font_selector_dialog = ft.AlertDialog(
            content=dialog_content,
            modal=True,
            shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            content_padding=0,
        )
        
        self._page.show_dialog(self.font_selector_dialog)
        
        # 加载第一页
        self._update_font_page()

    def _close_font_selector_dialog(self) -> None:
        """关闭字体选择对话框。"""
        if hasattr(self, 'font_selector_dialog'):
            close_dialog(self._page, self.font_selector_dialog)

    def _filter_font_list(self, e: ft.ControlEvent) -> None:
        """筛选字体列表。"""
        search_text = e.control.value.lower() if e.control.value else ""
        
        if not search_text:
            self.filtered_fonts = list(self.system_fonts)
        else:
            self.filtered_fonts = [
                (key, display) for key, display in self.system_fonts
                if search_text in key.lower() or search_text in display.lower()
            ]
        
        self.font_current_page = 0
        self._update_font_page()

    def _change_font_page(self, delta: int) -> None:
        """切换字体列表页码。"""
        new_page = self.font_current_page + delta
        max_page = max(0, (len(self.filtered_fonts) - 1) // self.font_page_size)
        
        if 0 <= new_page <= max_page:
            self.font_current_page = new_page
            self._update_font_page()

    def _update_font_page(self) -> None:
        """更新字体列表页面。"""
        start_idx = self.font_current_page * self.font_page_size
        end_idx = start_idx + self.font_page_size
        page_fonts = self.filtered_fonts[start_idx:end_idx]
        
        self.font_list_column.controls.clear()
        
        for font_key, font_display in page_fonts:
            is_selected = font_key == self.current_font_key
            
            font_item = ft.Container(
                content=ft.Row(
                    controls=[
                        ft.Text(
                            font_display,
                            size=14,
                            font_family=font_key,
                            expand=True,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Icon(
                            ft.Icons.CHECK,
                            size=18,
                            color=ft.Colors.PRIMARY,
                            visible=is_selected,
                        ),
                    ],
                ),
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                border_radius=BORDER_RADIUS_MEDIUM,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if is_selected else None,
                ink=True,
                on_click=lambda e, key=font_key, display=font_display: self._select_font(key, display),
                on_hover=lambda e, key=font_key: self._preview_font(key) if e.data == "true" else None,
            )
            self.font_list_column.controls.append(font_item)
        
        # 更新分页信息
        total = len(self.filtered_fonts)
        total_pages = max(1, (total + self.font_page_size - 1) // self.font_page_size)
        self.font_page_info.value = f"{self.font_current_page + 1} / {total_pages}"
        self.font_prev_btn.disabled = self.font_current_page == 0
        self.font_next_btn.disabled = self.font_current_page >= total_pages - 1
        
        self._page.update()

    def _preview_font(self, font_key: str) -> None:
        """预览字体（悬停时）。"""
        if hasattr(self, 'dialog_font_preview'):
            self.dialog_font_preview.content.font_family = font_key
            self._page.update()

    def _select_font(self, font_key: str, font_display: str) -> None:
        """选择字体。"""
        self.current_font_key = font_key
        self.current_font_display = font_display
        self.custom_font_path = None  # 清除自定义字体路径
        
        # 更新显示
        self.font_display_text.value = font_display
        self._refresh_live_style_preview(update_ui=False)
        
        # 关闭对话框
        self._close_font_selector_dialog()
        self._page.update()

    async def _pick_font_file(self) -> None:
        """打开文件选择器选择字体文件。"""
        files = await pick_files(
            self._page,
            dialog_title="选择字体文件",
            allowed_extensions=["ttf", "otf", "ttc", "woff", "woff2"],
            allow_multiple=False,
        )
        if files and len(files) > 0:
            file_path = files[0].path
            self._load_custom_font_file(file_path)

    def _load_custom_font_file(self, file_path: str) -> None:
        """加载自定义字体文件（临时使用，不永久保存）。"""
        try:
            font_file = Path(file_path)
            if not font_file.exists():
                self._show_snackbar("字体文件不存在")
                return
            
            # 获取字体名称
            font_name = font_file.stem
            custom_font_key = f"CustomFont_{font_name}"
            
            # 将字体添加到页面（临时使用；重新赋值 dict 以触发 Flet 1.0 脏属性同步）
            fonts_map = dict(getattr(self._page, "fonts", None) or {})
            fonts_map[custom_font_key] = str(font_file)
            self._page.fonts = fonts_map
            self._page.update()
            
            # 更新当前选择
            self.current_font_key = custom_font_key
            self.current_font_display = f"{font_name} (外部)"
            self.custom_font_path = str(font_file)
            
            # 更新显示
            self.font_display_text.value = self.current_font_display
            self._refresh_live_style_preview(update_ui=False)
            
            # 关闭对话框
            self._close_font_selector_dialog()
            self._page.update()
            
            logger.info(f"已加载外部字体: {file_path}")
            
        except Exception as ex:
            logger.error(f"加载字体文件失败: {ex}")
            self._show_snackbar(f"加载字体失败: {ex}")

    async def _load_model_async(self) -> None:
        """异步加载模型。"""
        import asyncio
        await asyncio.sleep(0.3)

        def _do_load():
            model_dir = self.speech_service.get_model_dir(self.current_model_key)
            
            if isinstance(self.current_model, SenseVoiceModelInfo):
                # 加载 SenseVoice/Paraformer 单文件模型
                model_path = model_dir / self.current_model.model_filename
                tokens_path = model_dir / self.current_model.tokens_filename
                
                self.speech_service.load_sensevoice_model(
                    model_path=model_path,
                    tokens_path=tokens_path,
                    language="auto",
                    model_type=self.current_model.model_type,
                )
            elif isinstance(self.current_model, WhisperModelInfo):
                encoder_path = model_dir / self.current_model.encoder_filename
                decoder_path = model_dir / self.current_model.decoder_filename
                config_path = model_dir / self.current_model.config_filename
                
                self.speech_service.load_model(
                    encoder_path,
                    decoder_path,
                    config_path,
                    language="auto",
                )

        try:
            await asyncio.to_thread(_do_load)
            self.model_loaded = True
            self._init_model_status()
        except Exception as ex:
            self.model_status_text.value = f"加载失败: {ex}"
            self.model_status_text.color = ft.Colors.ERROR
        finally:
            self.model_loading = False
            try:
                self._page.update()
            except Exception:
                pass

    def _update_process_button(self) -> None:
        """更新处理按钮状态。"""
        can_process = (
            len(self.selected_files) > 0 and
            not self.is_processing and not self._model_task_active
        )
        self.process_btn.content.disabled = not can_process
        try:
            self._page.update()
        except Exception:
            pass

    def _on_translate_toggle(self, e) -> None:
        """翻译开关变化事件。"""
        self.enable_translation = e.control.value
        self.translate_engine_dropdown.disabled = not self.enable_translation
        self.target_lang_dropdown.disabled = not self.enable_translation
        self.translate_mode_dropdown.disabled = not self.enable_translation
        self.bilingual_spacing_field.disabled = not self.enable_translation
        self._page.update()

    def _on_bilingual_spacing_change(self, e) -> None:
        """双语字幕行距变化事件。"""
        try:
            value = int(e.control.value)
            if 0 <= value <= 100:
                self.bilingual_line_spacing = value
                self.config_service.set_config_value("video_subtitle_bilingual_spacing", value)
        except ValueError:
            pass

    def _on_translate_engine_change(self, e) -> None:
        """翻译引擎变化事件。"""
        self.translate_engine = e.control.value
        self.config_service.set_config_value("video_subtitle_translate_engine", self.translate_engine)
        self._refresh_translate_engine_hint()
        self._page.update()

    def _refresh_translate_engine_hint(self) -> None:
        """根据当前翻译引擎和 AI 配置状态刷新提示文案。

        该方法可能在 dropdown 还没创建时被 _on_ai_fix_change 间接调用，做一次防御。
        """
        hint = getattr(self, "translate_engine_hint", None)
        if hint is None:
            return
        if self.translate_engine == "bing":
            hint.value = "Bing 翻译：免费，无需配置"
            hint.color = ft.Colors.ON_SURFACE_VARIANT
        else:
            if self.ai_fix_service.is_configured():
                hint.value = "AI 翻译：已配置 Base URL / API Key / 模型"
                hint.color = ft.Colors.GREEN
            else:
                hint.value = "AI 翻译：需在「预处理设置」中配置 Base URL、API Key 和模型"
                hint.color = ft.Colors.ORANGE

    def _on_target_lang_change(self, e) -> None:
        """目标语言变化事件。"""
        self.target_language = e.control.value

    async def _translate_segments(
        self, 
        segments: list, 
        target_lang: str,
        progress_callback=None
    ) -> list:
        """翻译识别结果分段（异步）。
        
        Args:
            segments: 识别结果分段列表，每个分段包含 text, start, end
            target_lang: 目标语言代码
            progress_callback: 进度回调函数 (current, total, message)
        
        Returns:
            翻译后的分段列表，每个分段额外包含 translated_text 字段
        """
        import asyncio
        
        # 如果使用 AI 翻译（OpenAI 兼容）
        if self.translate_engine == "ai" and self.ai_fix_service.is_configured():
            try:
                _state = {"finished": False, "progress": None}
                
                def ai_progress(msg, prog):
                    current = int(prog * len(segments))
                    _state["progress"] = (current, len(segments), msg)
                
                async def _poll_translate():
                    while not _state["finished"]:
                        if _state["progress"] is not None:
                            vals = _state["progress"]
                            _state["progress"] = None
                            if progress_callback:
                                progress_callback(*vals)
                        await asyncio.sleep(0.3)
                
                def _do_translate():
                    if bool(self.config_service.get_config_value("translation_glossary_enabled", True)):
                        self.ai_fix_service.set_glossary(self.config_service.get_config_value("translation_glossary_text", "") or "")
                    else:
                        self.ai_fix_service.set_glossary([])
                    return self.ai_fix_service.translate_segments(
                        segments,
                        target_lang=target_lang,
                        source_lang="auto",
                        progress_callback=ai_progress,
                        batch_size=5
                    )
                
                poll_task = asyncio.create_task(_poll_translate())
                try:
                    result = await asyncio.to_thread(_do_translate)
                finally:
                    _state["finished"] = True
                    await poll_task
                return result
            except Exception as e:
                logger.warning(f"AI 翻译失败，回退到 Bing 翻译: {e}")
                # 继续使用 Bing 翻译
        
        # 使用 Bing 翻译 API（默认）
        total = len(segments)
        translated_segments = []
        
        for i, segment in enumerate(segments):
            text = segment.get("text", "").strip()
            if not text:
                segment["translated_text"] = ""
                translated_segments.append(segment)
                continue
            
            # 调用翻译 API（异步）
            result = await self.translate_service.translate(
                text=text,
                target_lang=target_lang,
                source_lang=""  # 自动检测源语言
            )
            
            if result["code"] == 200:
                segment["translated_text"] = result["data"]["text"]
            else:
                # 翻译失败，保留原文
                logger.warning(f"翻译失败: {result['message']}, 保留原文")
                segment["translated_text"] = text
            
            translated_segments.append(segment)
            
            if progress_callback:
                progress_callback(i + 1, total, f"翻译中... ({i + 1}/{total})")
            
            # 添加小延迟避免请求过于频繁
            if i < total - 1:
                await asyncio.sleep(0.05)
        
        return translated_segments
