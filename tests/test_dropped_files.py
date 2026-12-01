"""Dropped files and picker results must leave tools equally ready to run."""

import asyncio
import importlib
import inspect
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import flet as ft

from services import ConfigService
from views.media.video_enhance_view import VideoEnhanceView
from views.media.video_interpolation_view import VideoInterpolationView
from views.media.video_convert_view import VideoConvertView
from views.media.video_subtitle_view import VideoSubtitleView


class DroppedFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, '_get_config_dir', return_value=self.root))
        self.enterContext(patch.object(ConfigService, '_get_default_data_dir', return_value=self.root))
        self.config = ConfigService()
        self.page = SimpleNamespace(update=Mock(), run_task=Mock(), show_dialog=Mock())
        self.ff = Mock()
        self.ff.get_ffmpeg_path.return_value = None
        self.ff.is_ffmpeg_available.return_value = (True, '')
        self.ff.get_preferred_gpu_encoder.return_value = None
        self.ff.detect_gpu_encoders.return_value = {'available': False, 'encoders': []}
        self.ff.safe_probe.return_value = {'streams': [
            {'codec_type': 'video', 'width': 64, 'height': 48}, {'codec_type': 'audio'}]}
        self.enterContext(patch.object(ft.Control, 'update', lambda *args: None))
        self.enterContext(patch('views.media.video_subtitle_view.get_system_fonts', return_value=[('Arial', 'Arial')]))
        self.enterContext(patch('components.model_controls.get_model_store', return_value=Mock()))
        self.source = self.root / 'sample.mp4'
        self.source.write_bytes(b'fixture')
        self.invalid = self.root / 'sample.txt'
        self.invalid.write_text('not video')

    def views(self):
        for cls in (VideoEnhanceView, VideoInterpolationView, VideoConvertView, VideoSubtitleView):
            yield cls(self.page, self.config, self.ff, None)

    @staticmethod
    def button(view):
        control = next(getattr(view, name) for name in ('process_button', 'convert_button', 'process_btn')
                       if hasattr(view, name))
        return control.content

    def test_drop_picker_folder_duplicates_clear_and_busy_states(self):
        for view in self.views():
            with self.subTest(tool=type(view).__name__):
                button = self.button(view)
                self.assertTrue(button.disabled)
                view.add_files([self.invalid])
                self.assertTrue(button.disabled)
                view.add_files([self.source])
                self.assertFalse(button.disabled)
                view.add_files([self.source])
                self.assertEqual(view.selected_files, [self.source])
                view.selected_files.clear()
                view._update_file_list()
                self.assertTrue(button.disabled)
                view.add_files([self.root])
                self.assertFalse(button.disabled)
                self.assertEqual(view.selected_files, [self.source])
                view.selected_files.clear()
                view._update_file_list()
                module = importlib.import_module(type(view).__module__)
                with patch.object(module, 'pick_files', AsyncMock(return_value=[SimpleNamespace(path=str(self.source))])):
                    handler = view._on_select_files
                    asyncio.run(handler(None) if inspect.signature(handler).parameters else handler())
                self.assertFalse(button.disabled)
                flag = 'is_converting' if isinstance(view, VideoConvertView) else 'is_processing'
                setattr(view, flag, True)
                view._update_file_list()
                self.assertTrue(button.disabled)

    def test_video_enhance_pending_drop_becomes_ready_after_ui_is_built(self):
        view = VideoEnhanceView(self.page, self.config, self.ff, None)
        view._ui_built = False
        view.add_files([self.source])
        self.assertTrue(self.button(view).disabled)
        self.assertEqual(view._pending_files, [self.source])
        view._ui_built = True
        view._process_pending_files()
        self.assertEqual(view.selected_files, [self.source])
        self.assertFalse(self.button(view).disabled)
