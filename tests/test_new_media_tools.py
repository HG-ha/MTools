"""Tests for MediaEditService and the 5 new media tool views + MediaView parity."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft

from components.model_controls import _model_ids
from services import ConfigService
from services.media_edit_service import MediaEditService, compute_speech_segments
from views.media.audio_edit_view import AudioEditView
from views.media.media_info_view import MediaInfoView
from views.media.media_view import MediaView
from views.media.silence_remove_view import SilenceRemoveView
from views.media.video_to_gif_view import VideoToGifView
from views.media.video_trim_merge_view import VideoTrimMergeView


class NewMediaToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch.object(ConfigService, "_get_config_dir", return_value=self.root))
        self.enterContext(patch.object(ConfigService, "_get_default_data_dir", return_value=self.root))
        self.enterContext(patch.object(ft.Control, "update", lambda *args: None))
        self.enterContext(patch("components.model_controls.get_model_store", return_value=Mock(catalog={})))
        self.config = ConfigService()
        self.page = SimpleNamespace(update=Mock(), run_task=Mock(), show_dialog=Mock(), pop_dialog=Mock())
        self.ff = Mock()
        self.ff.get_ffmpeg_path.return_value = "ffmpeg"
        self.ff.get_ffprobe_path.return_value = "ffprobe"
        self.ff.is_ffmpeg_available.return_value = (True, "ffmpeg")
        self.ff.safe_probe.return_value = {
            "format": {"format_name": "mp4", "duration": "10.0", "bit_rate": "500000", "size": "102400"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 640, "height": 360, "r_frame_rate": "30/1"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "sample_rate": "44100", "channels": 2},
            ],
        }

    def test_compute_speech_segments(self):
        segs = compute_speech_segments(10.0, [(0.0, 1.0), (4.0, 5.5), (9.0, 10.0)], padding=0.1)
        self.assertEqual(len(segs), 2)
        self.assertAlmostEqual(segs[0][0], 0.9, places=2)
        self.assertAlmostEqual(segs[0][1], 4.1, places=2)
        self.assertAlmostEqual(segs[1][0], 5.4, places=2)
        self.assertAlmostEqual(segs[1][1], 9.1, places=2)

    def test_media_edit_service_probe_and_commands(self):
        sample_mp4 = self.root / "clip.mp4"
        sample_mp4.write_bytes(b"fake")
        svc = MediaEditService(self.ff)
        info = svc.probe_media_info(sample_mp4)
        self.assertEqual(info["duration"], 10.0)
        self.assertEqual(len(info["video_streams"]), 1)
        self.assertEqual(len(info["audio_streams"]), 1)

        with patch("services.media_edit_service.subprocess.run") as run_mock:
            run_mock.return_value = SimpleNamespace(returncode=0, stderr=b"")
            out = svc.trim_video(sample_mp4, self.root / "out.mp4", start_time="1", end_time="5", lossless=True)
            self.assertEqual(out, self.root / "out.mp4")
            cmd = run_mock.call_args[0][0]
            self.assertIn("-ss", cmd)
            self.assertIn("-to", cmd)
            self.assertIn("copy", cmd)

            svc.video_to_gif(sample_mp4, self.root / "out.gif", fps=15, width=320)
            gif_cmd = run_mock.call_args[0][0]
            self.assertTrue(any("palettegen" in str(x) for x in gif_cmd))

            svc.normalize_audio(sample_mp4, self.root / "norm.mp3", mode="loudnorm", target_lufs=-14.0)
            norm_cmd = run_mock.call_args[0][0]
            self.assertTrue(any("loudnorm=I=-14.0" in str(x) for x in norm_cmd))

    def test_new_media_views_and_drop_parity(self):
        v_mp4 = self.root / "a.mp4"
        v_mp4.write_bytes(b"v")
        a_mp3 = self.root / "a.mp3"
        a_mp3.write_bytes(b"a")

        sr = SilenceRemoveView(self.page, self.config, self.ff)
        self.assertEqual(_model_ids(sr), [])
        sr.add_files([v_mp4])
        self.assertFalse(sr.process_button.disabled)

        vtm = VideoTrimMergeView(self.page, self.config, self.ff)
        vtm.add_files([v_mp4])
        self.assertFalse(vtm.process_button.disabled)

        gifv = VideoToGifView(self.page, self.config, self.ff)
        gifv.add_files([v_mp4])
        self.assertFalse(gifv.process_button.disabled)

        aev = AudioEditView(self.page, self.config, self.ff)
        aev.add_files([a_mp3])
        self.assertFalse(aev.process_button.disabled)

        miv = MediaInfoView(self.page, self.config, self.ff)
        miv.add_files([v_mp4])
        self.assertIn("h264", miv.info_field.value)

        parent = ft.Container()
        mv = MediaView(self.page, self.config, parent)
        grid = mv.content.controls[0]
        self.assertEqual(len(grid.controls), len(mv._drop_tool_map))
        for view_name in ("audio_edit", "silence_remove", "video_trim_merge", "video_to_gif", "media_info"):
            mv.ffmpeg_service = self.ff
            mv._open_view(view_name)
            self.assertEqual(mv.current_sub_view_type, view_name)
            mv._back_to_main()
            self.assertIsNone(mv.current_sub_view)
