# -*- coding: utf-8 -*-
"""纯 ONNX AI 换脸与五官修复核心服务（图片 / 动态图 / 流式视频 / 摄像头实时换脸）。

全链路基于现有 `onnxruntime` + `opencv-python-headless` + `numpy` + `Pillow` + `FFmpegService`，
零 PyTorch / insightface / onnx 额外依赖，100% 原创 MIT 实现：
- SCRFD (`det_10g.onnx`) 5 关键点高速人脸检测（支持帧间防抖 EMA 平滑与跳帧跟踪）
- ArcFace (`w600k_r50.onnx`) 512 维身份特征提取与源人脸特征缓存
- 纯 Python `mmap` 零拷贝 ONNX Protobuf 解析提取 `inswapper_128*.onnx` 内置 `emap` 投影矩阵
- InSwapper 128 (`inswapper_128_fp16.onnx` / `inswapper_128.onnx`) 换脸推理
- 可选 GFPGAN v1.4 (`GFPGANv1.4.onnx`) 512×512 高清五官超分重建
- LAB 肤色光照自适应匹配、解剖学羽化面罩、以及说话口型保留 (`keep_mouth`) 遮罩
"""

from __future__ import annotations

import base64
import gc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mmap
import os
import re
import secrets
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple, Union
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from utils import logger
from utils.inference_memory import InferenceMemoryGuard
from utils.onnx_helper import create_onnx_session, parse_onnx_error


def _create_fast_vision_session(
    model_or_bytes: Union[Path, bytes],
    config_service=None,
    *,
    force_cpu: bool = False,
    coreml_format: str = "MLProgram",
    coreml_units: str = "ALL",
):
    """为静态尺寸视觉模型（SCRFD / ArcFace / InSwapper / GFPGAN）创建最高吞吐的推理会话。

    关键优化：
    1. macOS Apple Silicon 下支持指定 `coreml_format` (`MLProgram` / `NeuralNetwork`) 与 `coreml_units`
       (`CPUAndNeuralEngine` 独占 38-TOPS ANE 避免与 Flutter Metal GPU 争抢 / `ALL`)，并跳过 `ModelCacheDirectory`；
    2. 强制开启 `enable_cpu_mem_arena=True` 与 `enable_mem_pattern=True`，避免逐帧系统调用分配内存；
    3. Windows / Linux 自动复用 `create_onnx_session` 的 CUDA / DirectML 配置。
    """
    import onnxruntime as ort

    use_gpu = False if force_cpu else (
        bool(config_service.get_config_value("gpu_acceleration", True)) if config_service is not None else True
    )
    payload = model_or_bytes if isinstance(model_or_bytes, (bytes, bytearray)) else str(model_or_bytes)

    if sys.platform == "darwin" and use_gpu and "CoreMLExecutionProvider" in ort.get_available_providers():
        so = ort.SessionOptions()
        so.enable_cpu_mem_arena = True
        so.enable_mem_pattern = True
        so.enable_mem_reuse = True
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.log_severity_level = 3
        providers = [
            ("CoreMLExecutionProvider", {"ModelFormat": coreml_format, "MLComputeUnits": coreml_units}),
            "CPUExecutionProvider",
        ]
        return ort.InferenceSession(payload, sess_options=so, providers=providers)

    if isinstance(model_or_bytes, (bytes, bytearray)):
        so = ort.SessionOptions()
        so.enable_cpu_mem_arena = True
        so.enable_mem_pattern = True
        so.enable_mem_reuse = True
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.log_severity_level = 3
        return ort.InferenceSession(payload, sess_options=so, providers=["CPUExecutionProvider"])

    return create_onnx_session(
        model_or_bytes,
        config_service=config_service,
        enable_memory_arena=True,
        enable_mem_pattern=True,
        enable_mem_reuse=True,
        enable_model_cache=False,
        use_gpu=False if force_cpu else None,
        allow_darwin_gpu=True,
    )

# 标准 InsightFace 112x112 5 点对齐模板：左眼、右眼、鼻尖、左嘴角、右嘴角
ARCFACE_DST_112 = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

# InSwapper 128x128 模板（ratio = 128/128 = 1.0, diff_x = 8.0）
INSWAPPER_DST_128 = ARCFACE_DST_112 + np.array([8.0, 0.0], dtype=np.float32)

# FFHQ 512x512 模板（供 GFPGAN v1.4 五官超分对齐使用）
FFHQ_DST_512 = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.19360],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    dtype=np.float32,
)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".tiff", ".tif", ".gif", ".apng"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def imread_unicode(path: Path) -> np.ndarray:
    """支持中文及特殊字符路径的 BGR 图像读取。"""
    data = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取图片文件: {path}")
    return image


def imwrite_unicode(path: Path, bgr: np.ndarray, *, ai_watermark: bool = False) -> None:
    """支持中文路径保存图像，并在 PNG/JPEG 元数据写入 AI-Generated 标识。"""
    from PIL import Image, PngImagePlugin

    out_bgr = add_ai_corner_badge(bgr) if ai_watermark else bgr
    rgb = cv2.cvtColor(out_bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = (path.suffix or ".png").lower()
    if suffix == ".png":
        meta = PngImagePlugin.PngInfo()
        meta.add_text("Software", "MTools AI FaceSwap")
        meta.add_text("Comment", "AI-Generated Media by MTools")
        pil_img.save(path, format="PNG", pnginfo=meta)
    elif suffix in {".jpg", ".jpeg", ".jfif"}:
        exif = pil_img.getexif()
        # 0x0131 = Software, 0x010E = ImageDescription
        exif[0x0131] = "MTools AI FaceSwap"
        exif[0x010E] = "AI-Generated Media by MTools"
        pil_img.save(path, format="JPEG", quality=95, exif=exif.tobytes())
    elif suffix == ".webp":
        pil_img.save(path, format="WEBP", quality=94)
    else:
        ext = suffix if suffix in {".bmp", ".tiff", ".tif"} else ".png"
        ok, buf = cv2.imencode(ext, out_bgr)
        if not ok:
            raise RuntimeError(f"编码输出图片失败: {path}")
        buf.tofile(str(path))


def add_ai_corner_badge(bgr: np.ndarray, label: str = "AI Generated") -> np.ndarray:
    """在画面右下角绘制半透明合规标识。"""
    out = bgr.copy()
    h, w = out.shape[:2]
    scale = max(0.42, min(1.1, min(h, w) / 900.0))
    thickness = max(1, int(round(scale * 1.6)))
    (tw, th), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
    pad_x = int(round(10 * scale)) + 4
    pad_y = int(round(6 * scale)) + 3
    margin = max(8, int(round(12 * scale)))
    x2 = w - margin
    y2 = h - margin
    x1 = max(0, x2 - tw - pad_x * 2)
    y1 = max(0, y2 - th - baseline - pad_y * 2)
    roi = out[y1:y2, x1:x2]
    if roi.size > 0:
        dark = np.zeros_like(roi)
        cv2.addWeighted(roi, 0.45, dark, 0.55, 0, dst=roi)
    cv2.putText(
        out,
        label,
        (x1 + pad_x, y2 - pad_y - baseline // 2),
        cv2.FONT_HERSHEY_SIMPLEX,
        scale,
        (235, 240, 245),
        thickness,
        cv2.LINE_AA,
    )
    return out


# =============================================================================
# 1. 2D Umeyama 相似变换（无反射精确最小二乘 SVD，等价于 skimage SimilarityTransform）
# =============================================================================


def umeyama_similarity_2d(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """计算从 `src` (N, 2) 到 `dst` (N, 2) 的 2×3 相似仿射变换矩阵。"""
    src64 = np.asarray(src, dtype=np.float64)
    dst64 = np.asarray(dst, dtype=np.float64)
    num = src64.shape[0]
    src_mean = src64.mean(axis=0)
    dst_mean = dst64.mean(axis=0)
    src_demean = src64 - src_mean
    dst_demean = dst64 - dst_mean

    cov = (dst_demean.T @ src_demean) / float(num)
    d = np.ones((2,), dtype=np.float64)
    if np.linalg.det(cov) < 0:
        d[1] = -1.0

    u, s, vt = np.linalg.svd(cov)
    rank = np.linalg.matrix_rank(cov)
    if rank == 0:
        return np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)
    if rank == 1:
        if np.linalg.det(u) * np.linalg.det(vt) > 0:
            rot = u @ vt
        else:
            prev = d[1]
            d[1] = -1.0
            rot = u @ np.diag(d) @ vt
            d[1] = prev
    else:
        rot = u @ np.diag(d) @ vt

    var_src = float(np.mean(np.sum(src_demean * src_demean, axis=1)))
    scale = float(np.sum(s * d) / max(var_src, 1e-12))
    trans = dst_mean - scale * (rot @ src_mean)

    mat = np.zeros((2, 3), dtype=np.float32)
    mat[:, :2] = (scale * rot).astype(np.float32)
    mat[:, 2] = trans.astype(np.float32)
    return mat


def invert_affine_2x3(mat: np.ndarray) -> np.ndarray:
    """求 2×3 仿射变换矩阵的逆矩阵。"""
    return cv2.invertAffineTransform(np.asarray(mat, dtype=np.float32))


def _paste_back_roi(
    target_bgr: np.ndarray,
    aligned_face_bgr: np.ndarray,
    aligned_mask_2d: np.ndarray,
    imat_2x3: np.ndarray,
    *,
    interp: int = cv2.INTER_CUBIC,
) -> None:
    """仅在人脸投影包围盒 ROI 内执行逆仿射回贴与混合，避免在 1080p/4K 全图上重复分配与插值。"""
    h, w = target_bgr.shape[:2]
    sh, sw = aligned_face_bgr.shape[:2]
    corners = np.array([[0.0, 0.0], [float(sw), 0.0], [float(sw), float(sh)], [0.0, float(sh)]], dtype=np.float32)
    proj = corners @ imat_2x3[:, :2].T + imat_2x3[:, 2]
    x1 = max(0, int(np.floor(proj[:, 0].min())) - 2)
    y1 = max(0, int(np.floor(proj[:, 1].min())) - 2)
    x2 = min(w, int(np.ceil(proj[:, 0].max())) + 2)
    y2 = min(h, int(np.ceil(proj[:, 1].max())) + 2)
    rw, rh = x2 - x1, y2 - y1
    if rw <= 1 or rh <= 1:
        return

    local_imat = imat_2x3.copy()
    local_imat[0, 2] -= float(x1)
    local_imat[1, 2] -= float(y1)

    warped_patch = cv2.warpAffine(aligned_face_bgr, local_imat, (rw, rh), flags=interp, borderValue=0)
    warped_mask = cv2.warpAffine(aligned_mask_2d, local_imat, (rw, rh), flags=cv2.INTER_LINEAR, borderValue=0.0)
    m_roi = np.clip(warped_mask, 0.0, 1.0)[..., None]
    dst_slice = target_bgr[y1:y2, x1:x2]
    target_bgr[y1:y2, x1:x2] = np.clip(
        warped_patch.astype(np.float32) * m_roi + dst_slice.astype(np.float32) * (1.0 - m_roi),
        0.0,
        255.0,
    ).astype(np.uint8)


# =============================================================================
# 2. 纯 Python 零依赖 ONNX Protobuf `emap` 矩阵提取器（mmap 零拷贝扫描）
# =============================================================================


def _read_varint(buf, pos: int, end: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    while pos < end:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("ONNX protobuf varint 溢出")
    raise ValueError("ONNX protobuf 意外截断")


def _skip_field(buf, pos: int, end: int, wire_type: int) -> int:
    if wire_type == 0:  # varint
        _, pos = _read_varint(buf, pos, end)
        return pos
    if wire_type == 1:  # 64-bit
        return pos + 8
    if wire_type == 2:  # length-delimited
        length, pos = _read_varint(buf, pos, end)
        return pos + length
    if wire_type == 5:  # 32-bit
        return pos + 4
    raise ValueError(f"不支持的 protobuf wire_type={wire_type}")


def _parse_tensor_512x512(buf, start: int, end: int) -> Optional[Tuple[str, np.ndarray]]:
    """解析单个 TensorProto；仅当维度恰好为 [512, 512] 时解码权重数组，否则立即跳过。"""
    dims: List[int] = []
    data_type: int = 0
    name: str = ""
    raw_span: Optional[Tuple[int, int]] = None
    float_packed_spans: List[Tuple[int, int]] = []
    float_unpacked: List[float] = []

    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 0x07

        if field_num == 1:  # dims
            if wire_type == 0:
                v, pos = _read_varint(buf, pos, end)
                dims.append(v)
            elif wire_type == 2:
                length, pos = _read_varint(buf, pos, end)
                sub_end = pos + length
                while pos < sub_end:
                    v, pos = _read_varint(buf, pos, sub_end)
                    dims.append(v)
            else:
                pos = _skip_field(buf, pos, end, wire_type)
        elif field_num == 2 and wire_type == 0:  # data_type
            data_type, pos = _read_varint(buf, pos, end)
        elif field_num == 8 and wire_type == 2:  # name
            length, pos = _read_varint(buf, pos, end)
            name = bytes(buf[pos : pos + length]).decode("utf-8", errors="replace")
            pos += length
        elif field_num == 9 and wire_type == 2:  # raw_data
            length, pos = _read_varint(buf, pos, end)
            raw_span = (pos, pos + length)
            pos += length
        elif field_num == 4:  # float_data
            if wire_type == 2:
                length, pos = _read_varint(buf, pos, end)
                float_packed_spans.append((pos, pos + length))
                pos += length
            elif wire_type == 5:
                float_unpacked.append(struct.unpack_from("<f", buf, pos)[0])
                pos += 4
            else:
                pos = _skip_field(buf, pos, end, wire_type)
        else:
            pos = _skip_field(buf, pos, end, wire_type)

    if dims != [512, 512]:
        return None

    total = 512 * 512
    # ONNX TensorProto.DataType: 1 = FLOAT, 10 = FLOAT16, 11 = DOUBLE
    if raw_span is not None:
        r0, r1 = raw_span
        raw_bytes = bytes(buf[r0:r1])
        if data_type == 1 and len(raw_bytes) == total * 4:
            arr = np.frombuffer(raw_bytes, dtype="<f4").astype(np.float32, copy=True)
            return name, arr.reshape(512, 512)
        if data_type == 10 and len(raw_bytes) == total * 2:
            arr = np.frombuffer(raw_bytes, dtype="<f2").astype(np.float32, copy=True)
            return name, arr.reshape(512, 512)
        if data_type == 11 and len(raw_bytes) == total * 8:
            arr = np.frombuffer(raw_bytes, dtype="<f8").astype(np.float32, copy=True)
            return name, arr.reshape(512, 512)

    if float_packed_spans:
        chunks = [np.frombuffer(bytes(buf[s0:s1]), dtype="<f4") for s0, s1 in float_packed_spans]
        arr = np.concatenate(chunks).astype(np.float32, copy=True)
        if arr.size == total:
            return name, arr.reshape(512, 512)

    if len(float_unpacked) == total:
        return name, np.asarray(float_unpacked, dtype=np.float32).reshape(512, 512)

    return None


def extract_inswapper_emap(onnx_path: Path) -> np.ndarray:
    """无需安装 `onnx` 库，直接从 `inswapper_128*.onnx` 提取 `[512, 512]` `emap` 矩阵。

    InsightFace 将 `emap` 存放在 `ModelProto.graph.initializer[-1]`（名称通常为 `emap` 或末尾 512×512 张量）。
    若存在显式命名为 `emap` 的张量则优先采用，否则取最后一个 `[512, 512]` initializer。
    """
    last_candidate: Optional[np.ndarray] = None
    named_candidate: Optional[np.ndarray] = None

    with Path(onnx_path).open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        if size <= 0:
            raise ValueError(f"空的 ONNX 模型文件: {onnx_path}")
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            pos = 0
            while pos < size:
                tag, pos = _read_varint(mm, pos, size)
                field_num = tag >> 3
                wire_type = tag & 0x07
                if field_num == 7 and wire_type == 2:  # ModelProto.graph
                    graph_len, pos = _read_varint(mm, pos, size)
                    graph_end = pos + graph_len
                    gpos = pos
                    while gpos < graph_end:
                        gtag, gpos = _read_varint(mm, gpos, graph_end)
                        gfield = gtag >> 3
                        gwire = gtag & 0x07
                        if gfield == 5 and gwire == 2:  # GraphProto.initializer
                            tlen, gpos = _read_varint(mm, gpos, graph_end)
                            parsed = _parse_tensor_512x512(mm, gpos, gpos + tlen)
                            if parsed is not None:
                                tname, arr = parsed
                                last_candidate = arr
                                if "emap" in tname.lower():
                                    named_candidate = arr
                            gpos += tlen
                        else:
                            gpos = _skip_field(mm, gpos, graph_end, gwire)
                    pos = graph_end
                else:
                    pos = _skip_field(mm, pos, size, wire_type)

    chosen = named_candidate if named_candidate is not None else last_candidate
    if chosen is None:
        raise RuntimeError(f"未能从模型 {onnx_path.name} 中解析出 512×512 emap 投影矩阵")
    return chosen


def _encode_pb_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _upcast_fp16_onnx_to_fp32_bytes(onnx_bytes: bytes) -> Optional[bytes]:
    """零依赖消除 `inswapper_128_fp16.onnx` 内置的 78 个 `FP16 ↔ FP32` 乒乓 `Cast` 节点。

    根因：`inswapper_128_fp16.onnx` 在每层 AdaIN (`ReduceMean`/`Sub`/`Sqrt`/`Div`) 前后插入了 78 个
    `Cast(FP16 -> FP32 -> FP16)`，导致 Apple Silicon CoreML 在 ANE 与 CPU 间每帧往返同步 24 次（~172ms）。
    将图权重与算子统一还原为同构静态 `FLOAT32` 后交给 CoreML `NeuralNetwork (ALL)`，CoreML 编译器会整图原生
    下沉至 Apple Neural Engine FP16 执行，单次推理稳定降至 ~95ms（提速 ~80%，数值误差 < 0.006）。
    若输入本就是 FP32 模型则返回 `None` 跳过转换。
    """
    has_fp16 = False
    pos, size = 0, len(onnx_bytes)
    while pos < size and not has_fp16:
        tag, pos = _read_varint(onnx_bytes, pos, size)
        fn, wt = tag >> 3, tag & 7
        if fn == 7 and wt == 2:
            glen, pos = _read_varint(onnx_bytes, pos, size)
            gend = pos + glen
            gpos = pos
            while gpos < gend:
                gtag, gpos = _read_varint(onnx_bytes, gpos, gend)
                gfn, gwt = gtag >> 3, gtag & 7
                if gfn == 5 and gwt == 2:
                    tlen, gpos = _read_varint(onnx_bytes, gpos, gend)
                    tend = gpos + tlen
                    tpos = gpos
                    while tpos < tend:
                        ttag, tpos = _read_varint(onnx_bytes, tpos, tend)
                        if (ttag >> 3) == 2 and (ttag & 7) == 0:
                            dt, tpos = _read_varint(onnx_bytes, tpos, tend)
                            if dt == 10:
                                has_fp16 = True
                                break
                        else:
                            tpos = _skip_field(onnx_bytes, tpos, tend, ttag & 7)
                    gpos = tend
                    if has_fp16:
                        break
                else:
                    gpos = _skip_field(onnx_bytes, gpos, gend, gwt)
            pos = gend
        else:
            pos = _skip_field(onnx_bytes, pos, size, wt)

    if not has_fp16:
        return None

    def _conv_tensor(buf: bytes) -> bytes:
        fields = []
        dtype = None
        raw_bytes = None
        p, e = 0, len(buf)
        while p < e:
            ts = p
            t, p = _read_varint(buf, p, e)
            f_n, w_t = t >> 3, t & 7
            if f_n == 2 and w_t == 0:
                dtype, p = _read_varint(buf, p, e)
                fields.append((f_n, w_t, buf[ts:p]))
            elif f_n == 9 and w_t == 2:
                ln, p = _read_varint(buf, p, e)
                raw_bytes = buf[p : p + ln]
                p += ln
                fields.append((f_n, w_t, buf[ts:p]))
            else:
                p = _skip_field(buf, p, e, w_t)
                fields.append((f_n, w_t, buf[ts:p]))
        if dtype != 10:
            return buf
        out = bytearray()
        for f_n, w_t, orig in fields:
            if f_n == 2 and w_t == 0:
                out += _encode_pb_varint((2 << 3) | 0) + _encode_pb_varint(1)
            elif f_n == 9 and w_t == 2 and raw_bytes is not None:
                rb = np.frombuffer(raw_bytes, dtype="<f2").astype("<f4").tobytes()
                out += _encode_pb_varint((9 << 3) | 2) + _encode_pb_varint(len(rb)) + rb
            else:
                out += orig
        return bytes(out)

    def _conv_vi(buf: bytes) -> bytes:
        out, p, e = bytearray(), 0, len(buf)
        while p < e:
            ts = p
            t, p = _read_varint(buf, p, e)
            f_n, w_t = t >> 3, t & 7
            if f_n == 2 and w_t == 2:
                ln, p = _read_varint(buf, p, e)
                tb = buf[p : p + ln]
                p += ln
                tout, tp, te = bytearray(), 0, len(tb)
                while tp < te:
                    tts = tp
                    tt, tp = _read_varint(tb, tp, te)
                    tfn, twt = tt >> 3, tt & 7
                    if tfn == 1 and twt == 2:
                        sln, tp = _read_varint(tb, tp, te)
                        sb = tb[tp : tp + sln]
                        tp += sln
                        sout, sp, se = bytearray(), 0, len(sb)
                        while sp < se:
                            sts = sp
                            st, sp = _read_varint(sb, sp, se)
                            sfn, swt = st >> 3, st & 7
                            if sfn == 1 and swt == 0:
                                et, sp = _read_varint(sb, sp, se)
                                sout += _encode_pb_varint((1 << 3) | 0) + _encode_pb_varint(1 if et == 10 else et)
                            else:
                                sp = _skip_field(sb, sp, se, swt)
                                sout += sb[sts:sp]
                        tout += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(sout)) + sout
                    else:
                        tp = _skip_field(tb, tp, te, twt)
                        tout += tb[tts:tp]
                out += _encode_pb_varint((2 << 3) | 2) + _encode_pb_varint(len(tout)) + tout
            else:
                p = _skip_field(buf, p, e, w_t)
                out += buf[ts:p]
        return bytes(out)

    def _conv_node(nb: bytes) -> bytes:
        op, p0, e0 = "", 0, len(nb)
        while p0 < e0:
            nt, p0 = _read_varint(nb, p0, e0)
            if (nt >> 3) == 4 and (nt & 7) == 2:
                l2, p0 = _read_varint(nb, p0, e0)
                op = nb[p0 : p0 + l2].decode("utf-8", errors="replace")
                p0 += l2
            else:
                p0 = _skip_field(nb, p0, e0, nt & 7)
        out, p0 = bytearray(), 0
        while p0 < e0:
            ts = p0
            nt, p0 = _read_varint(nb, p0, e0)
            nfn, nwt = nt >> 3, nt & 7
            if nfn == 5 and nwt == 2:
                l2, p0 = _read_varint(nb, p0, e0)
                ab = nb[p0 : p0 + l2]
                p0 += l2
                afields, aname, ap, ae = [], "", 0, len(ab)
                while ap < ae:
                    ats = ap
                    at, ap = _read_varint(ab, ap, ae)
                    afn, awt = at >> 3, at & 7
                    if afn == 1 and awt == 2:
                        al, ap = _read_varint(ab, ap, ae)
                        aname = ab[ap : ap + al].decode("utf-8", errors="replace")
                        ap += al
                        afields.append((afn, awt, aname, ab[ats:ap]))
                    elif afn == 3 and awt == 0:
                        iv, ap = _read_varint(ab, ap, ae)
                        afields.append((afn, awt, iv, ab[ats:ap]))
                    elif afn == 5 and awt == 2:
                        al, ap = _read_varint(ab, ap, ae)
                        tv = ab[ap : ap + al]
                        ap += al
                        afields.append((afn, awt, tv, ab[ats:ap]))
                    else:
                        ap = _skip_field(ab, ap, ae, awt)
                        afields.append((afn, awt, None, ab[ats:ap]))
                aout = bytearray()
                for afn, awt, val, orig in afields:
                    if op == "Cast" and aname == "to" and afn == 3 and awt == 0 and val == 10:
                        aout += _encode_pb_varint((3 << 3) | 0) + _encode_pb_varint(1)
                    elif afn == 5 and awt == 2 and val is not None:
                        tp = _conv_tensor(val)
                        aout += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(tp)) + tp
                    else:
                        aout += orig
                out += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(aout)) + aout
            else:
                p0 = _skip_field(nb, p0, e0, nwt)
                out += nb[ts:p0]
        return bytes(out)

    out_m, pos = bytearray(), 0
    while pos < size:
        ts = pos
        tag, pos = _read_varint(onnx_bytes, pos, size)
        fn, wt = tag >> 3, tag & 7
        if fn == 7 and wt == 2:
            glen, pos = _read_varint(onnx_bytes, pos, size)
            gend = pos + glen
            out_g, gpos = bytearray(), pos
            while gpos < gend:
                gts = gpos
                gtag, gpos = _read_varint(onnx_bytes, gpos, gend)
                gfn, gwt = gtag >> 3, gtag & 7
                if gfn == 1 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    nb = _conv_node(onnx_bytes[gpos : gpos + ln])
                    gpos += ln
                    out_g += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(nb)) + nb
                elif gfn == 5 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    tb = _conv_tensor(onnx_bytes[gpos : gpos + ln])
                    gpos += ln
                    out_g += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(tb)) + tb
                elif gfn in (11, 12, 13) and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    if gfn == 13:
                        gpos += ln
                        continue
                    vb = _conv_vi(onnx_bytes[gpos : gpos + ln])
                    gpos += ln
                    out_g += _encode_pb_varint((gfn << 3) | 2) + _encode_pb_varint(len(vb)) + vb
                else:
                    gpos = _skip_field(onnx_bytes, gpos, gend, gwt)
                    out_g += onnx_bytes[gts:gpos]
            out_m += _encode_pb_varint((7 << 3) | 2) + _encode_pb_varint(len(out_g)) + out_g
            pos = gend
        else:
            pos = _skip_field(onnx_bytes, pos, size, wt)
            out_m += onnx_bytes[ts:pos]
    return bytes(out_m)


def _compile_ane_fused_inswapper_fp16(onnx_bytes: bytes) -> Optional[bytes]:
    """为 Apple Silicon Neural Engine (ANE) 无损整图硬件加速编译 `inswapper_128_fp16.onnx`。

    核心原理：
    1. 官方 `inswapper_128_fp16.onnx` 包含 14 个 `Pad(mode='reflect')` 与 78 个 `FP16 ↔ FP32` `Cast` 节点；
       CoreML `MLProgram` ANE 不支持 1024 通道 `ReflectionPad`，导致每帧在 ANE 与 CPU 间 28 次往返搬运（耗时 170~270ms）；
       而若简单改写为 `Conv` 零填充（ZeroPad），12 层连续卷积 + AdaIN 会把零边界振铃放大为面部边缘噪点（边缘误差达 49.7/255）。
    2. 将全部 14 个 `Pad(mode='reflect')` 等价展开为 ANE 原生硬件支持的 `Slice + Concat` 精确镜像反射
       （12 处 `32×32, pad=1` 镜像行/列 `1` 与 `30`；2 处 `128×128, pad=3` 逆序镜像行/列 `3..1` 与 `126..124`），
       并统一内部 `Cast` 为原生 `FLOAT16`，既实现数学 100% 等价无损反射（边缘 MAE 仅 0.11/255，彻底消除边缘噪点），
       又让全图 100% 驻留 Apple M 系列独立 ANE 神经网络引擎（`MLProgram` + `CPUAndNeuralEngine`，单帧 ~31.7ms，零 Metal GPU 抢占）。
    若输入并非 FP16 模型则返回 `None`。
    """
    keep_fp32_casts = {
        "graph_output_cast0",
        "Resize_589_input_cast1",
        "Resize_589_input_cast2",
        "Resize_593_input_cast1",
        "Resize_593_input_cast2",
    }
    has_fp16 = False
    pos, size = 0, len(onnx_bytes)
    while pos < size:
        tag, pos = _read_varint(onnx_bytes, pos, size)
        fn, wt = tag >> 3, tag & 7
        if fn == 7 and wt == 2:
            glen, pos = _read_varint(onnx_bytes, pos, size)
            gend = pos + glen
            gpos = pos
            while gpos < gend:
                gtag, gpos = _read_varint(onnx_bytes, gpos, gend)
                gfn, gwt = gtag >> 3, gtag & 7
                if gfn == 5 and gwt == 2 and not has_fp16:
                    tlen, gpos = _read_varint(onnx_bytes, gpos, gend)
                    tend = gpos + tlen
                    tpos = gpos
                    while tpos < tend:
                        ttag, tpos = _read_varint(onnx_bytes, tpos, tend)
                        if (ttag >> 3) == 2 and (ttag & 7) == 0:
                            dt, tpos = _read_varint(onnx_bytes, tpos, tend)
                            if dt == 10:
                                has_fp16 = True
                                break
                        else:
                            tpos = _skip_field(onnx_bytes, tpos, tend, ttag & 7)
                    gpos = tend
                else:
                    gpos = _skip_field(onnx_bytes, gpos, gend, gwt)
            pos = gend
        else:
            pos = _skip_field(onnx_bytes, pos, size, wt)

    if not has_fp16:
        return None

    def _make_i64_tensor(name: str, vals: List[int]) -> bytes:
        arr = np.asarray(vals, dtype="<i8")
        body = bytearray()
        body += _encode_pb_varint((1 << 3) | 0) + _encode_pb_varint(len(vals))
        body += _encode_pb_varint((2 << 3) | 0) + _encode_pb_varint(7)  # TensorProto.INT64
        nb_name = name.encode("utf-8")
        body += _encode_pb_varint((8 << 3) | 2) + _encode_pb_varint(len(nb_name)) + nb_name
        rb = arr.tobytes()
        body += _encode_pb_varint((9 << 3) | 2) + _encode_pb_varint(len(rb)) + rb
        return bytes(body)

    def _make_node(
        op_type: str,
        node_name: str,
        inputs: List[str],
        outputs: List[str],
        axis: Optional[int] = None,
    ) -> bytes:
        body = bytearray()
        for x in inputs:
            xb = x.encode("utf-8")
            body += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(xb)) + xb
        for x in outputs:
            xb = x.encode("utf-8")
            body += _encode_pb_varint((2 << 3) | 2) + _encode_pb_varint(len(xb)) + xb
        nb_name = node_name.encode("utf-8")
        body += _encode_pb_varint((3 << 3) | 2) + _encode_pb_varint(len(nb_name)) + nb_name
        ob = op_type.encode("utf-8")
        body += _encode_pb_varint((4 << 3) | 2) + _encode_pb_varint(len(ob)) + ob
        if axis is not None:
            ab = bytearray()
            ab += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(4) + b"axis"
            ab += _encode_pb_varint((20 << 3) | 0) + _encode_pb_varint(2)  # AttributeProto.INT
            ab += _encode_pb_varint((3 << 3) | 0) + _encode_pb_varint(axis)
            body += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(ab)) + ab
        return bytes(body)

    extra_initializers = [
        _make_i64_tensor("__ane_ax2", [2]),
        _make_i64_tensor("__ane_ax3", [3]),
        _make_i64_tensor("__ane_step_neg1", [-1]),
        # H/W = 32, pad = 1: top = row/col 1, bottom = row/col 30
        _make_i64_tensor("__ane_s1", [1]),
        _make_i64_tensor("__ane_s2", [2]),
        _make_i64_tensor("__ane_s30", [30]),
        _make_i64_tensor("__ane_s31", [31]),
        # H/W = 128, pad = 3: top = [3, 2, 1] (3:0:-1), bottom = [126, 125, 124] (126:123:-1)
        _make_i64_tensor("__ane_s3", [3]),
        _make_i64_tensor("__ane_s0", [0]),
        _make_i64_tensor("__ane_s126", [126]),
        _make_i64_tensor("__ane_s123", [123]),
    ]

    out_m, pos, pidx = bytearray(), 0, 0
    while pos < size:
        ts = pos
        tag, pos = _read_varint(onnx_bytes, pos, size)
        fn, wt = tag >> 3, tag & 7
        if fn == 7 and wt == 2:
            glen, pos = _read_varint(onnx_bytes, pos, size)
            gend = pos + glen
            out_g, gpos = bytearray(), pos
            while gpos < gend:
                gts = gpos
                gtag, gpos = _read_varint(onnx_bytes, gpos, gend)
                gfn, gwt = gtag >> 3, gtag & 7
                if gfn == 1 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    nb = onnx_bytes[gpos : gpos + ln]
                    gpos += ln
                    ins, outs, op, nm, p, e = [], [], "", "", 0, len(nb)
                    while p < e:
                        t, p = _read_varint(nb, p, e)
                        f_n, w_t = t >> 3, t & 7
                        if f_n == 1 and w_t == 2:
                            l2, p = _read_varint(nb, p, e)
                            ins.append(nb[p : p + l2].decode("utf-8", errors="replace"))
                            p += l2
                        elif f_n == 2 and w_t == 2:
                            l2, p = _read_varint(nb, p, e)
                            outs.append(nb[p : p + l2].decode("utf-8", errors="replace"))
                            p += l2
                        elif f_n == 3 and w_t == 2:
                            l2, p = _read_varint(nb, p, e)
                            nm = nb[p : p + l2].decode("utf-8", errors="replace")
                            p += l2
                        elif f_n == 4 and w_t == 2:
                            l2, p = _read_varint(nb, p, e)
                            op = nb[p : p + l2].decode("utf-8", errors="replace")
                            p += l2
                        else:
                            p = _skip_field(nb, p, e, w_t)

                    if op == "Pad" and len(ins) >= 2 and outs and ins[1] in ("onnx::Pad_157", "onnx::Pad_122"):
                        is_32 = ins[1] == "onnx::Pad_157"
                        x_in, y_out = ins[0], outs[0]
                        pidx += 1
                        t2 = f"__ane_t2_{pidx}"
                        b2 = f"__ane_b2_{pidx}"
                        hcat = f"__ane_hc_{pidx}"
                        l3 = f"__ane_l3_{pidx}"
                        r3 = f"__ane_r3_{pidx}"
                        if is_32:
                            repl_nodes = [
                                _make_node("Slice", f"__ane_slt_{pidx}", [x_in, "__ane_s1", "__ane_s2", "__ane_ax2"], [t2]),
                                _make_node("Slice", f"__ane_slb_{pidx}", [x_in, "__ane_s30", "__ane_s31", "__ane_ax2"], [b2]),
                                _make_node("Concat", f"__ane_cch_{pidx}", [t2, x_in, b2], [hcat], axis=2),
                                _make_node("Slice", f"__ane_sll_{pidx}", [hcat, "__ane_s1", "__ane_s2", "__ane_ax3"], [l3]),
                                _make_node("Slice", f"__ane_slr_{pidx}", [hcat, "__ane_s30", "__ane_s31", "__ane_ax3"], [r3]),
                                _make_node("Concat", f"__ane_ccw_{pidx}", [l3, hcat, r3], [y_out], axis=3),
                            ]
                        else:
                            repl_nodes = [
                                _make_node("Slice", f"__ane_slt_{pidx}", [x_in, "__ane_s3", "__ane_s0", "__ane_ax2", "__ane_step_neg1"], [t2]),
                                _make_node("Slice", f"__ane_slb_{pidx}", [x_in, "__ane_s126", "__ane_s123", "__ane_ax2", "__ane_step_neg1"], [b2]),
                                _make_node("Concat", f"__ane_cch_{pidx}", [t2, x_in, b2], [hcat], axis=2),
                                _make_node("Slice", f"__ane_sll_{pidx}", [hcat, "__ane_s3", "__ane_s0", "__ane_ax3", "__ane_step_neg1"], [l3]),
                                _make_node("Slice", f"__ane_slr_{pidx}", [hcat, "__ane_s126", "__ane_s123", "__ane_ax3", "__ane_step_neg1"], [r3]),
                                _make_node("Concat", f"__ane_ccw_{pidx}", [l3, hcat, r3], [y_out], axis=3),
                            ]
                        for rn in repl_nodes:
                            out_g += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(rn)) + rn
                        continue

                    if op == "Cast" and nm not in keep_fp32_casts:
                        nout, p = bytearray(), 0
                        while p < e:
                            nts = p
                            nt, p = _read_varint(nb, p, e)
                            if (nt >> 3) == 5 and (nt & 7) == 2:
                                l2, p = _read_varint(nb, p, e)
                                ab = nb[p : p + l2]
                                p += l2
                                aout, ap, ae = bytearray(), 0, len(ab)
                                while ap < ae:
                                    ats = ap
                                    at, ap = _read_varint(ab, ap, ae)
                                    if (at >> 3) == 3 and (at & 7) == 0:
                                        _, ap = _read_varint(ab, ap, ae)
                                        aout += _encode_pb_varint((3 << 3) | 0) + _encode_pb_varint(10)
                                    else:
                                        ap = _skip_field(ab, ap, ae, at & 7)
                                        aout += ab[ats:ap]
                                nout += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(aout)) + aout
                            else:
                                p = _skip_field(nb, p, e, nt & 7)
                                nout += nb[nts:p]
                        nb = bytes(nout)
                    out_g += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(nb)) + nb
                elif gfn == 13 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    gpos += ln
                else:
                    gpos = _skip_field(onnx_bytes, gpos, gend, gwt)
                    out_g += onnx_bytes[gts:gpos]
            if pidx > 0:
                for tp in extra_initializers:
                    out_g += _encode_pb_varint((5 << 3) | 2) + _encode_pb_varint(len(tp)) + tp
            out_m += _encode_pb_varint((7 << 3) | 2) + _encode_pb_varint(len(out_g)) + out_g
            pos = gend
        else:
            pos = _skip_field(onnx_bytes, pos, size, wt)
            out_m += onnx_bytes[ts:pos]
    return bytes(out_m)


def _make_static_640_scrfd_onnx_bytes(onnx_bytes: bytes) -> bytes:
    """将 `det_10g.onnx` 的动态 `[1,3,?,?]` 输入静态锁定为全精度 `[1,3,640,640]`（与原模型输出维度一致），
    零精度损失让 CoreML ANE 整图编译执行（单次 640×640 全精度检测从 40.9ms 降至 6.5ms）。"""

    def _fix_input_vi(vb: bytes) -> bytes:
        out, p, e = bytearray(), 0, len(vb)
        while p < e:
            ts = p
            tag, p = _read_varint(vb, p, e)
            fn, wt = tag >> 3, tag & 7
            if fn == 2 and wt == 2:
                ln, p = _read_varint(vb, p, e)
                tb = vb[p : p + ln]
                p += ln
                tout, tp, te = bytearray(), 0, len(tb)
                while tp < te:
                    tts = tp
                    ttag, tp = _read_varint(tb, tp, te)
                    tfn, twt = ttag >> 3, ttag & 7
                    if tfn == 1 and twt == 2:
                        sln, tp = _read_varint(tb, tp, te)
                        sb = tb[tp : tp + sln]
                        tp += sln
                        sout, sp, se = bytearray(), 0, len(sb)
                        while sp < se:
                            sts = sp
                            stag, sp = _read_varint(sb, sp, se)
                            sfn, swt = stag >> 3, stag & 7
                            if sfn == 2 and swt == 2:
                                shln, sp = _read_varint(sb, sp, se)
                                sp += shln
                                shout = bytearray()
                                for dv in (1, 3, 640, 640):
                                    dmsg = _encode_pb_varint((1 << 3) | 0) + _encode_pb_varint(dv)
                                    shout += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(dmsg)) + dmsg
                                sout += _encode_pb_varint((2 << 3) | 2) + _encode_pb_varint(len(shout)) + shout
                            else:
                                sp = _skip_field(sb, sp, se, swt)
                                sout += sb[sts:sp]
                        tout += _encode_pb_varint((1 << 3) | 2) + _encode_pb_varint(len(sout)) + sout
                    else:
                        tp = _skip_field(tb, tp, te, twt)
                        tout += tb[tts:tp]
                out += _encode_pb_varint((2 << 3) | 2) + _encode_pb_varint(len(tout)) + tout
            else:
                p = _skip_field(vb, p, e, wt)
                out += vb[ts:p]
        return bytes(out)

    out_m, pos, size = bytearray(), 0, len(onnx_bytes)
    while pos < size:
        ts = pos
        tag, pos = _read_varint(onnx_bytes, pos, size)
        fn, wt = tag >> 3, tag & 7
        if fn == 7 and wt == 2:
            glen, pos = _read_varint(onnx_bytes, pos, size)
            gend = pos + glen
            out_g, gpos = bytearray(), pos
            while gpos < gend:
                gts = gpos
                gtag, gpos = _read_varint(onnx_bytes, gpos, gend)
                gfn, gwt = gtag >> 3, gtag & 7
                if gfn == 11 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    vb = _fix_input_vi(onnx_bytes[gpos : gpos + ln])
                    gpos += ln
                    out_g += _encode_pb_varint((11 << 3) | 2) + _encode_pb_varint(len(vb)) + vb
                elif gfn == 13 and gwt == 2:
                    ln, gpos = _read_varint(onnx_bytes, gpos, gend)
                    gpos += ln
                else:
                    gpos = _skip_field(onnx_bytes, gpos, gend, gwt)
                    out_g += onnx_bytes[gts:gpos]
            out_m += _encode_pb_varint((7 << 3) | 2) + _encode_pb_varint(len(out_g)) + out_g
            pos = gend
        else:
            pos = _skip_field(onnx_bytes, pos, size, wt)
            out_m += onnx_bytes[ts:pos]
    return bytes(out_m)


# =============================================================================
# 3. 检测数据结构、SCRFD 5 关键点检测器与帧间防抖跟踪器
# =============================================================================


@dataclass
class DetectedFace:
    """检测到的人脸框、5 关键点与可选 512 维身份特征。"""

    bbox: np.ndarray  # [x1, y1, x2, y2] float32
    kps: np.ndarray  # (5, 2) float32: 左眼、右眼、鼻尖、左嘴角、右嘴角
    score: float
    embedding: Optional[np.ndarray] = None  # L2 归一化后的 512 维特征

    @property
    def area(self) -> float:
        w = max(0.0, float(self.bbox[2] - self.bbox[0]))
        h = max(0.0, float(self.bbox[3] - self.bbox[1]))
        return w * h

    @property
    def center_x(self) -> float:
        return 0.5 * float(self.bbox[0] + self.bbox[2])


def _nms_boxes(dets: np.ndarray, thresh: float) -> List[int]:
    if len(dets) == 0:
        return []
    x1, y1, x2, y2, scores = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = np.maximum(0.0, x2 - x1 + 1.0) * np.maximum(0.0, y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep: List[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1.0)
        h = np.maximum(0.0, yy2 - yy1 + 1.0)
        inter = w * h
        ovr = inter / np.maximum(areas[i] + areas[order[1:]] - inter, 1e-9)
        inds = np.where(ovr <= thresh)[0]
        order = order[inds + 1]
    return keep


class SCRFDDetector:
    """基于 `det_10g.onnx` 的高速 5 关键点人脸检测器。"""

    STRIDES = (8, 16, 32)
    NUM_ANCHORS = 2

    def __init__(
        self,
        model_path: Path,
        config_service=None,
        input_size: Tuple[int, int] = (640, 640),
        det_thresh: float = 0.5,
        nms_thresh: float = 0.4,
    ) -> None:
        self.model_path = Path(model_path)
        self.config_service = config_service
        self.input_size = input_size
        self.det_thresh = det_thresh
        self.nms_thresh = nms_thresh
        self._anchor_cache: dict[Tuple[int, int, int], np.ndarray] = {}
        self.fast_sess = None
        use_gpu_cfg = (
            bool(config_service.get_config_value("gpu_acceleration", True)) if config_service is not None else True
        )
        sess_created = False
        if sys.platform == "darwin" and use_gpu_cfg and input_size == (640, 640):
            try:
                det640 = _make_static_640_scrfd_onnx_bytes(self.model_path.read_bytes())
                self.sess = _create_fast_vision_session(
                    det640,
                    config_service=config_service,
                    coreml_format="NeuralNetwork",
                )
                sess_created = True
            except Exception as exc:
                logger.debug("构建 640x640 静态 CoreML ANE 检测会话回退默认加载: %s", exc)
        if not sess_created:
            self.sess = _create_fast_vision_session(self.model_path, config_service=config_service)

        self.input_name = self.sess.get_inputs()[0].name
        self.output_names = [o.name for o in self.sess.get_outputs()]
        self.using_gpu = self.sess.get_providers()[0] != "CPUExecutionProvider"

    def _run_with_oom_fallback(self, blob: np.ndarray) -> Sequence[np.ndarray]:
        try:
            return self.sess.run(self.output_names, {self.input_name: blob})
        except Exception as exc:
            if parse_onnx_error(exc)["type"] == "gpu_memory" and self.using_gpu:
                logger.warning("SCRFD 人脸检测显存不足，自动回退 CPU 继续运行")
                self.sess = None
                gc.collect()
                self.sess = _create_fast_vision_session(
                    self.model_path,
                    config_service=self.config_service,
                    force_cpu=True,
                )
                self.using_gpu = False
                return self.sess.run(self.output_names, {self.input_name: blob})
            raise

    def _anchors(self, height: int, width: int, stride: int) -> np.ndarray:
        key = (height, width, stride)
        cached = self._anchor_cache.get(key)
        if cached is not None:
            return cached
        centers = np.stack(np.mgrid[:height, :width][::-1], axis=-1).astype(np.float32) * float(stride)
        centers = np.stack([centers] * self.NUM_ANCHORS, axis=2).reshape(-1, 2)
        self._anchor_cache[key] = centers
        return centers

    def detect(
        self,
        bgr: np.ndarray,
        *,
        det_thresh: Optional[float] = None,
        input_size: Optional[Tuple[int, int]] = None,
    ) -> List[DetectedFace]:
        thresh = float(self.det_thresh if det_thresh is None else det_thresh)
        in_w, in_h = input_size or self.input_size
        orig_h, orig_w = bgr.shape[:2]
        if orig_h <= 0 or orig_w <= 0:
            return []

        im_ratio = float(orig_h) / float(orig_w)
        model_ratio = float(in_h) / float(in_w)
        if im_ratio > model_ratio:
            new_h = in_h
            new_w = max(1, int(new_h / im_ratio))
        else:
            new_w = in_w
            new_h = max(1, int(new_w * im_ratio))

        det_scale = float(new_h) / float(orig_h)
        resized = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[:new_h, :new_w, :] = resized

        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32)
        blob = ((rgb - 127.5) / 128.0).transpose(2, 0, 1)[None]
        blob = np.ascontiguousarray(blob, dtype=np.float32)

        net_outs = self._run_with_oom_fallback(blob)
        fmc = len(self.STRIDES)

        scores_list: List[np.ndarray] = []
        bboxes_list: List[np.ndarray] = []
        kps_list: List[np.ndarray] = []

        for idx, stride in enumerate(self.STRIDES):
            scores = np.asarray(net_outs[idx], dtype=np.float32).reshape(-1)
            bbox_preds = np.asarray(net_outs[idx + fmc], dtype=np.float32).reshape(-1, 4) * float(stride)
            kps_preds = np.asarray(net_outs[idx + fmc * 2], dtype=np.float32).reshape(-1, 10) * float(stride)

            pos_inds = np.where(scores >= thresh)[0]
            if pos_inds.size == 0:
                continue

            feat_h = in_h // stride
            feat_w = in_w // stride
            anchors = self._anchors(feat_h, feat_w, stride)[pos_inds]
            sel_scores = scores[pos_inds]
            sel_bbox = bbox_preds[pos_inds]
            sel_kps = kps_preds[pos_inds]

            x1 = anchors[:, 0] - sel_bbox[:, 0]
            y1 = anchors[:, 1] - sel_bbox[:, 1]
            x2 = anchors[:, 0] + sel_bbox[:, 2]
            y2 = anchors[:, 1] + sel_bbox[:, 3]
            bboxes = np.stack([x1, y1, x2, y2], axis=-1)

            kps = np.empty_like(sel_kps)
            kps[:, 0::2] = anchors[:, 0:1] + sel_kps[:, 0::2]
            kps[:, 1::2] = anchors[:, 1:2] + sel_kps[:, 1::2]

            scores_list.append(sel_scores)
            bboxes_list.append(bboxes)
            kps_list.append(kps)

        if not scores_list:
            return []

        all_scores = np.concatenate(scores_list, axis=0)
        all_bboxes = np.concatenate(bboxes_list, axis=0) / det_scale
        all_kps = np.concatenate(kps_list, axis=0) / det_scale

        # 裁剪边界到原图范围（关键点保留精确亚像素位置以防侧脸截断变形）
        all_bboxes[:, 0::2] = np.clip(all_bboxes[:, 0::2], 0.0, float(orig_w))
        all_bboxes[:, 1::2] = np.clip(all_bboxes[:, 1::2], 0.0, float(orig_h))

        order = all_scores.argsort()[::-1]
        pre_det = np.hstack([all_bboxes, all_scores[:, None]])[order]
        ordered_kps = all_kps[order]
        keep = _nms_boxes(pre_det, self.nms_thresh)

        faces: List[DetectedFace] = []
        for k in keep:
            faces.append(
                DetectedFace(
                    bbox=pre_det[k, :4].astype(np.float32, copy=True),
                    kps=ordered_kps[k].reshape(5, 2).astype(np.float32, copy=True),
                    score=float(pre_det[k, 4]),
                )
            )
        return faces


@dataclass
class FaceTrackState:
    """视频与摄像头模式的帧间人脸防抖平滑、LK 光流关键点追踪与跳帧检测状态。"""

    detect_interval: int = 2
    ema_min_alpha: float = 0.45
    frame_index: int = 0
    prev_faces: List[DetectedFace] = field(default_factory=list)
    prev_gray_small: Optional[np.ndarray] = None
    prev_scale: float = 1.0

    def reset(self) -> None:
        self.frame_index = 0
        self.prev_faces.clear()
        self.prev_gray_small = None
        self.prev_scale = 1.0


# =============================================================================
# 4. 面部自然融合遮罩、口型保留遮罩与 LAB 肤色光照自适应
# =============================================================================


_ANATOMICAL_MASK_CACHE: dict[bool, np.ndarray] = {}


def _build_anatomical_face_mask_128(keep_mouth: bool = False, src_kps_128: Optional[np.ndarray] = None) -> np.ndarray:
    """在 128×128 标准对齐人脸空间生成无方框伪影的羽化解剖面罩 (float32, [0..1])。"""
    if src_kps_128 is None:
        cached = _ANATOMICAL_MASK_CACHE.get(bool(keep_mouth))
        if cached is not None:
            return cached
    mask = np.zeros((128, 128), dtype=np.float32)
    # 中心椭圆覆盖额头下缘、眉眼、双颊与下巴，避开四角背景与顶部发际线外部
    cv2.ellipse(
        mask,
        center=(64, 68),
        axes=(47, 53),
        angle=0.0,
        startAngle=0.0,
        endAngle=360.0,
        color=1.0,
        thickness=-1,
    )
    # 四周安全清零边带（彻底杜绝逆仿射回贴时出现 128×128 方形硬边）
    border = 7
    mask[:border, :] = 0.0
    mask[-border:, :] = 0.0
    mask[:, :border] = 0.0
    mask[:, -border:] = 0.0
    mask = cv2.GaussianBlur(mask, (21, 21), 7.5)
    # 平滑余弦边缘衰减窗：确保四条边界严格为 0.0 且一阶导数连续，彻底杜绝任何逆仿射接缝线
    ramp_1d = np.ones((128,), dtype=np.float32)
    taper = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, 12, dtype=np.float32)))
    ramp_1d[:12] = taper
    ramp_1d[-12:] = taper[::-1]
    mask = np.clip(mask * np.outer(ramp_1d, ramp_1d), 0.0, 1.0)

    if keep_mouth:
        kps = INSWAPPER_DST_128 if src_kps_128 is None else src_kps_128
        left_m = kps[3]
        right_m = kps[4]
        mouth_center = 0.5 * (left_m + right_m)
        vec = right_m - left_m
        mouth_w = float(np.hypot(vec[0], vec[1]))
        angle = float(np.degrees(np.arctan2(vec[1], vec[0])))
        mouth_mask = np.zeros((128, 128), dtype=np.float32)
        cv2.ellipse(
            mouth_mask,
            center=(int(round(mouth_center[0])), int(round(mouth_center[1] + mouth_w * 0.05))),
            axes=(max(8, int(round(mouth_w * 0.66))), max(5, int(round(mouth_w * 0.38)))),
            angle=angle,
            startAngle=0.0,
            endAngle=360.0,
            color=1.0,
            thickness=-1,
        )
        mouth_mask = cv2.GaussianBlur(mouth_mask, (15, 15), 4.5)
        mask = mask * (1.0 - 0.92 * np.clip(mouth_mask, 0.0, 1.0))

    out_mask = mask[..., None]
    if src_kps_128 is None:
        _ANATOMICAL_MASK_CACHE[bool(keep_mouth)] = out_mask
    return out_mask


def _match_skin_tone_lab(swapped_bgr: np.ndarray, target_bgr: np.ndarray, mask_2d: np.ndarray, strength: float = 0.45) -> np.ndarray:
    """在 LAB 空间将生成人脸的局部均值/方差向目标人脸现场光照柔和对齐。"""
    if strength <= 0.01:
        return swapped_bgr
    core = mask_2d > 0.45
    if int(np.count_nonzero(core)) < 64:
        return swapped_bgr

    src_lab = cv2.cvtColor(swapped_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    dst_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    s_pixels = src_lab[core]
    d_pixels = dst_lab[core]
    s_mean = s_pixels.mean(axis=0)
    d_mean = d_pixels.mean(axis=0)
    s_std = np.maximum(s_pixels.std(axis=0), 1.0)
    d_std = np.maximum(d_pixels.std(axis=0), 1.0)

    ratio = np.clip(d_std / s_std, 0.72, 1.35)
    transferred = (src_lab - s_mean) * ratio + d_mean
    blended_lab = src_lab * (1.0 - strength) + transferred * strength
    blended_lab = np.clip(blended_lab, 0.0, 255.0).astype(np.uint8)
    return cv2.cvtColor(blended_lab, cv2.COLOR_LAB2BGR)


def _adaptive_unsharp_bgr(bgr: np.ndarray, amount: float = 0.25) -> np.ndarray:
    """极速模式下的轻量高频细节增强，缓解 128×128 放大到大脸时的柔和感。"""
    if amount <= 0.01:
        return bgr
    blurred = cv2.GaussianBlur(bgr, (0, 0), sigmaX=1.15)
    return cv2.addWeighted(bgr, 1.0 + amount, blurred, -amount, 0)


# =============================================================================
# 5. FaceSwapService 主引擎
# =============================================================================


@dataclass
class SourceFaceProfile:
    """缓存的源参考人脸特征（选图后仅需提取一次，视频/实时摄像头零重复计算）。"""

    embedding_512: np.ndarray  # L2 归一化 ArcFace 512-D 向量
    latent_512: np.ndarray  # 经过 emap 投影并 L2 归一化后的 (1, 512) InSwapper 潜向量
    preview_crop_bgr: np.ndarray  # 112x112 头像缩略图，便于界面展示已锁定源人脸
    bbox: np.ndarray
    score: float


@dataclass
class FaceMappingRule:
    """单个人物的一对一换脸映射规则（目标画面人物 → 指定源参考人脸）。"""

    target_embedding_512: np.ndarray  # L2 归一化 512 维目标人物身份特征
    source: SourceFaceProfile  # 要替换成的独立源人脸特征
    target_bbox: Optional[np.ndarray] = None  # 静态图点选位置锚点，用于同图 100% 精确消歧
    similarity_threshold: float = 0.28
    label: str = ""


@dataclass
class DiscoveredTargetFace:
    """从目标图片或视频抽帧扫描出的可点选目标人物条目。"""

    face_id: str
    label: str
    embedding_512: np.ndarray
    preview_crop_bgr: np.ndarray
    bbox: np.ndarray
    kps: np.ndarray
    score: float
    frame_index: int = 0
    timestamp_sec: float = 0.0
    occurrences: int = 1


def crop_face_avatar_bgr(bgr: np.ndarray, bbox: np.ndarray, size: int = 112) -> np.ndarray:
    """围绕人脸检测框裁剪带自然头肩边距的正方形头像缩略图，便于用户一眼辨认多人画面中的不同角色。"""
    h, w = bgr.shape[:2]
    if h <= 0 or w <= 0:
        return np.zeros((size, size, 3), dtype=np.uint8)
    x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
    cx = 0.5 * (x1 + x2)
    cy = 0.5 * (y1 + y2)
    half = max(16.0, 0.5 * max(x2 - x1, y2 - y1) * 1.32)
    sx1 = int(round(cx - half))
    sy1 = int(round(cy - half))
    sx2 = int(round(cx + half))
    sy2 = int(round(cy + half))

    pad_l = max(0, -sx1)
    pad_t = max(0, -sy1)
    pad_r = max(0, sx2 - w)
    pad_b = max(0, sy2 - h)

    cx1 = max(0, min(w, sx1))
    cy1 = max(0, min(h, sy1))
    cx2 = max(cx1 + 1, min(w, sx2))
    cy2 = max(cy1 + 1, min(h, sy2))
    patch = bgr[cy1:cy2, cx1:cx2]
    if pad_l or pad_t or pad_r or pad_b:
        patch = cv2.copyMakeBorder(patch, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE)
    return cv2.resize(patch, (size, size), interpolation=cv2.INTER_AREA if patch.shape[0] > size else cv2.INTER_LINEAR)


def _bbox_iou(box_a: np.ndarray, box_b: np.ndarray) -> float:
    ax1, ay1, ax2, ay2 = [float(v) for v in box_a[:4]]
    bx1, by1, bx2, by2 = [float(v) for v in box_b[:4]]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1))
    area_b = max(1e-6, max(0.0, bx2 - bx1) * max(0.0, by2 - by1))
    return float(inter / max(1e-6, area_a + area_b - inter))


class FaceSwapService:
    """纯 ONNX AI 换脸引擎（管理检测、身份编码、换脸与可选 GFPGAN 五官修复会话）。"""

    def __init__(
        self,
        det_model_path: Path,
        rec_model_path: Path,
        swap_model_path: Path,
        enhance_model_path: Optional[Path] = None,
        config_service=None,
    ) -> None:
        self.det_model_path = Path(det_model_path)
        self.rec_model_path = Path(rec_model_path)
        self.swap_model_path = Path(swap_model_path)
        self.enhance_model_path = Path(enhance_model_path) if enhance_model_path else None
        self.config_service = config_service
        self._memory_guard = InferenceMemoryGuard()
        self._lock = threading.RLock()

        for p in (self.det_model_path, self.rec_model_path, self.swap_model_path):
            if not p.is_file():
                raise FileNotFoundError(f"缺少必要的换脸模型文件: {p}")

        total_bytes = (
            self.det_model_path.stat().st_size
            + self.rec_model_path.stat().st_size
            + self.swap_model_path.stat().st_size
            + (self.enhance_model_path.stat().st_size if self.enhance_model_path and self.enhance_model_path.is_file() else 0)
        )
        self._memory_guard.check(int(total_bytes * 2.2))

        self.detector = SCRFDDetector(self.det_model_path, config_service=config_service)
        self.rec_sess = _create_fast_vision_session(self.rec_model_path, config_service=config_service)
        self.rec_input_name = self.rec_sess.get_inputs()[0].name

        # macOS Apple Silicon 下将 14 个 ReflectionPad 等价展开为 ANE 原生 Slice+Concat 精确镜像反射并统一 FP16 Cast，整图驻留独立 ANE (~31.7ms/帧，零边缘噪点、零 Metal GPU 抢占)
        self.emap = extract_inswapper_emap(self.swap_model_path)
        swap_sess_created = False
        use_gpu_cfg = (
            bool(config_service.get_config_value("gpu_acceleration", True)) if config_service is not None else True
        )
        if sys.platform == "darwin" and use_gpu_cfg:
            try:
                ane_fp16 = _compile_ane_fused_inswapper_fp16(self.swap_model_path.read_bytes())
                if ane_fp16 is not None:
                    self.swap_sess = _create_fast_vision_session(
                        ane_fp16,
                        config_service=config_service,
                        coreml_format="MLProgram",
                        coreml_units="CPUAndNeuralEngine",
                    )
                    swap_sess_created = True
            except Exception as exc:
                logger.debug("CoreML ANE 换脸图融合优化回退默认加载: %s", exc)
        if not swap_sess_created:
            self.swap_sess = _create_fast_vision_session(self.swap_model_path, config_service=config_service)

        swap_inputs = self.swap_sess.get_inputs()
        self.swap_target_name = swap_inputs[0].name
        self.swap_source_name = swap_inputs[1].name
        self.swap_output_name = self.swap_sess.get_outputs()[0].name

        self.enhance_sess = None
        self.enhance_input_name = ""
        self.enhance_output_name = ""
        if self.enhance_model_path and self.enhance_model_path.is_file():
            self.enhance_sess = _create_fast_vision_session(self.enhance_model_path, config_service=config_service)
            self.enhance_input_name = self.enhance_sess.get_inputs()[0].name
            self.enhance_output_name = self.enhance_sess.get_outputs()[0].name

        provider = self.swap_sess.get_providers()[0]
        self.using_gpu = provider != "CPUExecutionProvider"
        logger.info(
            "FaceSwapService 已就绪: swap=%s, enhance=%s, provider=%s",
            self.swap_model_path.name,
            self.enhance_model_path.name if self.enhance_sess is not None else "off",
            provider,
        )

    def get_device_label(self) -> str:
        if self.swap_sess is None:
            return "未加载"
        providers = self.swap_sess.get_providers()
        if "CUDAExecutionProvider" in providers:
            return "GPU (CUDA)"
        if "DmlExecutionProvider" in providers:
            return "GPU (DirectML)"
        if "CoreMLExecutionProvider" in providers:
            return "GPU (CoreML)"
        return "CPU"

    @property
    def has_enhancer(self) -> bool:
        return self.enhance_sess is not None

    def ensure_enhancer_loaded(self, enhance_path: Path) -> bool:
        """运行中按需懒加载 GFPGAN 五官超分会，避免极速实时模式下预占 650MB 显存/内存。"""
        with self._lock:
            if self.enhance_sess is not None:
                return True
            if not enhance_path or not Path(enhance_path).is_file():
                return False
            self.enhance_model_path = Path(enhance_path)
            self.enhance_sess = _create_fast_vision_session(self.enhance_model_path, config_service=self.config_service)
            self.enhance_input_name = self.enhance_sess.get_inputs()[0].name
            self.enhance_output_name = self.enhance_sess.get_outputs()[0].name
            return True

    def unload(self) -> None:
        """释放全部 ONNX Runtime 会话与显存/内存。"""
        with self._lock:
            for attr in ("enhance_sess", "swap_sess", "rec_sess"):
                if getattr(self, attr, None) is not None:
                    setattr(self, attr, None)
            if getattr(self, "detector", None) is not None:
                self.detector.sess = None
                self.detector.fast_sess = None
                self.detector = None
            gc.collect()

    # -------------------------------------------------------------------------
    # 人脸检测、身份特征提取与源/参考人脸构建
    # -------------------------------------------------------------------------

    def detect_faces(
        self,
        bgr: np.ndarray,
        *,
        det_thresh: float = 0.5,
        sort_by: str = "largest",
        with_embeddings: bool = False,
    ) -> List[DetectedFace]:
        """检测画面中所有人脸并按指定规则排序（`largest` 按面积降序 | `left_to_right` 按水平位置从左到右）。"""
        with self._lock:
            faces = self.detector.detect(bgr, det_thresh=det_thresh)
            if sort_by == "left_to_right":
                faces.sort(key=lambda f: f.center_x)
            else:
                faces.sort(key=lambda f: f.area, reverse=True)
            if with_embeddings:
                for face in faces:
                    face.embedding = self._compute_embedding_locked(bgr, face.kps)
            return faces

    def _compute_embedding_locked(self, bgr: np.ndarray, kps: np.ndarray) -> np.ndarray:
        mat = umeyama_similarity_2d(kps, ARCFACE_DST_112)
        aligned = cv2.warpAffine(bgr, mat, (112, 112), flags=cv2.INTER_LINEAR, borderValue=0)
        rgb = cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB).astype(np.float32)
        blob = ((rgb - 127.5) / 127.5).transpose(2, 0, 1)[None]
        blob = np.ascontiguousarray(blob, dtype=np.float32)
        feat = np.asarray(self.rec_sess.run(None, {self.rec_input_name: blob})[0], dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(feat))
        return feat / max(norm, 1e-12)

    def reproject_source_profile(self, profile: SourceFaceProfile) -> SourceFaceProfile:
        """基于当前底模 emap 重新投影 512 维身份向量，切换 FP16/FP32 模型时无需重新选图。"""
        emb = np.asarray(profile.embedding_512, dtype=np.float32).reshape(-1)
        latent = emb.reshape(1, -1) @ self.emap
        latent = latent / max(float(np.linalg.norm(latent)), 1e-12)
        return SourceFaceProfile(
            embedding_512=emb,
            latent_512=latent.astype(np.float32),
            preview_crop_bgr=profile.preview_crop_bgr,
            bbox=profile.bbox.copy(),
            score=profile.score,
        )

    def extract_source_face(self, bgr: np.ndarray, face_index: int = 0, sort_by: str = "largest") -> SourceFaceProfile:
        """从源照片中提取并缓存 512 维身份特征与 InSwapper 潜向量。"""
        with self._lock:
            faces = self.detect_faces(bgr, det_thresh=0.45, sort_by=sort_by, with_embeddings=False)
            if not faces:
                raise ValueError("源参考图片中未检测到清晰人脸，请更换正脸清晰的照片")
            idx = max(0, min(face_index, len(faces) - 1))
            chosen = faces[idx]
            emb = self._compute_embedding_locked(bgr, chosen.kps)
            latent = emb.reshape(1, -1) @ self.emap
            latent = latent / max(float(np.linalg.norm(latent)), 1e-12)
            crop_112 = crop_face_avatar_bgr(bgr, chosen.bbox, size=112)
            return SourceFaceProfile(
                embedding_512=emb.astype(np.float32),
                latent_512=latent.astype(np.float32),
                preview_crop_bgr=crop_112,
                bbox=chosen.bbox.copy(),
                score=chosen.score,
            )

    def extract_all_source_faces(self, bgr: np.ndarray, det_thresh: float = 0.45) -> List[SourceFaceProfile]:
        """提取源图片中的全部人脸特征（按左起排序），支持从多人合照源图中直接点选要用哪张脸。"""
        with self._lock:
            faces = self.detect_faces(bgr, det_thresh=det_thresh, sort_by="left_to_right", with_embeddings=False)
            if not faces:
                raise ValueError("所选源图片中未检测到清晰人脸，请更换正脸清晰的照片")
            profiles: List[SourceFaceProfile] = []
            for fc in faces:
                emb = self._compute_embedding_locked(bgr, fc.kps)
                latent = emb.reshape(1, -1) @ self.emap
                latent = latent / max(float(np.linalg.norm(latent)), 1e-12)
                profiles.append(
                    SourceFaceProfile(
                        embedding_512=emb.astype(np.float32),
                        latent_512=latent.astype(np.float32),
                        preview_crop_bgr=crop_face_avatar_bgr(bgr, fc.bbox, size=112),
                        bbox=fc.bbox.copy(),
                        score=fc.score,
                    )
                )
            return profiles

    def discover_image_faces(
        self,
        bgr: np.ndarray,
        *,
        det_thresh: float = 0.45,
        frame_index: int = 0,
        timestamp_sec: float = 0.0,
    ) -> List[DiscoveredTargetFace]:
        """检测单张图片或单个视频帧中的全部人脸并提取 512 维特征与头像，供界面直接点选建立映射。"""
        with self._lock:
            faces = self.detect_faces(bgr, det_thresh=det_thresh, sort_by="left_to_right", with_embeddings=True)
            discovered: List[DiscoveredTargetFace] = []
            for idx, fc in enumerate(faces, 1):
                emb = fc.embedding if fc.embedding is not None else self._compute_embedding_locked(bgr, fc.kps)
                discovered.append(
                    DiscoveredTargetFace(
                        face_id=f"face_{frame_index}_{idx}",
                        label=f"#{idx}",
                        embedding_512=emb.astype(np.float32),
                        preview_crop_bgr=crop_face_avatar_bgr(bgr, fc.bbox, size=112),
                        bbox=fc.bbox.copy(),
                        kps=fc.kps.copy(),
                        score=fc.score,
                        frame_index=frame_index,
                        timestamp_sec=timestamp_sec,
                        occurrences=1,
                    )
                )
            return discovered

    def scan_video_unique_faces(
        self,
        video_path: Path,
        *,
        max_samples: int = 12,
        merge_sim_threshold: float = 0.40,
        det_thresh: float = 0.48,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> List[DiscoveredTargetFace]:
        """跨时间轴均匀抽帧扫描视频中的全部出场人物，按 ArcFace 512 维余弦相似度自动去重归并角色。"""
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            try:
                cap.release()
            except Exception:
                pass
            raise ValueError(f"无法打开视频文件：{video_path.name}")
        try:
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
            if not np.isfinite(fps) or fps <= 0.1:
                fps = 25.0

            if total_frames > 1:
                num_pts = max(1, min(int(max_samples), total_frames))
                sample_indices = sorted({int(x) for x in np.linspace(0, total_frames - 1, num=num_pts, dtype=int)})
            else:
                sample_indices = [0]

            clusters: List[dict] = []
            for f_idx in sample_indices:
                if cancelled and cancelled():
                    raise InterruptedError("视频人物扫描已取消")
                if f_idx > 0:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                ts_sec = float(f_idx) / fps
                with self._lock:
                    faces = self.detect_faces(frame, det_thresh=det_thresh, sort_by="left_to_right", with_embeddings=True)
                for fc in faces:
                    emb = fc.embedding
                    if emb is None:
                        continue
                    quality = float(fc.score) * float(np.sqrt(max(1.0, fc.area)))
                    best_c: Optional[dict] = None
                    best_sim = float(merge_sim_threshold)
                    for cl in clusters:
                        sim = float(np.dot(emb, cl["mean_emb"]))
                        if sim >= best_sim:
                            best_sim = sim
                            best_c = cl
                    if best_c is None:
                        clusters.append(
                            {
                                "sum_emb": emb.astype(np.float64).copy(),
                                "mean_emb": emb.astype(np.float32).copy(),
                                "count": 1,
                                "best_quality": quality,
                                "crop": crop_face_avatar_bgr(frame, fc.bbox, size=112),
                                "bbox": fc.bbox.copy(),
                                "kps": fc.kps.copy(),
                                "score": fc.score,
                                "frame_index": f_idx,
                                "timestamp_sec": ts_sec,
                            }
                        )
                    else:
                        best_c["sum_emb"] += emb.astype(np.float64)
                        best_c["count"] += 1
                        norm_v = best_c["sum_emb"] / max(float(np.linalg.norm(best_c["sum_emb"])), 1e-12)
                        best_c["mean_emb"] = norm_v.astype(np.float32)
                        if quality > best_c["best_quality"]:
                            best_c["best_quality"] = quality
                            best_c["crop"] = crop_face_avatar_bgr(frame, fc.bbox, size=112)
                            best_c["bbox"] = fc.bbox.copy()
                            best_c["kps"] = fc.kps.copy()
                            best_c["score"] = fc.score
                            best_c["frame_index"] = f_idx
                            best_c["timestamp_sec"] = ts_sec

            # 按出现频次与画面尺寸排序，确保主角排在前面
            clusters.sort(key=lambda c: (c["count"], c["best_quality"]), reverse=True)
            results: List[DiscoveredTargetFace] = []
            for idx, cl in enumerate(clusters, 1):
                results.append(
                    DiscoveredTargetFace(
                        face_id=f"role_{idx}_{cl['frame_index']}",
                        label=f"角色 #{idx}",
                        embedding_512=cl["mean_emb"],
                        preview_crop_bgr=cl["crop"],
                        bbox=cl["bbox"],
                        kps=cl["kps"],
                        score=float(cl["score"]),
                        frame_index=int(cl["frame_index"]),
                        timestamp_sec=float(cl["timestamp_sec"]),
                        occurrences=int(cl["count"]),
                    )
                )
            return results
        finally:
            cap.release()

    def extract_reference_embedding(self, bgr: np.ndarray, face_index: int = 0) -> np.ndarray:
        """提取目标画面中指定被替换人物的 512 维参考特征，供多人交叉走动视频精准锁定目标。"""
        profile = self.extract_source_face(bgr, face_index=face_index, sort_by="largest")
        return profile.embedding_512

    @staticmethod
    def annotate_detected_faces(bgr: np.ndarray, faces: Sequence[DetectedFace]) -> np.ndarray:
        """在预览图上绘制左起编号 `#1`, `#2` 边框，方便用户在多人合照中按序号点选目标。"""
        vis = bgr.copy()
        h, w = vis.shape[:2]
        scale = max(0.55, min(1.4, min(h, w) / 720.0))
        thick = max(2, int(round(scale * 2.2)))
        for idx, face in enumerate(faces, 1):
            x1, y1, x2, y2 = [int(round(v)) for v in face.bbox]
            color = (255, 168, 52) if idx > 1 else (94, 214, 116)
            cv2.rectangle(vis, (x1, y1), (x2, y2), color, thick)
            tag = f"#{idx}"
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
            by1 = max(0, y1 - th - 10)
            cv2.rectangle(vis, (x1, by1), (x1 + tw + 12, by1 + th + 10), color, -1)
            cv2.putText(
                vis,
                tag,
                (x1 + 6, by1 + th + 4),
                cv2.FONT_HERSHEY_SIMPLEX,
                scale,
                (20, 24, 28),
                thick,
                cv2.LINE_AA,
            )
        return vis

    # -------------------------------------------------------------------------
    # 单帧换脸、防抖跟踪与可选 GFPGAN 512x512 五官修复
    # -------------------------------------------------------------------------

    @staticmethod
    def _small_gray(frame_bgr: np.ndarray) -> Tuple[np.ndarray, float]:
        h, w = frame_bgr.shape[:2]
        if w > 320:
            scale = 320.0 / float(w)
            small = cv2.resize(frame_bgr, (320, max(16, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
        else:
            scale = 1.0
            small = frame_bgr
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), scale

    def _detect_with_tracking_locked(
        self,
        frame_bgr: np.ndarray,
        tracker: Optional[FaceTrackState],
        det_thresh: float = 0.5,
    ) -> List[DetectedFace]:
        if tracker is None:
            return self.detector.detect(frame_bgr, det_thresh=det_thresh)

        interval = max(1, int(tracker.detect_interval))
        need_detect = (tracker.frame_index % interval == 0) or not tracker.prev_faces
        tracker.frame_index += 1

        curr_gray, curr_scale = self._small_gray(frame_bgr) if interval > 1 else (None, 1.0)

        if not need_detect:
            # 跳帧期间使用 0.2ms 级金字塔 LK 光流实时追踪 5 关键点位移，兼顾高帧率与零滞后头部跟随
            if (
                curr_gray is not None
                and tracker.prev_gray_small is not None
                and tracker.prev_gray_small.shape == curr_gray.shape
                and tracker.prev_faces
            ):
                all_pts = np.concatenate([f.kps for f in tracker.prev_faces], axis=0).astype(np.float32) * curr_scale
                next_pts, st, _ = cv2.calcOpticalFlowPyrLK(
                    tracker.prev_gray_small,
                    curr_gray,
                    all_pts.reshape(-1, 1, 2),
                    None,
                    winSize=(15, 15),
                    maxLevel=2,
                )
                if next_pts is not None and st is not None:
                    next_pts = next_pts.reshape(-1, 2) / curr_scale
                    st_flat = st.reshape(-1)
                    new_prev: List[DetectedFace] = []
                    abrupt_jump = False
                    for idx_f, pf in enumerate(tracker.prev_faces):
                        sl = slice(idx_f * 5, (idx_f + 1) * 5)
                        face_span = max(16.0, float(np.sqrt(pf.area)))
                        valid = st_flat[sl] > 0
                        diffs = next_pts[sl] - pf.kps
                        dists = np.hypot(diffs[:, 0], diffs[:, 1])
                        valid = valid & (dists <= face_span * 0.35)
                        if np.any(dists > face_span * 0.65):
                            abrupt_jump = True
                            break
                        new_kps = pf.kps.copy()
                        if int(np.count_nonzero(valid)) > 0:
                            mean_delta = diffs[valid].mean(axis=0)
                            new_kps[valid] = next_pts[sl][valid]
                            new_kps[~valid] = pf.kps[~valid] + mean_delta
                        else:
                            mean_delta = np.zeros((2,), dtype=np.float32)
                        new_bbox = pf.bbox.copy()
                        new_bbox[0::2] += mean_delta[0]
                        new_bbox[1::2] += mean_delta[1]
                        new_prev.append(
                            DetectedFace(
                                bbox=new_bbox,
                                kps=new_kps,
                                score=pf.score,
                                embedding=pf.embedding.copy() if pf.embedding is not None else None,
                            )
                        )
                    if not abrupt_jump:
                        tracker.prev_faces = new_prev
                        tracker.prev_gray_small = curr_gray
                        return [
                            DetectedFace(
                                bbox=f.bbox.copy(),
                                kps=f.kps.copy(),
                                score=f.score,
                                embedding=f.embedding.copy() if f.embedding is not None else None,
                            )
                            for f in tracker.prev_faces
                        ]
            else:
                if curr_gray is not None:
                    tracker.prev_gray_small = curr_gray
                    tracker.prev_scale = curr_scale
                return [
                    DetectedFace(
                        bbox=f.bbox.copy(),
                        kps=f.kps.copy(),
                        score=f.score,
                        embedding=f.embedding.copy() if f.embedding is not None else None,
                    )
                    for f in tracker.prev_faces
                ]

        curr_faces = self.detector.detect(frame_bgr, det_thresh=det_thresh)
        if curr_gray is not None:
            tracker.prev_gray_small = curr_gray
            tracker.prev_scale = curr_scale
        if tracker.prev_faces and curr_faces:
            for cf in curr_faces:
                c_center = 0.5 * (cf.bbox[:2] + cf.bbox[2:])
                c_size = max(16.0, float(np.sqrt(cf.area)))
                best_prev: Optional[DetectedFace] = None
                best_dist = c_size * 0.42
                for pf in tracker.prev_faces:
                    p_center = 0.5 * (pf.bbox[:2] + pf.bbox[2:])
                    dist = float(np.hypot(c_center[0] - p_center[0], c_center[1] - p_center[1]))
                    if dist < best_dist:
                        best_dist = dist
                        best_prev = pf
                if best_prev is not None:
                    motion_ratio = min(1.0, best_dist / (c_size * 0.22))
                    alpha = float(np.clip(tracker.ema_min_alpha + motion_ratio * (1.0 - tracker.ema_min_alpha), tracker.ema_min_alpha, 1.0))
                    cf.kps = (alpha * cf.kps + (1.0 - alpha) * best_prev.kps).astype(np.float32)
                    cf.bbox = (alpha * cf.bbox + (1.0 - alpha) * best_prev.bbox).astype(np.float32)
                    # 若运动很小且上一帧已有身份向量，可复用以减少多人参考模式下的识别开销
                    if motion_ratio < 0.25 and best_prev.embedding is not None and (tracker.frame_index % (interval * 3) != 1):
                        cf.embedding = best_prev.embedding

        tracker.prev_faces = [
            DetectedFace(
                bbox=f.bbox.copy(),
                kps=f.kps.copy(),
                score=f.score,
                embedding=f.embedding.copy() if f.embedding is not None else None,
            )
            for f in curr_faces
        ]
        return curr_faces

    def _select_target_faces_locked(
        self,
        frame_bgr: np.ndarray,
        faces: List[DetectedFace],
        *,
        target_mode: str,
        target_index: int,
        target_ref_emb: Optional[np.ndarray],
        similarity_threshold: float,
    ) -> List[DetectedFace]:
        if not faces:
            return []
        if target_mode == "all":
            return sorted(faces, key=lambda f: f.area, reverse=True)
        if target_mode == "index":
            ordered = sorted(faces, key=lambda f: f.center_x)
            if 0 <= target_index < len(ordered):
                return [ordered[target_index]]
            return [ordered[0]]
        if target_mode == "reference" and target_ref_emb is not None:
            ref = target_ref_emb.reshape(-1)
            matched: List[Tuple[float, DetectedFace]] = []
            for face in faces:
                if face.embedding is None:
                    face.embedding = self._compute_embedding_locked(frame_bgr, face.kps)
                sim = float(np.dot(face.embedding, ref))
                if sim >= similarity_threshold:
                    matched.append((sim, face))
            if matched:
                matched.sort(key=lambda pair: pair[0], reverse=True)
                return [matched[0][1]]
            return []
        # 默认 "largest"：替换主画面中面积最大的人脸
        return [max(faces, key=lambda f: f.area)]

    def _enhance_face_512_locked(
        self,
        canvas_bgr: np.ndarray,
        orig_bgr: np.ndarray,
        kps: np.ndarray,
        *,
        enhance_weight: float = 0.75,
        keep_mouth: bool = False,
    ) -> np.ndarray:
        """使用 GFPGAN v1.4 在 512×512 FFHQ 对齐空间对换后人脸做高清五官超分并羽化贴回。"""
        if self.enhance_sess is None or enhance_weight <= 0.01:
            return canvas_bgr

        mat_512 = umeyama_similarity_2d(kps, FFHQ_DST_512)
        crop_512 = cv2.warpAffine(canvas_bgr, mat_512, (512, 512), flags=cv2.INTER_CUBIC, borderValue=0)

        rgb = cv2.cvtColor(crop_512, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = ((rgb - 0.5) / 0.5).transpose(2, 0, 1)[None]
        blob = np.ascontiguousarray(blob, dtype=np.float32)

        pred = np.asarray(self.enhance_sess.run([self.enhance_output_name], {self.enhance_input_name: blob})[0], dtype=np.float32)
        restored_rgb = np.clip((pred[0].transpose(1, 2, 0) + 1.0) * 127.5, 0.0, 255.0).astype(np.uint8)
        restored_bgr = cv2.cvtColor(restored_rgb, cv2.COLOR_RGB2BGR)

        if enhance_weight < 0.999:
            restored_bgr = cv2.addWeighted(restored_bgr, float(enhance_weight), crop_512, float(1.0 - enhance_weight), 0)

        mask_512 = np.zeros((512, 512), dtype=np.float32)
        cv2.ellipse(mask_512, (256, 272), (182, 208), 0.0, 0.0, 360.0, 1.0, -1)
        mask_512[:24, :] = 0.0
        mask_512[-24:, :] = 0.0
        mask_512[:, :24] = 0.0
        mask_512[:, -24:] = 0.0
        mask_512 = cv2.GaussianBlur(mask_512, (51, 51), 18.0)
        ramp_512 = np.ones((512,), dtype=np.float32)
        taper_512 = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, 36, dtype=np.float32)))
        ramp_512[:36] = taper_512
        ramp_512[-36:] = taper_512[::-1]
        mask_512 = np.clip(mask_512 * np.outer(ramp_512, ramp_512), 0.0, 1.0)

        if keep_mouth:
            orig_crop_512 = cv2.warpAffine(orig_bgr, mat_512, (512, 512), flags=cv2.INTER_LINEAR, borderValue=0)
            lm, rm = FFHQ_DST_512[3], FFHQ_DST_512[4]
            mc = 0.5 * (lm + rm)
            mw = float(np.hypot(rm[0] - lm[0], rm[1] - lm[1]))
            mm = np.zeros((512, 512), dtype=np.float32)
            cv2.ellipse(
                mm,
                (int(round(mc[0])), int(round(mc[1] + mw * 0.05))),
                (max(20, int(round(mw * 0.66))), max(12, int(round(mw * 0.38)))),
                0.0,
                0.0,
                360.0,
                1.0,
                -1,
            )
            mm = cv2.GaussianBlur(mm, (41, 41), 14.0)[..., None]
            restored_bgr = (restored_bgr.astype(np.float32) * (1.0 - mm) + orig_crop_512.astype(np.float32) * mm).astype(np.uint8)

        out = canvas_bgr.copy()
        imat_512 = invert_affine_2x3(mat_512)
        _paste_back_roi(out, restored_bgr, mask_512, imat_512, interp=cv2.INTER_CUBIC)
        return out

    def _match_face_mappings_locked(
        self,
        frame_bgr: np.ndarray,
        faces: List[DetectedFace],
        mappings: Sequence[FaceMappingRule],
        *,
        static_image: bool = False,
        tracker: Optional[FaceTrackState] = None,
    ) -> List[Tuple[DetectedFace, SourceFaceProfile]]:
        """在当前帧检测到的所有人脸与用户配置的 1-to-1 映射规则之间执行最优二分无冲突匹配。"""
        if not faces or not mappings:
            return []

        for f_idx, face in enumerate(faces):
            if face.embedding is None:
                face.embedding = self._compute_embedding_locked(frame_bgr, face.kps)
                # 回写至 tracker.prev_faces，让跳帧光流期间直接零开销复用该人物的 512 维身份向量
                if tracker is not None and f_idx < len(tracker.prev_faces):
                    tracker.prev_faces[f_idx].embedding = face.embedding.copy()

        candidates: List[Tuple[float, int, int]] = []
        for f_idx, face in enumerate(faces):
            f_emb = face.embedding.reshape(-1)
            for r_idx, rule in enumerate(mappings):
                r_emb = rule.target_embedding_512.reshape(-1)
                cos_sim = float(np.dot(f_emb, r_emb))
                if static_image and rule.target_bbox is not None:
                    iou = _bbox_iou(face.bbox, rule.target_bbox)
                    if iou >= 0.55:
                        candidates.append((1.0 + iou + 0.2 * max(0.0, cos_sim), f_idx, r_idx))
                        continue
                if cos_sim >= float(rule.similarity_threshold):
                    candidates.append((cos_sim, f_idx, r_idx))

        if not candidates:
            return []

        candidates.sort(key=lambda item: item[0], reverse=True)
        used_faces: set[int] = set()
        used_rules: set[int] = set()
        paired: List[Tuple[DetectedFace, SourceFaceProfile]] = []
        for _score, f_idx, r_idx in candidates:
            if f_idx in used_faces or r_idx in used_rules:
                continue
            used_faces.add(f_idx)
            used_rules.add(r_idx)
            paired.append((faces[f_idx], mappings[r_idx].source))
        return paired

    def swap_frame(
        self,
        frame_bgr: np.ndarray,
        source: Optional[SourceFaceProfile] = None,
        *,
        face_mappings: Optional[Sequence[FaceMappingRule]] = None,
        target_mode: str = "largest",
        target_index: int = 0,
        target_ref_emb: Optional[np.ndarray] = None,
        similarity_threshold: float = 0.30,
        keep_mouth: bool = False,
        enhance_face: bool = False,
        enhance_weight: float = 0.75,
        color_correction: float = 0.45,
        sharpen: float = 0.22,
        det_thresh: float = 0.5,
        tracker: Optional[FaceTrackState] = None,
        ai_watermark: bool = False,
    ) -> np.ndarray:
        """对单帧 BGR 画面执行全精度换脸（支持多人一对一独立源脸映射或全局源脸匹配）。"""
        with self._lock:
            all_faces = self._detect_with_tracking_locked(
                frame_bgr,
                tracker,
                det_thresh=det_thresh,
            )
            if face_mappings:
                target_pairs = self._match_face_mappings_locked(
                    frame_bgr,
                    all_faces,
                    face_mappings,
                    static_image=(tracker is None),
                    tracker=tracker,
                )
            elif source is not None:
                selected = self._select_target_faces_locked(
                    frame_bgr,
                    all_faces,
                    target_mode=target_mode,
                    target_index=target_index,
                    target_ref_emb=target_ref_emb,
                    similarity_threshold=similarity_threshold,
                )
                if tracker is not None:
                    for idx_f, af in enumerate(all_faces):
                        if af.embedding is not None and idx_f < len(tracker.prev_faces):
                            tracker.prev_faces[idx_f].embedding = af.embedding.copy()
                target_pairs = [(fc, source) for fc in selected]
            else:
                target_pairs = []

            if not target_pairs:
                return add_ai_corner_badge(frame_bgr) if ai_watermark else frame_bgr

            result = frame_bgr.copy()
            base_mask_128 = _build_anatomical_face_mask_128(keep_mouth=keep_mouth)

            for face, active_source in target_pairs:
                mat_128 = umeyama_similarity_2d(face.kps, INSWAPPER_DST_128)
                aimg_128 = cv2.warpAffine(result, mat_128, (128, 128), flags=cv2.INTER_LINEAR, borderValue=0)

                rgb_128 = cv2.cvtColor(aimg_128, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
                blob_128 = np.ascontiguousarray(rgb_128.transpose(2, 0, 1)[None], dtype=np.float32)

                pred = np.asarray(
                    self.swap_sess.run(
                        [self.swap_output_name],
                        {
                            self.swap_target_name: blob_128,
                            self.swap_source_name: active_source.latent_512,
                        },
                    )[0],
                    dtype=np.float32,
                )
                fake_rgb = np.clip(pred[0].transpose(1, 2, 0) * 255.0, 0.0, 255.0).astype(np.uint8)
                fake_bgr = cv2.cvtColor(fake_rgb, cv2.COLOR_RGB2BGR)

                fake_bgr = _match_skin_tone_lab(fake_bgr, aimg_128, base_mask_128[:, :, 0], strength=color_correction)
                if not (enhance_face and self.enhance_sess is not None) and sharpen > 0.01:
                    fake_bgr = _adaptive_unsharp_bgr(fake_bgr, amount=sharpen)

                # 先在 128x128 空间与对齐原图融合边缘，消除逆仿射插值黑边
                comp_128 = (
                    fake_bgr.astype(np.float32) * base_mask_128
                    + aimg_128.astype(np.float32) * (1.0 - base_mask_128)
                ).astype(np.uint8)

                imat_128 = invert_affine_2x3(mat_128)
                _paste_back_roi(
                    result,
                    comp_128,
                    base_mask_128[:, :, 0],
                    imat_128,
                    interp=cv2.INTER_CUBIC,
                )

                if enhance_face and self.enhance_sess is not None:
                    result = self._enhance_face_512_locked(
                        result,
                        frame_bgr,
                        face.kps,
                        enhance_weight=enhance_weight,
                        keep_mouth=keep_mouth,
                    )

            if ai_watermark:
                result = add_ai_corner_badge(result)
            return result

    # -------------------------------------------------------------------------
    # 文件级处理：单图 / 批量图片 / 动态 GIF / 流式视频（保留原音轨与硬件编码）
    # -------------------------------------------------------------------------

    def swap_image_file(
        self,
        src_path: Path,
        out_path: Path,
        source: Optional[SourceFaceProfile] = None,
        *,
        face_mappings: Optional[Sequence[FaceMappingRule]] = None,
        target_mode: str = "largest",
        target_index: int = 0,
        target_ref_emb: Optional[np.ndarray] = None,
        similarity_threshold: float = 0.30,
        keep_mouth: bool = False,
        enhance_face: bool = False,
        enhance_weight: float = 0.75,
        color_correction: float = 0.45,
        sharpen: float = 0.22,
        ai_watermark: bool = False,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> Tuple[Path, np.ndarray]:
        """对静态图片或动态 GIF/WebP 执行换脸并原子写入目标路径。"""
        if cancelled and cancelled():
            raise InterruptedError("图片换脸已取消")

        from services.depth_service import is_animated_image

        if is_animated_image(src_path):
            return self._swap_animated_image(
                src_path,
                out_path,
                source,
                face_mappings=face_mappings,
                target_mode=target_mode,
                target_index=target_index,
                target_ref_emb=target_ref_emb,
                similarity_threshold=similarity_threshold,
                keep_mouth=keep_mouth,
                enhance_face=enhance_face,
                enhance_weight=enhance_weight,
                color_correction=color_correction,
                sharpen=sharpen,
                ai_watermark=ai_watermark,
                cancelled=cancelled,
            )

        bgr = imread_unicode(src_path)
        self._memory_guard.check(bgr.shape[0] * bgr.shape[1] * 24)
        swapped = self.swap_frame(
            bgr,
            source,
            face_mappings=face_mappings,
            target_mode=target_mode,
            target_index=target_index,
            target_ref_emb=target_ref_emb,
            similarity_threshold=similarity_threshold,
            keep_mouth=keep_mouth,
            enhance_face=enhance_face,
            enhance_weight=enhance_weight,
            color_correction=color_correction,
            sharpen=sharpen,
            ai_watermark=False,
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out_path.parent) as tmp:
            pending = Path(tmp) / out_path.name
            imwrite_unicode(pending, swapped, ai_watermark=ai_watermark)
            if cancelled and cancelled():
                raise InterruptedError("图片换脸已取消")
            pending.replace(out_path)
        preview_bgr = add_ai_corner_badge(swapped) if ai_watermark else swapped
        return out_path, preview_bgr

    def _swap_animated_image(
        self,
        src_path: Path,
        out_path: Path,
        source: Optional[SourceFaceProfile] = None,
        *,
        face_mappings: Optional[Sequence[FaceMappingRule]] = None,
        target_mode: str = "largest",
        target_index: int = 0,
        target_ref_emb: Optional[np.ndarray] = None,
        similarity_threshold: float = 0.30,
        keep_mouth: bool = False,
        enhance_face: bool = False,
        enhance_weight: float = 0.75,
        color_correction: float = 0.45,
        sharpen: float = 0.22,
        ai_watermark: bool = False,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> Tuple[Path, np.ndarray]:
        from PIL import Image

        tracker = FaceTrackState(detect_interval=2)
        frames: List[Image.Image] = []
        durations: List[int] = []
        first_preview: Optional[np.ndarray] = None
        try:
            with Image.open(src_path) as im:
                total = int(getattr(im, "n_frames", 1) or 1)
                self._memory_guard.check(int(im.width * im.height * 4 * max(1, total) + 64 * 1024 * 1024))
                loop = int(im.info.get("loop", 0) or 0)
                src_fmt = (im.format or "GIF").upper()
                for idx in range(total):
                    if cancelled and cancelled():
                        raise InterruptedError("动图换脸已取消")
                    im.seek(idx)
                    durations.append(int(im.info.get("duration") or 80) or 80)
                    rgb = np.array(im.convert("RGB"))
                    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                    out_bgr = self.swap_frame(
                        bgr,
                        source,
                        face_mappings=face_mappings,
                        target_mode=target_mode,
                        target_index=target_index,
                        target_ref_emb=target_ref_emb,
                        similarity_threshold=similarity_threshold,
                        keep_mouth=keep_mouth,
                        enhance_face=enhance_face,
                        enhance_weight=enhance_weight,
                        color_correction=color_correction,
                        sharpen=sharpen,
                        tracker=tracker,
                        ai_watermark=ai_watermark,
                    )
                    if first_preview is None:
                        first_preview = out_bgr.copy()
                    frames.append(Image.fromarray(cv2.cvtColor(out_bgr, cv2.COLOR_BGR2RGB)))

            out_path.parent.mkdir(parents=True, exist_ok=True)
            suffix = out_path.suffix.lower()
            if suffix == ".webp":
                save_fmt = "WEBP"
            elif suffix == ".gif":
                save_fmt = "GIF"
            else:
                save_fmt = "WEBP" if src_fmt == "WEBP" else "GIF"
            with tempfile.TemporaryDirectory(dir=out_path.parent) as tmp:
                pending = Path(tmp) / out_path.name
                frames[0].save(
                    pending,
                    save_all=True,
                    append_images=frames[1:],
                    duration=durations,
                    loop=loop,
                    format=save_fmt,
                )
                pending.replace(out_path)
            return out_path, (first_preview if first_preview is not None else np.zeros((128, 128, 3), dtype=np.uint8))
        finally:
            for f in frames:
                f.close()

    def swap_video_file(
        self,
        src_path: Path,
        out_path: Path,
        source: Optional[SourceFaceProfile] = None,
        *,
        face_mappings: Optional[Sequence[FaceMappingRule]] = None,
        target_mode: str = "largest",
        target_index: int = 0,
        target_ref_emb: Optional[np.ndarray] = None,
        similarity_threshold: float = 0.30,
        keep_mouth: bool = True,
        enhance_face: bool = False,
        enhance_weight: float = 0.75,
        color_correction: float = 0.45,
        sharpen: float = 0.22,
        detect_interval: int = 2,
        ai_watermark: bool = False,
        progress: Optional[Callable[[int, int], None]] = None,
        preview: Optional[Callable[[np.ndarray], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """流式逐帧视频换脸：恒定低内存，自动复用硬件编码器与无损保留原视频音轨。"""
        from services.ffmpeg_service import FFmpegService
        from services.video_frames import process_video_frames

        ff = FFmpegService(self.config_service)
        ok, msg = ff.is_ffmpeg_available()
        if not ok:
            raise RuntimeError(f"视频换脸需要 FFmpeg 支持：{msg}")

        tracker = FaceTrackState(detect_interval=max(1, int(detect_interval)))

        def _transform(frames, _fps):
            for idx, frame in enumerate(frames, 1):
                if cancelled and cancelled():
                    raise InterruptedError("视频换脸已取消")
                swapped = self.swap_frame(
                    frame,
                    source,
                    face_mappings=face_mappings,
                    target_mode=target_mode,
                    target_index=target_index,
                    target_ref_emb=target_ref_emb,
                    similarity_threshold=similarity_threshold,
                    keep_mouth=keep_mouth,
                    enhance_face=enhance_face,
                    enhance_weight=enhance_weight,
                    color_correction=color_correction,
                    sharpen=sharpen,
                    tracker=tracker,
                    ai_watermark=ai_watermark,
                )
                if preview is not None and (idx == 1 or idx % 24 == 0):
                    preview(swapped)
                yield swapped

        out_path.parent.mkdir(parents=True, exist_ok=True)
        use_gpu_enc = (
            self.config_service.get_config_value("gpu_acceleration", self.using_gpu)
            if self.config_service
            else self.using_gpu
        )
        process_video_frames(
            ff,
            src_path,
            out_path,
            _transform,
            progress=progress,
            cancelled=cancelled,
            use_gpu=bool(use_gpu_enc),
        )
        return out_path


# =============================================================================
# 6. 摄像头实时换脸双线程零积压引擎（采集线程 + 最新帧丢帧推理线程 + 实时录制/抓拍）
# =============================================================================


def encode_frame_jpeg_bytes(bgr: np.ndarray, quality: int = 82, max_side: int = 960) -> bytes:
    """将 BGR 帧快速编码为 JPEG 字节流（同时供 UI 预览与本地 HTTP-MJPEG 推流零拷贝复用）。"""
    h, w = bgr.shape[:2]
    if max(h, w) > max_side:
        scale = float(max_side) / float(max(h, w))
        bgr = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return b""
    return buf.tobytes()


def encode_frame_jpeg_data_url(bgr: np.ndarray, quality: int = 82, max_side: int = 960) -> str:
    """将 BGR 帧快速编码为 `data:image/jpeg;base64,...` 供 Flet 实时画面刷新。"""
    raw = encode_frame_jpeg_bytes(bgr, quality=quality, max_side=max_side)
    if not raw:
        return ""
    return f"data:image/jpeg;base64,{base64.b64encode(raw).decode('ascii')}"


# =============================================================================
# 6B. 实时直播推流引擎（本地免配置 HTTP-MJPEG 流 + FFmpeg RTMP/RTMPS/SRT/UDP/RTSP 推流）
# =============================================================================


def build_stream_target_url(server_url: str, stream_key: str = "") -> str:
    """拼接推流服务器地址与串流密钥，并校验支持的推流协议。"""
    base = (server_url or "").strip()
    key = (stream_key or "").strip()
    if not base:
        raise ValueError("请输入推流地址（如 rtmp://... 或 udp://127.0.0.1:12345 或 srt://...）")
    lower = base.lower()
    if not lower.startswith(("rtmp://", "rtmps://", "srt://", "udp://", "rtsp://")):
        raise ValueError("推流地址需以 rtmp://、rtmps://、srt://、udp:// 或 rtsp:// 开头")
    if key:
        if base.endswith(("?", "&")):
            return f"{base}{key}"
        return f"{base.rstrip('/')}/{key.lstrip('/')}"
    return base


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class LocalMjpegStreamServer:
    """免配置本地 HTTP-MJPEG 低延迟直播源（OBS「媒体源 / 浏览器源」或 VLC 一键直连，最小化窗口亦不黑屏）。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 18790, max_clients: int = 4) -> None:
        self.host = host
        self.port = int(port)
        self.max_clients = max(1, int(max_clients))
        self._token = secrets.token_urlsafe(24)
        self._cond = threading.Condition()
        self._latest_jpeg: bytes = b""
        self._seq: int = 0
        self._running = False
        self._clients: int = 0
        self._httpd: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def token(self) -> str:
        return self._token

    @property
    def is_running(self) -> bool:
        return self._running and self._httpd is not None

    @property
    def client_count(self) -> int:
        return self._clients

    @property
    def stream_url(self) -> str:
        disp_host = "127.0.0.1" if self.host in ("0.0.0.0", "::") else self.host
        return f"http://{disp_host}:{self.port}/stream.mjpg?token={self._token}"

    def start(self) -> str:
        self.stop()
        outer = self
        if self.host in ("0.0.0.0", "::"):
            logger.warning("AI 换脸 MJPEG 服务绑定到 %s（局域网可达），已启用会话令牌鉴权与并发上限", self.host)

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def _is_origin_allowed(self) -> bool:
                origin = (self.headers.get("Origin") or "").strip()
                if not origin:
                    return True
                try:
                    parsed = urlparse(origin)
                    origin_host = (parsed.hostname or "").lower()
                    host_hdr = (self.headers.get("Host") or "").split(":", 1)[0].strip().lower()
                    if origin_host and host_hdr and origin_host == host_hdr:
                        return True
                    if outer.host in ("127.0.0.1", "::1", "localhost") and origin_host in ("127.0.0.1", "localhost", "::1"):
                        return True
                except Exception:
                    return False
                return False

            def _is_token_valid(self, query: str) -> bool:
                params = parse_qs(query)
                candidate = (params.get("token", [""])[0] or self.headers.get("X-Stream-Token") or "").strip()
                if not candidate:
                    return False
                return secrets.compare_digest(candidate, outer._token)

            def do_GET(self) -> None:
                if not self._is_origin_allowed():
                    self.send_error(403, "Cross-origin request rejected")
                    return
                parsed_req = urlparse(self.path)
                path = parsed_req.path
                if not self._is_token_valid(parsed_req.query):
                    self.send_error(403, "Missing or invalid stream token")
                    return

                if path in ("/", "/index.html"):
                    html = (
                        "<!doctype html><html><head><meta charset='utf-8'>"
                        "<title>MTools AI FaceSwap Live</title>"
                        "<style>html,body{margin:0;padding:0;width:100%;height:100%;background:#000;overflow:hidden;"
                        "display:flex;align-items:center;justify-content:center;}"
                        "img{width:100vw;height:100vh;object-fit:contain;}</style></head>"
                        f"<body><img src='/stream.mjpg?token={outer._token}' alt='live'/></body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html)
                    return

                if path == "/health":
                    payload = json.dumps({"ok": True, "clients": outer._clients, "seq": outer._seq}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if path not in ("/stream.mjpg", "/live.mjpg"):
                    self.send_error(404)
                    return

                with outer._cond:
                    if outer._clients >= outer.max_clients:
                        self.send_error(429, "Too many stream clients")
                        return
                    outer._clients += 1

                try:
                    self.send_response(200)
                    self.send_header("Age", "0")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, pre-check=0, post-check=0, max-age=0")
                    self.send_header("Pragma", "no-cache")
                    self.send_header("Connection", "close")
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.end_headers()

                    last_sent = -1
                    while outer._running:
                        with outer._cond:
                            if outer._seq == last_sent:
                                outer._cond.wait(timeout=0.5)
                            if not outer._running:
                                break
                            if outer._seq == last_sent or not outer._latest_jpeg:
                                continue
                            jpg = outer._latest_jpeg
                            last_sent = outer._seq
                        header = (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                        )
                        self.wfile.write(header)
                        self.wfile.write(jpg)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with outer._cond:
                        outer._clients = max(0, outer._clients - 1)

        httpd = _ReusableThreadingHTTPServer((self.host, self.port), _Handler)
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._running = True
        self._thread = threading.Thread(target=httpd.serve_forever, name="FaceSwapMjpegHTTP", daemon=True)
        self._thread.start()

        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register("faceswap_mjpeg_stream", self.stop)
        logger.info("AI 换脸本地 HTTP-MJPEG 推流已启动: %s", self.stream_url)
        return self.stream_url

    def push_jpeg(self, jpeg_bytes: bytes) -> None:
        if not self._running or not jpeg_bytes:
            return
        with self._cond:
            self._latest_jpeg = jpeg_bytes
            self._seq += 1
            self._cond.notify_all()

    def stop(self) -> None:
        self._running = False
        with self._cond:
            self._cond.notify_all()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        try:
            from utils.lifecycle import AppLifecycleRegistry
            AppLifecycleRegistry.unregister("faceswap_mjpeg_stream")
        except Exception:
            pass


class FFmpegLivePusher:
    """基于 FFmpeg 零阻塞单槽缓冲的实时 RTMP / RTMPS / SRT / UDP / RTSP 直播推流器。"""

    def __init__(
        self,
        ffmpeg_path: str,
        target_url: str,
        width: int,
        height: int,
        *,
        fps: int = 25,
        bitrate: str = "2500k",
        hw_encoder: str = "",
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.target_url = target_url
        self.width = max(2, int(width) & ~1)
        self.height = max(2, int(height) & ~1)
        self.fps = max(10, min(60, int(fps)))
        self.bitrate = bitrate or "2500k"
        self.hw_encoder = hw_encoder
        self.on_error = on_error

        self._lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._stop_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._err_file = None
        self._thread: Optional[threading.Thread] = None

    @property
    def is_running(self) -> bool:
        return (
            not self._stop_event.is_set()
            and self._thread is not None
            and self._thread.is_alive()
        )

    def _build_command(self, encoder: str) -> List[str]:
        lower_url = self.target_url.lower()
        is_rtmp = lower_url.startswith(("rtmp://", "rtmps://"))
        gop = max(20, self.fps * 2)
        try:
            kbps = int(str(self.bitrate).lower().rstrip("k"))
        except ValueError:
            kbps = 2500
        bufsize = f"{kbps * 2}k"

        cmd: List[str] = [
            self.ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{self.width}x{self.height}",
            "-r",
            str(self.fps),
            "-i",
            "pipe:0",
        ]
        # B站/抖音/YouTube 等 RTMP 直播平台要求 FLV 流中必须包含 AAC 音轨才会正常出画面
        if is_rtmp:
            cmd += [
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100",
            ]

        if encoder == "h264_nvenc":
            cmd += ["-c:v", "h264_nvenc", "-preset", "p2", "-tune", "ull"]
        elif encoder == "h264_videotoolbox":
            cmd += ["-c:v", "h264_videotoolbox", "-realtime", "true"]
        elif encoder == "h264_qsv":
            cmd += ["-c:v", "h264_qsv", "-preset", "veryfast"]
        elif encoder == "h264_amf":
            cmd += ["-c:v", "h264_amf", "-usage", "ultralowlatency"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency"]

        cmd += [
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            self.bitrate,
            "-maxrate",
            self.bitrate,
            "-bufsize",
            bufsize,
            "-g",
            str(gop),
        ]

        if is_rtmp:
            cmd += ["-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-f", "flv", "-flvflags", "no_duration_filesize"]
        elif lower_url.startswith("rtsp://"):
            cmd += ["-f", "rtsp", "-rtsp_transport", "tcp"]
        else:
            cmd += ["-f", "mpegts"]

        cmd.append(self.target_url)
        return cmd

    def start(self, initial_frame: Optional[np.ndarray] = None) -> None:
        self.stop()
        self._stop_event.clear()
        if initial_frame is not None:
            self.push_frame(initial_frame)
        self._thread = threading.Thread(target=self._push_loop, name="FaceSwapFFmpegPush", daemon=True)
        self._thread.start()
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register("faceswap_ffmpeg_push", self.stop)

    def push_frame(self, bgr: np.ndarray) -> None:
        if self._stop_event.is_set() or bgr is None:
            return
        h, w = bgr.shape[:2]
        if w != self.width or h != self.height:
            bgr = cv2.resize(bgr, (self.width, self.height), interpolation=cv2.INTER_LINEAR)
        with self._lock:
            self._latest_frame = np.ascontiguousarray(bgr)

    def _spawn(self, encoder: str) -> subprocess.Popen:
        self._err_file = tempfile.TemporaryFile()
        cmd = self._build_command(encoder)
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stderr=self._err_file,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _redact_url(self, text: str) -> str:
        if not text:
            return text
        out = text
        full = (self.target_url or "").strip()
        if full:
            parsed = urlparse(full)
            base_only = f"{parsed.scheme}://{parsed.netloc}/***" if parsed.scheme and parsed.netloc else "***"
            out = out.replace(full, base_only)
            # Also redact trailing path segment / query token if echoed separately
            if parsed.path and len(parsed.path.strip("/").split("/")) > 1:
                secret_tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
                if len(secret_tail) >= 4:
                    out = out.replace(secret_tail, "***")
            if parsed.query:
                out = out.replace(parsed.query, "***")
        return out

    def _read_stderr(self) -> str:
        if self._err_file is None:
            return ""
        try:
            self._err_file.seek(0)
            raw = self._err_file.read()
            return self._redact_url(raw.decode("utf-8", errors="replace").strip())
        except Exception:
            return ""

    def _cleanup_proc(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            err_file = self._err_file
            self._err_file = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                pass
        if err_file is not None:
            try:
                err_file.close()
            except Exception:
                pass

    def _push_loop(self) -> None:
        encoders_to_try = [self.hw_encoder, "libx264"] if (self.hw_encoder and self.hw_encoder != "libx264") else ["libx264"]
        interval = 1.0 / float(self.fps)

        for attempt_idx, enc in enumerate(encoders_to_try):
            if self._stop_event.is_set():
                break
            started_at = time.monotonic()
            try:
                proc = self._spawn(enc)
                with self._lock:
                    self._proc = proc
                next_tick = time.perf_counter()
                while not self._stop_event.is_set():
                    if proc.poll() is not None:
                        raise RuntimeError(self._read_stderr() or f"FFmpeg 退出码 {proc.returncode}")
                    with self._lock:
                        frame = self._latest_frame
                    if frame is not None and proc.stdin is not None:
                        proc.stdin.write(frame.data)
                    next_tick += interval
                    sleep_s = next_tick - time.perf_counter()
                    if sleep_s > 0.002:
                        time.sleep(sleep_s)
                    elif sleep_s < -0.25:
                        next_tick = time.perf_counter()
                break
            except Exception as exc:
                err_detail = self._redact_url(self._read_stderr() or str(exc))
                self._cleanup_proc()
                if self._stop_event.is_set():
                    break
                # 若硬件编码器启动 2 秒内立即失败，自动回退 libx264 重试一次
                if attempt_idx == 0 and len(encoders_to_try) > 1 and (time.monotonic() - started_at) < 2.5:
                    logger.warning("硬件推流编码器 %s 启动失败 (%s)，自动回退 libx264 极速推流", enc, err_detail)
                    continue
                logger.error("FFmpeg 直播推流中断: %s", err_detail)
                if self.on_error:
                    short_err = err_detail.splitlines()[-1] if err_detail else "连接推流服务器失败"
                    self.on_error(f"直播推流已断开：{short_err}")
                break
        self._cleanup_proc()

    def stop(self) -> None:
        self._stop_event.set()
        # 先结束进程解除 _push_loop 可能存在的 stdin.write 阻塞，再等待线程退出后再关闭管道
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        self._cleanup_proc()
        try:
            from utils.lifecycle import AppLifecycleRegistry
            AppLifecycleRegistry.unregister("faceswap_ffmpeg_push")
        except Exception:
            pass


def probe_available_cameras(max_devices: int = 4, config_service: Any = None) -> List[Tuple[int, str]]:
    """探测主机可用的物理或虚拟摄像头索引与真实设备名（静默快速探测，不抢占前台焦点）。"""
    found: List[Tuple[int, str]] = []
    is_darwin = sys.platform == "darwin"
    if is_darwin:
        try:
            from services.ffmpeg_service import FFmpegService

            ff = FFmpegService(config_service)
            ok, _ = ff.is_ffmpeg_available()
            ff_bin = ff.get_ffmpeg_path() if ok else None
            if ff_bin:
                cp = subprocess.run(
                    [ff_bin, "-hide_banner", "-nostdin", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                )
                in_video = False
                for line in (cp.stderr or "").splitlines():
                    if "AVFoundation video devices" in line:
                        in_video = True
                        continue
                    if "AVFoundation audio devices" in line:
                        break
                    if not in_video:
                        continue
                    m = re.search(r"\]\s*\[(\d+)\]\s*(.+)$", line)
                    if not m:
                        continue
                    idx = int(m.group(1))
                    name = m.group(2).strip()
                    if "capture screen" in name.lower():
                        continue
                    found.append((idx, f"#{idx} · {name}"))
                if found:
                    return found[: max(1, int(max_devices))]
        except Exception:
            pass
        os.environ.setdefault("OPENCV_AVFOUNDATION_SKIP_AUTH", "1")
    backend = cv2.CAP_AVFOUNDATION if is_darwin else cv2.CAP_ANY
    if os.name == "nt":
        backend = getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)
    for idx in range(max_devices):
        cap = None
        try:
            cap = cv2.VideoCapture(idx, backend) if backend != cv2.CAP_ANY else cv2.VideoCapture(idx)
            if cap is not None and cap.isOpened():
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                res_hint = f" ({w}×{h})" if w > 0 and h > 0 else ""
                found.append((idx, f"摄像头 #{idx}{res_hint}"))
        except Exception:
            pass
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    if not found:
        found.append((0, "默认摄像头 #0"))
    return found


class LiveCamSwapRunner:
    """双线程零积压帧级精确摄像头实时换脸调度器。

    - 采集线程持续读取摄像头最新帧，覆盖单槽缓冲 `_latest_raw`（永不积压历史帧延迟）；
    - 推理线程始终在当前最新原帧上执行 640×640 全精度关键点检测与 InSwapper 换脸（确保姿态、视线、下颌与真实说话口型 100% 像素级对齐，无跨帧贴图重影）。
    """

    def __init__(
        self,
        on_frame: Callable[[str, float, Tuple[int, int]], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._frame_event = threading.Event()
        self._state_lock = threading.Lock()

        self._latest_raw: Optional[np.ndarray] = None
        self._latest_raw_seq: int = 0
        self._latest_output_bgr: Optional[np.ndarray] = None

        self._service: Optional[FaceSwapService] = None
        self._source: Optional[SourceFaceProfile] = None
        self._mirror: bool = True
        self._swap_enabled: bool = True
        self._keep_mouth: bool = True
        self._enhance_face: bool = False
        self._enhance_weight: float = 0.7
        self._color_correction: float = 0.45
        self._sharpen: float = 0.22
        self._target_mode: str = "largest"
        self._detect_interval: int = 2
        self._ai_watermark: bool = False

        self._capture_thread: Optional[threading.Thread] = None
        self._infer_thread: Optional[threading.Thread] = None
        self._recorder: Optional[cv2.VideoWriter] = None
        self._record_path: Optional[Path] = None
        self._mjpeg_server: Optional[LocalMjpegStreamServer] = None
        self._ffmpeg_pusher: Optional[FFmpegLivePusher] = None
        self._stream_label: str = ""
        self._fps: float = 0.0
        self._swap_active: bool = False

    @property
    def is_running(self) -> bool:
        return self._capture_thread is not None and self._capture_thread.is_alive()

    @property
    def swap_active(self) -> bool:
        return self._swap_active

    @property
    def is_recording(self) -> bool:
        with self._state_lock:
            return self._recorder is not None

    @property
    def is_streaming(self) -> bool:
        with self._state_lock:
            mjpeg_ok = self._mjpeg_server is not None and self._mjpeg_server.is_running
            ff_ok = self._ffmpeg_pusher is not None and self._ffmpeg_pusher.is_running
            return bool(mjpeg_ok or ff_ok)

    @property
    def stream_label(self) -> str:
        with self._state_lock:
            return self._stream_label if self.is_streaming else ""

    def update_params(
        self,
        *,
        service: Optional[FaceSwapService] = None,
        source: Optional[SourceFaceProfile] = None,
        mirror: Optional[bool] = None,
        swap_enabled: Optional[bool] = None,
        keep_mouth: Optional[bool] = None,
        enhance_face: Optional[bool] = None,
        enhance_weight: Optional[float] = None,
        color_correction: Optional[float] = None,
        sharpen: Optional[float] = None,
        target_mode: Optional[str] = None,
        detect_interval: Optional[int] = None,
        ai_watermark: Optional[bool] = None,
    ) -> None:
        with self._state_lock:
            if service is not None:
                self._service = service
            if source is not None:
                self._source = source
            if mirror is not None:
                self._mirror = bool(mirror)
            if swap_enabled is not None:
                self._swap_enabled = bool(swap_enabled)
            if keep_mouth is not None:
                self._keep_mouth = bool(keep_mouth)
            if enhance_face is not None:
                self._enhance_face = bool(enhance_face)
            if enhance_weight is not None:
                self._enhance_weight = float(enhance_weight)
            if color_correction is not None:
                self._color_correction = float(color_correction)
            if sharpen is not None:
                self._sharpen = float(sharpen)
            if target_mode is not None:
                self._target_mode = str(target_mode)
            if detect_interval is not None:
                self._detect_interval = max(1, int(detect_interval))
            if ai_watermark is not None:
                self._ai_watermark = bool(ai_watermark)

    def start(
        self,
        camera_index: int = 0,
        width: int = 1280,
        height: int = 720,
    ) -> None:
        self.stop()
        self._stop_event.clear()
        self._frame_event.clear()
        self._latest_raw = None
        self._latest_raw_seq = 0
        self._fps = 0.0
        self._swap_active = False

        self._capture_thread = threading.Thread(
            target=self._capture_loop,
            args=(int(camera_index), int(width), int(height)),
            name="FaceSwapCamCapture",
            daemon=True,
        )
        self._infer_thread = threading.Thread(
            target=self._infer_loop,
            name="FaceSwapCamInfer",
            daemon=True,
        )
        self._capture_thread.start()
        self._infer_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._frame_event.set()
        self.stop_streaming()
        self.stop_recording()
        for t in (self._capture_thread, self._infer_thread):
            if t is not None and t.is_alive():
                t.join(timeout=5.0)
        self._capture_thread = None
        self._infer_thread = None

    def start_mjpeg_stream(self, host: str = "127.0.0.1", port: int = 18790) -> str:
        self.stop_streaming()
        srv = LocalMjpegStreamServer(host=host, port=int(port))
        url = srv.start()
        with self._state_lock:
            self._mjpeg_server = srv
            self._stream_label = url
            if self._latest_output_bgr is not None:
                srv.push_jpeg(encode_frame_jpeg_bytes(self._latest_output_bgr, quality=85, max_side=1280))
        return url

    def start_ffmpeg_stream(
        self,
        ffmpeg_path: str,
        target_url: str,
        *,
        fps: int = 25,
        bitrate: str = "2500k",
        hw_encoder: str = "",
        on_stream_error: Optional[Callable[[str], None]] = None,
    ) -> str:
        self.stop_streaming()
        with self._state_lock:
            if self._latest_output_bgr is not None:
                h, w = self._latest_output_bgr.shape[:2]
                init_frame = self._latest_output_bgr.copy()
            elif self._latest_raw is not None:
                h, w = self._latest_raw.shape[:2]
                init_frame = self._latest_raw.copy()
            else:
                w, h = 1280, 720
                init_frame = None

        pusher = FFmpegLivePusher(
            ffmpeg_path=ffmpeg_path,
            target_url=target_url,
            width=w,
            height=h,
            fps=fps,
            bitrate=bitrate,
            hw_encoder=hw_encoder,
            on_error=on_stream_error,
        )
        pusher.start(initial_frame=init_frame)
        scheme = target_url.split("://", 1)[0].upper()
        with self._state_lock:
            self._ffmpeg_pusher = pusher
            self._stream_label = f"{scheme} 推流中"
        return target_url

    def stop_streaming(self) -> None:
        with self._state_lock:
            mjpeg = self._mjpeg_server
            ff = self._ffmpeg_pusher
            self._mjpeg_server = None
            self._ffmpeg_pusher = None
            self._stream_label = ""
        if mjpeg is not None:
            mjpeg.stop()
        if ff is not None:
            ff.stop()

    def take_snapshot(self, out_path: Path) -> Path:
        with self._state_lock:
            frame = None if self._latest_output_bgr is None else self._latest_output_bgr.copy()
            wm = self._ai_watermark
        if frame is None:
            raise RuntimeError("当前尚无可用的摄像头画面帧")
        imwrite_unicode(out_path, frame, ai_watermark=wm)
        return out_path

    def start_recording(self, out_path: Path, fps: float = 24.0) -> Path:
        with self._state_lock:
            if self._latest_output_bgr is None:
                raise RuntimeError("请等待摄像头画面就绪后再开始录制")
            h, w = self._latest_output_bgr.shape[:2]
            if self._recorder is not None:
                self._recorder.release()
                self._recorder = None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(str(out_path), fourcc, max(8.0, min(30.0, float(fps or 20.0))), (w, h))
            if not writer.isOpened():
                raise RuntimeError(f"无法创建视频录制文件: {out_path}")
            self._recorder = writer
            self._record_path = out_path
            return out_path

    def stop_recording(self) -> Optional[Path]:
        with self._state_lock:
            path = self._record_path
            if self._recorder is not None:
                try:
                    self._recorder.release()
                except Exception:
                    pass
                self._recorder = None
            self._record_path = None
            return path

    def _try_run_macos_ffmpeg_isolated_camera(self, camera_index: int, width: int, height: int) -> bool:
        """打包版 macOS `.app` 环境下的进程隔离摄像头采集（借由独立 FFmpeg `avfoundation` 子进程消除 CoreML ANE 争抢）。

        关键细节：
        1. 必须传入 `-fps_mode passthrough`，否则 `avfoundation` 的 `1000k tbr` 微秒时基会导致 FFmpeg 按 1,000,000 FPS
           恒定帧率将首帧重复复制数万份（导致 FPS 正常计数但画面完全静止）；
        2. 优先请求原生 `-video_size WxH`；若设备不支持该档原生尺寸（如竖屏连续互通相机），自动降级为保持长宽比留黑边的
           `force_original_aspect_ratio=decrease` 缩放，杜绝人脸被横向压扁拉伸。
        """
        try:
            from services.ffmpeg_service import FFmpegService

            svc = self._service
            ff = FFmpegService(getattr(svc, "config_service", None))
            ok, _ = ff.is_ffmpeg_available()
            if not ok:
                return False
            ffmpeg_bin = ff.get_ffmpeg_path()
            if not ffmpeg_bin:
                return False
        except Exception:
            return False

        w = max(2, int(width) & ~1)
        h = max(2, int(height) & ~1)
        frame_bytes = w * h * 3

        def _stream_once(use_native_size: bool) -> tuple[bool, bool]:
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                "-f",
                "avfoundation",
                "-framerate",
                "30",
            ]
            if use_native_size:
                cmd.extend(["-video_size", f"{w}x{h}"])
            cmd.extend([
                "-i",
                f"{int(camera_index)}:none",
                "-fps_mode",
                "passthrough",
            ])
            if not use_native_size:
                cmd.extend([
                    "-vf",
                    f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black",
                ])
            cmd.extend([
                "-pix_fmt",
                "bgr24",
                "-f",
                "rawvideo",
                "pipe:1",
            ])

            proc: Optional[subprocess.Popen] = None
            got_first = False
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=frame_bytes * 2,
                )
                while not self._stop_event.is_set():
                    if proc.stdout is None:
                        break
                    buf = proc.stdout.read(frame_bytes)
                    if not buf or len(buf) < frame_bytes:
                        break
                    got_first = True
                    frame = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3)).copy()
                    with self._state_lock:
                        mirror = self._mirror
                    if mirror:
                        frame = cv2.flip(frame, 1)
                    with self._state_lock:
                        self._latest_raw = frame
                        self._latest_raw_seq += 1
                    self._frame_event.set()
                return self._stop_event.is_set(), got_first
            except Exception as exc:
                logger.debug("FFmpeg avfoundation 隔离采集异常 (native=%s): %s", use_native_size, exc)
                return False, got_first
            finally:
                if proc is not None:
                    try:
                        if proc.stdout:
                            proc.stdout.close()
                    except Exception:
                        pass
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.2)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass

        clean_stopped, got_any = _stream_once(use_native_size=True)
        if clean_stopped:
            return True
        if not got_any and not self._stop_event.is_set():
            clean_stopped, _ = _stream_once(use_native_size=False)
            if clean_stopped:
                return True
        return False

    def _try_run_macos_isolated_camera(self, camera_index: int, width: int, height: int) -> bool:
        """macOS 专用进程隔离零拷贝 `mmap` 摄像头采集：

        规避 `AVCaptureSession` 与 ONNX Runtime `CoreMLExecutionProvider` 同进程共享 GCD/IOKit 队列引发的
        2 倍以上 ANE 降速（实测从 10 FPS 提升至 ~20 FPS）；打包版自动尝试独立 FFmpeg 子进程采集，失败则无缝回退进程内采集。
        """
        if sys.platform != "darwin":
            return False
        exe_name = Path(sys.executable).name.lower()
        if not exe_name.startswith("python"):
            return self._try_run_macos_ffmpeg_isolated_camera(camera_index, width, height)

        slot_bytes = max(int(width), 1920) * max(int(height), 1080) * 3
        total_bytes = 32 + slot_bytes * 2
        fd, mmap_path_str = tempfile.mkstemp(prefix="mtools_cam_", suffix=".shm")
        mmap_path = Path(mmap_path_str)
        mm: Optional[mmap.mmap] = None
        proc: Optional[subprocess.Popen] = None
        try:
            os.ftruncate(fd, total_bytes)
            mm = mmap.mmap(fd, total_bytes, access=mmap.ACCESS_WRITE)
            os.close(fd)
            fd = -1
            struct.pack_into("<QIIII", mm, 0, 0, 0, 0, 0, 0)

            worker_script = (
                "import mmap, os, select, struct, sys, time, cv2\n"
                "os.environ['OPENCV_AVFOUNDATION_SKIP_AUTH'] = '1'\n"
                "p, idx, req_w, req_h, slot_sz = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])\n"
                "f = open(p, 'r+b')\n"
                "mm = mmap.mmap(f.fileno(), 32 + slot_sz * 2, access=mmap.ACCESS_WRITE)\n"
                "cap = cv2.VideoCapture(idx, cv2.CAP_AVFOUNDATION)\n"
                "if cap is None or not cap.isOpened():\n"
                "    if cap is not None: cap.release()\n"
                "    cap = cv2.VideoCapture(idx)\n"
                "if cap is None or not cap.isOpened():\n"
                "    if cap is not None: cap.release()\n"
                "    struct.pack_into('<QIIII', mm, 0, 0, 0, 0, 0, 2)\n"
                "    mm.close(); f.close(); sys.exit(2)\n"
                "cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(req_w))\n"
                "cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(req_h))\n"
                "cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)\n"
                "seq = 0\n"
                "try:\n"
                "    while True:\n"
                "        r, _, _ = select.select([sys.stdin], [], [], 0.0)\n"
                "        if r and not sys.stdin.read(1):\n"
                "            break\n"
                "        ok, frame = cap.read()\n"
                "        if not ok or frame is None:\n"
                "            time.sleep(0.01)\n"
                "            continue\n"
                "        h, w = frame.shape[:2]\n"
                "        nbytes = h * w * 3\n"
                "        if nbytes <= slot_sz:\n"
                "            slot = seq & 1\n"
                "            off = 32 + slot * slot_sz\n"
                "            mm[off:off + nbytes] = frame.reshape(-1).data\n"
                "            seq += 1\n"
                "            struct.pack_into('<QIIII', mm, 0, seq, w, h, slot, 1)\n"
                "finally:\n"
                "    cap.release(); mm.close(); f.close()\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", worker_script, str(mmap_path), str(camera_index), str(width), str(height), str(slot_bytes)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            deadline = time.monotonic() + 4.0
            ready = False
            while not self._stop_event.is_set() and time.monotonic() < deadline:
                seq, w, h, slot, st = struct.unpack_from("<QIIII", mm, 0)
                if st == 1 and seq > 0 and w > 0 and h > 0:
                    ready = True
                    break
                if st == 2 or proc.poll() is not None:
                    break
                time.sleep(0.015)

            if not ready:
                return False

            seen_seq = 0
            while not self._stop_event.is_set():
                if proc.poll() is not None:
                    break
                seq, w, h, slot, st = struct.unpack_from("<QIIII", mm, 0)
                if st == 1 and seq != seen_seq and w > 0 and h > 0:
                    seen_seq = seq
                    off = 32 + (slot & 1) * slot_bytes
                    frame = np.ndarray((h, w, 3), dtype=np.uint8, buffer=mm, offset=off).copy()
                    with self._state_lock:
                        mirror = self._mirror
                    if mirror:
                        frame = cv2.flip(frame, 1)
                    with self._state_lock:
                        self._latest_raw = frame
                        self._latest_raw_seq += 1
                    self._frame_event.set()
                else:
                    time.sleep(0.006)
            return True
        except Exception as exc:
            logger.debug("进程隔离摄像头采集回退默认模式: %s", exc)
            return False
        finally:
            if proc is not None:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.2)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            if mm is not None:
                try:
                    mm.close()
                except Exception:
                    pass
            if fd >= 0:
                try:
                    os.close(fd)
                except Exception:
                    pass
            try:
                mmap_path.unlink(missing_ok=True)
            except Exception:
                pass

    def _capture_loop(self, camera_index: int, width: int, height: int) -> None:
        if self._try_run_macos_isolated_camera(camera_index, width, height):
            self._frame_event.set()
            return

        cap = None
        try:
            if os.name == "nt" and hasattr(cv2, "CAP_DSHOW"):
                cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)
            elif hasattr(os, "uname") and os.uname().sysname == "Darwin":
                os.environ.setdefault("OPENCV_AVFOUNDATION_SKIP_AUTH", "1")
                cap = cv2.VideoCapture(camera_index, cv2.CAP_AVFOUNDATION)
            else:
                cap = cv2.VideoCapture(camera_index)

            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                cap = cv2.VideoCapture(camera_index)
            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                    cap = None
                if self.on_error:
                    self.on_error(f"无法打开摄像头 #{camera_index}，请检查系统摄像头权限或设备连接")
                self._stop_event.set()
                self._frame_event.set()
                return

            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.012)
                    continue
                with self._state_lock:
                    mirror = self._mirror
                if mirror:
                    frame = cv2.flip(frame, 1)
                with self._state_lock:
                    self._latest_raw = frame
                    self._latest_raw_seq += 1
                self._frame_event.set()
        except Exception as exc:
            logger.error("摄像头采集异常: %s", exc)
            if self.on_error:
                self.on_error(f"摄像头采集异常：{exc}")
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            self._frame_event.set()

    def _infer_loop(self) -> None:
        tracker = FaceTrackState(detect_interval=2)
        last_seq = -1
        prev_tick = time.perf_counter()

        while not self._stop_event.is_set():
            self._frame_event.wait(timeout=0.08)
            self._frame_event.clear()
            if self._stop_event.is_set():
                break

            with self._state_lock:
                if self._latest_raw is None or self._latest_raw_seq == last_seq:
                    continue
                raw = self._latest_raw
                last_seq = self._latest_raw_seq
                svc = self._service
                src = self._source
                do_swap = self._swap_enabled and (svc is not None) and (src is not None)
                keep_mouth = self._keep_mouth
                enhance_face = self._enhance_face
                enhance_weight = self._enhance_weight
                color_corr = self._color_correction
                sharpen = self._sharpen
                target_mode = self._target_mode
                det_interval = self._detect_interval
                wm = self._ai_watermark
                self._swap_active = bool(do_swap)

            tracker.detect_interval = det_interval
            try:
                if do_swap:
                    out_bgr = svc.swap_frame(
                        raw,
                        src,
                        target_mode=target_mode,
                        keep_mouth=keep_mouth,
                        enhance_face=enhance_face,
                        enhance_weight=enhance_weight,
                        color_correction=color_corr,
                        sharpen=sharpen,
                        tracker=tracker,
                        ai_watermark=wm,
                    )
                else:
                    out_bgr = add_ai_corner_badge(raw) if wm else raw

                now = time.perf_counter()
                dt = max(1e-4, now - prev_tick)
                prev_tick = now
                inst_fps = 1.0 / dt
                self._fps = inst_fps if self._fps <= 0.1 else (0.80 * self._fps + 0.20 * inst_fps)

                with self._state_lock:
                    self._latest_output_bgr = out_bgr
                    mjpeg_srv = self._mjpeg_server
                    ff_push = self._ffmpeg_pusher
                    if self._recorder is not None:
                        try:
                            self._recorder.write(out_bgr)
                        except Exception:
                            pass

                if ff_push is not None and ff_push.is_running:
                    ff_push.push_frame(out_bgr)

                mjpeg_active = mjpeg_srv is not None and mjpeg_srv.is_running
                jpg_bytes = encode_frame_jpeg_bytes(
                    out_bgr,
                    quality=86,
                    max_side=1280,
                )
                if mjpeg_active and jpg_bytes:
                    mjpeg_srv.push_jpeg(jpg_bytes)
                if jpg_bytes and not self._stop_event.is_set():
                    data_url = f"data:image/jpeg;base64,{base64.b64encode(jpg_bytes).decode('ascii')}"
                    self.on_frame(data_url, self._fps, (out_bgr.shape[1], out_bgr.shape[0]))
            except Exception as exc:
                logger.warning("实时换脸帧处理异常: %s", exc)
                time.sleep(0.02)
