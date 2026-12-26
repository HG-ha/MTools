# -*- coding: utf-8 -*-
"""Depth Anything V2 ONNX 深度估计。"""

from __future__ import annotations

import gc
import os
import tempfile
import threading
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from utils import logger
from utils.inference_memory import InferenceMemoryGuard

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def round_to_14(value: float) -> int:
    return max(14, int(round(value / 14.0)) * 14)


def infer_hw(orig_h: int, orig_w: int, input_size: int = 518, static_hw=None):
    if static_hw is not None:
        return static_hw
    scale = float(input_size) / float(min(orig_h, orig_w))
    # 动态模型保持比例，同时限制超宽/超长图的 attention 矩阵规模。
    scale = min(scale, 1036.0 / max(orig_h, orig_w))
    return round_to_14(orig_h * scale), round_to_14(orig_w * scale)


def _static_input_hw(shape) -> Optional[tuple[int, int]]:
    if len(shape) < 2:
        return None
    height, width = shape[-2], shape[-1]
    if isinstance(height, int) and isinstance(width, int) and height > 0 and width > 0:
        return height, width
    return None


def preprocess_bgr(bgr: np.ndarray, height: int, width: int) -> np.ndarray:
    resized = cv2.resize(bgr, (width, height), interpolation=cv2.INTER_CUBIC)
    image = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    image = (image - IMAGENET_MEAN) / IMAGENET_STD
    return np.ascontiguousarray(image.transpose(2, 0, 1)[None], dtype=np.float32)


def colorize_depth(depth: np.ndarray, grayscale: bool = True) -> np.ndarray:
    data = np.asarray(depth, dtype=np.float32)
    lo = float(np.nanmin(data))
    hi = float(np.nanmax(data))
    if hi <= lo:
        norm = np.zeros_like(data, dtype=np.float32)
    else:
        norm = np.clip((data - lo) / (hi - lo), 0.0, 1.0)
    gray = (norm * 255.0).astype(np.uint8)
    if grayscale:
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    return cv2.applyColorMap(gray, cv2.COLORMAP_MAGMA)


def imread_unicode(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取图片: {path}")
    return image


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def is_video_path(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def is_animated_image(path: Path) -> bool:
    """GIF、动态 WebP、APNG 等多帧图片。"""
    suffix = path.suffix.lower()
    if suffix not in {".gif", ".webp", ".png", ".apng"}:
        return False
    try:
        from PIL import Image

        with Image.open(path) as image:
            return int(getattr(image, "n_frames", 1) or 1) > 1
    except Exception:
        return False


def imwrite_unicode(path: Path, bgr: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix or ".png"
    ok, buf = cv2.imencode(ext, bgr)
    if not ok:
        raise RuntimeError(f"无法编码图片: {path}")
    buf.tofile(str(path))


class DepthEstimator:
    """加载 Depth Anything V2 ONNX 并输出可视化深度图。"""

    def __init__(self, model_path: Path, use_gpu: bool = True, gpu_device_id: int = 0,
                 config_service=None) -> None:
        self.model_path = Path(model_path)
        self.config_service = config_service
        self.use_gpu = use_gpu
        self.gpu_device_id = gpu_device_id
        self._memory_guard = InferenceMemoryGuard()
        self._lock = threading.RLock()
        self.sess = None
        self._load_session()

    def _load_session(self, *, force_cpu=False):
        import onnxruntime as ort
        from utils.onnx_helper import create_onnx_session_config, create_provider_options

        self._memory_guard.check(self.model_path.stat().st_size * 4)
        threads = (self.config_service.get_config_value("onnx_cpu_threads", 0)
                   if self.config_service else 0) or max(1, min(4, (os.cpu_count() or 2) // 2))
        options, _ = create_onnx_session_config(config_service=self.config_service,
                                               model_path=self.model_path, cpu_threads=threads)
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        device = (self.config_service.get_config_value("gpu_device_id", self.gpu_device_id)
                  if self.config_service else self.gpu_device_id)
        limit = (self.config_service.get_config_value("gpu_memory_limit", 8192)
                 if self.config_service else 8192)
        providers = (["CPUExecutionProvider"] if force_cpu else create_provider_options(
            self.use_gpu, device, limit, config_service=self.config_service,
            allowed_providers=("CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider"),
        ))
        self.sess = ort.InferenceSession(str(self.model_path), sess_options=options, providers=providers)
        self.input = self.sess.get_inputs()[0]
        self.device_info = self.sess.get_providers()[0]
        logger.info("Depth Anything 已加载: %s (%s)", self.model_path.name, self.device_info)

    def estimate(self, bgr: np.ndarray, input_size: int = 518) -> np.ndarray:
        from utils.onnx_helper import parse_onnx_error

        with self._lock:
            if self.sess is None:
                raise RuntimeError("深度模型未加载")
            orig_h, orig_w = bgr.shape[:2]
            height, width = infer_hw(orig_h, orig_w, input_size, _static_input_hw(self.input.shape))
            tokens = (height // 14) * (width // 14)
            required = height * width * 1024 + tokens**2 * 32 + orig_h * orig_w * 24
            self._memory_guard.check(required)
            tensor = preprocess_bgr(bgr, height, width)
            if "float16" in str(self.input.type):
                tensor = tensor.astype(np.float16)
            gpu = self.device_info != "CPUExecutionProvider"
            if gpu:
                limit = (self.config_service.get_config_value("gpu_memory_limit", 8192)
                         if self.config_service else 8192) * 1024**2
                limit = int(self.sess.get_provider_options().get(self.device_info, {}).get("gpu_mem_limit", limit))
                if required > limit * .8:
                    self.unload_model()
                    self._load_session(force_cpu=True)
                    gpu = False
            try:
                raw = self.sess.run(None, {self.input.name: tensor})[0]
            except Exception as exc:
                if not isinstance(exc, MemoryError) and parse_onnx_error(exc)["type"] != "gpu_memory":
                    raise
                if not gpu:
                    raise MemoryError("深度估计内存不足，请降低输入尺寸后重试。") from exc
                logger.warning("深度估计显存不足，释放 GPU 会话并使用 CPU 重试")
                exc.__traceback__ = None
                self.unload_model()
                self._load_session(force_cpu=True)
                self._memory_guard.check(required)
                try:
                    raw = self.sess.run(None, {self.input.name: tensor})[0]
                except Exception as retry:
                    if isinstance(retry, MemoryError) or parse_onnx_error(retry)["type"] == "gpu_memory":
                        raise MemoryError("深度估计 CPU 重试时内存仍不足，已停止处理。") from retry
                    raise
            depth = np.squeeze(np.asarray(raw))
            if depth.ndim != 2:
                raise ValueError(f"意外的深度输出形状: {getattr(raw, 'shape', None)}")
            return cv2.resize(depth.astype(np.float32), (orig_w, orig_h), interpolation=cv2.INTER_CUBIC)

    def estimate_file(self, src: Path, out: Path, grayscale: bool = True, *, cancelled=None, preview=None) -> Path:
        self._check_cancelled(cancelled)
        from PIL import Image
        with Image.open(src) as source:
            self._memory_guard.check(source.width * source.height * 32)
        image = imread_unicode(src)
        vis = colorize_depth(self.estimate(image), grayscale=grayscale)
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            pending = Path(tmp) / out.name
            imwrite_unicode(pending, vis)
            self._check_cancelled(cancelled)
            pending.replace(out)
        if preview:
            preview(vis)
        return out

    @staticmethod
    def _check_cancelled(cancelled):
        if cancelled and cancelled():
            raise InterruptedError("深度估计已取消")

    def estimate_video(self, src: Path, out: Path, grayscale: bool = True,
                       config_service=None, progress=None, *, cancelled=None, preview=None) -> Path:
        """流式深度估计，共用视频编解码、音轨和时间戳处理。"""
        from services.ffmpeg_service import FFmpegService
        from services.video_frames import process_video_frames

        config = config_service or self.config_service
        ff = FFmpegService(config)
        def transform(frames, fps):
            previous = last_output = None
            for index, frame in enumerate(frames, 1):
                self._check_cancelled(cancelled)
                if previous is not None and np.array_equal(previous, frame):
                    vis = last_output
                else:
                    vis = colorize_depth(self.estimate(frame), grayscale=grayscale)
                    previous, last_output = frame.copy(), vis
                self._check_cancelled(cancelled)
                if preview and (index == 1 or index % 30 == 0):
                    preview(vis)
                yield vis
        out.parent.mkdir(parents=True, exist_ok=True)
        process_video_frames(ff, src, out, transform, progress=progress, cancelled=cancelled,
                             use_gpu=config.get_config_value("gpu_acceleration", self.use_gpu) if config else self.use_gpu)
        return out

    def estimate_animation(self, src: Path, out: Path, grayscale: bool = True, progress=None, *, cancelled=None, preview=None) -> Path:
        """逐帧估计 GIF / 动态 WebP / APNG，并保留原帧间隔和循环次数。"""
        from PIL import Image

        frames = []
        try:
            self._check_cancelled(cancelled)
            with Image.open(src) as image:
                total = int(getattr(image, "n_frames", 1) or 1)
                if total <= 1:
                    return self.estimate_file(src, out, grayscale=grayscale, cancelled=cancelled, preview=preview)
                loop = int(image.info.get("loop", 0) or 0)
                source_format = (image.format or "").upper()
                durations = []
                base_size = None
                for index in range(total):
                    self._check_cancelled(cancelled)
                    # Pillow 的多帧编码会持有帧副本，为缓存与编码工作区同时预留空间。
                    self._memory_guard.check(image.width * image.height * 3 * (3 * len(frames) + 8))
                    image.seek(index)
                    durations.append(int(image.info.get("duration") or 100) or 100)
                    rgb = image.convert("RGB")
                    bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
                    vis = colorize_depth(self.estimate(bgr), grayscale=grayscale)
                    if base_size is None:
                        base_size = (vis.shape[1], vis.shape[0])
                    elif (vis.shape[1], vis.shape[0]) != base_size:
                        vis = cv2.resize(vis, base_size, interpolation=cv2.INTER_LINEAR)
                    self._check_cancelled(cancelled)
                    if preview and index == 0:
                        preview(vis)
                    frames.append(Image.fromarray(cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)))
                    if progress is not None and (index == 0 or (index + 1) % 2 == 0):
                        progress(index + 1, total)

            out.parent.mkdir(parents=True, exist_ok=True)
            save_format = "GIF"
            suffix = out.suffix.lower()
            if suffix == ".webp":
                save_format = "WEBP"
            elif suffix in {".png", ".apng"}:
                save_format = "PNG"
            elif suffix == ".gif":
                save_format = "GIF"
            elif source_format == "WEBP":
                save_format = "WEBP"
            elif source_format == "PNG":
                save_format = "PNG"
            save_kwargs = {
                "save_all": True,
                "append_images": frames[1:],
                "duration": durations,
                "loop": loop,
                "format": save_format,
            }
            if save_format == "WEBP":
                save_kwargs["quality"] = 90
            self._memory_guard.check(base_size[0] * base_size[1] * 9 * total)
            with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
                pending = Path(tmp) / out.name
                frames[0].save(pending, **save_kwargs)
                self._check_cancelled(cancelled)
                pending.replace(out)
            if progress is not None:
                progress(total, total)
            return out
        finally:
            for frame in frames:
                frame.close()

    def unload_model(self) -> None:
        with self._lock:
            self._unload_session()

    def _unload_session(self) -> None:
        try:
            if getattr(self, "sess", None) is not None:
                del self.sess
                self.sess = None
            gc.collect()
        except Exception as exc:
            logger.error("卸载深度模型失败: %s", exc)
