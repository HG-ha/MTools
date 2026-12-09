# -*- coding: utf-8 -*-
"""零泄漏本地大模型与生图运行时引擎服务 (LocalAiEngineService)。

统一调度：
1. llama-server (llama.cpp)：驱动文本对话、深度思考 (<think> / reasoning_content)、多模态看图问答、文档解析与 SVG 生成，
   同时暴露标准本地 OpenAI 兼容接口 (/v1/chat/completions) 供本软件「文本翻译」「视频配字幕」及外部工具直接复用。
2. sd-cli (stable-diffusion.cpp)：驱动本地 GGUF 文生图与图生图 (Z-Image / FLUX / SD3.5 / SDXL)，出图完毕即刻释放显存。

防泄漏与高可靠保障：
- 所有子进程纳入独立进程组并注册到 AppLifecycleRegistry，主程序退出、卸载模型或热升级引擎时 100% 清理句柄与显存。
- 子进程管道由轻量守护线程抽干至定长 deque(maxlen=80)，杜绝长时运行管道塞满死锁或内存膨胀。
- 自动识别旧引擎遇到新架构时的 unknown model architecture 报错，抛出 EngineUpgradeRequiredError 引导一键自愈升级。
"""

from __future__ import annotations

import base64
from collections import deque
import html
import io
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional, Sequence

import httpx
from PIL import Image, ImageOps

from services.extension_store import get_extension_store
from utils.lifecycle import AppLifecycleRegistry


class EngineNotInstalledError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


class EngineUpgradeRequiredError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


def split_think_and_answer(raw_text: str) -> tuple[str, str]:
    """拆分模型输出中的 <think>...</think> 推理链与正式回答（兼容流式未闭合半标签）。"""
    text = raw_text or ""
    if "<think>" not in text:
        return "", text.strip()
    after_open = text.split("<think>", 1)[1]
    if "</think>" in after_open:
        think_part, ans_part = after_open.split("</think>", 1)
        return think_part.strip(), ans_part.strip()
    return after_open.strip(), ""


def extract_svg_block(text: str) -> str:
    """提取回复中的完整 <svg>...</svg> 代码片段并剔除潜在脚本标签。"""
    m = re.search(r"(<svg\b[^>]*>.*?</svg>)", text or "", flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    svg = m.group(1)
    svg = re.sub(r"<script\b[^>]*>.*?</script>", "", svg, flags=re.IGNORECASE | re.DOTALL)
    return svg.strip()


def _load_normalized_rgb_image(image_path: Path) -> Image.Image:
    """加载本地图片并完成 EXIF 方向校正、透明通道纯白底合成与标准 RGB 转换。"""
    with Image.open(image_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            return Image.alpha_composite(white_bg, rgba).convert("RGB")
        return im.convert("RGB")


def compute_adaptive_vlm_image_max_side(base_max_side: int, total_visual_items: int) -> int:
    """按单轮并发图片+视频帧总量阶梯式收敛单图长边，防止多图撑爆视觉 KV Cache。"""
    n = max(1, int(total_visual_items))
    base = max(512, int(base_max_side or 1536))
    if n <= 2:
        return base
    if n <= 4:
        return min(base, 1152)
    if n <= 8:
        return min(base, 896)
    return min(base, 768)


def encode_image_for_vlm(image_path: Path, *, max_side: int = 1536) -> str:
    """将本地图片校正方向、白底去透明、缩放至合理长边并编码为 JPEG Data URI。"""
    rgb = _load_normalized_rgb_image(Path(image_path))
    w, h = rgb.size
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    buf.close()
    return f"data:image/jpeg;base64,{b64}"


def encode_image_for_unlimited_svg(
    image_source: Path | bytes | str,
    *,
    canvas_size: int = 2048,
) -> str:
    """按 baidu/Unlimited-SVG 官方推理规范预处理图片并编码为无损 PNG Data URI。

    处理步骤：
    1. 应用 EXIF 方向校正；
    2. 将透明通道（RGBA / LA / PA / transparency）先合成到纯白底，避免透明图标变黑；
    3. 保持原始宽高比，使用双三次插值居中填充至 2048×2048 中灰画布 (127, 127, 127)。
    """
    raw_bytes: Optional[bytes] = None
    src_path: Optional[Path] = None
    if isinstance(image_source, (bytes, bytearray)):
        raw_bytes = bytes(image_source)
    elif isinstance(image_source, Path):
        src_path = image_source
    else:
        s = str(image_source or "").strip()
        if s.startswith("data:image/") and ";base64," in s:
            b64_part = s.split(";base64,", 1)[1]
            raw_bytes = base64.b64decode(b64_part)
        elif s.startswith("file://"):
            from urllib.parse import unquote, urlparse

            parsed = urlparse(s)
            src_path = Path(unquote(parsed.path))
        else:
            src_path = Path(s)

    open_target: Any = io.BytesIO(raw_bytes) if raw_bytes is not None else src_path
    with Image.open(open_target) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            white = Image.new("RGB", rgba.size, (255, 255, 255))
            white.paste(rgba, mask=rgba.getchannel("A"))
            rgb = white
        else:
            rgb = im.convert("RGB")
        padded = ImageOps.pad(
            rgb,
            (int(canvas_size), int(canvas_size)),
            method=Image.Resampling.BICUBIC,
            color=(127, 127, 127),
        )
        buf = io.BytesIO()
        padded.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        buf.close()
    return f"data:image/png;base64,{b64}"


def prepare_unlimited_svg_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将任意对话消息规整为 Unlimited-SVG 专用单轮多模态请求。

    Unlimited-SVG 的 GGUF chat_template 为纯内容拼接（无 role 标记），
    必须剔除 system 提示词与历史多轮对话，仅发送经 2048×2048 灰底预处理的图片 + 固定触发词 `SVG:`。
    """
    _video_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
    chosen_uri = ""

    for m in reversed(messages or []):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "system":
            continue
        # 1. 优先读取桌面端结构化本地图片路径列表
        local_imgs = [
            Path(p)
            for p in (m.get("images") or [])
            if p and Path(p).is_file() and Path(p).suffix.lower() not in _video_exts
        ]
        if local_imgs:
            chosen_uri = encode_image_for_unlimited_svg(local_imgs[0])
            break
        # 2. 兼容 OpenAI 标准多模态 content 数组（data URI / 本地路径 / 远程 URL）
        raw_content = m.get("content")
        if isinstance(raw_content, list):
            for part in raw_content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") != "image_url":
                    continue
                img_obj = part.get("image_url")
                url_val = str(img_obj.get("url") if isinstance(img_obj, dict) else (img_obj or "")).strip()
                if not url_val:
                    continue
                if url_val.startswith("data:image/") and ";base64," in url_val:
                    chosen_uri = encode_image_for_unlimited_svg(url_val)
                    break
                if url_val.startswith("file://") or Path(url_val).is_file():
                    chosen_uri = encode_image_for_unlimited_svg(url_val)
                    break
                if url_val.startswith(("http://", "https://")):
                    chosen_uri = url_val
                    break
            if chosen_uri:
                break

    if not chosen_uri:
        raise ValueError(
            "当前模型为「图转矢量 SVG」专用视觉模型，不支持纯文字生成，请先上传或拖入一张图片后再试。"
        )

    return [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": chosen_uri}},
                {"type": "text", "text": "SVG:"},
            ],
        }
    ]


def extract_video_frames_for_vlm(video_path: Path, *, max_frames: int = 4, max_side: int = 896) -> list[str]:
    """从本地视频均匀抽样关键帧并编码为 JPEG Data URI，供多模态视觉模型理解视频画面。"""
    uris: list[str] = []
    try:
        import cv2

        cap = cv2.VideoCapture(str(video_path))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        indices = (
            [int(round(i * (total - 1) / max(1, max_frames - 1))) for i in range(min(max_frames, total))]
            if total > 1
            else [0]
        )
        for idx in indices:
            if idx > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, bgr = cap.read()
            if not ok or bgr is None:
                continue
            rgb_arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            im = Image.fromarray(rgb_arr)
            w, h = im.size
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            uris.append(f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}")
            buf.close()
        cap.release()
    except Exception:
        pass
    return uris


def probe_media_dimensions(media_path: Path | str) -> Optional[tuple[int, int]]:
    """毫秒级探测图片（含 EXIF 旋转校正）或视频（含方向元数据或目录帧序列）的真实像素宽高。"""
    p = Path(media_path)
    if p.is_dir():
        frames = sorted(p.glob("*.png")) or sorted(p.glob("*.jpg"))
        if not frames:
            return None
        p = frames[0]
    if not p.is_file():
        return None
    ext = p.suffix.lower()
    if ext in (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".wmv"):
        try:
            import cv2

            cap = cv2.VideoCapture(str(p))
            if not cap.isOpened():
                cap.release()
                return None
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            ori_prop = getattr(cv2, "CAP_PROP_ORIENTATION_META", None)
            auto_prop = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", None)
            if ori_prop is not None:
                ori = abs(int(cap.get(ori_prop) or 0)) % 360
                auto_on = int(cap.get(auto_prop) or 0) if auto_prop is not None else 1
                if ori in (90, 270) and not auto_on:
                    w, h = h, w
            cap.release()
            return (w, h) if (w >= 16 and h >= 16) else None
        except Exception:
            return None

    try:
        with Image.open(p) as im:
            w, h = im.size
            try:
                ori = int(im.getexif().get(274, 1) or 1)
            except Exception:
                ori = 1
            if ori in (5, 6, 7, 8):
                w, h = h, w
            return (w, h) if (w >= 16 and h >= 16) else None
    except Exception:
        return None


def probe_video_duration_seconds(video_path: Path | str) -> float:
    """探测本地视频文件的真实秒数（失败返回 0.0）。"""
    p = Path(video_path)
    if not p.is_file():
        return 0.0
    try:
        import cv2

        cap = cv2.VideoCapture(str(p))
        if not cap.isOpened():
            cap.release()
            return 0.0
        fps_v = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        cnt_v = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        cap.release()
        if fps_v > 0.5 and cnt_v > 0:
            dur = cnt_v / fps_v
            if 0.1 <= dur <= 3600.0:
                return round(dur, 2)
    except Exception:
        pass
    return 0.0


def _resolve_diffusion_spatial_grid(
    model_record: Optional[dict[str, Any]],
    capability: str = "image_gen",
) -> tuple[int, int, int]:
    """返回该扩散/视频架构要求的 (潜空间对齐步长 grid_px, 最小安全边长 min_px, 内部最佳上限边长 max_internal_px)。

    - UNet 架构 (SD1.5 / SD2 / SDXL / SD-Turbo)：8x VAE × 8x 三层跳跃连接下采样 = 64px 整数倍；
    - 32px 时空块视频架构 (MiniMax-H3 / LTX-2 / Mochi / HunyuanVideo)：32px 整数倍；
    - 现代图像与视频 DiT (FLUX / Z-Image / SD3 / Qwen-Image / Wan / LTXV)：16px 整数倍。
    """
    rec = model_record or {}
    meta = _enrich_record_gguf_meta(rec) if rec.get("model_path") else (rec.get("gguf_meta") or {})
    arch = str(meta.get("architecture") or "").lower()
    tf = str(meta.get("tensor_family") or "").lower()
    low_name = f"{rec.get('id', '')} {rec.get('repo_id', '')} {rec.get('title', '')} {rec.get('model_path', '')}".lower()

    if capability == "video_gen":
        if (
            arch in ("ltx2", "mochi", "hunyuan_video")
            or tf == "minimax_h3_av"
            or any(k in low_name for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3", "mochi", "hunyuanvideo", "hunyuan-video"))
        ):
            return 32, 256, 1280
        return 16, 256, 1280

    is_sd1_unet = arch in ("sd1", "sd2") or any(
        k in low_name for k in ("sd-turbo", "sd_turbo", "sd15", "sd1.5", "sd-1.5", "dreamshaper")
    )
    if is_sd1_unet and "sdxl" not in low_name:
        return 64, 256, 768
    is_sdxl_unet = arch == "sdxl" or any(k in low_name for k in ("sdxl", "playground-v2"))
    if is_sdxl_unet:
        return 64, 512, 1280
    return 16, 256, 1536


def _fit_with_edge_letterbox(
    rgb: Image.Image,
    target_w: int,
    target_h: int,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """在不裁切、不拉伸变形的前提下将任意极端长宽比图像置入 (target_w, target_h)，并以边缘像素延展填充两侧，返回 (画布, 有效内容框)。"""
    rw, rh = rgb.size
    tw, th = max(16, int(target_w)), max(16, int(target_h))
    scale = min(tw / float(max(1, rw)), th / float(max(1, rh)))
    fit_w = max(1, min(tw, int(round(rw * scale))))
    fit_h = max(1, min(th, int(round(rh * scale))))
    scaled = rgb.resize((fit_w, fit_h), Image.Resampling.LANCZOS) if (fit_w, fit_h) != (rw, rh) else rgb
    if (fit_w, fit_h) == (tw, th):
        return scaled, (0, 0, tw, th)

    canvas = Image.new("RGB", (tw, th))
    ox = (tw - fit_w) // 2
    oy = (th - fit_h) // 2
    canvas.paste(scaled, (ox, oy))
    # 延展上下或左右 1px 边缘条消除硬黑边对 VAE 潜空间卷积的伪影干扰
    if oy > 0:
        top_strip = scaled.crop((0, 0, fit_w, 1)).resize((fit_w, oy), Image.Resampling.NEAREST)
        canvas.paste(top_strip, (ox, 0))
    if oy + fit_h < th:
        bot_h = th - (oy + fit_h)
        bot_strip = scaled.crop((0, fit_h - 1, fit_w, fit_h)).resize((fit_w, bot_h), Image.Resampling.NEAREST)
        canvas.paste(bot_strip, (ox, oy + fit_h))
    if ox > 0:
        left_col = canvas.crop((ox, 0, ox + 1, th)).resize((ox, th), Image.Resampling.NEAREST)
        canvas.paste(left_col, (0, 0))
    if ox + fit_w < tw:
        right_w = tw - (ox + fit_w)
        right_col = canvas.crop((ox + fit_w - 1, 0, ox + fit_w, th)).resize((right_w, th), Image.Resampling.NEAREST)
        canvas.paste(right_col, (ox + fit_w, 0))
    return canvas, (ox, oy, ox + fit_w, oy + fit_h)


def resolve_adaptive_media_dimensions(
    *,
    capability: str,
    model_record: Optional[dict[str, Any]] = None,
    prompt: str = "",
    init_image: Optional[Path | str] = None,
    ref_images: Optional[Sequence[Path | str]] = None,
    end_image: Optional[Path | str] = None,
    ref_videos: Optional[Sequence[Path | str]] = None,
    control_video: Optional[Path | str] = None,
    strict_source_size: bool = False,
) -> tuple[int, int, Optional[tuple[int, int]]]:
    """解析生图/生视频的自适应分辨率：

    - 有参考图进行改图/图生图时：引擎内部按该架构要求的 16px/32px/64px 潜空间网格与安全包络推理，
      并返回 exact_restore_wh=(orig_w, orig_h) 以便输出无损还原至原图 1:1 像素尺寸，绝不篡改用户图片分辨率；
    - 有参考视频/控制视频/首帧图进行生视频时：默认严格跟随目标素材宽高比自动匹配显卡安全画质（或 strict_source_size=True 保持原分辨率）；
    - 纯文本无参考素材时：根据提示词中的横屏/竖屏/方形语义与模型特性智能匹配最佳画幅。
    """
    rec = model_record or {}
    low_name = f"{rec.get('id', '')} {rec.get('repo_id', '')} {rec.get('title', '')} {rec.get('model_path', '')}".lower()
    is_vid = capability == "video_gen"
    grid, min_side_px, max_internal = _resolve_diffusion_spatial_grid(rec, capability)

    def _snap(val: float, lo: int, hi: int) -> int:
        aligned_lo = max(grid, int(math.ceil(lo / float(grid))) * grid)
        aligned_hi = max(aligned_lo, int(hi // grid) * grid)
        return max(aligned_lo, min(aligned_hi, int(round(val / float(grid))) * grid))

    candidates: list[Any] = []
    if is_vid:
        if control_video:
            candidates.append(control_video)
        for rv in (ref_videos or []):
            if rv:
                candidates.append(rv)
        if init_image:
            candidates.append(init_image)
        for ri in (ref_images or []):
            if ri:
                candidates.append(ri)
        if end_image:
            candidates.append(end_image)
    else:
        if init_image:
            candidates.append(init_image)
        for ri in (ref_images or []):
            if ri:
                candidates.append(ri)

    src_dims: Optional[tuple[int, int]] = None
    for cand in candidates:
        probed = probe_media_dimensions(cand)
        if probed is not None:
            src_dims = probed
            break

    if src_dims is not None:
        sw, sh = src_dims
        if not is_vid:
            # 改图 / 参考生图：最终输出必须 100% 保持原图真实像素宽高 (sw, sh)
            if max(sw, sh) > max_internal:
                sc = max_internal / float(max(sw, sh))
            elif min(sw, sh) < min_side_px:
                sc = min_side_px / float(max(1, min(sw, sh)))
            else:
                sc = 1.0
            # 对极端超长/超扁图 (>4:1)，内部画布限制在 4:1 安全注意力包络内（配合边缘延展 letterbox 与输出反裁切，零拉伸变形）
            gen_w = _snap(sw * sc, min_side_px, max(max_internal, 1536))
            gen_h = _snap(sh * sc, min_side_px, max(max_internal, 1536))
            if gen_w > gen_h * 4:
                gen_h = _snap(gen_w / 4.0, min_side_px, 1536)
            elif gen_h > gen_w * 4:
                gen_w = _snap(gen_h / 4.0, min_side_px, 1536)
            return gen_w, gen_h, (sw, sh)

        # 视频生成：跟随参考视频或首帧图画幅比例
        if strict_source_size:
            sc_v = min(1.0, 1920.0 / float(max(sw, sh)))
            if min(sw * sc_v, sh * sc_v) < min_side_px:
                sc_v = min_side_px / float(max(1, min(sw, sh)))
            return _snap(sw * sc_v, min_side_px, 1920), _snap(sh * sc_v, min_side_px, 1920), None

        from services.gguf_model_service import detect_hardware_budget

        try:
            fast_gb = float(detect_hardware_budget().get("fast_budget_gb") or 8.0)
        except Exception:
            fast_gb = 8.0
        max_vid_side = 832 if fast_gb >= 10.0 else 640
        if max(sw, sh) > max_vid_side:
            sc_v = max_vid_side / float(max(sw, sh))
        elif min(sw, sh) < min_side_px:
            sc_v = min_side_px / float(max(1, min(sw, sh)))
        else:
            sc_v = 1.0
        return _snap(sw * sc_v, min_side_px, 1920), _snap(sh * sc_v, min_side_px, 1920), None

    # 无参考素材（纯文生图 / 纯文生视频）：根据提示词语义与硬件预算智能匹配
    p_low = (prompt or "").lower()
    is_portrait = any(
        k in p_low
        for k in ("竖屏", "竖版", "手机壁纸", "立绘", "全身照", "9:16", "9：16", "vertical", "portrait wallpaper")
    )
    is_3_4 = any(k in p_low for k in ("3:4", "3：4", "证件照", "半身肖像"))
    is_4_3 = any(k in p_low for k in ("4:3", "4：3"))
    is_landscape = any(
        k in p_low
        for k in ("横屏", "横版", "电脑壁纸", "桌面壁纸", "宽幅", "宽银幕", "电影感宽屏", "16:9", "16：9", "21:9", "widescreen")
    )
    is_square = any(k in p_low for k in ("1:1", "1：1", "正方形", "方形", "头像", "图标", "icon", "logo"))

    if not is_vid:
        if "sd-turbo" in low_name or "sd_turbo" in low_name:
            if is_portrait:
                return 512, 768, None
            if is_landscape:
                return 768, 512, None
            return 512, 512, None
        if is_square:
            return 768, 768, None
        if is_portrait:
            return 576, 1024, None
        if is_3_4:
            return 672, 896, None
        if is_landscape:
            return 1024, 576, None
        if is_4_3:
            return 896, 672, None
        return 768, 768, None

    from services.gguf_model_service import detect_hardware_budget

    try:
        fast_gb = float(detect_hardware_budget().get("fast_budget_gb") or 8.0)
    except Exception:
        fast_gb = 8.0
    hi_vid = fast_gb >= 13.0
    if is_square:
        return (640, 640, None) if hi_vid else (512, 512, None)
    if is_portrait or is_3_4:
        if hi_vid:
            return (480, 832, None)
        return (_snap(368, 128, 1920), 640, None)
    if hi_vid:
        return (832, 480, None)
    return (640, _snap(368, 128, 1920), None)


def prepare_reference_image_for_sd(
    src_path: Path,
    dst_dir: Path,
    *,
    role: str = "ref_images",
    target_w: int = 0,
    target_h: int = 0,
    max_side: int = 1536,
    idx: int = 0,
    preserve_full_frame: bool = False,
    crop_box_out: Optional[dict[str, tuple[int, int, int, int]]] = None,
) -> Path:
    """将生图/生视频参考图片预处理为引擎合规的 RGB PNG（EXIF 回正、去透明、对齐潜空间宽高）。"""
    p = Path(src_path)
    if not p.is_file():
        raise FileNotFoundError(f"参考图片不存在: {p}")
    try:
        rgb = _load_normalized_rgb_image(p)
    except Exception:
        # 若为 Pillow 未内置解码器的扩展格式或测试桩文件，直接透传原路径交由底层引擎解码
        return p
    if (role in ("init_img", "first_frame", "end_frame") or preserve_full_frame) and target_w > 0 and target_h > 0:
        tw, th = int(target_w), int(target_h)
        if rgb.size != (tw, th):
            rw, rh = rgb.size
            src_ar = rw / float(max(1, rh))
            dst_ar = tw / float(max(1, th))
            if abs(src_ar - dst_ar) / max(src_ar, dst_ar, 1e-6) <= 0.06:
                rgb = rgb.resize((tw, th), Image.Resampling.LANCZOS)
                if crop_box_out is not None and idx == 0:
                    crop_box_out["box"] = (0, 0, tw, th)
            elif preserve_full_frame:
                rgb, active_box = _fit_with_edge_letterbox(rgb, tw, th)
                if crop_box_out is not None and idx == 0:
                    crop_box_out["box"] = active_box
            else:
                rgb = ImageOps.fit(rgb, (tw, th), method=Image.Resampling.LANCZOS)
        elif crop_box_out is not None and idx == 0:
            crop_box_out["box"] = (0, 0, tw, th)
    else:
        w, h = rgb.size
        cap_side = max(256, int(max_side or 1536))
        if max(w, h) > cap_side:
            sc = cap_side / float(max(w, h))
            w = max(64, int(round((w * sc) / 16.0)) * 16)
            h = max(64, int(round((h * sc) / 16.0)) * 16)
            rgb = rgb.resize((w, h), Image.Resampling.LANCZOS)
        else:
            aw = max(64, int(round(w / 16.0)) * 16)
            ah = max(64, int(round(h / 16.0)) * 16)
            if (aw, ah) != (w, h):
                rgb = rgb.resize((aw, ah), Image.Resampling.LANCZOS)
    dst_dir.mkdir(parents=True, exist_ok=True)
    out_p = dst_dir / f"norm_{role}_{idx}.png"
    rgb.save(out_p, format="PNG")
    return out_p


def prepare_reference_video_for_sd(
    src_path: Path,
    dst_dir: Path,
    *,
    role: str = "ref_videos",
    target_w: int = 0,
    target_h: int = 0,
    target_fps: int = 24,
    max_duration_s: float = 10.0,
    ffmpeg_bin: Optional[Path] = None,
    idx: int = 0,
) -> Path:
    """将生视频参考视频/控制视频规整为 sd-cli 原生兼容的有序 PNG 帧序列目录（sd-cli 原生不直接解 H.264 MP4）。

    - Ref2VA：按官方规范输出 24fps、32px 网格对齐的有序 PNG 帧目录（且至少补齐 5 帧）；
    - Control-Video：按输出帧率与目标宽高解出有序 PNG 帧目录。
    """
    p = Path(src_path)
    if p.is_dir():
        return p
    if not p.is_file():
        raise FileNotFoundError(f"参考视频不存在: {p}")

    frames_dir = dst_dir / f"norm_{role}_frames_{idx}"
    frames_dir.mkdir(parents=True, exist_ok=True)
    snap_grid = 32 if role == "ref_videos" else 16

    # 优先使用 FFmpeg 高速抽帧为有序 PNG 目录
    if ffmpeg_bin is not None and ffmpeg_bin.is_file():
        fps_val = max(8, int(target_fps or 24))
        if target_w > 0 and target_h > 0:
            vf_chain = (
                f"fps={fps_val},"
                f"scale={int(target_w)}:{int(target_h)}:force_original_aspect_ratio=increase,"
                f"crop={int(target_w)}:{int(target_h)}"
            )
        else:
            vf_chain = (
                f"fps={fps_val},"
                f"scale='min(1024,iw)':'min(1024,ih)':force_original_aspect_ratio=decrease,"
                f"pad=ceil(iw/{snap_grid})*{snap_grid}:ceil(ih/{snap_grid})*{snap_grid}"
            )
        ff_cmd = [
            str(ffmpeg_bin), "-y",
            "-i", str(p),
            "-t", f"{max(1.0, float(max_duration_s)):.2f}",
            "-vf", vf_chain,
            str(frames_dir / "frame_%04d.png"),
        ]
        res = subprocess.run(
            ff_cmd,
            capture_output=True,
            timeout=90.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        extracted = sorted(frames_dir.glob("frame_*.png"))
        if res.returncode == 0 and extracted:
            if role == "ref_videos" and len(extracted) < 5:
                last_f = extracted[-1]
                for pad_i in range(len(extracted) + 1, 6):
                    shutil.copy2(last_f, frames_dir / f"frame_{pad_i:04d}.png")
            return frames_dir

    # OpenCV 纯 Python 解码输出为有序帧目录兜底
    import cv2

    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"无法读取参考视频文件: {p.name}")
    try:
        src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0.5 or src_fps > 240.0:
            src_fps = 24.0
        out_fps = float(target_fps) if int(target_fps or 0) > 0 else min(24.0, src_fps)
        max_out_frames = max(1, int(round(max(1.0, float(max_duration_s)) * out_fps)))
        step = max(1.0, src_fps / max(1.0, out_fps))

        written = 0
        src_idx = 0
        next_pick = 0.0
        while written < max_out_frames:
            ok, bgr = cap.read()
            if not ok or bgr is None:
                break
            if src_idx + 1e-6 >= next_pick:
                rgb_arr = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                im = Image.fromarray(rgb_arr)
                if target_w > 0 and target_h > 0:
                    im = ImageOps.fit(im, (int(target_w), int(target_h)), method=Image.Resampling.LANCZOS)
                else:
                    sc = min(1.0, 1024.0 / float(max(1, max(im.size))))
                    nw = max(snap_grid * 2, int(round((im.size[0] * sc) / float(snap_grid))) * snap_grid)
                    nh = max(snap_grid * 2, int(round((im.size[1] * sc) / float(snap_grid))) * snap_grid)
                    if (nw, nh) != im.size:
                        im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                im.save(frames_dir / f"frame_{written:04d}.png", format="PNG")
                written += 1
                next_pick += step
            src_idx += 1
    finally:
        cap.release()

    if written == 0:
        raise ValueError(f"参考视频未提取到有效画面帧: {p.name}")
    # MiniMax-H3 引擎要求参考视频在 24fps 下至少包含 5 帧，对极短片段自动复制末帧补齐
    if role == "ref_videos" and written < 5:
        last_frame = frames_dir / f"frame_{written - 1:04d}.png"
        for pad_i in range(written, 5):
            shutil.copy2(last_frame, frames_dir / f"frame_{pad_i:04d}.png")
    return frames_dir


def extract_reference_video_audio_wav(
    src_path: Path,
    dst_dir: Path,
    *,
    max_duration_s: float = 10.0,
    ffmpeg_bin: Optional[Path] = None,
    idx: int = 0,
) -> Optional[Path]:
    """为 MiniMax-H3 Ref2VA 从参考视频中分离出配套立体声 32kHz WAV 音轨（供 --ref-video-audio 按序配对）。"""
    p = Path(src_path)
    if not p.is_file() or ffmpeg_bin is None or not ffmpeg_bin.is_file():
        return None
    dst_dir.mkdir(parents=True, exist_ok=True)
    out_wav = dst_dir / f"norm_refvid_aud_{idx}.wav"
    ff_cmd = [
        str(ffmpeg_bin), "-y",
        "-i", str(p),
        "-t", f"{max(1.0, float(max_duration_s)):.2f}",
        "-vn", "-ac", "2", "-ar", "32000", "-c:a", "pcm_s16le",
        str(out_wav),
    ]
    try:
        res = subprocess.run(
            ff_cmd,
            capture_output=True,
            timeout=30.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 1024:
            return out_wav
    except Exception:
        pass
    out_wav.unlink(missing_ok=True)
    return None


def probe_audio_duration_seconds(
    audio_path: Path,
    *,
    ffprobe_bin: Optional[Path] = None,
) -> float:
    """快速探测本地音频时长（秒），优先使用 wave 标准库，回退 ffprobe。"""
    p = Path(audio_path)
    if not p.is_file():
        return 0.0
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as wf:
                sr = wf.getframerate() or 0
                if sr > 0:
                    return round(wf.getnframes() / float(sr), 2)
        except Exception:
            pass
    probe = ffprobe_bin
    if probe is None:
        sys_p = shutil.which("ffprobe")
        if sys_p:
            probe = Path(sys_p)
    if probe is not None and probe.is_file():
        try:
            res = subprocess.run(
                [
                    str(probe), "-v", "quiet",
                    "-print_format", "json",
                    "-show_format", "-show_streams",
                    str(p),
                ],
                capture_output=True,
                text=True,
                timeout=5.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout:
                info = json.loads(res.stdout)
                for st in info.get("streams") or []:
                    if st.get("codec_type") == "audio" and st.get("duration"):
                        return round(float(st["duration"]), 2)
                if (info.get("format") or {}).get("duration"):
                    return round(float(info["format"]["duration"]), 2)
        except Exception:
            pass
    return 0.0


def prepare_reference_audio(
    src_path: Path,
    dst_dir: Path,
    *,
    role: str = "speaker_clone",
    min_duration_s: float = 0.8,
    max_duration_s: float = 25.0,
    target_sr: int = 24000,
    ffmpeg_bin: Optional[Path] = None,
    ffprobe_bin: Optional[Path] = None,
    idx: int = 0,
) -> tuple[Path, float, bool]:
    """校验并规整参考音频：校验最小时长、超长自动截断，并统一转码为 16-bit 单声道 PCM WAV。

    返回 (normalized_wav_path, final_duration_s, was_trimmed)。
    """
    p = Path(src_path)
    if not p.is_file():
        raise FileNotFoundError(f"参考音频不存在: {p}")

    in_dur = probe_audio_duration_seconds(p, ffprobe_bin=ffprobe_bin)
    if in_dur > 0 and min_duration_s > 0 and in_dur < min_duration_s:
        raise ValueError(
            f"参考音频「{p.name}」时长过短（仅 {in_dur:.1f} 秒，至少需要 {min_duration_s:g} 秒），请更换清晰音频样本。"
        )

    dst_dir.mkdir(parents=True, exist_ok=True)
    out_wav = dst_dir / f"norm_{role}_{idx}.wav"
    cap_dur = float(max_duration_s) if float(max_duration_s or 0) > 0 else 0.0
    was_trimmed = bool(cap_dur > 0 and in_dur > cap_dur + 0.05)
    sr_out = max(8000, int(target_sr or 24000))

    if ffmpeg_bin is not None and ffmpeg_bin.is_file():
        ff_cmd = [str(ffmpeg_bin), "-y", "-i", str(p)]
        if cap_dur > 0:
            ff_cmd.extend(["-t", f"{cap_dur:.2f}"])
        ff_cmd.extend(["-vn", "-ac", "1", "-ar", str(sr_out), "-c:a", "pcm_s16le", str(out_wav)])
        res = subprocess.run(
            ff_cmd,
            capture_output=True,
            timeout=45.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 44:
            final_dur = probe_audio_duration_seconds(out_wav, ffprobe_bin=ffprobe_bin) or min(in_dur or cap_dur, cap_dur or 999.0)
            if min_duration_s > 0 and 0 < final_dur < min_duration_s:
                raise ValueError(f"参考音频「{p.name}」有效时长不足 {min_duration_s:g} 秒。")
            return out_wav, round(final_dur, 2), was_trimmed

    # 纯标准库 WAV 处理兜底（无需 FFmpeg 也可清洗/裁剪标准 16-bit PCM WAV）
    if p.suffix.lower() != ".wav":
        raise EngineNotInstalledError(
            "ffmpeg",
            f"参考音频「{p.name}」为 {p.suffix.upper().lstrip('.')} 格式，需要本地 FFmpeg 组件自动转码为 WAV；请在「扩展管理」安装 FFmpeg 或直接上传 WAV 文件。",
        )
    try:
        import array

        with wave.open(str(p), "rb") as wf:
            in_ch = wf.getnchannels() or 1
            sampwidth = wf.getsampwidth() or 2
            in_sr = wf.getframerate() or sr_out
            max_frames_read = int(round(cap_dur * in_sr)) if cap_dur > 0 else wf.getnframes()
            total_in_frames = wf.getnframes()
            if cap_dur > 0 and total_in_frames > max_frames_read:
                was_trimmed = True
            read_n = min(total_in_frames, max_frames_read)
            raw_bytes = wf.readframes(read_n)

        actual_dur = round(read_n / float(in_sr), 2) if in_sr > 0 else 0.0
        if min_duration_s > 0 and actual_dur < min_duration_s:
            raise ValueError(
                f"参考音频「{p.name}」时长过短（仅 {actual_dur:.1f} 秒，至少需要 {min_duration_s:g} 秒）。"
            )
        if sampwidth != 2:
            shutil.copy2(p, out_wav)
            return out_wav, actual_dur, False

        samples = array.array("h")
        samples.frombytes(raw_bytes)
        if sys.byteorder != "little":
            samples.byteswap()
        n_frames = len(samples) // max(1, in_ch)
        if in_ch >= 2:
            mono = [int((samples[i * in_ch] + samples[i * in_ch + 1]) // 2) for i in range(n_frames)]
        else:
            mono = list(samples[:n_frames])

        if sr_out != in_sr and n_frames > 1:
            out_len = max(1, int(round(n_frames * sr_out / float(in_sr))))
            ratio = (n_frames - 1) / float(max(1, out_len - 1))
            resampled: list[int] = []
            for j in range(out_len):
                pos = j * ratio
                i0 = int(pos)
                i1 = min(n_frames - 1, i0 + 1)
                frac = pos - i0
                val = int(round(mono[i0] * (1.0 - frac) + mono[i1] * frac))
                resampled.append(max(-32768, min(32767, val)))
            mono = resampled
        else:
            sr_out = in_sr

        out_arr = array.array("h", mono)
        if sys.byteorder != "little":
            out_arr.byteswap()
        with wave.open(str(out_wav), "wb") as out_wf:
            out_wf.setnchannels(1)
            out_wf.setsampwidth(2)
            out_wf.setframerate(sr_out)
            out_wf.writeframes(out_arr.tobytes())
        return out_wav, round(len(mono) / float(sr_out), 2), was_trimmed
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"解析参考 WAV 音频失败 ({p.name}): {exc}") from exc


def encode_audio_for_omni(
    audio_path: Path,
    *,
    max_duration_s: float = 60.0,
    ffmpeg_bin: Optional[Path] = None,
    ffprobe_bin: Optional[Path] = None,
) -> dict[str, Any]:
    """将本地音频规整为 16kHz 单声道 WAV 并编码为 OpenAI / llama-server 兼容的 input_audio 块。"""
    with tempfile.TemporaryDirectory(prefix="mtools_omni_aud_") as tmp_d:
        norm_wav, _, _ = prepare_reference_audio(
            Path(audio_path),
            Path(tmp_d),
            role="omni_audio",
            min_duration_s=0.2,
            max_duration_s=max_duration_s,
            target_sr=16000,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
        )
        b64 = base64.b64encode(norm_wav.read_bytes()).decode("ascii")
    return {
        "type": "input_audio",
        "input_audio": {
            "data": b64,
            "format": "wav",
        },
    }


def extract_document_text(file_path: Path, *, max_chars: int = 18000) -> str:
    """提取本地附件 (.pdf / .docx / 代码 / 文本) 的纯文本供本地大模型阅读问答。"""
    p = Path(file_path)
    ext = p.suffix.lower()
    text = ""
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(p))
        pages = [pg.extract_text() or "" for pg in reader.pages[:35]]
        text = "\n\n".join(pages)
    elif ext == ".docx":
        import mammoth
        with p.open("rb") as fh:
            res = mammoth.extract_raw_text(fh)
            text = res.value or ""
    else:
        text = p.read_text(encoding="utf-8", errors="replace")

    clean = text.strip()
    if len(clean) > max_chars:
        return clean[:max_chars] + f"\n\n...[文档较长，已截取前 {max_chars} 字]..."
    return clean


def _strip_html_to_text(raw_html: str, *, max_chars: int = 1000) -> str:
    txt = re.sub(r"<(script|style|noscript|svg|header|footer|nav)\b[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_chars]


def search_web_context(query: str, *, max_results: int = 5) -> list[dict[str, str]]:
    """零第三方依赖实时联网检索（必应标准 RSS XML + 维基百科兜底 + 首页正文摘要提取）。"""
    q = (query or "").strip()
    if not q:
        return []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for endpoint in ("https://cn.bing.com/search", "https://www.bing.com/search"):
        try:
            r = httpx.get(
                endpoint,
                params={"q": q, "format": "rss"},
                headers=headers,
                timeout=4.5,
                follow_redirects=True,
            )
            if r.status_code == 200 and "<rss" in r.text:
                root = ET.fromstring(r.text)
                for item in root.findall("./channel/item"):
                    title = html.unescape((item.findtext("title") or "").strip())
                    link = (item.findtext("link") or "").strip()
                    desc = _strip_html_to_text(item.findtext("description") or "", max_chars=260)
                    if title and link and link not in seen_urls:
                        seen_urls.add(link)
                        results.append({"title": title, "url": link, "snippet": desc})
                    if len(results) >= max_results:
                        break
            if results:
                break
        except Exception:
            continue

    if not results:
        try:
            r = httpx.get(
                "https://zh.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": q, "format": "json", "utf8": "1", "srlimit": str(max_results)},
                headers=headers,
                timeout=4.0,
                follow_redirects=True,
            )
            if r.status_code == 200:
                for it in (r.json().get("query", {}).get("search") or [])[:max_results]:
                    title = str(it.get("title") or "").strip()
                    if not title:
                        continue
                    url = f"https://zh.wikipedia.org/wiki/{title}"
                    snippet = _strip_html_to_text(str(it.get("snippet") or ""), max_chars=260)
                    results.append({"title": title, "url": url, "snippet": snippet})
        except Exception:
            pass

    # 为前 2 条高相关网页补充轻量正文摘要，提升实时问答准确度
    for item in results[:2]:
        try:
            pr = httpx.get(item["url"], headers=headers, timeout=2.0, follow_redirects=True)
            if pr.status_code == 200 and "text/html" in (pr.headers.get("content-type") or "").lower():
                excerpt = _strip_html_to_text(pr.text[:65536], max_chars=750)
                if len(excerpt) > len(item["snippet"]) + 40:
                    item["excerpt"] = excerpt
        except Exception:
            continue

    return results


def format_web_search_prompt(query: str, sources: list[dict[str, str]]) -> str:
    """将联网检索结果格式化为带日期与编号引用的提示词前缀。"""
    if not sources:
        return query
    today_str = time.strftime("%Y-%m-%d")
    blocks = [f"【实时联网检索参考资料（检索日期：{today_str}）】"]
    for i, s in enumerate(sources, start=1):
        detail = s.get("excerpt") or s.get("snippet") or ""
        blocks.append(f"[{i}] 标题：{s['title']}\n链接：{s['url']}\n摘要：{detail}")
    blocks.append(
        "请优先结合上述实时联网资料准确回答用户问题；如资料与问题相关，可在关键结论处自然标注 [1]、[2] 等来源编号。\n\n"
        f"【用户问题】\n{query}"
    )
    return "\n\n".join(blocks)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _build_lib_env(bin_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    bdir = str(bin_path.parent)
    if platform.system() == "Darwin":
        env["DYLD_LIBRARY_PATH"] = f"{bdir}:{env.get('DYLD_LIBRARY_PATH', '')}".rstrip(":")
    elif platform.system() == "Linux":
        env["LD_LIBRARY_PATH"] = f"{bdir}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
    else:
        env["PATH"] = f"{bdir};{env.get('PATH', '')}".rstrip(";")
    return env


def _terminate_proc_tree(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if sys.platform != "win32":
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                if sys.platform != "win32":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        proc.kill()
                else:
                    proc.kill()
    except Exception:
        pass
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


def _enrich_record_gguf_meta(model_record: dict[str, Any]) -> dict[str, Any]:
    """按需解析并补全任意本地/非预设 GGUF 模型的二进制头元数据与同目录附属编码器路径。"""
    from services.gguf_model_service import inspect_gguf_file

    mp = Path(str(model_record.get("model_path") or ""))
    cached = model_record.get("gguf_meta")
    if isinstance(cached, dict):
        if cached.get("_probed") and "tensor_family" in cached:
            return cached
        if model_record.get("managed") and ("context_length" in cached or cached.get("architecture")) and not mp.is_file():
            cached = {"_probed": True, "valid_gguf": True, **cached}
            model_record["gguf_meta"] = cached
            return cached

    main_meta = inspect_gguf_file(mp) if mp.is_file() else {}
    mmp_str = str(model_record.get("mmproj_path") or "").strip()
    mm_meta = inspect_gguf_file(Path(mmp_str)) if (mmp_str and Path(mmp_str).is_file()) else {}

    # 若旧记录或手动挂载模型缺少同目录附属权重路径，动态扫描同目录自动补齐
    if mp.is_file() and mp.parent.is_dir():
        for sib in sorted(p for p in mp.parent.glob("*.gguf") if p.is_file() and p != mp):
            s_low = sib.name.lower()
            s_meta = inspect_gguf_file(sib)
            role = s_meta.get("aux_role") or ""
            if not model_record.get("mmproj_path") and (role.startswith("mmproj") or "mmproj" in s_low):
                model_record["mmproj_path"] = str(sib)
                mm_meta = s_meta
            elif not model_record.get("vae_path") and (role == "vae" or "vae" in s_low or s_low.startswith(("ae-", "ae_", "ae."))):
                model_record["vae_path"] = str(sib)
            elif not model_record.get("clip_vision_path") and (role == "clip_vision" or "clip_vision" in s_low or "clip-vision" in s_low):
                model_record["clip_vision_path"] = str(sib)
            elif not model_record.get("clip_l_path") and (role == "clip_l" or "clip_l" in s_low or "clip-l" in s_low):
                model_record["clip_l_path"] = str(sib)
            elif not model_record.get("clip_g_path") and (role == "clip_g" or "clip_g" in s_low or "clip-g" in s_low):
                model_record["clip_g_path"] = str(sib)
            elif not model_record.get("te_path") and (
                role == "t5xxl"
                or any(k in s_low for k in ("umt5", "t5xxl", "t5-v1_1", "t5_v1_1", "qwen_3_4b", "qwen2.5-vl", "mistral-small"))
            ):
                model_record["te_path"] = str(sib)
                model_record["te_kind"] = "llm" if any(k in s_low for k in ("qwen", "mistral", "llama")) and role != "t5xxl" else "t5xxl"

    merged = {
        "_probed": True,
        "valid_gguf": bool(main_meta.get("valid_gguf")),
        "architecture": str(main_meta.get("architecture") or (cached or {}).get("architecture") or ""),
        "context_length": int(main_meta.get("context_length") or (cached or {}).get("context_length") or 0),
        "has_chat_template": bool(main_meta.get("has_chat_template", True if not main_meta.get("valid_gguf") else False)),
        "supports_thinking_kwarg": bool(main_meta.get("supports_thinking_kwarg", False)),
        "diffusion_layout": str(main_meta.get("diffusion_layout") or (cached or {}).get("diffusion_layout") or ""),
        "tensor_family": str(main_meta.get("tensor_family") or (cached or {}).get("tensor_family") or ""),
        "has_guidance_embed": bool(main_meta.get("has_guidance_embed", (cached or {}).get("has_guidance_embed", False))),
        "languages": list(mm_meta.get("languages") or main_meta.get("languages") or []),
        "embedded_voices": list(mm_meta.get("embedded_voices") or main_meta.get("embedded_voices") or []),
        "sampling_top_k": int(main_meta.get("sampling_top_k") or (cached or {}).get("sampling_top_k") or 0),
        "sampling_top_p": float(main_meta.get("sampling_top_p") or (cached or {}).get("sampling_top_p") or 0.0),
        "sampling_min_p": float(main_meta.get("sampling_min_p") or (cached or {}).get("sampling_min_p") or 0.0),
    }
    model_record["gguf_meta"] = merged
    return merged


def resolve_video_timing(
    model_record: dict[str, Any],
    *,
    duration_seconds: float = 0.0,
    video_frames: int = 0,
    fps: int = 0,
) -> tuple[int, int, float]:
    """将用户设定的秒数动态换算为当前视频模型架构合法的因果 VAE 帧数与原生帧率。"""
    meta = _enrich_record_gguf_meta(model_record)
    arch = str(meta.get("architecture") or "").lower()
    low_name = f"{model_record.get('id', '')} {Path(str(model_record.get('model_path') or '')).name}".lower()

    is_h3_grid = (
        arch == "ltx2"
        or meta.get("tensor_family") == "minimax_h3_av"
        or any(k in low_name for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
    )
    if is_h3_grid:
        # MiniMax-H3 官方规范：固定 24fps，帧数对齐 17k + 5 网格（最低 5 帧，如 22 / 39 / 56 / 73 / 90 / 124）
        native_fps, stride, offset = 24, 17, 5
    elif arch in ("ltxv", "ltx") or "ltx" in low_name:
        native_fps, stride, offset = 24, 8, 1
    elif arch == "mochi" or "mochi" in low_name:
        native_fps, stride, offset = 24, 6, 1
    elif arch in ("cogvideo", "cogvideox") or "cogvideo" in low_name:
        native_fps, stride, offset = (8 if "2b" in low_name else 16), 4, 1
    else:
        # Wan2.1 / Wan2.2 / HunyuanVideo 等主流 3D 因果 VAE 视频架构原生 16fps、步长 4 (4k+1)
        native_fps, stride, offset = 16, 4, 1

    eff_fps = 24 if is_h3_grid else (int(fps) if int(fps or 0) > 0 else native_fps)
    if float(duration_seconds or 0.0) > 0:
        raw_frames = max(offset, int(round(float(duration_seconds) * eff_fps)))
        if is_h3_grid:
            k = max(0, int(math.ceil(max(0, raw_frames - offset) / float(stride)))) if raw_frames > offset else 0
            eff_frames = max(offset, k * stride + offset)
        else:
            raw_frames = max(stride + offset, raw_frames)
            k = max(1, int(round((raw_frames - offset) / float(stride))))
            eff_frames = k * stride + offset
    else:
        req = max(offset, int(video_frames or (56 if is_h3_grid else 17)))
        if req > offset and (req - offset) % stride != 0:
            if is_h3_grid:
                k = max(0, int(math.ceil((req - offset) / float(stride))))
            else:
                k = max(1, int(round((req - offset) / float(stride))))
            eff_frames = k * stride + offset
        else:
            eff_frames = req

    actual_seconds = round(eff_frames / float(eff_fps), 2)
    return eff_frames, eff_fps, actual_seconds


def format_ctx_label(tokens: int) -> str:
    """将上下文 token 数格式化为易读标签（如 40960 -> 40K, 262144 -> 256K, 1048576 -> 1M）。"""
    t = int(tokens or 0)
    if t <= 0:
        return "原生上限"
    if t >= 1048576 and t % 1048576 == 0:
        return f"{t // 1048576}M"
    if t >= 1024 and t % 1024 == 0:
        return f"{t // 1024}K"
    if t >= 1024:
        return f"{round(t / 1024.0, 1):g}K"
    return str(t)


def parse_ctx_size_input(raw: Any, *, default: int = 8192) -> int:
    """解析用户输入的上下文长度：支持 0/auto/native（按模型原生上限）、128k/256K/1M 简写及精确整数。"""
    if isinstance(raw, int):
        return 0 if raw <= 0 else max(256, raw)
    s = str(raw or "").strip().lower().replace(",", "").replace("_", "")
    if not s:
        return default
    if s in ("0", "auto", "native", "max", "model"):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", s)
    if not m:
        raise ValueError(f"无效的上下文长度: {raw}（示例：128k、262144、1m 或 0）")
    num = float(m.group(1))
    unit = m.group(2)
    if num <= 0:
        return 0
    if unit == "k":
        return max(256, int(round(num * 1024)))
    if unit == "m":
        return max(256, int(round(num * 1048576)))
    return max(256, int(round(num)))


def format_max_tokens_label(tokens: int) -> str:
    """将单次最大输出 token 数格式化为紧凑标签（0/-1 显示为『自动』，4096 显示为『4K』）。"""
    t = int(tokens or 0)
    if t <= 0:
        return "自动"
    if t >= 1024 and t % 1024 == 0:
        return f"{t // 1024}K"
    if t >= 1024:
        return f"{round(t / 1024.0, 1):g}K"
    return str(t)


def parse_max_tokens_input(raw: Any, *, default: int = 4096) -> int:
    """解析用户输入的单次最大输出长度 (Output Tokens)：支持 0/-1/auto（不限，填满上下文余量）、4k/16K 简写及精确整数。"""
    if isinstance(raw, int):
        return 0 if raw <= 0 else max(64, raw)
    s = str(raw or "").strip().lower().replace(",", "").replace("_", "")
    if not s:
        return default
    if s in ("0", "-1", "auto", "max", "unlimited", "不限", "自动"):
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", s)
    if not m:
        raise ValueError(f"无效的最大输出长度: {raw}（示例：4096、8k、16k 或 0 表示自动不限）")
    num = float(m.group(1))
    unit = m.group(2)
    if num <= 0:
        return 0
    if unit == "k":
        return max(64, int(round(num * 1024)))
    if unit == "m":
        return max(64, int(round(num * 1048576)))
    return max(64, int(round(num)))


def _extract_llama_root_error(lines: list[str]) -> str:
    """从 llama-server 标准错误流中剥离末尾重复的退出包装日志，精准提取第一现场根因报错行。"""
    if not lines:
        return ""
    wrapper_noise = (
        "cleaning up before exit",
        "exiting due to model loading error",
        "llama_model_load_from_file_impl: failed to load model",
        "common_init_: failed to load model",
        "load_model: failed to load model,",
        "encountered an error while trying to fit params",
    )
    meaningful: list[str] = []
    seen_norm: set[str] = set()
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        low = s.lower()
        if any(w in low for w in wrapper_noise):
            continue
        # 去掉前导毫秒时间戳后去重（llama-server 试探显存失败重试时会打印两遍相同根因）
        norm = re.sub(r"^\d+\.\d+\.\d+\.\d+\s+", "", s)
        if (" e " in f" {low[:24]} " or "error" in low or "failed" in low or "invalid" in low or "out of memory" in low):
            if norm not in seen_norm:
                seen_norm.add(norm)
                meaningful.append(norm)
    if meaningful:
        return "\n".join(meaningful[-4:])[:380]
    filtered = [re.sub(r"^\d+\.\d+\.\d+\.\d+\s+", "", x.strip()) for x in lines if x.strip()]
    return "\n".join(filtered[-4:])[:380]


def _extract_sd_root_error(lines: list[str]) -> str:
    """从 sd-cli 输出中提取真实 [E] 错误行，剔除尾部的 ggml_metal_free 释放日志与初始化噪音。"""
    noise_markers = (
        "ggml_metal_free:",
        "ggml_metal_library_",
        "ggml_metal_device_init:",
        "ggml_metal_rsets_init:",
    )
    err_lines: list[str] = []
    other_lines: list[str] = []
    seen: set[str] = set()
    for raw in lines:
        s = raw.strip()
        if not s or s in seen:
            continue
        low = s.lower()
        if any(m in low for m in noise_markers):
            continue
        seen.add(s)
        if "[e]" in low or "error" in low or "failed" in low:
            err_lines.append(s)
        else:
            other_lines.append(s)
    chosen = err_lines[-4:] if err_lines else other_lines[-5:]
    return "\n".join(chosen)[:420]


class LocalAiEngineService:
    """全局单例本地 AI 推理与创作会话管理服务。"""

    _instance: Optional["LocalAiEngineService"] = None
    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls, config_service) -> "LocalAiEngineService":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(config_service)
            else:
                cls._instance.config_service = config_service
            return cls._instance

    def __init__(self, config_service) -> None:
        self.config_service = config_service
        self._lock = threading.RLock()

        self._llama_proc: Optional[subprocess.Popen] = None
        self._llama_port: int = 0
        self._loaded_model: Optional[dict[str, Any]] = None
        self._loaded_signature: tuple = ()
        self._stderr_tail: deque[str] = deque(maxlen=80)
        self._active_generations: int = 0
        self._last_active_ts: float = time.monotonic()

        self._sd_proc: Optional[subprocess.Popen] = None
        self._tts_proc: Optional[subprocess.Popen] = None

        ext_store = get_extension_store(config_service)
        ext_store.register_pre_modify_hook("llama_cpp", self._release_idle_llama_for_upgrade)
        ext_store.register_pre_modify_hook("sd_cpp", self._release_idle_sd_for_upgrade)
        AppLifecycleRegistry.register("local_ai_engine_singleton", self.shutdown_all)
        try:
            from services.gguf_model_service import detect_hardware_budget

            detect_hardware_budget()
        except Exception:
            pass
        threading.Thread(target=self._idle_keepalive_watchdog, daemon=True, name="local-ai-keepalive").start()

    # ── 启动参数与空闲内存释放策略 (Keep-Alive) ──

    DEFAULT_LAUNCH_PARAMS: dict[str, Any] = {
        "ctx_size": 8192,
        "max_tokens": 4096,
        "device_mode": "auto",
        "n_gpu_layers": -1,
        "threads": 0,
        "parallel": 1,
        "flash_attn": True,
        "kv_cache_type": "f16",
        "temperature": 0.7,
        "extra_args": "",
        "keep_alive_minutes": 15,
    }

    def resolve_compute_policy(self, model_id: str = "") -> dict[str, Any]:
        """统一解析本地大模型的 CPU/GPU 计算策略：默认跟随全局「设置 -> GPU加速」与显卡编号，亦支持强制指定。"""
        lp = self.get_launch_params(model_id)
        ext_store = get_extension_store(self.config_service)
        llama_bk = ext_store.get_backend_preference("llama_cpp")
        sd_bk = ext_store.get_backend_preference("sd_cpp")

        default_gpu = sys.platform != "darwin" or "arm" in (os.uname().machine if hasattr(os, "uname") else "").lower()
        global_gpu_on = bool(self.config_service.get_config_value("gpu_acceleration", default_gpu))
        global_gpu_id = max(0, int(self.config_service.get_config_value("gpu_device_id", 0) or 0))
        global_cpu_threads = max(0, int(self.config_service.get_config_value("onnx_cpu_threads", 0) or 0))

        raw_mode = str(lp.get("device_mode") or "").strip().lower()
        raw_ngl = int(lp.get("n_gpu_layers", -1))
        if raw_mode not in ("auto", "gpu", "cpu", "custom"):
            if raw_ngl == 0:
                mode = "cpu"
            elif raw_ngl > 0:
                mode = "custom"
            else:
                mode = "auto"
        else:
            mode = raw_mode
            if mode == "auto" and raw_ngl == 0:
                mode = "cpu"
            elif mode == "auto" and raw_ngl > 0:
                mode = "custom"

        if mode == "cpu" or (mode == "auto" and not global_gpu_on):
            use_gpu = False
            eff_ngl = 0
        elif mode == "custom" and raw_ngl > 0:
            use_gpu = True
            eff_ngl = raw_ngl
        else:
            use_gpu = True
            eff_ngl = 999

        local_threads = max(0, int(lp.get("threads", 0) or 0))
        eff_threads = local_threads if local_threads > 0 else global_cpu_threads

        llama_use_gpu = use_gpu and llama_bk != "cpu"
        sd_use_gpu = use_gpu and sd_bk != "cpu"
        ngl_cli = ("auto" if mode == "auto" else str(eff_ngl)) if llama_use_gpu else "0"

        return {
            "device_mode": mode,
            "follows_global": mode == "auto",
            "global_gpu_acceleration": global_gpu_on,
            "gpu_device_id": global_gpu_id,
            "use_gpu": use_gpu,
            "llama_use_gpu": llama_use_gpu,
            "sd_use_gpu": sd_use_gpu,
            "effective_ngl": eff_ngl if llama_use_gpu else 0,
            "ngl_cli": ngl_cli,
            "effective_threads": eff_threads,
            "llama_backend": llama_bk,
            "sd_backend": sd_bk,
        }

    def get_launch_params(self, model_id: str = "") -> dict[str, Any]:
        saved = self.config_service.get_config_value("local_ai_launch_params", {}) or {}
        merged = dict(self.DEFAULT_LAUNCH_PARAMS)
        if isinstance(saved, dict):
            merged.update({k: v for k, v in saved.items() if v is not None})
        if model_id:
            overrides_all = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
            ov = overrides_all.get(model_id) if isinstance(overrides_all, dict) else None
            if isinstance(ov, dict):
                merged.update({k: v for k, v in ov.items() if v is not None and v != ""})
        return merged

    def save_global_launch_params(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_launch_params()
        cur.update(updates)
        self.config_service.set_config_value("local_ai_launch_params", cur)
        return cur

    def get_model_override(self, model_id: str) -> dict[str, Any]:
        all_ov = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
        return dict(all_ov.get(model_id) or {}) if isinstance(all_ov, dict) else {}

    def save_model_override(self, model_id: str, override: dict[str, Any]) -> None:
        all_ov = dict(self.config_service.get_config_value("local_ai_model_overrides", {}) or {})
        cleaned = {k: v for k, v in override.items() if v is not None and v != ""}
        if cleaned:
            all_ov[model_id] = cleaned
        else:
            all_ov.pop(model_id, None)
        self.config_service.set_config_value("local_ai_model_overrides", all_ov)

    def _idle_keepalive_watchdog(self) -> None:
        while True:
            time.sleep(20.0)
            try:
                params = self.get_launch_params()
                ka_min = int(params.get("keep_alive_minutes", 15))
                if ka_min <= 0:
                    continue
                with self._lock:
                    if (
                        self.is_llama_running
                        and self._active_generations <= 0
                        and (time.monotonic() - self._last_active_ts) >= ka_min * 60.0
                    ):
                        self.unload_model()
            except Exception:
                pass

    # ── 会话历史轻量持久化（仅存文本与图片路径，绝不缓存巨型 Base64） ──

    @property
    def _sessions_file(self) -> Path:
        d = Path(self.config_service.get_data_dir()) / "ai_studio"
        d.mkdir(parents=True, exist_ok=True)
        return d / "sessions.json"

    def load_sessions(self) -> list[dict[str, Any]]:
        p = self._sessions_file
        if not p.is_file():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            out_studio = Path(self.config_service.get_output_dir()) / "ai_studio"
            for sess in data:
                for msg in sess.get("messages") or []:
                    for path_key in ("image_path", "video_path", "audio_path", "svg_path"):
                        ip = str(msg.get(path_key) or "")
                        if ip and not Path(ip).is_file():
                            rebased = out_studio / Path(ip.replace("\\", "/")).name
                            if rebased.is_file():
                                msg[path_key] = str(rebased)
            return data
        except Exception:
            return []

    def save_sessions(self, sessions: list[dict[str, Any]]) -> None:
        trimmed = sessions[:40]
        if len(sessions) > 40:
            # 自动清理超出 40 条上限被淘汰旧会话的预览缩略图缓存
            self.cleanup_removed_sessions(sessions[40:], trimmed, delete_artifacts=False)
        p = self._sessions_file
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    def list_session_managed_artifacts(
        self,
        removed_sessions: list[dict[str, Any]],
        remaining_sessions: list[dict[str, Any]],
    ) -> tuple[list[Path], list[Path]]:
        """统计待删对话在 ai_studio 输出目录中产生的独立产物与预览缓存（绝不包含用户外部原文件）。"""
        out_root = (Path(self.config_service.get_output_dir()) / "ai_studio").resolve()
        still_used: set[Path] = set()
        for sess in remaining_sessions:
            for msg in sess.get("messages") or []:
                for k in ("image_path", "video_path", "audio_path", "svg_path"):
                    raw = str(msg.get(k) or "").strip()
                    if raw:
                        try:
                            still_used.add(Path(raw).resolve())
                        except Exception:
                            pass

        media_files: list[Path] = []
        cache_files: list[Path] = []
        seen: set[Path] = set()
        for sess in removed_sessions:
            for msg in sess.get("messages") or []:
                for k in ("image_path", "video_path", "audio_path", "svg_path"):
                    raw = str(msg.get(k) or "").strip()
                    if not raw:
                        continue
                    try:
                        fp = Path(raw).resolve()
                    except Exception:
                        continue
                    if fp in still_used or fp in seen:
                        continue
                    # 严格限定仅管理 ai_studio 专属输出目录内的生成文件，绝不误删用户外部原图/原视频
                    if fp.is_relative_to(out_root):
                        seen.add(fp)
                        if fp.is_file():
                            media_files.append(fp)
                        prev = fp.with_suffix(".preview.png")
                        if prev.is_file() and prev not in seen:
                            seen.add(prev)
                            cache_files.append(prev)
        return media_files, cache_files

    def cleanup_removed_sessions(
        self,
        removed_sessions: list[dict[str, Any]],
        remaining_sessions: list[dict[str, Any]],
        *,
        delete_artifacts: bool = True,
    ) -> dict[str, int]:
        """清理被删除对话的缩略图缓存，并按需一并删除该对话生成的本地图片/视频/音频产物。"""
        media_files, cache_files = self.list_session_managed_artifacts(removed_sessions, remaining_sessions)
        freed_bytes = 0
        deleted_count = 0
        targets = [*cache_files, *(media_files if delete_artifacts else [])]
        for p in targets:
            try:
                if p.is_file():
                    freed_bytes += p.stat().st_size
                    p.unlink(missing_ok=True)
                    deleted_count += 1
            except Exception:
                pass
        if delete_artifacts:
            ws_root = Path(self.config_service.get_data_dir()) / "ai_studio" / "workspace"
            for sess in removed_sessions:
                sid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(sess.get("id") or ""))[:32]
                if sid:
                    ws_dir = ws_root / sid
                    if ws_dir.is_dir():
                        try:
                            for fp in ws_dir.rglob("*"):
                                if fp.is_file():
                                    freed_bytes += fp.stat().st_size
                                    deleted_count += 1
                            shutil.rmtree(ws_dir, ignore_errors=True)
                        except Exception:
                            pass
        return {"deleted_files": deleted_count, "freed_bytes": freed_bytes}

    # ── 引擎状态与生命周期管理 ──

    @property
    def is_llama_running(self) -> bool:
        with self._lock:
            return self._llama_proc is not None and self._llama_proc.poll() is None

    @property
    def loaded_model(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self.is_llama_running:
                if self._loaded_model and self._loaded_model.get("capability") in ("image_gen", "video_gen", "tts", "music_gen"):
                    return self._loaded_model
                return None
            return self._loaded_model

    @property
    def api_base_url(self) -> str:
        with self._lock:
            if self.is_llama_running and self._llama_port > 0:
                return f"http://127.0.0.1:{self._llama_port}/v1"
            return ""

    def _resolve_engine_binary(self, ext_key: str) -> Path:
        store = get_extension_store(self.config_service)
        info = store.inspect(ext_key)
        if info.state not in ("installed", "external") or not info.path:
            title = "llama.cpp" if ext_key == "llama_cpp" else "stable-diffusion.cpp"
            raise EngineNotInstalledError(ext_key, f"尚未安装 {title} 推理引擎，请点击安装后再加载模型")
        return Path(info.path)

    def _release_idle_llama_for_upgrade(self) -> None:
        with self._lock:
            if self._active_generations > 0 or (self._tts_proc is not None and self._tts_proc.poll() is None):
                raise RuntimeError("大模型正在生成内容，请先停止当前生成后再更新扩展")
            self.unload_model()

    def _release_idle_sd_for_upgrade(self) -> None:
        with self._lock:
            if self._sd_proc is not None and self._sd_proc.poll() is None:
                raise RuntimeError("正在执行生图或视频任务，请等待或取消后再更新扩展")

    def unload_model(self) -> None:
        with self._lock:
            proc = self._llama_proc
            self._llama_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(proc)

    def shutdown_all(self) -> None:
        with self._lock:
            lp = self._llama_proc
            sp = self._sd_proc
            tp = self._tts_proc
            self._llama_proc = None
            self._sd_proc = None
            self._tts_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(lp)
        _terminate_proc_tree(sp)
        _terminate_proc_tree(tp)

    def save_svg_artifact(self, svg_code: str) -> str:
        """将生成的 SVG 源码落盘至 ai_studio 输出目录，便于气泡原生预览与会话持久化。"""
        code = (svg_code or "").strip()
        if not code:
            return ""
        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"svg_{int(time.time())}_{uuid.uuid4().hex[:6]}.svg"
        out_path.write_text(code, encoding="utf-8")
        return str(out_path)

    def load_model(self, model_record: dict[str, Any], *, ctx_size: Optional[int] = None) -> dict[str, Any]:
        """挂载指定模型：生图/视频/语音/生曲按需单次调用；语言/多模态模型按配置参数拉起常驻 llama-server。"""
        cap = str(model_record.get("capability") or "chat")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")

        from services.gguf_model_service import (
            _SHARD_RE,
            _is_ple_or_ngram_gguf,
            check_missing_gguf_shards,
            is_image_to_svg_model,
        )

        missing_shards = check_missing_gguf_shards(str(model_path), model_record)
        if missing_shards:
            if any("主模型权重" in s for s in missing_shards):
                raise RuntimeError(
                    f"当前仅下载了该模型的附属词表分片 ({model_path.name})，缺少主模型权重文件。"
                    "请前往「我的模型」点击该模型右侧的「补全分卷」（已下载的词表与视觉组件会自动保留复用，仅补充下载主模型权重）。"
                )
            raise RuntimeError(
                f"该模型为多分卷模型，本地尚缺少分卷文件：{', '.join(missing_shards)}（例如仓库独立存放的共享词表分卷）。"
                "请前往「我的模型」点击该模型右侧的「补全分卷」继续下载剩余分片（已下载的文件会自动保留复用，无需重下）。"
            )

        if cap in ("image_gen", "video_gen"):
            self._resolve_engine_binary("sd_cpp")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（生成完成后自动释放内存）"}

        if cap in ("tts", "music_gen"):
            llama_bin = self._resolve_engine_binary("llama_cpp")
            tts_bin = llama_bin.parent / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
            if not tts_bin.is_file():
                raise EngineUpgradeRequiredError("llama_cpp", "当前 llama.cpp 版本缺少语音组件 llama-tts，请在扩展管理中点击更新")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（合成完成后自动释放内存）"}

        mid = str(model_record.get("id") or "")
        meta = _enrich_record_gguf_meta(model_record)
        is_img2svg = is_image_to_svg_model(model_record)
        if is_img2svg:
            mmproj_req = str(model_record.get("mmproj_path") or "").strip()
            if not mmproj_req or not Path(mmproj_req).is_file():
                raise RuntimeError(
                    "该「图转矢量 SVG」模型缺少配套视觉投影文件 (mmproj-*.gguf)，"
                    "请前往「我的模型」点击「补全分卷」补充下载后再试。"
                )
        lp = self.get_launch_params(mid)
        comp = self.resolve_compute_policy(mid)
        has_user_ctx_override = (ctx_size is not None) or ("ctx_size" in self.get_model_override(mid))
        eff_ctx = int(ctx_size) if ctx_size is not None else int(lp.get("ctx_size", 8192))
        native_ctx = int(meta.get("context_length") or 0)
        if is_img2svg and not has_user_ctx_override and native_ctx >= 16384 and 0 < eff_ctx < min(native_ctx, 32768):
            # Unlimited-SVG 视觉前缀约 1200 tokens，复杂矢量图常输出 10K~30K tokens，未设专属覆盖时自动抬升至原生 32K 上下文
            eff_ctx = min(native_ctx, 32768)
        if eff_ctx > 0 and native_ctx > 0 and not has_user_ctx_override and eff_ctx > native_ctx:
            eff_ctx = native_ctx
        ctx_arg = "0" if eff_ctx <= 0 else str(max(256, eff_ctx))
        eff_ngl = int(comp["effective_ngl"])
        llama_use_gpu = bool(comp["llama_use_gpu"])
        gpu_dev_id = int(comp["gpu_device_id"])
        threads = int(comp["effective_threads"])
        parallel = int(lp.get("parallel", 1))
        flash_attn = bool(lp.get("flash_attn", True)) and llama_use_gpu
        kv_type = str(lp.get("kv_cache_type") or "f16").lower()
        extra_args_str = str(lp.get("extra_args") or "").strip()
        use_jinja = bool(meta.get("has_chat_template", True))
        arch_low = str(meta.get("architecture") or "").lower()

        ple_path = str(model_record.get("ple_path") or "").strip()
        if ple_path and not Path(ple_path).is_file():
            sib_cand = model_path.parent / Path(ple_path).name
            ple_path = str(sib_cand) if sib_cand.is_file() else ""
        if not ple_path and arch_low == "qwen4exp" and not _SHARD_RE.match(model_path.name) and model_path.parent.is_dir():
            for sib in sorted(model_path.parent.glob("*.gguf")):
                if sib != model_path and sib.is_file() and _is_ple_or_ngram_gguf(sib.name):
                    ple_path = str(sib)
                    break

        target_sig = (mid, eff_ctx, llama_use_gpu, eff_ngl, gpu_dev_id, threads, parallel, flash_attn, kv_type, extra_args_str, use_jinja, ple_path)

        # 若当前已加载同一模型且启动参数与计算设备完全一致，直接复用并刷新保活时间
        with self._lock:
            if (
                self.is_llama_running
                and self._loaded_model
                and self._loaded_signature == target_sig
            ):
                self._last_active_ts = time.monotonic()
                return {"mode": cap, "api_base": self.api_base_url, "status": "运行中"}

        llama_bin = self._resolve_engine_binary("llama_cpp")
        self.unload_model()

        ngl_cli = str(comp.get("ngl_cli") or eff_ngl)
        port = _pick_free_port()
        cmd = [
            str(llama_bin),
            "-m", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-ngl", ngl_cli,
            "-c", ctx_arg,
            "-fa", "on" if flash_attn else "off",
        ]
        if ngl_cli == "auto" and not any(f in extra_args_str for f in ("--fit", "-fit ")):
            cmd.extend(["--fit", "on"])
        if not llama_use_gpu:
            cmd.extend(["--device", "none"])
        elif gpu_dev_id > 0 and sys.platform != "darwin":
            cmd.extend(["-sm", "none", "-mg", str(gpu_dev_id)])
        if use_jinja:
            cmd.append("--jinja")
        if threads > 0:
            cmd.extend(["-t", str(threads)])
        if parallel > 1:
            cmd.extend(["-np", str(parallel)])
        if kv_type in ("q8_0", "q4_0"):
            cmd.extend(["-ctk", kv_type, "-ctv", kv_type])
        mmproj = str(model_record.get("mmproj_path") or "").strip()
        if mmproj and Path(mmproj).is_file():
            cmd.extend(["--mmproj", mmproj])
        if ple_path and Path(ple_path).is_file():
            cmd.extend(["--ple", ple_path])
        if (ple_path and Path(ple_path).is_file()) or arch_low == "qwen4exp":
            if not any(flag in extra_args_str for flag in ("--load-mode", "-lm ", "--lazy-mode", "-lzm", "--override-tensor", "-ot ")):
                cmd.extend(["--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU"])
        if extra_args_str:
            try:
                cmd.extend(shlex.split(extra_args_str))
            except Exception:
                pass

        self._stderr_tail.clear()
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
            "env": _build_lib_env(llama_bin),
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)

        def _drain_stderr(p: subprocess.Popen) -> None:
            try:
                if p.stderr is not None:
                    for raw_line in iter(p.stderr.readline, b""):
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if line:
                            self._stderr_tail.append(line)
            except Exception:
                pass
            finally:
                if p.stderr is not None:
                    try:
                        p.stderr.close()
                    except Exception:
                        pass

        threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name="llama-stderr-drain").start()

        # 轮询 /health 等待模型加载进显存/内存（最大等待 90s 支持超大 MoE 模型冷启动）
        health_url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + 90.0
        with httpx.Client(timeout=1.5) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    time.sleep(0.03)
                    tail_lines = list(self._stderr_tail)
                    full_err = "\n".join(tail_lines)
                    root_err = _extract_llama_root_error(tail_lines)
                    _terminate_proc_tree(proc)
                    low_err = full_err.lower()
                    # 兼容极旧版未支持 -ngl auto / --fit 的 llama-server 二进制：自动降级为数值 -ngl 999 重拉一次
                    if ngl_cli == "auto" and any(
                        tok in low_err
                        for tok in ("invalid argument: auto", "invalid value 'auto'", "unknown option: --fit", "invalid argument: --fit")
                    ):
                        ngl_cli = "999"
                        fb_cmd = [x for x in cmd if x not in ("--fit",)]
                        for i_c in range(len(fb_cmd) - 1):
                            if fb_cmd[i_c] == "-ngl" and fb_cmd[i_c + 1] == "auto":
                                fb_cmd[i_c + 1] = "999"
                        if "on" in fb_cmd and "--fit" in cmd:
                            fit_idx = cmd.index("--fit")
                            if fit_idx + 1 < len(cmd) and cmd[fit_idx + 1] == "on":
                                fb_cmd = cmd[:fit_idx] + cmd[fit_idx + 2:]
                                for i_c in range(len(fb_cmd) - 1):
                                    if fb_cmd[i_c] == "-ngl" and fb_cmd[i_c + 1] == "auto":
                                        fb_cmd[i_c + 1] = "999"
                        self._stderr_tail.clear()
                        proc = subprocess.Popen(fb_cmd, **popen_kwargs)
                        threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name="llama-stderr-drain-fb").start()
                        continue
                    if "failed to load gguf split" in low_err or ("no such file or directory" in low_err and "-of-" in low_err):
                        raise RuntimeError(
                            f"加载分卷模型失败（缺少关联分卷文件），请前往「我的模型」点击「补全分卷」补齐缺失分片。\n详情：{root_err}"
                        )
                    if "error loading model hyperparameters" in low_err and ".context_length" in low_err:
                        raise RuntimeError(
                            "该 GGUF 文件缺少主模型超参数（通常是独立拆分的 PLE/Engram 词表分片或附属组件，而非主模型权重文件）。"
                            f"请前往「我的模型」点击「补全分卷」补充下载主模型权重。\n详情：{root_err}"
                        )
                    if any(k in low_err for k in ("unknown model architecture", "arch not supported", "unsupported model")):
                        store = get_extension_store(self.config_service)
                        try:
                            info = store.check_updates(force=False).get("llama_cpp") or store.inspect("llama_cpp")
                        except Exception:
                            info = store.inspect("llama_cpp")
                        if getattr(info, "update_available", False) or not getattr(info, "installed_tag", ""):
                            raise EngineUpgradeRequiredError(
                                "llama_cpp",
                                f"当前模型架构较新，现有 llama.cpp 引擎尚不支持，请点击「更新」升级引擎后再试。\n详情：{root_err}",
                            )
                        raise RuntimeError(
                            f"本机 llama.cpp 引擎已是最新官方版 ({info.installed_tag})，但该模型使用的实验架构尚未被官方引擎支持。\n详情：{root_err}"
                        )
                    raise RuntimeError(f"启动模型引擎失败:\n{root_err or '进程异常退出（请检查可用内存或启动参数）'}")
                try:
                    r = client.get(health_url)
                    if r.status_code == 200:
                        with self._lock:
                            self._llama_proc = proc
                            self._llama_port = port
                            self._loaded_model = dict(model_record)
                            self._loaded_signature = target_sig
                            self._last_active_ts = time.monotonic()
                        return {"mode": cap, "api_base": f"http://127.0.0.1:{port}/v1", "status": "运行中"}
                except Exception:
                    pass
                time.sleep(0.25)

        _terminate_proc_tree(proc)
        raise TimeoutError("加载大模型超时（超过 90 秒未就绪），请检查模型完整性或可用内存")

    # ── 流式对话 / 思考 / 看图问答 / 文档分析 / SVG 生成 ──

    def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        enable_thinking: bool = True,
        tools: Optional[list[dict[str, Any]]] = None,
        cancel_event: Optional[threading.Event] = None,
        on_chunk: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import is_image_to_svg_model, resolve_model_reference_policy
        from services.local_ai_agent_harness import detect_tail_repetition, repair_llm_json

        base = self.api_base_url
        if not base:
            raise RuntimeError("尚未加载对话模型，请先在上方选择或下载一款模型")

        loaded_rec = self._loaded_model or {}
        loaded_meta = _enrich_record_gguf_meta(loaded_rec) if loaded_rec else {}
        loaded_arch = str(loaded_meta.get("architecture") or "").lower()
        loaded_low = f"{loaded_rec.get('id', '')} {loaded_rec.get('title', '')}".lower()
        is_qwen_think_family = ("qwen3" in loaded_arch or "qwen3" in loaded_low or "qwen4" in loaded_low)
        is_img2svg = is_image_to_svg_model(loaded_rec)
        is_svg_cap = is_img2svg or (str(loaded_rec.get("capability") or "") == "svg")
        eff_ctx_now = int(self.get_launch_params(str(loaded_rec.get("id") or "")).get("ctx_size") or 0)
        ref_policy = resolve_model_reference_policy(loaded_rec, ctx_size=eff_ctx_now)
        ff_bin, fp_bin = self._resolve_ffmpeg_tools()

        # 组装标准 OpenAI 多模态与 Tool-Call 消息结构
        wire_messages: list[dict[str, Any]] = []
        if is_img2svg:
            wire_messages = prepare_unlimited_svg_messages(messages)
        else:
            _video_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            _audio_exts = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
            for idx, m in enumerate(messages):
                is_latest_turn = idx == len(messages) - 1
                role = m.get("role", "user")
                if role == "tool":
                    wire_messages.append({
                        "role": "tool",
                        "tool_call_id": str(m.get("tool_call_id") or ""),
                        "name": str(m.get("name") or ""),
                        "content": str(m.get("content") or ""),
                    })
                    continue
                if role == "assistant" and m.get("tool_calls"):
                    wire_messages.append({
                        "role": "assistant",
                        "content": str(m.get("content") or ""),
                        "tool_calls": list(m["tool_calls"]),
                    })
                    continue

                raw_content = m.get("content")
                if isinstance(raw_content, list):
                    wire_messages.append({"role": role, "content": raw_content})
                    continue
                text = str(raw_content or "")
                if is_latest_turn and role == "user" and not enable_thinking and is_qwen_think_family:
                    # 仅对支持 /no_think 软指令的 Qwen3+ 架构附加，避免污染其他非预设模型提示词
                    if "/no_think" not in text:
                        text = f"{text}\n/no_think"

                all_media = [Path(p) for p in (m.get("images") or []) if Path(p).is_file()]
                vid_paths = [Path(p) for p in (m.get("videos") or []) if Path(p).is_file()] + [
                    p for p in all_media if p.suffix.lower() in _video_exts
                ]
                aud_paths = [Path(p) for p in (m.get("audios") or []) if Path(p).is_file()] + [
                    p for p in all_media if p.suffix.lower() in _audio_exts
                ]
                img_paths = [
                    p for p in all_media
                    if p.suffix.lower() not in _video_exts and p.suffix.lower() not in _audio_exts
                ]
                vid_paths = list(dict.fromkeys(vid_paths))
                aud_paths = list(dict.fromkeys(aud_paths))
                img_paths = list(dict.fromkeys(img_paths))

                max_docs = int(ref_policy.get("max_docs") or 0)
                doc_paths = [Path(p) for p in (m.get("docs") or []) if Path(p).is_file()]
                doc_paths = doc_paths[:max_docs] if max_docs > 0 else []
                if doc_paths:
                    per_doc_chars = max(4000, 24000 // max(1, len(doc_paths)))
                    doc_blocks = []
                    for dp in doc_paths:
                        try:
                            doc_blocks.append(f"【参考文档：{dp.name}】\n{extract_document_text(dp, max_chars=per_doc_chars)}")
                        except Exception as exc:
                            doc_blocks.append(f"【文档 {dp.name} 解析失败: {exc}】")
                    text = "\n\n".join(doc_blocks) + ("\n\n" + text if text else "")

                max_imgs = int(ref_policy.get("max_images") or 0)
                max_vids = int(ref_policy.get("max_videos") or 0)
                max_auds = int(ref_policy.get("max_audios") or 0)

                if img_paths and max_imgs <= 0:
                    if is_latest_turn and role == "user":
                        raise ValueError("当前模型不支持图片输入，请切换支持「图片输入」的视觉模型后再试。")
                    img_paths = []
                elif len(img_paths) > max_imgs:
                    img_paths = img_paths[:max_imgs]

                if vid_paths and max_vids <= 0:
                    if is_latest_turn and role == "user":
                        raise ValueError("当前模型不支持视频参考输入，请切换支持视频理解的视觉模型（如 Qwen2.5/3-VL、Qwen3.5、MiniCPM-V/o）或改传静态图片。")
                    vid_paths = []
                elif len(vid_paths) > max_vids:
                    vid_paths = vid_paths[:max_vids]

                if aud_paths and max_auds <= 0:
                    if is_latest_turn and role == "user":
                        raise ValueError("当前模型不含原生音频理解投影器，不支持语音附件输入，请切换 Omni 全模态模型。")
                    aud_paths = []
                elif len(aud_paths) > max_auds:
                    aud_paths = aud_paths[:max_auds]

                if img_paths or vid_paths or aud_paths:
                    vframe_budget = max(2, int(ref_policy.get("vlm_max_video_frames") or 4))
                    per_vid_frames = max(2, vframe_budget // max(1, len(vid_paths))) if vid_paths else 0
                    est_visual_total = len(img_paths) + len(vid_paths) * per_vid_frames
                    eff_img_side = compute_adaptive_vlm_image_max_side(
                        int(ref_policy.get("max_image_side") or 1536),
                        est_visual_total,
                    )
                    eff_vid_side = min(896, eff_img_side)

                    parts: list[dict[str, Any]] = [
                        {"type": "image_url", "image_url": {"url": encode_image_for_vlm(ip, max_side=eff_img_side)}}
                        for ip in img_paths
                    ]
                    for vp in vid_paths:
                        for frame_uri in extract_video_frames_for_vlm(vp, max_frames=per_vid_frames, max_side=eff_vid_side):
                            parts.append({"type": "image_url", "image_url": {"url": frame_uri}})
                    max_aud_dur = float(ref_policy.get("max_audio_duration_s") or 60.0)
                    for ap in aud_paths:
                        parts.append(
                            encode_audio_for_omni(
                                ap,
                                max_duration_s=max_aud_dur,
                                ffmpeg_bin=ff_bin,
                                ffprobe_bin=fp_bin,
                            )
                        )
                    if vid_paths and not img_paths:
                        default_q = "请详细分析这段视频画面。"
                    elif aud_paths and not img_paths and not vid_paths:
                        default_q = "请听取并理解这段音频内容。"
                    else:
                        default_q = "请详细分析这些图片。" if len(img_paths) > 1 else "请详细分析这张图片。"
                    parts.append({"type": "text", "text": text or default_q})
                    wire_messages.append({"role": role, "content": parts})
                else:
                    wire_messages.append({"role": role, "content": text})

        eff_max_tokens = -1 if int(max_tokens or 0) <= 0 else max(64, int(max_tokens))
        if is_img2svg:
            # 严格遵循 baidu/Unlimited-SVG 推荐采样：零重复惩罚、禁用 top_k/min_p 截断、不传 thinking kwargs
            payload: dict[str, Any] = {
                "model": loaded_rec.get("title", "local-gguf"),
                "messages": wire_messages,
                "temperature": max(0.0, float(temperature)),
                "max_tokens": eff_max_tokens,
                "top_p": 1.0,
                "top_k": 0,
                "min_p": 0.0,
                "repeat_penalty": 1.0,
                "stream": True,
            }
        else:
            quant_up = str(loaded_rec.get("quant") or "").upper()
            is_low_bit_quant = any(tag in quant_up for tag in ("IQ1", "IQ2", "Q2"))
            eff_top_k = int(loaded_meta.get("sampling_top_k") or 0) or (20 if is_low_bit_quant else 40)
            eff_top_p = float(loaded_meta.get("sampling_top_p") or 0.0) or 0.95
            eff_min_p = float(loaded_meta.get("sampling_min_p") or 0.0) or (0.02 if is_low_bit_quant else 0.01)

            payload = {
                "model": loaded_rec.get("title", "local-gguf"),
                "messages": wire_messages,
                "temperature": float(temperature),
                "max_tokens": eff_max_tokens,
                "top_k": eff_top_k,
                "top_p": eff_top_p,
                "min_p": eff_min_p,
                "stream": True,
                "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
            }
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"

        t0 = time.perf_counter()
        ttft_ms = 0.0
        token_chunks = 0
        reasoning_buf: list[str] = []
        content_buf: list[str] = []
        tool_calls_acc: dict[int, dict[str, Any]] = {}

        with self._lock:
            self._active_generations += 1
            self._last_active_ts = time.monotonic()
        try:
            read_timeout = 300.0 if is_img2svg else 120.0
            with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=5.0)) as client:
                def _stream_once(req_payload: dict[str, Any]) -> tuple[int, str]:
                    nonlocal ttft_ms, token_chunks
                    reasoning_buf.clear()
                    content_buf.clear()
                    tool_calls_acc.clear()
                    with client.stream("POST", f"{base}/chat/completions", json=req_payload) as resp:
                        if resp.status_code >= 400:
                            return resp.status_code, resp.read().decode("utf-8", errors="replace")[:400]
                        for raw_line in resp.iter_lines():
                            if cancel_event and cancel_event.is_set():
                                break
                            line = raw_line.strip()
                            if not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                pkt = json.loads(data_str)
                            except Exception:
                                continue
                            choices = pkt.get("choices") or []
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or {}
                            r_tok = delta.get("reasoning_content") or ""
                            c_tok = delta.get("content") or ""
                            tc_deltas = delta.get("tool_calls") or []
                            if not r_tok and not c_tok and not tc_deltas:
                                continue
                            if ttft_ms == 0.0:
                                ttft_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                            token_chunks += 1
                            if r_tok:
                                reasoning_buf.append(r_tok)
                            if c_tok:
                                content_buf.append(c_tok)
                            for tc_d in tc_deltas:
                                if not isinstance(tc_d, dict):
                                    continue
                                tc_idx = int(tc_d.get("index") or 0)
                                slot = tool_calls_acc.setdefault(
                                    tc_idx,
                                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                                )
                                if tc_d.get("id"):
                                    slot["id"] = str(tc_d["id"])
                                fn_d = tc_d.get("function") or {}
                                if fn_d.get("name"):
                                    slot["function"]["name"] += str(fn_d["name"])
                                if fn_d.get("arguments"):
                                    slot["function"]["arguments"] += str(fn_d["arguments"])

                            joined_content = "".join(content_buf)
                            # 小模型流式末尾死循环复读实时截断保护（SVG 含大量相似坐标 <path>，禁用数字掩码复读截断避免误杀）
                            if (not is_svg_cap) and c_tok and (token_chunks % 36 == 0) and len(joined_content) >= 480:
                                trimmed = detect_tail_repetition(joined_content)
                                if trimmed is not None:
                                    content_buf.clear()
                                    content_buf.append(trimmed)
                                    break

                            inline_think, clean_ans = split_think_and_answer(joined_content)
                            full_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
                            elapsed = max(0.05, time.perf_counter() - t0)
                            tps = round(token_chunks / elapsed, 1)
                            if on_chunk and (r_tok or c_tok):
                                on_chunk({
                                    "thinking": full_think,
                                    "answer": clean_ans if ("<think>" in joined_content) else joined_content,
                                    "ttft_ms": ttft_ms,
                                    "tps": tps,
                                })
                        return 200, ""

                st_code, err_body = _stream_once(payload)
                if st_code >= 400 and "chat_template_kwargs" in payload:
                    fallback_payload = dict(payload)
                    fallback_payload.pop("chat_template_kwargs", None)
                    st_code, err_body = _stream_once(fallback_payload)
                if st_code >= 400 and "tools" in payload:
                    # 兼容社区无原生 tools Jinja 宏的 GGUF 模板：自动降级为 <tool_call> 文本协议
                    xml_payload = dict(payload)
                    xml_payload.pop("chat_template_kwargs", None)
                    xml_tools = xml_payload.pop("tools", [])
                    xml_payload.pop("tool_choice", None)
                    compact_defs = json.dumps(
                        [{"name": t["function"]["name"], "description": t["function"]["description"], "parameters": t["function"]["parameters"]} for t in xml_tools],
                        ensure_ascii=False,
                    )
                    xml_instruction = (
                        f"\n\n【工具调用格式】需要调用工具时，请严格输出：\n"
                        f'<tool_call>{{"name": "工具名", "arguments": {{...}}}}</tool_call>\n'
                        f"可用工具列表：{compact_defs}"
                    )
                    flat_msgs: list[dict[str, Any]] = []
                    for wm in wire_messages:
                        if wm["role"] == "system" and not flat_msgs:
                            flat_msgs.append({"role": "system", "content": str(wm.get("content") or "") + xml_instruction})
                        elif wm["role"] == "assistant" and wm.get("tool_calls"):
                            tc_lines = [
                                f"<tool_call>{json.dumps({'name': c['function']['name'], 'arguments': repair_llm_json(c['function'].get('arguments'))}, ensure_ascii=False)}</tool_call>"
                                for c in wm["tool_calls"]
                            ]
                            flat_msgs.append({"role": "assistant", "content": ((wm.get("content") or "") + "\n" + "\n".join(tc_lines)).strip()})
                        elif wm["role"] == "tool":
                            flat_msgs.append({"role": "user", "content": f"【工具 {wm.get('name')} 返回结果】\n{wm.get('content')}"})
                        else:
                            flat_msgs.append(wm)
                    if not flat_msgs or flat_msgs[0]["role"] != "system":
                        flat_msgs.insert(0, {"role": "system", "content": xml_instruction.strip()})
                    xml_payload["messages"] = flat_msgs
                    st_code, err_body = _stream_once(xml_payload)
                if st_code >= 400:
                    raise RuntimeError(f"本地推理请求异常 ({st_code}): {err_body}")
        finally:
            with self._lock:
                self._active_generations = max(0, self._active_generations - 1)

        joined_final = "".join(content_buf)
        if not is_svg_cap:
            trimmed_final = detect_tail_repetition(joined_final)
            if trimmed_final is not None:
                joined_final = trimmed_final
        inline_think, clean_ans = split_think_and_answer(joined_final)
        final_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
        final_ans = clean_ans if ("<think>" in joined_final) else joined_final
        final_tool_calls = [
            {
                "id": slot["id"] or f"call_{idx}_{uuid.uuid4().hex[:6]}",
                "type": "function",
                "function": slot["function"],
            }
            for idx, slot in sorted(tool_calls_acc.items())
            if slot["function"]["name"]
        ]
        elapsed = max(0.05, time.perf_counter() - t0)
        return {
            "thinking": final_think,
            "answer": final_ans,
            "tool_calls": final_tool_calls,
            "svg_code": extract_svg_block(final_ans),
            "ttft_ms": ttft_ms,
            "tps": round(token_chunks / elapsed, 1),
            "tokens": token_chunks,
        }

    # ── 本地 GGUF 文生图 / 图生图 (stable-diffusion.cpp) ──

    def generate_image(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 768,
        height: int = 768,
        steps: int = 8,
        cfg_scale: Optional[float] = None,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        strength: float = 0.72,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import GgufModelService, resolve_model_reference_policy

        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"生图模型文件不存在: {model_path}")

        raw_imgs: list[Path] = []
        if init_image and Path(init_image).is_file():
            raw_imgs.append(Path(init_image))
        for rp in (ref_images or []):
            if rp and Path(rp).is_file() and Path(rp) not in raw_imgs:
                raw_imgs.append(Path(rp))

        img_grid, img_min_px, _ = _resolve_diffusion_spatial_grid(model_record, "image_gen")
        exact_restore_wh: Optional[tuple[int, int]] = None
        if int(width or 0) <= 0 or int(height or 0) <= 0:
            width, height, exact_restore_wh = resolve_adaptive_media_dimensions(
                capability="image_gen",
                model_record=model_record,
                prompt=prompt,
                init_image=init_image,
                ref_images=raw_imgs,
            )
        else:
            width = max(img_min_px, min(2560, int(round(int(width) / float(img_grid))) * img_grid))
            height = max(img_min_px, min(2560, int(round(int(height) / float(img_grid))) * img_grid))
        steps = max(1, min(150, int(steps)))
        strength = max(0.05, min(1.0, float(strength)))

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)
        out_path = out_dir / f"gen_{int(time.time())}_{actual_seed}.png"

        has_any_ref = bool(raw_imgs)
        try:
            model_record = GgufModelService.instance(self.config_service).ensure_diffusion_companions(
                model_record,
                need_vision=has_any_ref,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        except InterruptedError:
            raise
        except Exception as comp_exc:
            raise RuntimeError(str(comp_exc)) from comp_exc

        meta = _enrich_record_gguf_meta(model_record)
        ref_policy = resolve_model_reference_policy(model_record)
        max_ref_imgs = int(ref_policy.get("max_images") or 0)
        img_role = str(ref_policy.get("image_role") or "none")
        if raw_imgs and max_ref_imgs <= 0:
            raise ValueError(f"当前模型（{model_record.get('title') or model_path.stem}）为纯文生图架构，不支持传入参考图或底图。")
        if raw_imgs and len(raw_imgs) > max_ref_imgs:
            if max_ref_imgs == 1:
                raise ValueError(
                    f"当前模型（{model_record.get('title') or model_path.stem}）最多仅支持 1 张参考底图重绘（不支持多参考图联合注入），请仅保留 1 张参考图。"
                )
            raise ValueError(
                f"当前模型最多支持 {max_ref_imgs} 张参考图片（当前传入了 {len(raw_imgs)} 张），请精简参考图数量后再试。"
            )

        arch = str(meta.get("architecture") or "").lower()
        layout = str(meta.get("diffusion_layout") or "")
        low_name = f"{model_record.get('id', '')} {model_path.name}".lower()
        vae_path = str(model_record.get("vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or "llm").strip()
        llm_vis_path = str(model_record.get("llm_vision_path") or "").strip()
        clip_l_path = str(model_record.get("clip_l_path") or "").strip()
        clip_g_path = str(model_record.get("clip_g_path") or "").strip()
        clip_vis_path = str(model_record.get("clip_vision_path") or "").strip()
        has_split_aux = any(
            p and Path(p).is_file()
            for p in (vae_path, te_path, llm_vis_path, clip_l_path, clip_g_path)
        )
        if has_split_aux or layout == "standalone_dit":
            self.unload_model()

        if layout == "bundled" and not has_split_aux:
            model_flag = "-m"
        elif (
            has_split_aux
            or layout == "standalone_dit"
            or any(k in low_name for k in ("flux", "z-image", "z_image", "sd3", "chroma", "qwen", "lumina", "pixart", "auraflow"))
        ):
            model_flag = "--diffusion-model"
        else:
            model_flag = "-m"

        is_distilled_name = any(
            k in low_name
            for k in ("sd_turbo", "sd-turbo", "sdxl-turbo", "sdxl_turbo", "z-image-turbo", "z_image_turbo", "-turbo", "_turbo", "schnell", "lcm", "lightning", "hyper")
        )
        if cfg_scale is None or float(cfg_scale) <= 0:
            if meta.get("has_guidance_embed") or arch in ("flux", "flux2", "chroma") or is_distilled_name:
                eff_cfg = 1.0
            elif (
                arch in ("sd3", "qwen_image", "z_image", "lumina2", "auraflow")
                or meta.get("tensor_family") in ("z_image", "qwen_image")
                or any(k in low_name for k in ("z-image", "z_image"))
            ):
                eff_cfg = 4.0
            else:
                eff_cfg = 7.0
        else:
            eff_cfg = float(cfg_scale)
        eff_steps = min(int(steps), 4) if ("sd_turbo" in low_name or "sd-turbo" in low_name) and int(steps) == 8 else int(steps)

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        auto_offload_flags, can_discrete_offload = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=int(width), height=int(height), video_frames=1
        )
        ref_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_sdimg_ref_"))
        try:
            letterbox_tracker: dict[str, tuple[int, int, int, int]] = {}
            norm_imgs: list[Path] = []

            def _prepare_all_ref_imgs(cur_w: int, cur_h: int) -> None:
                norm_imgs.clear()
                letterbox_tracker.clear()
                if not raw_imgs:
                    return
                per_img_max_side = (
                    min(1024, int(ref_policy.get("max_image_side") or 1536))
                    if len(raw_imgs) >= 3
                    else int(ref_policy.get("max_image_side") or 1536)
                )
                need_letterbox = bool(
                    exact_restore_wh is not None
                    and abs(
                        (exact_restore_wh[0] / float(max(1, exact_restore_wh[1])))
                        - (cur_w / float(max(1, cur_h)))
                    )
                    / max(exact_restore_wh[0] / float(max(1, exact_restore_wh[1])), cur_w / float(max(1, cur_h)), 1e-6)
                    > 0.06
                )
                for r_idx, rp in enumerate(raw_imgs):
                    norm_imgs.append(
                        prepare_reference_image_for_sd(
                            rp,
                            ref_tmp_dir,
                            role=img_role,
                            target_w=cur_w,
                            target_h=cur_h,
                            max_side=per_img_max_side,
                            idx=r_idx,
                            preserve_full_frame=(exact_restore_wh is not None and (img_role == "init_img" or need_letterbox and r_idx == 0)),
                            crop_box_out=letterbox_tracker if r_idx == 0 else None,
                        )
                    )

            _prepare_all_ref_imgs(int(width), int(height))

            def _build_cmd(flag: str, *, force_offload: bool = False) -> list[str]:
                c = [
                    str(sd_bin),
                    "-M", "img_gen",
                    flag, str(model_path),
                    "-p", prompt,
                    "-W", str(int(width)),
                    "-H", str(int(height)),
                    "--steps", str(eff_steps),
                    "--cfg-scale", f"{eff_cfg:.2f}",
                    "-s", str(actual_seed),
                    "-o", str(out_path),
                ]
                if not comp["sd_use_gpu"]:
                    c.extend(["--backend", "cpu"])
                elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
                    bk = str(comp["sd_backend"])
                    dev_tag = f"cuda{comp['gpu_device_id']}" if bk == "cuda" else f"vulkan{comp['gpu_device_id']}"
                    c.extend(["--backend", dev_tag])
                if int(comp["effective_threads"]) > 0:
                    c.extend(["-t", str(int(comp["effective_threads"]))])
                off_flags = (
                    ["--offload-to-cpu", "--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"]
                    if force_offload
                    else auto_offload_flags
                )
                if off_flags:
                    c.extend(off_flags)
                if sampling_method.strip():
                    c.extend(["--sampling-method", sampling_method.strip()])
                elif "lcm" in low_name:
                    c.extend(["--sampling-method", "lcm"])
                elif "sd_turbo" in low_name or "sd-turbo" in low_name:
                    c.extend(["--sampling-method", "euler_a"])
                if flag == "--diffusion-model":
                    if vae_path and Path(vae_path).is_file():
                        c.extend(["--vae", vae_path])
                    if te_path and Path(te_path).is_file():
                        c.extend([f"--{te_kind or 'llm'}", te_path])
                    if llm_vis_path and Path(llm_vis_path).is_file():
                        c.extend(["--llm_vision", llm_vis_path])
                    if clip_l_path and Path(clip_l_path).is_file():
                        c.extend(["--clip_l", clip_l_path])
                    if clip_g_path and Path(clip_g_path).is_file():
                        c.extend(["--clip_g", clip_g_path])
                    if clip_vis_path and Path(clip_vis_path).is_file():
                        c.extend(["--clip_vision", clip_vis_path])
                if negative_prompt.strip():
                    c.extend(["-n", negative_prompt.strip()])
                if norm_imgs:
                    if img_role == "ref_images":
                        for np_img in norm_imgs:
                            c.extend(["-r", str(np_img)])
                    else:
                        c.extend(["-i", str(norm_imgs[0]), "--strength", f"{strength:.2f}"])
                return c

            t0 = time.perf_counter()
            step_re = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")
            if has_split_aux or layout == "standalone_dit":
                flag_candidates = ["--diffusion-model"]
            elif layout == "bundled":
                flag_candidates = ["-m"]
            else:
                flag_candidates = list(dict.fromkeys([model_flag, "-m", "--diffusion-model"]))

            attempts: list[tuple[str, bool]] = [(f, False) for f in flag_candidates]
            idx_a = 0
            oom_retried = bool(auto_offload_flags) or (not can_discrete_offload)
            res_fallback_retried = False
            while idx_a < len(attempts):
                m_flag, force_off = attempts[idx_a]
                idx_a += 1
                cmd = _build_cmd(m_flag, force_offload=force_off)
                popen_kwargs: dict[str, Any] = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "env": _build_lib_env(sd_bin),
                    "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
                }
                if sys.platform != "win32":
                    popen_kwargs["start_new_session"] = True

                proc = subprocess.Popen(cmd, **popen_kwargs)
                with self._lock:
                    self._sd_proc = proc

                tail_logs: deque[str] = deque(maxlen=60)
                try:
                    if proc.stdout is not None:
                        buf = ""

                        def _consume_sd_line(line_s: str) -> None:
                            s = line_s.strip()
                            if not s:
                                return
                            tail_logs.append(s)
                            ms = step_re.search(s)
                            if ms and on_progress:
                                cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                                if tot_s <= max(steps * 2, 100):
                                    on_progress(min(0.96, cur_s / tot_s), f"正在采样生成 {cur_s}/{tot_s} 步…")

                        while True:
                            if cancel_event and cancel_event.is_set():
                                _terminate_proc_tree(proc)
                                raise InterruptedError("已取消生图任务")
                            ch = proc.stdout.read(128)
                            if not ch:
                                if buf.strip():
                                    _consume_sd_line(buf)
                                break
                            buf += ch.decode("utf-8", errors="replace")
                            if "\n" in buf or "\r" in buf:
                                parts = re.split(r"[\r\n]+", buf)
                                buf = parts[-1]
                                for seg in parts[:-1]:
                                    _consume_sd_line(seg)
                    proc.wait(timeout=5.0)
                finally:
                    with self._lock:
                        if self._sd_proc is proc:
                            self._sd_proc = None
                    _terminate_proc_tree(proc)

                if out_path.is_file() and out_path.stat().st_size > 0:
                    final_w, final_h = int(width), int(height)
                    if exact_restore_wh is not None:
                        orig_w, orig_h = exact_restore_wh
                        act_box = letterbox_tracker.get("box")
                        need_unpad = act_box is not None and act_box != (0, 0, final_w, final_h)
                        if need_unpad or (orig_w, orig_h) != (final_w, final_h):
                            try:
                                with Image.open(out_path) as gen_im:
                                    work_im = gen_im.crop(act_box) if (need_unpad and gen_im.size == (final_w, final_h)) else gen_im
                                    restored = work_im.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
                                    restored.save(out_path, format="PNG")
                                final_w, final_h = orig_w, orig_h
                            except Exception:
                                pass
                        else:
                            final_w, final_h = orig_w, orig_h
                    elapsed_s = round(time.perf_counter() - t0, 2)
                    return {
                        "image_path": str(out_path),
                        "width": final_w,
                        "height": final_h,
                        "steps": steps,
                        "seed": actual_seed,
                        "elapsed_s": elapsed_s,
                    }
                if comp["sd_use_gpu"] and (not oom_retried) and self._is_vram_oom_log(list(tail_logs)):
                    oom_retried = True
                    if on_progress:
                        on_progress(0.05, "检测到显存紧张，已自动切换显存+内存分层卸载重试…")
                    attempts.insert(idx_a, (m_flag, True))
                    continue
                if (not res_fallback_retried) and self._is_resolution_error_log(list(tail_logs)):
                    res_fallback_retried = True
                    fb_base = 512 if img_grid == 64 and "turbo" in low_name else (1024 if max(width, height) > 768 else 768)
                    if width > height * 1.2:
                        fb_w, fb_h = (768, 512) if fb_base == 512 else (1024, 576)
                    elif height > width * 1.2:
                        fb_w, fb_h = (512, 768) if fb_base == 512 else (576, 1024)
                    else:
                        fb_w, fb_h = fb_base, fb_base
                    if (fb_w, fb_h) == (width, height):
                        fb_w, fb_h = (fb_base, fb_base) if (width, height) != (fb_base, fb_base) else (512, 512)
                    if (fb_w, fb_h) != (width, height):
                        width, height = fb_w, fb_h
                        _prepare_all_ref_imgs(width, height)
                        if on_progress:
                            on_progress(0.06, f"当前模型不支持该非常规尺寸，已自动回退至兼容网格 {width}×{height} 重绘…")
                        attempts.insert(idx_a, (m_flag, force_off))
                        continue
                if idx_a < len(attempts):
                    continue
                err_summary = _extract_sd_root_error(list(tail_logs))
                raise RuntimeError(f"生图执行失败:\n{err_summary or '未生成输出图片'}")

            raise RuntimeError("生图执行失败")
        finally:
            shutil.rmtree(ref_tmp_dir, ignore_errors=True)

    @staticmethod
    def _is_resolution_error_log(lines: Sequence[str]) -> bool:
        joined = "\n".join(lines).lower()
        return any(
            k in joined
            for k in (
                "ggml_concat",
                "can't be concatenated",
                "cannot be concatenated",
                "shape mismatch",
                "dimension mismatch",
                "size mismatch",
                "invalid resolution",
                "unsupported resolution",
                "divisible by",
            )
        )

    @staticmethod
    def _is_vram_oom_log(lines: Sequence[str]) -> bool:
        joined = "\n".join(lines).lower()
        return any(
            k in joined
            for k in (
                "out of memory",
                "outofdevicememory",
                "vkerroroutofdevicememory",
                "failed to allocate",
                "cuda error",
                "not enough memory",
                "ggml_gallocr_reserve_n: failed",
            )
        )

    def _resolve_sd_vram_offload_plan(
        self,
        model_record: dict[str, Any],
        comp: dict[str, Any],
        *,
        width: int,
        height: int,
        video_frames: int = 1,
    ) -> tuple[list[str], bool]:
        """返回 (预置显存卸载参数, 是否为可通过 --offload-to-cpu 节省显存的独立显卡架构)。"""
        if not comp.get("sd_use_gpu"):
            return [], False
        from services.gguf_model_service import detect_hardware_budget

        hw = detect_hardware_budget(gpu_device_id=int(comp.get("gpu_device_id", 0) or 0))
        if hw.get("is_unified_memory"):
            # Apple Silicon 统一内存下 RAM 与 VRAM 共享同一物理池，--offload-to-cpu 不能扩充总容量
            return [], False
        avail_vram = float(hw.get("free_vram_gb") or 0.0) or (float(hw.get("vram_gb") or 0.0) * 0.88)
        if avail_vram < 1.0:
            return [], True

        weight_bytes = 0
        seen_files: set[Path] = set()
        for key in (
            "model_path",
            "vae_path",
            "audio_vae_path",
            "te_path",
            "llm_vision_path",
            "embeddings_connectors_path",
            "clip_l_path",
            "clip_g_path",
            "clip_vision_path",
        ):
            p_str = str(model_record.get(key) or "").strip()
            if not p_str:
                continue
            p = Path(p_str)
            if p.is_file():
                rp = p.resolve()
                if rp not in seen_files:
                    seen_files.add(rp)
                    weight_bytes += p.stat().st_size
        if weight_bytes <= 0:
            weight_bytes = int(model_record.get("size_bytes") or 0)

        weight_gb = weight_bytes / (1024 ** 3)
        if int(video_frames) > 1:
            act_gb = 1.0 + (int(width) * int(height) * int(video_frames)) / float(max(1, 832 * 480 * 33)) * 1.35
        else:
            act_gb = 0.65 + (int(width) * int(height)) / float(1024 * 1024) * 0.55
        est_need_gb = weight_gb * 1.08 + act_gb
        if est_need_gb <= avail_vram * 0.90:
            return [], True
        return ["--offload-to-cpu", "--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"], True

    def _resolve_sd_vram_offload_flags(
        self,
        model_record: dict[str, Any],
        comp: dict[str, Any],
        *,
        width: int,
        height: int,
        video_frames: int = 1,
    ) -> list[str]:
        flags, _ = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=width, height=height, video_frames=video_frames
        )
        return flags

    def generate_video(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        negative_prompt: str = "",
        width: int = 832,
        height: int = 480,
        duration_seconds: float = 0.0,
        video_frames: int = 17,
        fps: int = 0,
        steps: int = 15,
        cfg_scale: float = 0.0,
        seed: int = -1,
        sampling_method: str = "",
        init_image: Optional[Path] = None,
        end_image: Optional[Path] = None,
        ref_images: Optional[Sequence[Path | str]] = None,
        ref_videos: Optional[Sequence[Path | str]] = None,
        ref_audios: Optional[Sequence[Path | str]] = None,
        driving_audio: Optional[Path] = None,
        control_video: Optional[Path] = None,
        strict_source_size: bool = False,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import GgufModelService, resolve_model_reference_policy

        sd_bin = self._resolve_engine_binary("sd_cpp")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"视频模型文件不存在: {model_path}")

        meta = _enrich_record_gguf_meta(model_record)
        low_vid_name = f"{model_record.get('id', '')} {model_record.get('repo_id', '')} {model_path.name}".lower()
        is_h3_av = (
            str(meta.get("architecture") or "").lower() == "ltx2"
            or meta.get("tensor_family") == "minimax_h3_av"
            or any(k in low_vid_name for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
        )
        spatial_grid = 32 if is_h3_av else 16
        auto_vid_dims = int(width or 0) <= 0 or int(height or 0) <= 0
        if not auto_vid_dims:
            width = max(128, min(1920, int(round(int(width) / float(spatial_grid))) * spatial_grid))
            height = max(128, min(1920, int(round(int(height) / float(spatial_grid))) * spatial_grid))
        steps = max(1, min(100, int(steps)))
        ref_policy = resolve_model_reference_policy(model_record)
        v_mode = str(ref_policy.get("mode") or "first_frame")
        max_v_imgs = int(ref_policy.get("max_images") or 0)
        max_v_vids = int(ref_policy.get("max_videos") or 0)
        max_v_auds = int(ref_policy.get("max_audios") or 0)
        title_for_err = str(model_record.get("title") or model_path.stem)

        has_init = bool(init_image and Path(init_image).is_file())
        has_end = bool(end_image and Path(end_image).is_file())
        in_ref_imgs = [Path(p) for p in (ref_images or []) if p and Path(p).is_file()]
        if v_mode == "ref2va" and has_init and Path(init_image) not in in_ref_imgs:
            in_ref_imgs.insert(0, Path(init_image))
            has_init = False
        in_ref_vids = [Path(p) for p in (ref_videos or []) if p and (Path(p).is_file() or Path(p).is_dir())]
        if control_video and (Path(control_video).is_file() or Path(control_video).is_dir()):
            if v_mode == "ref2va" and Path(control_video) not in in_ref_vids:
                in_ref_vids.append(Path(control_video))
                control_video = None
        has_ctrl_vid = bool(control_video and (Path(control_video).is_file() or Path(control_video).is_dir()))
        if v_mode == "control_video" and not has_ctrl_vid and in_ref_vids:
            control_video = in_ref_vids[0]
            has_ctrl_vid = True
            in_ref_vids = []

        in_ref_auds = [Path(p) for p in (ref_audios or []) if p and Path(p).is_file()]
        has_drv_aud = bool(driving_audio and Path(driving_audio).is_file())
        if v_mode == "speech_to_video" and not has_drv_aud and in_ref_auds:
            driving_audio = in_ref_auds[0]
            has_drv_aud = True
            in_ref_auds = []
        elif v_mode == "ref2va" and has_drv_aud and Path(driving_audio) not in in_ref_auds:
            in_ref_auds.insert(0, Path(driving_audio))
            has_drv_aud = False

        if max_v_imgs <= 0 and (has_init or has_end or in_ref_imgs):
            raise ValueError(f"当前模型（{title_for_err}）为纯文生视频架构（T2V），不支持传入参考图片。")
        if has_end and not ref_policy.get("supports_end_image"):
            raise ValueError(f"当前模型（{title_for_err}）不支持尾帧图（--end-img），仅首尾帧变体（FLF2V / FL2VA）支持。")
        if v_mode != "ref2va" and len(in_ref_imgs) > (1 if not has_init else 0):
            raise ValueError(f"当前模型（{title_for_err}）最多支持 {max_v_imgs} 张参考图片。")
        if v_mode == "ref2va" and len(in_ref_imgs) > max_v_imgs:
            raise ValueError(f"当前模型最多支持 {max_v_imgs} 张参考图片（当前传入 {len(in_ref_imgs)} 张）。")
        if (in_ref_vids or has_ctrl_vid) and max_v_vids <= 0:
            raise ValueError(f"当前模型（{title_for_err}）不支持视频参考输入（仅 Ref2VA 或动作控制变体支持）。")
        if len(in_ref_vids) > max_v_vids:
            raise ValueError(f"当前模型最多支持 {max_v_vids} 段参考视频（当前传入 {len(in_ref_vids)} 段）。")
        if (in_ref_auds or has_drv_aud) and max_v_auds <= 0:
            raise ValueError(f"当前模型（{title_for_err}）不支持音频参考输入（仅 Ref2VA 或 S2V 音频驱动变体支持）。")
        if len(in_ref_auds) > max_v_auds:
            raise ValueError(f"当前模型最多支持 {max_v_auds} 段参考音频（当前传入 {len(in_ref_auds)} 段）。")

        has_any_visual_ref = bool(has_init or has_end or in_ref_imgs or in_ref_vids)
        try:
            model_record = GgufModelService.instance(self.config_service).ensure_diffusion_companions(
                model_record,
                need_vision=has_any_visual_ref,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        except InterruptedError:
            raise
        except Exception as comp_exc:
            raise RuntimeError(str(comp_exc)) from comp_exc

        if auto_vid_dims:
            width, height, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=model_record,
                prompt=prompt,
                init_image=Path(init_image) if has_init else None,
                ref_images=in_ref_imgs,
                end_image=Path(end_image) if has_end else None,
                ref_videos=in_ref_vids,
                control_video=Path(control_video) if has_ctrl_vid else None,
                strict_source_size=bool(strict_source_size),
            )

        ff_bin, fp_bin = self._resolve_ffmpeg_tools()
        eff_dur_sec = float(duration_seconds or 0.0)
        eff_vid_frames_in = int(video_frames or 0)
        if eff_dur_sec <= 0.0 and eff_vid_frames_in <= 0:
            # 自适应跟随参考视频 / 控制视频 / 驱动音频时长（限制在安全区间 0.5~6.0 秒，无参考默认 1.0 秒）
            probed_dur = 0.0
            if has_ctrl_vid and control_video is not None:
                probed_dur = probe_video_duration_seconds(control_video)
            elif in_ref_vids:
                probed_dur = probe_video_duration_seconds(in_ref_vids[0])
            elif has_drv_aud and driving_audio is not None:
                probed_dur = probe_audio_duration_seconds(Path(driving_audio), ffprobe_bin=fp_bin)
            elif in_ref_auds:
                probed_dur = probe_audio_duration_seconds(in_ref_auds[0], ffprobe_bin=fp_bin)
            eff_dur_sec = max(0.5, min(6.0, probed_dur)) if probed_dur > 0.2 else 1.0

        arch = str(meta.get("architecture") or "").lower()
        layout = str(meta.get("diffusion_layout") or "")
        eff_cfg = float(cfg_scale) if float(cfg_scale or 0.0) > 0 else (1.0 if is_h3_av else 5.0)
        eff_steps = (
            (4 if ("ref2va" in low_vid_name and "turbo" in low_vid_name and int(steps) == 15) else (8 if ("turbo" in low_vid_name and int(steps) == 15) else int(steps)))
            if is_h3_av
            else int(steps)
        )
        eff_frames, eff_fps, actual_duration_s = resolve_video_timing(
            model_record,
            duration_seconds=eff_dur_sec,
            video_frames=eff_vid_frames_in,
            fps=fps,
        )

        self.unload_model()

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        actual_seed = seed if seed >= 0 else random.randint(1, 2_147_483_647)

        ffmpeg_bin_dir = str(ff_bin.parent) if ff_bin is not None else ""
        has_ffmpeg = ff_bin is not None
        out_ext = ".mp4" if has_ffmpeg else ".webp"
        out_path = out_dir / f"vid_{int(time.time())}_{actual_seed}{out_ext}"

        vae_path = str(model_record.get("vae_path") or "").strip()
        audio_vae_path = str(model_record.get("audio_vae_path") or "").strip()
        te_path = str(model_record.get("te_path") or "").strip()
        te_kind = str(model_record.get("te_kind") or ("llm" if is_h3_av else "t5xxl")).strip()
        llm_vis_path = str(model_record.get("llm_vision_path") or "").strip()
        connectors_path = str(model_record.get("embeddings_connectors_path") or "").strip()
        clip_l_path = str(model_record.get("clip_l_path") or "").strip()
        clip_g_path = str(model_record.get("clip_g_path") or "").strip()
        clip_vis_path = str(model_record.get("clip_vision_path") or "").strip()
        has_split = any(
            p and Path(p).is_file()
            for p in (vae_path, audio_vae_path, te_path, llm_vis_path, connectors_path, clip_l_path, clip_g_path)
        )
        use_diff_flag = (layout != "bundled") and (has_split or layout == "standalone_dit")

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        vid_offload_flags, can_vid_discrete_offload = self._resolve_sd_vram_offload_plan(
            model_record, comp, width=int(width), height=int(height), video_frames=int(eff_frames)
        )
        ref_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_sdvid_ref_"))
        try:
            cmd = [
                str(sd_bin),
                "-M", "vid_gen",
                "--diffusion-model" if use_diff_flag else "-m", str(model_path),
                "-p", prompt,
                "-W", str(int(width)),
                "-H", str(int(height)),
                "--video-frames", str(int(eff_frames)),
                "--fps", str(int(eff_fps)),
                "--steps", str(int(eff_steps)),
                "--cfg-scale", f"{eff_cfg:.2f}",
                "--sampling-method", (sampling_method.strip() or "euler"),
                "-s", str(actual_seed),
                "-o", str(out_path),
            ]
            if not comp["sd_use_gpu"]:
                cmd.extend(["--backend", "cpu"])
            elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
                bk = str(comp["sd_backend"])
                dev_tag = f"cuda{comp['gpu_device_id']}" if bk == "cuda" else f"vulkan{comp['gpu_device_id']}"
                cmd.extend(["--backend", dev_tag])
            if int(comp["effective_threads"]) > 0:
                cmd.extend(["-t", str(int(comp["effective_threads"]))])
            if "--offload-to-cpu" in vid_offload_flags:
                cmd.append("--offload-to-cpu")
            if int(width) * int(height) > 512 * 512 or "--vae-tiling" in vid_offload_flags:
                cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"])
            if is_h3_av:
                cmd.append("--diffusion-fa")
            elif arch == "wan" or "wan" in model_path.name.lower():
                cmd.extend(["--flow-shift", "3.0"])
            if vae_path and Path(vae_path).is_file():
                cmd.extend(["--vae", vae_path])
            if audio_vae_path and Path(audio_vae_path).is_file():
                cmd.extend(["--audio-vae", audio_vae_path])
            if te_path and Path(te_path).is_file():
                cmd.extend([f"--{te_kind or 't5xxl'}", te_path])
            if llm_vis_path and Path(llm_vis_path).is_file():
                cmd.extend(["--llm_vision", llm_vis_path])
            if (
                connectors_path
                and Path(connectors_path).is_file()
                and "32b" not in Path(te_path).name.lower()
            ):
                cmd.extend(["--embeddings-connectors", connectors_path])
            if clip_l_path and Path(clip_l_path).is_file():
                cmd.extend(["--clip_l", clip_l_path])
            if clip_g_path and Path(clip_g_path).is_file():
                cmd.extend(["--clip_g", clip_g_path])
            if clip_vis_path and Path(clip_vis_path).is_file():
                cmd.extend(["--clip_vision", clip_vis_path])
            if negative_prompt.strip():
                cmd.extend(["-n", negative_prompt.strip()])

            if v_mode == "ref2va":
                for idx_i, rp in enumerate(in_ref_imgs):
                    norm_i = prepare_reference_image_for_sd(
                        rp, ref_tmp_dir, role="ref_images",
                        max_side=int(ref_policy.get("max_image_side") or 1280), idx=idx_i,
                    )
                    cmd.extend(["-r", str(norm_i)])
                max_v_dur = float(ref_policy.get("max_video_duration_s") or 10.0)
                for idx_v, vp in enumerate(in_ref_vids):
                    norm_v = prepare_reference_video_for_sd(
                        vp, ref_tmp_dir, role="ref_videos",
                        target_fps=int(ref_policy.get("target_video_fps") or 24),
                        max_duration_s=max_v_dur,
                        ffmpeg_bin=ff_bin, idx=idx_v,
                    )
                    cmd.extend(["--ref-video", str(norm_v)])
                    vid_aud = extract_reference_video_audio_wav(
                        vp, ref_tmp_dir, max_duration_s=max_v_dur, ffmpeg_bin=ff_bin, idx=idx_v,
                    )
                    if vid_aud is not None:
                        cmd.extend(["--ref-video-audio", str(vid_aud)])
                for idx_a, ap in enumerate(in_ref_auds):
                    norm_a, _, _ = prepare_reference_audio(
                        ap, ref_tmp_dir, role="ref_audios",
                        min_duration_s=float(ref_policy.get("min_audio_duration_s") or 0.5),
                        max_duration_s=float(ref_policy.get("max_audio_duration_s") or 30.0),
                        target_sr=24000, ffmpeg_bin=ff_bin, ffprobe_bin=fp_bin, idx=idx_a,
                    )
                    cmd.extend(["--ref-audio", str(norm_a)])
            else:
                eff_first = Path(init_image) if has_init else (in_ref_imgs[0] if in_ref_imgs else None)
                if eff_first is not None:
                    norm_first = prepare_reference_image_for_sd(
                        eff_first, ref_tmp_dir, role="first_frame",
                        target_w=width, target_h=height, idx=0,
                    )
                    cmd.extend(["-i", str(norm_first)])
                if has_end and end_image is not None:
                    norm_end = prepare_reference_image_for_sd(
                        Path(end_image), ref_tmp_dir, role="end_frame",
                        target_w=width, target_h=height, idx=1,
                    )
                    cmd.extend(["--end-img", str(norm_end)])
                if has_ctrl_vid and control_video is not None:
                    norm_cv = prepare_reference_video_for_sd(
                        Path(control_video), ref_tmp_dir, role="control_video",
                        target_w=width, target_h=height, target_fps=eff_fps,
                        max_duration_s=float(ref_policy.get("max_video_duration_s") or 12.0),
                        ffmpeg_bin=ff_bin, idx=0,
                    )
                    cmd.extend(["--control-video", str(norm_cv)])
                if has_drv_aud and driving_audio is not None:
                    norm_da, _, _ = prepare_reference_audio(
                        Path(driving_audio), ref_tmp_dir, role="driving_audio",
                        min_duration_s=float(ref_policy.get("min_audio_duration_s") or 0.5),
                        max_duration_s=float(ref_policy.get("max_audio_duration_s") or 30.0),
                        target_sr=16000, ffmpeg_bin=ff_bin, ffprobe_bin=fp_bin, idx=0,
                    )
                    cmd.extend(["--audio", str(norm_da)])

            env = _build_lib_env(sd_bin)
            if ffmpeg_bin_dir:
                sep = ";" if sys.platform == "win32" else ":"
                env["PATH"] = f"{ffmpeg_bin_dir}{sep}{env.get('PATH', '')}"

            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "env": env,
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            t0 = time.perf_counter()
            step_re = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")
            vid_cmds_to_run = [cmd]
            vid_oom_retried = ("--offload-to-cpu" in cmd) or (not can_vid_discrete_offload)
            tail_logs: deque[str] = deque(maxlen=60)
            while vid_cmds_to_run:
                run_cmd_v = vid_cmds_to_run.pop(0)
                tail_logs.clear()
                sampling_done = False
                proc = subprocess.Popen(run_cmd_v, **popen_kwargs)
                with self._lock:
                    self._sd_proc = proc

                try:
                    if proc.stdout is not None:
                        buf = ""

                        def _consume_vid_line(line_s: str) -> None:
                            nonlocal sampling_done
                            s = line_s.strip()
                            if not s:
                                return
                            tail_logs.append(s)
                            ms = step_re.search(s)
                            if ms and on_progress:
                                cur_s, tot_s = int(ms.group(1)), max(1, int(ms.group(2)))
                                if not sampling_done and tot_s == int(steps):
                                    on_progress(min(0.76, 0.05 + 0.71 * (cur_s / tot_s)), f"正在合成视频潜空间（第 {cur_s}/{tot_s} 步）…")
                                    if cur_s >= tot_s:
                                        sampling_done = True
                                elif sampling_done and tot_s <= 64:
                                    on_progress(min(0.97, 0.78 + 0.19 * (cur_s / tot_s)), f"正在解码视频画面（分块 {cur_s}/{tot_s}）…")

                        while True:
                            if cancel_event and cancel_event.is_set():
                                _terminate_proc_tree(proc)
                                raise InterruptedError("已取消视频生成")
                            ch = proc.stdout.read(128)
                            if not ch:
                                if buf.strip():
                                    _consume_vid_line(buf)
                                break
                            buf += ch.decode("utf-8", errors="replace")
                            if "\n" in buf or "\r" in buf:
                                parts = re.split(r"[\r\n]+", buf)
                                buf = parts[-1]
                                for seg in parts[:-1]:
                                    _consume_vid_line(seg)
                    proc.wait(timeout=10.0)
                finally:
                    with self._lock:
                        if self._sd_proc is proc:
                            self._sd_proc = None
                    _terminate_proc_tree(proc)

                if out_path.is_file() and out_path.stat().st_size > 0:
                    return {
                        "video_path": str(out_path),
                        "width": width,
                        "height": height,
                        "frames": eff_frames,
                        "fps": eff_fps,
                        "seed": actual_seed,
                        "duration_s": actual_duration_s,
                        "elapsed_s": round(time.perf_counter() - t0, 1),
                    }
                if comp["sd_use_gpu"] and (not vid_oom_retried) and self._is_vram_oom_log(list(tail_logs)):
                    vid_oom_retried = True
                    if on_progress:
                        on_progress(0.04, "检测到显存紧张，已自动启用显存+内存分层卸载重试…")
                    retry_v_cmd = list(run_cmd_v) + ["--offload-to-cpu"]
                    if "--vae-tiling" not in retry_v_cmd:
                        retry_v_cmd.extend(["--vae-tiling", "--vae-tile-size", "512x512", "--vae-tile-overlap", "0.25"])
                    vid_cmds_to_run.append(retry_v_cmd)
                    continue
            err_summary = _extract_sd_root_error(list(tail_logs))
            raise RuntimeError(f"视频生成失败:\n{err_summary or '未生成输出视频文件'}")
        finally:
            shutil.rmtree(ref_tmp_dir, ignore_errors=True)

    # ── 本地 GGUF 语音合成、零样本声音克隆与 AI 音乐生成 (llama-tts + FFmpeg 后处理) ──

    def _resolve_ffmpeg_tools(self) -> tuple[Optional[Path], Optional[Path]]:
        """定位已安装的 FFmpeg / FFprobe 可执行文件（优先使用扩展管理目录，回退系统 PATH）。"""
        exe_sfx = ".exe" if sys.platform == "win32" else ""
        try:
            info = get_extension_store(self.config_service).inspect("ffmpeg")
            if info.executable_path:
                ff = Path(info.executable_path)
                if ff.is_file():
                    probe = ff.parent / f"ffprobe{exe_sfx}"
                    return ff, (probe if probe.is_file() else None)
        except Exception:
            pass
        sys_ff = shutil.which("ffmpeg")
        sys_probe = shutil.which("ffprobe")
        return (Path(sys_ff) if sys_ff else None), (Path(sys_probe) if sys_probe else None)

    @staticmethod
    def _build_atempo_filter(speed: float) -> str:
        """构建保调变速的 FFmpeg atempo 滤镜链（每级严格落在 [0.5, 2.0] 安全区间）。"""
        rem = max(0.25, min(4.0, float(speed)))
        stages: list[str] = []
        while rem > 2.0 + 1e-4:
            stages.append("atempo=2.0")
            rem /= 2.0
        while rem < 0.5 - 1e-4:
            stages.append("atempo=0.5")
            rem /= 0.5
        stages.append(f"atempo={rem:.4f}")
        return ",".join(stages)

    @staticmethod
    def _resample_wav_stdlib(
        src_wav: Path,
        dst_wav: Path,
        *,
        target_sr: int = 0,
        target_channels: int = 0,
    ) -> tuple[int, int, float]:
        """无 FFmpeg 时的纯标准库 16-bit PCM WAV 重采样与声道转换兜底。"""
        import array

        with wave.open(str(src_wav), "rb") as wf:
            in_ch = wf.getnchannels() or 1
            sampwidth = wf.getsampwidth() or 2
            in_sr = wf.getframerate() or 24000
            n_frames = wf.getnframes()
            raw_bytes = wf.readframes(n_frames)

        out_sr = target_sr if target_sr > 0 else in_sr
        out_ch = target_channels if target_channels in (1, 2) else in_ch
        if sampwidth != 2 or (out_sr == in_sr and out_ch == in_ch):
            if src_wav != dst_wav:
                shutil.copy2(src_wav, dst_wav)
            dur = round(n_frames / float(in_sr), 2) if in_sr > 0 else 0.0
            return in_sr, in_ch, dur

        samples = array.array("h")
        samples.frombytes(raw_bytes)
        if sys.byteorder != "little":
            samples.byteswap()

        # 拆分为各声道独立序列
        total_frames = len(samples) // max(1, in_ch)
        ch_data: list[list[int]] = [
            [samples[i * in_ch + c] for i in range(total_frames)]
            for c in range(in_ch)
        ]
        if out_ch == 1 and in_ch >= 2:
            mono = [int((ch_data[0][i] + ch_data[1][i]) // 2) for i in range(total_frames)]
            ch_data = [mono]
        elif out_ch == 2 and in_ch == 1:
            ch_data = [ch_data[0], list(ch_data[0])]
        else:
            out_ch = len(ch_data)

        if out_sr != in_sr and total_frames > 1:
            out_frames = max(1, int(round(total_frames * (float(out_sr) / float(in_sr)))))
            ratio = float(total_frames - 1) / float(max(1, out_frames - 1))
            resampled: list[list[int]] = []
            for seq in ch_data:
                new_seq: list[int] = []
                last_idx = total_frames - 1
                for j in range(out_frames):
                    pos = j * ratio
                    idx = int(pos)
                    if idx >= last_idx:
                        new_seq.append(seq[last_idx])
                    else:
                        frac = pos - idx
                        val = int(round(seq[idx] * (1.0 - frac) + seq[idx + 1] * frac))
                        new_seq.append(max(-32768, min(32767, val)))
                resampled.append(new_seq)
            ch_data = resampled
            total_frames = out_frames

        interleaved = array.array("h", [0] * (total_frames * out_ch))
        for c in range(out_ch):
            seq = ch_data[c]
            for i in range(total_frames):
                interleaved[i * out_ch + c] = seq[i]
        if sys.byteorder != "little":
            interleaved.byteswap()

        with wave.open(str(dst_wav), "wb") as out_wf:
            out_wf.setnchannels(out_ch)
            out_wf.setsampwidth(2)
            out_wf.setframerate(out_sr)
            out_wf.writeframes(interleaved.tobytes())

        dur = round(total_frames / float(out_sr), 2) if out_sr > 0 else 0.0
        return out_sr, out_ch, dur

    @staticmethod
    def _probe_audio_metadata(
        audio_path: Path,
        ffprobe_bin: Optional[Path],
        *,
        fallback_sr: int = 24000,
        fallback_ch: int = 1,
        fallback_dur: float = 0.0,
    ) -> tuple[int, int, float]:
        """探测最终音频产物的真实采样率、声道数与秒数。"""
        if audio_path.suffix.lower() == ".wav":
            try:
                with wave.open(str(audio_path), "rb") as wf:
                    sr = wf.getframerate() or fallback_sr
                    ch = wf.getnchannels() or fallback_ch
                    dur = round(wf.getnframes() / float(sr), 2) if sr > 0 else fallback_dur
                    return sr, ch, dur
            except Exception:
                pass
        if ffprobe_bin and ffprobe_bin.is_file():
            try:
                res = subprocess.run(
                    [
                        str(ffprobe_bin),
                        "-v", "quiet",
                        "-print_format", "json",
                        "-show_format",
                        "-show_streams",
                        str(audio_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0 and res.stdout:
                    info = json.loads(res.stdout)
                    sr = fallback_sr
                    ch = fallback_ch
                    dur = fallback_dur
                    for st in info.get("streams") or []:
                        if st.get("codec_type") == "audio":
                            if st.get("sample_rate"):
                                sr = int(st["sample_rate"])
                            if st.get("channels"):
                                ch = int(st["channels"])
                            if st.get("duration"):
                                dur = round(float(st["duration"]), 2)
                            break
                    fmt_info = info.get("format") or {}
                    if fmt_info.get("duration"):
                        dur = round(float(fmt_info["duration"]), 2)
                    return sr, ch, dur
            except Exception:
                pass
        return fallback_sr, fallback_ch, fallback_dur

    def generate_audio(
        self,
        model_record: dict[str, Any],
        prompt: str,
        *,
        voice: str = "",
        lang: str = "",
        speaker_file: Optional[Path] = None,
        speaker_text: str = "",
        music_tags: str = "",
        max_tokens: int = 0,
        duration_seconds: float = 0.0,
        target_sample_rate: int = 0,
        audio_format: str = "wav",
        channels: int = 0,
        speed: float = 1.0,
        temperature: Optional[float] = None,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        repeat_penalty: Optional[float] = None,
        seed: int = -1,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[float, str], None]] = None,
    ) -> dict[str, Any]:
        llama_bin = self._resolve_engine_binary("llama_cpp")
        tts_bin = llama_bin.parent / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
        if not tts_bin.is_file():
            raise EngineUpgradeRequiredError("llama_cpp", "当前 llama.cpp 版本尚未包含 llama-tts，请在扩展管理中点击更新")

        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"语音/音乐模型文件不存在: {model_path}")

        fmt = str(audio_format or "wav").strip().lower().lstrip(".")
        if fmt not in ("wav", "mp3", "flac", "m4a"):
            fmt = "wav"
        target_sr = max(8000, min(192000, int(target_sample_rate))) if int(target_sample_rate or 0) > 0 else 0
        target_ch = int(channels) if int(channels or 0) in (1, 2) else 0
        spd = max(0.5, min(2.0, float(speed or 1.0)))

        ffmpeg_bin, ffprobe_bin = self._resolve_ffmpeg_tools()
        if ffmpeg_bin is None and (fmt != "wav" or abs(spd - 1.0) >= 0.02):
            need_desc = f"导出 {fmt.upper()} 格式" if fmt != "wav" else f"{spd:g}x 保调变速"
            raise EngineNotInstalledError(
                "ffmpeg",
                f"{need_desc}需要本地 FFmpeg 组件支持，请在「扩展管理」中安装 FFmpeg，或改用 WAV 原速输出",
            )

        meta = _enrich_record_gguf_meta(model_record)
        native_ctx = int(meta.get("context_length") or 0)
        cap = str(model_record.get("capability") or "tts")
        low_id = f"{model_record.get('id', '')} {model_path.name}".lower()

        # 大尺寸音乐模型生成前释放常驻对话模型，避免争抢内存
        if cap == "music_gen":
            self.unload_model()

        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        prefix = "music" if cap == "music_gen" else ("clone" if speaker_file else "tts")
        stem = f"{prefix}_{int(time.time())}_{random.randint(1000, 9999)}"
        out_wav = out_dir / f"{stem}.wav"

        final_prompt = prompt.strip()
        if cap == "music_gen" and "[tags]" not in final_prompt.lower():
            tags_line = music_tags.strip() or "Genre: acoustic pop, warm melody, stereo studio quality, 96 BPM"
            final_prompt = f"[Tags]\n{tags_line}\n[Lyrics]\n{final_prompt}"

        comp = self.resolve_compute_policy(str(model_record.get("id") or ""))
        base_cmd = [str(tts_bin), "-m", str(model_path)]
        mmproj = str(model_record.get("mmproj_path") or "").strip()
        if mmproj and Path(mmproj).is_file():
            base_cmd.extend(["-mm", mmproj])

        ngl_tts_arg = str(comp.get("ngl_cli") or int(comp["effective_ngl"]))
        base_cmd.extend(["-ngl", ngl_tts_arg, "-p", final_prompt, "--output", str(out_wav)])
        if not comp["llama_use_gpu"]:
            base_cmd.extend(["--device", "none"])
        elif int(comp["gpu_device_id"]) > 0 and sys.platform != "darwin":
            base_cmd.extend(["-sm", "none", "-mg", str(int(comp["gpu_device_id"]))])
        if int(comp["effective_threads"]) > 0:
            base_cmd.extend(["-t", str(int(comp["effective_threads"]))])
        if temperature is not None and float(temperature) >= 0.0:
            base_cmd.extend(["--temp", f"{float(temperature):.3f}"])
        if top_p is not None and 0.0 < float(top_p) <= 1.0:
            base_cmd.extend(["--top-p", f"{float(top_p):.3f}"])
        if top_k is not None and int(top_k) > 0:
            base_cmd.extend(["--top-k", str(int(top_k))])
        if repeat_penalty is not None and float(repeat_penalty) > 0.0:
            base_cmd.extend(["--repeat-penalty", f"{float(repeat_penalty):.3f}"])
        if int(seed) >= 0:
            base_cmd.extend(["-s", str(int(seed))])

        opt_flags: list[str] = []
        speaker_tmp_dir: Optional[Path] = None
        if cap == "music_gen":
            # 神经音频 Codec 约 50 tokens/秒：优先显式 max_tokens，其次按用户指定秒数换算，默认 15 秒 (750 tokens)
            if int(max_tokens or 0) > 0:
                eff_music_tokens = int(max_tokens)
            elif float(duration_seconds or 0.0) > 0:
                eff_music_tokens = max(100, min(9000, int(round(float(duration_seconds) * 50.0))))
            else:
                eff_music_tokens = 750
            if "yue2" in low_id and not voice.strip():
                opt_flags.extend(["--tts-voice", "off"])
            elif voice.strip():
                opt_flags.extend(["--tts-voice", voice.strip()])
            if eff_music_tokens + 1536 > 4096:
                music_ctx = min(native_ctx, eff_music_tokens + 1536) if native_ctx > 0 else (eff_music_tokens + 1536)
                base_cmd.extend(["-c", str(max(4096, music_ctx))])
            base_cmd.extend(["-n", str(eff_music_tokens)])
        else:
            from services.gguf_model_service import resolve_model_reference_policy

            aud_policy = resolve_model_reference_policy(model_record)
            tts_ctx = min(native_ctx, 4096) if native_ctx > 0 else 2048
            base_cmd.extend(["-c", str(max(512, tts_ctx))])
            if max_tokens > 0:
                base_cmd.extend(["-n", str(max_tokens)])
            if speaker_file and Path(speaker_file).is_file():
                if int(aud_policy.get("max_audios") or 0) <= 0:
                    raise ValueError(
                        f"当前语音模型（{model_record.get('title') or model_path.stem}）为固定音色模型，不支持上传外部参考音频克隆。"
                    )
                speaker_tmp_dir = Path(tempfile.mkdtemp(prefix="mtools_tts_spk_"))
                try:
                    norm_spk, _, _ = prepare_reference_audio(
                        Path(speaker_file),
                        speaker_tmp_dir,
                        role="speaker_clone",
                        min_duration_s=float(aud_policy.get("min_audio_duration_s") or 0.8),
                        max_duration_s=float(aud_policy.get("max_audio_duration_s") or 25.0),
                        target_sr=24000,
                        ffmpeg_bin=ffmpeg_bin,
                        ffprobe_bin=ffprobe_bin,
                    )
                except Exception:
                    shutil.rmtree(speaker_tmp_dir, ignore_errors=True)
                    raise
                base_cmd.extend(["--tts-speaker-file", str(norm_spk)])
                if speaker_text.strip():
                    opt_flags.extend(["--tts-speaker-text", speaker_text.strip()])
            elif voice.strip():
                opt_flags.extend(["--tts-voice", voice.strip()])

            if lang.strip():
                supp_langs = meta.get("languages") or []
                if not supp_langs or lang.strip().lower() in supp_langs:
                    opt_flags.extend(["--tts-lang", lang.strip()])

        if on_progress:
            on_progress(
                0.25,
                "正在合成完整音乐轨道…" if cap == "music_gen"
                else ("正在提取参考音色并克隆合成语音…" if speaker_file else "正在合成自然语音…"),
            )

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "env": _build_lib_env(tts_bin),
            "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        }
        if sys.platform != "win32":
            popen_kwargs["start_new_session"] = True

        t0 = time.perf_counter()
        tail_logs: deque[str] = deque(maxlen=45)
        cmd_variants = [base_cmd + opt_flags]
        if opt_flags:
            cmd_variants.append(base_cmd)

        try:
            for attempt_cmd in cmd_variants:
                tail_logs.clear()
                proc = subprocess.Popen(attempt_cmd, **popen_kwargs)
                with self._lock:
                    self._tts_proc = proc
                try:
                    if proc.stdout is not None:
                        for raw_line in iter(proc.stdout.readline, b""):
                            if cancel_event and cancel_event.is_set():
                                _terminate_proc_tree(proc)
                                raise InterruptedError("已取消音频生成")
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if line:
                                tail_logs.append(line)
                    proc.wait(timeout=10.0)
                finally:
                    with self._lock:
                        if self._tts_proc is proc:
                            self._tts_proc = None
                    _terminate_proc_tree(proc)

                if out_wav.is_file() and out_wav.stat().st_size > 128:
                    break
        finally:
            if speaker_tmp_dir is not None:
                shutil.rmtree(speaker_tmp_dir, ignore_errors=True)

        if out_wav.is_file() and out_wav.stat().st_size > 128:
            native_sr, native_ch, native_dur = self._probe_audio_metadata(
                out_wav,
                ffprobe_bin,
                fallback_sr=24000,
                fallback_ch=2 if cap == "music_gen" else 1,
            )
            needs_post = (
                fmt != "wav"
                or abs(spd - 1.0) >= 0.02
                or (target_sr > 0 and target_sr != native_sr)
                or (target_ch in (1, 2) and target_ch != native_ch)
            )
            final_path = out_wav
            final_sr, final_ch, final_dur = native_sr, native_ch, native_dur

            if needs_post:
                if on_progress:
                    on_progress(0.85, f"正在转换音频规格（{fmt.upper()}）…")
                if ffmpeg_bin is not None:
                    dst_path = out_dir / f"{stem}_post.wav" if fmt == "wav" else (out_dir / f"{stem}.{fmt}")
                    ff_cmd = [
                        str(ffmpeg_bin),
                        "-y",
                        "-hide_banner",
                        "-loglevel", "error",
                        "-i", str(out_wav),
                    ]
                    if abs(spd - 1.0) >= 0.02:
                        ff_cmd.extend(["-af", self._build_atempo_filter(spd)])
                    if target_sr > 0:
                        ff_cmd.extend(["-ar", str(target_sr)])
                    if target_ch in (1, 2):
                        ff_cmd.extend(["-ac", str(target_ch)])
                    if fmt == "wav":
                        ff_cmd.extend(["-c:a", "pcm_s16le"])
                    elif fmt == "mp3":
                        ff_cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
                    elif fmt == "flac":
                        ff_cmd.extend(["-c:a", "flac"])
                    elif fmt == "m4a":
                        ff_cmd.extend(["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"])
                    ff_cmd.append(str(dst_path))

                    ff_res = subprocess.run(
                        ff_cmd,
                        capture_output=True,
                        text=True,
                        timeout=120.0,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if ff_res.returncode != 0 or not dst_path.is_file() or dst_path.stat().st_size <= 64:
                        dst_path.unlink(missing_ok=True)
                        err_txt = (ff_res.stderr or ff_res.stdout or "").strip()[-240:]
                        raise RuntimeError(f"音频后处理转码失败 ({fmt.upper()}): {err_txt or 'FFmpeg 返回非零状态'}")
                    if fmt == "wav":
                        dst_path.replace(out_wav)
                        final_path = out_wav
                    else:
                        out_wav.unlink(missing_ok=True)
                        final_path = dst_path
                    est_dur = round(native_dur / spd, 2) if native_dur > 0 else 0.0
                    final_sr, final_ch, final_dur = self._probe_audio_metadata(
                        final_path,
                        ffprobe_bin,
                        fallback_sr=target_sr or native_sr,
                        fallback_ch=target_ch or native_ch,
                        fallback_dur=est_dur,
                    )
                elif fmt == "wav":
                    tmp_wav = out_dir / f"{stem}_post.wav"
                    final_sr, final_ch, final_dur = self._resample_wav_stdlib(
                        out_wav,
                        tmp_wav,
                        target_sr=target_sr,
                        target_channels=target_ch,
                    )
                    tmp_wav.replace(out_wav)
                    final_path = out_wav

            return {
                "audio_path": str(final_path),
                "duration_s": final_dur,
                "sample_rate": final_sr,
                "channels": final_ch,
                "format": fmt,
                "speed": round(spd, 2),
                "cloned": bool(speaker_file and Path(speaker_file).is_file()),
                "elapsed_s": round(time.perf_counter() - t0, 2),
            }

        err_summary = "\n".join(list(tail_logs)[-10:])
        low_err = err_summary.lower()
        if any(k in low_err for k in ("unknown model architecture", "arch not supported")):
            raise EngineUpgradeRequiredError("llama_cpp", f"该音频模型需要更新版 llama.cpp 引擎：\n{err_summary[-200:]}")
        raise RuntimeError(f"音频生成未完成:\n{err_summary[-320:] or '未生成有效音频文件'}")

    @staticmethod
    def play_local_media(file_path: str) -> None:
        """调用系统原生播放器快速试听音频或预览生成的视频。"""
        p = Path(file_path)
        if not p.is_file():
            return
        if sys.platform == "darwin":
            if p.suffix.lower() in (".wav", ".mp3", ".flac", ".m4a", ".aac", ".caf", ".aiff"):
                subprocess.Popen(["afplay", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "win32":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ── 一键接管全软件 AI 翻译与视频字幕润色 ──

    def bind_as_default_mtools_ai(self, *, model_id: str = "") -> str:
        from services.local_ai_api_server import LocalAiApiServer

        api_srv = LocalAiApiServer.instance(self.config_service)
        if api_srv.is_running:
            base = api_srv.base_url
            api_key = str(api_srv.get_config().get("api_key") or "").strip() or "local-gguf"
        else:
            base = self.api_base_url
            api_key = "local-gguf"
        if not base:
            raise RuntimeError("请先加载一款对话大模型或开启本地 API 服务，再绑定为全局本地 AI")
        model_name = model_id or (self._loaded_model or {}).get("id") or (self._loaded_model or {}).get("title", "local-gguf")
        cs = self.config_service
        cs.set_config_value("ai_translate_base_url", base)
        cs.set_config_value("ai_translate_api_key", api_key)
        cs.set_config_value("ai_translate_model", model_name)

        cs.set_config_value("video_subtitle_use_ai_fix", True)
        cs.set_config_value("video_subtitle_ai_fix_base_url", base)
        cs.set_config_value("video_subtitle_ai_fix_api_key", api_key)
        cs.set_config_value("video_subtitle_ai_fix_model", model_name)
        return base
