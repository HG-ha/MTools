"""Cancellation must stop inference before disposing native video resources."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.util import find_spec
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from services.image_service import ImageEnhancer
from services.ffmpeg_service import FFmpegService
from services.video_frames import process_video_frames


def enhancer():
    model = ImageEnhancer.__new__(ImageEnhancer)
    model._video_cancel_lock = threading.Lock()
    model._video_cancel_event = None
    model._active_run_options = None
    model.output_name = 'output'
    model.input_name = 'input'
    return model


class InferenceCancellationTests(unittest.TestCase):
    def test_directml_disables_incompatible_session_options(self):
        import onnxruntime as ort
        session = SimpleNamespace(
            get_inputs=lambda: [SimpleNamespace(name='input', shape=[1, 3, 'h', 'w'])],
            get_outputs=lambda: [SimpleNamespace(name='output')],
            get_providers=lambda: ['DmlExecutionProvider'],
        )
        def create(path, *, sess_options, providers):
            self.assertFalse(sess_options.enable_mem_pattern)
            self.assertEqual(sess_options.execution_mode, ort.ExecutionMode.ORT_SEQUENTIAL)
            return session
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.onnx'
            path.touch()
            for provider in ('DmlExecutionProvider', ('DmlExecutionProvider', {})):
                with self.subTest(provider=provider), patch('utils.onnx_helper.create_provider_options',
                        return_value=[provider, 'CPUExecutionProvider']), patch.object(ort, 'InferenceSession', create):
                    model = ImageEnhancer(path, use_gpu=True, execution_mode='parallel')
                    self.assertTrue(model.using_gpu)
                    model.unload_model()

    def test_cancel_interrupts_active_run_and_next_task_can_run(self):
        model = enhancer()
        entered = threading.Event()
        def run(names, feeds, *, run_options):
            entered.set()
            deadline = time.monotonic() + 3
            while not run_options.terminate:
                if time.monotonic() > deadline:
                    raise AssertionError('cancel never reached RunOptions')
                threading.Event().wait(.001)
            raise RuntimeError('Exiting due to terminate flag')
        model.sess = SimpleNamespace(run=run)
        model.begin_video_task()
        with ThreadPoolExecutor(1) as worker:
            result = worker.submit(model._process_tile, np.zeros((8, 8, 3), np.uint8))
            self.assertTrue(entered.wait(2))
            session = model.sess
            model.request_cancel()
            self.assertIs(model.sess, session)
            with self.assertRaises(InterruptedError):
                result.result(timeout=2)
        self.assertIsNone(model._active_run_options)
        model.finish_video_task()
        model.begin_video_task()
        model.sess.run = lambda names, feeds, **kwargs: [feeds['input']]
        output = model._process_tile(np.full((8, 8, 3), 50, np.uint8))
        self.assertEqual(output.shape, (8, 8, 3))
        model.finish_video_task()

    def test_cancelled_batch_does_not_retry_as_single_tiles(self):
        model = enhancer()
        model.sess = SimpleNamespace(run=Mock(side_effect=InterruptedError('cancelled')))
        model._process_tile = Mock()
        with self.assertRaises(InterruptedError):
            model._process_tiles_batch([np.zeros((8, 8, 3), np.uint8)] * 2, 2)
        model._process_tile.assert_not_called()
        self.assertEqual(model.sess.run.call_count, 1)

    @unittest.skipUnless(find_spec('av') and shutil.which('ffmpeg') and shutil.which('ffprobe'), 'PyAV and FFmpeg required')
    def test_cancel_closes_retained_transform_before_native_containers(self):
        import av
        ff = FFmpegService()
        ff.get_ffmpeg_path = lambda: shutil.which('ffmpeg')
        ff.get_ffprobe_path = lambda: shutil.which('ffprobe')
        real_open = av.open
        closed = False
        finalized = False
        retained = []
        @contextmanager
        def open_container(path, mode='r', **kwargs):
            nonlocal closed
            with real_open(path, mode, **kwargs) as container:
                try:
                    yield container
                finally:
                    if mode == 'w':
                        closed = True
        def transformed(frames):
            nonlocal finalized
            try:
                yield from frames
            finally:
                self.assertFalse(closed, 'transform outlived its native containers')
                finalized = True
        def transform(frames, fps):
            result = transformed(frames)
            retained.append(result)  # Keep a Python owner past exception unwinding.
            return result
        def cancel(count, total):
            raise InterruptedError('cancelled after encoding began')
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp)/'in.mp4', Path(tmp)/'out.mp4'
            subprocess.run([ff.get_ffmpeg_path(), '-loglevel', 'error', '-f', 'lavfi', '-i',
                            'testsrc2=s=64x48:r=8:d=1', '-c:v', 'libx264', str(src)], check=True)
            out.write_bytes(b'existing result')
            with patch.object(av, 'open', open_container):
                with self.assertRaises(InterruptedError):
                    process_video_frames(ff, src, out, transform, progress=cancel, use_gpu=False)
            self.assertTrue(finalized)
            self.assertTrue(closed)
            self.assertEqual(out.read_bytes(), b'existing result')
            self.assertEqual(set(Path(tmp).iterdir()), {src, out})
