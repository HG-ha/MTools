# -*- coding: utf-8 -*-
"""文字转语音视图模块。

提供 TTS 文字转语音功能的用户界面。
"""

import asyncio
import time
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from components.model_controls import ModelToolView, attach_model_management, model_action
from components.workspace_ui import ResizableSplitRow, workspace_dropdown, workspace_text_field

from components.workspace_ui import tool_header, workspace_panel, _simplify_option_groups

from constants import (
    BORDER_RADIUS_MEDIUM,
    DEFAULT_TTS_MODEL_KEY,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
    TTS_MODELS,
)
from services import ConfigService, FFmpegService
from services.edge_tts_service import (
    EdgeTTSService,
    format_edge_voice_label,
    format_signed_unit,
    speed_to_edge_rate,
)
from services.tts_service import TTSService
from utils import logger, get_unique_path
from utils.file_utils import get_directory_path

_VOICE_PREFIX_LABELS: dict[str, str] = {
    "af": "美式英语·女", "am": "美式英语·男",
    "bf": "英式英语·女", "bm": "英式英语·男",
    "ef": "西班牙语·女", "em": "西班牙语·男",
    "ff": "法语·女",
    "hf": "印地语·女", "hm": "印地语·男",
    "if": "意大利语·女", "im": "意大利语·男",
    "jf": "日语·女", "jm": "日语·男",
    "pf": "葡萄牙语·女", "pm": "葡萄牙语·男",
    "zf": "中文·女", "zm": "中文·男",
}

def _format_speaker_name(name: str) -> str:
    prefix = name[:2] if len(name) >= 2 else ""
    label = _VOICE_PREFIX_LABELS.get(prefix, "")
    return f"{name}  ({label})" if label else name

class TextToSpeechView(ModelToolView):
    """文字转语音视图类。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        ffmpeg_service: FFmpegService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.ffmpeg_service: FFmpegService = ffmpeg_service
        self.on_back: Optional[Callable] = on_back

        self.is_processing: bool = False
        self.is_downloading: bool = False

        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM, right=PADDING_MEDIUM,
            top=PADDING_MEDIUM, bottom=PADDING_MEDIUM,
        )

        model_dir = self.config_service.get_data_dir() / "models" / "tts"
        self.tts_service = TTSService(
            model_dir=model_dir,
            ffmpeg_service=ffmpeg_service,
        )
        self.edge_tts_service = EdgeTTSService()
        saved_engine = self.config_service.get_config_value("tts_engine", "local")
        self.tts_engine: str = saved_engine if saved_engine in ("local", "edge") else "local"

        self._last_generated_file: Optional[Path] = None

        self._build_ui()
        attach_model_management(self, "tts")

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _build_ui(self) -> None:
        header = tool_header('文字转语音', "", self._on_back_click)

        # ── Text input area ──
        self.text_input = workspace_text_field(
            hint_text="输入要转换的文字，支持中英文混合…",
            multiline=True,
            min_lines=6,

            expand=True,
            on_change=self._on_text_change,
        )
        self.char_count_text = ft.Text("0 字", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        text_input_area = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("文本输入:", size=14, weight=ft.FontWeight.W_500),
                        ft.Container(expand=True),
                        self.char_count_text,
                    ],
                ),
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "长文本会自动分段合成，短文本可直接试听",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ],
                        spacing=8,
                    ),
                    margin=ft.Margin.only(left=4, bottom=4),
                ),
                self.text_input,
            ],
            spacing=PADDING_SMALL,
        )

        # ── Left: Engine, Model & Voice settings ──
        self.engine_selector = workspace_dropdown(
            options=[
                ft.dropdown.Option(key="local", text="本地离线模型 (sherpa-onnx)"),
                ft.dropdown.Option(key="edge", text="Edge TTS（微软在线神经网络）"),
            ],
            value=self.tts_engine,
            label="合成引擎",
            dense=True,
            on_select=self._on_engine_select,
        )

        saved_model = self.config_service.get_config_value("tts_model_key", DEFAULT_TTS_MODEL_KEY)
        model_options = [
            ft.dropdown.Option(key=k, text=info.display_name)
            for k, info in TTS_MODELS.items()
        ]

        self.model_dropdown = workspace_dropdown(
            options=model_options,
            value=saved_model if saved_model in TTS_MODELS else DEFAULT_TTS_MODEL_KEY,
            label="TTS 模型",
            dense=True,
            on_select=self._on_model_select,
        )

        self.model_info_text = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)

        self.model_status_icon = ft.Icon(
            ft.Icons.CLOUD_DOWNLOAD, size=20, color=ft.Colors.ORANGE,
        )
        self.model_status_text = ft.Text(
            "未下载", size=13, color=ft.Colors.ON_SURFACE_VARIANT,
        )

        self.model_status_row = ft.Row(
            controls=[
                self.model_status_icon,
                self.model_status_text,
            ],
            spacing=PADDING_SMALL,
        )

        self._update_model_info()
        self._update_model_status()

        self.local_model_container = ft.Container(
            content=ft.Column(
                controls=[
                    self.model_dropdown,
                    self.model_info_text,
                ],
                spacing=4,
            ),
            visible=self.tts_engine == "local",
        )

        # Edge TTS settings
        saved_edge_locale = self.config_service.get_config_value("tts_edge_locale", "zh")
        self.edge_locale_dropdown = workspace_dropdown(
            options=[
                ft.dropdown.Option(key="", text="全部语言"),
                ft.dropdown.Option(key="zh", text="中文（普通话/粤语/台湾）"),
                ft.dropdown.Option(key="en", text="英语 (English)"),
                ft.dropdown.Option(key="ja", text="日语 (日本語)"),
                ft.dropdown.Option(key="ko", text="韩语 (한국어)"),
                ft.dropdown.Option(key="fr", text="法语 (Français)"),
                ft.dropdown.Option(key="de", text="德语 (Deutsch)"),
                ft.dropdown.Option(key="es", text="西班牙语 (Español)"),
            ],
            value=saved_edge_locale,
            label="语言筛选",
            dense=True,
            on_select=self._on_edge_locale_change,
        )
        self.edge_voice_dropdown = workspace_dropdown(
            options=[],
            label="Edge 音色",
            dense=True,
            expand=True,
            on_select=self._on_edge_voice_change,
        )
        self.edge_refresh_btn = ft.IconButton(
            icon=ft.Icons.REFRESH,
            tooltip="拉取微软全部在线音色",
            on_click=self._on_refresh_edge_voices,
        )
        self.edge_pitch_slider = ft.Slider(
            min=-20, max=20, divisions=40, value=0,
            label="{value}Hz",
            on_change=self._on_edge_pitch_change,
            expand=True,
        )
        self.edge_pitch_label = ft.Text("音调: +0Hz", size=13, width=88, no_wrap=True)
        self.edge_volume_slider = ft.Slider(
            min=-50, max=50, divisions=20, value=0,
            label="{value}%",
            on_change=self._on_edge_volume_change,
            expand=True,
        )
        self.edge_volume_label = ft.Text("音量: +0%", size=13, width=88, no_wrap=True)
        self.edge_export_srt_checkbox = ft.Checkbox(
            label="同时导出 SRT 字幕文件",
            value=False,
        )
        self.edge_settings_container = ft.Container(
            content=ft.Column(
                controls=[
                    self.edge_locale_dropdown,
                    ft.Row(
                        controls=[self.edge_voice_dropdown, self.edge_refresh_btn],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[self.edge_pitch_label, self.edge_pitch_slider],
                        spacing=0,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[self.edge_volume_label, self.edge_volume_slider],
                        spacing=0,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.edge_export_srt_checkbox,
                    ft.Text(
                        "微软 Edge 在线神经网络语音，无需下载本地模型（需联网）",
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=6,
            ),
            visible=self.tts_engine == "edge",
        )
        self._populate_edge_voices(self.edge_tts_service.get_popular_voices(saved_edge_locale))

        # Speaker - named dropdown (for models with speaker_names)
        self.speaker_dropdown = workspace_dropdown(
            label="说话人",
            dense=True,
            on_select=self._on_speaker_dropdown_change,
            visible=False,
        )
        # Speaker - numeric controls (for models without speaker_names)
        self.speaker_input = workspace_text_field(
            label="说话人 ID",
            value="0",
            width=100,
            dense=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            on_change=self._on_speaker_input_change,
        )
        self.speaker_total_text = ft.Text("/ 0", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.speaker_slider = ft.Slider(
            min=0, max=0, divisions=1, value=0,
            label="{value}",
            on_change=self._on_speaker_slider_change,
        )
        self.speaker_prev_btn = ft.IconButton(
            icon=ft.Icons.SKIP_PREVIOUS, tooltip="上一个",
            on_click=self._on_speaker_prev, icon_size=18,
        )
        self.speaker_next_btn = ft.IconButton(
            icon=ft.Icons.SKIP_NEXT, tooltip="下一个",
            on_click=self._on_speaker_next, icon_size=18,
        )
        self.speaker_id_row = ft.Row(
            controls=[
                ft.Text("说话人:", size=13),
                self.speaker_input,
                self.speaker_total_text,
                self.speaker_prev_btn,
                self.speaker_next_btn,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False,
        )
        self.speaker_container = ft.Container(
            content=ft.Column(
                controls=[
                    self.speaker_dropdown,
                    self.speaker_id_row,
                    self.speaker_slider,
                ],
                spacing=2,
            ),
            visible=False,
        )

        self._set_voice_choices()

        # Speed
        self.speed_slider = ft.Slider(
            min=0.5, max=2.0, divisions=15, value=1.0,
            label="{value}x",
            on_change=self._on_speed_change,
            expand=True,
        )
        self.speed_label = ft.Text("语速: 1.0x", size=13, width=80, no_wrap=True)

        model_settings_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("模型设置", size=14, weight=ft.FontWeight.W_500),
                    ft.Container(height=PADDING_SMALL),
                    self.engine_selector,
                    self.local_model_container,

                    ft.Divider(),
                    ft.Text("语音设置", size=14, weight=ft.FontWeight.W_500),
                    self.speaker_container,
                    self.edge_settings_container,
                    ft.Row(
                        controls=[self.speed_label, self.speed_slider],
                        spacing=0,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=PADDING_SMALL,
                scroll=ft.ScrollMode.AUTO,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
        )

        # ── Right: Output settings ──
        self.format_dropdown = workspace_dropdown(
            options=[
                ft.dropdown.Option(key="wav", text="WAV（无损）"),
                ft.dropdown.Option(key="mp3", text="MP3（压缩）"),
            ],
            value=self.config_service.get_config_value("tts_output_format", "wav"),
            label="输出格式",
            dense=True,
            on_select=self._on_format_change,
        )

        self.output_mode_radio = ft.RadioGroup(
            content=ft.Column(
                controls=[
                    ft.Radio(value="default", label="默认输出目录"),
                    ft.Radio(value="custom", label="自定义输出目录"),
                ],
                spacing=PADDING_SMALL // 2,
            ),
            value=self.config_service.get_config_value("tts_output_mode", "default"),
            on_change=self._on_output_mode_change,
        )

        self._default_output_dir = self.config_service.get_output_dir() / "tts_output"
        self.custom_output_dir = workspace_text_field(
            label="输出目录",
            value=str(self._default_output_dir),
            disabled=True,
            expand=True,
            dense=True,
        )
        self.browse_output_button = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="浏览",
            on_click=self._on_browse_output,
            disabled=True,
        )

        output_section = ft.Container(
            content=ft.Column(
                controls=[
                    ft.Text("输出选项", size=14, weight=ft.FontWeight.W_500),
                    ft.Container(height=PADDING_SMALL),
                    self.format_dropdown,
                    ft.Container(height=PADDING_MEDIUM),
                    ft.Text("输出路径:", size=13),
                    self.output_mode_radio,
                    ft.Row(
                        controls=[self.custom_output_dir, self.browse_output_button],
                        spacing=PADDING_SMALL,
                    ),
                ],
                spacing=PADDING_SMALL,
                scroll=ft.ScrollMode.AUTO,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
        )

        # ── Progress ──
        self.progress_bar = ft.ProgressBar(value=0, bar_height=8)
        self.progress_text = ft.Text("", size=13, color=ft.Colors.ON_SURFACE_VARIANT)
        self.progress_container = ft.Container(
            content=ft.Column(
                controls=[self.progress_bar, self.progress_text],
                spacing=PADDING_SMALL,
            ),
            padding=PADDING_MEDIUM,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            visible=False,
        )

        # ── Bottom buttons ──
        self.generate_button = ft.Button(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.SAVE_ALT, size=24),
                    ft.Text("生成语音文件", size=18, weight=ft.FontWeight.W_600),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=PADDING_MEDIUM,
            ),
            on_click=self._on_generate_click,
            disabled=True,
            style=ft.ButtonStyle(
                padding=ft.Padding.symmetric(horizontal=PADDING_LARGE * 2, vertical=PADDING_LARGE),
                shape=ft.RoundedRectangleBorder(radius=BORDER_RADIUS_MEDIUM),
            ),
        )
        generate_container = ft.Container(
            content=self.generate_button,
            alignment=ft.Alignment.CENTER,
            margin=ft.Margin.only(top=PADDING_MEDIUM, bottom=PADDING_SMALL),
        )

        text_input_area.expand = True
        text_input_area.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        for section in (model_settings_section, output_section):
            _simplify_option_groups(section)
            section.padding = 0
            section.border = None
            section.height = None
            section.content.scroll = None
        self.generate_button.content.tight = True
        self.generate_button.style = ft.ButtonStyle(
            color=ft.Colors.ON_PRIMARY, bgcolor=ft.Colors.PRIMARY,
            shape=ft.RoundedRectangleBorder(radius=8),
            padding=ft.Padding.symmetric(horizontal=16, vertical=10),
        )
        self.content = ft.Column([
            header,
            ResizableSplitRow(
                text_input_area,
                workspace_panel(ft.Column([model_settings_section, output_section], spacing=16,
                                          horizontal_alignment=ft.CrossAxisAlignment.STRETCH), scroll=ft.ScrollMode.AUTO, width=400),
                page=self._page,
                initial_ratio=0.56,
            ),
            self.progress_container,
            ft.Row([self.generate_button], alignment=ft.MainAxisAlignment.END),
        ], expand=True, spacing=10)

        self._apply_engine_visibility()
        self._refresh_button_states()
        self._update_output_controls()

    # ------------------------------------------------------------------
    # Model info
    # ------------------------------------------------------------------

    def _update_model_info(self, actual_num_speakers: int = 0) -> None:
        key = self.model_dropdown.value
        info = TTS_MODELS.get(key)
        if info:
            num_spk = actual_num_speakers if actual_num_speakers > 0 else info.num_speakers
            lines = [
                f"{info.language_support} · {num_spk} 种音色",
                info.quality,
            ]
            self.model_info_text.value = "\n".join(lines)
        else:
            self.model_info_text.value = ""

    # ------------------------------------------------------------------
    # Event Handlers
    # ------------------------------------------------------------------

    def _check_model_downloaded(self, key: str) -> bool:
        from services.model_store import get_model_store
        store = get_model_store(self.config_service)
        spec = store.catalog.get(f"tts:{key}")
        return spec is not None and store.inventory(spec)[0] == "downloaded"

    def _update_model_status(self) -> None:
        key = self.model_dropdown.value
        info = TTS_MODELS.get(key)
        if not info:
            return

        if self.tts_service.is_loaded() and self.tts_service.current_model == key:
            self.model_status_icon.icon = ft.Icons.CHECK_CIRCLE
            self.model_status_icon.color = ft.Colors.GREEN
            self.model_status_text.value = f"已加载"
        elif self._check_model_downloaded(key):
            self.model_status_icon.icon = ft.Icons.CHECK_CIRCLE
            self.model_status_icon.color = ft.Colors.GREEN
            self.model_status_text.value = f"已下载 (~{info.size_mb}MB)"
        else:
            self.model_status_icon.icon = ft.Icons.CLOUD_DOWNLOAD
            self.model_status_icon.color = ft.Colors.ORANGE
            self.model_status_text.value = "未下载"

    def _set_voice_choices(self):
        info = TTS_MODELS[self.model_dropdown.value]
        num_speakers = info.num_speakers
        if num_speakers > 1 and info.speaker_names:
            options = [
                ft.dropdown.Option(
                    key=str(sid),
                    text=_format_speaker_name(name),
                )
                for sid, name in sorted(info.speaker_names.items())
            ]
            self.speaker_dropdown.options = options
            self.speaker_dropdown.value = "0"
            self.speaker_dropdown.visible = True
            self.speaker_id_row.visible = False
            self.speaker_slider.visible = False
            self.speaker_container.visible = True
        elif num_speakers > 1:
            self.speaker_slider.max = num_speakers - 1
            self.speaker_slider.divisions = min(num_speakers - 1, 100)
            self.speaker_slider.value = 0
            self.speaker_input.value = "0"
            self.speaker_total_text.value = f"/ {num_speakers - 1}"
            self.speaker_dropdown.visible = False
            self.speaker_id_row.visible = True
            self.speaker_slider.visible = True
            self.speaker_container.visible = True
        else:
            self.speaker_container.visible = False

    def _apply_engine_visibility(self) -> None:
        is_edge = self.tts_engine == "edge"
        self.local_model_container.visible = not is_edge
        self.edge_settings_container.visible = is_edge
        if is_edge:
            self.speaker_container.visible = False
        else:
            self._set_voice_choices()

    def _populate_edge_voices(self, voices: list[dict]) -> None:
        if not voices:
            voices = self.edge_tts_service.get_popular_voices("")
        options = [
            ft.dropdown.Option(
                key=str(v.get("ShortName", "")),
                text=format_edge_voice_label(v),
            )
            for v in voices
            if v.get("ShortName")
        ]
        self.edge_voice_dropdown.options = options
        saved_voice = self.config_service.get_config_value("tts_edge_voice", "zh-CN-XiaoxiaoNeural")
        keys = {opt.key for opt in options}
        if saved_voice in keys:
            self.edge_voice_dropdown.value = saved_voice
        elif options:
            self.edge_voice_dropdown.value = options[0].key
            self.config_service.set_config_value("tts_edge_voice", options[0].key)

    def _on_engine_select(self, e) -> None:
        engine = self.engine_selector.value or "local"
        self.tts_engine = engine if engine in ("local", "edge") else "local"
        self.config_service.set_config_value("tts_engine", self.tts_engine)
        self._apply_engine_visibility()
        self._refresh_button_states()
        self._page.update()

    def _on_edge_locale_change(self, e) -> None:
        locale = self.edge_locale_dropdown.value or ""
        self.config_service.set_config_value("tts_edge_locale", locale)
        if self.edge_tts_service._voices_cache:
            voices = self.edge_tts_service._filter_voices(self.edge_tts_service._voices_cache, locale)
        else:
            voices = self.edge_tts_service.get_popular_voices(locale)
        self._populate_edge_voices(voices)
        self._page.update()

    def _on_edge_voice_change(self, e) -> None:
        if self.edge_voice_dropdown.value:
            self.config_service.set_config_value("tts_edge_voice", self.edge_voice_dropdown.value)

    async def _on_refresh_edge_voices(self, e) -> None:
        self.edge_refresh_btn.disabled = True
        self._page.update()
        try:
            locale = self.edge_locale_dropdown.value or ""
            voices = await self.edge_tts_service.list_voices(locale_prefix=locale, force_refresh=True)
            self._populate_edge_voices(voices)
            self._show_snackbar(f"已加载 {len(voices)} 个 Edge 在线音色", ft.Colors.GREEN)
        except Exception as ex:
            self._show_snackbar(f"刷新音色失败: {ex}", ft.Colors.ERROR)
        finally:
            self.edge_refresh_btn.disabled = False
            self._page.update()

    def _on_edge_pitch_change(self, e) -> None:
        val = int(round(self.edge_pitch_slider.value))
        self.edge_pitch_label.value = f"音调: {format_signed_unit(val, 'Hz')}"
        self._page.update()

    def _on_edge_volume_change(self, e) -> None:
        val = int(round(self.edge_volume_slider.value))
        self.edge_volume_label.value = f"音量: {format_signed_unit(val, '%')}"
        self._page.update()

    def _on_model_select(self, e) -> None:
        key = self.model_dropdown.value
        self.config_service.set_config_value("tts_model_key", key)
        self._set_voice_choices()
        self._update_model_info()
        self._update_model_status()
        self._refresh_button_states()
        self._page.update()

    def _on_format_change(self, e) -> None:
        self.config_service.set_config_value("tts_output_format", self.format_dropdown.value)

    def _on_speaker_dropdown_change(self, e) -> None:
        pass

    def _on_speaker_slider_change(self, e) -> None:
        val = int(self.speaker_slider.value)
        self.speaker_input.value = str(val)
        self._page.update()

    def _on_speaker_input_change(self, e) -> None:
        text = (self.speaker_input.value or "").strip()
        if not text:
            return
        try:
            val = int(text)
            max_val = int(self.speaker_slider.max)
            val = max(0, min(val, max_val))
            self.speaker_slider.value = val
            if str(val) != text:
                self.speaker_input.value = str(val)
            self._page.update()
        except ValueError:
            pass

    def _on_speaker_prev(self, e) -> None:
        val = max(0, int(self.speaker_slider.value) - 1)
        self.speaker_slider.value = val
        self.speaker_input.value = str(val)
        self._page.update()

    def _on_speaker_next(self, e) -> None:
        max_val = int(self.speaker_slider.max)
        val = min(max_val, int(self.speaker_slider.value) + 1)
        self.speaker_slider.value = val
        self.speaker_input.value = str(val)
        self._page.update()

    def _on_speed_change(self, e) -> None:
        val = round(self.speed_slider.value, 1)
        self.speed_label.value = f"语速: {val}x"
        self._page.update()

    def _on_text_change(self, e) -> None:
        text = self.text_input.value or ""
        self.char_count_text.value = f"{len(text)} 字"
        self._refresh_button_states()
        self._page.update()

    def _on_output_mode_change(self, e) -> None:
        mode = self.output_mode_radio.value
        self.config_service.set_config_value("tts_output_mode", mode)
        self._update_output_controls()
        self._page.update()

    def _update_output_controls(self) -> None:
        is_custom = self.output_mode_radio.value == "custom"
        self.custom_output_dir.disabled = not is_custom
        self.browse_output_button.disabled = not is_custom

    async def _on_browse_output(self, e) -> None:
        result = await get_directory_path(self._page, dialog_title="选择输出目录")
        if result:
            self.custom_output_dir.value = result
            self._page.update()

    def _get_output_dir(self) -> Path:
        if self.output_mode_radio.value == "custom":
            return Path(self.custom_output_dir.value)
        return self._default_output_dir

    # ------------------------------------------------------------------
    # Download / Load / Unload
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Preview (play last generated file)
    # ------------------------------------------------------------------
    # Generate file
    # ------------------------------------------------------------------

    @model_action
    async def _on_generate_click(self, e) -> None:
        text = (self.text_input.value or "").strip()
        if not text:
            return

        fmt = self.format_dropdown.value or "wav"
        output_dir = self._get_output_dir()
        output_dir.mkdir(parents=True, exist_ok=True)

        add_sequence = self.config_service.get_config_value("output_add_sequence", False)
        output_path = get_unique_path(output_dir / f"tts_output.{fmt}", add_sequence=add_sequence)

        if self.tts_engine == "edge":
            await self._do_generate_edge(text, output_path, fmt)
            return

        if not self.tts_service.is_loaded():
            return
        await self._do_generate(text, output_path, fmt)

    async def _do_generate_edge(self, text: str, output_path: Path, fmt: str) -> None:
        if self.is_processing:
            return
        self.is_processing = True
        self.generate_button.disabled = True
        self.progress_container.visible = True
        self.progress_bar.value = None
        self.progress_text.value = "正在使用 Edge TTS 合成..."
        self._page.update()

        try:
            voice = self.edge_voice_dropdown.value or "zh-CN-XiaoxiaoNeural"
            rate = speed_to_edge_rate(round(self.speed_slider.value, 1))
            pitch = format_signed_unit(self.edge_pitch_slider.value, "Hz")
            volume = format_signed_unit(self.edge_volume_slider.value, "%")
            srt_path = output_path.with_suffix(".srt") if self.edge_export_srt_checkbox.value else None

            def on_progress(pct: float, msg: str):
                self.progress_bar.value = pct
                self.progress_text.value = msg
                self._page.update()

            await self.edge_tts_service.synthesize_to_file(
                text,
                output_path,
                voice=voice,
                rate=rate,
                volume=volume,
                pitch=pitch,
                output_format=fmt,
                ffmpeg_service=self.ffmpeg_service,
                subtitle_path=srt_path,
                progress_callback=on_progress,
            )

            self._last_generated_file = output_path
            self.progress_bar.value = 1.0
            saved_msg = f"已保存: {output_path}"
            if srt_path and srt_path.exists():
                saved_msg += f"（含字幕 {srt_path.name}）"
            self.progress_text.value = saved_msg
            self._show_snackbar(f"已保存: {output_path.name}", ft.Colors.GREEN)
        except Exception as ex:
            logger.error(f"Edge TTS 生成失败: {ex}")
            self.progress_bar.value = 0
            self.progress_text.value = f"生成失败: {str(ex)[:60]}"
            self._show_snackbar(f"Edge TTS 生成失败: {ex}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self._refresh_button_states()
            self._page.update()

    async def _do_generate(self, text: str, output_path: Path, fmt: str) -> None:
        if self.is_processing:
            return
        self.is_processing = True
        self.generate_button.disabled = True
        self.progress_container.visible = True
        self.progress_bar.value = 0
        self.progress_text.value = "正在合成..."
        self._page.update()

        try:
            sid = self._get_speaker_id()
            speed = round(self.speed_slider.value, 1)

            last_ui_update = [0.0]

            def on_progress(current: int, total: int):
                if total > 0:
                    now = time.monotonic()
                    if current >= total or now - last_ui_update[0] > 0.5:
                        last_ui_update[0] = now

                        async def _update_ui(c=current, t=total) -> None:
                            self.progress_bar.value = c / t
                            self.progress_text.value = f"合成中: {c}/{t} 段"
                            self._page.update()

                        try:
                            self._page.run_task(_update_ui)
                        except Exception:
                            pass

            await asyncio.to_thread(
                self.tts_service.generate_to_file,
                text, output_path, sid, speed, fmt, on_progress,
            )

            self._last_generated_file = output_path
            self.progress_bar.value = 1.0
            self.progress_text.value = f"已保存: {output_path}"
            self._show_snackbar(f"已保存: {output_path.name}", ft.Colors.GREEN)
        except Exception as ex:
            logger.error(f"TTS 生成失败: {ex}")
            self.progress_text.value = f"生成失败: {str(ex)[:60]}"
            self._show_snackbar(f"生成失败: {ex}", ft.Colors.ERROR)
        finally:
            self.is_processing = False
            self._refresh_button_states()
            self._page.update()

    # ------------------------------------------------------------------
    # Batch
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_speaker_id(self) -> int:
        if not self.speaker_container.visible:
            return 0
        if self.speaker_dropdown.visible:
            return int(self.speaker_dropdown.value or "0")
        return int(self.speaker_slider.value)

    def _refresh_button_states(self) -> None:
        has_text = bool((self.text_input.value or "").strip())

        self.engine_selector.disabled = self.is_downloading or self.is_processing
        self.model_dropdown.disabled = self.is_downloading or self.is_processing
        self.generate_button.disabled = not has_text or self.is_processing

    def _show_snackbar(self, message: str, color: str = None) -> None:
        snackbar = ft.SnackBar(
            content=ft.Text(message, color=ft.Colors.WHITE if color else None),
            bgcolor=color,
            duration=3000,
        )
        self._page.show_dialog(snackbar)

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def _release_sessions(self):
        self.tts_service.unload_model()

    async def prepare_models(self):
        if self.tts_engine == "edge":
            return
        key = self.model_dropdown.value
        if not self.tts_service.is_loaded() or self.tts_service.current_model != key:
            await asyncio.to_thread(self.tts_service.load_model, key, TTS_MODELS[key], None, 4)

    def _dispose_tool(self) -> None:
        import gc

        self._last_generated_file = None
        self.tts_service.cleanup()
        self.on_back = None
        self.content = None
        gc.collect()
