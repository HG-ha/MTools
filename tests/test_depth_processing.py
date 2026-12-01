"""Depth inference resource limits and transactional media exports."""

from contextlib import nullcontext
from fractions import Fraction
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from services.depth_service import DepthEstimator, infer_hw
from services.ffmpeg_service import FFmpegService


def estimator():
    service = DepthEstimator.__new__(DepthEstimator)
    service.config_service = None
    service.use_gpu = False
    service._memory_guard = Mock()
    service._lock = threading.RLock()
    service.input = SimpleNamespace(name='image', type='tensor(float)', shape=[1, 3, 14, 14])
    service.device_info = 'CPUExecutionProvider'
    service.sess = SimpleNamespace(run=lambda _, feeds: [feeds['image'][:, 0]])
    return service


class DepthTests(unittest.TestCase):
    def test_panorama_inference_is_bounded_and_static_models_keep_their_shape(self):
        for h, w in ((100, 50000), (50000, 100), (1080, 1920)):
            shape = infer_hw(h, w)
            self.assertLessEqual(max(shape), 1036)
            self.assertEqual(shape[0] % 14, 0)
            self.assertEqual(shape[1] % 14, 0)
        self.assertEqual(infer_hw(100, 50000, static_hw=(518, 518)), (518, 518))

    def test_low_memory_stops_before_preprocessing_and_gpu_failure_retries_once(self):
        service = estimator()
        service._memory_guard.check.side_effect = MemoryError('low memory')
        with patch('services.depth_service.preprocess_bgr') as prepare:
            with self.assertRaises(MemoryError):
                service.estimate(np.zeros((10, 20, 3), np.uint8))
            prepare.assert_not_called()
        service._memory_guard.check.side_effect = None
        service.device_info = 'DmlExecutionProvider'
        service.sess = SimpleNamespace(get_provider_options=lambda: {},
                                       run=Mock(side_effect=RuntimeError('out of memory')))
        def load(*, force_cpu):
            self.assertTrue(force_cpu)
            service.device_info = 'CPUExecutionProvider'
            service.sess = SimpleNamespace(run=lambda _, feeds: [feeds['image'][:, 0]])
        service._load_session = Mock(side_effect=load)
        self.assertEqual(service.estimate(np.zeros((10, 20, 3), np.uint8)).shape, (10, 20))
        service._load_session.assert_called_once_with(force_cpu=True)

    def test_animation_keeps_timing_and_cancel_does_not_replace_existing_output(self):
        service = estimator()
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp)/'in.gif', Path(tmp)/'out.gif'
            rng = np.random.default_rng(3)
            frames = [Image.fromarray(rng.integers(0, 255, (24, 32, 3), np.uint8)) for _ in range(3)]
            frames[0].save(src, save_all=True, append_images=frames[1:], duration=[80, 120, 200], loop=2)
            for frame in frames:
                frame.close()
            service.estimate_animation(src, out)
            with Image.open(out) as result:
                self.assertEqual(result.n_frames, 3)
                self.assertEqual(result.info['loop'], 2)
                durations = []
                for i in range(result.n_frames):
                    result.seek(i)
                    durations.append(result.info['duration'])
                self.assertEqual(durations, [80, 120, 200])
            original = out.read_bytes()
            stop = False
            def progress(*args):
                nonlocal stop
                stop = True
            with self.assertRaises(InterruptedError):
                service.estimate_animation(src, out, progress=progress, cancelled=lambda: stop)
            self.assertEqual(out.read_bytes(), original)
            self.assertEqual(set(Path(tmp).iterdir()), {src, out})

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
    def test_depth_video_preserves_timestamps_audio_and_cancellation_in_both_paths(self):
        import av
        ff = FFmpegService()
        ff.get_ffmpeg_path = lambda: shutil.which('ffmpeg')
        ff.get_ffprobe_path = lambda: shutil.which('ffprobe')
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp)/'in.mp4', Path(tmp)/'out.mp4'
            subprocess.run([ff.get_ffmpeg_path(), '-loglevel', 'error', '-f', 'lavfi', '-i',
                            'testsrc2=s=64x48:r=8:d=1', '-f', 'lavfi', '-i', 'sine=d=1',
                            '-vf', "setpts='if(lt(N,4),N,N+2)/(8*TB)'", '-fps_mode', 'vfr',
                            '-c:v', 'libx264', '-c:a', 'aac', str(src)], check=True)
            with av.open(str(src)) as container:
                stream = container.streams.video[0]
                expected_duration = stream.duration * stream.time_base
                expected = [frame.pts * frame.time_base for frame in container.decode(video=0)]
            for pipe in (False, True):
                with self.subTest(pipe=pipe), patch('services.ffmpeg_service.FFmpegService', return_value=ff):
                    fallback = patch('services.video_frames.try_native_export', return_value=None) if pipe else nullcontext()
                    with fallback:
                        service = estimator()
                        service.estimate_video(src, out)
                    with av.open(str(out)) as container:
                        self.assertTrue(container.streams.audio)
                        stream = container.streams.video[0]
                        self.assertEqual(stream.duration * stream.time_base, expected_duration)
                        actual = [frame.pts * frame.time_base for frame in container.decode(video=0)]
                    self.assertEqual(actual, expected)
                    original = out.read_bytes()
                    stop = False
                    def progress(*args):
                        nonlocal stop
                        stop = True
                    with self.assertRaises(InterruptedError):
                        service.estimate_video(src, out, progress=progress, cancelled=lambda: stop)
                    self.assertEqual(out.read_bytes(), original)
                    self.assertEqual(set(Path(tmp).iterdir()), {src, out})
