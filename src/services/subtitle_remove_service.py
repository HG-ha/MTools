# -*- coding: utf-8 -*-
"""视频字幕/水印移除服务。

使用STTN模型进行视频修复，支持去除字幕、水印等。
"""

import os
from pathlib import Path
from typing import List, Optional, Tuple, TYPE_CHECKING

import cv2
import numpy as np

from utils import logger

if TYPE_CHECKING:
    import onnxruntime as ort
from utils.onnx_helper import create_onnx_session


def preprocess_frames(frames: List[np.ndarray]) -> np.ndarray:
    """预处理视频帧，转换为模型输入格式。
    
    Args:
        frames: 输入帧列表，每个帧是numpy数组 (H, W, 3)，值范围[0, 255]
    
    Returns:
        numpy数组，shape: (1, T, 3, H, W)，值范围[-1, 1]
    """
    images = np.stack(frames)
    if images.shape[-1] == 3:
        images = images[..., ::-1]  # BGR → RGB
    tensor = np.ascontiguousarray(images.transpose(0, 3, 1, 2), dtype=np.float32)
    tensor /= 255
    tensor *= 2
    tensor -= 1
    return tensor[None]


class SubtitleRemoveService:
    """字幕/水印移除服务类。
    
    使用STTN ONNX模型进行视频修复。
    """
    
    def __init__(self, config_service=None):
        """初始化服务。"""
        self.config_service = config_service
        self.encoder_session = None  # Optional[ort.InferenceSession]
        self.infer_session = None   # Optional[ort.InferenceSession]
        self.decoder_session = None # Optional[ort.InferenceSession]
        self._model_paths: Optional[Tuple[str, str, str]] = None
        self.using_gpu: bool = False
        
        # 模型参数
        self.encoder_batch_size = 10
        self.infer_batch_size = 10
        self.decoder_batch_size = 5
        
        # 模型输入尺寸
        self.model_input_width = 640
        self.model_input_height = 120
        
        # 相邻帧数和参考帧长度
        self.neighbor_stride = 5
        self.ref_length = 10
    
    def load_model(
        self,
        encoder_path: str,
        infer_path: str,
        decoder_path: str,
        neighbor_stride: int = 5,
        ref_length: int = 10,
        *,
        force_cpu: bool = False,
    ) -> None:
        """加载STTN模型。
        
        Args:
            encoder_path: encoder模型路径
            infer_path: infer模型路径
            decoder_path: decoder模型路径
            neighbor_stride: 相邻帧步长
            ref_length: 参考帧长度
        
        Raises:
            FileNotFoundError: 模型文件不存在
            RuntimeError: 模型加载失败
        """
        # 检查模型是否存在
        for path, name in [
            (encoder_path, "encoder"),
            (infer_path, "infer"),
            (decoder_path, "decoder")
        ]:
            if not os.path.exists(path):
                raise FileNotFoundError(f"STTN {name}模型未找到: {path}")
        
        try:
            logger.info("开始加载STTN ONNX模型...")
            
            # 转换为Path对象（create_onnx_session需要Path对象）
            from pathlib import Path
            encoder_path_obj = Path(encoder_path)
            infer_path_obj = Path(infer_path)
            decoder_path_obj = Path(decoder_path)
            self._model_paths = (encoder_path, infer_path, decoder_path)
            use_gpu_arg = False if force_cpu else None
            
            # 加载三个模型（若中途某子模型触发显存不足，统一卸载并全部回退 CPU）
            try:
                self.encoder_session = create_onnx_session(encoder_path_obj, self.config_service, use_gpu=use_gpu_arg)
                self.infer_session = create_onnx_session(infer_path_obj, self.config_service, use_gpu=use_gpu_arg)
                self.decoder_session = create_onnx_session(decoder_path_obj, self.config_service, use_gpu=use_gpu_arg)
            except Exception as sess_err:
                from utils import parse_onnx_error
                if not force_cpu and parse_onnx_error(sess_err)["type"] == "gpu_memory":
                    logger.warning(f"STTN 多模型加载显存不足，自动释放并全部回退 CPU 模式: {sess_err}")
                    self.unload_model()
                    self.encoder_session = create_onnx_session(encoder_path_obj, self.config_service, use_gpu=False)
                    self.infer_session = create_onnx_session(infer_path_obj, self.config_service, use_gpu=False)
                    self.decoder_session = create_onnx_session(decoder_path_obj, self.config_service, use_gpu=False)
                else:
                    raise

            self.using_gpu = any(
                hasattr(s, "get_providers") and s.get_providers() and s.get_providers()[0] != "CPUExecutionProvider"
                for s in (self.encoder_session, self.infer_session, self.decoder_session)
            )
            
            # 获取模型期望的batch size
            encoder_input_shape = self.encoder_session.get_inputs()[0].shape
            infer_input_shape = self.infer_session.get_inputs()[0].shape
            decoder_input_shape = self.decoder_session.get_inputs()[0].shape
            
            self.encoder_batch_size = (
                encoder_input_shape[0]
                if isinstance(encoder_input_shape[0], int)
                else 10
            )
            self.infer_batch_size = (
                infer_input_shape[1]
                if len(infer_input_shape) > 1 and isinstance(infer_input_shape[1], int)
                else 10
            )
            self.decoder_batch_size = (
                decoder_input_shape[0]
                if isinstance(decoder_input_shape[0], int)
                else 5
            )
            
            # 更新参数
            self.neighbor_stride = neighbor_stride
            self.ref_length = ref_length
            
            logger.info(
                f"STTN模型加载完成 - "
                f"batch size: encoder={self.encoder_batch_size}, "
                f"infer={self.infer_batch_size}, "
                f"decoder={self.decoder_batch_size}"
            )
            
        except Exception as e:
            logger.error(f"加载STTN模型失败: {e}")
            self.unload_model()
            raise RuntimeError(f"加载STTN模型失败: {e}")
    
    def unload_model(self) -> None:
        """卸载模型释放资源。"""
        import gc
        if self.encoder_session:
            del self.encoder_session
            self.encoder_session = None
        if self.infer_session:
            del self.infer_session
            self.infer_session = None
        if self.decoder_session:
            del self.decoder_session
            self.decoder_session = None
        gc.collect()
        logger.info("STTN模型已卸载")
    
    def is_model_loaded(self) -> bool:
        """检查模型是否已加载。
        
        Returns:
            模型是否已加载
        """
        return all([
            self.encoder_session is not None,
            self.infer_session is not None,
            self.decoder_session is not None
        ])
    
    def get_ref_index(self, neighbor_ids: List[int], length: int) -> List[int]:
        """采样整个视频的参考帧。
        
        Args:
            neighbor_ids: 邻近帧ID列表
            length: 总帧数
        
        Returns:
            参考帧ID列表
        """
        ref_index = []
        for i in range(0, length, self.ref_length):
            if i not in neighbor_ids:
                ref_index.append(i)
        return ref_index
    
    def _fallback_to_cpu(self) -> bool:
        """运行期 STTN 推理显存不足时释放三个 GPU 会话并重载为 CPU 会话。"""
        cpu_factory = getattr(self, "_cpu_sessions_factory", None)
        if callable(cpu_factory):
            self.unload_model()
            self.encoder_session, self.infer_session, self.decoder_session = cpu_factory()
            self.using_gpu = False
            return True
        paths = getattr(self, "_model_paths", None)
        if not getattr(self, "using_gpu", False) or not paths:
            return False
        if not all(os.path.exists(p) for p in paths):
            return False
        logger.warning("STTN 去水印/去字幕推理显存不足，自动释放 GPU 会话并切换至 CPU 继续完成修复")
        self.unload_model()
        self.load_model(
            paths[0],
            paths[1],
            paths[2],
            neighbor_stride=self.neighbor_stride,
            ref_length=self.ref_length,
            force_cpu=True,
        )
        return True

    def inpaint(self, frames: List[np.ndarray], *, fast: bool = False) -> List[np.ndarray]:
        """使用STTN完成空洞填充（含运行时 GPU 显存不足自动降级 CPU 重试）。"""
        try:
            return self._inpaint_once(frames, fast=fast)
        except Exception as exc:
            from utils import parse_onnx_error
            if parse_onnx_error(exc)["type"] == "gpu_memory" and self._fallback_to_cpu():
                return self._inpaint_once(frames, fast=fast)
            raise

    def _inpaint_once(self, frames: List[np.ndarray], *, fast: bool = False) -> List[np.ndarray]:
        """执行单轮 STTN 帧序列修复。"""
        if not self.is_model_loaded():
            raise RuntimeError("STTN模型未加载")
        
        frame_length = len(frames)
        
        # 预处理帧
        feats_batch = preprocess_frames(frames)  # shape: (1, T, 3, H, W)
        feats_np = feats_batch[0]  # (T, 3, H, W)
        
        # 分批通过encoder
        all_feats_encoded = []
        for i in range(0, frame_length, self.encoder_batch_size):
            end_idx = min(i + self.encoder_batch_size, frame_length)
            batch_frames = feats_np[i:end_idx]
            
            # 如果批次不足，填充
            if len(batch_frames) < self.encoder_batch_size:
                padding_needed = self.encoder_batch_size - len(batch_frames)
                padding = np.repeat(batch_frames[-1:], padding_needed, axis=0)
                batch_frames = np.concatenate([batch_frames, padding], axis=0)
            
            encoder_outputs = self.encoder_session.run(
                None,
                {'frames': batch_frames}
            )
            batch_feats_encoded = encoder_outputs[0]
            all_feats_encoded.append(batch_feats_encoded[:end_idx - i])
        
        feats_encoded = np.concatenate(all_feats_encoded, axis=0)  # (T, C, feat_h, feat_w)
        
        # 调整特征形状以匹配infer输入: (1, T, C, H, W)
        feats_encoded = np.expand_dims(feats_encoded, 0)
        
        # 初始化存储
        comp_frames = [None] * frame_length
        
        # 在设定的邻居帧步幅内循环处理视频
        stride = self.infer_batch_size if fast else self.neighbor_stride
        for f in range(0, frame_length, stride):
            if fast:
                # Predict each frame once, retaining temporal context within the window.
                neighbor_ids = list(range(f, min(frame_length, f + stride)))
                ref_ids = []
            else:
                neighbor_ids = list(range(max(0, f - stride), min(frame_length, f + stride + 1)))
                ref_ids = self.get_ref_index(neighbor_ids, frame_length)

            # 选择特征: neighbor_ids + ref_ids
            all_ids = neighbor_ids + ref_ids
            selected_feats = feats_encoded[0, all_ids, :, :, :]  # (num_all_frames, C, H, W)
            
            # 通过infer
            selected_feats_batch = np.expand_dims(selected_feats, 0)  # (1, num_all_frames, C, H, W)
            
            # 如果帧数超过infer的batch size，需要分批处理
            num_all_frames = len(all_ids)
            if num_all_frames > self.infer_batch_size:
                # 分批处理infer
                infer_outputs_list = []
                for i in range(0, num_all_frames, self.infer_batch_size):
                    end_idx = min(i + self.infer_batch_size, num_all_frames)
                    batch_feats = selected_feats[i:end_idx]
                    
                    # 填充到固定大小
                    if len(batch_feats) < self.infer_batch_size:
                        padding_needed = self.infer_batch_size - len(batch_feats)
                        padding = np.repeat(batch_feats[-1:], padding_needed, axis=0)
                        batch_feats = np.concatenate([batch_feats, padding], axis=0)
                    
                    batch_feats_batch = np.expand_dims(batch_feats, 0)
                    
                    infer_outputs = self.infer_session.run(
                        None,
                        {'features': batch_feats_batch}
                    )
                    infer_outputs_list.append(infer_outputs[0][:end_idx - i])
                
                pred_feat = np.concatenate(infer_outputs_list, axis=0)
            else:
                # 如果帧数不足，填充
                if num_all_frames < self.infer_batch_size:
                    padding_needed = self.infer_batch_size - num_all_frames
                    padding = np.repeat(selected_feats[-1:], padding_needed, axis=0)
                    selected_feats_batch = np.expand_dims(
                        np.concatenate([selected_feats, padding], axis=0), 0
                    )
                
                infer_outputs = self.infer_session.run(
                    None,
                    {'features': selected_feats_batch}
                )
                pred_feat = infer_outputs[0]  # (infer_batch_size, C, H, W)
                pred_feat = pred_feat[:num_all_frames]
            
            # 只使用邻近帧的预测
            pred_feat_neighbor = pred_feat[:len(neighbor_ids), :, :, :]
            
            # 分批通过decoder
            all_pred_imgs = []
            for i in range(0, len(neighbor_ids), self.decoder_batch_size):
                end_idx = min(i + self.decoder_batch_size, len(neighbor_ids))
                batch_feats = pred_feat_neighbor[i:end_idx]
                
                # 填充到固定大小
                if len(batch_feats) < self.decoder_batch_size:
                    padding_needed = self.decoder_batch_size - len(batch_feats)
                    padding = np.repeat(batch_feats[-1:], padding_needed, axis=0)
                    batch_feats = np.concatenate([batch_feats, padding], axis=0)
                
                decoder_outputs = self.decoder_session.run(
                    None,
                    {'pred_features': batch_feats}
                )
                batch_pred_img = decoder_outputs[0]
                all_pred_imgs.append(batch_pred_img[:end_idx - i])
            
            pred_img = np.concatenate(all_pred_imgs, axis=0)  # (num_neighbor, 3, H, W)
            
            # 后处理
            pred_img = np.tanh(pred_img)
            pred_img = (pred_img + 1) / 2
            pred_img = np.transpose(pred_img, (0, 2, 3, 1)) * 255  # (num_neighbor, H, W, 3)
            
            # 遍历邻近帧
            for i in range(len(neighbor_ids)):
                idx = neighbor_ids[i]
                img = np.array(pred_img[i]).astype(np.uint8)
                if comp_frames[idx] is None:
                    comp_frames[idx] = img
                else:
                    # 混合以提高质量
                    comp_frames[idx] = (
                        comp_frames[idx].astype(np.float32) * 0.5 +
                        img.astype(np.float32) * 0.5
                    )
        
        return comp_frames
    
    @staticmethod
    def get_inpaint_area_by_mask(
        H: int,
        h: int,
        mask: np.ndarray
    ) -> List[Tuple[int, int]]:
        """获取字幕去除区域。
        
        改进版：扫描整个图像高度，找出所有包含mask的区域。
        
        Args:
            H: 图像高度
            h: 分割高度（每个处理块的高度）
            mask: 遮罩图像
        
        Returns:
            需要修复的区域列表，每个元素为(from_H, to_H)
        """
        inpaint_area = []
        
        # 首先找出所有包含mask的行
        row_has_mask = np.flatnonzero(np.any(mask.reshape(H, -1), axis=1))
        if not row_has_mask.size:
            return inpaint_area

        # 找出连续的mask区域段
        segments = []
        start = row_has_mask[0]
        end = row_has_mask[0]
        
        for y in row_has_mask[1:]:
            if y <= end + 1:  # 连续或相邻
                end = y
            else:  # 新的段
                segments.append((start, end + 1))
                start = y
                end = y
        segments.append((start, end + 1))  # 添加最后一段
        
        # 将每个段扩展到处理块大小，并分割成多个块
        for seg_start, seg_end in segments:
            seg_height = seg_end - seg_start
            
            if seg_height <= h:
                # 区域小于或等于一个块，居中扩展到块大小
                center = (seg_start + seg_end) // 2
                from_H = max(0, center - h // 2)
                to_H = min(H, from_H + h)
                if to_H - from_H < h:
                    from_H = max(0, to_H - h)
                
                if (from_H, to_H) not in inpaint_area:
                    inpaint_area.append((from_H, to_H))
            else:
                # 区域大于一个块，分割成多个块
                current = seg_start
                while current < seg_end:
                    from_H = current
                    to_H = min(seg_end, current + h)
                    
                    # 确保块大小为 h
                    if to_H - from_H < h:
                        from_H = max(0, to_H - h)
                    
                    if (from_H, to_H) not in inpaint_area:
                        inpaint_area.append((from_H, to_H))
                    
                    current += h
        
        # 按起始位置排序
        inpaint_area.sort(key=lambda x: x[0])
        
        return inpaint_area
    
    def inpaint_video_frames(self, frames, fps, mask_callback, *, batch_size=10, fast=False):
        """Process consecutive frames with the same mask in bounded temporal windows."""
        if not self.is_model_loaded():
            raise RuntimeError("STTN模型未加载")
        if batch_size <= 0 or fps <= 0:
            raise ValueError("批量大小和帧率必须为正数")

        previous_mask = None
        binary = None
        areas = []
        batch = []

        def repair():
            # Overlapping strips must both see the original pixels as model input.
            overlap = any(bottom > next_top for (_, bottom), (next_top, _) in zip(areas, areas[1:]))
            repaired = [frame.copy() for frame in batch] if overlap else batch
            for top, bottom in areas:
                patches = [cv2.resize(frame[top:bottom], (self.model_input_width, self.model_input_height))
                           for frame in batch]
                predictions = self.inpaint(patches, fast=fast)
                for frame, prediction in zip(repaired, predictions, strict=True):
                    patch = cv2.resize(prediction, (frame.shape[1], bottom - top)).astype(np.uint8, copy=False)
                    cv2.copyTo(cv2.cvtColor(patch, cv2.COLOR_RGB2BGR), binary[top:bottom], frame[top:bottom])
            return repaired

        for index, frame in enumerate(frames):
            h, w = frame.shape[:2]
            timestamp = getattr(frames, "timestamp", index / fps)
            mask = mask_callback(h, w, timestamp)
            if mask is not previous_mask and not np.array_equal(mask, previous_mask):
                if batch:
                    yield from repair()
                    batch = []
                binary = cv2.compare(mask if mask.ndim == 2 else mask[:, :, 0], 127, cv2.CMP_GT)
                areas = self.get_inpaint_area_by_mask(h, max(1, min(h, w * 3 // 16)), binary)
                # External callbacks may reuse and mutate a writable mask.
                previous_mask = mask.copy() if mask.flags.writeable else mask
            if not areas:
                yield frame
                continue
            batch.append(frame.copy())
            if len(batch) == batch_size:
                yield from repair()
                batch = []
        if batch:
            yield from repair()

    def process_video_streaming(
        self, video_path: str, output_path: str, mask_callback: callable, fps: float,
        progress_callback: Optional[callable] = None, batch_size: int = 10,
    ) -> bool:
        """Write a silent video for callers that manage their own encoding."""
        cap = cv2.VideoCapture(video_path)
        try:
            if not cap.isOpened():
                raise ValueError(f"无法打开视频：{video_path}")
            size = tuple(int(cap.get(p)) for p in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            writer = cv2.VideoWriter(output_path, cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
            try:
                if not writer.isOpened():
                    raise ValueError(f"无法创建视频：{output_path}")
                def frames():
                    while True:
                        ok, frame = cap.read()
                        if not ok:
                            return
                        yield frame

                count = 0
                for count, frame in enumerate(self.inpaint_video_frames(frames(), fps, mask_callback,
                                                                         batch_size=batch_size), 1):
                    writer.write(frame)
                    if progress_callback:
                        progress_callback(count, total)
                return count > 0
            finally:
                writer.release()
        finally:
            cap.release()
