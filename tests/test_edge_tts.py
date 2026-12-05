"""Tests for Edge TTS integration in service, view, model lifecycle, and MCP."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import flet as ft

from components.model_controls import _model_ids
from services import ConfigService
from services.edge_tts_service import (
    EdgeTTSService,
    format_edge_voice_label,
    format_signed_unit,
    speed_to_edge_rate,
)
from views.media.text_to_speech_view import TextToSpeechView


class _FakeCommunicate:
    def __init__(self, text, voice="", rate="", volume="", pitch="", proxy=None):
        self.text = text
        self.voice = voice
        self.rate = rate
        self.volume = volume
        self.pitch = pitch

    async def stream(self):
        yield {"type": "audio", "data": b"ID3-fake-mp3-bytes"}
        yield {
            "type": "SentenceBoundary",
            "offset": 1000000,
            "duration": 5000000,
            "text": self.text,
        }


class EdgeTTSTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, "_get_config_dir", return_value=self.root))
        self.enterContext(patch.object(ConfigService, "_get_default_data_dir", return_value=self.root))
        self.enterContext(patch.object(ft.Control, "update", lambda *args: None))
        self.enterContext(patch("components.model_controls.get_model_store", return_value=Mock(catalog={})))
        self.config = ConfigService()
        self.page = SimpleNamespace(update=Mock(), run_task=Mock(), show_dialog=Mock(), pop_dialog=Mock())

    def test_helpers(self):
        self.assertEqual(speed_to_edge_rate(1.0), "+0%")
        self.assertEqual(speed_to_edge_rate(1.25), "+25%")
        self.assertEqual(speed_to_edge_rate(0.8), "-20%")
        self.assertEqual(speed_to_edge_rate(2.5), "+100%")
        self.assertEqual(format_signed_unit(0, "Hz"), "+0Hz")
        self.assertEqual(format_signed_unit(-5, "Hz"), "-5Hz")
        label = format_edge_voice_label({"ShortName": "zh-CN-XiaoxiaoNeural", "FriendlyName": "晓晓"})
        self.assertIn("zh-CN-XiaoxiaoNeural", label)

    def test_service_synthesize_mp3_and_srt(self):
        svc = EdgeTTSService()
        out_mp3 = self.root / "out.mp3"
        out_srt = self.root / "out.srt"
        with patch("edge_tts.Communicate", _FakeCommunicate):
            result = asyncio.run(
                svc.synthesize_to_file(
                    "你好世界",
                    out_mp3,
                    voice="zh-CN-XiaoxiaoNeural",
                    rate="+10%",
                    pitch="+2Hz",
                    output_format="mp3",
                    subtitle_path=out_srt,
                )
            )
        self.assertEqual(result, out_mp3)
        self.assertTrue(out_mp3.exists())
        self.assertEqual(out_mp3.read_bytes(), b"ID3-fake-mp3-bytes")
        self.assertTrue(out_srt.exists())
        self.assertIn("你好世界", out_srt.read_text(encoding="utf-8"))

    def test_service_list_voices_fallback(self):
        svc = EdgeTTSService()
        with patch("edge_tts.list_voices", AsyncMock(side_effect=RuntimeError("offline"))):
            voices = asyncio.run(svc.list_voices(locale_prefix="zh", force_refresh=True))
        self.assertTrue(len(voices) >= 5)
        self.assertTrue(all("zh" in v["Locale"].lower() for v in voices))

    def test_view_engine_switch_skips_model_download(self):
        ff = Mock()
        ff.get_ffmpeg_path.return_value = None
        view = TextToSpeechView(self.page, self.config, ff)
        self.assertEqual(view.tts_engine, "local")
        self.assertTrue(view.local_model_container.visible)
        self.assertFalse(view.edge_settings_container.visible)
        self.assertTrue(len(_model_ids(view)) == 1)

        view.engine_selector.value = "edge"
        view._on_engine_select(None)
        self.assertEqual(view.tts_engine, "edge")
        self.assertFalse(view.local_model_container.visible)
        self.assertTrue(view.edge_settings_container.visible)
        self.assertEqual(_model_ids(view), [])

        view.format_dropdown.value = "mp3"
        view.text_input.value = "测试 Edge TTS 合成"
        view._on_text_change(None)
        self.assertFalse(view.generate_button.disabled)
        with patch("edge_tts.Communicate", _FakeCommunicate):
            asyncio.run(view._on_generate_click(None))
        self.assertIsNotNone(view._last_generated_file)
        self.assertTrue(view._last_generated_file.exists())

    def test_mcp_audio_edge_tts_and_app_import(self):
        import mcp_server.app  # noqa: F401
        from mcp_server.handlers import call_handler
        from mcp_server.runtime import init_runtime

        init_runtime(self.config)
        out_file = self.root / "mcp_edge.mp3"
        with patch("edge_tts.Communicate", _FakeCommunicate):
            resp = call_handler(
                "mtools_audio",
                action="text_to_speech",
                text="MCP 测试",
                output_path=str(out_file),
                tts_engine="edge",
                voice="zh-CN-YunxiNeural",
                speed=1.2,
            )
        payload = json.loads(resp)
        self.assertTrue(payload["ok"], msg=resp)
        self.assertEqual(payload["engine"], "edge")
        self.assertTrue(out_file.exists())
