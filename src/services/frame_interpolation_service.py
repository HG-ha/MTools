# -*- coding: utf-8 -*-
"""视频插帧服务。

使用 RIFE (Real-Time Intermediate Flow Estimation) 模型进行视频帧插值。
"""

import gc
import os
from fractions import Fraction
import logging
import threading
from pathlib import Path
from typing import Optional, Tuple, TYPE_CHECKING

import numpy as np
from PIL import Image

from constants.model_config import (
    DEFAULT_INTERPOLATION_MODEL_KEY,
    FRAME_INTERPOLATION_MODELS,
    FrameInterpolationModelInfo,
)
from utils import create_onnx_session_config
from utils.inference_memory import InferenceMemoryGuard

if TYPE_CHECKING:
    import onnxruntime as ort
    from services import ConfigService

logger = logging.getLogger(__name__)


class FrameInterpolationService:
    """视频插帧服务类。
    
    使用 RIFE 模型在两帧之间生成中间帧，实现帧率提升。
    """
    
    def __init__(
        self,
        model_name: str = DEFAULT_INTERPOLATION_MODEL_KEY,
        config_service: Optional['ConfigService'] = None
    ) -> None:
        """初始化插帧服务。
        
        Args:
            model_name: 模型名称
            config_service: 配置服务实例（用于自动读取ONNX配置）
        """
        self.model_name: str = model_name
        self.config_service: Optional['ConfigService'] = config_service
        self.sess = None  # Optional[ort.InferenceSession]
        self.model_info: Optional[FrameInterpolationModelInfo] = None
        self.inference_lock = threading.Lock()  # 线程安全锁
        self._first_inference = True  # 标记是否是首次推理（用于调试日志）
        self._memory_guard = InferenceMemoryGuard()
        self._model_path = None
        self._cpu_fallback = False
        self._coreml_enabled = False
        self._coreml_sessions: dict[tuple[int, int, int], object] = {}
        self._checked_prep_shape: Optional[tuple[int, int]] = None
        self._prep_counter: int = 0
        self._checked_interp_shape: Optional[tuple[int, int]] = None
        self._interp_counter: int = 0
        
        logger.info(f"初始化 RIFE 插帧服务: {model_name}")
    
    def load_model(self, model_path: Path, *, force_cpu=False) -> None:
        """加载 RIFE 模型。
        
        Args:
            model_path: 模型文件路径
            
        Raises:
            FileNotFoundError: 模型文件不存在
            RuntimeError: 模型加载失败
        """
        if not model_path.exists():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")
        
        self._memory_guard.check(model_path.stat().st_size * 4)
        try:
            import onnxruntime as ort
            available_providers = ort.get_available_providers()
            logger.info(f"系统可用的执行提供者: {', '.join(available_providers)}")
            
            # 获取模型信息
            if self.model_name in FRAME_INTERPOLATION_MODELS:
                self.model_info = FRAME_INTERPOLATION_MODELS[self.model_name]
                logger.info(f"加载模型: {self.model_info.display_name}")
                logger.info(f"  版本: {self.model_info.version}")
                logger.info(f"  精度: {self.model_info.precision}")
                logger.info(f"  集成模式: {'是' if self.model_info.ensemble else '否'}")
                logger.info(f"  优化场景: {self.model_info.optimized_for}")
            
            # 使用统一的工具函数创建会话
            # 会自动从config_service读取所有ONNX配置（GPU加速、内存限制、线程数等）
            # 
            # 优化策略（自动启用）：
            # 1. 图优化级别: ORT_ENABLE_ALL（自动融合算子、消除冗余）
            # 2. 内存优化: enable_mem_pattern=True（重用内存）
            # 3. 执行模式: ORT_SEQUENTIAL（单帧处理更优）
            # 4. CPU内存池: enable_cpu_mem_arena=True（减少分配开销）
            # 5. DirectML优化: 启用图捕获和元命令（如果使用GPU）
            cpu_threads = (
                (self.config_service.get_config_value("onnx_cpu_threads", 0) if self.config_service else 0)
                or max(2, min(8, (os.cpu_count() or 4) - 2))
            )
            use_gpu_cfg = bool(self.config_service.get_config_value("gpu_acceleration", True)) if self.config_service else True
            is_darwin = os.uname().sysname == "Darwin" if hasattr(os, "uname") else False
            options, providers = create_onnx_session_config(
                model_path=model_path,
                config_service=self.config_service,
                cpu_threads=cpu_threads,
                allow_darwin_gpu=False,
            )
            
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            if force_cpu:
                providers = ["CPUExecutionProvider"]
            self.sess = ort.InferenceSession(str(model_path), sess_options=options, providers=providers)
            self._model_path = model_path
            self._cpu_fallback = force_cpu
            self._cpu_threads = cpu_threads
            self._coreml_sessions = {}

            # macOS Apple Silicon: 基础会话用 CPU 秒级解析动态符号维度，实际推理按帧尺寸自动编译并缓存静态 CoreML Metal 会话
            can_coreml = (
                is_darwin
                and not force_cpu
                and use_gpu_cfg
                and "CoreMLExecutionProvider" in available_providers
                and isinstance(self.sess, ort.InferenceSession)
            )
            actual_providers = self.sess.get_providers()
            first_prov = actual_providers[0]
            prov_name = "CoreMLExecutionProvider" if can_coreml else (first_prov[0] if isinstance(first_prov, tuple) else first_prov)
            self._coreml_enabled = can_coreml
            logger.info("RIFE 模型加载成功")
            logger.info(f"  实际使用的执行提供者: {prov_name}")
            
            # 友好的提示信息
            provider_info = {
                "CUDAExecutionProvider": "CUDA (NVIDIA GPU 专用加速)",
                "DmlExecutionProvider": "DirectML (通用GPU加速，支持NVIDIA/AMD/Intel)",
                "CoreMLExecutionProvider": "CoreML (Apple Metal GPU 加速)",
                "CPUExecutionProvider": "CPU"
            }
            friendly_name = provider_info.get(prov_name, prov_name)
            logger.info(f"  加速方式: {friendly_name}")
            
            # 显示输入输出信息
            input_info = self.sess.get_inputs()
            output_info = self.sess.get_outputs()
            logger.info(f"  输入: {[inp.name for inp in input_info]}")
            logger.info(f"  输出: {[out.name for out in output_info]}")
            
            # 显示数据类型信息
            if input_info:
                input_type = str(input_info[0].type)
                logger.info(f"  输入数据类型: {input_type}")
                if 'float16' in input_type:
                    logger.info(f"  ✓ 模型使用 FP16 精度（显存占用减半，速度更快）")
                else:
                    logger.info(f"  ✓ 模型使用 FP32 精度（标准精度）")
            
        except Exception as e:
            logger.error(f"加载 RIFE 模型失败: {e}")
            raise RuntimeError(f"模型加载失败: {e}")
    
    def warmup(self) -> None:
        """在后台线程中用 64x64 极小帧预热显卡着色器/算子编译，避免 Windows 首次插帧时与编解码并发卡死。"""
        if self.sess is None or getattr(self, "_coreml_enabled", False):
            return
        try:
            import onnxruntime as ort
            if not isinstance(self.sess, ort.InferenceSession):
                return
            first_prov = self.sess.get_providers()[0]
            prov_name = first_prov[0] if isinstance(first_prov, tuple) else first_prov
            if prov_name == "CPUExecutionProvider":
                return
            dummy = np.zeros((64, 64, 3), dtype=np.uint8)
            self.interpolate(dummy, dummy, timestep=0.5)
        except Exception as exc:
            logger.debug(f"RIFE 首次着色器预热跳过: {exc}")

    def unload_model(self) -> None:
        """卸载模型并释放内存。"""
        if hasattr(self, "_coreml_sessions") and self._coreml_sessions:
            self._coreml_sessions.clear()
        self._coreml_enabled = False
        if self.sess:
            self.sess = None
            self._combined_input = None
            self._first_inference = True  # 重置标志
            gc.collect()
            logger.info("RIFE 模型已卸载")

    def _get_coreml_session(self, batch: int, h: int, w: int):
        cache = getattr(self, "_coreml_sessions", None)
        if cache is None:
            self._coreml_sessions = cache = {}
        key = (int(batch), int(h), int(w))
        hit = cache.get(key)
        if hit is not None:
            return hit
        if len(cache) >= 2:
            cache.pop(next(iter(cache)), None)
        overrides: list[tuple[str, int]] = []
        inp0 = self.sess.get_inputs()[0]
        sym = list(inp0.shape)
        if len(sym) == 4:
            target = (batch, sym[1] if isinstance(sym[1], int) else 8, h, w)
            for idx, dim in enumerate(sym):
                if isinstance(dim, str) and dim:
                    overrides.append((dim, target[idx]))
        from utils.onnx_gpu_fastpath import build_coreml_shaped_session
        sess = build_coreml_shaped_session(
            self._model_path,
            overrides,
            cpu_threads=getattr(self, "_cpu_threads", 0),
            enable_disk_cache=bool(self.config_service.get_config_value("onnx_enable_model_cache", True)) if self.config_service else True,
        )
        cache[key] = sess
        return sess
    
    def get_device_info(self) -> str:
        """获取设备信息。"""
        if not self.sess:
            return "未加载模型"
        if getattr(self, "_coreml_enabled", False):
            return "CoreML (Apple Metal GPU)"
        
        providers = [p[0] if isinstance(p, tuple) else p for p in self.sess.get_providers()]
        if "CUDAExecutionProvider" in providers:
            return "CUDA (NVIDIA专用)"
        elif "DmlExecutionProvider" in providers:
            return "DirectML (通用GPU)"
        elif "CoreMLExecutionProvider" in providers:
            return "CoreML (Apple Metal GPU)"
        else:
            return "CPU"
    
    def preprocess_frame(self, frame: np.ndarray) -> np.ndarray:
        """预处理帧数据（单次连续内存重排 + 原地归一化）。"""
        dtype = np.float16 if (self.sess and self.model_info and self.model_info.precision == "fp16") else np.float32
        chw = np.transpose(frame, (2, 0, 1))
        buf = np.ascontiguousarray(chw, dtype=dtype)
        buf *= dtype(1.0 / 255.0)
        return buf[np.newaxis, ...]
    
    def postprocess_frame(self, frame: np.ndarray) -> np.ndarray:
        """后处理帧数据（零中间拷贝转置 + 钳制量化）。"""
        chw = frame[0]
        hwc = np.transpose(chw, (1, 2, 0))
        scaled = np.clip(hwc.astype(np.float32, copy=False) * np.float32(255.0), 0.0, 255.0)
        return scaled.astype(np.uint8)
    
    def interpolate(
        self,
        frame0: np.ndarray,
        frame1: np.ndarray,
        timestep: float = 0.5,
        pad_to_multiple: int = 32
    ) -> np.ndarray:
        """在两帧之间插值生成中间帧（优化版）。
        
        优化策略（参考 Video2x）：
        1. 使用 np.pad 代替手动填充（更快）
        2. 边缘复制模式代替零填充（效果更好）
        3. 减少中间变量和内存拷贝
        
        Args:
            frame0: 第一帧 RGB 图像 (H, W, 3)，值范围 0-255
            frame1: 第二帧 RGB 图像 (H, W, 3)，值范围 0-255
            timestep: 时间步长，0.5 表示生成正中间的帧，范围 [0, 1]
            pad_to_multiple: 填充到的倍数（RIFE 通常需要32的倍数）
            
        Returns:
            插值后的帧 (H, W, 3)，值范围 0-255
        """
        if self.sess is None:
            raise RuntimeError("模型未加载，请先调用 load_model()")
        
        if frame0.shape != frame1.shape:
            raise ValueError("插帧输入的尺寸必须一致")
        orig_h, orig_w = frame0.shape[:2]
        img0 = self._prepare_frame(frame0, pad_to_multiple)
        img1 = self._prepare_frame(frame1, pad_to_multiple)
        return self._interpolate_prepared(img0, img1, timestep, orig_h, orig_w)

    def _prepare_frame(self, frame, multiple=32):
        h, w = frame.shape[:2]
        padded_h = (h + multiple - 1) // multiple * multiple
        padded_w = (w + multiple - 1) // multiple * multiple
        if getattr(self, "_checked_prep_shape", None) != (padded_h, padded_w) or (self._prep_counter & 31) == 0:
            self._memory_guard.check(padded_h * padded_w * 2048)
            self._checked_prep_shape = (padded_h, padded_w)
        self._prep_counter = getattr(self, "_prep_counter", 0) + 1
        padding = ((0, -h % multiple), (0, -w % multiple), (0, 0))
        if padding[0][1] or padding[1][1]:
            frame = np.pad(frame, padding, mode="edge")
        return np.ascontiguousarray(self.preprocess_frame(frame))

    def _interpolate_prepared(self, img0, img1, timestep, orig_h, orig_w):
        with self.inference_lock:
            # 估算 RIFE 多层特征图的峰值，按分辨率与周期节流检查避免逐帧系统调用开销
            required = img0.shape[2] * img0.shape[3] * 2048
            ishape = (img0.shape[2], img0.shape[3])
            if getattr(self, "_checked_interp_shape", None) != ishape or (getattr(self, "_interp_counter", 0) & 31) == 0:
                self._memory_guard.check(required)
                self._checked_interp_shape = ishape
            self._interp_counter = getattr(self, "_interp_counter", 0) + 1

            first_prov = self.sess.get_providers()[0]
            prov_name = "CoreMLExecutionProvider" if getattr(self, "_coreml_enabled", False) else (
                first_prov[0] if isinstance(first_prov, tuple) else first_prov
            )
            gpu = prov_name != "CPUExecutionProvider"
            configured = self.config_service.get_config_value("gpu_memory_limit", 8192) if self.config_service else 8192
            budget = int(configured) * 1024**2
            if gpu and hasattr(self.sess, "get_provider_options"):
                budget = int(self.sess.get_provider_options().get(prov_name, {}).get("gpu_mem_limit", budget))
            if gpu and prov_name != "CoreMLExecutionProvider" and required > budget * .8:
                self.unload_model()
                self.load_model(self._model_path, force_cpu=True)
                gpu = False
            # 准备输入
            # RIFE 模型的输入格式
            input_names = [inp.name for inp in self.sess.get_inputs()]
            input_shapes = [inp.shape for inp in self.sess.get_inputs()]

            # 构建输入字典
            inputs = {}

            if len(input_names) == 1:
                channels = input_shapes[0][1] if len(input_shapes[0]) > 1 else 6
                channels = channels if channels in (7, 8) else 6
                shape = (img0.shape[0], channels, *img0.shape[2:])
                buffer = getattr(self, "_combined_input", None)
                if buffer is None or buffer.shape != shape or buffer.dtype != img0.dtype:
                    buffer = np.empty(shape, dtype=img0.dtype)
                    self._combined_input = buffer
                buffer[:, :3] = img0
                buffer[:, 3:6] = img1
                if channels > 6:
                    buffer[:, 6:].fill(timestep)
                inputs[input_names[0]] = buffer

            elif len(input_names) >= 2:
                # 多输入模式：分别输入img0和img1
                inputs[input_names[0]] = img0
                inputs[input_names[1]] = img1

                if self._first_inference:
                    logger.info(f"✓ 使用多输入模式: {input_names[0]}, {input_names[1]}, dtype: {img0.dtype}")

                # 某些 RIFE 版本需要 timestep 参数
                if len(input_names) >= 3:
                    timestep_input = np.array([timestep], dtype=np.float32)
                    if self.model_info and self.model_info.precision == "fp16":
                        timestep_input = timestep_input.astype(np.float16)
                    inputs[input_names[2]] = timestep_input

                    if self._first_inference:
                        logger.info(f"✓ 添加 timestep 参数: {input_names[2]}")

            if self._first_inference:
                self._first_inference = False

            target_sess = self.sess
            if getattr(self, "_coreml_enabled", False) and len(input_names) == 1:
                try:
                    target_sess = self._get_coreml_session(img0.shape[0], img0.shape[2], img0.shape[3])
                except Exception as cml_exc:
                    logger.debug(f"RIFE CoreML 固定尺寸会话构建回退: {cml_exc}")
                    self._coreml_enabled = False
                    target_sess = self.sess

            try:
                outputs = target_sess.run(None, inputs)
            except Exception as exc:
                from utils import parse_onnx_error
                if parse_onnx_error(exc)["type"] != "gpu_memory":
                    raise
                if not gpu:
                    raise MemoryError("插帧推理内存不足，请降低输入分辨率后重试。") from exc
                logger.warning("RIFE 显存不足，释放 GPU 会话并使用 CPU 重试")
                exc.__traceback__ = None
                self.unload_model()
                self.load_model(self._model_path, force_cpu=True)
                self._memory_guard.check(required)
                try:
                    outputs = self.sess.run(None, inputs)
                except Exception as retry_error:
                    if isinstance(retry_error, MemoryError) or parse_onnx_error(retry_error)["type"] == "gpu_memory":
                        raise MemoryError("CPU 重试时内存仍不足，已停止插帧。请降低输入分辨率后重试。") from retry_error
                    raise

            # 后处理
            output_frame = self.postprocess_frame(outputs[0])

            # 如果进行了填充，裁剪回原始尺寸
            if output_frame.shape[0] != orig_h or output_frame.shape[1] != orig_w:
                output_frame = output_frame[:orig_h, :orig_w]

            return output_frame

    def interpolate_n_times(
        self,
        frame0: np.ndarray,
        frame1: np.ndarray,
        n: int = 1
    ) -> list[np.ndarray]:
        """在两帧之间生成 n 个中间帧。
        
        Args:
            frame0: 第一帧
            frame1: 第二帧
            n: 要生成的中间帧数量
            
        Returns:
            中间帧列表，长度为 n
        """
        if n <= 0:
            return []
        if self.sess is None:
            raise RuntimeError("模型未加载")
        if frame0.shape != frame1.shape:
            raise ValueError("插帧输入的尺寸必须一致")
        if np.array_equal(frame0, frame1):
            return [frame0.copy() for _ in range(n)]
        h, w = frame0.shape[:2]
        img0, img1 = self._prepare_frame(frame0), self._prepare_frame(frame1)
        return [self._interpolate_prepared(img0, img1, i / (n + 1), h, w)
                for i in range(1, n + 1)]

    def interpolate_video_frames(self, frames, output_fps, *, cancelled=None, scene_detect: bool = False):
        """按原始时间戳采样目标帧率，支持智能转场检测跳过切镜光流果冻伪影。"""
        from services.video_native import TimedFrame

        rate = Fraction(output_fps)
        if rate <= 0:
            raise ValueError("目标帧率必须大于零")
        iterator = iter(frames)
        previous = next(iterator, None)
        if previous is None:
            return
        previous_time = frames.timestamp_fraction
        previous_duration = frames.duration_fraction
        previous_input = None
        tick = 0

        def check_cancelled():
            if cancelled and cancelled():
                raise InterruptedError("已取消视频插帧")

        for current in iterator:
            check_cancelled()
            current_time = frames.timestamp_fraction
            current_duration = frames.duration_fraction
            if current_time <= previous_time:
                raise ValueError("源视频帧时间戳必须递增")
            current_input = None
            h, w = previous.shape[:2]
            identical = np.array_equal(previous, current)
            is_scene_cut = False
            if not identical and scene_detect and min(h, w) >= 64:
                step_y = max(1, h // 32)
                step_x = max(1, w // 32)
                mad = float(np.abs(
                    previous[::step_y, ::step_x].astype(np.int16)
                    - current[::step_y, ::step_x].astype(np.int16)
                ).mean())
                is_scene_cut = mad > 68.0

            while Fraction(tick, 1) / rate < current_time:
                check_cancelled()
                timestamp = Fraction(tick, 1) / rate
                if timestamp <= previous_time or identical:
                    pixels = previous
                elif is_scene_cut:
                    timestep = float((timestamp - previous_time) / (current_time - previous_time))
                    pixels = previous if timestep < 0.5 else current
                else:
                    timestep = float((timestamp - previous_time) / (current_time - previous_time))
                    if timestep <= 1e-3:
                        pixels = previous
                    elif timestep >= 1.0 - 1e-3:
                        pixels = current
                    else:
                        if previous_input is None:
                            previous_input = self._prepare_frame(previous[:, :, ::-1])
                        if current_input is None:
                            current_input = self._prepare_frame(current[:, :, ::-1])
                        pixels = self._interpolate_prepared(previous_input, current_input, timestep, h, w)[:, :, ::-1]
                yield TimedFrame(pixels, timestamp, Fraction(1, 1) / rate)
                tick += 1
            previous, previous_time = current, current_time
            previous_duration, previous_input = current_duration, current_input
        # 保留末帧的显示时长，避免旧流程少输出一段视频、导致音画长度不一致。
        end = previous_time + previous_duration
        while Fraction(tick, 1) / rate < end:
            check_cancelled()
            timestamp = Fraction(tick, 1) / rate
            yield TimedFrame(previous, timestamp, min(Fraction(1, 1) / rate, end - timestamp))
            tick += 1

    def interpolate_n_times_highperf(
        self,
        frame0: np.ndarray,
        frame1: np.ndarray,
        n: int = 1,
        aggressive: bool = False
    ) -> list[np.ndarray]:
        """高性能版本：在两帧之间生成 n 个中间帧。
        
        注意：在单帧优化模式下，此方法等同于 interpolate_n_times。
        保留此方法是为了向后兼容。
        
        Args:
            frame0: 第一帧
            frame1: 第二帧
            n: 要生成的中间帧数量
            aggressive: 激进模式（此参数保留但不使用，为了兼容性）
            
        Returns:
            中间帧列表，长度为 n
        """
        # 在优化的单帧模式下，直接调用 interpolate_n_times
        return self.interpolate_n_times(frame0, frame1, n)
    
    def increase_fps(
        self,
        frames: list[np.ndarray],
        target_fps_multiplier: float = 2.0
    ) -> list[np.ndarray]:
        """提升帧率。
        
        Args:
            frames: 原始帧列表
            target_fps_multiplier: 目标帧率倍数（2.0 = 2倍帧率）
            
        Returns:
            插帧后的帧列表
        """
        if target_fps_multiplier <= 1.0:
            return frames
        
        # 计算每对帧之间需要插入的帧数
        n_frames_between = int(target_fps_multiplier) - 1
        
        output_frames = []
        for i in range(len(frames) - 1):
            # 添加当前帧
            output_frames.append(frames[i])
            
            # 插入中间帧
            if n_frames_between > 0:
                interpolated = self.interpolate_n_times(
                    frames[i],
                    frames[i + 1],
                    n_frames_between
                )
                output_frames.extend(interpolated)
        
        # 添加最后一帧
        output_frames.append(frames[-1])
        
        return output_frames

