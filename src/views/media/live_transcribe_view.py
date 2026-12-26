# -*- coding: utf-8 -*-
"""实时会议纪要与麦克风听写视图模块。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_output_options_panel,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from utils.file_utils import reveal_in_file_manager
from utils.tool_handoff import build_result_handoff_bar, send_to_tool


class LiveTranscribeView(ft.Container):
    """基于 FFmpeg 麦克风采集 + sherpa-onnx 离线实时转写 + 纪要/待办提炼的工作台。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        from services.live_transcribe_service import LiveTranscribeService

        self.live_service = LiveTranscribeService(
            on_segment=self._on_segment,
            on_level=self._on_audio_level,
            on_status=lambda msg: self._run_on_ui(
                lambda: (setattr(self.status_text, "value", msg) if hasattr(self, "status_text") else None, self._safe_update())
            ),
            on_error=lambda err: self._run_on_ui(
                lambda: (setattr(self.status_text, "value", f"错误: {err}") if hasattr(self, "status_text") else None, self._safe_update())
            ),
        )
        self._speech_service = None
        self.segments: list = []
        self.summary_data: dict = {"summary": "", "todos": [], "key_points": []}
        self.is_processing = False
        self._default_output_dir = self.config_service.get_output_dir() / "meetings"
        self._last_level_push: float = 0.0
        self._build_ui()
        self._load_devices()

    def _build_ui(self) -> None:
        header = tool_header(
            "实时会议纪要",
            "麦克风离线实时转写（无需联网上传），支持导出 Markdown/SRT 并自动提炼会议纪要与待办提醒",
            self._on_back_click,
        )

        self.device_dd = workspace_dropdown(label="麦克风设备", value="", options=[], dense=True, width=220)
        self.title_tf = workspace_text_field(label="会议主题", value="会议纪要", dense=True, width=220)
        self.save_wav_sw = workspace_switch(label="同时录制 WAV 原音", value=True)

        self.start_btn = ft.FilledButton("开始听写", icon=ft.Icons.MIC_ROUNDED, on_click=self._on_start)
        self.pause_btn = ft.Button("暂停", icon=ft.Icons.PAUSE_ROUNDED, on_click=self._on_toggle_pause, disabled=True)
        self.stop_btn = ft.Button("停止", icon=ft.Icons.STOP_ROUNDED, on_click=self._on_stop, disabled=True)
        self.state_pill = status_pill("待机", tone="neutral")

        top_bar = ft.Row(
            [
                self.device_dd,
                self.title_tf,
                self.save_wav_sw,
                self.state_pill,
                self.start_btn,
                self.pause_btn,
                self.stop_btn,
            ],
            wrap=True,
            spacing=8,
            run_spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.level_bar = ft.ProgressBar(value=0, height=4, visible=False, border_radius=2)
        self.transcript_list = ft.ListView(expand=True, spacing=6, auto_scroll=True)
        self.transcript_empty = ft.Column(
            [
                ft.Icon(ft.Icons.MIC_NONE_ROUNDED, size=44, color=ft.Colors.OUTLINE),
                ft.Text("点击上方「开始听写」即可离线实时转写麦克风语音", size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text("音频仅在本机处理，支持随时暂停、导出 SRT / Markdown 与自动提炼待办", size=11, color=ft.Colors.OUTLINE),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
        )
        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.SUBTITLES_OUTLINED, size=16, color=ft.Colors.PRIMARY),
                            ft.Text("实时转写文稿", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear),
                            ft.TextButton("导出 SRT", icon=ft.Icons.DOWNLOAD_ROUNDED, on_click=self._on_export_srt),
                            ft.TextButton("导出 MD", icon=ft.Icons.ARTICLE_OUTLINED, on_click=self._on_export_md),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.level_bar,
                    ft.Container(
                        content=ft.Stack(
                            [
                                ft.Container(content=self.transcript_empty, alignment=ft.Alignment.CENTER),
                                self.transcript_list,
                            ],
                            expand=True,
                        ),
                        expand=True,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=10,
                        padding=PADDING_SMALL,
                    ),
                ],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

        self.summary_field = workspace_text_field(
            label="会议摘要 / 要点",
            multiline=True,
            min_lines=5,
            max_lines=10,
            hint_text="点击「生成纪要与待办」自动提炼要点...",
        )
        self.todos_field = workspace_text_field(
            label="提取的待办事项（每行一条）",
            multiline=True,
            min_lines=4,
            max_lines=8,
            hint_text="提取后可一键发送到「定时提醒」或「随手记事本」",
        )
        self.output_panel = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
            subdir="meetings",
        )
        self.status_text = ft.Text("就绪（首次使用请确保已下载本地语音识别模型并授权麦克风）", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT)

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("纪要与待办", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.FilledButton("生成纪要与待办", icon=ft.Icons.AUTO_AWESOME, on_click=self._on_generate_summary),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.summary_field,
                    self.todos_field,
                    self.output_panel,
                    build_result_handoff_bar(
                        self._page,
                        source_tool_id="audio.live_transcribe",
                        get_text=self._combined_markdown,
                        extra_targets=[
                            ("others.notepad", "存入记事本"),
                            ("others.reminder", "创建提醒"),
                            ("others.translate", "翻译纪要"),
                        ],
                    ),
                    self.status_text,
                ],
                spacing=8,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
            width=360,
        )

        self.content = ft.Column(
            [
                header,
                top_bar,
                ResizableSplitRow(left=left_pane, right=right_pane, page=self._page, initial_ratio=0.62, min_ratio=0.35, max_ratio=0.80, expand=True),
            ],
            spacing=10,
            expand=True,
        )

    def _safe_update(self) -> None:
        if self._page:
            try:
                self._page.update()
            except Exception:
                pass

    def _load_devices(self) -> None:
        from services.live_transcribe_service import list_audio_input_devices

        try:
            devs = list_audio_input_devices()
        except Exception:
            devs = []
        opts = [
            ft.dropdown.Option(key=str(d.get("id", d.get("index", i))), text=str(d.get("name", f"设备 {i}")))
            for i, d in enumerate(devs)
        ]
        if not opts:
            opts = [ft.dropdown.Option(key="0", text="默认麦克风")]
        self.device_dd.options = opts
        self.device_dd.value = opts[0].key
        self._safe_update()

    def _resolve_output_dir(self) -> Path:
        if hasattr(self, "output_panel") and hasattr(self.output_panel, "resolve_dir"):
            out = Path(self.output_panel.resolve_dir(self._default_output_dir))
        else:
            out = self._default_output_dir
        out.mkdir(parents=True, exist_ok=True)
        return out

    def _run_on_ui(self, fn: Callable) -> None:
        async def _apply() -> None:
            fn()

        try:
            self._page.run_task(_apply)
        except Exception:
            pass

    def _on_audio_level(self, level: float) -> None:
        now = time.monotonic()
        if now - self._last_level_push < 0.08:
            return
        self._last_level_push = now
        val = max(0.0, min(1.0, float(level)))

        def _update() -> None:
            self.level_bar.value = val
            self._safe_update()

        self._run_on_ui(_update)

    def _on_segment(self, seg) -> None:
        def _append() -> None:
            self.segments.append(seg)
            self.transcript_empty.visible = False
            self.transcript_list.controls.append(
                ft.Container(
                    content=ft.Row(
                        [
                            status_pill(seg.timestamp_str, tone="info"),
                            ft.Text(seg.text, size=13, selectable=True, expand=True),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                )
            )
            self._safe_update()

        self._run_on_ui(_append)

    def _ensure_speech_service_loaded(self) -> tuple[bool, str]:
        """自动探测并加载本机已安装的 SenseVoice 离线语音识别模型。"""
        if self._speech_service is not None and getattr(self._speech_service, "recognizer", None) is not None:
            return True, "模型已就绪"
        models_root = self.config_service.get_data_dir() / "models" / "whisper"
        candidates = [
            models_root / "sensevoice_zh_en_ja_ko_yue_int8" / "model.int8.onnx",
            models_root / "sensevoice_zh_en_ja_ko_yue" / "model.onnx",
        ]
        for model_file in candidates:
            tokens_file = model_file.parent / "tokens.txt"
            if model_file.is_file() and tokens_file.is_file():
                try:
                    from services.ffmpeg_service import FFmpegService
                    from services.speech_recognition_service import SpeechRecognitionService

                    ff = FFmpegService(self.config_service)
                    svc = SpeechRecognitionService(model_dir=model_file.parent, ffmpeg_service=ff)
                    svc.load_sensevoice_model(model_file, tokens_file, language="auto")
                    self._speech_service = svc
                    self.live_service.speech_service = svc
                    return True, f"已加载 {model_file.parent.name}"
                except Exception as exc:
                    return False, f"加载语音模型失败: {exc}"
        return False, "未检测到已下载的 SenseVoice 语音识别模型（请在「音视频转文字」中先下载）"

    async def _on_start(self, e=None) -> None:
        self.start_btn.disabled = True
        self.status_text.value = "正在加载语音识别模型..."
        self._safe_update()
        ok_asr, asr_msg = await asyncio.to_thread(self._ensure_speech_service_loaded)
        if not ok_asr:
            self.start_btn.disabled = False
            self.status_text.value = asr_msg
            self._safe_update()
            return
        wav_path: Optional[Path] = None
        if self.save_wav_sw.value:
            out_dir = self._resolve_output_dir()
            wav_path = out_dir / f"meeting_{int(time.time())}.wav"
        try:
            self.live_service.start(
                device_id=self.device_dd.value or "0",
                record_wav_path=wav_path,
            )
            self.is_processing = True
            self.level_bar.visible = True
            self.level_bar.value = 0.0
            self.start_btn.disabled = True
            self.pause_btn.disabled = False
            self.stop_btn.disabled = False
            self.state_pill.content.value = "听写中"
            self.status_text.value = f"{asr_msg} · 正在实时采集麦克风并转写..."
        except Exception as exc:
            self.start_btn.disabled = False
            self.status_text.value = f"启动实时听写失败: {exc}"
        self._safe_update()

    def _on_toggle_pause(self, e=None) -> None:
        if getattr(self.live_service, "is_paused", False):
            self.live_service.resume()
            self.pause_btn.content = "暂停"
            self.state_pill.content.value = "听写中"
        else:
            self.live_service.pause()
            self.pause_btn.content = "继续"
            self.state_pill.content.value = "已暂停"
        self._safe_update()

    def _on_stop(self, e=None) -> None:
        try:
            self.live_service.stop()
        except Exception:
            pass
        self.is_processing = False
        self.level_bar.visible = False
        self.level_bar.value = 0.0
        self.start_btn.disabled = False
        self.pause_btn.disabled = True
        self.pause_btn.content = "暂停"
        self.stop_btn.disabled = True
        self.state_pill.content.value = "已停止"
        self.status_text.value = f"已停止听写，共记录 {len(self.segments)} 段"
        self._safe_update()

    def _on_clear(self, e=None) -> None:
        self.segments.clear()
        self.transcript_list.controls.clear()
        self.transcript_empty.visible = True
        self.summary_field.value = ""
        self.todos_field.value = ""
        self._safe_update()

    async def _on_generate_summary(self, e=None) -> None:
        if not self.segments:
            self.status_text.value = "暂无转写内容"
            self._safe_update()
            return
        from services.live_transcribe_service import extract_summary_and_todos

        res = await asyncio.to_thread(extract_summary_and_todos, list(self.segments))
        self.summary_data = res
        points = "\n".join(f"- {p}" for p in (res.get("key_points") or []))
        self.summary_field.value = f"{res.get('summary', '')}\n\n{points}".strip()
        self.todos_field.value = "\n".join(res.get("todos") or [])
        self.status_text.value = "已生成会议摘要与待办事项"
        self._safe_update()

    def _combined_markdown(self) -> str:
        from services.live_transcribe_service import format_markdown

        return format_markdown(
            self.segments,
            title=self.title_tf.value or "会议纪要",
            summary=self.summary_field.value or "",
        )

    def _on_export_srt(self, e=None) -> None:
        if not self.segments:
            return
        from services.live_transcribe_service import format_srt

        out_dir = self._resolve_output_dir()
        out_path = out_dir / f"meeting_{int(time.time())}.srt"
        out_path.write_text(format_srt(self.segments), encoding="utf-8")
        self.status_text.value = f"已导出 SRT: {out_path}"
        reveal_in_file_manager(out_path)
        self._safe_update()

    def _on_export_md(self, e=None) -> None:
        if not self.segments:
            return
        out_dir = self._resolve_output_dir()
        out_path = out_dir / f"meeting_{int(time.time())}.md"
        out_path.write_text(self._combined_markdown(), encoding="utf-8")
        self.status_text.value = f"已导出 Markdown: {out_path}"
        reveal_in_file_manager(out_path)
        self._safe_update()

    def cleanup(self) -> None:
        try:
            self.live_service.stop()
        except Exception:
            pass
        if self._speech_service is not None:
            try:
                self._speech_service.unload_model()
            except Exception:
                pass
            self._speech_service = None

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()
