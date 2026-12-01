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
            options, providers = create_onnx_session_config(
                model_path=model_path,
                config_service=self.config_service,
                cpu_threads=(self.config_service.get_config_value("onnx_cpu_threads", 0) if self.config_service else 0)
                            or max(1, min(4, (os.cpu_count() or 2) // 2)),
            )
            
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            if force_cpu:
                providers = ["CPUExecutionProvider"]
            self.sess = ort.InferenceSession(str(model_path), sess_options=options, providers=providers)
            self._model_path = model_path
            self._cpu_fallback = force_cpu

            # 获取实际使用的执行提供者
            actual_providers = self.sess.get_providers()
            logger.info(f"✓ RIFE 模型加载成功")
            logger.info(f"  实际使用的执行提供者: {actual_providers[0]}")
            
            # 友好的提示信息
            provider_info = {
                "CUDAExecutionProvider": "CUDA (NVIDIA GPU 专用加速)",
                "DmlExecutionProvider": "DirectML (通用GPU加速，支持NVIDIA/AMD/Intel)",
                "CPUExecutionProvider": "CPU"
            }
            friendly_name = provider_info.get(actual_providers[0], actual_providers[0])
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
    
    def unload_model(self) -> None:
        """卸载模型并释放内存。"""
        if self.sess:
            self.sess = None
            self._combined_input = None
            self._first_inference = True  # 重置标志
            gc.collect()
            logger.info("RIFE 模型已卸载")
    
    def get_device_info(self) -> str:
        """获取设备信息。"""
        if not self.sess:
            return "未加载模型"
        
        providers = self.sess.get_providers()
        if "CUDAExecutionProvider" in providers:
            return "CUDA (NVIDIA专用)"
        elif "DmlExecutionProvider" in providers:
            return "DirectML (通用GPU)"
        else:
            return "CPU"
    
    def preprocess_frame(self, frame: np.ndarray) -> np.ndarray:
        """预处理帧数据（优化版：减少内存拷贝）。
        
        优化策略：
        1. 确保连续内存布局（避免隐式拷贝）
        2. 一次性完成类型转换和归一化
        3. 减少中间变量
        
        Args:
            frame: RGB 格式的帧 (H, W, 3)，值范围 0-255
            
        Returns:
            预处理后的帧 (1, 3, H, W)，值范围 0-1
        """
        # 确保使用连续内存（避免后续操作时的隐式拷贝）
        if not frame.flags['C_CONTIGUOUS']:
            frame = np.ascontiguousarray(frame)
        
        # 根据模型精度选择数据类型
        dtype = np.float16 if (self.sess and self.model_info and self.model_info.precision == "fp16") else np.float32
        
        # 一次性完成类型转换和归一化（减少中间变量）
        frame_normalized = frame.astype(dtype) * (dtype(1.0) / dtype(255.0))
        
        # 转置为 CHW 格式并添加 batch 维度
        frame_chw = np.transpose(frame_normalized, (2, 0, 1))
        frame_batch = frame_chw[np.newaxis, ...]  # 比 expand_dims 稍快
        
        return frame_batch
    
    def postprocess_frame(self, frame: np.ndarray) -> np.ndarray:
        """后处理帧数据。
        
        Args:
            frame: 模型输出 (1, 3, H, W)，值范围 0-1，可能是 float16 或 float32
            
        Returns:
            RGB 格式的帧 (H, W, 3)，值范围 0-255
        """
        # 如果是 FP16，先转换为 FP32（用于后续计算）
        if frame.dtype == np.float16:
            frame = frame.astype(np.float32)
        
        # 移除 batch 维度并转换为 HWC 格式
        frame = frame[0]  # 1CHW -> CHW
        frame = np.transpose(frame, (1, 2, 0))  # CHW -> HWC
        
        # 钳制到 [0, 1] 并转换为 uint8
        frame = np.clip(frame, 0, 1)
        frame = (frame * 255).astype(np.uint8)
        
        return frame
    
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
        self._memory_guard.check(padded_h * padded_w * 2048)
        padding = ((0, -h % multiple), (0, -w % multiple), (0, 0))
        if padding[0][1] or padding[1][1]:
            frame = np.pad(frame, padding, mode="edge")
        return np.ascontiguousarray(self.preprocess_frame(frame))

    def _interpolate_prepared(self, img0, img1, timestep, orig_h, orig_w):
        with self.inference_lock:
            # 估算 RIFE 多层特征图的峰值，分配前保留系统和桌面所需空间。
            required = img0.shape[2] * img0.shape[3] * 2048
            self._memory_guard.check(required)
            gpu = self.sess.get_providers()[0] != "CPUExecutionProvider"
            configured = self.config_service.get_config_value("gpu_memory_limit", 8192) if self.config_service else 8192
            budget = int(configured) * 1024**2
            if gpu:
                provider = self.sess.get_providers()[0]
                budget = int(self.sess.get_provider_options().get(provider, {}).get("gpu_mem_limit", budget))
            if gpu and required > budget * .8:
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

            try:
                outputs = self.sess.run(None, inputs)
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

    def interpolate_video_frames(self, frames, output_fps, *, cancelled=None):
        """按原始时间戳采样目标帧率，只缓存相邻原帧及其模型输入。"""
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
            identical = np.array_equal(previous, current)
            h, w = previous.shape[:2]
            while Fraction(tick, 1) / rate < current_time:
                check_cancelled()
                timestamp = Fraction(tick, 1) / rate
                if timestamp <= previous_time or identical:
                    pixels = previous
                else:
                    if previous_input is None:
                        previous_input = self._prepare_frame(previous[:, :, ::-1])
                    if current_input is None:
                        current_input = self._prepare_frame(current[:, :, ::-1])
                    timestep = float((timestamp - previous_time) / (current_time - previous_time))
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

