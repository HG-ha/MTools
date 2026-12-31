# -*- coding: utf-8 -*-
"""多模态图像/视频/音频/Unlimited-SVG 预处理与自适应潜空间网格计算。"""

from __future__ import annotations

import base64
import html
import io
import json
import math
from pathlib import Path
import re
import shutil
import sys
import tempfile
import wave
from typing import Any, Callable, Optional, Sequence
from PIL import Image, ImageOps
from ._compat import subprocess
from .web_and_runtime_utils import _enrich_record_gguf_meta


class EngineNotInstalledError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


class EngineUpgradeRequiredError(RuntimeError):
    def __init__(self, ext_key: str, message: str) -> None:
        super().__init__(message)
        self.ext_key = ext_key


_THINK_TAG_RE = re.compile(r"<(/?)think>", flags=re.IGNORECASE)
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_SVG_TAG_TOKEN_RE = re.compile(r"<(/?)svg\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>", flags=re.IGNORECASE)
_OPEN_TAG_RE = re.compile(r"<[a-zA-Z](?:\"[^\"]*\"|'[^']*'|[^'\">])*>")
_EVENT_ATTR_RE = re.compile(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+)", flags=re.IGNORECASE)
_URL_ATTR_RE = re.compile(
    r"(\s+(?:xlink:)?(?:href|src|action|formaction)\s*=\s*)(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+))",
    flags=re.IGNORECASE,
)


def _find_think_tags_outside_code(text: str) -> list[tuple[int, int, bool]]:
    """扫描文本中不在 Markdown 围栏代码块与行内代码跨度内的 <think>/</think> 标签位置。"""
    tags: list[tuple[int, int, bool]] = []
    n = len(text)
    i = 0
    at_line_start = True
    fence: Optional[tuple[str, int]] = None

    while i < n:
        if fence is not None:
            nl = text.find("\n", i)
            line_end = n if nl < 0 else nl + 1
            line_body = text[i : (n if nl < 0 else nl)]
            fc, flen = fence
            if re.match(rf"^[ ]{{0,3}}{re.escape(fc)}{{{flen},}}[ \t\r]*$", line_body):
                fence = None
            i = line_end
            at_line_start = True
            continue

        if at_line_start:
            nl = text.find("\n", i)
            line_body = text[i : (n if nl < 0 else nl)]
            fm = _FENCE_OPEN_RE.match(line_body)
            if fm:
                fc_seq, info = fm.group(1), fm.group(2)
                if not (fc_seq[0] == "`" and "`" in info):
                    fence = (fc_seq[0], len(fc_seq))
                    i = n if nl < 0 else nl + 1
                    at_line_start = True
                    continue

        ch = text[i]
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            run_len = j - i
            search_pos = j
            matched_end = -1
            while search_pos < n:
                nxt = text.find("`", search_pos)
                if nxt < 0:
                    break
                k = nxt
                while k < n and text[k] == "`":
                    k += 1
                if k - nxt == run_len:
                    matched_end = k
                    break
                search_pos = k
            if matched_end > 0:
                i = matched_end
            else:
                i = j
            at_line_start = False
            continue

        if ch == "<":
            tm = _THINK_TAG_RE.match(text, i)
            if tm:
                tags.append((tm.start(), tm.end(), bool(tm.group(1))))
                i = tm.end()
                at_line_start = False
                continue

        if ch == "\n":
            at_line_start = True
        elif ch not in (" ", "\t", "\r"):
            at_line_start = False
        i += 1
    return tags


def split_think_and_answer(raw_text: str) -> tuple[str, str]:
    """拆分模型输出中的 <think>...</think> 推理链与正式回答（大小写无关、多块、忽略代码块、兼容流式未闭合半标签与无开标签的 </think>）。"""
    text = raw_text or ""
    if "think" not in text.lower():
        return "", text.strip()
    tags = _find_think_tags_outside_code(text)
    if not tags:
        return "", text.strip()

    think_parts: list[str] = []
    ans_parts: list[str] = []
    pos = 0
    idx = 0
    had_closed_think = False

    while idx < len(tags):
        t_start, t_end, is_close = tags[idx]
        if is_close:
            # 仅当前面尚无任何正文或思考块时，将前导文本视作缺失开标签的推理内容
            if not think_parts and not "".join(ans_parts).strip():
                lead = text[pos:t_start].strip()
                if lead:
                    think_parts.append(lead)
                pos = t_end
                had_closed_think = True
            idx += 1
            continue

        close_idx = -1
        for k in range(idx + 1, len(tags)):
            if tags[k][2]:
                close_idx = k
                break
        if close_idx >= 0:
            c_start, c_end, _ = tags[close_idx]
            ans_parts.append(text[pos:t_start])
            th = text[t_end:c_start].strip()
            if th:
                think_parts.append(th)
            pos = c_end
            had_closed_think = True
            idx = close_idx + 1
        else:
            at_doc_start = not text[:t_start].strip()
            line_start = text.rfind("\n", 0, t_start) + 1
            after_prev_on_newline = had_closed_think and not text[line_start:t_start].strip()
            if at_doc_start or after_prev_on_newline:
                ans_parts.append(text[pos:t_start])
                th = text[t_end:].strip()
                if th:
                    think_parts.append(th)
                pos = len(text)
                break
            idx += 1

    if pos < len(text):
        ans_parts.append(text[pos:])
    return "\n\n".join(think_parts), "".join(ans_parts).strip()


def _sanitize_svg_open_tag(match: re.Match[str]) -> str:
    tag = _EVENT_ATTR_RE.sub("", match.group(0))

    def _strip_js_url(am: re.Match[str]) -> str:
        raw_val = am.group(2) if am.group(2) is not None else (am.group(3) if am.group(3) is not None else (am.group(4) or ""))
        norm_val = re.sub(r"[\s\x00-\x1f]+", "", html.unescape(raw_val)).lower()
        if norm_val.startswith("javascript:"):
            return ""
        return am.group(0)

    return _URL_ATTR_RE.sub(_strip_js_url, tag)


def extract_svg_block(text: str) -> str:
    """按嵌套深度平衡提取回复中的完整 <svg>...</svg> 代码片段，并剔除脚本、事件处理器与 javascript: URI。"""
    src = text or ""
    start_m = _SVG_TAG_TOKEN_RE.search(src)
    while start_m is not None and start_m.group(1):
        start_m = _SVG_TAG_TOKEN_RE.search(src, start_m.end())
    if start_m is None:
        return ""

    start_pos = start_m.start()
    end_pos = -1
    if start_m.group(0).rstrip().endswith("/>"):
        end_pos = start_m.end()
    else:
        depth = 1
        scan_pos = start_m.end()
        for tok in _SVG_TAG_TOKEN_RE.finditer(src, scan_pos):
            tok_txt = tok.group(0)
            if tok.group(1):
                depth -= 1
                if depth == 0:
                    end_pos = tok.end()
                    break
            elif not tok_txt.rstrip().endswith("/>"):
                depth += 1
        if end_pos < 0:
            return ""

    svg = src[start_pos:end_pos]
    svg = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", svg, flags=re.IGNORECASE | re.DOTALL)
    svg = re.sub(r"<script\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*/?>", "", svg, flags=re.IGNORECASE)
    svg = _OPEN_TAG_RE.sub(_sanitize_svg_open_tag, svg)
    return svg.strip()


def _load_normalized_rgb_image(image_path: Path) -> Image.Image:
    """加载本地图片并完成 EXIF 方向校正、透明通道纯白底合成与标准 RGB 转换。"""
    with Image.open(image_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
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
    # 很小的截图和图标只会得到几个视觉 token，先等比放大，仍遵守调用方的长边上限。
    small = max(w, h) < 224
    target = min(max_side, 384 if small else max(w, h))
    if target != max(w, h):
        scale = target / float(max(w, h))
        rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=92 if small else 88)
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
            from urllib.parse import urlparse
            from urllib.request import url2pathname

            parsed = urlparse(s)
            path_part = parsed.path
            if parsed.netloc and parsed.netloc.lower() != "localhost":
                path_part = f"//{parsed.netloc}{path_part}"
            src_path = Path(url2pathname(path_part))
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
        try:
            if not cap.isOpened():
                return uris
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            n_pick = max(0, min(max_frames, total))
            indices = (
                [int(round(i * (total - 1) / max(1, n_pick - 1))) for i in range(n_pick)]
                if total > 1
                else ([0] if max_frames > 0 else [])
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
        finally:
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
            try:
                if not cap.isOpened():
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
                return (w, h) if (w >= 16 and h >= 16) else None
            finally:
                cap.release()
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
        try:
            if not cap.isOpened():
                return 0.0
            fps_v = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            cnt_v = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        finally:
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
            return _snap(768, min_side_px, max_internal), _snap(768, min_side_px, max_internal), None
        if is_portrait:
            return _snap(576, min_side_px, max_internal), _snap(1024, min_side_px, max_internal), None
        if is_3_4:
            return _snap(672, min_side_px, max_internal), _snap(896, min_side_px, max_internal), None
        if is_landscape:
            return _snap(1024, min_side_px, max_internal), _snap(576, min_side_px, max_internal), None
        if is_4_3:
            return _snap(896, min_side_px, max_internal), _snap(672, min_side_px, max_internal), None
        return _snap(768, min_side_px, max_internal), _snap(768, min_side_px, max_internal), None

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
    for stale_f in frames_dir.glob("frame_*.png"):
        stale_f.unlink(missing_ok=True)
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
        try:
            res = subprocess.run(
                ff_cmd,
                stdin=subprocess.DEVNULL,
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
        except (subprocess.TimeoutExpired, OSError):
            pass
        for stale_f in frames_dir.glob("frame_*.png"):
            stale_f.unlink(missing_ok=True)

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
            stdin=subprocess.DEVNULL,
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
                stdin=subprocess.DEVNULL,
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

    ffmpeg_attempted = False
    ffmpeg_err = ""
    if ffmpeg_bin is not None and ffmpeg_bin.is_file():
        ffmpeg_attempted = True
        ff_cmd = [str(ffmpeg_bin), "-y", "-i", str(p)]
        if cap_dur > 0:
            ff_cmd.extend(["-t", f"{cap_dur:.2f}"])
        ff_cmd.extend(["-vn", "-ac", "1", "-ar", str(sr_out), "-c:a", "pcm_s16le", str(out_wav)])
        try:
            res = subprocess.run(
                ff_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=45.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 44:
                final_dur = probe_audio_duration_seconds(out_wav, ffprobe_bin=ffprobe_bin) or min(in_dur or cap_dur, cap_dur or 999.0)
                if min_duration_s > 0 and 0 < final_dur < min_duration_s:
                    out_wav.unlink(missing_ok=True)
                    raise ValueError(f"参考音频「{p.name}」有效时长不足 {min_duration_s:g} 秒。")
                return out_wav, round(final_dur, 2), was_trimmed
            raw_err = res.stderr or b""
            ffmpeg_err = (raw_err.decode("utf-8", errors="replace") if isinstance(raw_err, (bytes, bytearray)) else str(raw_err)).strip()[-240:]
            out_wav.unlink(missing_ok=True)
        except ValueError:
            raise
        except (subprocess.TimeoutExpired, OSError) as exc:
            out_wav.unlink(missing_ok=True)
            ffmpeg_err = str(exc)

    # 纯标准库 WAV 处理兜底（无需 FFmpeg 也可清洗/裁剪标准 16-bit PCM WAV）
    if p.suffix.lower() != ".wav":
        if ffmpeg_attempted:
            raise RuntimeError(
                f"参考音频「{p.name}」转码失败：{ffmpeg_err or 'FFmpeg 返回非零状态'}"
            )
        raise EngineNotInstalledError(
            "ffmpeg",
            f"参考音频「{p.name}」为 {p.suffix.upper().lstrip('.')} 格式，需要本地 FFmpeg 组件自动转码为 WAV；请在「扩展管理」安装 FFmpeg 或直接上传 WAV 文件。",
        )
    try:
        import array

        with wave.open(str(p), "rb") as wf:
            in_params = wf.getparams()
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
            if was_trimmed:
                with wave.open(str(out_wav), "wb") as out_wf:
                    out_wf.setparams(in_params)
                    out_wf.writeframes(raw_bytes)
                return out_wav, actual_dur, True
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
