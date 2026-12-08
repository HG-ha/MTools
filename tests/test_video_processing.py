"""Regressions for temporal masks, exact-frame reuse and streaming exports."""

from fractions import Fraction
from math import ceil
from contextlib import nullcontext
from importlib.util import find_spec
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

import cv2
import numpy as np

from services.ffmpeg_service import FFmpegService
from services.image_service import ImageEnhancer
from services.frame_interpolation_service import FrameInterpolationService
from services.video_native import TimedFrame
from utils.inference_memory import InferenceMemoryGuard, cuda_memory_limit
from services.subtitle_remove_service import SubtitleRemoveService
from services.video_frames import process_video_frames
from views.media.subtitle_remove_view import SubtitleRemoveView


class VideoFrameTests(unittest.TestCase):
    def test_interpolation_reuses_prepared_frames_and_preserves_fractional_timing(self):
        service = FrameInterpolationService()
        prepared, steps = [], []
        service._prepare_frame = lambda frame: prepared.append(frame.copy()) or frame
        def predict(a, b, t, h, w):
            steps.append(t)
            return np.rint(a * (1-t) + b * t).astype(np.uint8)
        service._interpolate_prepared = predict

        class Frames:
            def __iter__(self):
                for value, time in ((0, Fraction(0)), (100, Fraction(1, 2)), (200, Fraction(3, 4))):
                    self.timestamp_fraction = time
                    self.duration_fraction = Fraction(1, 4)
                    yield np.full((4, 6, 3), value, np.uint8)

        output = list(service.interpolate_video_frames(Frames(), Fraction(10)))
        self.assertEqual(len(output), 10)
        self.assertEqual(len(prepared), 3)
        self.assertEqual([f.timestamp for f in output], [Fraction(i, 10) for i in range(10)])
        self.assertEqual(output[-1].timestamp + output[-1].duration, Fraction(1))
        self.assertTrue(all(isinstance(f, TimedFrame) for f in output))
        self.assertEqual(int(output[2].pixels[0, 0, 0]), 40)

    def test_repeated_interpolation_frames_skip_inference_and_cancel_promptly(self):
        service = FrameInterpolationService()
        service._prepare_frame = lambda _: self.fail("identical frames must skip inference")
        class Frames:
            def __iter__(self):
                for i in range(3):
                    self.timestamp_fraction = Fraction(i, 4)
                    self.duration_fraction = Fraction(1, 4)
                    yield np.full((4, 6, 3), 30, np.uint8)
        output = list(service.interpolate_video_frames(Frames(), Fraction(10)))
        self.assertEqual(len(output), 8)
        self.assertEqual(output[-1].duration, Fraction(1, 20))
        self.assertEqual(output[-1].timestamp + output[-1].duration, Fraction(3, 4))
        with self.assertRaises(InterruptedError):
            list(service.interpolate_video_frames(Frames(), Fraction(10), cancelled=lambda: True))

    def test_resource_pressure_stops_before_inference_allocations(self):
        guard = InferenceMemoryGuard()
        low = SimpleNamespace(total=8*1024**3, available=128*1024**2)
        with patch("utils.inference_memory.psutil.virtual_memory", return_value=low):
            with self.assertRaises(MemoryError):
                guard.check(1024)
            service = FrameInterpolationService()
            service.preprocess_frame = Mock()
            with self.assertRaises(MemoryError):
                service._prepare_frame(np.zeros((32, 32, 3), np.uint8))
            service.preprocess_frame.assert_not_called()
        result = SimpleNamespace(returncode=0, stdout="1000\n")
        with patch("utils.inference_memory.subprocess.run", return_value=result):
            self.assertEqual(cuda_memory_limit(8192, 0), 800)
            self.assertEqual(cuda_memory_limit(512, 0), 512)

    def test_gpu_allocation_failure_releases_session_and_retries_cpu(self):
        service = FrameInterpolationService()
        service._model_path = Path("fixture.onnx")
        inputs = [SimpleNamespace(name="input", shape=[1,8,32,32])]
        service.sess = SimpleNamespace(
            get_providers=lambda: ["DmlExecutionProvider"], get_inputs=lambda: inputs,
            get_provider_options=lambda: {},
            run=Mock(side_effect=RuntimeError("out of memory")),
        )
        def load(path, *, force_cpu):
            self.assertTrue(force_cpu)
            service.sess = SimpleNamespace(
                get_providers=lambda: ["CPUExecutionProvider"],
                run=lambda _, feeds: [feeds["input"][:, :3].copy()],
            )
        service.load_model = Mock(side_effect=load)
        output = service._interpolate_prepared(np.zeros((1,3,32,32),np.float32),
                                               np.ones((1,3,32,32),np.float32),.5,32,32)
        self.assertEqual(output.shape,(32,32,3))
        service.load_model.assert_called_once_with(Path("fixture.onnx"), force_cpu=True)

    def test_cpu_retry_allocation_failure_stops_with_resource_error(self):
        service = FrameInterpolationService()
        service._model_path = Path("fixture.onnx")
        service.sess = SimpleNamespace(
            get_providers=lambda: ["DmlExecutionProvider"],
            get_inputs=lambda: [SimpleNamespace(name="input", shape=[1, 8, 32, 32])],
            get_provider_options=lambda: {},
            run=Mock(side_effect=RuntimeError("out of memory")),
        )
        def load(path, *, force_cpu):
            service.sess = SimpleNamespace(
                get_providers=lambda: ["CPUExecutionProvider"],
                run=Mock(side_effect=RuntimeError("out of memory")),
            )
        service.load_model = load
        with self.assertRaisesRegex(MemoryError, "CPU 重试"):
            service._interpolate_prepared(np.zeros((1, 3, 32, 32), np.float32),
                                          np.zeros((1, 3, 32, 32), np.float32), .5, 32, 32)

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

    def test_anime4k_enhancer_clamps_highlights_reuses_identical_frames_and_cancels(self):
        from services.anime4k_service import Anime4KEnhancer

        enhancer = Anime4KEnhancer(scale=2.0, strength=0.6)
        rng = np.random.default_rng(7)
        f0 = rng.integers(20, 220, (32, 48, 3), dtype=np.uint8)
        f1 = f0.copy()
        out0, out1 = list(enhancer.enhance_video_frames([f0, f1]))
        self.assertEqual(out0.shape, (64, 96, 3))
        self.assertIs(out0, out1)
        # Step edge must never overshoot [min, max] of input (zero halo ringing)
        step_img = np.zeros((32, 32, 3), dtype=np.uint8)
        step_img[:, :16] = 40
        step_img[:, 16:] = 200
        up_step, = list(enhancer.enhance_video_frames([step_img]))
        self.assertGreaterEqual(int(up_step.min()), 40)
        self.assertLessEqual(int(up_step.max()), 200)
        with self.assertRaises(InterruptedError):
            list(enhancer.enhance_video_frames([f0], cancelled=lambda: True))

    def test_scene_cut_detection_skips_optical_flow_on_hard_cuts(self):
        service = FrameInterpolationService()
        calls = []
        service._prepare_frame = lambda frame: frame
        service._interpolate_prepared = lambda a, b, t, h, w: calls.append(t) or a

        class CutFrames:
            def __iter__(self):
                # Frame 0 -> Frame 1: smooth motion (diff=4); Frame 1 -> Frame 2: hard cut (diff=180)
                seq = [
                    np.full((80, 80, 3), 20, np.uint8),
                    np.full((80, 80, 3), 24, np.uint8),
                    np.full((80, 80, 3), 204, np.uint8),
                ]
                for idx, arr in enumerate(seq):
                    self.timestamp_fraction = Fraction(idx, 4)
                    self.duration_fraction = Fraction(1, 4)
                    yield arr

        out = list(service.interpolate_video_frames(CutFrames(), Fraction(8), scene_detect=True))
        self.assertEqual(len(out), 6)
        # Only the smooth transition (0 -> 1) invokes _interpolate_prepared; the hard cut (1 -> 2) skips RIFE!
        self.assertEqual(len(calls), 1)
        self.assertEqual(int(out[3].pixels[0, 0, 0]), 204)

    def test_enhance_image_preserves_rgba_alpha_and_supports_cancellation(self):
        from PIL import Image
        from services.anime4k_service import Anime4KEnhancer

        enhancer = ImageEnhancer.__new__(ImageEnhancer)
        enhancer.sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(shape=[1, 3, "h", "w"])])
        enhancer.using_gpu = False
        enhancer._coreml_enabled = False
        enhancer.tile_size, enhancer.tile_overlap = 32, 4
        enhancer.model_scale = 2
        enhancer.current_scale = 2.0
        enhancer._process_tile = lambda tile: np.repeat(np.repeat(tile, 2, axis=0), 2, axis=1)

        rgba = np.zeros((35, 50, 4), dtype=np.uint8)
        rgba[:, :, :3] = (120, 60, 210)
        rgba[5:30, 10:40, 3] = 255
        pil_in = Image.fromarray(rgba, mode="RGBA")

        out_img = enhancer.enhance_image(pil_in)
        self.assertEqual(out_img.mode, "RGBA")
        self.assertEqual(out_img.size, (100, 70))
        out_arr = np.array(out_img)
        self.assertEqual(int(out_arr[0, 0, 3]), 0)
        self.assertEqual(int(out_arr[35, 50, 3]), 255)

        a4k_out = Anime4KEnhancer(scale=2.0).enhance_image(pil_in)
        self.assertEqual(a4k_out.mode, "RGBA")
        self.assertEqual(a4k_out.size, (100, 70))

        with self.assertRaises(InterruptedError):
            enhancer.enhance_image(Image.new("RGB", (80, 80)), cancelled=lambda: True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class VideoExportTests(unittest.TestCase):
    def setUp(self):
        self.ff = FFmpegService()
        self.ff.get_ffmpeg_path = lambda: shutil.which("ffmpeg")
        self.ff.get_ffprobe_path = lambda: shutil.which("ffprobe")

    def test_interpolation_exports_all_frames_with_audio_in_native_and_pipe_paths(self):
        service = FrameInterpolationService()
        service._prepare_frame = lambda frame: frame
        service._interpolate_prepared = lambda a, b, t, h, w: np.rint(a*(1-t)+b*t).astype(np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input.mp4"
            subprocess.run([self.ff.get_ffmpeg_path(), "-loglevel", "error",
                            "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4:duration=1",
                            "-f", "lavfi", "-i", "sine=duration=1",
                            "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            for pipe in (False, True):
                for multiplier in (2, 2.5):
                    with self.subTest(pipe=pipe, multiplier=multiplier):
                        output = Path(tmp) / f"out-{pipe}-{multiplier}.mp4"
                        def transform(frames, fps):
                            return service.interpolate_video_frames(frames, fps)
                        if pipe:
                            with patch("services.video_frames.try_native_export", return_value=None):
                                count = process_video_frames(self.ff, source, output, transform,
                                                             fps_multiplier=multiplier, use_gpu=False)
                        else:
                            count = process_video_frames(self.ff, source, output, transform,
                                                         fps_multiplier=multiplier, use_gpu=False)
                        info = self.ff.safe_probe(str(output))
                        video = info["streams"][0]
                        self.assertEqual(count, int(4 * multiplier))
                        self.assertEqual(int(video["nb_frames"]), count)
                        self.assertEqual(Fraction(video["avg_frame_rate"]), 4 * multiplier)
                        self.assertAlmostEqual(float(video["duration"]), 1, places=4)
                        self.assertEqual(info["streams"][1]["codec_name"], "aac")

    def test_interpolation_preserves_vfr_rotation_and_atomic_cancellation(self):
        service = FrameInterpolationService()
        service._prepare_frame = lambda frame: frame
        service._interpolate_prepared = lambda a, b, t, h, w: np.rint(a*(1-t)+b*t).astype(np.uint8)
        transform = lambda frames, fps: service.interpolate_video_frames(frames, fps)
        with tempfile.TemporaryDirectory() as tmp:
            source, rotated = (Path(tmp)/name for name in ("source.mp4", "rotated.mp4"))
            subprocess.run([self.ff.get_ffmpeg_path(), "-loglevel", "error",
                            "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=8:duration=1",
                            "-f", "lavfi", "-i", "sine=duration=1",
                            "-vf", "select='not(eq(n,2)+eq(n,4))'", "-fps_mode", "vfr",
                            "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            subprocess.run([self.ff.get_ffmpeg_path(), "-loglevel", "error",
                            "-display_rotation", "90", "-i", str(source), "-c", "copy", str(rotated)], check=True)
            for pipe in (False, True):
                with self.subTest(pipe=pipe):
                    output = Path(tmp)/f"result-{pipe}.mp4"
                    native = "services.video_frames.try_native_export"
                    with patch(native, return_value=None) if pipe else nullcontext():
                        count = process_video_frames(self.ff, rotated, output, transform,
                                                     fps_multiplier=2.5, use_gpu=False, max_frames=3)
                    video = self.ff.safe_probe(str(output))["streams"][0]
                    self.assertEqual((video["width"], video["height"]), (48, 64))
                    source_rate = Fraction(self.ff.safe_probe(str(rotated))["streams"][0]["avg_frame_rate"])
                    self.assertEqual(count, ceil(Fraction(5, 8) * source_rate * Fraction(5, 2)))
                    self.assertAlmostEqual(float(video["duration"]), .625, places=4)
                    previous = output.read_bytes()
                    done = []
                    with self.assertRaises(InterruptedError):
                        process_video_frames(self.ff, rotated, output, transform, fps_multiplier=2.5,
                                             use_gpu=False, cancelled=lambda: bool(done),
                                             progress=lambda *args: done.append(True))
                    self.assertEqual(output.read_bytes(), previous)
            self.assertEqual({p.name for p in Path(tmp).iterdir()},
                             {"source.mp4", "rotated.mp4", "result-False.mp4", "result-True.mp4"})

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

    def test_target_fps_upsample_downsample_and_passthrough(self):
        """验证指定目标帧率模式：24->60fps 非整数插帧、60->24fps 降帧、24->24fps 零推理直通以及 NTSC 精确解析。"""
        from services.video_frames import parse_target_fps_fraction

        self.assertEqual(parse_target_fps_fraction(60), Fraction(60, 1))
        self.assertEqual(parse_target_fps_fraction(23.976), Fraction(24000, 1001))
        self.assertEqual(parse_target_fps_fraction(29.97), Fraction(30000, 1001))
        self.assertEqual(parse_target_fps_fraction(59.94), Fraction(60000, 1001))
        with self.assertRaises(ValueError):
            parse_target_fps_fraction(0)
        with self.assertRaises(ValueError):
            parse_target_fps_fraction(300)

        ff = self.ff
        service = FrameInterpolationService()
        service.sess = object()
        service._prepare_frame = lambda frame, multiple=32: frame.copy()
        interp_calls: list[float] = []

        def fake_interp(a, b, t, h, w):
            interp_calls.append(t)
            return np.rint(a * (1 - t) + b * t).astype(np.uint8)

        service._interpolate_prepared = fake_interp

        with tempfile.TemporaryDirectory() as tmp:
            src_24 = Path(tmp) / "in_24.mp4"
            out_60 = Path(tmp) / "out_60.mp4"
            out_same = Path(tmp) / "out_24.mp4"
            src_60 = Path(tmp) / "in_60.mp4"
            out_down = Path(tmp) / "out_down_24.mp4"

            # 1 秒 24fps 视频 -> 指定 60fps（精确 60 帧）
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=64x48:rate=24:duration=1", "-c:v", "libx264", str(src_24)], check=True)
            interp_calls.clear()
            cnt_60 = process_video_frames(
                ff, src_24, out_60,
                lambda frames, fps: service.interpolate_video_frames(frames, fps),
                target_fps=60, use_gpu=False,
            )
            self.assertEqual(cnt_60, 60)
            self.assertGreater(len(interp_calls), 0)
            probed_60 = ff.safe_probe(str(out_60))
            vstream_60 = next(s for s in probed_60["streams"] if s["codec_type"] == "video")
            self.assertEqual(Fraction(vstream_60["avg_frame_rate"]), Fraction(60, 1))

            # 24fps -> 指定 24fps：零 RIFE 推理直通
            interp_calls.clear()
            cnt_same = process_video_frames(
                ff, src_24, out_same,
                lambda frames, fps: service.interpolate_video_frames(frames, fps),
                target_fps=24, use_gpu=False,
            )
            self.assertEqual(cnt_same, 24)
            self.assertEqual(len(interp_calls), 0)

            # 1 秒 60fps 视频 -> 指定 24fps 降帧（精确 24 帧，native 与 pipe 均不报错）
            subprocess.run([ff.get_ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=64x48:rate=60:duration=1", "-c:v", "libx264", str(src_60)], check=True)
            cnt_down = process_video_frames(
                ff, src_60, out_down,
                lambda frames, fps: service.interpolate_video_frames(frames, fps),
                target_fps=24, use_gpu=False,
            )
            self.assertEqual(cnt_down, 24)
            probed_down = ff.safe_probe(str(out_down))
            vstream_down = next(s for s in probed_down["streams"] if s["codec_type"] == "video")
            self.assertEqual(Fraction(vstream_down["avg_frame_rate"]), Fraction(24, 1))
