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

    def test_real_ffmpeg_video_and_audio_clipping_all_modes(self):
        import asyncio
        import json
        import shutil
        import subprocess
        from services import FFmpegService

        ffmpeg_bin = shutil.which("ffmpeg")
        ffprobe_bin = shutil.which("ffprobe")
        if not ffmpeg_bin or not ffprobe_bin:
            self.skipTest("ffmpeg/ffprobe not installed in environment")

        real_ff = Mock(spec=FFmpegService)
        real_ff.get_ffmpeg_path.return_value = ffmpeg_bin
        real_ff.get_ffprobe_path.return_value = ffprobe_bin
        real_ff.is_ffmpeg_available.return_value = (True, ffmpeg_bin)

        def _real_probe(file_path: str):
            raw = subprocess.check_output(
                [ffprobe_bin, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(file_path)]
            )
            return json.loads(raw.decode("utf-8"))

        real_ff.safe_probe.side_effect = _real_probe
        svc = MediaEditService(real_ff)

        # 构造单 GOP (keyint=250, 仅 0.0s 处一个关键帧) 的 10s 分色视频:
        # 0~3s 纯红, 3~7s 纯绿, 7~10s 纯蓝
        src_mp4 = self.root / "rgb_10s.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "lavfi", "-i", "color=c=red:s=320x240:r=30:d=3",
                "-f", "lavfi", "-i", "color=c=green:s=320x240:r=30:d=4",
                "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=30:d=3",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                "-map", "[v]", "-map", "3:a",
                "-c:v", "libx264", "-g", "250", "-sc_threshold", "0", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(src_mp4),
            ],
            check=True,
            capture_output=True,
        )

        def _decode_rgb_frames(video_file: Path) -> list[tuple[int, int, int]]:
            raw = subprocess.check_output(
                [ffmpeg_bin, "-v", "error", "-i", str(video_file), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
            )
            stride = 320 * 240 * 3
            n = len(raw) // stride
            return [tuple(raw[i * stride : i * stride + 3]) for i in range(n)]

        # 1. 默认帧级精准截取 3s -> 7s：时长必须为 4.0s (120 帧)，首尾像素全为绿色（不混入红/蓝）
        out_acc = self.root / "trim_accurate.mp4"
        svc.trim_video(src_mp4, out_acc, start_time="00:00:03", end_time="00:00:07", cut_mode="accurate")
        info_acc = svc.probe_media_info(out_acc)
        self.assertAlmostEqual(info_acc["duration"], 4.0, delta=0.12)
        px_acc = _decode_rgb_frames(out_acc)
        self.assertTrue(118 <= len(px_acc) <= 122)
        for sample_px in (px_acc[0], px_acc[len(px_acc) // 2], px_acc[-1]):
            self.assertLess(sample_px[0], 35)
            self.assertGreater(sample_px[1], 100)
            self.assertLess(sample_px[2], 35)

        # 2. 智能截取 / lossless=True 在非关键帧起点 (3s -> 7s) 自动切换精准重编码，绝不回退到 0s 输出整段 10s 视频
        out_smart = self.root / "trim_smart.mp4"
        svc.trim_video(src_mp4, out_smart, start_time="3", end_time="7", lossless=True)
        info_smart = svc.probe_media_info(out_smart)
        self.assertAlmostEqual(info_smart["duration"], 4.0, delta=0.12)
        px_smart = _decode_rgb_frames(out_smart)
        self.assertGreater(px_smart[0][1], 100)
        self.assertLess(px_smart[0][0], 35)

        # 2b. 智能截取在关键帧起点 (0s -> 3s) 直接走极速无损流拷贝且时长准确为 3.0s
        out_head = self.root / "trim_head_lossless.mp4"
        svc.trim_video(src_mp4, out_head, start_time="0", end_time="3", cut_mode="smart")
        self.assertAlmostEqual(svc.probe_media_info(out_head)["duration"], 3.0, delta=0.15)

        # 3. 剔除中间片段 (删掉 3s~7s 绿色段，保留 0~3s 红 + 7~10s 蓝 = 6.0s)
        out_cutout = self.root / "cutout.mp4"
        svc.cut_out_video_segment(src_mp4, out_cutout, start_time="3", end_time="7")
        info_cut = svc.probe_media_info(out_cutout)
        self.assertAlmostEqual(info_cut["duration"], 6.0, delta=0.15)
        px_cut = _decode_rgb_frames(out_cutout)
        self.assertGreater(px_cut[10][0], 180)   # 前半段为红
        self.assertGreater(px_cut[-10][2], 180)  # 后半段为蓝

        # 4. 多段区间截取（分别导出 + 合并集锦导出）
        seg_dir = self.root / "multi_segs"
        seg_files = svc.extract_video_segments(
            src_mp4, seg_dir, ranges_text="00:00 - 00:03\n00:07 - 00:10", merge_segments=False
        )
        self.assertEqual(len(seg_files), 2)
        self.assertAlmostEqual(svc.probe_media_info(seg_files[0])["duration"], 3.0, delta=0.15)
        self.assertAlmostEqual(svc.probe_media_info(seg_files[1])["duration"], 3.0, delta=0.15)

        merged_hi = self.root / "highlights.mp4"
        hi_files = svc.extract_video_segments(
            src_mp4, merged_hi, ranges_text="00:00 - 00:02；00:07 - 00:09", merge_segments=True
        )
        self.assertEqual(hi_files, [merged_hi])
        self.assertAlmostEqual(svc.probe_media_info(merged_hi)["duration"], 4.0, delta=0.15)

        # 5. 异构多视频合并（横屏有声 + 竖屏无声，即使勾选 lossless=True 也自动安全重编码对齐）
        vert_silent = self.root / "vert_silent.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "lavfi", "-i", "color=c=yellow:s=240x320:r=24:d=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vert_silent),
            ],
            check=True,
            capture_output=True,
        )
        out_merged = self.root / "hetero_merged.mp4"
        svc.merge_videos([out_head, vert_silent], out_merged, lossless=True)
        info_m = svc.probe_media_info(out_merged)
        self.assertAlmostEqual(info_m["duration"], 5.0, delta=0.25)
        self.assertEqual(info_m["video_streams"][0]["width"], 320)
        self.assertEqual(info_m["video_streams"][0]["height"], 240)
        self.assertEqual(len(info_m["audio_streams"]), 1)

        # 6. 音频裁剪 3s -> 7s 校验实际输出时长必须为 4.0s（修复旧版输出 7.0s 的 bug）
        out_aud = self.root / "trim_audio.m4a"
        svc.trim_audio(src_mp4, out_aud, start_time="3", end_time="7", fade_in=0.3, fade_out=0.3)
        self.assertAlmostEqual(svc.probe_media_info(out_aud)["duration"], 4.0, delta=0.15)

        # 7. UI 视图端到端点击验证 + 非法时间区间拦截
        with self.assertRaises(ValueError):
            svc.trim_video(src_mp4, self.root / "bad.mp4", start_time="8", end_time="4")
        with self.assertRaises(ValueError):
            svc.trim_video(src_mp4, self.root / "bad2.mp4", start_time="12", end_time="15")

        vtm = VideoTrimMergeView(self.page, self.config, real_ff)
        vtm.output_dir_input.value = str(self.root / "ui_out")
        vtm.add_files([src_mp4])
        vtm.start_time_input.value = "3"
        vtm.end_time_input.value = "7"
        asyncio.run(vtm._on_process_click())
        self.assertEqual(len(vtm._last_outputs), 1)
        self.assertAlmostEqual(svc.probe_media_info(vtm._last_outputs[0])["duration"], 4.0, delta=0.12)

