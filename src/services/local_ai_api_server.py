# -*- coding: utf-8 -*-
"""本地开放 API 网关与按模型动态参数自省服务 (兼容 OpenAI /v1 与 Ollama /api 双协议)。

核心能力：
1. 固定端口本地网关（默认 11435）：支持仅本机 (127.0.0.1) 或局域网共享 (0.0.0.0)、可选 API Key 鉴权与完整 CORS 跨域头，
   可直接接入 Cursor、Claude Code、Cherry Studio、沉浸式翻译、Open WebUI、Dify 或任意 OpenAI / Ollama SDK。
2. 按需自动唤醒模型（类 Ollama 体验）：外部请求指定任意已安装模型 ID 或名称时，网关在后台自动挂载对应模型并流式转发，
   配合 LocalAiEngineService 的空闲保活计时器自动释放闲置内存。
3. 全模态开放自定义参数接口 + 按模型实时参数内省与离线文档：
   - GET  /docs, /v1/docs          离线交互式 API 文档与已安装模型专属参数速查页
   - GET  /openapi.json            标准 OpenAPI 3.1 规范描述
   - GET  /v1/models               列出全部已装本地模型及各自接口/模态摘要
   - GET  /v1/models/{model_id}    查询指定模型支持的全部自定义参数、默认值、GGUF 特征与代码示例
   - POST /v1/chat/completions     流式 / 非流式对话、多模态识图、工具调用与全部采样参数直通
   - POST /v1/embeddings           文本向量嵌入转发
   - POST /v1/images/generations   本地文生图 / 图生图（开放自定义宽高、步数、CFG、采样器、负向提示词、种子、参考图）
   - POST /v1/videos/generations   本地文生视频 / 图生视频（开放自定义宽高、时长/帧数、FPS、步数、CFG、首帧图）
   - POST /v1/audio/speech         本地语音合成与零样本声音克隆（开放采样率、WAV/MP3/FLAC/M4A 格式、保调语速、参考人声）
   - POST /v1/audio/music          本地 AI 音乐生成（开放自定义时长、曲风编配、采样率、声道、多格式导出）
   - GET  /api/tags, /api/ps       兼容 Ollama 客户端模型发现与运行状态查询
   - POST /api/show                兼容 Ollama 模型详情与支持参数查询
   - POST /api/chat, /api/generate 兼容 Ollama 对话与生成协议（完整支持 options 自定义采样参数）
"""

from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
from typing import Any, Optional
from urllib.parse import quote, unquote

import httpx

from services.gguf_model_service import (
    GgufModelService,
    is_image_to_svg_model,
    resolve_model_io_modalities,
    resolve_model_reference_policy,
)
from services.local_ai_engine_service import (
    LocalAiEngineService,
    _enrich_record_gguf_meta,
    format_ctx_label,
)
from utils.lifecycle import AppLifecycleRegistry


CAPABILITY_LABELS: dict[str, str] = {
    "chat": "文本对话 / 智能推理",
    "vision": "视觉多模态理解",
    "svg": "矢量图标生成",
    "image_gen": "AI 图片生成",
    "video_gen": "AI 视频生成",
    "tts": "语音生成 / 声音克隆",
    "music_gen": "AI 音乐创作",
}

CAPABILITY_ENDPOINTS: dict[str, str] = {
    "chat": "/v1/chat/completions",
    "vision": "/v1/chat/completions",
    "svg": "/v1/chat/completions",
    "image_gen": "/v1/images/generations",
    "video_gen": "/v1/videos/generations",
    "tts": "/v1/audio/speech",
    "music_gen": "/v1/audio/music",
}

AUDIO_MIME_MAP: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "m4a": "audio/mp4",
}


def get_lan_ip() -> str:
    """探测本机局域网 IPv4 地址，用于开启局域网访问时展示外部连接地址。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


_MAX_MEDIA_UPLOAD_BYTES = 64 * 1024 * 1024
_MAX_JSON_BODY_BYTES = 100 * 1024 * 1024


def _safe_script_json(obj: Any) -> str:
    """将对象序列化为可安全内嵌进 HTML <script> 的 JSON（转义 < > & 及行分隔符防止 XSS）。"""
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _is_zero_keep_alive(val: Any) -> bool:
    """判定 keep_alive 是否显式要求立即卸载（排除 bool，兼容 0 / '0' / '0s' / '0m'）。"""
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return val == 0
    s = str(val).strip().lower()
    return bool(re.fullmatch(r"0+(?:\.0+)?(?:ms|s|m|h)?", s))


def _decode_media_input_to_path(
    raw_val: str,
    *,
    default_suffix: str,
    allow_local_paths: bool = False,
    allowed_roots: Optional[list[Path]] = None,
) -> tuple[Optional[Path], Optional[Path]]:
    """将请求中的 Data URI / Base64 字符串（或显式开启且受目录约束的本地路径）解析为可读 Path。

    返回 (resolved_path, temp_file_to_cleanup)。
    """
    val = (raw_val or "").strip()
    if not val:
        return None, None
    if not val.startswith("data:") and len(val) < 1024:
        p = Path(val)
        has_drive = len(val) >= 2 and val[0].isalpha() and val[1] == ":"
        obvious_path = (
            p.is_absolute()
            or val.startswith(("/", "\\", "./", "../", ".\\", "..\\", "~/"))
            or has_drive
            or "\\" in val
            or p.exists()
        )
        is_valid_b64 = False
        if not obvious_path:
            compact_probe = "".join(val.split())
            try:
                base64.b64decode(compact_probe, validate=True)
                is_valid_b64 = bool(compact_probe)
            except (binascii.Error, ValueError):
                is_valid_b64 = False
        looks_like_path = obvious_path or (("/" in val) and not is_valid_b64)
        if looks_like_path:
            if not allow_local_paths:
                raise ValueError(
                    "出于安全限制，默认禁止通过 API 传入本地文件路径，请改用 Data URI 或 Base64 上传媒体内容"
                )
            resolved = p.expanduser().resolve()
            roots = [r.resolve() for r in (allowed_roots or [])]
            if not roots or not any(resolved.is_relative_to(r) for r in roots):
                raise ValueError("所传本地文件路径不在允许的媒体目录范围内")
            if not resolved.is_file():
                raise ValueError(f"本地文件不存在: {resolved.name}")
            return resolved, None

    b64_payload = val
    suffix = default_suffix
    if val.startswith("data:") and "," in val:
        header, b64_payload = val.split(",", 1)
        h_low = header.lower()
        for ext in ("png", "jpg", "jpeg", "webp", "wav", "mp3", "flac", "m4a", "mp4", "mov", "webm"):
            if f"/{ext}" in h_low:
                suffix = f".{ext}"
                break
    compact_b64 = "".join(b64_payload.split())
    if len(compact_b64) > (_MAX_MEDIA_UPLOAD_BYTES * 4) // 3 + 16:
        raise ValueError("上传的媒体数据超出大小限制（最大 64 MB）")
    try:
        raw_bytes = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"无效的 Base64 或 Data URI 媒体输入（默认不允许裸本地路径）: {exc}") from exc
    if len(raw_bytes) > _MAX_MEDIA_UPLOAD_BYTES:
        raise ValueError("上传的媒体数据超出大小限制（最大 64 MB）")
    fd, tmp_name = tempfile.mkstemp(prefix="mtools_api_", suffix=suffix)
    tmp_path = Path(tmp_name)
    try:
        with open(fd, "wb") as f:
            f.write(raw_bytes)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path, tmp_path


def _decode_media_list_to_paths(
    raw_val: Any,
    *,
    default_suffix: str,
    allow_local_paths: bool = False,
    allowed_roots: Optional[list[Path]] = None,
) -> tuple[list[Path], list[Path]]:
    """将单个字符串或字符串数组解析为本地 Path 列表，并返回需清理的临时文件列表。"""
    if not raw_val:
        return [], []
    seq = raw_val if isinstance(raw_val, list) else [raw_val]
    resolved: list[Path] = []
    cleanups: list[Path] = []
    try:
        for item in seq:
            s = str(item or "").strip()
            if not s:
                continue
            p, tmp_p = _decode_media_input_to_path(
                s,
                default_suffix=default_suffix,
                allow_local_paths=allow_local_paths,
                allowed_roots=allowed_roots,
            )
            if p is not None:
                resolved.append(p)
            if tmp_p is not None:
                cleanups.append(tmp_p)
    except Exception:
        for c in cleanups:
            c.unlink(missing_ok=True)
        raise
    return resolved, cleanups


def build_model_api_spec(
    model_record: dict[str, Any],
    *,
    base_url: str = "http://127.0.0.1:11435/v1",
    api_key: str = "",
    launch_params: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """根据已安装模型的真实 GGUF 头元数据、架构特征与输入输出模态，动态生成该模型专属的 API 参数契约与调用示例。"""
    rec = dict(model_record or {})
    mid = str(rec.get("id") or "local-model")
    title = str(rec.get("title") or mid)
    cap = str(rec.get("capability") or "chat")
    meta = _enrich_record_gguf_meta(rec)
    io_spec = resolve_model_io_modalities(rec)
    in_mods = list(io_spec.get("inputs") or ["文字"])
    out_mods = list(io_spec.get("outputs") or ["文字"])

    clean_base = base_url.rstrip("/")
    gateway_root = clean_base[:-3] if clean_base.endswith("/v1") else clean_base
    endpoint = CAPABILITY_ENDPOINTS.get(cap, "/v1/chat/completions")
    full_url = f"{gateway_root}{endpoint}"
    auth_header_curl = f' \\\n  -H "Authorization: Bearer {api_key}"' if api_key else ""
    py_key = api_key if api_key else "mtools-local"

    arch = str(meta.get("architecture") or "").strip()
    quant = str(rec.get("quant") or "GGUF").strip()
    native_ctx = int(meta.get("context_length") or 0)
    lp = dict(launch_params or {})
    configured_ctx = int(lp.get("ctx_size", -1))
    eff_ctx = configured_ctx if configured_ctx > 0 else native_ctx or 8192
    eff_max_tokens = int(lp.get("max_tokens", 4096))
    ref_policy = resolve_model_reference_policy(rec, ctx_size=eff_ctx)
    is_img2svg = is_image_to_svg_model(rec)
    rec_temp = meta.get("sampling_temp")
    if is_img2svg:
        default_temp = 0.0
    else:
        default_temp = round(float(rec_temp), 2) if rec_temp is not None else float(lp.get("temperature", 0.7))

    traits: list[dict[str, str]] = [
        {"label": "调用接口", "value": f"POST {endpoint}"},
        {"label": "输入模态", "value": " / ".join(in_mods)},
        {"label": "输出模态", "value": " / ".join(out_mods)},
        {"label": "多模态参考限制", "value": str(ref_policy.get("summary") or "")},
    ]
    if arch:
        traits.append({"label": "模型架构", "value": arch})
    if quant:
        traits.append({"label": "量化规格", "value": quant})

    params: list[dict[str, Any]] = []
    notes: list[str] = []

    if cap in ("chat", "vision", "svg"):
        if native_ctx > 0:
            traits.append({"label": "原生最大上下文", "value": f"{format_ctx_label(native_ctx)} ({native_ctx} tokens)"})
        traits.append({"label": "上下文设置", "value": format_ctx_label(configured_ctx)})
        has_img_in = "图片" in in_mods
        has_vid_in = "视频" in in_mods

        msg_desc = (
            "OpenAI 标准消息数组；该模型支持多模态输入，content 可传入 text 与 image_url（支持 data:image/jpeg;base64,...）"
            if has_img_in
            else "OpenAI 标准消息数组（[{role: 'system'|'user'|'assistant', content: '...'}]）"
        )
        if has_vid_in:
            msg_desc += "，并支持视频关键帧序列理解"

        params = [
            {"name": "model", "type": "string", "required": True, "default": mid, "range": "已安装模型 ID 或名称", "description": "指定调用的本地模型（未加载时网关自动按需挂载）"},
            {"name": "messages", "type": "array", "required": True, "default": "[...]", "range": "system / user / assistant / tool", "description": msg_desc},
            {"name": "stream", "type": "boolean", "required": False, "default": False, "range": "true | false", "description": "是否启用 SSE 流式增量返回"},
            {"name": "max_tokens", "type": "integer", "required": False, "default": ("自动填满上下文" if eff_max_tokens <= 0 else eff_max_tokens), "range": f"1 ~ {native_ctx or eff_ctx or 131072}", "description": "单次回复最大生成 Token 数（兼容 max_completion_tokens）"},
            {"name": "temperature", "type": "number", "required": False, "default": default_temp, "range": "0.0 ~ 2.0", "description": "采样温度（越低越确定严谨，越高越发散有创意）"},
            {"name": "top_p", "type": "number", "required": False, "default": (round(float(meta["sampling_top_p"]), 3) if meta.get("sampling_top_p") is not None else 0.95), "range": "0.0 ~ 1.0", "description": "核采样累积概率阈值"},
            {"name": "top_k", "type": "integer", "required": False, "default": (int(meta["sampling_top_k"]) if meta.get("sampling_top_k") is not None else 40), "range": "1 ~ 200", "description": "每步仅在概率最高的前 K 个候选词中采样"},
            {"name": "min_p", "type": "number", "required": False, "default": (round(float(meta["sampling_min_p"]), 3) if meta.get("sampling_min_p") is not None else 0.05), "range": "0.0 ~ 1.0", "description": "相对最高概率词的最小截断比例"},
            {"name": "repeat_penalty", "type": "number", "required": False, "default": 1.05, "range": "1.0 ~ 2.0", "description": "重复惩罚系数（同时兼容 presence_penalty / frequency_penalty）"},
            {"name": "seed", "type": "integer", "required": False, "default": -1, "range": "-1 或非负整数", "description": "随机种子（固定种子可复现输出）"},
            {"name": "stop", "type": "string | array", "required": False, "default": "null", "range": "停止词字符串或数组", "description": "命中任意停止词时立即结束生成"},
            {"name": "tools", "type": "array", "required": False, "default": "null", "range": "OpenAI Function Schema", "description": "工具定义列表，供模型输出结构化 tool_calls"},
            {"name": "response_format", "type": "object", "required": False, "default": "null", "range": "text | json_object | json_schema", "description": "强制输出合法 JSON 对象或指定 JSON Schema"},
            {"name": "chat_template_kwargs", "type": "object", "required": False, "default": '{"enable_thinking": true}', "range": '{"enable_thinking": bool}', "description": "控制思考链模型开启或跳过深度思考 (<think>)"},
            {"name": "keep_alive", "type": "integer", "required": False, "default": f"{lp.get('keep_alive_minutes', 15)}m", "range": "0 = 请求结束立即释放内存", "description": "推理完成后是否立即卸载模型释放显存/内存"},
        ]
        notes.append("该接口底层直接转发至 llama-server，所有 llama.cpp 原生扩展字段（如 grammar、json_schema、mirostat、n_Keep 等）均100%无损透传。")
        if is_img2svg:
            notes.append("该模型为图转矢量 SVG 专用视觉模型：请由调用方准备好 2048×2048 灰底图片和单轮 SVG: 提示词，网关原样转发，建议 temperature=0（图标/线稿/图表）或 0.3~0.6（插画/照片）。")
        notes.append(f"同时兼容 Ollama 协议：POST {gateway_root}/api/chat 与 POST {gateway_root}/api/generate（支持 options.temperature / options.num_predict 等）。")

        if is_img2svg:
            sample_msg_content: Any = [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,<BASE64_IMAGE>"}},
                {"type": "text", "text": "SVG:"},
            ]
        elif has_img_in:
            sample_msg_content = [
                {"type": "text", "text": "请描述这张图片的内容并提取关键文字"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,<BASE64_IMAGE>"}},
            ]
        else:
            sample_msg_content = (
                "请设计一个极简风格的云端同步 SVG 图标"
                if cap == "svg"
                else "你好，请用三句话总结本地部署大模型的优势。"
            )
        req_payload = {
            "model": mid,
            "messages": [{"role": "user", "content": sample_msg_content}],
            "max_tokens": (16384 if is_img2svg else 2048) if eff_max_tokens <= 0 else eff_max_tokens,
            "temperature": default_temp,
            "stream": False,
        }
        curl_ex = (
            f"curl {full_url}{auth_header_curl} \\\n"
            f'  -H "Content-Type: application/json" \\\n'
            f"  -d '{json.dumps(req_payload, ensure_ascii=False, indent=2)}'"
        )
        py_ex = (
            "from openai import OpenAI\n\n"
            f'client = OpenAI(base_url="{clean_base}", api_key="{py_key}")\n'
            "resp = client.chat.completions.create(\n"
            f'    model="{mid}",\n'
            f"    messages={json.dumps(req_payload['messages'], ensure_ascii=False)},\n"
            f"    max_tokens={req_payload['max_tokens']},\n"
            f"    temperature={default_temp},\n"
            ")\n"
            "print(resp.choices[0].message.content)"
        )

    elif cap == "image_gen":
        low_n = f"{mid} {rec.get('model_path', '')}".lower()
        arch_low = arch.lower()
        is_distilled = any(
            k in low_n
            for k in ("sd_turbo", "sd-turbo", "sdxl-turbo", "sdxl_turbo", "z-image-turbo", "z_image_turbo", "-turbo", "_turbo", "schnell", "lcm", "lightning", "hyper")
        )
        if meta.get("has_guidance_embed") or arch_low in ("flux", "flux2", "chroma") or is_distilled:
            rec_cfg = 1.0
        elif arch_low in ("sd3", "qwen_image", "z_image", "lumina2", "auraflow") or any(k in low_n for k in ("z-image", "z_image")):
            rec_cfg = 4.0
        else:
            rec_cfg = 7.0
        rec_steps = 4 if ("sd_turbo" in low_n or "sd-turbo" in low_n) else (8 if is_distilled else 20)
        traits.append({"label": "推荐引导系数 CFG", "value": str(rec_cfg)})
        traits.append({"label": "推荐采样步数", "value": f"{rec_steps} 步"})

        max_ref_i = int(ref_policy.get("max_images") or 0)
        params = [
            {"name": "model", "type": "string", "required": True, "default": mid, "range": "已安装生图模型 ID", "description": "指定使用的本地绘画模型"},
            {"name": "prompt", "type": "string", "required": True, "default": "", "range": "非空文本", "description": "正向画面描述提示词"},
            {"name": "negative_prompt", "type": "string", "required": False, "default": '""', "range": "任意文本", "description": "负向提示词（排除不希望出现的元素）"},
            {"name": "size", "type": "string", "required": False, "default": '"768x768"', "range": '"WxH"，如 "768x768" / "1344x768"', "description": "目标分辨率字符串（也可直接传数值 width 与 height）"},
            {"name": "width / height", "type": "integer", "required": False, "default": "768 / 768", "range": "128 ~ 2560 (自动按 16px 对齐)", "description": "显式指定像素宽度与高度（优先级高于 size）"},
            {"name": "steps", "type": "integer", "required": False, "default": 8, "range": "1 ~ 150", "description": f"扩散采样步数（兼容 num_inference_steps；当前架构推荐 {rec_steps} 步）"},
            {"name": "cfg_scale", "type": "number", "required": False, "default": f"{rec_cfg} (按当前模型架构自动匹配)", "range": "1.0 ~ 20.0", "description": "提示词引导系数（兼容 guidance_scale；蒸馏/Flux/Z-Image-Turbo 建议 1.0）"},
            {"name": "sampling_method", "type": "string", "required": False, "default": '"euler" (自动按模型匹配)', "range": "euler | euler_a | dpm++2m | heun | lcm", "description": "扩散采样器算法（兼容 sampler 字段）"},
            {"name": "seed", "type": "integer", "required": False, "default": -1, "range": "-1 (随机) 或正整数", "description": "随机种子，固定种子可复现构图"},
        ]
        if max_ref_i > 1:
            params.append({"name": "ref_images", "type": "array<string>", "required": False, "default": "[]", "range": f"1 ~ {max_ref_i} 张（本地路径或 Base64 Data URI）", "description": "多参考图一致性编辑（同时兼容单张 init_image 字段，后台自动等比规整）"})
        elif max_ref_i == 1:
            params.append({"name": "init_image", "type": "string", "required": False, "default": "null", "range": "限 1 张（本地路径或 Base64 Data URI）", "description": "参考底图（潜空间加噪重绘，后台自动对齐目标宽高，兼容 image 字段）"})
            params.append({"name": "strength", "type": "number", "required": False, "default": 0.72, "range": "0.05 ~ 1.0", "description": "图生图重绘强度（值越大改动越明显）"})
        params.append({"name": "response_format", "type": "string", "required": False, "default": '"b64_json"', "range": "b64_json | path", "description": "返回 Base64 编码图片数据或仅返回本机生成路径 local_path"})
        req_payload = {
            "model": mid,
            "prompt": "Warm sunset over a coastal lighthouse, cinematic lighting, detailed illustration",
            "width": 1024,
            "height": 768,
            "steps": rec_steps,
            "cfg_scale": rec_cfg,
            "seed": -1,
            "response_format": "path",
        }
        curl_ex = (
            f"curl {full_url}{auth_header_curl} \\\n"
            f'  -H "Content-Type: application/json" \\\n'
            f"  -d '{json.dumps(req_payload, ensure_ascii=False, indent=2)}'"
        )
        py_ex = (
            "import httpx\n\n"
            f'resp = httpx.post(\n    "{full_url}",\n'
            + (f'    headers={{"Authorization": "Bearer {api_key}"}},\n' if api_key else "")
            + f"    json={json.dumps(req_payload, ensure_ascii=False, indent=4)},\n"
            "    timeout=300.0,\n)\n"
            "print(resp.json())"
        )

    elif cap == "video_gen":
        supports_i2v = "图片" in in_mods
        traits.append({"label": "首帧图生视频", "value": "支持 (init_image)" if supports_i2v else "仅文生视频"})
        params = [
            {"name": "model", "type": "string", "required": True, "default": mid, "range": "已安装视频模型 ID", "description": "指定使用的本地视频生成模型"},
            {"name": "prompt", "type": "string", "required": True, "default": "", "range": "非空文本", "description": "正向动态镜头与画面描述"},
            {"name": "negative_prompt", "type": "string", "required": False, "default": '""', "range": "任意文本", "description": "负向提示词"},
            {"name": "size", "type": "string", "required": False, "default": '"480x272"', "range": '"WxH"，如 "480x272" / "832x480"', "description": "视频分辨率字符串（也可直接传数值 width 与 height）"},
            {"name": "width / height", "type": "integer", "required": False, "default": "480 / 272", "range": "128 ~ 1920 (自动按 16px 对齐)", "description": "显式视频像素宽高"},
            {"name": "duration", "type": "number", "required": False, "default": 2.0, "range": "0.3 ~ 12.0 秒", "description": "目标视频秒数（Wan 等 3D VAE 模型自动对齐 4n+1 合法帧数）"},
            {"name": "frames", "type": "integer", "required": False, "default": "按 duration 自动计算", "range": "5 ~ 129", "description": "显式指定总生成帧数（兼容 video_frames）"},
            {"name": "fps", "type": "integer", "required": False, "default": 16, "range": "8 ~ 60", "description": "视频帧率"},
            {"name": "steps", "type": "integer", "required": False, "default": 10, "range": "1 ~ 100", "description": "采样步数"},
            {"name": "cfg_scale", "type": "number", "required": False, "default": 5.0, "range": "1.0 ~ 15.0", "description": "引导系数（兼容 guidance_scale）"},
            {"name": "sampling_method", "type": "string", "required": False, "default": '"euler"', "range": "euler | euler_a | dpm++2m", "description": "采样器名称"},
            {"name": "seed", "type": "integer", "required": False, "default": -1, "range": "-1 (随机) 或正整数", "description": "随机种子"},
        ]
        v_mode_spec = str(ref_policy.get("mode") or "")
        if v_mode_spec == "ref2va":
            params.append({"name": "ref_images", "type": "array<string>", "required": False, "default": "[]", "range": f"最多 {ref_policy['max_images']} 张", "description": "多参考图片列表（路径或 Base64）"})
            params.append({"name": "ref_videos", "type": "array<string>", "required": False, "default": "[]", "range": f"最多 {ref_policy['max_videos']} 段（≤10s，自动对齐 24fps）", "description": "参考视频路径列表"})
            params.append({"name": "ref_audios", "type": "array<string>", "required": False, "default": "[]", "range": f"最多 {ref_policy['max_audios']} 段（≤30s）", "description": "参考音频路径列表"})
        else:
            if supports_i2v:
                params.append({"name": "init_image", "type": "string", "required": False, "default": "null", "range": "本地路径 或 Base64 Data URI", "description": "首帧参考图片（兼容 image 字段，自动对齐视频宽高比）"})
            if ref_policy.get("supports_end_image"):
                params.append({"name": "end_image", "type": "string", "required": False, "default": "null", "range": "本地路径 或 Base64 Data URI", "description": "结尾画面尾帧图片（FLF2V / FL2VA 首尾双帧过渡）"})
            if v_mode_spec == "control_video":
                params.append({"name": "control_video", "type": "string", "required": False, "default": "null", "range": "本地视频路径（≤12s）", "description": "动作控制视频（自动抽帧转换为兼容帧序列）"})
            if v_mode_spec == "speech_to_video":
                params.append({"name": "driving_audio", "type": "string", "required": False, "default": "null", "range": "本地音频路径或 Base64（≤30s）", "description": "人物说话驱动音轨"})
        params.append({"name": "response_format", "type": "string", "required": False, "default": '"path"', "range": "path | b64_json", "description": "返回本机 MP4/WebP 路径或 Base64 编码字节流"})

        req_payload = {
            "model": mid,
            "prompt": "Golden hour ocean waves gently washing ashore, smooth slow camera push in",
            "width": 832,
            "height": 480,
            "duration": 2.0,
            "fps": 16,
            "steps": 15,
            "cfg_scale": 5.0,
            "response_format": "path",
        }
        curl_ex = (
            f"curl {full_url}{auth_header_curl} \\\n"
            f'  -H "Content-Type: application/json" \\\n'
            f"  -d '{json.dumps(req_payload, ensure_ascii=False, indent=2)}'"
        )
        py_ex = (
            "import httpx\n\n"
            f'resp = httpx.post(\n    "{full_url}",\n'
            + (f'    headers={{"Authorization": "Bearer {api_key}"}},\n' if api_key else "")
            + f"    json={json.dumps(req_payload, ensure_ascii=False, indent=4)},\n"
            "    timeout=600.0,\n)\n"
            "print(resp.json())"
        )

    elif cap == "tts":
        emb_voices = list(meta.get("embedded_voices") or [])
        supp_langs = list(meta.get("languages") or [])
        supports_clone = "语音" in in_mods
        traits.append({"label": "零样本声音克隆", "value": "支持 (reference_audio)" if supports_clone else "固定/预置音色合成"})
        if emb_voices:
            traits.append({"label": "GGUF 内嵌音色", "value": ", ".join(str(v) for v in emb_voices[:8])})
        if supp_langs:
            traits.append({"label": "GGUF 标注语种", "value": ", ".join(str(x) for x in supp_langs[:8])})

        voice_range = ", ".join(str(v) for v in emb_voices[:10]) if emb_voices else "如 default / af_heart（视模型而定）"
        lang_range = ", ".join(str(x) for x in supp_langs[:10]) if supp_langs else '"" (自动) | zh | en | yue | ja | ko | fr | de'

        params = [
            {"name": "model", "type": "string", "required": True, "default": mid, "range": "已安装语音模型 ID", "description": "指定使用的本地 TTS / 克隆模型"},
            {"name": "input", "type": "string", "required": True, "default": "", "range": "非空文本", "description": "需要朗读合成的文字内容（兼容 prompt 字段）"},
            {"name": "response_format", "type": "string", "required": False, "default": '"wav"', "range": "wav | mp3 | flac | m4a", "description": "输出音频编码格式（兼容 audio_format / format）"},
            {"name": "sample_rate", "type": "integer", "required": False, "default": "0 (保持模型原生采样率)", "range": "0 或 8000 ~ 192000 Hz", "description": "输出目标采样率（如 16000 / 24000 / 44100 / 48000 或任意自定义 Hz）"},
            {"name": "speed", "type": "number", "required": False, "default": 1.0, "range": "0.5 ~ 2.0", "description": "保调语速倍率（基于 FFmpeg atempo 变速不变调）"},
            {"name": "channels", "type": "integer", "required": False, "default": 0, "range": "0 (原生) | 1 (单声道) | 2 (立体声)", "description": "输出声道数"},
            {"name": "voice", "type": "string", "required": False, "default": (emb_voices[0] if emb_voices else '""'), "range": voice_range, "description": "预置说话人音色名称"},
            {"name": "language", "type": "string", "required": False, "default": '""', "range": lang_range, "description": "语种代码（兼容 lang 字段）"},
        ]
        if supports_clone:
            params.extend([
                {"name": "reference_audio", "type": "string", "required": False, "default": "null", "range": "本地音频路径 或 Base64 Data URI", "description": "上传 3~15 秒清晰人声样本进行零样本音色克隆（兼容 speaker_file）"},
                {"name": "reference_text", "type": "string", "required": False, "default": '""', "range": "参考音频对应的原话文本", "description": "可选：填写参考人声原台词可显著提升克隆韵律还原度（兼容 speaker_text）"},
            ])
        params.extend([
            {"name": "temperature", "type": "number", "required": False, "default": "模型默认", "range": "0.0 ~ 2.0", "description": "语音韵律采样温度"},
            {"name": "seed", "type": "integer", "required": False, "default": -1, "range": "-1 或正整数", "description": "随机种子"},
            {"name": "return_json", "type": "boolean", "required": False, "default": False, "range": "true | false", "description": "默认直接返回音频二进制流（兼容 OpenAI SDK）；设为 true 时返回含 local_path、duration_s、sample_rate 的 JSON"},
        ])

        req_payload: dict[str, Any] = {
            "model": mid,
            "input": "欢迎使用本地离线语音合成接口，支持自定义采样率、保调语速与多格式导出。",
            "response_format": "mp3",
            "sample_rate": 44100,
            "speed": 1.0,
        }
        if emb_voices:
            req_payload["voice"] = str(emb_voices[0])
        curl_ex = (
            f"curl {full_url}{auth_header_curl} \\\n"
            f'  -H "Content-Type: application/json" \\\n'
            f"  -d '{json.dumps(req_payload, ensure_ascii=False, indent=2)}' \\\n"
            f"  --output output.mp3"
        )
        py_ex = (
            "import httpx\n\n"
            f'resp = httpx.post(\n    "{full_url}",\n'
            + (f'    headers={{"Authorization": "Bearer {api_key}"}},\n' if api_key else "")
            + f"    json={json.dumps(req_payload, ensure_ascii=False, indent=4)},\n"
            "    timeout=180.0,\n)\n"
            'resp.raise_for_status()\nopen("output.mp3", "wb").write(resp.content)'
        )

    else:  # music_gen
        if native_ctx > 0:
            traits.append({"label": "原生最大上下文", "value": f"{format_ctx_label(native_ctx)} ({native_ctx} tokens)"})
        params = [
            {"name": "model", "type": "string", "required": True, "default": mid, "range": "已安装音乐模型 ID", "description": "指定使用的本地音乐创作模型"},
            {"name": "prompt", "type": "string", "required": True, "default": "", "range": "歌词结构（如 [verse] ... [chorus] ...）或器乐描述", "description": "歌词或音乐主题描述（兼容 input 字段）"},
            {"name": "music_tags", "type": "string", "required": False, "default": '"Genre: acoustic pop, warm vocal, 96 BPM"', "range": "流派、乐器、情绪与 BPM 标签", "description": "曲风与乐器编配描述（兼容 tags 字段）"},
            {"name": "duration", "type": "number", "required": False, "default": 15.0, "range": "3.0 ~ 180.0 秒", "description": "目标音乐时长（按 50 tokens/秒自动换算神经音频 Codec 生成步长）"},
            {"name": "max_tokens", "type": "integer", "required": False, "default": "0 (按 duration 自动换算)", "range": "100 ~ 9000", "description": "高级：直接指定音频 Codec Token 数量（传入 >0 时优先于 duration）"},
            {"name": "response_format", "type": "string", "required": False, "default": '"wav"', "range": "wav | mp3 | flac | m4a", "description": "输出音频编码格式（兼容 audio_format / format）"},
            {"name": "sample_rate", "type": "integer", "required": False, "default": "0 (保持模型原生采样率)", "range": "0 或 8000 ~ 192000 Hz", "description": "输出目标采样率（如 32000 / 44100 / 48000 或任意自定义 Hz）"},
            {"name": "channels", "type": "integer", "required": False, "default": 0, "range": "0 (原生) | 2 (立体声) | 1 (单声道)", "description": "输出声道数"},
            {"name": "temperature", "type": "number", "required": False, "default": "模型默认", "range": "0.0 ~ 2.0", "description": "编曲采样温度"},
            {"name": "seed", "type": "integer", "required": False, "default": -1, "range": "-1 或正整数", "description": "随机种子"},
            {"name": "return_json", "type": "boolean", "required": False, "default": False, "range": "true | false", "description": "设为 true 时返回 JSON 元数据与 local_path；默认直接返回音频二进制流"},
        ]
        notes.append("POST /v1/audio/music 与 POST /v1/audio/speech 均可路由至该音乐模型。")
        req_payload = {
            "model": mid,
            "prompt": "[verse]\nCity lights shimmer in the rain\n[chorus]\nWalking home under starlight",
            "music_tags": "Genre: indie pop, warm acoustic guitar, soft piano, stereo studio mix, 96 BPM",
            "duration": 30,
            "sample_rate": 48000,
            "channels": 2,
            "response_format": "flac",
        }
        curl_ex = (
            f"curl {full_url}{auth_header_curl} \\\n"
            f'  -H "Content-Type: application/json" \\\n'
            f"  -d '{json.dumps(req_payload, ensure_ascii=False, indent=2)}' \\\n"
            f"  --output song.flac"
        )
        py_ex = (
            "import httpx\n\n"
            f'resp = httpx.post(\n    "{full_url}",\n'
            + (f'    headers={{"Authorization": "Bearer {api_key}"}},\n' if api_key else "")
            + f"    json={json.dumps(req_payload, ensure_ascii=False, indent=4)},\n"
            "    timeout=600.0,\n)\n"
            'resp.raise_for_status()\nopen("song.flac", "wb").write(resp.content)'
        )

    encoded_mid = quote(mid, safe="")
    inspect_url = f"{gateway_root}/v1/models/{encoded_mid}"
    inspect_curl = f"curl {inspect_url}{auth_header_curl}"

    return {
        "model_id": mid,
        "title": title,
        "capability": cap,
        "capability_label": CAPABILITY_LABELS.get(cap, cap),
        "method": "POST",
        "endpoint": endpoint,
        "full_url": full_url,
        "inspect_url": inspect_url,
        "modalities": {"inputs": in_mods, "outputs": out_mods},
        "reference_policy": ref_policy,
        "traits": traits,
        "supported_parameters": params,
        "notes": notes,
        "examples": {
            "curl": curl_ex,
            "python": py_ex,
            "inspect_curl": inspect_curl,
        },
    }


def build_openapi_schema(
    installed_models: list[dict[str, Any]],
    *,
    base_url: str = "http://127.0.0.1:11435/v1",
) -> dict[str, Any]:
    """构建标准 OpenAPI 3.1 JSON 规范，内嵌当前已安装模型枚举。"""
    clean_base = base_url.rstrip("/")
    gateway_root = clean_base[:-3] if clean_base.endswith("/v1") else clean_base
    model_ids = [str(m.get("id") or "") for m in installed_models if m.get("id")]
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "MTools 本地开放 AI 网关 API",
            "version": "2.0.0",
            "description": (
                "兼容 OpenAI (/v1/*) 与 Ollama (/api/*) 双协议的全模态本地模型网关。"
                "访问 GET /v1/models/{model_id} 可动态获取任意已安装模型的专属支持参数、默认值与代码示例。"
            ),
        },
        "servers": [{"url": gateway_root}],
        "paths": {
            "/v1/models": {"get": {"summary": "列出全部已安装模型及各自能力模态与参数自省地址"}},
            "/v1/models/{model_id}": {"get": {"summary": "查询指定模型支持的全部自定义参数、GGUF 元数据特征与调用示例"}},
            "/v1/chat/completions": {"post": {"summary": "文本对话、深度思考、多模态看图/视频与工具调用（全部采样参数无损透传）"}},
            "/v1/embeddings": {"post": {"summary": "文本向量嵌入生成"}},
            "/v1/images/generations": {"post": {"summary": "本地文生图 / 图生图（支持自定义宽高、步数、CFG、采样器、种子、参考图）"}},
            "/v1/videos/generations": {"post": {"summary": "本地文生视频 / 首帧图生视频（支持自定义宽高、秒数/帧数、FPS、步数、CFG）"}},
            "/v1/audio/speech": {"post": {"summary": "本地语音合成与零样本声音克隆（支持自定义采样率、WAV/MP3/FLAC/M4A、保调语速、参考人声）"}},
            "/v1/audio/music": {"post": {"summary": "本地 AI 音乐生成（支持自定义时长、曲风编配、采样率、声道与多格式导出）"}},
            "/api/tags": {"get": {"summary": "Ollama 兼容：列出本地模型"}},
            "/api/ps": {"get": {"summary": "Ollama 兼容：查看当前常驻内存模型"}},
            "/api/show": {"post": {"summary": "Ollama 兼容：查询指定模型的架构详情与支持参数"}},
            "/api/chat": {"post": {"summary": "Ollama 兼容：多轮对话（支持 options 自定义采样参数）"}},
            "/api/generate": {"post": {"summary": "Ollama 兼容：单轮补全生成（支持 options 自定义采样参数）"}},
        },
        "x-installed-models": model_ids,
    }


def render_api_docs_html(
    installed_models: list[dict[str, Any]],
    *,
    base_url: str,
    api_key_configured: bool,
    launch_params_fn,
) -> str:
    """生成零外部依赖的离线交互式 HTML 接口文档页（GET /docs）。"""
    clean_base = base_url.rstrip("/")
    gateway_root = clean_base[:-3] if clean_base.endswith("/v1") else clean_base
    specs = [
        build_model_api_spec(
            m,
            base_url=base_url,
            api_key="<YOUR_API_KEY>" if api_key_configured else "",
            launch_params=launch_params_fn(str(m.get("id") or "")),
        )
        for m in installed_models
    ]
    specs_json = _safe_script_json(specs)
    gateway_json = _safe_script_json(gateway_root)
    auth_tip = "已开启 API Key 鉴权（请求头需携带 Authorization: Bearer &lt;API_KEY&gt;）" if api_key_configured else "当前免密访问（仅监听受控地址，也可在 MTools 服务设置中配置 API Key）"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MTools 本地 AI 开放接口文档</title>
<style>
  :root {{
    --bg: #0f1117; --panel: #171b24; --card: #1d2230; --border: #2b3245;
    --text: #e6e9f2; --muted: #9aa3b8; --accent: #6ea8fe; --ok: #4cc38a;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }}
  header {{ padding: 16px 24px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }}
  header h1 {{ margin: 0; font-size: 17px; font-weight: 600; }}
  .meta {{ font-size: 12px; color: var(--muted); }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; background: rgba(110,168,254,.15); color: var(--accent); border: 1px solid rgba(110,168,254,.3); }}
  .layout {{ display: grid; grid-template-columns: 290px 1fr; min-height: calc(100vh - 64px); }}
  aside {{ background: var(--panel); border-right: 1px solid var(--border); padding: 14px; overflow-y: auto; }}
  aside h2 {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin: 6px 0 10px; }}
  .m-btn {{ width: 100%; text-align: left; background: transparent; color: var(--text); border: 1px solid transparent; border-radius: 8px; padding: 9px 10px; cursor: pointer; margin-bottom: 6px; }}
  .m-btn:hover {{ background: rgba(255,255,255,.04); }}
  .m-btn.active {{ background: rgba(110,168,254,.14); border-color: rgba(110,168,254,.45); }}
  .m-title {{ font-size: 13px; font-weight: 600; display: block; word-break: break-all; }}
  .m-sub {{ font-size: 11px; color: var(--muted); margin-top: 3px; display: block; }}
  main {{ padding: 22px 28px; overflow-y: auto; max-width: 1120px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px 18px; margin-bottom: 16px; }}
  .traits {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }}
  .trait {{ background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 5px 10px; font-size: 12px; }}
  .trait span {{ color: var(--muted); margin-right: 6px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; margin-top: 8px; }}
  th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; background: rgba(0,0,0,.18); }}
  code {{ font-family: var(--mono); font-size: 12px; color: #9ec5fe; }}
  pre {{ background: #0b0d12; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; overflow-x: auto; font-family: var(--mono); font-size: 12px; line-height: 1.5; margin: 8px 0 0; color: #dbe2f0; }}
  .req {{ color: #ff8b8b; font-weight: 600; font-size: 11px; }}
  .opt {{ color: var(--muted); font-size: 11px; }}
  .row-between {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
  .copy-btn {{ background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 4px 10px; font-size: 11px; cursor: pointer; }}
  .copy-btn:hover {{ border-color: var(--accent); }}
  @media (max-width: 820px) {{ .layout {{ grid-template-columns: 1fr; }} aside {{ border-right: none; border-bottom: 1px solid var(--border); }} }}
</style>
</head>
<body>
<header>
  <div>
    <h1>MTools 本地 AI 开放接口与模型参数文档</h1>
    <div class="meta">OpenAI Base URL: <code>{html.escape(clean_base)}</code> &nbsp;|&nbsp; Ollama URL: <code>{html.escape(gateway_root)}</code> &nbsp;|&nbsp; OpenAPI: <a href="/openapi.json" style="color:var(--accent)">/openapi.json</a></div>
  </div>
  <div class="meta">{auth_tip}</div>
</header>
<div class="layout">
  <aside>
    <h2>通用发现与自省接口</h2>
    <button class="m-btn active" id="btn-overview" onclick="showOverview()">
      <span class="m-title">网关总览与参数自省说明</span>
      <span class="m-sub">GET /v1/models · GET /v1/models/{{id}}</span>
    </button>
    <h2>当前已安装模型 ({len(specs)})</h2>
    <div id="model-list"></div>
  </aside>
  <main id="content"></main>
</div>
<script>
const SPECS = {specs_json};
const GATEWAY = {gateway_json};
const listEl = document.getElementById('model-list');
const contentEl = document.getElementById('content');

function esc(s) {{
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}
function copyText(btn, txt) {{
  navigator.clipboard.writeText(txt);
  const old = btn.textContent; btn.textContent = '已复制';
  setTimeout(() => btn.textContent = old, 1200);
}}

SPECS.forEach((sp, idx) => {{
  const b = document.createElement('button');
  b.className = 'm-btn';
  b.id = 'btn-m-' + idx;
  b.innerHTML = `<span class="m-title">${{esc(sp.title)}}</span><span class="m-sub">${{esc(sp.capability_label)}} · ${{esc(sp.endpoint)}}</span>`;
  b.onclick = () => showModel(idx);
  listEl.appendChild(b);
}});

function clearActive() {{
  document.querySelectorAll('.m-btn').forEach(el => el.classList.remove('active'));
}}

function showOverview() {{
  clearActive();
  document.getElementById('btn-overview').classList.add('active');
  contentEl.innerHTML = `
    <div class="card">
      <h2 style="margin:0 0 8px;font-size:16px">如何通过程序或网页查询「当前模型支持哪些参数」？</h2>
      <p style="font-size:13px;color:var(--muted);line-height:1.6;margin:0">
        MTools 本地网关支持按每款已安装模型的真实 GGUF 架构头、模态与内嵌音色实时自省参数：
        点击左侧任意已安装模型即可查看该模型的专属参数表与代码示例；外部程序也可直接请求下列标准自省接口动态读取 JSON Schema：
      </p>
      <table>
        <thead><tr><th>方法与路径</th><th>用途说明</th></tr></thead>
        <tbody>
          <tr><td><code>GET /v1/models</code></td><td>列出本机全部已安装模型及其 <code>capability</code>、<code>endpoint</code>、<code>modalities</code> 与参数详情地址</td></tr>
          <tr><td><code>GET /v1/models/{{model_id}}</code></td><td>返回指定模型支持的完整参数表 <code>supported_parameters</code>、GGUF 特征 <code>traits</code> 及 <code>examples</code>（注意将模型 ID 中的 <code>/</code> URL 编码为 <code>%2F</code>，或直接使用 POST <code>/api/show</code>）</td></tr>
          <tr><td><code>POST /api/show</code></td><td>Ollama 兼容模型自省：传入 <code>{{"model": "模型ID或名称"}}</code> 即可返回该模型的完整参数说明与元数据</td></tr>
          <tr><td><code>POST /v1/chat/completions</code></td><td>文本对话 / 视觉理解 / 工具调用（无损透传全部采样与推理字段）</td></tr>
          <tr><td><code>POST /v1/images/generations</code></td><td>AI 绘画生成（开放自定义 <code>width</code>、<code>height</code>、<code>steps</code>、<code>cfg_scale</code>、<code>sampling_method</code>、<code>negative_prompt</code>、<code>seed</code>、<code>init_image</code>、<code>strength</code>）</td></tr>
          <tr><td><code>POST /v1/videos/generations</code></td><td>AI 视频生成（开放自定义 <code>width</code>、<code>height</code>、<code>duration</code>、<code>frames</code>、<code>fps</code>、<code>steps</code>、<code>cfg_scale</code>、<code>init_image</code>）</td></tr>
          <tr><td><code>POST /v1/audio/speech</code></td><td>语音合成与声音克隆（开放 <code>sample_rate</code>、<code>response_format</code> WAV/MP3/FLAC/M4A、<code>speed</code>、<code>voice</code>、<code>language</code>、<code>reference_audio</code>、<code>reference_text</code>）</td></tr>
          <tr><td><code>POST /v1/audio/music</code></td><td>AI 音乐创作（开放 <code>duration</code> 3~180秒、<code>max_tokens</code>、<code>music_tags</code>、<code>sample_rate</code>、<code>channels</code>、<code>response_format</code>）</td></tr>
        </tbody>
      </table>
    </div>
  `;
}}

function showModel(idx) {{
  clearActive();
  document.getElementById('btn-m-' + idx).classList.add('active');
  const sp = SPECS[idx];
  const traitsHtml = sp.traits.map(t => `<div class="trait"><span>${{esc(t.label)}}:</span><strong>${{esc(t.value)}}</strong></div>`).join('');
  const rowsHtml = sp.supported_parameters.map(p => `
    <tr>
      <td><code>${{esc(p.name)}}</code></td>
      <td>${{esc(p.type)}}</td>
      <td>${{p.required ? '<span class="req">必填</span>' : '<span class="opt">选填</span>'}}</td>
      <td><code>${{esc(p.default)}}</code></td>
      <td>${{esc(p.range)}}</td>
      <td>${{esc(p.description)}}</td>
    </tr>
  `).join('');
  const notesHtml = (sp.notes || []).map(n => `<li style="margin-bottom:4px">${{esc(n)}}</li>`).join('');
  contentEl.innerHTML = `
    <div class="card">
      <div class="row-between">
        <div>
          <span class="badge">${{esc(sp.capability_label)}}</span>
          <h2 style="margin:6px 0 2px;font-size:18px">${{esc(sp.title)}}</h2>
          <div class="meta">模型 ID: <code>${{esc(sp.model_id)}}</code> &nbsp;|&nbsp; 参数自省 JSON: <a href="${{esc(sp.inspect_url)}}" target="_blank" style="color:var(--accent)">${{esc(sp.inspect_url)}}</a></div>
        </div>
      </div>
      <div class="traits">${{traitsHtml}}</div>
      ${{notesHtml ? `<ul style="margin:12px 0 0;padding-left:18px;font-size:12px;color:var(--muted)">${{notesHtml}}</ul>` : ''}}
    </div>
    <div class="card">
      <h3 style="margin:0 0 6px;font-size:14px">该模型支持的请求参数 (${{sp.supported_parameters.length}} 项)</h3>
      <table>
        <thead><tr><th>参数名</th><th>类型</th><th>必填</th><th>当前默认/推荐</th><th>取值范围 / 可选项</th><th>说明</th></tr></thead>
        <tbody>${{rowsHtml}}</tbody>
      </table>
    </div>
    <div class="card">
      <div class="row-between"><h3 style="margin:0;font-size:14px">cURL 调用示例</h3><button class="copy-btn" id="cp-curl">复制 cURL</button></div>
      <pre id="pre-curl"></pre>
    </div>
    <div class="card">
      <div class="row-between"><h3 style="margin:0;font-size:14px">Python 调用示例</h3><button class="copy-btn" id="cp-py">复制 Python</button></div>
      <pre id="pre-py"></pre>
    </div>
  `;
  document.getElementById('pre-curl').textContent = sp.examples.curl;
  document.getElementById('pre-py').textContent = sp.examples.python;
  document.getElementById('cp-curl').onclick = function() {{ copyText(this, sp.examples.curl); }};
  document.getElementById('cp-py').onclick = function() {{ copyText(this, sp.examples.python); }};
}}

if (SPECS.length > 0) showModel(0); else showOverview();
</script>
</body>
</html>"""


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


class LocalAiApiServer:
    """全局单例本地 OpenAI + Ollama 双协议开放网关。"""

    _instance: Optional["LocalAiApiServer"] = None
    _inst_lock = threading.Lock()

    DEFAULT_CONFIG: dict[str, Any] = {
        "port": 11435,
        "allow_lan": False,
        "api_key": "",
        "allow_unauthenticated": False,
        "allow_local_paths": False,
        "cors_origins": [],
        "auto_start_server": False,
        "auto_load_model_id": "",
    }

    @classmethod
    def instance(cls, config_service) -> "LocalAiApiServer":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(config_service)
            else:
                cls._instance.config_service = config_service
            return cls._instance

    def __init__(self, config_service) -> None:
        self.config_service = config_service
        self._lock = threading.RLock()
        self._httpd: Optional[_ReusableThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._bound_host: str = "127.0.0.1"
        self._bound_port: int = 0
        self._load_lock = threading.Lock()
        AppLifecycleRegistry.register("local_ai_api_gateway", self.stop, priority=10)

    def get_config(self) -> dict[str, Any]:
        raw = self.config_service.get_config_value("local_ai_api_server", {}) or {}
        cfg = dict(self.DEFAULT_CONFIG)
        if isinstance(raw, dict):
            cfg.update({k: v for k, v in raw.items() if v is not None})
        return cfg

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        cfg.update(updates)
        self.config_service.set_config_value("local_ai_api_server", cfg)
        return cfg

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    @property
    def base_url(self) -> str:
        with self._lock:
            if not self.is_running:
                cfg = self.get_config()
                return f"http://127.0.0.1:{int(cfg.get('port', 11435))}/v1"
            return f"http://127.0.0.1:{self._bound_port}/v1"

    @property
    def docs_url(self) -> str:
        return f"{self.base_url[:-3]}/docs"

    @property
    def lan_base_url(self) -> str:
        with self._lock:
            port = self._bound_port if self.is_running else int(self.get_config().get("port", 11435))
            return f"http://{get_lan_ip()}:{port}/v1"

    def get_model_api_spec(self, model_id: str) -> dict[str, Any]:
        """供应用内弹窗或外部调用按模型 ID 获取动态参数规范。"""
        gguf = GgufModelService.instance(self.config_service)
        eng = LocalAiEngineService.instance(self.config_service)
        installed = gguf.list_installed_models()
        q = (model_id or "").strip().lower()
        chosen = None
        for m in installed:
            if q and q in (
                str(m.get("id") or "").lower(),
                str(m.get("repo_id") or "").lower(),
                str(m.get("title") or "").lower(),
            ):
                chosen = m
                break
        if chosen is None and q:
            for m in installed:
                if q in str(m.get("id") or "").lower() or q in str(m.get("title") or "").lower():
                    chosen = m
                    break
        if chosen is None:
            if q:
                raise KeyError(f"未找到匹配的本地模型: {model_id}")
            if not installed:
                raise KeyError("本机尚未安装任何本地模型")
            chosen = installed[0]
        cfg = self.get_config()
        return build_model_api_spec(
            chosen,
            base_url=self.base_url,
            api_key=str(cfg.get("api_key") or "").strip(),
            launch_params=eng.get_launch_params(str(chosen.get("id") or "")),
        )

    def _media_input_policy(self) -> tuple[bool, list[Path]]:
        cfg = self.get_config()
        allow_local = bool(cfg.get("allow_local_paths", False))
        if not allow_local:
            return False, []
        d_dir = Path(self.config_service.get_data_dir())
        o_dir = Path(self.config_service.get_output_dir())
        return True, [
            o_dir / "ai_studio",
            d_dir / "cache" / "pasted_media",
            d_dir / "cache" / "annotated_refs",
        ]

    def start(self, *, port: Optional[int] = None, allow_lan: Optional[bool] = None) -> str:
        cfg = self.get_config()
        target_port = int(port if port is not None else cfg.get("port", 11435))
        target_lan = bool(allow_lan if allow_lan is not None else cfg.get("allow_lan", False))
        target_host = "0.0.0.0" if target_lan else "127.0.0.1"
        if not bool(cfg.get("allow_unauthenticated", False)) and not str(cfg.get("api_key") or "").strip():
            self.save_config({"api_key": secrets.token_urlsafe(24)})

        with self._lock:
            if self.is_running and self._bound_port == target_port and self._bound_host == target_host:
                return self.base_url
            old_httpd = self._httpd
            old_host = self._bound_host
            old_port = self._bound_port

        outer = self

        class _GatewayHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                pass

            def _send_cors(self) -> None:
                origin = str(self.headers.get("Origin") or "").strip()
                if not origin:
                    return
                allowed = {
                    f"http://127.0.0.1:{outer._bound_port}",
                    f"http://localhost:{outer._bound_port}",
                }
                extra = outer.get_config().get("cors_origins") or []
                if isinstance(extra, list):
                    for item in extra:
                        s = str(item or "").strip().rstrip("/")
                        if s and s != "*":
                            allowed.add(s)
                if origin.rstrip("/") in allowed:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Requested-With")

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._send_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, status: int, html_text: str) -> None:
                body = html_text.encode("utf-8")
                self.send_response(status)
                self._send_cors()
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> bool:
                cfg_now = outer.get_config()
                expected_key = str(cfg_now.get("api_key") or "").strip()
                if not expected_key:
                    if bool(cfg_now.get("allow_unauthenticated", False)):
                        return True
                    self._send_json(401, {"error": {"message": "API key required", "type": "authentication_error"}})
                    return False
                auth = str(self.headers.get("Authorization") or "").strip()
                token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
                if token and hmac.compare_digest(token.encode("utf-8"), expected_key.encode("utf-8")):
                    return True
                self._send_json(401, {"error": {"message": "Invalid API key", "type": "authentication_error"}})
                return False

            def _is_loopback_client(self) -> bool:
                ip = self.client_address[0] if self.client_address else ""
                return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

            def _read_json_body(self) -> dict[str, Any]:
                te = (self.headers.get("Transfer-Encoding") or "").lower()
                if "chunked" in te:
                    buf = bytearray()
                    while True:
                        size_line = self.rfile.readline(65536)
                        if not size_line:
                            raise ValueError("Unexpected EOF in chunked request body")
                        size_str = size_line.split(b";", 1)[0].strip()
                        chunk_size = int(size_str, 16)
                        if chunk_size < 0:
                            raise ValueError("Invalid chunk size")
                        if chunk_size == 0:
                            # Drain optional trailers until blank line
                            while True:
                                trailer = self.rfile.readline(65536)
                                if not trailer or trailer in (b"\r\n", b"\n"):
                                    break
                            break
                        if len(buf) + chunk_size > _MAX_JSON_BODY_BYTES:
                            raise ValueError("Chunked request body exceeds maximum size")
                        data_chunk = self.rfile.read(chunk_size)
                        if len(data_chunk) != chunk_size:
                            raise ValueError("Truncated chunk in request body")
                        buf.extend(data_chunk)
                        crlf = self.rfile.readline(16)
                        if crlf not in (b"\r\n", b"\n"):
                            raise ValueError("Malformed chunk terminator")
                    if not buf:
                        return {}
                    data = json.loads(buf.decode("utf-8", errors="replace"))
                    if not isinstance(data, dict):
                        raise ValueError("JSON body must be an object")
                    return data

                raw_len = (self.headers.get("Content-Length") or "0").strip()
                length = int(raw_len)
                if length < 0 or length > _MAX_JSON_BODY_BYTES:
                    raise ValueError("Invalid or oversized Content-Length")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                return data

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                raw_path = self.path.split("?", 1)[0]
                if raw_path in ("/", "/health"):
                    body = b"MTools Local AI Server is running (API Docs: /docs)"
                    self.send_response(200)
                    self._send_cors()
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                gguf = GgufModelService.instance(outer.config_service)
                eng = LocalAiEngineService.instance(outer.config_service)
                installed = gguf.list_installed_models()

                # 非回环请求且配置了 API Key 时，/docs 与 /openapi.json 同样强制鉴权
                if raw_path in ("/docs", "/v1/docs"):
                    srv_cfg = outer.get_config()
                    has_key = bool(str(srv_cfg.get("api_key") or "").strip())
                    if has_key and not self._is_loopback_client() and not self._check_auth():
                        return
                    html_doc = render_api_docs_html(
                        installed,
                        base_url=outer.base_url,
                        api_key_configured=has_key,
                        launch_params_fn=eng.get_launch_params,
                    )
                    self._send_html(200, html_doc)
                    return

                if raw_path in ("/openapi.json", "/v1/openapi.json"):
                    srv_cfg = outer.get_config()
                    has_key = bool(str(srv_cfg.get("api_key") or "").strip())
                    if has_key and not self._is_loopback_client() and not self._check_auth():
                        return
                    self._send_json(200, build_openapi_schema(installed, base_url=outer.base_url))
                    return

                if not self._check_auth():
                    return

                if raw_path == "/v1/models":
                    now_ts = int(time.time())
                    data = []
                    for m in installed:
                        cap = str(m.get("capability") or "chat")
                        io_mod = resolve_model_io_modalities(m)
                        meta = _enrich_record_gguf_meta(m)
                        enc_id = quote(str(m["id"]), safe="")
                        data.append(
                            {
                                "id": m["id"],
                                "object": "model",
                                "created": now_ts,
                                "owned_by": "mtools-local",
                                "capability": cap,
                                "endpoint": CAPABILITY_ENDPOINTS.get(cap, "/v1/chat/completions"),
                                "modalities": io_mod,
                                "reference_policy": resolve_model_reference_policy(m),
                                "context_length": int(meta.get("context_length") or 0),
                                "spec_endpoint": f"/v1/models/{enc_id}",
                            }
                        )
                    self._send_json(200, {"object": "list", "data": data})
                    return

                if raw_path.startswith("/v1/models/"):
                    req_mid = unquote(raw_path[len("/v1/models/"):]).strip("/")
                    q_low = req_mid.lower()
                    matched = next(
                        (
                            m for m in installed
                            if q_low in (
                                str(m.get("id") or "").lower(),
                                str(m.get("repo_id") or "").lower(),
                                str(m.get("title") or "").lower(),
                            )
                        ),
                        None,
                    )
                    if matched is None:
                        self._send_json(404, {"error": {"message": f"Model not found: {req_mid}"}})
                        return
                    spec = build_model_api_spec(
                        matched,
                        base_url=outer.base_url,
                        api_key="",
                        launch_params=eng.get_launch_params(str(matched["id"])),
                    )
                    self._send_json(
                        200,
                        {
                            "id": matched["id"],
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "mtools-local",
                            **spec,
                        },
                    )
                    return

                if raw_path == "/api/tags":
                    models = [
                        {
                            "name": m["id"],
                            "model": m["id"],
                            "size": int(m.get("size_bytes") or 0),
                            "details": {
                                "format": "gguf",
                                "family": m.get("capability", "chat"),
                                "quantization_level": m.get("quant", "GGUF"),
                            },
                        }
                        for m in installed
                    ]
                    self._send_json(200, {"models": models})
                    return

                if raw_path == "/api/ps":
                    loaded = eng.loaded_model
                    running = []
                    if loaded and eng.is_llama_running:
                        running.append(
                            {
                                "name": loaded["id"],
                                "model": loaded["id"],
                                "size": int(loaded.get("size_bytes") or 0),
                            }
                        )
                    self._send_json(200, {"models": running})
                    return

                self._send_json(404, {"error": {"message": f"Unknown endpoint: {raw_path} (see /docs)"}})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                path = self.path.split("?", 1)[0]
                try:
                    body = self._read_json_body()
                except Exception as exc:
                    self._send_json(400, {"error": {"message": f"Invalid JSON body: {exc}"}})
                    return

                try:
                    if path in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings"):
                        outer._handle_openai_llama_proxy(self, path, body)
                    elif path in ("/v1/images/generations", "/v1/images/edits"):
                        outer._handle_openai_image_gen(self, body)
                    elif path == "/v1/videos/generations":
                        outer._handle_openai_video_gen(self, body)
                    elif path in ("/v1/audio/speech", "/v1/audio/music", "/v1/audio/generations"):
                        outer._handle_openai_audio_gen(self, path, body)
                    elif path == "/api/show":
                        outer._handle_ollama_show(self, body)
                    elif path in ("/api/chat", "/api/generate"):
                        outer._handle_ollama_chat_or_gen(self, path, body)
                    else:
                        self._send_json(404, {"error": {"message": f"Unknown endpoint: {path} (see /docs)"}})
                except KeyError as ke:
                    self._send_json(404, {"error": {"message": str(ke), "type": "model_not_found"}})
                except ValueError as ve:
                    self._send_json(400, {"error": {"message": str(ve), "type": "invalid_request_error"}})
                except Exception as exc:
                    self._send_json(500, {"error": {"message": str(exc), "type": "local_engine_error"}})

        # 先尝试绑定新套接字，失败时保留现有监听；仅当同端口切换绑定地址时才在锁外先释放旧套接字
        same_port_diff_host = old_httpd is not None and old_port == target_port and old_host != target_host and target_port != 0
        if same_port_diff_host:
            self.stop()
            old_httpd = None
        try:
            new_httpd = _ReusableThreadingHTTPServer((target_host, target_port), _GatewayHandler)
        except Exception:
            if same_port_diff_host:
                try:
                    restore_httpd = _ReusableThreadingHTTPServer((old_host, old_port), _GatewayHandler)
                    with self._lock:
                        self._httpd = restore_httpd
                        self._bound_host = old_host
                        self._bound_port = int(restore_httpd.server_address[1])
                        rt = threading.Thread(target=restore_httpd.serve_forever, daemon=True, name="mtools-local-ai-api")
                        rt.start()
                        self._thread = rt
                except Exception:
                    pass
            raise

        with self._lock:
            prev_httpd = self._httpd
            self._httpd = new_httpd
            self._bound_host = target_host
            self._bound_port = int(new_httpd.server_address[1])
            t = threading.Thread(target=new_httpd.serve_forever, daemon=True, name="mtools-local-ai-api")
            t.start()
            self._thread = t
            new_base = self.base_url

        if prev_httpd is not None:
            try:
                prev_httpd.shutdown()
                prev_httpd.server_close()
            except Exception:
                pass
        return new_base

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            self._httpd = None
            self._thread = None
            self._bound_port = 0
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

    # ── 按请求自动匹配并唤醒已安装模型 ──

    def _resolve_and_ensure_model(
        self,
        requested_model: str,
        *,
        allowed_caps: tuple[str, ...] = ("chat", "vision", "svg"),
        start_llama: bool = True,
    ) -> dict[str, Any]:
        gguf = GgufModelService.instance(self.config_service)
        eng = LocalAiEngineService.instance(self.config_service)
        installed = [m for m in gguf.list_installed_models() if str(m.get("capability") or "chat") in allowed_caps]
        if not installed:
            raise RuntimeError(f"本机尚未安装支持 {allowed_caps} 的本地模型，请先在 MTools「模型广场」下载")

        q = (requested_model or "").strip().lower()
        chosen: Optional[dict[str, Any]] = None
        if q:
            for m in installed:
                if q in (
                    str(m.get("id") or "").lower(),
                    str(m.get("repo_id") or "").lower(),
                    str(m.get("title") or "").lower(),
                ):
                    chosen = m
                    break
            if chosen is None:
                for m in installed:
                    if q in str(m.get("id") or "").lower() or q in str(m.get("title") or "").lower():
                        chosen = m
                        break

        if chosen is None:
            if q:
                raise KeyError(f"未找到匹配的本地模型: {requested_model}")
            loaded = eng.loaded_model
            if loaded and str(loaded.get("capability") or "chat") in allowed_caps:
                chosen = loaded
            else:
                sel_id = str(self.config_service.get_config_value("local_ai_selected_model_id", "") or "")
                chosen = next((m for m in installed if m["id"] == sel_id), installed[0])

        if start_llama:
            with self._load_lock:
                eng.load_model(chosen)
        return chosen

    @contextmanager
    def _ensure_and_acquire_model_request(
        self,
        requested_model: str,
        *,
        allowed_caps: tuple[str, ...] = ("chat", "vision", "svg"),
    ):
        """在 _load_lock 内原子完成模型挂载与 model_request 占位（遇切换竞态自动重试一次）。"""
        eng = LocalAiEngineService.instance(self.config_service)
        last_err: Optional[Exception] = None
        for _attempt in range(2):
            with self._load_lock:
                rec = self._resolve_and_ensure_model(requested_model, allowed_caps=allowed_caps, start_llama=False)
                eng.load_model(rec)
                try:
                    cm = eng.model_request(rec["id"])
                    base = cm.__enter__()
                except RuntimeError as exc:
                    last_err = exc
                    continue
            try:
                yield rec, base
            except BaseException as exc:
                if not cm.__exit__(type(exc), exc, exc.__traceback__):
                    raise
                return
            else:
                cm.__exit__(None, None, None)
                return
        raise last_err or RuntimeError("模型已切换，请重新请求")

    def _handle_openai_llama_proxy(self, handler, path: str, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        # 如请求携带 keep_alive=0，回答完毕后立即卸载释放内存
        keep_alive = body.get("keep_alive")
        is_stream = bool(body.get("stream", False)) and path != "/v1/embeddings"
        rec_id = ""

        try:
            inf_timeout_s = eng.get_inference_timeout_s()
            read_timeout: Optional[float] = inf_timeout_s if inf_timeout_s > 0 else None
            timeout = httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=5.0)
            with self._ensure_and_acquire_model_request(
                str(body.get("model") or ""), allowed_caps=("chat", "vision", "svg")
            ) as (rec, base), httpx.Client(timeout=timeout, trust_env=False) as client:
                rec_id = rec["id"]
                upstream_url = f"{base}{path[3:]}"
                if is_stream:
                    with client.stream("POST", upstream_url, json=body) as resp:
                        handler.send_response(resp.status_code)
                        handler._send_cors()
                        handler.send_header("Content-Type", resp.headers.get("content-type", "text/event-stream; charset=utf-8"))
                        handler.send_header("Cache-Control", "no-cache")
                        handler.send_header("Connection", "close")
                        handler.end_headers()
                        for chunk in resp.iter_bytes():
                            if chunk:
                                handler.wfile.write(chunk)
                                handler.wfile.flush()
                        handler.close_connection = True
                else:
                    resp = client.post(upstream_url, json=body)
                    raw_out = resp.content
                    handler.send_response(resp.status_code)
                    handler._send_cors()
                    handler.send_header("Content-Type", resp.headers.get("content-type", "application/json"))
                    handler.send_header("Content-Length", str(len(raw_out)))
                    handler.end_headers()
                    handler.wfile.write(raw_out)
        finally:
            if rec_id and _is_zero_keep_alive(keep_alive):
                eng.unload_model(force=False, expected_id=rec_id)

    def _handle_openai_image_gen(self, handler, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("image_gen",), start_llama=False)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            handler._send_json(400, {"error": {"message": "prompt is required"}})
            return

        raw_init = str(body.get("init_image") or (body.get("image") if isinstance(body.get("image"), str) else "") or "").strip()
        raw_refs = body.get("ref_images") or (body.get("image") if isinstance(body.get("image"), list) else None)
        has_img_ref = bool(raw_init or raw_refs)

        size_str = str(body.get("size") or "").strip().lower()
        if size_str in ("auto", "adaptive", "match", "match_source", "source") or (
            not size_str and body.get("width") is None and body.get("height") is None and has_img_ref
        ):
            w, h = 0, 0
        else:
            w, h = 768, 768
            if "x" in size_str:
                try:
                    w, h = [int(x) for x in size_str.split("x", 1)]
                except Exception:
                    w, h = 768, 768
            if body.get("width") is not None:
                w = int(body["width"])
            if body.get("height") is not None:
                h = int(body["height"])

        raw_steps = body.get("steps") if body.get("steps") is not None else body.get("num_inference_steps")
        steps = int(raw_steps) if raw_steps is not None else 8
        raw_cfg = body.get("cfg_scale") if body.get("cfg_scale") is not None else body.get("guidance_scale")
        cfg_val = float(raw_cfg) if raw_cfg is not None else None
        seed = int(body.get("seed") if body.get("seed") is not None else -1)
        neg_prompt = str(body.get("negative_prompt") or "")
        sampler = str(body.get("sampling_method") or body.get("sampler") or "")
        strength = float(body.get("strength") if body.get("strength") is not None else 0.72)

        allow_local, allowed_roots = self._media_input_policy()
        init_path, tmp_cleanup = _decode_media_input_to_path(
            raw_init, default_suffix=".png", allow_local_paths=allow_local, allowed_roots=allowed_roots
        )
        try:
            ref_paths, ref_cleanups = _decode_media_list_to_paths(
                raw_refs, default_suffix=".png", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
        except Exception:
            if tmp_cleanup is not None:
                tmp_cleanup.unlink(missing_ok=True)
            raise
        try:
            res = eng.generate_image(
                rec,
                prompt,
                negative_prompt=neg_prompt,
                width=w,
                height=h,
                steps=steps,
                cfg_scale=cfg_val,
                seed=seed,
                sampling_method=sampler,
                init_image=init_path,
                ref_images=ref_paths or None,
                strength=strength,
            )
        finally:
            if tmp_cleanup is not None:
                tmp_cleanup.unlink(missing_ok=True)
            for c in ref_cleanups:
                c.unlink(missing_ok=True)

        resp_fmt = str(body.get("response_format") or "b64_json").lower()
        item: dict[str, Any] = {
            "local_path": res["image_path"],
            "width": res["width"],
            "height": res["height"],
            "steps": res["steps"],
            "seed": res["seed"],
        }
        if resp_fmt == "b64_json":
            img_bytes = Path(res["image_path"]).read_bytes()
            item["b64_json"] = base64.b64encode(img_bytes).decode("ascii")
        handler._send_json(200, {"created": int(time.time()), "model": rec["id"], "data": [item]})

    def _handle_openai_video_gen(self, handler, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=("video_gen",), start_llama=False)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            handler._send_json(400, {"error": {"message": "prompt is required"}})
            return

        raw_img_field = body.get("image")
        raw_init = str(body.get("init_image") or (raw_img_field if isinstance(raw_img_field, str) else "") or "").strip()
        raw_ref_imgs = body.get("ref_images") if body.get("ref_images") is not None else (raw_img_field if isinstance(raw_img_field, list) else None)
        raw_end = str(body.get("end_image") or "").strip()
        raw_drv_aud = str(body.get("driving_audio") or body.get("audio") or "").strip()
        raw_ctrl_vid = str(body.get("control_video") or "").strip()
        has_vid_visual_ref = bool(raw_init or raw_end or raw_ctrl_vid or raw_ref_imgs or body.get("ref_videos"))

        size_str = str(body.get("size") or "").strip().lower()
        strict_vid_src = size_str in ("match", "match_source", "source")
        if size_str in ("auto", "adaptive", "match", "match_source", "source") or (
            not size_str and body.get("width") is None and body.get("height") is None and has_vid_visual_ref
        ):
            w, h = 0, 0
        else:
            w, h = 480, 272
            if "x" in size_str:
                try:
                    w, h = [int(x) for x in size_str.split("x", 1)]
                except Exception:
                    w, h = 480, 272
            if body.get("width") is not None:
                w = int(body["width"])
            if body.get("height") is not None:
                h = int(body["height"])

        raw_dur = body.get("duration") if body.get("duration") is not None else body.get("duration_seconds")
        if isinstance(raw_dur, str) and raw_dur.strip().lower() in ("auto", "adaptive"):
            duration_sec = 0.0
            frames = 0
        else:
            duration_sec = float(raw_dur or 0.0)
            has_time_ref = bool(raw_ctrl_vid or raw_drv_aud or body.get("ref_videos") or body.get("ref_audios"))
            raw_frames = body.get("frames") if body.get("frames") is not None else body.get("video_frames")
            if raw_frames is not None:
                frames = int(raw_frames)
            elif duration_sec > 0 or has_time_ref:
                frames = 0
            else:
                frames = 17
        raw_fps = body.get("fps")
        fps = int(raw_fps) if raw_fps is not None else 0
        raw_steps = body.get("steps") if body.get("steps") is not None else body.get("num_inference_steps")
        steps = int(raw_steps) if raw_steps is not None else 10
        raw_cfg = body.get("cfg_scale") if body.get("cfg_scale") is not None else body.get("guidance_scale")
        cfg_val = float(raw_cfg) if raw_cfg is not None else 0.0
        seed = int(body.get("seed") if body.get("seed") is not None else -1)
        neg_prompt = str(body.get("negative_prompt") or "")
        sampler = str(body.get("sampling_method") or body.get("sampler") or "")

        allow_local, allowed_roots = self._media_input_policy()
        all_cleanups: list[Path] = []
        try:
            init_path, tmp_init = _decode_media_input_to_path(
                raw_init, default_suffix=".png", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            if tmp_init:
                all_cleanups.append(tmp_init)
            end_path, tmp_end = _decode_media_input_to_path(
                raw_end, default_suffix=".png", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            if tmp_end:
                all_cleanups.append(tmp_end)
            drv_path, tmp_drv = _decode_media_input_to_path(
                raw_drv_aud, default_suffix=".wav", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            if tmp_drv:
                all_cleanups.append(tmp_drv)
            ctrl_path, tmp_ctrl = _decode_media_input_to_path(
                raw_ctrl_vid, default_suffix=".mp4", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            if tmp_ctrl:
                all_cleanups.append(tmp_ctrl)
            ref_imgs, c_imgs = _decode_media_list_to_paths(
                raw_ref_imgs, default_suffix=".png", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            all_cleanups.extend(c_imgs)
            ref_vids, c_vids = _decode_media_list_to_paths(
                body.get("ref_videos"), default_suffix=".mp4", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            all_cleanups.extend(c_vids)
            ref_auds, c_auds = _decode_media_list_to_paths(
                body.get("ref_audios"), default_suffix=".wav", allow_local_paths=allow_local, allowed_roots=allowed_roots
            )
            all_cleanups.extend(c_auds)
            res = eng.generate_video(
                rec,
                prompt,
                negative_prompt=neg_prompt,
                width=w,
                height=h,
                duration_seconds=duration_sec,
                video_frames=frames,
                fps=fps,
                steps=steps,
                cfg_scale=cfg_val,
                seed=seed,
                sampling_method=sampler,
                init_image=init_path,
                end_image=end_path,
                ref_images=ref_imgs or None,
                ref_videos=ref_vids or None,
                ref_audios=ref_auds or None,
                driving_audio=drv_path,
                control_video=ctrl_path,
                strict_source_size=strict_vid_src,
            )
        finally:
            for c in all_cleanups:
                c.unlink(missing_ok=True)

        resp_fmt = str(body.get("response_format") or "path").lower()
        item: dict[str, Any] = {
            "local_path": res["video_path"],
            "width": res.get("width"),
            "height": res.get("height"),
            "duration_s": res.get("duration_s"),
            "frames": res.get("frames"),
            "fps": res.get("fps"),
            "seed": res.get("seed"),
        }
        if resp_fmt == "b64_json":
            vid_bytes = Path(res["video_path"]).read_bytes()
            item["b64_json"] = base64.b64encode(vid_bytes).decode("ascii")
        handler._send_json(200, {"created": int(time.time()), "model": rec["id"], "data": [item]})

    def _handle_openai_audio_gen(self, handler, path: str, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        preferred_caps = ("music_gen", "tts") if "music" in path else ("tts", "music_gen")
        rec = self._resolve_and_ensure_model(str(body.get("model") or ""), allowed_caps=preferred_caps, start_llama=False)
        text = str(body.get("input") or body.get("prompt") or "").strip()
        if not text:
            handler._send_json(400, {"error": {"message": "input or prompt text is required"}})
            return

        voice = str(body.get("voice") or "")
        lang = str(body.get("language") or body.get("lang") or "")
        raw_ref_audio = str(body.get("reference_audio") or body.get("speaker_file") or "").strip()
        ref_text = str(body.get("reference_text") or body.get("speaker_text") or "").strip()
        music_tags = str(body.get("music_tags") or body.get("tags") or "").strip()
        audio_fmt = str(body.get("response_format") or body.get("audio_format") or body.get("format") or "wav").strip().lower()
        if audio_fmt == "json":
            audio_fmt = "wav"
            return_json = True
        else:
            return_json = bool(body.get("return_json", False))

        raw_sr = body.get("sample_rate") if body.get("sample_rate") is not None else body.get("target_sample_rate")
        target_sr = int(raw_sr) if raw_sr is not None else 0
        raw_ch = body.get("channels")
        channels = int(raw_ch) if raw_ch is not None else 0
        speed = float(body.get("speed") if body.get("speed") is not None else 1.0)
        raw_dur = body.get("duration") if body.get("duration") is not None else body.get("duration_seconds")
        duration_sec = float(raw_dur) if raw_dur is not None else 0.0
        raw_mt = body.get("max_tokens")
        max_tokens = int(raw_mt) if raw_mt is not None else 0
        temp = float(body["temperature"]) if body.get("temperature") is not None else None
        top_p = float(body["top_p"]) if body.get("top_p") is not None else None
        top_k = int(body["top_k"]) if body.get("top_k") is not None else None
        rep_pen = float(body["repeat_penalty"]) if body.get("repeat_penalty") is not None else None
        seed = int(body.get("seed") if body.get("seed") is not None else -1)

        allow_local, allowed_roots = self._media_input_policy()
        ref_path, tmp_cleanup = _decode_media_input_to_path(
            raw_ref_audio, default_suffix=".wav", allow_local_paths=allow_local, allowed_roots=allowed_roots
        )
        try:
            res = eng.generate_audio(
                rec,
                text,
                voice=voice,
                lang=lang,
                speaker_file=ref_path,
                speaker_text=ref_text,
                music_tags=music_tags,
                max_tokens=max_tokens,
                duration_seconds=duration_sec,
                target_sample_rate=target_sr,
                audio_format=audio_fmt,
                channels=channels,
                speed=speed,
                temperature=temp,
                top_p=top_p,
                top_k=top_k,
                repeat_penalty=rep_pen,
                seed=seed,
            )
        finally:
            if tmp_cleanup is not None:
                tmp_cleanup.unlink(missing_ok=True)

        out_file = Path(res["audio_path"])
        out_fmt = str(res.get("format") or audio_fmt or "wav").lower()
        if return_json:
            payload: dict[str, Any] = {
                "created": int(time.time()),
                "model": rec["id"],
                "local_path": str(out_file),
                "format": out_fmt,
                "sample_rate": res.get("sample_rate"),
                "channels": res.get("channels"),
                "duration_s": res.get("duration_s"),
                "speed": res.get("speed"),
                "cloned": res.get("cloned"),
            }
            if body.get("include_b64"):
                payload["b64_json"] = base64.b64encode(out_file.read_bytes()).decode("ascii")
            handler._send_json(200, payload)
            return

        aud_bytes = out_file.read_bytes()
        mime_type = AUDIO_MIME_MAP.get(out_fmt, "application/octet-stream")
        handler.send_response(200)
        handler._send_cors()
        handler.send_header("Content-Type", mime_type)
        handler.send_header("Content-Length", str(len(aud_bytes)))
        handler.send_header("X-Local-Audio-Path", quote(str(out_file), safe="/:\\"))
        handler.send_header("X-Sample-Rate", str(res.get("sample_rate", "")))
        handler.send_header("X-Audio-Channels", str(res.get("channels", "")))
        handler.send_header("X-Audio-Duration", str(res.get("duration_s", "")))
        handler.end_headers()
        handler.wfile.write(aud_bytes)

    def _handle_ollama_show(self, handler, body: dict[str, Any]) -> None:
        req_name = str(body.get("model") or body.get("name") or "").strip()
        try:
            spec = self.get_model_api_spec(req_name)
        except KeyError as exc:
            handler._send_json(404, {"error": str(exc)})
            return
        handler._send_json(
            200,
            {
                "model": spec["model_id"],
                "details": {
                    "format": "gguf",
                    "family": spec["capability"],
                    "capability_label": spec["capability_label"],
                    "endpoint": spec["endpoint"],
                    "modalities": spec["modalities"],
                },
                "traits": spec["traits"],
                "supported_parameters": spec["supported_parameters"],
                "examples": spec["examples"],
            },
        )

    def _handle_ollama_chat_or_gen(self, handler, path: str, body: dict[str, Any]) -> None:
        eng = LocalAiEngineService.instance(self.config_service)
        from services._local_ai_engine.ollama_adapter import ollama_request, ollama_response

        endpoint, wire = ollama_request(path, body)
        timeout = httpx.Timeout(connect=5.0, read=eng.get_inference_timeout_s() or None, write=30.0, pool=5.0)
        rec_id = ""

        def _safe_error_payload(resp) -> dict[str, Any]:
            try:
                parsed = resp.json()
                return parsed if isinstance(parsed, dict) else {"error": parsed}
            except Exception:
                return {"error": {"message": (resp.text or "")[:400] or f"HTTP {resp.status_code}"}}

        def _finalize_tool_calls(acc: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
            finalized: list[dict[str, Any]] = []
            for idx in sorted(acc):
                slot = acc[idx]
                fn = dict(slot["function"])
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                        fn["arguments"] = parsed_args
                    except ValueError:
                        pass
                item = dict(slot)
                item["function"] = fn
                finalized.append(item)
            return finalized

        def _attach_tool_calls(packet: dict[str, Any], tool_calls: list[dict[str, Any]]) -> None:
            if path == "/api/generate":
                packet["tool_calls"] = tool_calls
            else:
                msg = packet.setdefault("message", {"role": "assistant", "content": ""})
                msg["tool_calls"] = tool_calls

        try:
            with self._ensure_and_acquire_model_request(
                str(body.get("model") or ""), allowed_caps=("chat", "vision", "svg")
            ) as (rec, base), httpx.Client(timeout=timeout, trust_env=False) as client:
                rec_id = rec["id"]
                url = base + endpoint
                if not wire.get("stream"):
                    response = client.post(url, json=wire)
                    if response.is_error:
                        handler._send_json(response.status_code, _safe_error_payload(response))
                    else:
                        data = response.json()
                        handler._send_json(200, ollama_response(path, rec_id, data, stream=False))
                    return
                with client.stream("POST", url, json=wire) as response:
                    if response.is_error:
                        response.read()
                        handler._send_json(response.status_code, _safe_error_payload(response))
                        return
                    handler.send_response(200)
                    handler._send_cors()
                    handler.send_header("Content-Type", "application/x-ndjson")
                    handler.send_header("Connection", "close")
                    handler.end_headers()
                    handler.close_connection = True
                    tc_acc: dict[int, dict[str, Any]] = {}
                    tc_emitted = False
                    for line in response.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        data = json.loads(raw)
                        if data.get("error"):
                            packet = {"error": data["error"]}
                            handler.wfile.write((json.dumps(packet, ensure_ascii=False) + "\n").encode("utf-8"))
                            handler.wfile.flush()
                            continue
                        choices = data.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0]
                        delta = choice.get("delta") or {}
                        reason = choice.get("finish_reason")
                        tc_deltas = delta.get("tool_calls") or []
                        for tc_d in tc_deltas:
                            if not isinstance(tc_d, dict):
                                continue
                            idx = int(tc_d.get("index") or 0)
                            slot = tc_acc.setdefault(
                                idx,
                                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                            )
                            if tc_d.get("id"):
                                slot["id"] = str(tc_d["id"])
                            if tc_d.get("type"):
                                slot["type"] = str(tc_d["type"])
                            fn_d = tc_d.get("function") or {}
                            if fn_d.get("name"):
                                slot["function"]["name"] += str(fn_d["name"])
                            if fn_d.get("arguments") is not None:
                                slot["function"]["arguments"] += (
                                    fn_d["arguments"]
                                    if isinstance(fn_d["arguments"], str)
                                    else json.dumps(fn_d["arguments"], ensure_ascii=False)
                                )
                        # 流中仅累积 tool_calls 分片，在 finish_reason 时统一输出完整已解析 arguments 的 tool_calls
                        if tc_deltas and not reason and not (delta.get("content") or delta.get("reasoning_content") or choice.get("text")):
                            continue
                        cleaned_data = data
                        if tc_deltas:
                            cleaned_choice = dict(choice)
                            cleaned_delta = dict(delta)
                            cleaned_delta.pop("tool_calls", None)
                            cleaned_choice["delta"] = cleaned_delta
                            cleaned_data = dict(data, choices=[cleaned_choice, *choices[1:]])
                        packet = ollama_response(path, rec_id, cleaned_data, stream=True)
                        if reason and tc_acc and not tc_emitted:
                            _attach_tool_calls(packet, _finalize_tool_calls(tc_acc))
                            tc_emitted = True
                        handler.wfile.write((json.dumps(packet, ensure_ascii=False) + "\n").encode("utf-8"))
                        handler.wfile.flush()
                    if tc_acc and not tc_emitted:
                        final_pkt: dict[str, Any] = {
                            "model": rec_id,
                            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "done": True,
                            "done_reason": "tool_calls",
                        }
                        if path == "/api/generate":
                            final_pkt["response"] = ""
                        else:
                            final_pkt["message"] = {"role": "assistant", "content": ""}
                        _attach_tool_calls(final_pkt, _finalize_tool_calls(tc_acc))
                        handler.wfile.write((json.dumps(final_pkt, ensure_ascii=False) + "\n").encode("utf-8"))
                        handler.wfile.flush()
        finally:
            if rec_id and _is_zero_keep_alive(body.get("keep_alive")):
                eng.unload_model(force=False, expected_id=rec_id)


def run_local_ai_startup_hooks(config_service) -> None:
    """应用启动完成后在后台异步执行：按配置自启开放 API 网关与预热常驻模型，零阻塞主界面。"""
    def _worker() -> None:
        time.sleep(0.8)
        try:
            srv = LocalAiApiServer.instance(config_service)
            cfg = srv.get_config()
            if cfg.get("auto_start_server"):
                srv.start()
            auto_model_id = str(cfg.get("auto_load_model_id") or "").strip()
            if auto_model_id:
                gguf = GgufModelService.instance(config_service)
                rec = gguf.get_installed_model(auto_model_id)
                if rec and rec.get("capability") in ("chat", "vision", "svg"):
                    LocalAiEngineService.instance(config_service).load_model(rec)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True, name="local-ai-startup-hooks").start()
