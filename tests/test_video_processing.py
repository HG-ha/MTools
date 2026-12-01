"""Regressions for temporal masks, exact-frame reuse and streaming exports."""

from fractions import Fraction
from importlib.util import find_spec
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from services.ffmpeg_service import FFmpegService
from services.image_service import ImageEnhancer
from services.subtitle_remove_service import SubtitleRemoveService
from services.video_frames import process_video_frames
from views.media.subtitle_remove_view import SubtitleRemoveView


class VideoFrameTests(unittest.TestCase):
    def test_fast_inpainting_keeps_every_frame_and_reduces_temporal_passes(self):
        svc = SubtitleRemoveService()
        calls = []
        svc.encoder_session = SimpleNamespace(run=lambda _, inputs: [inputs["frames"]])
        def temporal_pass(_, inputs):
            calls.append(1)
            return [inputs["features"][0]]
        svc.infer_session = SimpleNamespace(run=temporal_pass)
        svc.decoder_session = SimpleNamespace(run=lambda _, inputs: [inputs["pred_features"]])
        frames = [np.full((4, 4, 3), i * 10, np.uint8) for i in range(10)]
        precise = svc.inpaint(frames)
        self.assertEqual(len(calls), 2)
        calls.clear()
        fast = svc.inpaint(frames, fast=True)
        self.assertEqual(len(calls), 1)
        # With independent test predictions, both schedules must reconstruct all frames in order.
        np.testing.assert_array_equal(np.stack(fast), np.stack(precise))

    def test_only_changed_tiles_run_and_cache_is_per_clip(self):
        enhancer = ImageEnhancer.__new__(ImageEnhancer)
        enhancer.sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(shape=[1, 3, 16, 16])])
        enhancer.using_gpu = False
        enhancer.tile_size, enhancer.tile_overlap = 16, 4
        enhancer.current_scale = enhancer.model_scale = 2
        calls = []

        def upscale(tile):
            calls.append(tile.shape)
            return cv2.resize(tile, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)

        enhancer._process_tile = upscale
        first = np.zeros((16, 24, 3), np.uint8)
        changed = first.copy()
        changed[:, -1, 1] = 255
        results = list(enhancer.enhance_video_frames([first, first.copy(), changed]))
        self.assertEqual(len(calls), 3)  # Two spatial tiles, then only the right tile changes.
        np.testing.assert_array_equal(results[0], results[1])
        self.assertTrue(np.all(results[2][:, -1, 1] >= 254))
        self.assertFalse(results[2][:, :-2].any())
        list(enhancer.enhance_video_frames([changed]))
        self.assertEqual(len(calls), 5)

    def test_video_row_blending_matches_full_frame_blending(self):
        enhancer = ImageEnhancer.__new__(ImageEnhancer)
        enhancer.tile_size, enhancer.tile_overlap = 16, 4
        enhancer.using_gpu = False
        enhancer.sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(shape=[1, 3, 16, 16])])
        rng = np.random.default_rng(42)
        for scale in (1, 2, 4):
            enhancer.current_scale = enhancer.model_scale = scale
            enhancer._process_tile = lambda tile: np.repeat(np.repeat(tile, scale, axis=0), scale, axis=1)
            for h, w in ((5, 9), (16, 24), (45, 51), (60, 40)):
                frame = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
                positioned = [(enhancer._process_tile(tile), t, b, l, r)
                              for tile, t, b, l, r in enhancer._split_into_tiles(frame)]
                expected = enhancer._merge_tiles(positioned, h * scale, w * scale)
                actual, = enhancer.enhance_video_frames([frame])
                np.testing.assert_array_equal(actual, expected)

    def test_equal_area_masks_move_at_the_exact_frame_even_with_mutable_buffer(self):
        svc = SubtitleRemoveService()
        svc.is_model_loaded = lambda: True
        batches = []

        def inpaint(patches, *, fast):
            batches.append((len(patches), fast))
            return [np.full_like(p, (250, 80, 20)) for p in patches]

        svc.inpaint = inpaint
        blank = np.zeros((12, 16, 3), np.uint8)
        mask = np.zeros(blank.shape[:2], np.uint8)
        def mask_at(h, w, timestamp):
            mask.fill(0)
            if timestamp in (0, 1):
                mask[1:3, :4] = 255
            if timestamp == 2:
                mask[6:8, 8:12] = 255
            return mask

        result = list(svc.inpaint_video_frames([blank] * 4, 1, mask_at, fast=True))
        self.assertEqual(batches, [(2, True), (1, True)])
        for i, actual in enumerate(result):
            expected = blank.copy()
            expected[mask_at(12, 16, i) > 0] = (20, 80, 250)
            np.testing.assert_array_equal(actual, expected)
        self.assertFalse(blank.any())

    def test_flat_color_survives_tile_blending_exactly(self):
        enhancer = ImageEnhancer.__new__(ImageEnhancer)
        enhancer.model_scale, enhancer.tile_overlap, enhancer.tile_size = 1, 8, 32
        flat = np.full((45, 51, 3), (73, 203, 255), dtype=np.uint8)
        output = enhancer._merge_tiles(enhancer._split_into_tiles(flat), *flat.shape[:2])
        np.testing.assert_array_equal(output, flat)

    def test_overlapping_repair_strips_read_the_original_frame(self):
        service = SubtitleRemoveService()
        service.is_model_loaded = lambda: True
        seen = []
        def predict(patches, fast=False):
            seen.append(int(np.max(patches)))
            return [np.full_like(patch, 220) for patch in patches]

        service.inpaint = predict
        frame = np.zeros((15, 32, 3), np.uint8)
        mask = np.zeros(frame.shape[:2], np.uint8)
        mask[2:10] = 255
        result, = service.inpaint_video_frames([frame], 10, lambda h, w, t: mask)
        self.assertEqual(seen, [0, 0])
        self.assertFalse(frame.any())
        np.testing.assert_array_equal(result[2:10], 220)

    def test_blur_roi_matches_full_frame_at_mask_edges(self):
        frame = np.random.default_rng(17).integers(0, 256, (150, 220, 3), dtype=np.uint8)
        mask = np.zeros(frame.shape[:2], np.uint8)
        mask[12:35, 0:80] = 255
        mask[40:60, 140:145] = 255
        expected = frame.copy()
        cv2.copyTo(cv2.GaussianBlur(frame, (21, 21), 0), mask, expected)
        view = SimpleNamespace(mask_type="blur")
        result, = SubtitleRemoveView._masked_frames(view, [frame], 24, lambda *args: mask)
        np.testing.assert_array_equal(result, expected)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class VideoExportTests(unittest.TestCase):
    def setUp(self):
        self.ff = FFmpegService()
        self.ff.get_ffmpeg_path = lambda: shutil.which("ffmpeg")
        self.ff.get_ffprobe_path = lambda: shutil.which("ffprobe")

    def test_muxes_audio_limits_frames_and_preserves_destination_on_failure(self):
        ff = self.ff
        with tempfile.TemporaryDirectory() as tmp:
            source, output = [Path(tmp) / name for name in ("in.mp4", "out.mp4")]
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=64x48:rate=10:duration=1", "-f", "lavfi", "-i",
                            "sine=duration=1", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            count = process_video_frames(ff, source, output, lambda frames, fps: frames, use_gpu=False,
                                         max_frames=5)
            self.assertEqual(count, 5)
            info = ff.safe_probe(str(output))
            video, audio = info["streams"]
            self.assertEqual((video["width"], video["height"], video["nb_frames"]), (64, 48, "5"))
            self.assertEqual(audio["codec_name"], "aac")
            self.assertLess(float(info["format"]["duration"]), 0.6)

            def interrupt(frames, fps):
                yield next(frames)
                raise InterruptedError("cancelled")

            saved = output.read_bytes()
            with self.assertRaises(InterruptedError):
                process_video_frames(ff, source, output, interrupt, use_gpu=False)
            self.assertEqual(output.read_bytes(), saved)
            self.assertEqual(set(Path(tmp).iterdir()), {source, output})

    @unittest.skipUnless(find_spec("av"), "PyAV wheel required")
    def test_native_keeps_variable_timestamps_rotation_and_compressed_audio(self):
        import av

        ff = self.ff
        with tempfile.TemporaryDirectory() as tmp:
            source, rotated, output = [Path(tmp) / name for name in ("source.mp4", "rotated.mp4", "out.mp4")]
            cmd = [ff.get_ffmpeg_path(), "-loglevel", "error"]
            subprocess.run(cmd + ["-f", "lavfi", "-i", "testsrc2=size=96x64:rate=12:duration=1",
                                  "-f", "lavfi", "-i", "sine=duration=1",
                                  "-vf", "select='lt(n,4)+gt(n,6)'", "-fps_mode", "vfr",
                                  "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            subprocess.run(cmd + ["-display_rotation", "90", "-i", str(source), "-c", "copy",
                                  str(rotated)], check=True)
            reference = subprocess.check_output(cmd + ["-i", str(rotated), "-frames:v", "1",
                                                       "-f", "rawvideo", "-pix_fmt", "bgr24", "-"])
            expected = np.frombuffer(reference, np.uint8).reshape(96, 64, 3)

            mask_times = []
            def mask_at(height, width, timestamp):
                mask_times.append(timestamp)
                return np.zeros((height, width), np.uint8)

            def transform(frames, fps):
                masked = SubtitleRemoveView._masked_frames(SimpleNamespace(), frames, fps, mask_at)
                first = next(masked)
                self.assertLess(np.abs(first.astype(float) - expected).mean(), 2)
                yield first
                yield from masked

            with patch("services.video_frames._ffmpeg_pipe", side_effect=AssertionError("native required")):
                count = process_video_frames(ff, rotated, output, transform, use_gpu=False)
            self.assertEqual(count, 9)
            def frame_times(path):
                with av.open(str(path)) as container:
                    return [f.pts * f.time_base for f in container.decode(video=0)]
            def audio_packets(path):
                with av.open(str(path)) as container:
                    return [(p.pts * p.time_base, bytes(p)) for p in container.demux(audio=0) if p.size]
            times = frame_times(rotated)
            self.assertEqual(times, frame_times(output))
            self.assertEqual(mask_times, [float(timestamp - times[0]) for timestamp in times])
            self.assertEqual(audio_packets(rotated), audio_packets(output))
            self.assertEqual(ff.safe_probe(str(output))["streams"][0]["height"], 96)

    @unittest.skipUnless(find_spec("av"), "PyAV wheel required")
    def test_pixel_aspect_and_vfr_clip_boundary_for_both_exporters(self):
        import av

        ff = self.ff
        with tempfile.TemporaryDirectory() as tmp:
            source, output = [Path(tmp) / name for name in ("input.mp4", "result.mp4")]
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=96x64:rate=12:duration=1", "-f", "lavfi", "-i",
                            "sine=duration=1", "-vf", "select='lt(n,4)+gt(n,6)',setsar=4/3",
                            "-fps_mode", "vfr", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            times = [Fraction(n, 12) for n in (0, 1, 2, 3, 7, 8, 9, 10, 11)]
            for native in (True, False):
                for limit in (0, 4):
                    backend = (patch("services.video_frames._pipe_export", side_effect=AssertionError("native required"))
                               if native else patch("services.video_frames.try_native_export", return_value=None))
                    with self.subTest(native=native, limit=limit), backend:
                        mask_times = []
                        def transform(frames, fps):
                            for frame in frames:
                                mask_times.append(frames.timestamp)
                                yield frame
                        process_video_frames(ff, source, output, transform, use_gpu=False, max_frames=limit)
                        with av.open(str(output)) as container:
                            video = container.streams.video[0]
                            expected = times[:limit] if limit else times
                            self.assertEqual([f.pts * f.time_base for f in container.decode(video)], expected)
                            self.assertEqual(mask_times, list(map(float, expected)))
                            self.assertEqual(video.sample_aspect_ratio, Fraction(4, 3))
                            end = times[limit] if limit else 1
                            self.assertAlmostEqual(float(video.duration * video.time_base), float(end), delta=.002)
                            audio = container.streams.audio[0]
                            self.assertAlmostEqual(float(audio.duration * audio.time_base), float(end), delta=.025)

            saved = output.read_bytes()
            stop = False
            def cancel_on_last_frame(count, total):
                nonlocal stop
                stop = count == total
            with self.assertRaises(InterruptedError):
                process_video_frames(ff, source, output, lambda frames, fps: frames, use_gpu=False,
                                     progress=cancel_on_last_frame, cancelled=lambda: stop)
            self.assertEqual(output.read_bytes(), saved)
            self.assertEqual(set(Path(tmp).iterdir()), {source, output})

    @unittest.skipUnless(find_spec("av"), "PyAV wheel required")
    def test_native_transcodes_audio_and_clips_while_changing_containers(self):
        import av

        ff = self.ff
        with tempfile.TemporaryDirectory() as tmp:
            source, output = [Path(tmp) / name for name in ("in.mkv", "out.webm")]
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=64x48:rate=10:duration=1", "-f", "lavfi", "-i",
                            "sine=duration=1", "-c:v", "libx264", "-c:a", "pcm_s16le", str(source)], check=True)
            with patch("services.video_frames._ffmpeg_pipe", side_effect=AssertionError("native required")):
                process_video_frames(ff, source, output, lambda frames, fps: frames, max_frames=5, use_gpu=False)
            with av.open(str(output)) as container:
                self.assertEqual(container.streams.audio[0].codec_context.name, "opus")
                self.assertEqual(len(list(container.decode(video=0))), 5)
            with av.open(str(output)) as container:
                samples = list(container.decode(audio=0))
                self.assertGreater(sum(f.samples for f in samples) / 48000, .47)
                self.assertLess(sum(f.samples for f in samples) / 48000, .55)

    @unittest.skipUnless(find_spec("av"), "PyAV wheel required")
    def test_unavailable_native_encoder_falls_back_before_transform(self):
        import av

        ff = self.ff
        with tempfile.TemporaryDirectory() as tmp:
            source, output = [Path(tmp) / name for name in ("silent.mp4", "out.mp4")]
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=s=66x50:r=5:d=1", "-c:v", "libx264", str(source)], check=True)
            with patch("services.video_frames._ffmpeg_pipe", side_effect=AssertionError("native required")):
                self.assertEqual(process_video_frames(ff, source, output, lambda frames, fps: frames, use_gpu=False), 5)
            calls = []
            def transform(frames, fps):
                calls.append(1)
                yield from frames
            real_open = av.open
            def open_container(path, mode="r", **kwargs):
                if mode == "w":
                    raise ValueError("encoder unavailable")
                return real_open(path, mode, **kwargs)
            with patch.object(av, "open", open_container):
                self.assertEqual(process_video_frames(ff, source, output, transform, use_gpu=False), 5)
            self.assertEqual(calls, [1])
            self.assertEqual(len(ff.safe_probe(str(output))["streams"]), 1)
