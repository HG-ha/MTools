# -*- coding: utf-8 -*-
"""官方实时同步 GGUF 模型市场、量化档位与多模态 mmproj 动态解析、硬件适配评估与断点续传管理服务。

核心特性：
1. 零人工维护实时流：直接对接 ModelScope 公开接口（国内满速免登录）与 HuggingFace GGUF 趋势接口，自动聚合最新发布的
   对话推理、多模态看图/OCR、文生图 (Z-Image/FLUX/SD) 与矢量 SVG 模型，带本地磁盘缓存离线兜底。
2. 智能文件树解析：点击任意官方仓库实时解析 .gguf 文件树，自动合并分卷模型 (-00001-of-0000N)、优先排序推荐量化档位
   (Q4_K_M / IQ4_XS / Q8_0)，并自动配对多模态视觉投影头 (mmproj-*.gguf)。
3. HTTP Range 断点续传与零拷贝导入：大文件下载支持中途暂停/断网续传 (.part)，支持直接挂载本地或 LM Studio 已有 .gguf，
   并支持检测上游仓库同名量化文件的修复更新。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import platform
import re
import shutil
from stat import S_ISREG as stat_is_reg
import struct
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx
import psutil

from utils.lifecycle import AppLifecycleRegistry


TRUSTED_GGUF_ORGS = {
    "ggml-org",
    "qwen",
    "openbmb",
    "liquidai",
    "paddlepaddle",
    "unsloth",
    "bartowski",
    "prism-ml",
    "leejet",
    "gguf-org",
    "ista-daslab",
    "zai-org",
    "deepseek-ai",
    "google",
    "allenai",
    "ibm-granite",
}

# 离线首屏兜底种子（联网同步后自动与实时官方热榜合并去重，附真实核验过的推荐档字节数）
OFFICIAL_SEED_REPOS: list[dict[str, Any]] = [
    {
        "repo_id": "OpenBMB/MiniCPM5-2B-GGUF",
        "source": "modelscope",
        "title": "MiniCPM 5 轻量全能助手",
        "org": "OpenBMB",
        "capability": "chat",
        "downloads": 789000,
        "rec_bytes": 1561318368,
        "summary": "体积小巧、响应极快，适合日常问答、中英翻译、文案润色与代码编写",
    },
    {
        "repo_id": "unsloth/Qwen3.5-4B-GGUF",
        "source": "modelscope",
        "title": "通义千问 3.5 (4B 均衡版)",
        "org": "unsloth",
        "capability": "chat",
        "downloads": 128786,
        "rec_bytes": 2740000000,
        "summary": "8GB~16GB 电脑甜点级主力模型，逻辑推理、中文写作与翻译表现扎实",
    },
    {
        "repo_id": "unsloth/gemma-4-E4B-it-GGUF",
        "source": "modelscope",
        "title": "Gemma 4 多模态助手 (4B)",
        "org": "unsloth",
        "capability": "vision",
        "downloads": 60302,
        "rec_bytes": 3350000000,
        "summary": "新一代轻量多模态模型，兼顾高质量多语言对话与发图识别问答",
    },
    {
        "repo_id": "unsloth/Qwen3.5-9B-GGUF",
        "source": "modelscope",
        "title": "通义千问 3.5 (9B 进阶版)",
        "org": "unsloth",
        "capability": "chat",
        "downloads": 299856,
        "rec_bytes": 5850000000,
        "summary": "16GB+ 内存电脑优选进阶模型，复杂指令遵循、长文总结与编程能力出色",
    },
    {
        "repo_id": "PaddlePaddle/PaddleOCR-VL-1.8-GGUF",
        "source": "huggingface",
        "title": "PaddleOCR 智能文档识图",
        "org": "PaddlePaddle",
        "capability": "vision",
        "downloads": 24000,
        "rec_bytes": 1817539296,
        "summary": "专为办公打造，离线把复杂表格、扫描件、票据与公式整理成清晰文档",
    },
    {
        "repo_id": "prism-ml/Ternary-Bonsai-2-2B-gguf",
        "source": "huggingface",
        "title": "Bonsai 2 超轻量看图助手",
        "org": "prism-ml",
        "capability": "vision",
        "downloads": 2138000,
        "rec_bytes": 1188685824,
        "summary": "约 1.1 GB 即可看懂照片与截图内容，老电脑与轻薄本也能轻松运行",
    },
    {
        "repo_id": "Green-Sky/SD-Turbo-GGUF",
        "source": "huggingface",
        "title": "SD-Turbo 极速高清 AI 绘画",
        "org": "Green-Sky",
        "capability": "image_gen",
        "downloads": 29528,
        "rec_bytes": 2023700000,
        "summary": "高精度单文件即下即用，4 步数秒内快速生成风景、插画、静物与创意概念图",
    },
    {
        "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
        "source": "huggingface",
        "title": "Z-Image 高清中文 AI 绘画",
        "org": "wbruna",
        "capability": "image_gen",
        "downloads": 165000,
        "rec_bytes": 7912400000,
        "summary": "原生理解中文长句描述，自动打包配套视觉解码与文本编码组件",
    },
    {
        "repo_id": "ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF",
        "source": "huggingface",
        "title": "通义千问 3 语音合成与克隆",
        "org": "ggml-org",
        "capability": "tts",
        "downloads": 62275,
        "rec_bytes": 1482400000,
        "summary": "支持中英日等 10 种语言自然配音，上传几秒参考人声即可零样本克隆音色",
    },
    {
        "repo_id": "ggml-org/chatterbox-GGUF",
        "source": "huggingface",
        "title": "Chatterbox 多语种声音克隆",
        "org": "ggml-org",
        "capability": "tts",
        "downloads": 28400,
        "rec_bytes": 1153700000,
        "summary": "支持 23 国语言高表现力语音生成，自带预置音色并支持上传音频克隆声音",
    },
    {
        "repo_id": "ggml-org/Kokoro-82M-GGUF",
        "source": "huggingface",
        "title": "Kokoro 超轻量极速语音合成",
        "org": "ggml-org",
        "capability": "tts",
        "downloads": 7463,
        "rec_bytes": 270300000,
        "summary": "仅 270 MB 体积，毫秒级生成自然流畅英文播客与旁白配音",
    },
    {
        "repo_id": "calcuis/wan-1.3b-gguf",
        "source": "huggingface",
        "title": "通义万相 Wan2.1 本地视频生成",
        "org": "calcuis",
        "capability": "video_gen",
        "downloads": 29633,
        "rec_bytes": 4943000000,
        "summary": "输入文字或首帧图片离线生成动态短视频，自动配齐视频解码与编码组件",
    },
    {
        "repo_id": "ggml-org/YuE2-3B-GGUF",
        "source": "huggingface",
        "title": "YuE 2 词曲编唱音乐大模型",
        "org": "ggml-org",
        "capability": "music_gen",
        "downloads": 232107,
        "rec_bytes": 5413000000,
        "summary": "输入曲风描述与歌词，离线合成 48kHz 立体声人声演唱与乐器伴奏完整歌曲",
    },
    {
        "repo_id": "ggml-org/MiniMax-Music3-GGUF",
        "source": "huggingface",
        "title": "MiniMax Music 3 旗舰编曲大模型",
        "org": "ggml-org",
        "capability": "music_gen",
        "downloads": 417988,
        "rec_bytes": 15768800000,
        "summary": "大参数词曲编唱旗舰模型，适合 24GB+ 大内存设备生成细腻伴奏与人声",
    },
    {
        "repo_id": "markldn/Unlimited-SVG-GGUF",
        "source": "huggingface",
        "title": "Unlimited-SVG 图转矢量",
        "org": "markldn",
        "capability": "svg",
        "has_mmproj": True,
        "downloads": 26300,
        "rec_bytes": 3951234080,
        "summary": "上传图片、图标、线稿或截图，离线精准重绘为可编辑的 SVG 矢量图",
    },
    {
        "repo_id": "unsloth/Qwen4-35B-A3B-GGUF",
        "source": "modelscope",
        "title": "通义千问 4 旗舰版 (35B 大内存专享)",
        "org": "unsloth",
        "capability": "vision",
        "downloads": 600440,
        "rec_bytes": 35180000000,
        "summary": "面向 36GB+ 大内存工作站的全能多模态思考旗舰，兼顾看图与深度推理",
    },
]

_SHARD_RE = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
_QUANT_PATTERNS: list[tuple[str, int, str]] = [
    ("Q4_K_M", 100, "推荐均衡"),
    ("Q4_K_S", 94, "轻量均衡"),
    ("IQ4_XS", 92, "高压缩省显存"),
    ("IQ4_NL", 91, "4-bit 均衡"),
    ("Q5_K_M", 90, "进阶高质"),
    ("Q5_K_S", 86, "进阶均衡"),
    ("Q6_K", 82, "准无损高精"),
    ("Q8_0", 80, "8-bit 高精度"),
    ("Q4_0", 76, "经典 4-bit"),
    ("Q3_K_M", 70, "极限小体积"),
    ("IQ3_M", 68, "极限省内存"),
    ("PQ2_0", 75, "三值超紧凑"),
    ("PTQ1_0", 74, "1.58-bit 极速"),
    ("Q2_K", 55, "超低体积"),
    ("FP16", 45, "半精度原模"),
    ("BF16", 44, "BF16 原模"),
    ("F16", 45, "半精度原模"),
]


_EXPLICIT_VISION_NAME_MARKERS: tuple[str, ...] = (
    "-vl", "_vl", "/vl", "vision", "ocr", "molmo", "smolvlm", "pixtral",
    "minicpm-v", "minicpm-o", "llava", "internvl", "qwen2-vl", "qwen2.5-vl",
    "qwen3-vl", "qwen2_vl", "qwen2_5_vl", "qwen3_vl", "-omni", "_omni", "docling",
)


_SEED_CAP_BY_REPO: dict[str, str] = {
    str(r["repo_id"]).lower(): str(r["capability"])
    for r in OFFICIAL_SEED_REPOS
}

_MUSIC_GEN_TAGS = frozenset({
    "text-to-music", "music-generation", "音乐生成",
})
_TTS_TAGS = frozenset({
    "text-to-speech", "text-to-speech-synthesis", "voice-cloning",
    "speech-generation", "语音合成", "文本转语音",
})
_VIDEO_GEN_TAGS = frozenset({
    "text-to-video", "image-to-video", "image-text-to-video", "video-to-video",
    "video-generation", "text-to-video-synthesis", "image-to-video-synthesis",
    "video-synthesis", "text-to-audio-video", "image-to-audio-video",
    "image-text-to-audio-video", "video-to-audio-video", "audio-video-generation",
    "reference-to-video", "reference-to-audio-video",
    "文本生成视频", "图片生成视频", "文生视频", "图生视频", "视频生成",
})
_IMAGE_GEN_TAGS = frozenset({
    "text-to-image", "image-to-image", "image-generation", "image-editing",
    "text-to-image-synthesis", "image-synthesis", "text-to-image-generation",
    "文本生成图片", "文生图", "图生图", "图像生成", "图像编辑",
})
_SPECIFIC_MODAL_CAPABILITIES = frozenset({"image_gen", "video_gen", "tts", "music_gen", "svg"})


def _normalize_tags(raw: Any) -> list[str]:
    """将 ModelScope Tasks/Tags（可能是 dict 列表或字符串列表）与 HuggingFace tags 统一展平为去重小写标签列表。"""
    if not raw:
        return []
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        cands: list[str] = []
        if isinstance(item, dict):
            for k in ("Name", "name", "Task", "task", "Tag", "tag", "ChineseName"):
                val = item.get(k)
                if isinstance(val, str) and val.strip():
                    cands.append(val.strip())
        elif isinstance(item, str) and item.strip():
            cands.append(item.strip())
        for c in cands:
            low = c.lower()
            if low not in seen:
                seen.add(low)
                out.append(low)
    return out


def infer_repo_capability(repo_id: str, tags: Optional[list[Any]] = None) -> str:
    low = repo_id.lower().strip()
    if low in _SEED_CAP_BY_REPO:
        return _SEED_CAP_BY_REPO[low]
    tset = set(_normalize_tags(tags))
    if "svg" in low:
        return "svg"
    if any(
        k in low
        for k in ("minimax-music", "yue2", "yue-", "acestep", "ace-step", "musicgen")
    ) or bool(tset & _MUSIC_GEN_TAGS):
        return "music_gen"
    if any(
        k in low
        for k in (
            "-tts", "_tts", "/tts", "kokoro", "voxcpm", "chatterbox",
            "outetts", "orpheus", "soprano", "tiny-voca", "zonos", "drama-3",
            "cosyvoice", "sparktts", "f5-tts", "f5_tts",
        )
    ) or bool(tset & _TTS_TAGS):
        return "tts"

    is_explicit_h3_image = any(
        k in low for k in ("minimax-h3-image", "minimax_h3_image", "h3-image", "h3_image")
    )
    is_llm_encoder_name = any(
        k in low
        for k in (
            "text-encoder", "text_encoder", "qwen3-vl", "qwen3_vl", "qwen3vl",
            "qwen2.5-vl", "qwen2_5_vl", "qwen2-vl", "qwen2_vl",
        )
    )

    # 1. 优先依据上游明确的任务/模态标签（兼容 ModelScope Tasks/Tags 与 HuggingFace pipeline_tag/tags）
    if bool(tset & _VIDEO_GEN_TAGS) and not is_explicit_h3_image:
        return "video_gen"
    if bool(tset & _IMAGE_GEN_TAGS):
        return "image_gen"

    # 2. 名称启发式：图片生成优先于视频生成（防止 MiniMax-H3-Image 被 MiniMax-H3 视频前缀抢匹配），并排除配套 LLM 文本编码器仓库
    if not is_llm_encoder_name:
        if is_explicit_h3_image or any(
            k in low
            for k in (
                "z-image", "z_image", "flux", "sdxl", "sd3", "sd-turbo", "sd_turbo",
                "dreamshaper", "stable-diffusion", "qwen-image", "qwen_image",
                "hunyuanimage", "hunyuan-image", "kolors", "playground-v",
                "hidream", "hi-dream", "omnigen", "lumina-image", "lumina2",
                "chroma", "pixart", "auraflow",
            )
        ):
            return "image_gen"
        if any(
            k in low
            for k in (
                "wan2.1", "wan2.2", "wan2.5", "wan-1.3b", "wan-14b", "wan_",
                "ltx-video", "ltx-2", "ltx_2", "ltx2", "cogvideo",
                "hunyuanvideo", "hunyuan-video", "mochi-1",
                "minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3",
                "hailuo", "skyreels", "framepack", "step-video", "seedance", "vidu",
            )
        ):
            return "video_gen"

    # 注意：社区对 Qwen3.5 / Qwen4 / Gemma3 等纯文本量化仓库常继承上游 image-text-to-text 标签但并未打包 mmproj；
    # 因此名称未显式声明 VL/Vision/OCR 时，默认先归为文本模型，待文件树探测到真实 mmproj 后再精准升级为多模态视觉。
    if any(k in low for k in _EXPLICIT_VISION_NAME_MARKERS):
        return "vision"
    return "chat"


_GGUF_SCALAR_SIZES: dict[int, int] = {
    0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8,
}
_GGUF_VIDEO_ARCHS = frozenset({
    "wan", "wan2", "ltxv", "ltx", "ltx2", "cogvideo", "cogvideox",
    "hunyuan_video", "mochi", "minimax_h3", "minimax-h3", "hailuo", "skyreels",
})
_GGUF_IMAGE_ARCHS = frozenset({
    "flux", "flux2", "flux3", "sd3", "sdxl", "sd1", "sd2", "chroma", "qwen_image", "qwen_image_layered",
    "z_image", "z_image_l2p", "ming_image", "llada_image", "lumina2", "pixart", "auraflow", "omnigen",
    "hunyuan_dit", "minimax_h3_image", "minimax-h3-image", "hidream",
})
_GGUF_TTS_ARCHS = frozenset({
    "outetts", "kokoro", "chatterbox", "orpheus", "zonos", "voxcpm",
    "cosyvoice", "sparktts", "f5tts", "mimi", "dac", "snac",
})
_GEN_AUDIO_PROJECTORS = frozenset({
    "kokoro", "yue2_gen", "chatterbox", "qwen3tts_gen", "pockettts_gen",
    "voxcpm2", "fish_s2", "soprano", "zonos3", "higgs_audio",
    "drama3", "music3", "tiny_voca", "outetts", "cosyvoice", "spark",
})
_INPUT_AUDIO_PROJECTORS = frozenset({
    "whisper", "conformer", "qwen2a", "qwen2.5o", "qwen3a", "ultravox",
    "voxtral", "gemma4a", "gemma4ua", "d1omni", "lfm2a", "lfm3a",
    "mimo_audio", "parakeet", "vibevoice_asr", "granite_speech",
    "muse_spark_audio", "nemotron_transcribe", "glmasr",
})


def resolve_external_diffusion_companions(
    repo_id: str,
    sample_names: str = "",
    *,
    architecture: str = "",
    tensor_family: str = "",
) -> dict[str, Any]:
    """当独立扩散模型仓库（如 MiniMax-H3、unsloth/flux-3-image-klein-GGUF、unsloth/Z-Image-Turbo-GGUF 等）
    仅存放量化 DiT 权重而未随仓打包文本编码器与 VAE 时，自动匹配公开免鉴权的官方配套组件（跨模型共享缓存至 _shared_aux/）。
    """
    low = f"{repo_id} {sample_names}".lower()
    arch_low = str(architecture or "").lower()
    tf_low = str(tensor_family or "").lower()
    # 0. MiniMax-H3 / HyperFlow-H3 音视频联合生成 DiT（Sol-H3 视频 VAE + Audio VAE + Qwen3-VL-4B + 25MB ClipProj 连接器）
    is_h3_vid = (
        tf_low == "minimax_h3_av"
        or arch_low == "ltx2"
        or (
            any(k in low for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
            and not any(k in low for k in ("h3-image", "h3_image", "qwen3-vl", "qwen3_vl", "qwen3vl", "clipproj"))
        )
    )
    if is_h3_vid:
        return {
            "vae": {
                "repo_id": "Comfy-Org/MiniMax-H3",
                "path": "vae/minimax_h3_sol_vae_fp16.safetensors",
                "size": 3596335728,
                "source": "modelscope",
                "shared": True,
            },
            "audio_vae": {
                "repo_id": "Comfy-Org/MiniMax-H3",
                "path": "vae/minimax_h3_audio_vae_fp32.safetensors",
                "size": 605254808,
                "source": "modelscope",
                "shared": True,
            },
            "te": {
                "repo_id": "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                "path": "Qwen3VL-4B-Instruct-Q4_K_M.gguf",
                "size": 2497281664,
                "source": "modelscope",
                "shared": True,
            },
            "te_kind": "llm",
            "llm_vision": {
                "repo_id": "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                "path": "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
                "size": 453974304,
                "source": "modelscope",
                "shared": True,
            },
            "embeddings_connectors": {
                "repo_id": "NicoLab28/ClipProj-MiniMax-H3",
                "path": "mmh3-4b-ClipProj-v3.1.safetensors",
                "size": 26256128,
                "source": "huggingface",
                "shared": True,
            },
        }
    # 1. FLUX.3 Image Klein (5.6B DiT + Qwen3-VL-4B-Instruct Text/Vision Encoder + Flux2 VAE)
    if any(k in low for k in ("flux-3", "flux3", "flux_3", "flux.3")):
        return {
            "vae": {
                "repo_id": "Comfy-Org/Flux-2-Klein-4B",
                "path": "split_files/vae/flux2-vae.safetensors",
                "size": 336211292,
                "source": "modelscope",
                "shared": True,
            },
            "te": {
                "repo_id": "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                "path": "Qwen3VL-4B-Instruct-Q4_K_M.gguf",
                "size": 2497281664,
                "source": "modelscope",
                "shared": True,
            },
            "te_kind": "llm",
            "llm_vision": {
                "repo_id": "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                "path": "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
                "size": 453974304,
                "source": "modelscope",
                "shared": True,
            },
        }
    # 2. FLUX.2 Klein (4B / 9B DiT + Qwen3-4B / 8B Text Encoder + Flux2 VAE)
    if any(k in low for k in ("flux-2-klein", "flux2-klein", "flux.2-klein", "flux_2_klein")):
        is_9b = "9b" in low
        return {
            "vae": {
                "repo_id": "Comfy-Org/Flux-2-Klein-4B",
                "path": "split_files/vae/flux2-vae.safetensors",
                "size": 336211292,
                "source": "modelscope",
                "shared": True,
            },
            "te": (
                {
                    "repo_id": "Qwen/Qwen3-8B-GGUF",
                    "path": "Qwen3-8B-Q4_K_M.gguf",
                    "size": 5027783488,
                    "source": "modelscope",
                    "shared": True,
                }
                if is_9b
                else {
                    "repo_id": "Qwen/Qwen3-4B-GGUF",
                    "path": "Qwen3-4B-Q4_K_M.gguf",
                    "size": 2497280256,
                    "source": "modelscope",
                    "shared": True,
                }
            ),
            "te_kind": "llm",
        }
    # 3. Z-Image / Z-Image-Turbo 独立量化仓库（使用 Flux1 16通道 AE + Qwen3-4B 编码器）
    if any(k in low for k in ("z-image", "z_image")):
        return {
            "vae": {
                "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
                "path": "ae-f16.gguf",
                "size": 167656704,
                "source": "huggingface",
                "shared": True,
            },
            "te": {
                "repo_id": "Qwen/Qwen3-4B-GGUF",
                "path": "Qwen3-4B-Q4_K_M.gguf",
                "size": 2497280256,
                "source": "modelscope",
                "shared": True,
            },
            "te_kind": "llm",
        }
    # 4. Chroma 独立量化仓库（Flux1 AE + T5-XXL）
    if "chroma" in low:
        return {
            "vae": {
                "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
                "path": "ae-f16.gguf",
                "size": 167656704,
                "source": "huggingface",
                "shared": True,
            },
            "te": {
                "repo_id": "city96/t5-v1_1-xxl-encoder-gguf",
                "path": "t5-v1_1-xxl-encoder-Q4_K_M.gguf",
                "size": 2896123072,
                "source": "huggingface",
                "shared": True,
            },
            "te_kind": "t5xxl",
        }
    # 5. FLUX.1 (dev / schnell / kontext) 独立量化仓库（Flux1 AE + CLIP-L + T5-XXL）
    if any(k in low for k in ("flux.1", "flux-1", "flux1")) or ("flux" in low and not any(x in low for x in ("flux-2", "flux2", "flux.2"))):
        return {
            "vae": {
                "repo_id": "wbruna/Z-Image-Turbo-sdcpp-GGUF",
                "path": "ae-f16.gguf",
                "size": 167656704,
                "source": "huggingface",
                "shared": True,
            },
            "te": {
                "repo_id": "city96/t5-v1_1-xxl-encoder-gguf",
                "path": "t5-v1_1-xxl-encoder-Q4_K_M.gguf",
                "size": 2896123072,
                "source": "huggingface",
                "shared": True,
            },
            "te_kind": "t5xxl",
            "clip_l": {
                "repo_id": "comfyanonymous/flux_text_encoders",
                "path": "clip_l.safetensors",
                "size": 246144152,
                "source": "huggingface",
                "shared": True,
            },
        }
    return {}


_GGUF_HEADER_CACHE: dict[tuple[str, int, int, int, int], dict[str, Any]] = {}
_GGUF_CACHE_LOCK = threading.Lock()


def inspect_gguf_file(file_path: Path, *, max_kv: int = 256, max_tensors: int = 2560) -> dict[str, Any]:
    """零依赖毫秒级解析任意 .gguf 二进制文件头与张量签名，动态识别架构、上下文、模板与多模态/扩散布局。"""
    p = Path(file_path)
    out: dict[str, Any] = {
        "valid_gguf": False,
        "architecture": "",
        "gguf_type": "",
        "name": "",
        "model_hint": "",
        "tags": [],
        "languages": [],
        "context_length": 0,
        "has_chat_template": False,
        "supports_thinking_kwarg": False,
        "has_vision_encoder": False,
        "has_audio_encoder": False,
        "has_gen_audio_encoder": False,
        "has_input_audio_encoder": False,
        "has_speaker_encoder": False,
        "projector_type": "",
        "vision_max_pixels": 0,
        "vision_image_size": 0,
        "vision_patch_size": 0,
        "vision_merge_size": 1,
        "vision_max_tiles": 0,
        "vision_query_num": 0,
        "diffusion_layout": "",
        "tensor_family": "",
        "patch_in_channels": 0,
        "has_guidance_embed": False,
        "has_5d_video_tensors": False,
        "has_ref_image_tensors": False,
        "has_img_emb_tensors": False,
        "has_flf_tensors": False,
        "has_vace_tensors": False,
        "has_vid_audio_tensors": False,
        "embedded_voices": [],
        "aux_role": "",
    }
    cache_key: Optional[tuple[str, int, int, int, int]] = None
    try:
        st = p.stat()
        if not stat_is_reg(st.st_mode) or st.st_size < 28:
            return out
        cache_key = (str(p), st.st_mtime_ns, st.st_size, max_kv, max_tensors)
        with _GGUF_CACHE_LOCK:
            hit = _GGUF_HEADER_CACHE.get(cache_key)
            if hit is not None:
                return dict(hit)
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                return out
            ver, n_tensors, n_kv = struct.unpack("<IQQ", f.read(20))
            if ver not in (1, 2, 3) or n_kv > 100_000 or n_tensors > 200_000:
                return out

            def _read_exact(n: int) -> bytes:
                b = f.read(n)
                if len(b) != n:
                    raise struct.error("truncated gguf header")
                return b

            def _read_str(decode: bool = True) -> str:
                (ln,) = struct.unpack("<Q", _read_exact(8))
                if not decode or ln > 8_388_608:
                    if ln > 0:
                        f.seek(ln, 1)
                    return ""
                return _read_exact(ln).decode("utf-8", errors="replace")

            def _skip_str_array(count: int) -> None:
                """大块缓冲跳过 15万~25万词表/BPE 字符串数组，避免几十万次小块 read 与 UTF-8 解码。"""
                chunk_sz = 2_097_152
                buf = b""
                pos = 0
                buf_len = 0
                rem = count
                while rem > 0:
                    if buf_len - pos < 8:
                        tail = buf[pos:] if pos < buf_len else b""
                        more = f.read(chunk_sz)
                        if not more and len(tail) < 8:
                            raise struct.error("truncated gguf string array")
                        buf = tail + more
                        pos = 0
                        buf_len = len(buf)
                    slen = int.from_bytes(buf[pos : pos + 8], "little")
                    pos += 8
                    avail = buf_len - pos
                    if slen <= avail:
                        pos += slen
                    else:
                        f.seek(slen - avail, 1)
                        buf = b""
                        pos = 0
                        buf_len = 0
                    rem -= 1
                if pos < buf_len:
                    f.seek(-(buf_len - pos), 1)

            def _read_val(vtype: int, keep: bool = True) -> Any:
                if vtype == 0:
                    return struct.unpack("<B", _read_exact(1))[0]
                if vtype == 1:
                    return struct.unpack("<b", _read_exact(1))[0]
                if vtype == 2:
                    return struct.unpack("<H", _read_exact(2))[0]
                if vtype == 3:
                    return struct.unpack("<h", _read_exact(2))[0]
                if vtype == 4:
                    return struct.unpack("<I", _read_exact(4))[0]
                if vtype == 5:
                    return struct.unpack("<i", _read_exact(4))[0]
                if vtype == 6:
                    return struct.unpack("<f", _read_exact(4))[0]
                if vtype == 7:
                    return struct.unpack("<?", _read_exact(1))[0]
                if vtype == 8:
                    return _read_str(decode=keep)
                if vtype == 9:
                    atype, alen = struct.unpack("<IQ", _read_exact(12))
                    if not keep or alen > 48:
                        elem_sz = _GGUF_SCALAR_SIZES.get(atype)
                        if elem_sz is not None:
                            f.seek(alen * elem_sz, 1)
                        elif atype == 8 and alen > 64:
                            _skip_str_array(alen)
                        else:
                            for _ in range(alen):
                                _read_val(atype, keep=False)
                        return []
                    return [_read_val(atype, keep=True) for _ in range(alen)]
                if vtype == 10:
                    return struct.unpack("<Q", _read_exact(8))[0]
                if vtype == 11:
                    return struct.unpack("<q", _read_exact(8))[0]
                if vtype == 12:
                    return struct.unpack("<d", _read_exact(8))[0]
                raise ValueError(f"unsupported gguf value type: {vtype}")

            meta: dict[str, Any] = {}
            reached_tensors = True
            for idx in range(n_kv):
                if idx >= max_kv:
                    # 继续跳过剩余 KV 以便采样头部张量名（上限 2048 项防极端超大头）
                    if n_kv > 2048:
                        reached_tensors = False
                        break
                    _read_str(decode=False)
                    (vt,) = struct.unpack("<I", _read_exact(4))
                    _read_val(vt, keep=False)
                    continue
                k = _read_str(decode=True)
                (vt,) = struct.unpack("<I", _read_exact(4))
                if vt == 9:
                    keep_arr = k in ("general.tags", "general.languages")
                    meta[k] = _read_val(vt, keep=keep_arr)
                else:
                    meta[k] = _read_val(vt, keep=True)

            tensor_samples: list[tuple[str, tuple[int, ...]]] = []
            if reached_tensors:
                for _ in range(min(n_tensors, max_tensors)):
                    try:
                        tname = _read_str()
                        (ndims,) = struct.unpack("<I", _read_exact(4))
                        dims = struct.unpack(f"<{ndims}Q", _read_exact(8 * ndims))
                        _read_exact(12)  # tensor_type (uint32) + offset (uint64)
                        tensor_samples.append((tname, dims))
                    except Exception:
                        break
    except Exception:
        return out

    out["valid_gguf"] = True
    out["n_tensors"] = int(n_tensors)
    out["n_kv"] = int(n_kv)
    arch = str(meta.get("general.architecture") or "").strip().lower()
    gtype = str(meta.get("general.type") or "").strip().lower()
    gname = str(meta.get("general.name") or meta.get("general.basename") or "").strip()
    out["architecture"] = arch
    out["gguf_type"] = gtype
    out["name"] = gname
    if isinstance(meta.get("general.tags"), list):
        out["tags"] = [str(x).lower() for x in meta["general.tags"] if x]
    if isinstance(meta.get("general.languages"), list):
        out["languages"] = [str(x).lower() for x in meta["general.languages"] if x]

    ctx_val = meta.get(f"{arch}.context_length") if arch else None
    if ctx_val is None:
        for k, v in meta.items():
            if k.endswith(".context_length") and isinstance(v, int):
                ctx_val = v
                break
    out["context_length"] = int(ctx_val) if isinstance(ctx_val, int) and ctx_val > 0 else 0

    raw_tpl = meta.get("tokenizer.chat_template")
    if isinstance(raw_tpl, str) and raw_tpl.strip():
        out["has_chat_template"] = True
        out["supports_thinking_kwarg"] = ("enable_thinking" in raw_tpl) or ("<think>" in raw_tpl)

    s_topk = meta.get("general.sampling.top_k")
    if isinstance(s_topk, int) and s_topk > 0:
        out["sampling_top_k"] = int(s_topk)
    s_topp = meta.get("general.sampling.top_p")
    if isinstance(s_topp, (int, float)) and 0.0 < float(s_topp) <= 1.0:
        out["sampling_top_p"] = round(float(s_topp), 4)
    s_minp = meta.get("general.sampling.min_p")
    if isinstance(s_minp, (int, float)) and 0.0 <= float(s_minp) < 1.0:
        out["sampling_min_p"] = round(float(s_minp), 4)

    raw_vis = bool(meta.get("clip.has_vision_encoder"))
    raw_aud = bool(meta.get("clip.has_audio_encoder"))
    raw_gen_aud = bool(meta.get("clip.has_gen_audio_encoder") or meta.get("clip.gen.audio.projector_type"))
    proj_vis = str(meta.get("clip.projector_type") or "").strip().lower()
    proj_aud = str(meta.get("clip.audio.projector_type") or "").strip().lower()
    proj_gen = str(meta.get("clip.gen.audio.projector_type") or "").strip().lower()
    out["projector_type"] = proj_vis or proj_aud or proj_gen
    model_hint = str(meta.get("model") or meta.get("general.basename") or "").strip().lower()
    out["model_hint"] = model_hint

    is_gen_aud = bool(
        raw_gen_aud
        or proj_gen.endswith("_gen")
        or proj_aud.endswith("_gen")
        or proj_gen in _GEN_AUDIO_PROJECTORS
        or proj_aud in _GEN_AUDIO_PROJECTORS
        or "spkenc" in proj_aud
    )
    is_in_aud = bool(
        (proj_aud in _INPUT_AUDIO_PROJECTORS or "audio-text-to-text" in out["tags"])
        and not is_gen_aud
    )
    out["has_vision_encoder"] = raw_vis
    out["has_audio_encoder"] = bool(raw_aud or raw_gen_aud)
    out["has_gen_audio_encoder"] = bool(is_gen_aud or (raw_aud and not raw_vis and not is_in_aud))
    out["has_input_audio_encoder"] = bool(is_in_aud or (raw_aud and raw_vis and not is_gen_aud))

    out["vision_max_pixels"] = int(meta.get("clip.vision.image_max_pixels") or 0)
    out["vision_image_size"] = int(meta.get("clip.vision.image_size") or meta.get("clip.vision.preproc_image_size") or 0)
    out["vision_patch_size"] = int(meta.get("clip.vision.patch_size") or 0)
    out["vision_merge_size"] = max(
        1,
        int(meta.get("clip.vision.spatial_merge_size") or meta.get("clip.vision.merge_size") or 1),
    )
    out["vision_max_tiles"] = int(
        meta.get("clip.vision.preproc_max_tiles") or meta.get("clip.vision.max_slice_nums") or 0
    )
    out["vision_query_num"] = int(meta.get("clip.minicpmv_query_num") or 0)

    tnames = [t[0] for t in tensor_samples]
    has_token_embd = any(t.startswith(("token_embd.", "tok_embeddings.")) for t in tnames)
    has_first_stage = any(t.startswith(("first_stage_model.", "vae.")) for t in tnames)
    has_cond_stage = any(t.startswith(("cond_stage_model.", "text_encoders.")) for t in tnames)
    has_dit_blocks = any(
        t.startswith((
            "double_blocks.", "single_blocks.", "joint_blocks.", "model.diffusion_model.",
            "patch_embedding.", "patch_embed.", "blocks.0.", "transformer_blocks.",
            "time_embed.", "img_in.", "txt_in.", "emb_in.image", "video_patch_proj.",
            "vace_blocks.", "z_image.", "z_image_l2p.", "qwen_image.", "ming_image.",
            "llada_image.", "boogu.", "cap_embedder.", "context_refiner.", "noise_refiner.",
        ))
        for t in tnames
    )
    out["has_guidance_embed"] = any("guidance" in t.lower() for t in tnames)
    out["has_5d_video_tensors"] = any(len(dims) >= 5 for _, dims in tensor_samples)

    patch_in_ch = 0
    for t, dims in tensor_samples:
        if ("patch_embedding.weight" in t or "patch_embed.proj.weight" in t) and len(dims) == 5:
            patch_in_ch = int(dims[3])
            break
    out["patch_in_channels"] = patch_in_ch

    # 扩散与视频张量家族签名（零文件名依赖识别 Z-Image / Z-Image-L2P / Flux.2~3 / Qwen-Image / MiniMax-H3 / Wan 变体）
    t_family = ""
    if arch == "z_image_l2p" or any(t.startswith("z_image_l2p.") for t in tnames):
        t_family = "z_image_l2p"
    elif arch == "ming_image" or any(t.startswith("ming_image.") for t in tnames):
        t_family = "ming_image"
    elif (
        arch == "z_image"
        or any(t.startswith("z_image.") for t in tnames)
        or (any(t.startswith("cap_embedder.") for t in tnames) and any("noise_refiner" in t for t in tnames))
    ):
        t_family = "z_image"
    elif arch in ("qwen_image", "qwen_image_layered") or any(t.startswith(("qwen_image.", "boogu.")) for t in tnames):
        t_family = "qwen_image"
    elif any(t.startswith(("video_patch_proj.", "model.diffusion_model.video_patch_proj.")) for t in tnames) and any(
        t.startswith(("audio_patch_proj.", "model.diffusion_model.audio_patch_proj.")) for t in tnames
    ):
        t_family = "minimax_h3_av"
    elif (
        any(".image_cond" in t or t.startswith("ref_time_in.") for t in tnames)
        or model_hint.startswith(("f3-image", "f2-image", "flux-3", "flux-2"))
    ):
        t_family = "flux_edit"
    out["tensor_family"] = t_family

    out["has_ref_image_tensors"] = bool(
        t_family in ("qwen_image", "flux_edit")
        or any(
            any(k in t for k in ("ref_image_patch_embedder", "ref_image_refiner", ".image_cond", "ref_time_in."))
            for t in tnames
        )
    )
    out["has_img_emb_tensors"] = bool(
        patch_in_ch >= 32
        or any(
            t.startswith(("img_emb.", "img_embedder.", "net.img_embedder.", "model.diffusion_model.img_emb."))
            or any(k in t for k in (".img_emb.", ".k_img.", ".v_img.", "norm_k_img"))
            for t in tnames
        )
    )
    out["has_flf_tensors"] = any("img_emb.emb_pos" in t or "flf_" in t for t in tnames)
    out["has_vace_tensors"] = any(
        t.startswith(("vace_blocks.", "vace_patch_embedding")) or ".vace_blocks." in t
        for t in tnames
    )
    out["has_vid_audio_tensors"] = any(
        any(
            k in t
            for k in (
                "audio_injector", "casual_audio_encoder", "audio_proj_out",
                "trainable_cond_mask", "wav2vec2.encoder",
            )
        )
        for t in tnames
    )

    voices: list[str] = []
    for t in tnames:
        if t.startswith("voice."):
            parts = t.split(".")
            if len(parts) >= 2 and parts[1] not in voices:
                voices.append(parts[1])
    out["embedded_voices"] = voices

    has_spk_kv = any(k.startswith("clip.audio.spk.") or "spk_emb" in k.lower() for k in meta)
    has_spk_tag = "voice-cloning" in out["tags"]
    has_spk_proj = ("spkenc" in proj_aud) or any(
        tok in (proj_gen or proj_aud)
        for tok in ("chatterbox", "qwen3tts", "pockettts", "voxcpm", "zonos", "fish", "outetts", "cosyvoice", "spark", "f5")
    )
    has_spk_tensor = any(
        t.startswith(("a.spk.", "a.ve.", "spk.", "spk_enc.", "speaker_encoder."))
        or any(tok in t.lower() for tok in ("spkenc", "speaker_emb", "ref_enc"))
        for t in tnames
    )
    has_dual_tts_enc = bool(raw_gen_aud and raw_aud)
    out["has_speaker_encoder"] = bool(has_spk_kv or has_spk_tag or has_spk_proj or has_spk_tensor or has_dual_tts_enc)

    fname_low = p.name.lower()
    # 识别附属组件角色 (mmproj / ple / vae / t5xxl / clip_l / clip_g / clip_vision)
    is_mmproj_hdr = (
        gtype == "mmproj"
        or "mmproj" in fname_low
        or (
            arch == "clip"
            and (bool(out["projector_type"]) or out["has_gen_audio_encoder"] or out["has_input_audio_encoder"])
        )
    )
    if is_mmproj_hdr:
        out["aux_role"] = (
            "mmproj_audio"
            if (out["has_gen_audio_encoder"] and not out["has_vision_encoder"])
            else "mmproj_vision"
        )
    elif _is_ple_or_ngram_gguf(fname_low) or (
        "per_layer_token_embd.weight" in tnames
        and int(n_tensors) <= 4
        and out["context_length"] == 0
    ):
        out["aux_role"] = "ple"
    elif arch in ("pig", "vae", "taesd") or (
        not has_token_embd
        and not has_dit_blocks
        and any(t.startswith(("decoder.conv", "encoder.conv", "conv1.", "decoder.head")) for t in tnames)
    ):
        out["aux_role"] = "vae"
        out["diffusion_layout"] = "vae"
    elif arch in ("t5encoder", "t5", "umt5"):
        out["aux_role"] = "t5xxl"
    elif arch == "clip" and gtype != "mmproj":
        if out["has_vision_encoder"] or "vision" in fname_low:
            out["aux_role"] = "clip_vision"
        elif "clip_g" in fname_low or "bigg" in fname_low:
            out["aux_role"] = "clip_g"
        else:
            out["aux_role"] = "clip_l"
    elif has_first_stage or has_cond_stage:
        out["diffusion_layout"] = "bundled"
    elif arch in _GGUF_VIDEO_ARCHS or arch in _GGUF_IMAGE_ARCHS or (has_dit_blocks and not has_token_embd):
        out["diffusion_layout"] = "standalone_dit"

    if cache_key is not None:
        with _GGUF_CACHE_LOCK:
            if len(_GGUF_HEADER_CACHE) >= 512:
                _GGUF_HEADER_CACHE.clear()
            _GGUF_HEADER_CACHE[cache_key] = dict(out)
    return out


def resolve_dynamic_capability(
    repo_or_name: str,
    *,
    main_meta: Optional[dict[str, Any]] = None,
    mmproj_meta: Optional[dict[str, Any]] = None,
    has_mmproj_file: bool = False,
) -> str:
    """结合 GGUF 二进制头元数据与名称标签，动态推断任意非预设模型的真实模态能力。"""
    m = main_meta or {}
    mm = mmproj_meta or {}
    arch = str(m.get("architecture") or "").lower()
    all_tags = set(_normalize_tags([*(m.get("tags") or []), *(mm.get("tags") or [])]))
    combined_name = f"{repo_or_name} {m.get('name', '')} {mm.get('name', '')} {mm.get('projector_type', '')}".lower()
    name_hint = infer_repo_capability(combined_name, list(all_tags))

    # 1. 根据 GGUF 头部 tags、投影器类型与音频/视觉/扩散张量签名精确判定
    mm_proj = str(mm.get("projector_type") or "").lower()
    t_family = str(m.get("tensor_family") or "").lower()
    if (
        bool(all_tags & _MUSIC_GEN_TAGS)
        or mm_proj in ("yue2_gen", "music3", "acestep")
        or any(k in combined_name for k in ("minimax-music", "yue2", "yue-", "acestep", "ace-step", "musicgen"))
    ):
        return "music_gen"
    if (
        arch in _GGUF_TTS_ARCHS
        or bool(all_tags & _TTS_TAGS)
        or (
            (mm.get("has_gen_audio_encoder") or mm.get("has_audio_encoder"))
            and not mm.get("has_vision_encoder")
            and not mm.get("has_input_audio_encoder")
        )
    ):
        return "tts"
    if (
        arch in _GGUF_VIDEO_ARCHS
        or t_family == "minimax_h3_av"
        or m.get("has_vace_tensors")
        or m.get("has_flf_tensors")
        or m.get("has_vid_audio_tensors")
        or (bool(all_tags & _VIDEO_GEN_TAGS) and name_hint != "image_gen")
        or (
            m.get("diffusion_layout") in ("bundled", "standalone_dit")
            and (m.get("has_5d_video_tensors") or name_hint == "video_gen")
        )
    ):
        return "video_gen"
    if (
        arch in _GGUF_IMAGE_ARCHS
        or bool(t_family)
        or m.get("has_ref_image_tensors")
        or bool(all_tags & _IMAGE_GEN_TAGS)
        or m.get("diffusion_layout") in ("bundled", "standalone_dit")
    ):
        return "image_gen"
    if name_hint == "svg":
        return "svg"
    if (
        mm.get("has_vision_encoder")
        or mm.get("has_input_audio_encoder")
        or ("image-text-to-text" in all_tags and has_mmproj_file)
        or ("audio-text-to-text" in all_tags and has_mmproj_file)
    ):
        return "vision"

    # 2. 当二进制头未包含特定标签（或测试桩文件）时，回退至仓库/文件名启发式
    fallback = name_hint
    if fallback == "chat" and has_mmproj_file and not mm.get("has_gen_audio_encoder") and not (
        mm.get("has_audio_encoder") and not mm.get("has_vision_encoder") and not mm.get("has_input_audio_encoder")
    ):
        return "vision"
    if fallback == "vision" and m.get("valid_gguf") and not has_mmproj_file and not m.get("has_vision_encoder"):
        return "chat"
    return fallback


def is_image_to_svg_model(item: Optional[dict[str, Any]]) -> bool:
    """判断模型是否为「图转矢量 SVG」专用视觉模型（如 baidu/Unlimited-SVG / markldn/Unlimited-SVG-GGUF）。

    此类模型基于 DeepSeek-OCR 视觉编码器，要求单轮输入预处理后的图片 + 极简提示词 `SVG:`，
    而不接受系统提示词或多轮纯文字闲聊。
    """
    if not isinstance(item, dict):
        return False
    cap = str(item.get("capability") or "").strip().lower()
    meta = item.get("gguf_meta") or item.get("_gguf_meta") or {}
    if not isinstance(meta, dict):
        meta = {}
    low = " ".join(
        [
            *(str(item.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(meta.get("name") or ""),
        ]
    ).lower()
    if any(k in low for k in ("unlimited-svg", "unlimited_svg", "unlimitedsvg", "unlimited svg", "image-to-svg", "img2svg")):
        return True
    if cap != "svg":
        return False
    arch = str(meta.get("architecture") or "").strip().lower()
    proj = str(meta.get("projector_type") or "").strip().lower()
    tags = {str(t).strip().lower() for t in (meta.get("tags") or item.get("tags") or []) if t}
    has_mmproj = bool(
        item.get("has_mmproj")
        or item.get("mmproj")
        or str(item.get("mmproj_path") or "").strip()
    )
    if has_mmproj or arch == "deepseek2-ocr" or proj == "deepseekocr":
        return True
    if bool(tags & {"image-text-to-text", "vision-language", "deepseek-ocr"}):
        return True
    return False


def _collect_local_binary_traits(
    item: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], bool, bool, bool, bool]:
    """统一读取本地已安装 GGUF 主权重与附属编码器的实时二进制特征（命中内存缓存 <0.01ms，兼容测试桩字典）。

    返回 (main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis)。
    """
    is_local = bool(item.get("model_path"))
    raw_meta = item.get("gguf_meta") or item.get("_gguf_meta")
    main_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    mm_meta: dict[str, Any] = {}
    has_mmproj = bool(item.get("has_mmproj") or item.get("mmproj"))
    has_clip_vis = bool(item.get("clip_vision") or item.get("clip_vision_path"))
    has_llm_vis = bool(item.get("llm_vision") or item.get("llm_vision_path"))

    if is_local:
        mp = Path(str(item["model_path"]))
        if mp.is_file():
            live_m = inspect_gguf_file(mp)
            if live_m.get("valid_gguf"):
                main_meta = {**main_meta, **live_m}
            elif main_meta.get("architecture") and "valid_gguf" not in main_meta:
                main_meta = {"valid_gguf": True, **main_meta}
        mm_raw = str(item.get("mmproj_path") or "").strip()
        mm_file = Path(mm_raw) if mm_raw else None
        has_mmproj = bool(mm_file and mm_file.is_file())
        if has_mmproj and mm_file is not None:
            live_mm = inspect_gguf_file(mm_file)
            if live_mm.get("valid_gguf"):
                mm_meta = live_mm
            else:
                aud_flag = bool(main_meta.get("has_audio_encoder"))
                mm_meta = {
                    "has_audio_encoder": aud_flag,
                    "has_vision_encoder": not aud_flag,
                }
        cv_raw = str(item.get("clip_vision_path") or "").strip()
        has_clip_vis = bool(cv_raw and Path(cv_raw).is_file())
        lv_raw = str(item.get("llm_vision_path") or "").strip()
        ext_comp = resolve_external_diffusion_companions(str(item.get("repo_id") or ""), mp.name)
        has_llm_vis = bool(lv_raw and Path(lv_raw).is_file()) or bool(ext_comp.get("llm_vision"))

    return main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis


def resolve_model_io_modalities(item: dict[str, Any]) -> dict[str, Any]:
    """精准解析模型的输入模态与输出模态（如 文字/图片/视频/语音 输入 -> 文字/图片/视频/语音/音乐/SVG 输出）。

    判定优先级：
    1. 本地已安装模型：读取真实 GGUF 二进制头与张量签名 + 本地配套 mmproj / clip_vision / llm_vision 权重文件（零文件名依赖动态适配）；
    2. 已探测文件树的远程模型：根据仓库内是否存在真实 mmproj / i2v / clip_vision 等组件文件校验；
    3. 尚未探测文件树的远程列表项：根据仓库名与标签预标记，下载或探测完成后由二进制头自动精准校准。
    """
    cap = str(item.get("capability") or "chat")
    main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis = _collect_local_binary_traits(item)
    low = " ".join(
        [
            *(str(item.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(main_meta.get("name") or ""),
            str(main_meta.get("model_hint") or ""),
            str(mm_meta.get("name") or ""),
        ]
    ).lower()
    verified = bool(item.get("_size_probed") or item.get("io_verified") or is_local)
    arch = str(main_meta.get("architecture") or "").lower()
    t_family = str(main_meta.get("tensor_family") or "").lower()

    if is_local:
        has_vis_mm = bool(mm_meta.get("has_vision_encoder") or main_meta.get("has_vision_encoder"))
        has_in_aud_mm = bool(mm_meta.get("has_input_audio_encoder") or main_meta.get("has_input_audio_encoder"))
        has_gen_aud_mm = bool(
            mm_meta.get("has_gen_audio_encoder")
            or (mm_meta.get("has_audio_encoder") and not has_vis_mm and not has_in_aud_mm)
        )
        # 若本地 GGUF 为真实二进制权重但并无 mmproj 且内部无视觉/输入音频编码器，修正虚标的 vision
        if cap == "vision" and main_meta.get("valid_gguf") and not has_mmproj and not has_vis_mm and not has_in_aud_mm:
            cap = "chat"
        elif cap == "chat" and has_mmproj and (has_vis_mm or has_in_aud_mm) and not has_gen_aud_mm:
            cap = "vision"
    elif item.get("_size_probed") and cap == "vision" and not has_mmproj:
        cap = "chat"

    if cap == "image_gen":
        is_pure_t2i = (
            t_family in ("z_image_l2p", "ming_image")
            or arch in ("z_image_l2p", "ming_image")
            or any(k in low for k in ("z-image-l2p", "z_image_l2p", "zimagel2p", "ming-image", "ming_image", "sensenova"))
            or (
                ("moss-image" in low or "moss_image" in low)
                and is_local
                and not has_llm_vis
            )
        )
        inputs = ["文字"] if is_pure_t2i else ["文字", "图片"]
        outputs = ["图片"]
    elif cap == "video_gen":
        has_audio_vae = bool(
            item.get("audio_vae")
            or (
                str(item.get("audio_vae_path") or "").strip()
                and (not is_local or Path(str(item.get("audio_vae_path"))).is_file())
            )
        )
        has_audio_enc = bool(
            item.get("audio_encoder")
            or (
                str(item.get("audio_encoder_path") or "").strip()
                and (not is_local or Path(str(item.get("audio_encoder_path"))).is_file())
            )
        )
        is_av_dit = (t_family == "minimax_h3_av" or arch == "ltx2")
        explicit_flf_name = any(k in low for k in ("flf2v", "fl2va", "first-last", "first_last"))
        is_h3_multi_repo = (
            not is_local
            and not explicit_flf_name
            and any(k in low for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
            and not any(k in low for k in ("h3-image", "h3_image"))
        )
        is_ref2va = ("ref2va" in low) or is_h3_multi_repo or (is_av_dit and has_audio_vae and not explicit_flf_name)
        is_ctrl_vid = bool(main_meta.get("has_vace_tensors")) or any(
            k in low for k in ("vace", "fun-control", "fun_control", "control-video", "control_video")
        )
        is_s2v = (
            bool(main_meta.get("has_vid_audio_tensors"))
            or has_audio_enc
            or bool(re.search(r"(?:^|[-_.\s/])s2v(?:$|[-_.\s])", low))
        )
        is_flf = (
            bool(main_meta.get("has_flf_tensors"))
            or explicit_flf_name
            or (is_av_dit and not is_ref2va and "t2v" not in low and "i2v" not in low)
        )
        patch_in_ch = int(main_meta.get("patch_in_channels") or 0)
        is_pure_t2v = (
            not is_ref2va
            and not is_s2v
            and not is_ctrl_vid
            and not is_flf
            and not has_clip_vis
            and not bool(main_meta.get("has_img_emb_tensors"))
            and (
                (("t2v" in low) and ("i2v" not in low) and ("ti2v" not in low))
                or (
                    bool(main_meta.get("valid_gguf"))
                    and patch_in_ch == 16
                    and (
                        arch in ("wan", "wan2", "hunyuan_video", "cogvideo", "cogvideox", "mochi")
                        or int(main_meta.get("n_tensors") or 0) >= 20
                    )
                    and "i2v" not in low
                    and "ti2v" not in low
                )
            )
        )
        if is_ref2va:
            inputs = ["文字", "图片", "视频", "语音"]
        elif is_s2v:
            inputs = ["文字", "图片", "语音"]
        elif is_ctrl_vid:
            inputs = ["文字", "图片", "视频"]
        elif is_pure_t2v:
            inputs = ["文字"]
        else:
            inputs = ["文字", "图片"]
        outputs = ["视频"]
    elif cap == "tts":
        mm_valid = bool(mm_meta.get("valid_gguf"))
        main_valid = bool(main_meta.get("valid_gguf"))
        clone_name_hit = any(
            k in low
            for k in (
                "chatterbox", "outetts", "voxcpm", "cosyvoice", "zonos",
                "f5", "spark", "qwen3-tts", "pockettts", "fish", "clone",
            )
        )
        if mm_valid or (main_valid and (main_meta.get("has_speaker_encoder") or main_meta.get("embedded_voices"))):
            supports_clone = bool(mm_meta.get("has_speaker_encoder") or main_meta.get("has_speaker_encoder"))
            if not supports_clone and not (mm_meta.get("embedded_voices") or main_meta.get("embedded_voices")):
                supports_clone = clone_name_hit
        else:
            supports_clone = clone_name_hit
        inputs = ["文字", "语音"] if supports_clone else ["文字"]
        outputs = ["语音"]
    elif cap == "music_gen":
        inputs = ["文字"]
        outputs = ["音乐"]
    elif cap == "svg":
        is_img2svg = is_image_to_svg_model({**item, "capability": cap, "has_mmproj": has_mmproj, "gguf_meta": {**main_meta, **mm_meta}})
        inputs = ["图片"] if is_img2svg else ["文字"]
        outputs = ["SVG"]
    elif cap == "vision":
        mm_valid = bool(mm_meta.get("valid_gguf"))
        has_vis = bool(mm_meta.get("has_vision_encoder") or main_meta.get("has_vision_encoder")) if mm_valid else True
        has_aud = bool(mm_meta.get("has_input_audio_encoder") or main_meta.get("has_input_audio_encoder")) or (
            not mm_valid
            and any(k in low for k in ("-omni", "_omni", "minicpm-o", "qwen2.5-omni", "qwen3-omni", "voxtral", "qwen2-audio", "ultravox"))
        )
        proj_low = str(mm_meta.get("projector_type") or main_meta.get("projector_type") or "").lower()
        is_ocr_only = proj_low in ("deepseekocr", "got_ocr", "nougat") or any(
            k in low for k in ("got-ocr", "got_ocr", "paddleocr", "deepseek-ocr", "deepseekocr", "nougat", "olmocr", "monkeyocr")
        )
        native_ctx = int(main_meta.get("context_length") or 0)
        inputs = ["文字"]
        if has_vis:
            inputs.append("图片")
            if not is_ocr_only and (native_ctx == 0 or native_ctx >= 4096):
                inputs.append("视频")
        if has_aud:
            inputs.append("语音")
        outputs = ["文字"]
    else:
        inputs = ["文字"]
        outputs = ["文字"]

    return {
        "capability": cap,
        "inputs": inputs,
        "outputs": outputs,
        "input_label": f"{' / '.join(inputs)} 输入",
        "output_label": f"{' / '.join(outputs)} 输出",
        "compact_label": f"{'·'.join(inputs)} → {'·'.join(outputs)}",
        "verified": verified,
    }


def resolve_model_reference_policy(item: Optional[dict[str, Any]], *, ctx_size: int = 0) -> dict[str, Any]:
    """基于 GGUF 二进制头与张量签名动态解析任意模型的多模态参考数量上限、专属槽位角色与素材合规约束。

    对齐底层引擎真实约束（零文件名依赖支持未知/自定义/重命名 GGUF 模型）：
    - llama-server (mtmd)：按 mmproj 视觉分块几何 (image_max_pixels / image_size / patch_size / spatial_merge_size / query_num)
      与 context_length 动态估算单图视觉 Token 密度并分配图片上限、自适应分辨率阶梯、视频关键帧数与 Omni/Audio 音频时长；
    - sd-cli -M img_gen：按张量家族与附属编码器动态区分纯文生图 (z_image_l2p / ming_image)、单底图潜空间重绘 (z_image / SDXL / SD3 / Flux.1 -i --strength)
      与多参考图一致性编辑 (ref_image_* / .image_cond / ref_time_in / llm_vision / Flux.2~3 / Kontext / Qwen-Image -r x1~4)；
    - sd-cli -M vid_gen：按 5D 卷积通道与条件张量动态区分纯文生视频 (T2V, C_in=16 无 img_emb)、单首帧 (I2V/TI2V -i)、
      首尾双帧 (img_emb.emb_pos / ltx2 FL2VA -i + --end-img)、全参考音视频 (Ref2VA -r + --ref-video + --ref-audio)、
      音频驱动数字人 (audio_injector / S2V -i + --audio) 及动作控制视频 (vace_blocks --control-video)；
    - llama-tts：按 mmproj 说话人编码器张量 (a.spk / spkenc / clip.audio.spk.*) 与内嵌音色表动态区分零样本声音克隆与固定音色。
    """
    rec = dict(item or {})
    main_meta, mm_meta, is_local, has_mmproj, _, has_llm_vis = _collect_local_binary_traits(rec)
    io_spec = resolve_model_io_modalities(rec)
    cap = str(io_spec.get("capability") or rec.get("capability") or "chat")
    in_mods = list(io_spec.get("inputs") or ["文字"])
    arch = str(main_meta.get("architecture") or "").lower()
    t_family = str(main_meta.get("tensor_family") or "").lower()
    low = " ".join(
        [
            *(str(rec.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(main_meta.get("name") or ""),
            str(main_meta.get("model_hint") or ""),
            str(mm_meta.get("name") or ""),
        ]
    ).lower()

    policy: dict[str, Any] = {
        "capability": cap,
        "mode": "text_only",
        "summary": "纯文本输入",
        "min_images": 0,
        "max_images": 0,
        "image_role": "none",          # none | vlm | img2svg | init_img | ref_images | first_frame | first_last_frame
        "supports_end_image": False,
        "supports_strength": False,
        "max_image_side": 1536,
        "est_tokens_per_image": 0,
        "max_videos": 0,
        "video_role": "none",          # none | vlm_frames | ref_videos | control_video
        "max_video_duration_s": 0.0,
        "target_video_fps": 0,
        "vlm_max_video_frames": 0,
        "max_audios": 0,
        "audio_role": "none",          # none | omni_audio | ref_audios | driving_audio | speaker_clone
        "min_audio_duration_s": 0.0,
        "max_audio_duration_s": 0.0,
        "recommended_audio_s": [0.0, 0.0],
        "max_docs": 0,
    }

    if cap == "svg":
        if is_image_to_svg_model({**rec, "capability": cap, "has_mmproj": has_mmproj, "gguf_meta": {**main_meta, **mm_meta}}):
            policy.update({
                "mode": "img2svg",
                "min_images": 1,
                "max_images": 1,
                "image_role": "img2svg",
                "max_image_side": 2048,
                "max_docs": 0,
                "summary": "固定 1 张待矢量化图片（自动 2048×2048 白底合成与灰边规整）",
            })
        else:
            policy.update({
                "mode": "text2svg",
                "max_docs": 4,
                "summary": "文字生成 SVG（最多附加 4 份参考文档，不支持图片输入）",
            })
        return policy

    if cap == "image_gen":
        if "图片" not in in_mods:
            policy.update({
                "mode": "t2i_only",
                "summary": "纯文生图架构（底层不支持参考图或底图重绘）",
            })
            return policy

        is_z_image = (
            t_family == "z_image"
            or arch in ("z_image", "z_image_l2p")
            or any(k in low for k in ("z-image", "z_image", "zimage"))
        )
        is_multi_ref_edit = (not is_z_image) and (
            bool(main_meta.get("has_ref_image_tensors"))
            or t_family in ("flux_edit", "qwen_image")
            or has_llm_vis
            or arch in ("flux2", "flux3", "qwen_image", "qwen_image_layered", "lumina2", "omnigen", "minimax_h3_image", "minimax-h3-image")
            or any(
                k in low
                for k in (
                    "flux-3", "flux3", "flux_3", "flux.3",
                    "flux-2", "flux2", "flux_2", "flux.2",
                    "kontext",
                    "qwen-image", "qwen_image", "qwenimage",
                    "minimax-h3-image", "minimax_h3_image", "p-h3-image", "p_h3_image",
                    "omnigen", "lumina-image-2", "lumina2", "moss-image", "moss_image", "fibo-edit",
                )
            )
        )
        if is_multi_ref_edit:
            policy.update({
                "mode": "multi_ref_image",
                "max_images": 4,
                "image_role": "ref_images",
                "supports_strength": False,
                "max_image_side": 1536,
                "summary": "支持 1~4 张多参考图（主体/风格/构图联合参考，自动等比规整防爆显存）",
            })
        elif is_z_image:
            policy.update({
                "mode": "z_image_init",
                "max_images": 1,
                "image_role": "init_img",
                "supports_strength": True,
                "max_image_side": 2048,
                "summary": "最多 1 张参考底图重绘（Z-Image 不支持 -r 多参考图，走潜空间重绘并自动对齐分辨率）",
            })
        else:
            policy.update({
                "mode": "single_init_image",
                "max_images": 1,
                "image_role": "init_img",
                "supports_strength": True,
                "max_image_side": 2048,
                "summary": "最多 1 张参考底图（潜空间加噪重绘，可调重绘幅度并自动对齐目标尺寸）",
            })
        return policy

    if cap == "video_gen":
        if "图片" not in in_mods and "视频" not in in_mods and "语音" not in in_mods:
            policy.update({
                "mode": "t2v_only",
                "summary": "纯文生视频模型（不支持参考图片、视频或音频）",
            })
            return policy

        has_audio_vae = bool(
            rec.get("audio_vae")
            or (
                str(rec.get("audio_vae_path") or "").strip()
                and (not is_local or Path(str(rec.get("audio_vae_path"))).is_file())
            )
        )
        has_audio_enc = bool(
            rec.get("audio_encoder")
            or (
                str(rec.get("audio_encoder_path") or "").strip()
                and (not is_local or Path(str(rec.get("audio_encoder_path"))).is_file())
            )
        )
        is_av_dit = (t_family == "minimax_h3_av" or arch == "ltx2")
        explicit_flf_name = any(k in low for k in ("flf2v", "fl2va", "first-last", "first_last"))
        is_h3_multi_repo = (
            not is_local
            and not explicit_flf_name
            and any(k in low for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3"))
            and not any(k in low for k in ("h3-image", "h3_image"))
        )
        is_ref2va = ("ref2va" in low) or is_h3_multi_repo or (is_av_dit and has_audio_vae and not explicit_flf_name)
        is_ctrl_vid = bool(main_meta.get("has_vace_tensors")) or any(
            k in low for k in ("vace", "fun-control", "fun_control", "control-video", "control_video")
        )
        is_s2v = (
            bool(main_meta.get("has_vid_audio_tensors"))
            or has_audio_enc
            or bool(re.search(r"(?:^|[-_.\s/])s2v(?:$|[-_.\s])", low))
        )
        is_flf = (
            bool(main_meta.get("has_flf_tensors"))
            or explicit_flf_name
            or (is_av_dit and not is_ref2va and "t2v" not in low and "i2v" not in low)
        )

        if is_ref2va:
            policy.update({
                "mode": "ref2va",
                "max_images": 4,
                "image_role": "ref_images",
                "max_image_side": 1280,
                "max_videos": 2,
                "video_role": "ref_videos",
                "max_video_duration_s": 10.0,
                "target_video_fps": 24,
                "max_audios": 2,
                "audio_role": "ref_audios",
                "min_audio_duration_s": 0.5,
                "max_audio_duration_s": 30.0,
                "recommended_audio_s": [2.0, 15.0],
                "summary": "支持最多 4 张参考图 + 2 段参考视频（≤10秒/24fps 自动规整）+ 2 段参考音频",
            })
        elif is_flf:
            policy.update({
                "mode": "first_last_frame",
                "max_images": 2,
                "image_role": "first_last_frame",
                "supports_end_image": True,
                "max_image_side": 1920,
                "summary": "支持首帧图 + 尾帧图（最多 2 张，自动统一宽高比；该变体不支持参考视频）",
            })
        elif is_s2v:
            policy.update({
                "mode": "speech_to_video",
                "max_images": 1,
                "image_role": "first_frame",
                "supports_end_image": False,
                "max_image_side": 1536,
                "max_audios": 1,
                "audio_role": "driving_audio",
                "min_audio_duration_s": 0.5,
                "max_audio_duration_s": 30.0,
                "recommended_audio_s": [2.0, 15.0],
                "summary": "支持 1 张人物首帧图 + 1 段驱动音频（≤30秒，自动转标准 WAV）",
            })
        elif is_ctrl_vid:
            policy.update({
                "mode": "control_video",
                "max_images": 1,
                "image_role": "first_frame",
                "max_image_side": 1536,
                "max_videos": 1,
                "video_role": "control_video",
                "max_video_duration_s": 12.0,
                "summary": "支持 1 张首帧图 + 1 段动作控制视频（≤12秒，自动抽帧转换为兼容序列）",
            })
        else:
            policy.update({
                "mode": "first_frame",
                "max_images": 1,
                "image_role": "first_frame",
                "max_image_side": 1920,
                "summary": "最多 1 张首帧参考图（自动按目标视频宽高比居中对齐）",
            })
        return policy

    if cap == "tts":
        if "语音" in in_mods:
            policy.update({
                "mode": "voice_clone",
                "max_audios": 1,
                "audio_role": "speaker_clone",
                "min_audio_duration_s": 0.8,
                "max_audio_duration_s": 25.0,
                "recommended_audio_s": [3.0, 15.0],
                "summary": "最多 1 段参考人声（建议 3~15 秒，超 25 秒自动截取并清洗为单声道 WAV）",
            })
        else:
            policy.update({
                "mode": "fixed_voice",
                "summary": "固定内嵌音色模型（无需且不支持外部参考人声）",
            })
        return policy

    if cap == "music_gen":
        policy.update({
            "mode": "text_to_music",
            "summary": "歌词与曲风标签输入（不支持外部参考音频或图片）",
        })
        return policy

    if cap == "vision":
        native_ctx = int(main_meta.get("context_length") or 0)
        eff_ctx = int(ctx_size or 0) or native_ctx or 8192
        has_img = "图片" in in_mods
        has_vid = "视频" in in_mods
        has_aud = "语音" in in_mods

        if not has_img and has_aud:
            max_auds = 2 if eff_ctx >= 16384 else 1
            policy.update({
                "mode": "audio_chat",
                "max_images": 0,
                "image_role": "none",
                "max_videos": 0,
                "video_role": "none",
                "max_audios": max_auds,
                "audio_role": "omni_audio",
                "min_audio_duration_s": 0.3,
                "max_audio_duration_s": 60.0,
                "recommended_audio_s": [1.0, 30.0],
                "max_docs": 6,
                "summary": f"支持最多 {max_auds} 段语音输入（≤60秒，自动转 16kHz WAV）+ 6 份文档",
            })
            return policy

        # 从真实 mmproj 二进制头动态推算单张图片的视觉 Token 开销，无二进制几何元数据时回退标准阶梯
        v_qnum = int(mm_meta.get("vision_query_num") or 0)
        v_patch = int(mm_meta.get("vision_patch_size") or 0)
        v_merge = max(1, int(mm_meta.get("vision_merge_size") or 1))
        v_max_px = int(mm_meta.get("vision_max_pixels") or 0)
        v_img_sz = int(mm_meta.get("vision_image_size") or 0)
        v_tiles = int(mm_meta.get("vision_max_tiles") or 0)
        proj_low = str(mm_meta.get("projector_type") or main_meta.get("projector_type") or "").lower()

        est_tokens = 0
        if v_qnum > 0:
            est_tokens = max(128, min(2560, v_qnum * max(1, min(v_tiles or 4, 6))))
        elif v_patch > 0 and (v_max_px > 0 or v_img_sz > 0):
            cell = max(8, v_patch * v_merge)
            is_dyn_res = any(k in proj_low for k in ("qwen", "merger", "pixtral", "gemma4", "internvl", "kimivl", "glm4v"))
            if v_max_px > 0:
                eff_px = min(v_max_px, 1280 * 960)
                est_tokens = max(128, int(round(eff_px / float(cell * cell))))
            elif is_dyn_res:
                est_tokens = max(128, int(round((1280 * 960) / float(cell * cell))))
            else:
                per_tile = max(64, int(round((v_img_sz / float(cell)) ** 2)))
                est_tokens = per_tile * (max(1, min(v_tiles, 4)) if v_tiles > 1 else 1)
            est_tokens = max(128, min(2560, est_tokens))

        if est_tokens > 0:
            vis_budget = max(256, int(eff_ctx * 0.60))
            tier_cap = 8 if eff_ctx <= 4096 else (10 if eff_ctx <= 8192 else (12 if eff_ctx <= 32768 else 16))
            max_imgs = max(1, min(tier_cap, vis_budget // est_tokens))
            frame_cost = max(128, int(round(est_tokens * 0.70)))
            max_vframes = max(4, min(16, vis_budget // frame_cost))
            if v_max_px > 0:
                max_side = max(768, min(2048, int(round((v_max_px * 1.33) ** 0.5))))
            else:
                max_side = 1024 if eff_ctx <= 4096 else (1280 if eff_ctx <= 8192 else 1536)
        else:
            est_tokens = 1024
            if eff_ctx <= 4096:
                max_imgs, max_vframes, max_side = 2, 4, 1024
            elif eff_ctx <= 8192:
                max_imgs, max_vframes, max_side = 4, 6, 1280
            elif eff_ctx <= 32768:
                max_imgs, max_vframes, max_side = 8, 8, 1536
            else:
                max_imgs, max_vframes, max_side = 12, 12, 1536

        max_vids = (2 if eff_ctx >= 32768 else 1) if has_vid else 0
        max_auds = (2 if eff_ctx >= 32768 else 1) if has_aud else 0

        parts_desc = [f"最多 {max_imgs} 张图片"]
        if max_vids > 0:
            parts_desc.append(f"{max_vids} 段视频（自适应抽取 {max_vframes} 帧）")
        if max_auds > 0:
            parts_desc.append(f"{max_auds} 段语音（≤60秒）")
        parts_desc.append("6 份文档")

        policy.update({
            "mode": "omni_chat" if has_aud else ("vision_video_chat" if has_vid else "vision_chat"),
            "max_images": max_imgs,
            "image_role": "vlm",
            "max_image_side": max_side,
            "est_tokens_per_image": est_tokens,
            "max_videos": max_vids,
            "video_role": "vlm_frames" if max_vids > 0 else "none",
            "max_video_duration_s": 300.0 if max_vids > 0 else 0.0,
            "vlm_max_video_frames": max_vframes if max_vids > 0 else 0,
            "max_audios": max_auds,
            "audio_role": "omni_audio" if max_auds > 0 else "none",
            "min_audio_duration_s": 0.3 if max_auds > 0 else 0.0,
            "max_audio_duration_s": 60.0 if max_auds > 0 else 0.0,
            "recommended_audio_s": [1.0, 30.0] if max_auds > 0 else [0.0, 0.0],
            "max_docs": 6,
            "summary": "支持 " + " + ".join(parts_desc) + "（多图自动阶梯缩放防爆上下文）",
        })
        return policy

    # 默认 chat 纯文本模型
    policy.update({
        "mode": "text_chat",
        "max_docs": 6,
        "summary": "纯文本对话模型（最多附加 6 份文档阅读，不支持图片/音视频）",
    })
    return policy


def extract_quant_label(filename: str) -> tuple[str, int, str]:
    up = filename.upper()
    for q_name, score, badge in _QUANT_PATTERNS:
        if q_name in up:
            return q_name, score, badge
    m = re.search(r"([I]?Q\d(?:_[A-Z0-9]+)*|BF16|FP16|F16|F32)", up)
    if m:
        return m.group(1), 60, ""
    return "GGUF", 50, ""


def _extract_video_subvariant(filename: str, capability: str = "") -> tuple[str, str, str]:
    """识别同一仓库内并存的视频功能子变体（如 MiniMax-H3 的 Ref2VA 与 FL2VA，或 Wan 的 T2V / I2V / VACE / S2V）。

    返回 (sub_code, sub_title_zh, sub_pill_hint)。
    """
    if capability and capability != "video_gen":
        return "", "", ""
    low = filename.lower()
    if "ref2va" in low:
        return "Ref2VA", "音视频参考版 (Ref2VA)", "支持视频/多图/音频参考"
    if "fl2va" in low:
        return "FL2VA", "首尾帧版 (FL2VA)", "文生视频 / 首尾双帧"
    if "flf2v" in low:
        return "FLF2V", "首尾帧版 (FLF2V)", "支持首尾双帧"
    if "vace" in low:
        return "VACE", "动作控制版 (VACE)", "支持控制视频"
    if re.search(r"(?:^|[-_.])s2v(?:$|[-_.])", low):
        return "S2V", "语音驱动版 (S2V)", "支持人声驱动"
    if "ti2v" in low:
        return "TI2V", "图文生视频版 (TI2V)", "文生 / 首帧图"
    if "i2v" in low:
        return "I2V", "图生视频版 (I2V)", "支持首帧图"
    if "t2v" in low:
        return "T2V", "纯文生视频版 (T2V)", "仅文字输入"
    return "", "", ""


def _is_ple_or_ngram_gguf(rel_path: str) -> bool:
    """识别独立拆分的逐层词表/知识表分片（PLE / Engram / N-gram，需搭配主模型或 --ple 加载，不可独立运行）。"""
    low = rel_path.replace("\\", "/").lower()
    fname = low.rsplit("/", 1)[-1]
    if any(seg in f"/{low}" for seg in ("/ngram/", "/engram/", "/ple/")):
        return True
    if fname.startswith(("ple-", "ple_", "ngram-", "ngram_", "engram-", "engram_")):
        return True
    if any(
        tok in fname
        for tok in (
            "-ple-", "_ple_", "-ple.", "_ple.",
            "-ngram-", "_ngram_", "-ngram.", "_ngram.",
            "-engram-", "_engram_", "-engram.", "_engram.",
        )
    ):
        return True
    return False


def check_missing_gguf_shards(model_path_str: str, model_record: Optional[dict[str, Any]] = None) -> list[str]:
    """检查模型包完整性：涵盖 -00001-of-0000N.gguf 兄弟分卷、--ple 关联词表分片以及误将附属 PLE 分片当主模型的情况。"""
    if not model_path_str:
        return []
    p = Path(str(model_path_str))
    if _is_ple_or_ngram_gguf(p.name):
        return ["主模型权重文件（当前仅下载了附属词表分片）"]
    if p.is_file():
        hdr = inspect_gguf_file(p)
        if hdr.get("aux_role") == "ple":
            return ["主模型权重文件（当前仅下载了附属词表分片）"]

    missing: list[str] = []
    m = _SHARD_RE.match(p.name)
    if m:
        prefix, _, total_s = m.group(1), m.group(2), m.group(3)
        total_n = int(total_s)
        if total_n > 1:
            for idx in range(1, total_n + 1):
                shard_name = f"{prefix}-{idx:05d}-of-{total_n:05d}.gguf"
                sp = p.parent / shard_name
                if not sp.is_file() or sp.stat().st_size <= 0:
                    missing.append(shard_name)

    if isinstance(model_record, dict):
        expected_ple = str(model_record.get("ple_path") or model_record.get("rel_ple_path") or "").strip()
        if expected_ple:
            ple_p = Path(expected_ple)
            if not ple_p.is_file() and p.parent.is_dir():
                cand_sib = p.parent / ple_p.name
                if not cand_sib.is_file() or cand_sib.stat().st_size <= 0:
                    missing.append(ple_p.name)
    return missing


def _is_auxiliary_gguf(rel_path: str, *, repo_capability: str = "chat") -> bool:
    """识别非独立主模型的附属权重文件（如 mmproj 视觉/语音头、PLE/Engram/N-gram 词表、VAE 解码器、文本编码器、MTP 头、LoRA）。"""
    low = rel_path.replace("\\", "/").lower()
    fname = low.rsplit("/", 1)[-1]
    if low.startswith("old/"):
        return True
    if "mmproj" in fname:
        return True
    if _is_ple_or_ngram_gguf(low):
        return True
    if "/mtp/" in f"/{low}" or fname.startswith(("mtp-", "mtp_")) or "-mtp-" in fname or "_mtp_" in fname:
        return True
    if any(k in fname for k in ("imatrix", "lora", "adapter", "dflash", "eagle", "cvec", "ggml-vocab-", "vocab_only")):
        return True
    if repo_capability in ("image_gen", "video_gen"):
        if any(seg in f"/{low}" for seg in ("/text_encoders/", "/text_encoder/", "/vae/")):
            return True
        if "vae" in fname or fname.startswith(("ae-", "ae_", "ae.")):
            return True
        if any(
            k in fname
            for k in (
                "umt5", "t5xxl", "t5-v1_1", "t5_v1_1",
                "clip_l", "clip_g", "clip-l", "clip-g", "clip_vision", "clip-vision",
                "qwen_3_4b", "qwen2.5-vl", "qwen2_5_vl", "qwen3-vl", "qwen3_vl", "qwen3vl",
                "mistral-small", "mistral_small", "text_encoder", "text-encoder",
            )
        ):
            return True
    return False


def _is_auxiliary_repo(repo_id: str) -> bool:
    low = repo_id.lower().split("/")[-1]
    if low.startswith(("mmproj-", "mmproj_", "mtp-", "mtp_", "ple-", "ple_")) or low.endswith(
        ("-mtp-gguf", "_mtp_gguf", "-ple-gguf", "_ple_gguf", "-engram-gguf", "-ngram-gguf", "-imatrix")
    ):
        return True
    if any(k in low for k in ("-lora", "_lora", "dflash", "-eagle", "_eagle")):
        return True
    return False


_GPU_PROBE_CACHE: dict[str, Any] = {"ts": 0.0, "gpus": None}


def _probe_discrete_gpus() -> list[dict[str, Any]]:
    """跨平台探测独立显卡名称、总显存与空闲显存（支持 NVIDIA nvidia-smi、Linux AMD/Intel sysfs、Windows 64位注册表）。"""
    now_mono = time.monotonic()
    cached_gpus = _GPU_PROBE_CACHE.get("gpus")
    if cached_gpus is not None and (now_mono - float(_GPU_PROBE_CACHE.get("ts") or 0.0)) < 15.0:
        return list(cached_gpus)

    gpus: list[dict[str, Any]] = []
    sys_name = platform.system()

    # 1. NVIDIA (Windows / Linux)：可同时精确拿到总显存与实时空闲显存
    nvsmi = shutil.which("nvidia-smi")
    if nvsmi:
        try:
            res = subprocess.run(
                [nvsmi, "--query-gpu=index,name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 4:
                        tot_gb = round(float(parts[2]) / 1024.0, 1)
                        free_gb = round(float(parts[3]) / 1024.0, 1)
                        if tot_gb >= 1.0:
                            gpus.append({
                                "index": int(parts[0]) if parts[0].isdigit() else len(gpus),
                                "name": parts[1],
                                "vram_gb": tot_gb,
                                "free_vram_gb": free_gb,
                                "vendor": "nvidia",
                            })
        except Exception:
            pass
    if gpus:
        _GPU_PROBE_CACHE["ts"] = now_mono
        _GPU_PROBE_CACHE["gpus"] = list(gpus)
        return gpus

    # 2. Linux AMD Radeon / Instinct / Intel Arc (内核 DRM sysfs，零子进程毫秒级读取)
    if sys_name == "Linux":
        drm_root = Path("/sys/class/drm")
        if drm_root.is_dir():
            for card_dir in sorted(drm_root.glob("card[0-9]*")):
                if "-" in card_dir.name:
                    continue
                tot_f = card_dir / "device" / "mem_info_vram_total"
                used_f = card_dir / "device" / "mem_info_vram_used"
                if not tot_f.is_file():
                    continue
                try:
                    tot_b = int(tot_f.read_text(encoding="utf-8").strip())
                    if tot_b < 1024 * 1024 * 1024:
                        continue
                    used_b = int(used_f.read_text(encoding="utf-8").strip()) if used_f.is_file() else int(tot_b * 0.12)
                    tot_gb = round(tot_b / (1024 ** 3), 1)
                    free_gb = round(max(0.0, (tot_b - used_b) / (1024 ** 3)), 1)
                    prod_f = card_dir / "device" / "product_name"
                    g_name = prod_f.read_text(encoding="utf-8").strip() if prod_f.is_file() else f"独立显卡 ({card_dir.name})"
                    gpus.append({
                        "index": len(gpus),
                        "name": g_name or "Linux 独立显卡",
                        "vram_gb": tot_gb,
                        "free_vram_gb": free_gb,
                        "vendor": "drm",
                    })
                except Exception:
                    pass
        if gpus:
            return gpus

    # 3. Windows AMD Radeon / Intel Arc / 无 nvidia-smi 环境：读取注册表 64 位 qwMemorySize（规避 WMI 32 位 4GB 截断）
    if sys_name == "Windows":
        try:
            import winreg  # type: ignore[import-not-found]

            cls_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as root_key:
                sub_cnt = winreg.QueryInfoKey(root_key)[0]
                for i in range(sub_cnt):
                    sub_name = winreg.EnumKey(root_key, i)
                    if not (len(sub_name) == 4 and sub_name.isdigit()):
                        continue
                    try:
                        with winreg.OpenKey(root_key, sub_name) as sk:
                            desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                            desc_s = str(desc or "").strip()
                            if not desc_s or "basic render" in desc_s.lower() or "virtual" in desc_s.lower():
                                continue
                            mem_val = 0
                            for v_name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                                try:
                                    raw_v, _ = winreg.QueryValueEx(sk, v_name)
                                    if isinstance(raw_v, int) and raw_v > 0:
                                        mem_val = raw_v
                                        break
                                    if isinstance(raw_v, (bytes, bytearray)) and len(raw_v) in (4, 8):
                                        mem_val = int.from_bytes(raw_v, "little", signed=False)
                                        if mem_val > 0:
                                            break
                                except OSError:
                                    continue
                            tot_gb = round(mem_val / (1024 ** 3), 1)
                            if tot_gb >= 1.5:
                                gpus.append({
                                    "index": len(gpus),
                                    "name": desc_s,
                                    "vram_gb": tot_gb,
                                    "free_vram_gb": round(tot_gb * 0.86, 1),
                                    "vendor": "winreg",
                                })
                    except OSError:
                        continue
        except Exception:
            pass
    _GPU_PROBE_CACHE["ts"] = now_mono
    _GPU_PROBE_CACHE["gpus"] = list(gpus)
    return gpus


def detect_hardware_budget(gpu_device_id: int = 0) -> dict[str, Any]:
    """探测本机物理内存与可用 GPU 显存预算（区分 Apple 统一内存、Windows/Linux 独立显卡与纯 CPU）。"""
    vm = psutil.virtual_memory()
    ram_gb = round(vm.total / (1024 ** 3), 1)
    avail_ram_gb = round(vm.available / (1024 ** 3), 1)
    vram_gb = 0.0
    free_vram_gb = 0.0
    gpu_name = ""
    is_unified_memory = False
    sys_name = platform.system()

    if sys_name == "Darwin" and "arm" in (platform.machine() or "").lower():
        is_unified_memory = True
        wired_mb = 0
        try:
            import ctypes

            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            val_i = ctypes.c_int64(0)
            sz_i = ctypes.c_size_t(ctypes.sizeof(val_i))
            if libc.sysctlbyname(b"iogpu.wired_limit_mb", ctypes.byref(val_i), ctypes.byref(sz_i), None, 0) == 0:
                wired_mb = int(val_i.value)
        except Exception:
            wired_mb = 0
        vram_gb = round(wired_mb / 1024.0, 1) if wired_mb >= 2048 else round(ram_gb * 0.70, 1)
        free_vram_gb = round(min(vram_gb, max(avail_ram_gb, ram_gb * 0.62)), 1)
        gpu_name = "Apple 芯片统一内存"
        device_summary = f"Apple 芯片 · {ram_gb:.0f} GB 统一内存"
        effective_fast_gb = vram_gb
        max_hybrid_gb = round(max(effective_fast_gb, ram_gb * 0.78), 1)
    else:
        gpus = _probe_discrete_gpus()
        chosen: Optional[dict[str, Any]] = None
        if gpus:
            for g in gpus:
                if int(g.get("index", -1)) == int(gpu_device_id):
                    chosen = g
                    break
            if chosen is None:
                chosen = max(gpus, key=lambda g: float(g.get("vram_gb") or 0.0))
        if chosen is not None and float(chosen.get("vram_gb") or 0.0) >= 1.5:
            gpu_name = str(chosen["name"])
            vram_gb = float(chosen["vram_gb"])
            free_vram_gb = float(chosen.get("free_vram_gb") or round(vram_gb * 0.86, 1))
            device_summary = f"{gpu_name} ({vram_gb:.0f} GB 显存) + {ram_gb:.0f} GB 内存"
            # 独立显卡机器：「本机流畅」严格以独立显存能否全载为准（不再因 64GB 大内存+8GB 小显存误标纯显存流畅）
            effective_fast_gb = round(vram_gb * 0.90, 1)
            max_hybrid_gb = round(ram_gb * 0.78 + vram_gb * 0.85, 1)
        else:
            device_summary = f"本机内存 {ram_gb:.0f} GB（未检测到独立显卡，使用 CPU / 核显）"
            effective_fast_gb = round(min(6.5, ram_gb * 0.48), 1)
            max_hybrid_gb = round(ram_gb * 0.78, 1)

    recommend_max_file_gb = round(max(0.8, (effective_fast_gb - 0.35) / 1.18), 1)
    return {
        "ram_gb": ram_gb,
        "avail_ram_gb": avail_ram_gb,
        "vram_gb": vram_gb,
        "free_vram_gb": free_vram_gb,
        "is_unified_memory": is_unified_memory,
        "gpu_name": gpu_name or ("通用显卡 / CPU" if sys_name != "Darwin" else "Mac"),
        "device_summary": device_summary,
        "fast_budget_gb": round(effective_fast_gb, 1),
        "hybrid_budget_gb": round(max_hybrid_gb, 1),
        "recommend_max_file_gb": recommend_max_file_gb,
    }


def evaluate_model_fit_detail(
    size_bytes: int,
    hw: dict[str, Any],
    *,
    capability: str = "chat",
) -> dict[str, Any]:
    """根据常驻权重字节数、目标模态引擎（Llama 分层混合 vs SD 分阶段卸载）及显存/内存架构返回精准评估。"""
    if size_bytes <= 0:
        return {
            "tone": "neutral",
            "label": "体积待获取",
            "runtime_gb": 0.0,
            "reason": "正在读取该模型的真实文件大小…",
        }
    file_gb = size_bytes / (1024 ** 3)
    need_gb = round(file_gb * 1.18 + 0.35, 1)
    ram_gb = float(hw.get("ram_gb", 0) or 0)
    vram_gb = float(hw.get("vram_gb", 0) or 0)
    ram_txt = f"{ram_gb:.0f} GB"
    vram_txt = f"{vram_gb:.0f} GB"
    fast_gb = float(hw.get("fast_budget_gb", 0) or 0)
    max_alloc_gb = round(float(hw.get("hybrid_budget_gb", 0) or ram_gb * 0.78), 1)

    is_unified = bool(
        hw.get("is_unified_memory")
        or "统一内存" in str(hw.get("gpu_name") or "")
        or "统一内存" in str(hw.get("device_summary") or "")
    )
    is_discrete_gpu = bool((not is_unified) and vram_gb >= 1.5)
    is_diffusion = capability in ("image_gen", "video_gen")

    # ── 分支 A：Windows / Linux 独立显卡（显存 + 内存双池异构评估） ──
    if is_discrete_gpu:
        if need_gb <= fast_gb:
            return {
                "tone": "ok",
                "label": "本机流畅",
                "runtime_gb": need_gb,
                "reason": f"预计显存占用约 {need_gb} GB（本机独立显存 {vram_txt}），可全载入显卡高速运行",
            }
        if need_gb <= max_alloc_gb:
            if is_diffusion:
                # stable-diffusion.cpp 开启 --offload-to-cpu + --vae-tiling 后，峰值显存约为单阶段活跃权重的 ~48%
                stage_peak_gb = round(need_gb * 0.48, 1)
                if stage_peak_gb <= vram_gb and need_gb <= max(ram_gb * 0.82, vram_gb):
                    return {
                        "tone": "warn",
                        "label": "显存+内存卸载",
                        "runtime_gb": need_gb,
                        "reason": (
                            f"模型总重约 {need_gb} GB 超出独立显存（{vram_txt}），运行时将自动开启 CPU-GPU 分阶段显存卸载"
                            f"（借用系统内存 {ram_txt}），可正常生成但耗时增加"
                        ),
                    }
                return {
                    "tone": "error",
                    "label": "显存不足",
                    "runtime_gb": need_gb,
                    "reason": (
                        f"模型总重约 {need_gb} GB，即使启用内存分层卸载，单阶段峰值（约 {stage_peak_gb} GB）仍超出"
                        f"独立显存上限（{vram_txt}），建议选择更低比特量化版"
                    ),
                }
            return {
                "tone": "warn",
                "label": "显存+内存混合",
                "runtime_gb": need_gb,
                "reason": (
                    f"预计共需约 {need_gb} GB，超出独立显存（{vram_txt}），Llama 引擎将自动把溢出层拆分至系统内存"
                    f"（总内存 {ram_txt}）混合推理，速度低于纯显存运行"
                ),
            }
        return {
            "tone": "error",
            "label": "带不动（显存/内存不足）",
            "runtime_gb": need_gb,
            "reason": (
                f"预计共需约 {need_gb} GB，超出独立显存（{vram_txt}）与安全可用系统内存之和"
                f"（混合上限约 {max_alloc_gb} GB / 总内存 {ram_txt}），加载易失败"
            ),
        }

    # ── 分支 B：Apple Silicon 统一内存 / 纯 CPU 设备 ──
    if need_gb <= fast_gb:
        return {
            "tone": "ok",
            "label": "本机流畅",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存（本机安全可用上限约 {max_alloc_gb} GB），可流畅运行",
        }
    if need_gb <= max_alloc_gb:
        return {
            "tone": "warn",
            "label": "可跑但偏慢",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存，接近本机安全可用上限（约 {max_alloc_gb} GB / 总内存 {ram_txt}），建议关闭大型软件后使用",
        }
    if ram_gb > 0 and need_gb <= ram_gb:
        return {
            "tone": "error",
            "label": "带不动（内存不足）",
            "runtime_gb": need_gb,
            "reason": f"预计常驻约 {need_gb} GB 内存，超出扣除系统预留后的安全上限（约 {max_alloc_gb} GB / 总内存 {ram_txt}），加载易卡顿或失败",
        }
    return {
        "tone": "error",
        "label": "带不动（内存不足）",
        "runtime_gb": need_gb,
        "reason": f"预计常驻约 {need_gb} GB 内存，超出本机物理总内存（{ram_txt}），加载易卡死或失败",
    }


def evaluate_model_fit(size_bytes: int, hw: dict[str, Any], *, capability: str = "chat") -> tuple[str, str]:
    """兼容简版元组返回 ('ok'|'warn'|'error', 提示文案)。"""
    d = evaluate_model_fit_detail(size_bytes, hw, capability=capability)
    return str(d["tone"]), str(d["label"])


@dataclass
class GgufDownloadTask:
    task_id: str
    model_id: str
    title: str
    state: str = "queued"  # queued | downloading | complete | paused | error
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_mbps: float = 0.0
    message: str = "准备下载…"
    repo_id: str = ""
    quant: str = ""
    source: str = "modelscope"
    capability: str = "chat"
    variant: dict[str, Any] = field(default_factory=dict)
    part_files: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)


class GgufModelService:
    """管理官方实时 GGUF 模型目录、断点续传任务与本地已安装模型清单。"""

    _instances: dict[Path, "GgufModelService"] = {}
    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls, config_service) -> "GgufModelService":
        root = Path(config_service.get_data_dir()).resolve()
        with cls._inst_lock:
            svc = cls._instances.get(root)
            if svc is None:
                svc = cls(Path(config_service.get_data_dir()), config_service=config_service)
                cls._instances[root] = svc
            else:
                svc.config_service = config_service
            return svc

    def __init__(self, data_dir: Path, config_service: Any = None) -> None:
        self.data_dir = Path(data_dir)
        self.config_service = config_service
        self.models_root = self.data_dir / "models" / "gguf"
        self.models_root.mkdir(parents=True, exist_ok=True)
        self.feed_cache_file = self.models_root / "feed_cache.json"
        self.size_cache_file = self.models_root / "repo_sizes.json"
        self.meta_cache_file = self.models_root / "repo_meta.json"
        self.installed_file = self.models_root / "installed.json"
        self.download_tasks_file = self.models_root / "download_tasks.json"

        self._lock = threading.RLock()
        self.tasks: dict[str, GgufDownloadTask] = {}
        self._task_listeners: list[Callable[[GgufDownloadTask], None]] = []
        self._installed_mtime_ns: int = -1
        self._installed_cache: list[dict[str, Any]] = []
        self._hw_cache: Optional[dict[str, Any]] = None
        self._meta_cache: dict[str, dict[str, Any]] = self._load_meta_cache()
        self._size_cache: dict[str, int] = self._load_size_cache()
        self._restore_unfinished_downloads()
        self._schedule_legacy_meta_backfill()
        AppLifecycleRegistry.register(f"gguf_dl:{id(self)}", self.cancel_all_downloads)

    def _schedule_legacy_meta_backfill(self) -> None:
        """后台异步为旧版 installed.json 中缺少 gguf_meta 的历史记录补齐并落盘，彻底消除首次切页读盘耗时。"""
        raw = self._load_installed_raw()
        if not any(isinstance(it, dict) and not isinstance(it.get("gguf_meta"), dict) for it in raw):
            return

        def _backfill() -> None:
            try:
                from services.local_ai_engine_service import _enrich_record_gguf_meta

                items = self.list_installed_models()
                dirty = False
                for it in items:
                    if not isinstance(it.get("gguf_meta"), dict) or not it["gguf_meta"].get("_probed"):
                        _enrich_record_gguf_meta(it)
                        dirty = True
                if dirty:
                    with self._lock:
                        self._save_installed_raw(items)
                        self._installed_cache = items
                        self._installed_mtime_ns = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            except Exception:
                pass

        threading.Thread(target=_backfill, daemon=True, name="gguf-meta-backfill").start()

    def add_task_listener(self, cb: Callable[[GgufDownloadTask], None]) -> None:
        with self._lock:
            if cb not in self._task_listeners:
                self._task_listeners.append(cb)

    def _notify_task_listeners(self, task: GgufDownloadTask) -> None:
        with self._lock:
            listeners = list(self._task_listeners)
        for fn in listeners:
            try:
                fn(task)
            except Exception:
                pass

    def _save_unfinished_tasks_unlocked(self) -> None:
        rows: list[dict[str, Any]] = []
        for t in self.tasks.values():
            if t.state == "complete":
                continue
            rows.append({
                "task_id": t.task_id,
                "model_id": t.model_id,
                "title": t.title,
                "state": "paused" if t.state in ("queued", "downloading") else t.state,
                "downloaded_bytes": int(t.downloaded_bytes),
                "total_bytes": int(t.total_bytes),
                "repo_id": t.repo_id,
                "quant": t.quant,
                "source": t.source,
                "capability": t.capability,
                "variant": t.variant,
                "part_files": list(t.part_files),
            })
        try:
            self.models_root.mkdir(parents=True, exist_ok=True)
            tmp = self.download_tasks_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.download_tasks_file)
        except Exception:
            pass

    def _calc_variant_disk_progress(self, repo_id: str, variant: dict[str, Any]) -> tuple[int, list[str]]:
        if not repo_id:
            return 0, []
        slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
        dest_dir = self.models_root / slug
        if not dest_dir.is_dir():
            return 0, []
        got = 0
        parts: list[str] = []
        files_meta = list(variant.get("files") or [])
        for sk in ("mmproj", "ple", "vae", "audio_vae", "te", "llm_vision", "embeddings_connectors", "clip_l", "clip_g", "clip_vision"):
            if isinstance(variant.get(sk), dict):
                files_meta.append(variant[sk])
        for fm in files_meta:
            fname = Path(str(fm.get("path") or "")).name
            if not fname:
                continue
            fp = dest_dir / fname
            pp = dest_dir / f"{fname}.part"
            if fp.is_file():
                got += fp.stat().st_size
            elif pp.is_file():
                got += pp.stat().st_size
                parts.append(str(pp))
        return got, parts

    def _restore_unfinished_downloads(self) -> None:
        installed_ids = {
            str(x.get("id") or "")
            for x in self._load_installed_raw()
            if not check_missing_gguf_shards(str(x.get("model_path") or ""), x)
        }
        restored_part_paths: set[Path] = set()
        if self.download_tasks_file.is_file():
            try:
                saved = json.loads(self.download_tasks_file.read_text(encoding="utf-8"))
                if isinstance(saved, list):
                    for item in saved:
                        if not isinstance(item, dict):
                            continue
                        mid = str(item.get("model_id") or "").strip()
                        if not mid or mid in installed_ids:
                            continue
                        rid = str(item.get("repo_id") or (mid.rsplit(":", 1)[0] if ":" in mid else "")).strip()
                        quant = str(item.get("quant") or (mid.rsplit(":", 1)[1] if ":" in mid else "")).strip()
                        var = item.get("variant") if isinstance(item.get("variant"), dict) else {}
                        tot = int(item.get("total_bytes") or var.get("total_bytes") or 0)
                        got, parts = self._calc_variant_disk_progress(rid, var) if var else (int(item.get("downloaded_bytes") or 0), [])
                        for p_str in (item.get("part_files") or []):
                            pp = Path(str(p_str))
                            if pp.is_file():
                                restored_part_paths.add(pp.resolve())
                                if str(pp) not in parts:
                                    parts.append(str(pp))
                                if not var:
                                    got = max(got, pp.stat().st_size)
                        for p_str in parts:
                            try:
                                restored_part_paths.add(Path(p_str).resolve())
                            except Exception:
                                pass
                        if got <= 0 and not parts:
                            continue
                        prog = min(0.99, got / tot) if tot > 0 else 0.0
                        self.tasks[mid] = GgufDownloadTask(
                            task_id=str(item.get("task_id") or uuid.uuid4().hex[:8]),
                            model_id=mid,
                            title=str(item.get("title") or f"{rid.split('/')[-1]} ({quant})"),
                            state="paused",
                            progress=prog,
                            downloaded_bytes=got,
                            total_bytes=tot,
                            message="已暂停（保留断点进度，点击「继续下载」即可续传）",
                            repo_id=rid,
                            quant=quant,
                            source=str(item.get("source") or "modelscope"),
                            capability=str(item.get("capability") or infer_repo_capability(rid)),
                            variant=var,
                            part_files=parts,
                        )
            except Exception:
                pass

        # 自动扫描磁盘上历史遗留的孤立 *.gguf.part 分片，纳入下载管理以便续传或一键清理
        if self.models_root.is_dir():
            for sub in sorted(self.models_root.iterdir()):
                if not sub.is_dir() or sub.name.startswith("."):
                    continue
                orphan_parts = [
                    p for p in sorted(sub.glob("*.gguf.part"))
                    if p.is_file() and p.resolve() not in restored_part_paths
                ]
                if not orphan_parts:
                    continue
                rid_guess = sub.name.replace("__", "/", 1) if "__" in sub.name else sub.name
                for pp in orphan_parts:
                    gguf_name = pp.name[:-5]  # 去除 .part
                    if _is_auxiliary_gguf(gguf_name):
                        continue
                    quant_lbl, _, _ = extract_quant_label(gguf_name)
                    quant_key = quant_lbl or Path(gguf_name).stem
                    mid = f"{rid_guess}:{quant_key}"
                    if mid in self.tasks or mid in installed_ids:
                        continue
                    p_bytes = pp.stat().st_size
                    cached_meta = self.get_cached_repo_meta(rid_guess) or {}
                    cap_guess = str(cached_meta.get("capability") or infer_repo_capability(rid_guess))
                    seed_hit = next((r for r in OFFICIAL_SEED_REPOS if r["repo_id"].lower() == rid_guess.lower()), None)
                    src_guess = str(seed_hit["source"]) if seed_hit else "modelscope"
                    tot_guess = self.get_cached_repo_size(rid_guess)
                    prog_guess = min(0.95, p_bytes / tot_guess) if tot_guess > p_bytes else 0.0
                    self.tasks[mid] = GgufDownloadTask(
                        task_id=uuid.uuid4().hex[:8],
                        model_id=mid,
                        title=f"{rid_guess.split('/')[-1]} ({quant_key})",
                        state="paused",
                        progress=prog_guess,
                        downloaded_bytes=p_bytes,
                        total_bytes=tot_guess if tot_guess >= p_bytes else 0,
                        message="检测到未完成的下载缓存，可继续断点下载或清理",
                        repo_id=rid_guess,
                        quant=quant_key,
                        source=src_guess,
                        capability=cap_guess,
                        variant={},
                        part_files=[str(pp)],
                    )

    def list_unfinished_tasks(self) -> list[GgufDownloadTask]:
        with self._lock:
            installed_ids = {
                str(x.get("id") or "")
                for x in self._load_installed_raw()
                if not check_missing_gguf_shards(str(x.get("model_path") or ""), x)
            }
            order = {"downloading": 0, "queued": 1, "paused": 2, "error": 3}
            items = [
                t for t in self.tasks.values()
                if t.state in ("queued", "downloading", "paused", "error") and t.model_id not in installed_ids
            ]
            items.sort(key=lambda x: (order.get(x.state, 9), x.title.lower()))
            return items

    def _load_meta_cache(self) -> dict[str, dict[str, Any]]:
        if not self.meta_cache_file.is_file():
            return {}
        try:
            raw = json.loads(self.meta_cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out: dict[str, dict[str, Any]] = {}
                for k, v in raw.items():
                    if not (isinstance(v, dict) and int(v.get("schema_v") or 0) >= 3):
                        continue
                    kl = str(k).lower()
                    # 自动修复旧版本缓存中被误标为 chat 的明确非文本模态仓库（如 MiniMax-H3 / MiniMax-H3-Image）
                    if str(v.get("capability") or "chat") == "chat":
                        re_cap = infer_repo_capability(kl)
                        if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            v = dict(v)
                            v["capability"] = re_cap
                            v["io_modalities"] = resolve_model_io_modalities({
                                "repo_id": kl,
                                "capability": re_cap,
                                "has_mmproj": bool(v.get("has_mmproj")),
                                "_size_probed": True,
                            })
                    elif str(v.get("capability") or "") == "svg":
                        re_io = resolve_model_io_modalities({
                            "repo_id": kl,
                            "capability": "svg",
                            "has_mmproj": bool(v.get("has_mmproj")),
                            "_size_probed": True,
                        })
                        if (v.get("io_modalities") or {}).get("inputs") != re_io.get("inputs"):
                            v = dict(v)
                            v["io_modalities"] = re_io
                    elif str(v.get("capability") or "") == "video_gen" and int(v.get("schema_v") or 0) < 4:
                        if any(k in kl for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3")):
                            # 让旧版仅采样了前 4 个 fl2va 文件的 H3 缓存自动失效重探，立即恢复 Ref2VA 视频输入标记
                            continue
                    out[kl] = v
                return out
        except Exception:
            pass
        return {}

    def _record_repo_meta(
        self,
        repo_id: str,
        capability: str,
        has_mmproj: bool,
        io_spec: dict[str, Any],
        *,
        resident_bytes: int = 0,
        no_variants: bool = False,
    ) -> None:
        with self._lock:
            self._meta_cache[repo_id.lower()] = {
                "capability": capability,
                "has_mmproj": bool(has_mmproj),
                "io_modalities": io_spec,
                "resident_bytes": int(resident_bytes or 0),
                "no_variants": bool(no_variants),
                "schema_v": 4,
            }
            try:
                self.meta_cache_file.write_text(
                    json.dumps(self._meta_cache, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def get_cached_repo_meta(self, repo_id: str) -> Optional[dict[str, Any]]:
        return self._meta_cache.get(repo_id.lower())

    def _load_size_cache(self) -> dict[str, int]:
        seed_keys = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        out: dict[str, int] = {
            r["repo_id"].lower(): int(r["rec_bytes"])
            for r in OFFICIAL_SEED_REPOS
            if int(r.get("rec_bytes") or 0) > 0
        }
        if self.size_cache_file.is_file():
            try:
                raw = json.loads(self.size_cache_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        kl = str(k).lower()
                        c_meta = self._meta_cache.get(kl)
                        if (
                            isinstance(v, int)
                            and v > 0
                            and (kl in seed_keys or (c_meta is not None and not c_meta.get("no_variants")))
                        ):
                            out[kl] = v
            except Exception:
                pass
        return out

    def _clear_repo_size(self, repo_id: str) -> None:
        with self._lock:
            if self._size_cache.pop(repo_id.lower(), None) is not None:
                try:
                    self.size_cache_file.write_text(
                        json.dumps(self._size_cache, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass

    def _record_repo_size(self, repo_id: str, size_bytes: int) -> None:
        if size_bytes <= 0:
            return
        with self._lock:
            self._size_cache[repo_id.lower()] = int(size_bytes)
            try:
                self.size_cache_file.write_text(
                    json.dumps(self._size_cache, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def get_cached_repo_size(self, repo_id: str) -> int:
        return int(self._size_cache.get(repo_id.lower(), 0))

    def hardware_info(self) -> dict[str, Any]:
        if self._hw_cache is None:
            self._hw_cache = detect_hardware_budget()
        return self._hw_cache

    # ── 已安装模型清单持久化 ──

    def _load_installed_raw(self) -> list[dict[str, Any]]:
        if not self.installed_file.is_file():
            return []
        try:
            data = json.loads(self.installed_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_installed_raw(self, items: list[dict[str, Any]]) -> None:
        self.models_root.mkdir(parents=True, exist_ok=True)
        tmp = self.installed_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.installed_file)
        self._installed_mtime_ns = -1

    @staticmethod
    def _extract_gguf_rel_subpath(raw_path: str) -> str:
        """从旧绝对路径中提取相对于 models/gguf/ 的子路径，供目录迁移后自动重定位。"""
        norm = str(raw_path or "").replace("\\", "/")
        marker = "/models/gguf/"
        idx = norm.rfind(marker)
        if idx >= 0:
            return norm[idx + len(marker):].lstrip("/")
        return ""

    def _resolve_stored_file(self, raw_path: str, rel_hint: str = "") -> Optional[Path]:
        if raw_path:
            p = Path(raw_path)
            if p.is_file() and p.stat().st_size > 0:
                return p
        for cand_rel in (rel_hint, self._extract_gguf_rel_subpath(raw_path)):
            if cand_rel:
                rebased = self.models_root / cand_rel
                if rebased.is_file() and rebased.stat().st_size > 0:
                    return rebased
        return None

    def list_installed_models(self) -> list[dict[str, Any]]:
        with self._lock:
            cur_mtime = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            if (
                cur_mtime == self._installed_mtime_ns
                and (not self._installed_cache or all(Path(str(x.get("model_path") or "")).is_file() for x in self._installed_cache))
            ):
                for cached_it in self._installed_cache:
                    cached_it["missing_shards"] = check_missing_gguf_shards(
                        str(cached_it.get("model_path") or ""), cached_it
                    )
                return list(self._installed_cache)

            raw = self._load_installed_raw()
            valid: list[dict[str, Any]] = []
            changed = False
            for item in raw:
                mp = self._resolve_stored_file(
                    str(item.get("model_path") or ""),
                    str(item.get("rel_model_path") or ""),
                )
                if mp is not None:
                    if str(mp) != str(item.get("model_path") or ""):
                        item["model_path"] = str(mp)
                        changed = True
                    # 同步重定位分卷列表
                    old_shards = list(item.get("shard_paths") or [])
                    if old_shards:
                        new_shards: list[str] = []
                        for sp in old_shards:
                            rp = self._resolve_stored_file(str(sp))
                            new_shards.append(str(rp) if rp is not None else str(sp))
                        if new_shards != old_shards:
                            item["shard_paths"] = new_shards
                            changed = True
                    mm = str(item.get("mmproj_path") or "")
                    if mm or item.get("rel_mmproj_path"):
                        mm_resolved = self._resolve_stored_file(mm, str(item.get("rel_mmproj_path") or ""))
                        new_mm = str(mm_resolved) if mm_resolved is not None else ""
                        if new_mm != mm:
                            item["mmproj_path"] = new_mm
                            changed = True
                    for aux_key, rel_key in (
                        ("ple_path", "rel_ple_path"),
                        ("vae_path", "rel_vae_path"),
                        ("audio_vae_path", "rel_audio_vae_path"),
                        ("te_path", "rel_te_path"),
                        ("llm_vision_path", "rel_llm_vision_path"),
                        ("embeddings_connectors_path", "rel_embeddings_connectors_path"),
                        ("clip_l_path", "rel_clip_l_path"),
                        ("clip_g_path", "rel_clip_g_path"),
                        ("clip_vision_path", "rel_clip_vision_path"),
                    ):
                        raw_aux = str(item.get(aux_key) or "")
                        if raw_aux or item.get(rel_key):
                            aux_res = self._resolve_stored_file(raw_aux, str(item.get(rel_key) or ""))
                            new_aux = str(aux_res) if aux_res is not None else ""
                            if new_aux != raw_aux:
                                item[aux_key] = new_aux
                                changed = True
                    # 自动纠正历史版本误标为 chat 的已安装模型（如 MiniMax-H3 / MiniMax-H3-Image），尊重用户手动指定的能力类型
                    if str(item.get("capability") or "chat") == "chat" and not item.get("capability_manual"):
                        probe_name = f"{item.get('repo_id') or ''} {mp.stem}"
                        live_m = inspect_gguf_file(mp) if mp.is_file() else {}
                        eff_m = (
                            {**(item.get("gguf_meta") or {}), **live_m}
                            if live_m.get("valid_gguf")
                            else (item.get("gguf_meta") if isinstance(item.get("gguf_meta"), dict) else None)
                        )
                        mm_cur = str(item.get("mmproj_path") or "").strip()
                        has_mm_f = bool(mm_cur and Path(mm_cur).is_file())
                        live_mm = inspect_gguf_file(Path(mm_cur)) if has_mm_f else None
                        re_cap = resolve_dynamic_capability(
                            probe_name,
                            main_meta=eff_m,
                            mmproj_meta=live_mm,
                            has_mmproj_file=has_mm_f,
                        )
                        if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            item["capability"] = re_cap
                            changed = True
                    item["missing_shards"] = check_missing_gguf_shards(str(item.get("model_path") or ""), item)
                    item["io_modalities"] = resolve_model_io_modalities(item)
                    item["reference_policy"] = resolve_model_reference_policy(item)
                    valid.append(item)
                else:
                    changed = True
            if changed:
                self._save_installed_raw(valid)
                cur_mtime = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            self._installed_cache = valid
            self._installed_mtime_ns = cur_mtime
            return list(valid)

    def get_installed_model(self, model_id: str) -> Optional[dict[str, Any]]:
        for m in self.list_installed_models():
            if m.get("id") == model_id:
                return m
        return None

    def update_installed_model_capability(self, model_id: str, capability: str) -> bool:
        """允许为自定义/微调模型手动修正模态用途（如将通用 LLM 切换为 svg 矢量图标模式）。"""
        with self._lock:
            items = self._load_installed_raw()
            updated = False
            for item in items:
                if item.get("id") == model_id:
                    item["capability"] = capability
                    item["capability_manual"] = True
                    updated = True
                    break
            if updated:
                self._save_installed_raw(items)
            return updated

    def total_disk_usage_bytes(self) -> int:
        total = 0
        if self.models_root.is_dir():
            for f in self.models_root.rglob("*"):
                if f.is_file():
                    total += f.stat().st_size
        return total

    def delete_installed_model(self, model_id: str, *, active_model_id: str = "") -> bool:
        if active_model_id and model_id == active_model_id:
            raise RuntimeError("该模型正在运行中，请先点击「卸载显存」后再删除")
        with self._lock:
            t = self.tasks.get(model_id)
            if t and t.state in ("queued", "downloading"):
                raise RuntimeError("该模型正在下载中，请先暂停或取消下载")
            items = self._load_installed_raw()
            target = next((x for x in items if x.get("id") == model_id), None)
            if target is None:
                return False
            remaining = [x for x in items if x.get("id") != model_id]
            if target.get("managed", True):
                def _record_files(rec_obj: dict[str, Any]) -> tuple[str, ...]:
                    return (
                        *(rec_obj.get("shard_paths") or [rec_obj.get("model_path")]),
                        rec_obj.get("mmproj_path") or "",
                        rec_obj.get("ple_path") or "",
                        rec_obj.get("vae_path") or "",
                        rec_obj.get("audio_vae_path") or "",
                        rec_obj.get("te_path") or "",
                        rec_obj.get("llm_vision_path") or "",
                        rec_obj.get("embeddings_connectors_path") or "",
                        rec_obj.get("clip_l_path") or "",
                        rec_obj.get("clip_g_path") or "",
                        rec_obj.get("clip_vision_path") or "",
                    )

                for p_str in _record_files(target):
                    if not p_str:
                        continue
                    # 保护被其他已安装量化版本共用的 mmproj / VAE / 编码器文件
                    still_used = any(p_str in _record_files(o) for o in remaining)
                    if not still_used:
                        p = Path(p_str)
                        if p.is_file() and p.resolve().is_relative_to(self.models_root.resolve()):
                            p.unlink(missing_ok=True)
                parent_dir = Path(str(target.get("model_path", ""))).parent
                if (
                    parent_dir.is_dir()
                    and parent_dir != self.models_root
                    and parent_dir.resolve().is_relative_to(self.models_root.resolve())
                    and not any(parent_dir.iterdir())
                ):
                    parent_dir.rmdir()
            self._save_installed_raw(remaining)
            return True

    def import_local_gguf(
        self,
        model_path: Path,
        *,
        mmproj_path: Optional[Path] = None,
        capability: str = "auto",
    ) -> dict[str, Any]:
        """零拷贝挂载本机已有的 .gguf 文件（不重复复制占用磁盘）。"""
        mp = Path(model_path).expanduser().resolve()
        if not mp.is_file() or mp.suffix.lower() != ".gguf":
            raise ValueError("请选择有效的 .gguf 模型文件")

        main_meta = inspect_gguf_file(mp)
        if main_meta.get("aux_role") == "ple" or _is_ple_or_ngram_gguf(mp.name):
            raise ValueError(
                f"所选文件 ({mp.name}) 为附属 PLE/Engram 词表分片，不能单独运行；请选择主模型权重 .gguf 文件（同目录下的词表与 mmproj 会自动配对挂载）。"
            )

        mmp_str = ""
        ple_str = ""
        vae_str = ""
        te_str = ""
        te_kind = ""
        clip_l_str = ""
        clip_g_str = ""
        clip_vis_str = ""

        siblings = sorted(p for p in mp.parent.glob("*.gguf") if p.is_file() and p != mp)
        if mmproj_path:
            mmp = Path(mmproj_path).expanduser().resolve()
            if mmp.is_file():
                mmp_str = str(mmp)

        for sib in siblings:
            s_low = sib.name.lower()
            s_meta = inspect_gguf_file(sib)
            role = s_meta.get("aux_role") or ""
            if not mmp_str and (role.startswith("mmproj") or "mmproj" in s_low):
                mmp_str = str(sib)
            elif not ple_str and (role == "ple" or _is_ple_or_ngram_gguf(s_low)):
                ple_str = str(sib)
            elif not vae_str and (role == "vae" or "vae" in s_low or s_low.startswith(("ae-", "ae_", "ae."))):
                vae_str = str(sib)
            elif not clip_vis_str and (role == "clip_vision" or "clip_vision" in s_low or "clip-vision" in s_low):
                clip_vis_str = str(sib)
            elif not clip_l_str and (role == "clip_l" or "clip_l" in s_low or "clip-l" in s_low):
                clip_l_str = str(sib)
            elif not clip_g_str and (role == "clip_g" or "clip_g" in s_low or "clip-g" in s_low):
                clip_g_str = str(sib)
            elif not te_str and (
                role == "t5xxl"
                or any(k in s_low for k in ("umt5", "t5xxl", "t5-v1_1", "t5_v1_1", "qwen_3_4b", "qwen2.5-vl", "mistral-small"))
            ):
                te_str = str(sib)
                te_kind = "llm" if any(k in s_low for k in ("qwen", "mistral", "llama")) and role != "t5xxl" else "t5xxl"

        mm_meta = inspect_gguf_file(Path(mmp_str)) if mmp_str else {}
        if capability and capability != "auto":
            cap = capability
        else:
            cap = resolve_dynamic_capability(
                f"{mp.parent.name}/{mp.stem}",
                main_meta=main_meta,
                mmproj_meta=mm_meta,
                has_mmproj_file=bool(mmp_str),
            )

        quant, _, _ = extract_quant_label(mp.name)
        aux_paths = [p for p in (mmp_str, ple_str, vae_str, te_str, clip_l_str, clip_g_str, clip_vis_str) if p]
        sz = mp.stat().st_size + sum(Path(ap).stat().st_size for ap in aux_paths if Path(ap).is_file())
        entry_id = f"local:{mp.stem}"

        record = {
            "id": entry_id,
            "title": mp.stem,
            "repo_id": mp.parent.name,
            "source": "local",
            "capability": cap,
            "capability_manual": bool(capability and capability != "auto"),
            "quant": quant,
            "model_path": str(mp),
            "shard_paths": [str(mp)],
            "mmproj_path": mmp_str,
            "ple_path": ple_str,
            "vae_path": vae_str,
            "te_path": te_str,
            "te_kind": te_kind,
            "clip_l_path": clip_l_str,
            "clip_g_path": clip_g_str,
            "clip_vision_path": clip_vis_str,
            "gguf_meta": {
                "_probed": True,
                "valid_gguf": bool(main_meta.get("valid_gguf")),
                "architecture": main_meta.get("architecture", ""),
                "context_length": main_meta.get("context_length", 0),
                "has_chat_template": main_meta.get("has_chat_template", False),
                "supports_thinking_kwarg": main_meta.get("supports_thinking_kwarg", False),
                "has_audio_encoder": bool(mm_meta.get("has_audio_encoder")),
                "has_gen_audio_encoder": bool(mm_meta.get("has_gen_audio_encoder")),
                "has_input_audio_encoder": bool(mm_meta.get("has_input_audio_encoder")),
                "has_speaker_encoder": bool(mm_meta.get("has_speaker_encoder") or main_meta.get("has_speaker_encoder")),
                "diffusion_layout": main_meta.get("diffusion_layout", ""),
                "tensor_family": main_meta.get("tensor_family", ""),
                "has_guidance_embed": main_meta.get("has_guidance_embed", False),
                "languages": mm_meta.get("languages") or main_meta.get("languages") or [],
                "embedded_voices": mm_meta.get("embedded_voices") or main_meta.get("embedded_voices") or [],
            },
            "size_bytes": sz,
            "remote_sha256": "",
            "update_available": False,
            "managed": False,
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        record["io_modalities"] = resolve_model_io_modalities(record)
        record["reference_policy"] = resolve_model_reference_policy(record)
        with self._lock:
            items = [x for x in self._load_installed_raw() if x.get("id") != entry_id]
            items.insert(0, record)
            self._save_installed_raw(items)
        return record

    def scan_external_gguf_candidates(self) -> list[Path]:
        """扫描本机常见模型目录（如 ~/.lmstudio/models）供一键零拷贝导入。"""
        home = Path.home()
        roots = [
            home / ".lmstudio" / "models",
            home / ".cache" / "lm-studio" / "models",
        ]
        already = {str(Path(m["model_path"]).resolve()) for m in self.list_installed_models()}
        found: list[Path] = []
        for r in roots:
            if not r.is_dir():
                continue
            for p in r.rglob("*.gguf"):
                if _is_auxiliary_gguf(p.name):
                    continue
                m_sh = _SHARD_RE.match(p.name)
                if m_sh and int(m_sh.group(2)) != 1:
                    continue
                rp = str(p.resolve())
                if rp not in already:
                    found.append(p)
                if len(found) >= 30:
                    return found
        return found

    # ── 官方实时 GGUF 模型市场同步（ModelScope 主源 + HuggingFace 辅源） ──

    def _query_modelscope_gguf(self, keyword: str, *, page_size: int = 24) -> list[dict[str, Any]]:
        r = httpx.put(
            "https://www.modelscope.cn/api/v1/dolphin/models",
            json={
                "PageSize": page_size,
                "PageNumber": 1,
                "SortBy": "Default",
                "SingleCriterion": [],
                "Name": keyword,
            },
            timeout=7.0,
            headers={"User-Agent": "MTools-Desktop"},
        )
        r.raise_for_status()
        models = r.json().get("Data", {}).get("Model", {}).get("Models", []) or []
        out: list[dict[str, Any]] = []
        for m in models:
            org = str(m.get("Path") or "").strip()
            name = str(m.get("Name") or "").strip()
            if not org or not name:
                continue
            repo_id = f"{org}/{name}"
            if _is_auxiliary_repo(repo_id):
                continue
            if "gguf" not in repo_id.lower() and "gguf" not in keyword.lower():
                continue
            dl = int(m.get("Downloads") or 0)
            if dl < 5 and org.lower() not in TRUSTED_GGUF_ORGS and keyword.upper() == "GGUF":
                continue
            desc = str(m.get("ChineseName") or m.get("Description") or "").strip()
            ms_tags = _normalize_tags([*(m.get("Tags") or []), *(m.get("Tasks") or []), m.get("Task")])
            out.append({
                "repo_id": repo_id,
                "source": "modelscope",
                "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                "org": org,
                "capability": infer_repo_capability(repo_id, ms_tags),
                "tags": ms_tags,
                "downloads": dl,
                "summary": desc[:90] if desc else "支持离线本地运行的 AI 模型",
            })
        return out

    def get_hf_mirror_url(self) -> str:
        """读取用户配置的国内 HuggingFace 镜像站地址（支持软件配置与系统 HF_ENDPOINT 环境变量）。"""
        cfg_val = ""
        if self.config_service is not None:
            try:
                cfg_val = str(self.config_service.get_config_value("local_ai_hf_mirror", "") or "").strip()
            except Exception:
                cfg_val = ""
        env_val = str(os.environ.get("HF_ENDPOINT") or "").strip()
        chosen = (cfg_val or env_val or "https://hf-mirror.com").rstrip("/")
        if chosen and not chosen.startswith(("http://", "https://")):
            chosen = f"https://{chosen}"
        return chosen or "https://hf-mirror.com"

    def _get_hf_hosts(self) -> list[str]:
        mirror = self.get_hf_mirror_url()
        hosts: list[str] = []
        for h in (mirror, "https://hf-mirror.com", "https://huggingface.co"):
            clean = h.rstrip("/")
            if clean and clean not in hosts:
                hosts.append(clean)
        return hosts

    def _query_huggingface_gguf(self, keyword: str, *, limit: int = 20) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "filter": "gguf",
            "sort": "trendingScore",
            "direction": "-1",
            "limit": str(limit),
        }
        if keyword and keyword.upper() != "GGUF":
            params["search"] = keyword
        for host in self._get_hf_hosts():
            try:
                r = httpx.get(
                    f"{host}/api/models",
                    params=params,
                    timeout=5.0,
                    follow_redirects=True,
                    headers={"User-Agent": "MTools-Desktop"},
                )
                if r.status_code != 200:
                    continue
                out: list[dict[str, Any]] = []
                for m in r.json():
                    repo_id = str(m.get("id") or "").strip()
                    if "/" not in repo_id or _is_auxiliary_repo(repo_id):
                        continue
                    org, name = repo_id.split("/", 1)
                    dl = int(m.get("downloads") or 0)
                    tags = _normalize_tags([*(m.get("tags") or []), m.get("pipeline_tag")])
                    out.append({
                        "repo_id": repo_id,
                        "source": "huggingface",
                        "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                        "org": org,
                        "capability": infer_repo_capability(repo_id, tags),
                        "tags": tags,
                        "downloads": dl,
                        "summary": "支持离线本地运行的社区热门模型",
                    })
                return out
            except Exception:
                continue
        return []

    def fetch_official_feed(
        self,
        *,
        category: str = "all",
        query: str = "",
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        q = (query or "").strip()
        def _attach_fit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            hw = self.hardware_info()
            seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
            for it in rows:
                rid_low = it["repo_id"].lower()
                c_meta = self.get_cached_repo_meta(it["repo_id"])
                no_vars = bool(c_meta.get("no_variants")) if c_meta else False
                if no_vars:
                    sz = 0
                    res_sz = 0
                elif c_meta is not None or rid_low in seed_ids:
                    sz = int(it.get("rec_bytes") or 0) or self.get_cached_repo_size(it["repo_id"])
                    res_sz = int(c_meta.get("resident_bytes") or 0) if c_meta else 0
                else:
                    sz = 0
                    res_sz = 0
                it["rec_bytes"] = sz
                it["resident_bytes"] = res_sz if res_sz > 0 else sz
                it["no_variants"] = no_vars
                item_tags = _normalize_tags(it.get("tags"))
                inferred_fresh = infer_repo_capability(it["repo_id"], item_tags)
                if it.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and inferred_fresh in _SPECIFIC_MODAL_CAPABILITIES:
                    it["capability"] = inferred_fresh
                if c_meta:
                    cached_cap = str(c_meta.get("capability") or "")
                    cur_cap = str(it.get("capability") or "chat")
                    if cur_cap in _SPECIFIC_MODAL_CAPABILITIES:
                        if cached_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            it["capability"] = cached_cap
                    elif cached_cap:
                        it["capability"] = cached_cap
                fit = evaluate_model_fit_detail(
                    it["resident_bytes"],
                    hw,
                    capability=str(it.get("capability") or "chat"),
                )
                it["fit_tone"] = "neutral" if no_vars else fit["tone"]
                it["fit_label"] = "不可独立运行" if no_vars else fit["label"]
                if c_meta:
                    cached_cap = str(c_meta.get("capability") or "")
                    it["has_mmproj"] = bool(c_meta.get("has_mmproj"))
                    if it["capability"] != cached_cap:
                        it["io_modalities"] = resolve_model_io_modalities({**it, "_size_probed": True})
                    else:
                        it["io_modalities"] = c_meta.get("io_modalities") or resolve_model_io_modalities(it)
                    it["_size_probed"] = (sz > 0) or no_vars
                else:
                    if rid_low not in seed_ids and it.get("capability") == "vision":
                        # 历史 feed_cache 中被旧规则误标为 vision 的非显式 VL 仓库立即纠正
                        it["capability"] = infer_repo_capability(it["repo_id"], item_tags)
                    it["io_modalities"] = resolve_model_io_modalities(it)
            return rows

        # 无搜索词时优先使用 4 小时内的新鲜缓存，避免每次切标签重复请求网络
        if not q and not force_refresh and self.feed_cache_file.is_file():
            try:
                cached = json.loads(self.feed_cache_file.read_text(encoding="utf-8"))
                if (
                    int(cached.get("schema_v") or 0) >= 3
                    and time.time() - float(cached.get("ts") or 0) < 14400
                    and cached.get("items")
                ):
                    items = _attach_fit(cached["items"])
                    return [x for x in items if category == "all" or x.get("capability") == category]
            except Exception:
                pass

        merged_by_key: dict[str, dict[str, Any]] = {}
        seed_keys = {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}

        def _add_many(rows: list[dict[str, Any]], *, prefer: bool = False) -> None:
            for it in rows:
                norm_key = it["repo_id"].lower()
                existing = merged_by_key.get(norm_key)
                if existing is None:
                    merged_by_key[norm_key] = dict(it)
                else:
                    merged_tags = _normalize_tags([*(existing.get("tags") or []), *(it.get("tags") or [])])
                    if prefer:
                        # 保留种子库中已经校准的友好中文标题、简介与体积
                        merged = dict(it)
                        if existing.get("rec_bytes") and not merged.get("rec_bytes"):
                            merged["rec_bytes"] = existing["rec_bytes"]
                        if existing in OFFICIAL_SEED_REPOS or norm_key in seed_keys:
                            merged["title"] = existing["title"]
                            merged["summary"] = existing["summary"]
                            merged["capability"] = existing["capability"]
                        elif (
                            existing.get("capability") in _SPECIFIC_MODAL_CAPABILITIES
                            and merged.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES
                        ):
                            merged["capability"] = existing["capability"]
                        merged["tags"] = merged_tags
                        if merged.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and norm_key not in seed_keys:
                            re_cap = infer_repo_capability(merged["repo_id"], merged_tags)
                            if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                                merged["capability"] = re_cap
                        merged_by_key[norm_key] = merged
                    else:
                        # 辅源（如 HuggingFace）合并标签，并在主源未识别出明确非文本模态时补齐精确能力
                        existing["tags"] = merged_tags
                        if existing.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and norm_key not in seed_keys:
                            if it.get("capability") in _SPECIFIC_MODAL_CAPABILITIES:
                                existing["capability"] = it["capability"]
                            else:
                                re_cap = infer_repo_capability(existing["repo_id"], merged_tags)
                                if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                                    existing["capability"] = re_cap

        if q:
            ql = q.lower()
            intent_aliases = {
                "千问": "Qwen",
                "通义": "Qwen",
                "深度求索": "DeepSeek",
                "识图": "VL OCR",
                "看图": "VL Vision",
                "表格": "OCR VL",
                "公式": "OCR VL",
                "绘画": "dreamshaper SD-Turbo Z-Image",
                "生图": "dreamshaper SD-Turbo Z-Image",
                "画图": "dreamshaper SD-Turbo Z-Image",
                "视频": "Wan2.1 LTX-Video",
                "生视频": "Wan2.1 LTX-Video",
                "语音": "Qwen3-TTS chatterbox Kokoro",
                "配音": "Qwen3-TTS chatterbox Kokoro",
                "克隆": "Qwen3-TTS chatterbox VoxCPM2",
                "声音": "Qwen3-TTS chatterbox VoxCPM2",
                "音乐": "MiniMax-Music YuE2",
                "写歌": "MiniMax-Music YuE2",
                "编曲": "MiniMax-Music YuE2",
                "翻译": "Translate Qwen",
                "编程": "Coder",
                "代码": "Coder",
                "图标": "SVG",
                "矢量": "SVG",
            }
            expanded_kw = next((eng for zh, eng in intent_aliases.items() if zh in ql), q)
            # 先匹配内置校准种子，再并发检索 ModelScope 与 HuggingFace 官方源
            seed_hits = [
                s for s in OFFICIAL_SEED_REPOS
                if ql in s["repo_id"].lower() or ql in s.get("title", "").lower() or ql in s.get("summary", "").lower()
            ]
            _add_many(seed_hits)
            for kw_cand in dict.fromkeys([q, expanded_kw]):
                ms_q = kw_cand if "gguf" in kw_cand.lower() else f"{kw_cand} GGUF"
                try:
                    _add_many(self._query_modelscope_gguf(ms_q, page_size=28), prefer=True)
                except Exception:
                    pass
                _add_many(self._query_huggingface_gguf(kw_cand, limit=20))
        else:
            _add_many(OFFICIAL_SEED_REPOS)
            for ms_kw in ("GGUF", "Z-Image GGUF", "VL GGUF"):
                try:
                    _add_many(self._query_modelscope_gguf(ms_kw, page_size=22), prefer=True)
                except Exception:
                    pass
            _add_many(self._query_huggingface_gguf("GGUF", limit=20))

        all_items = _attach_fit(list(merged_by_key.values()))
        seed_keys = {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}
        ql_low = q.lower()
        all_items.sort(
            key=lambda x: (
                0 if x.get("no_variants") else 1,
                # 搜索时精确命中标题或简介的排最前，同时优先推荐本机可流畅运行的模型
                1 if (q and (ql_low in x["repo_id"].lower() or ql_low in x.get("title", "").lower() or ql_low in x.get("summary", "").lower())) else 0,
                1 if (not q and x["repo_id"].lower() in seed_keys and x.get("fit_tone") == "ok") else 0,
                0 if x.get("fit_tone") == "error" else 1,
                1 if x.get("source") == "modelscope" else 0,
                1 if str(x.get("org", "")).lower() in TRUSTED_GGUF_ORGS else 0,
                int(x.get("downloads") or 0),
            ),
            reverse=True,
        )

        if not q and all_items:
            try:
                self.feed_cache_file.write_text(
                    json.dumps({"schema_v": 3, "ts": time.time(), "items": all_items[:60]}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

        if category != "all":
            all_items = [x for x in all_items if x.get("capability") == category]
        return all_items[:48]

    # ── 动态解析官方仓库内的量化档位与多模态 mmproj 文件树 ──

    def _probe_head_size(self, repo_id: str, rel_path: str, source: str) -> int:
        """当列表接口未返回 LFS 大小时，通过轻量 HEAD 请求补全真实字节数。"""
        for url in self._build_download_urls(repo_id, rel_path, source)[:2]:
            try:
                r = httpx.head(url, timeout=4.0, follow_redirects=True, headers={"User-Agent": "MTools-Desktop"})
                cl = int(r.headers.get("x-linked-size") or r.headers.get("content-length") or 0)
                if cl > 4096:
                    return cl
            except Exception:
                continue
        return 0

    def _list_remote_repo_files(self, repo_id: str, source: str) -> tuple[str, list[dict[str, Any]]]:
        """返回 (实际可用 source, [{'path': ..., 'size': ..., 'sha256': ...}, ...])。"""
        sources_order = ["modelscope", "huggingface"] if source == "modelscope" else ["huggingface", "modelscope"]
        last_err: Exception | None = None

        for src in sources_order:
            if src == "modelscope":
                try:
                    r = httpx.get(
                        f"https://www.modelscope.cn/api/v1/models/{repo_id}/repo/files?Recursive=true",
                        timeout=8.0,
                        follow_redirects=True,
                        headers={"User-Agent": "MTools-Desktop"},
                    )
                    if r.status_code == 200:
                        raw_files = r.json().get("Data", {}).get("Files", []) or []
                        parsed = [
                            {
                                "path": str(f["Path"]),
                                "size": int(f.get("Size") or f.get("size") or 0),
                                "sha256": str(f.get("Sha256") or ""),
                            }
                            for f in raw_files
                            if f.get("Type") != "tree" and str(f.get("Path", "")).lower().endswith(".gguf")
                        ]
                        if parsed:
                            return "modelscope", parsed
                except Exception as exc:
                    last_err = exc
            else:
                for host in self._get_hf_hosts():
                    try:
                        r = httpx.get(
                            f"{host}/api/models/{repo_id}/tree/main?recursive=true",
                            timeout=6.5,
                            follow_redirects=True,
                            headers={"User-Agent": "MTools-Desktop"},
                        )
                        if r.status_code == 200:
                            parsed = [
                                {
                                    "path": str(f["path"]),
                                    "size": int((f.get("lfs") or {}).get("size") or f.get("size") or 0),
                                    "sha256": str((f.get("lfs") or {}).get("oid") or f.get("oid") or ""),
                                }
                                for f in r.json()
                                if f.get("type") == "file" and str(f.get("path", "")).lower().endswith(".gguf")
                            ]
                            if parsed:
                                return "huggingface", parsed
                    except Exception as exc:
                        last_err = exc
                        continue

        mirror_used = self.get_hf_mirror_url()
        if source == "huggingface":
            raise RuntimeError(
                f"该模型仅托管于 HuggingFace（魔搭社区暂无同名同步），且当前无法连通国内镜像站 ({mirror_used}) 与 HuggingFace 官网。"
                "请检查网络连接/系统代理，或在「服务设置」中更换可用的 HuggingFace 镜像地址。"
            )
        raise RuntimeError(
            f"无法连接魔搭社区 (ModelScope) 与国内镜像站 ({mirror_used})，请检查本机网络连接或防火墙/代理设置后重试。（详情：{last_err or '未找到可用文件'}）"
        )

    def inspect_repo_variants(
        self,
        repo_id: str,
        *,
        source: str = "modelscope",
        tags: Optional[list[Any]] = None,
        hint_capability: str = "",
    ) -> dict[str, Any]:
        resolved_source, gguf_files = self._list_remote_repo_files(repo_id, source)
        hw = self.hardware_info()
        inferred_cap = infer_repo_capability(repo_id, tags=tags)
        if inferred_cap not in _SPECIFIC_MODAL_CAPABILITIES and hint_capability in _SPECIFIC_MODAL_CAPABILITIES:
            inferred_cap = hint_capability

        mmprojs = [f for f in gguf_files if "mmproj" in Path(f["path"]).name.lower()]
        best_mmproj: Optional[dict[str, Any]] = None
        if mmprojs:
            mmprojs.sort(
                key=lambda f: (
                    2 if ("f16" in f["path"].lower() or "fp16" in f["path"].lower() or "bf16" in f["path"].lower()) else
                    1 if "q8" in f["path"].lower() else 0
                ),
                reverse=True,
            )
            # 若存在更紧凑的 Q8_0 mmproj（如 Qwen3-TTS），优先选用体积更友好的版本
            q8_mms = [f for f in mmprojs if "q8" in f["path"].lower()]
            best_mmproj = q8_mms[0] if q8_mms else mmprojs[0]
            if int(best_mmproj.get("size") or 0) <= 2048:
                best_mmproj["size"] = self._probe_head_size(repo_id, best_mmproj["path"], resolved_source)

        best_vae: Optional[dict[str, Any]] = None
        best_audio_vae: Optional[dict[str, Any]] = None
        best_te: Optional[dict[str, Any]] = None
        best_llm_vis: Optional[dict[str, Any]] = None
        best_connectors: Optional[dict[str, Any]] = None
        best_clip_l: Optional[dict[str, Any]] = None
        best_clip_g: Optional[dict[str, Any]] = None
        best_clip_vis: Optional[dict[str, Any]] = None
        te_kind: str = ""

        def _ensure_size(f_obj: Optional[dict[str, Any]]) -> None:
            if f_obj is not None and int(f_obj.get("size") or 0) <= 2048:
                f_obj["size"] = self._probe_head_size(repo_id, f_obj["path"], resolved_source)

        # 动态识别仓库中是否包含扩散/视频组件（即使仓库名不在预设白名单中也能自动识别配套 VAE/编码器）
        has_diffusion_aux = any(
            "vae" in Path(f["path"]).name.lower()
            or Path(f["path"]).name.lower().startswith(("ae-", "ae_", "ae."))
            or any(seg in f"/{f['path'].lower()}" for seg in ("/vae/", "/unet/", "/text_encoders/", "/text_encoder/"))
            or any(k in Path(f["path"]).name.lower() for k in ("umt5", "t5xxl", "t5-v1_1", "clip_l", "clip-l"))
            for f in gguf_files
        )
        if inferred_cap == "chat":
            sample_file_hint = infer_repo_capability(" ".join(Path(f["path"]).name for f in gguf_files[:8]))
            if sample_file_hint in _SPECIFIC_MODAL_CAPABILITIES:
                inferred_cap = sample_file_hint
        if inferred_cap == "chat" and has_diffusion_aux:
            inferred_cap = "video_gen" if any(
                any(vk in Path(f["path"]).name.lower() for vk in ("umt5", "t2v", "i2v", "fl2v", "fl2va"))
                for f in gguf_files
            ) else "image_gen"

        if inferred_cap in ("image_gen", "video_gen"):
            vaes = [
                f for f in gguf_files
                if "vae" in Path(f["path"]).name.lower()
                or "/vae/" in f"/{f['path'].lower()}"
                or Path(f["path"]).name.lower().startswith(("ae-", "ae_", "ae."))
            ]
            if vaes:
                best_vae = vaes[0]
                _ensure_size(best_vae)
            tes = [
                f for f in gguf_files
                if any(seg in f"/{f['path'].lower()}" for seg in ("/text_encoders/", "/text_encoder/"))
                or any(
                    k in Path(f["path"]).name.lower()
                    for k in (
                        "umt5", "t5xxl", "t5-v1_1", "t5_v1_1", "qwen_3_4b",
                        "qwen2.5-vl", "qwen2_5_vl", "qwen3-vl", "qwen3_vl", "qwen3vl",
                        "mistral-small", "mistral_small", "text_encoder", "text-encoder",
                    )
                )
            ]
            if tes:
                tes.sort(key=lambda f: (2 if "q4" in f["path"].lower() else (1 if "q8" in f["path"].lower() else 0)), reverse=True)
                best_te = tes[0]
                _ensure_size(best_te)
                te_name_low = Path(best_te["path"]).name.lower()
                te_kind = "llm" if any(k in te_name_low for k in ("qwen", "mistral", "llama")) else "t5xxl"
            clip_ls = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_l", "clip-l"))]
            if clip_ls:
                best_clip_l = clip_ls[0]
                _ensure_size(best_clip_l)
            clip_gs = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_g", "clip-g"))]
            if clip_gs:
                best_clip_g = clip_gs[0]
                _ensure_size(best_clip_g)
            clip_viss = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_vision", "clip-vision"))]
            if clip_viss:
                best_clip_vis = clip_viss[0]
                _ensure_size(best_clip_vis)

            # 若仓库仅包含独立 DiT 扩散权重或未随仓打包 .gguf 格式 VAE/编码器（如 MiniMax-H3 的 .safetensors VAE、Flux.3 Klein 等），自动配对跨仓共享组件
            sample_names = " ".join(Path(f["path"]).name for f in gguf_files[:10])
            ext_comp = resolve_external_diffusion_companions(repo_id, sample_names)
            if ext_comp:
                if best_vae is None and ext_comp.get("vae"):
                    best_vae = dict(ext_comp["vae"])
                if best_audio_vae is None and ext_comp.get("audio_vae"):
                    best_audio_vae = dict(ext_comp["audio_vae"])
                if best_te is None and ext_comp.get("te"):
                    best_te = dict(ext_comp["te"])
                    best_llm_vis = dict(ext_comp["llm_vision"]) if ext_comp.get("llm_vision") else None
                    best_connectors = dict(ext_comp["embeddings_connectors"]) if ext_comp.get("embeddings_connectors") else None
                    te_kind = str(ext_comp.get("te_kind") or te_kind)
                if best_clip_l is None and ext_comp.get("clip_l"):
                    best_clip_l = dict(ext_comp["clip_l"])

        # 识别独立拆分的 PLE / Engram / N-gram 词表分片（优先选用 11.5GB IQ4/Q4 或 21.7GB Q8 版本，避免误选 41GB BF16）
        ple_candidates = [f for f in gguf_files if _is_ple_or_ngram_gguf(f["path"])]
        best_ple: Optional[dict[str, Any]] = None
        has_explicit_ple_file = False
        if ple_candidates:
            def _ple_rank(f_item: dict[str, Any]) -> int:
                pl = f_item["path"].lower()
                if "iq4" in pl or "q4" in pl:
                    return 4
                if "q5" in pl:
                    return 3
                if "q8" in pl:
                    return 2
                if "q3" in pl or "q2" in pl:
                    return 1
                if "bf16" in pl or "f16" in pl or "fp16" in pl:
                    return -1
                return 0

            ple_candidates.sort(key=_ple_rank, reverse=True)
            best_ple = dict(ple_candidates[0])
            _ensure_size(best_ple)
            has_explicit_ple_file = any(
                Path(f["path"]).name.lower().startswith(("ple-", "ple_"))
                or "-ple-" in Path(f["path"]).name.lower()
                or "_ple_" in Path(f["path"]).name.lower()
                or "/ple/" in f"/{f['path'].lower()}"
                for f in ple_candidates
            )

        # 合并分卷文件 (-00001-of-0000N.gguf)，并剔除 mmproj / ple / ngram / VAE / 编码器 / MTP 等附属文件
        candidate_files = [f for f in gguf_files if not _is_auxiliary_gguf(f["path"], repo_capability=inferred_cap)]

        groups: dict[str, list[dict[str, Any]]] = {}
        for f in candidate_files:
            m = _SHARD_RE.match(f["path"])
            key = m.group(1) if m else f["path"]
            groups.setdefault(key, []).append(f)

        distinct_subvariants = {
            _extract_video_subvariant(Path(sl[0]["path"]).name, inferred_cap)[0]
            for sl in groups.values()
            if sl and _extract_video_subvariant(Path(sl[0]["path"]).name, inferred_cap)[0]
        }
        has_multi_subvariants = len(distinct_subvariants) >= 2

        extra_aux_bytes = sum(
            int(aux_obj.get("size") or 0)
            for aux_obj in (
                best_mmproj, best_vae, best_audio_vae, best_te,
                best_llm_vis, best_connectors, best_clip_l, best_clip_g, best_clip_vis,
            )
            if aux_obj is not None
        )

        # 判断非 -00001-of-00002 命名的单文件主模型是否剥离了 PLE 词表、必须通过 --ple 挂载（如 montherland/Qwen4_35B_A3B_GGUF）
        non_split_sizes = [
            int(sl[0].get("size") or 0)
            for sl in groups.values()
            if len(sl) == 1 and not _SHARD_RE.match(sl[0]["path"]) and int(sl[0].get("size") or 0) > 2048
        ]
        needs_external_ple = bool(
            best_ple is not None
            and (
                has_explicit_ple_file
                or (
                    non_split_sizes
                    and min(non_split_sizes) < 19_500_000_000
                    and int(best_ple.get("size") or 0) >= 4_000_000_000
                )
            )
        )

        seen_quants: set[str] = set()
        variants: list[dict[str, Any]] = []
        for _, shard_list in groups.items():
            shard_list.sort(key=lambda x: x["path"])
            for s in shard_list:
                if int(s.get("size") or 0) <= 2048:
                    s["size"] = self._probe_head_size(repo_id, s["path"], resolved_source)
            first_file = shard_list[0]
            m_sh = _SHARD_RE.match(first_file["path"])
            variant_ple: Optional[dict[str, Any]] = None
            if m_sh:
                expected_shards = int(m_sh.group(3))
                if len(shard_list) < expected_shards:
                    if expected_shards == 2 and len(shard_list) == 1 and best_ple is not None:
                        prefix_name = Path(m_sh.group(1)).name
                        shard_list = [
                            *shard_list,
                            {
                                **best_ple,
                                "save_as": f"{prefix_name}-00002-of-00002.gguf",
                                "mmap_only": True,
                            },
                        ]
                    else:
                        # 上游仓库分卷文件上传不完整且无共享分片，过滤跳过以免用户下载残缺模型
                        continue
            elif needs_external_ple and best_ple is not None:
                variant_ple = best_ple

            fname = Path(first_file["path"]).name
            base_quant, score, badge = extract_quant_label(fname)
            sub_code, sub_title_zh, sub_pill = _extract_video_subvariant(fname, inferred_cap)
            quant = f"{sub_code}-{base_quant}" if (has_multi_subvariants and sub_code) else base_quant
            if quant in seen_quants:
                continue
            seen_quants.add(quant)
            model_bytes = sum(int(s.get("size") or 0) for s in shard_list)
            ple_bytes = int(variant_ple.get("size") or 0) if variant_ple is not None else 0
            mmap_shard_bytes = sum(int(s.get("size") or 0) for s in shard_list if s.get("mmap_only")) + ple_bytes
            resident_bytes = sum(int(s.get("size") or 0) for s in shard_list if not s.get("mmap_only")) + extra_aux_bytes
            total_bytes = model_bytes + extra_aux_bytes + ple_bytes
            fit = evaluate_model_fit_detail(resident_bytes, hw, capability=inferred_cap)
            fit_reason = str(fit["reason"])
            var_probe = {
                "repo_id": repo_id,
                "title": fname,
                "capability": inferred_cap,
                "has_mmproj": best_mmproj is not None,
                "clip_vision": best_clip_vis,
                "audio_vae": best_audio_vae,
                "llm_vision_path": best_llm_vis["path"] if best_llm_vis else "",
                "_size_probed": True,
            }
            variants.append({
                "quant": quant,
                "base_quant": base_quant,
                "subvariant": sub_code if has_multi_subvariants else "",
                "subvariant_label": sub_title_zh if has_multi_subvariants else "",
                "subvariant_pill": sub_pill if has_multi_subvariants else "",
                "io_modalities": resolve_model_io_modalities(var_probe),
                "reference_policy": resolve_model_reference_policy(var_probe),
                "score": score,
                "badge": badge,
                "display_file": fname if len(shard_list) == 1 else f"{fname} (共 {len(shard_list)} 分卷)",
                "files": shard_list,
                "mmproj": best_mmproj,
                "ple": variant_ple,
                "vae": best_vae,
                "audio_vae": best_audio_vae,
                "te": best_te,
                "te_kind": te_kind,
                "llm_vision": best_llm_vis,
                "embeddings_connectors": best_connectors,
                "clip_l": best_clip_l,
                "clip_g": best_clip_g,
                "clip_vision": best_clip_vis,
                "total_bytes": total_bytes,
                "resident_bytes": resident_bytes,
                "mmap_bytes": mmap_shard_bytes,
                "runtime_gb": fit["runtime_gb"],
                "fit_tone": fit["tone"],
                "fit_label": fit["label"],
                "fit_reason": fit_reason,
                "recommended": False,
            })

        all_exceed = bool(variants) and all(v["fit_tone"] == "error" for v in variants)
        if all_exceed:
            variants.sort(key=lambda v: (v["resident_bytes"] if v["resident_bytes"] > 0 else 10**15, v["total_bytes"], -v["score"]))
        elif variants:
            ok_vars = [v for v in variants if v["fit_tone"] == "ok"]
            warn_vars = [v for v in variants if v["fit_tone"] == "warn"]
            err_vars = [v for v in variants if v["fit_tone"] not in ("ok", "warn")]
            # 1) 流畅档内挑选质量评分最高的一款作为首推；其余流畅档按体积从小到大排列
            # 2) 接近上限档 (warn) 与超出上限档 (error) 严格按内存压力从小到大递增排列，杜绝体积忽大忽小倒挂
            if ok_vars:
                best_ok = max(ok_vars, key=lambda v: (v["score"], -v["total_bytes"]))
                best_ok["recommended"] = True
                rest_ok = sorted([v for v in ok_vars if v is not best_ok], key=lambda v: (v["total_bytes"], -v["score"]))
                ordered_ok = [best_ok, *rest_ok]
            else:
                ordered_ok = []
            warn_vars.sort(key=lambda v: (v["resident_bytes"], v["total_bytes"], -v["score"]))
            err_vars.sort(key=lambda v: (v["resident_bytes"], v["total_bytes"], -v["score"]))
            variants = [*ordered_ok, *warn_vars, *err_vars]
            if variants and not ok_vars and variants[0]["fit_tone"] != "error":
                variants[0]["recommended"] = True

        if variants and variants[0]["total_bytes"] > 0:
            self._record_repo_size(repo_id, int(variants[0]["total_bytes"]))
        else:
            self._clear_repo_size(repo_id)

        mm_name_low = Path(best_mmproj["path"]).name.lower() if best_mmproj else ""
        is_audio_mm = any(k in mm_name_low for k in ("tts", "audio", "vocoder", "spk", "chatterbox", "outetts", "yue"))
        if inferred_cap in ("chat", "vision"):
            if best_mmproj is not None:
                cap = "tts" if is_audio_mm else "vision"
            else:
                # 仓库中不存在任何 mmproj 视觉投影文件时，llama.cpp 无法接收图片输入，自动校准回纯文本能力
                cap = "chat"
        else:
            cap = inferred_cap

        sample_file_names = " ".join(Path(f["path"]).name for f in candidate_files)
        probe_rec = {
            "repo_id": repo_id,
            "title": sample_file_names,
            "capability": cap,
            "has_mmproj": best_mmproj is not None,
            "clip_vision": best_clip_vis,
            "audio_vae": best_audio_vae,
            "llm_vision_path": best_llm_vis["path"] if best_llm_vis else "",
            "_size_probed": True,
        }
        io_spec = resolve_model_io_modalities(probe_rec)
        ref_policy = resolve_model_reference_policy(probe_rec)
        rec_resident = int(variants[0].get("resident_bytes") or variants[0]["total_bytes"]) if variants else 0
        self._record_repo_meta(
            repo_id,
            cap,
            best_mmproj is not None,
            io_spec,
            resident_bytes=rec_resident,
            no_variants=(len(variants) == 0),
        )
        return {
            "repo_id": repo_id,
            "source": resolved_source,
            "capability": cap,
            "io_modalities": io_spec,
            "reference_policy": ref_policy,
            "mmproj": best_mmproj,
            "vae": best_vae,
            "audio_vae": best_audio_vae,
            "te": best_te,
            "te_kind": te_kind,
            "llm_vision": best_llm_vis,
            "embeddings_connectors": best_connectors,
            "clip_l": best_clip_l,
            "clip_g": best_clip_g,
            "clip_vision": best_clip_vis,
            "all_exceed_hardware": all_exceed,
            "variants": variants,
        }

    def enrich_repos_with_sizes(
        self,
        repos: list[dict[str, Any]],
        *,
        start_index: int = 0,
        max_probe: int = 0,
        batch_size: int = 6,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_updated: Optional[Callable[[], None]] = None,
    ) -> None:
        """按当前滚动视口优先顺序分批并发探测全列表模型体积，每完成一批实时回调刷新界面。"""
        if not repos:
            return
        hw = self.hardware_info()
        idx = max(0, min(int(start_index), len(repos) - 1))
        ordered = repos[idx:] + repos[:idx]
        seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        need_probe = [
            r for r in ordered
            if not r.get("_size_probed") and (
                int(r.get("rec_bytes") or 0) <= 0
                or (r["repo_id"].lower() not in seed_ids and self.get_cached_repo_meta(r["repo_id"]) is None)
            )
        ]
        if max_probe > 0:
            need_probe = need_probe[:max_probe]
        if not need_probe:
            return

        def _probe_one(item: dict[str, Any]) -> bool:
            if callable(cancel_check) and cancel_check():
                return False
            rid = item["repo_id"]
            cached_sz = self.get_cached_repo_size(rid)
            cached_meta = self.get_cached_repo_meta(rid)
            if cached_meta is not None and cached_meta.get("no_variants"):
                item["rec_bytes"] = 0
                item["resident_bytes"] = 0
                item["no_variants"] = True
                item["fit_tone"] = "neutral"
                item["fit_label"] = "不可独立运行"
                item["_size_probed"] = True
                return True
            if cached_sz > 0 and (cached_meta is not None or rid.lower() in seed_ids):
                item["rec_bytes"] = cached_sz
                eval_sz = int(cached_meta.get("resident_bytes") or 0) if cached_meta else 0
                item["resident_bytes"] = eval_sz if eval_sz > 0 else cached_sz
                item["no_variants"] = False
                fit = evaluate_model_fit_detail(
                    item["resident_bytes"],
                    hw,
                    capability=str((cached_meta or {}).get("capability") or item.get("capability") or "chat"),
                )
                item["fit_tone"] = fit["tone"]
                item["fit_label"] = fit["label"]
                if cached_meta:
                    cached_cap = str(cached_meta.get("capability") or "")
                    cur_cap = str(item.get("capability") or "chat")
                    if cur_cap in _SPECIFIC_MODAL_CAPABILITIES:
                        if cached_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            item["capability"] = cached_cap
                    elif cached_cap:
                        item["capability"] = cached_cap
                    item["has_mmproj"] = bool(cached_meta.get("has_mmproj"))
                    if item["capability"] != cached_cap:
                        item["io_modalities"] = resolve_model_io_modalities({**item, "_size_probed": True})
                    else:
                        item["io_modalities"] = cached_meta.get("io_modalities") or resolve_model_io_modalities(item)
                item["_size_probed"] = True
                return True
            try:
                inspect_kw: dict[str, Any] = {"source": item.get("source", "modelscope")}
                if item.get("tags"):
                    inspect_kw["tags"] = item["tags"]
                if item.get("capability") in _SPECIFIC_MODAL_CAPABILITIES:
                    inspect_kw["hint_capability"] = item["capability"]
                info = self.inspect_repo_variants(rid, **inspect_kw)
                item["_size_probed"] = True
                info_cap = str(info.get("capability") or "")
                if info_cap and (
                    item.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES
                    or info_cap in _SPECIFIC_MODAL_CAPABILITIES
                ):
                    item["capability"] = info_cap
                item["has_mmproj"] = bool(info.get("mmproj"))
                item["io_modalities"] = (
                    info.get("io_modalities")
                    if item.get("capability") == info_cap and info.get("io_modalities")
                    else resolve_model_io_modalities(item)
                )
                vs = info.get("variants") or []
                if vs and vs[0]["total_bytes"] > 0:
                    sz = int(vs[0]["total_bytes"])
                    res_sz = int(vs[0].get("resident_bytes") or sz)
                    item["rec_bytes"] = sz
                    item["resident_bytes"] = res_sz
                    item["no_variants"] = False
                    fit = evaluate_model_fit_detail(
                        res_sz,
                        hw,
                        capability=str(item.get("capability") or "chat"),
                    )
                    item["fit_tone"] = fit["tone"]
                    item["fit_label"] = fit["label"]
                    return True
                item["rec_bytes"] = 0
                item["resident_bytes"] = 0
                item["no_variants"] = True
                item["fit_tone"] = "neutral"
                item["fit_label"] = "不可独立运行"
                return True
            except Exception:
                item["_size_probed"] = True
                return True

        step = max(1, int(batch_size))
        for offset in range(0, len(need_probe), step):
            if callable(cancel_check) and cancel_check():
                break
            chunk = need_probe[offset : offset + step]
            try:
                with ThreadPoolExecutor(max_workers=min(4, len(chunk))) as pool:
                    results = list(pool.map(_probe_one, chunk))
            except RuntimeError:
                break
            if any(results) and callable(on_updated):
                if callable(cancel_check) and cancel_check():
                    break
                try:
                    on_updated()
                except Exception:
                    pass

    # ── HTTP Range 断点续传下载与上游修订检测 ──

    @staticmethod
    def _extract_http_total_size(resp: Any, req_offset: int = 0) -> int:
        """从 HTTP 200 / 206 / 416 响应头提取服务端真实文件总字节数（优先信任 Content-Range /TOTAL）。"""
        headers = getattr(resp, "headers", None) or {}
        cr = str(headers.get("content-range") or headers.get("Content-Range") or "").strip()
        if "/" in cr:
            tail = cr.rsplit("/", 1)[-1].strip()
            if tail.isdigit():
                tot = int(tail)
                if tot > 0:
                    return tot
        status = int(getattr(resp, "status_code", 0) or 0)
        enc = str(headers.get("content-encoding") or headers.get("Content-Encoding") or "").strip().lower()
        if not enc or enc == "identity":
            cl = str(headers.get("content-length") or headers.get("Content-Length") or "").strip()
            if cl.isdigit():
                cl_val = int(cl)
                if status == 200 and cl_val > 0:
                    return cl_val
                if status == 206 and cl_val > 0:
                    return req_offset + cl_val
        return 0

    @staticmethod
    def _is_ready_weight_file(path: Path, expected_sz: int, *, is_shared_aux: bool = False) -> bool:
        """校验本地权重文件是否已完整就绪；共享外部配套组件允许上游修订后的合法 GGUF/Safetensors 体积漂移。"""
        if not path.is_file():
            return False
        st_sz = path.stat().st_size
        if st_sz <= 0:
            return False
        if expected_sz <= 0 or st_sz == expected_sz:
            return True
        if is_shared_aux and st_sz >= 1024 * 1024:
            try:
                with path.open("rb") as fh:
                    head = fh.read(8)
                if head[:4] == b"GGUF":
                    return True
                if path.suffix.lower() == ".safetensors" and len(head) == 8:
                    hdr_len = int.from_bytes(head, "little", signed=False)
                    if 8 <= hdr_len <= min(st_sz - 8, 64 * 1024 * 1024):
                        return True
            except Exception:
                pass
        return False

    def _build_download_urls(self, repo_id: str, rel_path: str, source: str) -> list[str]:
        encoded_path = "/".join(quote(seg, safe="") for seg in rel_path.split("/"))
        ms_url = f"https://www.modelscope.cn/models/{repo_id}/resolve/master/{encoded_path}"
        hf_urls = [f"{host}/{repo_id}/resolve/main/{encoded_path}" for host in self._get_hf_hosts()]
        if source == "modelscope":
            return [ms_url, *hf_urls]
        return [hf_urls[0], ms_url, *hf_urls[1:]]

    def start_variant_download(
        self,
        repo_id: str,
        variant: dict[str, Any],
        *,
        source: str = "modelscope",
        capability: str = "chat",
        on_update: Optional[Callable[[GgufDownloadTask], None]] = None,
    ) -> GgufDownloadTask:
        quant = str(variant["quant"])
        model_id = f"{repo_id}:{quant}"
        with self._lock:
            existing = self.tasks.get(model_id)
            if existing and existing.state in ("queued", "downloading"):
                return existing
            task = GgufDownloadTask(
                task_id=uuid.uuid4().hex[:8],
                model_id=model_id,
                title=f"{repo_id.split('/')[-1]} ({quant})",
                total_bytes=int(variant.get("total_bytes") or 0),
                repo_id=repo_id,
                quant=quant,
                source=source,
                capability=capability,
                variant=dict(variant),
            )
            self.tasks[model_id] = task
            self._save_unfinished_tasks_unlocked()

        def _worker() -> None:
            slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
            dest_dir = self.models_root / slug
            dest_dir.mkdir(parents=True, exist_ok=True)
            shared_dir = self.models_root / "_shared_aux"

            def _dir_for(fm: dict[str, Any]) -> Path:
                if fm.get("shared"):
                    shared_dir.mkdir(parents=True, exist_ok=True)
                    return shared_dir
                return dest_dir

            all_files = list(variant["files"])
            te_kind = str(variant.get("te_kind") or "")
            aux_slots: list[tuple[str, dict[str, Any]]] = []
            for slot_key in ("mmproj", "ple", "vae", "audio_vae", "te", "llm_vision", "embeddings_connectors", "clip_l", "clip_g", "clip_vision"):
                slot_obj = variant.get(slot_key)
                if slot_obj:
                    aux_slots.append((slot_key, slot_obj))
            for _, info_obj in aux_slots:
                all_files.append(info_obj)

            task.part_files = [str(_dir_for(fm) / f"{Path(str(fm['path'])).name}.part") for fm in all_files]
            task.state = "downloading"
            last_notify = 0.0
            last_persist = 0.0

            def _emit(force: bool = False) -> None:
                nonlocal last_notify, last_persist
                now = time.monotonic()
                if force or (now - last_persist) >= 3.0:
                    last_persist = now
                    with self._lock:
                        self._save_unfinished_tasks_unlocked()
                if force or (now - last_notify) >= 0.18:
                    last_notify = now
                    if on_update:
                        try:
                            on_update(task)
                        except Exception:
                            pass
                    self._notify_task_listeners(task)

            try:
                existing_at: list[int] = []
                for fm in all_files:
                    f_dir = _dir_for(fm)
                    rf_name = Path(str(fm["path"])).name
                    exp_b = int(fm.get("size") or 0)
                    sa_name = str(fm.get("save_as") or "").strip()
                    ff = f_dir / rf_name
                    af = (f_dir / sa_name) if (sa_name and sa_name != rf_name) else None
                    pf = f_dir / f"{rf_name}.part"
                    is_shared_fm = bool(fm.get("shared"))
                    if self._is_ready_weight_file(ff, exp_b, is_shared_aux=is_shared_fm):
                        existing_at.append(ff.stat().st_size)
                    elif af is not None and self._is_ready_weight_file(af, exp_b, is_shared_aux=is_shared_fm):
                        existing_at.append(af.stat().st_size)
                    elif pf.is_file():
                        existing_at.append(pf.stat().st_size)
                    else:
                        existing_at.append(0)
                suffix_ready = [sum(existing_at[i + 1:]) for i in range(len(all_files))]

                completed_prior = 0
                final_paths: list[Path] = []
                for idx, f_meta in enumerate(all_files):
                    later_ready = suffix_ready[idx]
                    if task.cancel_event.is_set():
                        raise InterruptedError()
                    f_dir = _dir_for(f_meta)
                    rel_path = str(f_meta["path"])
                    expected_sz = int(f_meta.get("size") or 0)
                    is_shared_aux = bool(f_meta.get("shared"))
                    raw_fname = Path(rel_path).name
                    save_as_name = str(f_meta.get("save_as") or "").strip()
                    fname = raw_fname
                    final_file = f_dir / raw_fname
                    alias_file = (f_dir / save_as_name) if (save_as_name and save_as_name != raw_fname) else None
                    part_file = f_dir / f"{raw_fname}.part"

                    def _ensure_alias_link(src_p: Path, dst_p: Optional[Path]) -> Path:
                        if dst_p is None or dst_p == src_p:
                            return src_p
                        if self._is_ready_weight_file(dst_p, expected_sz, is_shared_aux=is_shared_aux):
                            return dst_p
                        dst_p.unlink(missing_ok=True)
                        try:
                            dst_p.symlink_to(src_p.name)
                            return dst_p
                        except OSError:
                            try:
                                os.link(src_p, dst_p)
                                return dst_p
                            except OSError:
                                src_p.replace(dst_p)
                                return dst_p

                    if self._is_ready_weight_file(final_file, expected_sz, is_shared_aux=is_shared_aux):
                        linked_target = _ensure_alias_link(final_file, alias_file)
                        completed_prior += linked_target.stat().st_size
                        final_paths.append(linked_target)
                        task.downloaded_bytes = completed_prior + later_ready
                        if task.total_bytes > 0:
                            task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                        _emit()
                        continue
                    if alias_file is not None and self._is_ready_weight_file(alias_file, expected_sz, is_shared_aux=is_shared_aux):
                        completed_prior += alias_file.stat().st_size
                        final_paths.append(alias_file)
                        task.downloaded_bytes = completed_prior + later_ready
                        if task.total_bytes > 0:
                            task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                        _emit()
                        continue

                    f_repo_id = str(f_meta.get("repo_id") or repo_id)
                    f_source = str(f_meta.get("source") or source)
                    urls = self._build_download_urls(f_repo_id, rel_path, f_source)
                    file_ok = False
                    last_err: Exception | None = None
                    size_adjusted = False
                    for cand_url in urls:
                        if file_ok:
                            break
                        for _attempt_on_url in range(3):
                            if task.cancel_event.is_set():
                                raise InterruptedError()
                            offset = part_file.stat().st_size if part_file.is_file() else 0
                            headers = {"User-Agent": "MTools-Desktop"}
                            if offset > 0:
                                headers["Range"] = f"bytes={offset}-"
                            made_progress = False
                            hard_skip_url = False
                            try:
                                with httpx.Client(follow_redirects=True, timeout=45.0, headers=headers) as client:
                                    with client.stream("GET", cand_url) as resp:
                                        srv_total = self._extract_http_total_size(resp, offset)
                                        if resp.status_code == 416:
                                            auth_sz = srv_total if srv_total > 1024 else expected_sz
                                            if auth_sz > 0 and offset == auth_sz:
                                                part_file.replace(final_file)
                                                file_ok = True
                                                break
                                            if offset > 0:
                                                # 本地残留 .part 超出或与上游新版大小不一致，清理后从 0 重新拉取
                                                part_file.unlink(missing_ok=True)
                                                made_progress = True
                                                continue
                                            hard_skip_url = True
                                            break
                                        if resp.status_code not in (200, 206):
                                            hard_skip_url = True
                                            break
                                        if srv_total > 1024 and expected_sz > 0 and srv_total != expected_sz and not size_adjusted:
                                            task.total_bytes = max(1, task.total_bytes + (srv_total - expected_sz))
                                            expected_sz = srv_total
                                            size_adjusted = True
                                        elif srv_total > 1024 and expected_sz <= 0:
                                            expected_sz = srv_total
                                        mode = "ab" if resp.status_code == 206 and offset > 0 else "wb"
                                        if mode == "wb":
                                            offset = 0
                                        t_window = time.monotonic()
                                        bytes_window = 0
                                        cur_file_bytes = offset
                                        with part_file.open(mode) as fh:
                                            for chunk in resp.iter_bytes(131072):
                                                if task.cancel_event.is_set():
                                                    raise InterruptedError()
                                                fh.write(chunk)
                                                n = len(chunk)
                                                if n > 0:
                                                    made_progress = True
                                                cur_file_bytes += n
                                                bytes_window += n
                                                task.downloaded_bytes = completed_prior + cur_file_bytes + later_ready
                                                if task.total_bytes > 0:
                                                    task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                                                dt = time.monotonic() - t_window
                                                if dt >= 0.4:
                                                    task.speed_mbps = round((bytes_window / 1048576.0) / dt, 1)
                                                    t_window = time.monotonic()
                                                    bytes_window = 0
                                                task.message = (
                                                    f"[{idx + 1}/{len(all_files)}] {fname} · "
                                                    f"{task.downloaded_bytes / (1024 ** 3):.2f} / {max(task.total_bytes, 1) / (1024 ** 3):.2f} GB"
                                                    + (f" ({task.speed_mbps} MB/s)" if task.speed_mbps > 0 else "")
                                                )
                                                _emit()
                                actual_sz = part_file.stat().st_size if part_file.is_file() else 0
                                auth_expected = srv_total if srv_total > 1024 else expected_sz
                                if actual_sz == 0 or (auth_expected > 0 and actual_sz != auth_expected):
                                    raise RuntimeError("连接中断，支持点击继续断点续传")
                                part_file.replace(final_file)
                                file_ok = True
                                break
                            except InterruptedError:
                                raise
                            except Exception as exc:
                                last_err = exc
                                if hard_skip_url or not made_progress:
                                    break
                                continue

                    if not file_ok:
                        raise RuntimeError(
                            f"魔搭社区与 HuggingFace 国内镜像 ({self.get_hf_mirror_url()}) 均无法下载该文件，请检查网络/代理或在「服务设置」更换 HF 镜像站后点击「继续下载」（断点进度已保留）。"
                            + (f" 详情：{last_err}" if last_err else "")
                        )
                    linked_final = _ensure_alias_link(final_file, alias_file)
                    completed_prior += linked_final.stat().st_size
                    final_paths.append(linked_final)

                shard_count = len(variant["files"])
                main_shards = [str(p) for p in final_paths[:shard_count]]
                aux_saved: dict[str, Path] = {}
                for slot_idx, (slot_name, _) in enumerate(aux_slots):
                    if shard_count + slot_idx < len(final_paths):
                        aux_saved[slot_name] = final_paths[shard_count + slot_idx]

                mmproj_saved = str(aux_saved["mmproj"]) if "mmproj" in aux_saved else ""
                ple_saved = str(aux_saved["ple"]) if "ple" in aux_saved else ""
                vae_saved = str(aux_saved["vae"]) if "vae" in aux_saved else ""
                audio_vae_saved = str(aux_saved["audio_vae"]) if "audio_vae" in aux_saved else ""
                te_saved = str(aux_saved["te"]) if "te" in aux_saved else ""
                llm_vis_saved = str(aux_saved["llm_vision"]) if "llm_vision" in aux_saved else ""
                connectors_saved = str(aux_saved["embeddings_connectors"]) if "embeddings_connectors" in aux_saved else ""
                clip_l_saved = str(aux_saved["clip_l"]) if "clip_l" in aux_saved else ""
                clip_g_saved = str(aux_saved["clip_g"]) if "clip_g" in aux_saved else ""
                clip_vis_saved = str(aux_saved["clip_vision"]) if "clip_vision" in aux_saved else ""

                main_meta = inspect_gguf_file(Path(main_shards[0]))
                mm_meta = inspect_gguf_file(Path(mmproj_saved)) if mmproj_saved else {}
                final_cap = resolve_dynamic_capability(
                    f"{repo_id} {Path(main_shards[0]).stem}",
                    main_meta=main_meta,
                    mmproj_meta=mm_meta,
                    has_mmproj_file=bool(mmproj_saved),
                ) if capability in ("", "auto", "chat") else capability

                def _rel_or_empty(p_str: str) -> str:
                    if not p_str:
                        return ""
                    try:
                        return Path(p_str).relative_to(self.models_root).as_posix()
                    except ValueError:
                        return ""

                record = {
                    "id": model_id,
                    "title": f"{repo_id.split('/')[-1]} ({quant})",
                    "repo_id": repo_id,
                    "source": source,
                    "capability": final_cap,
                    "quant": quant,
                    "model_path": main_shards[0],
                    "rel_model_path": _rel_or_empty(main_shards[0]),
                    "shard_paths": main_shards,
                    "mmproj_path": mmproj_saved,
                    "rel_mmproj_path": _rel_or_empty(mmproj_saved),
                    "ple_path": ple_saved,
                    "rel_ple_path": _rel_or_empty(ple_saved),
                    "vae_path": vae_saved,
                    "rel_vae_path": _rel_or_empty(vae_saved),
                    "audio_vae_path": audio_vae_saved,
                    "rel_audio_vae_path": _rel_or_empty(audio_vae_saved),
                    "te_path": te_saved,
                    "rel_te_path": _rel_or_empty(te_saved),
                    "te_kind": te_kind,
                    "llm_vision_path": llm_vis_saved,
                    "rel_llm_vision_path": _rel_or_empty(llm_vis_saved),
                    "embeddings_connectors_path": connectors_saved,
                    "rel_embeddings_connectors_path": _rel_or_empty(connectors_saved),
                    "clip_l_path": clip_l_saved,
                    "rel_clip_l_path": _rel_or_empty(clip_l_saved),
                    "clip_g_path": clip_g_saved,
                    "rel_clip_g_path": _rel_or_empty(clip_g_saved),
                    "clip_vision_path": clip_vis_saved,
                    "rel_clip_vision_path": _rel_or_empty(clip_vis_saved),
                    "gguf_meta": {
                        "architecture": main_meta.get("architecture", ""),
                        "context_length": main_meta.get("context_length", 0),
                        "has_chat_template": main_meta.get("has_chat_template", False),
                        "supports_thinking_kwarg": main_meta.get("supports_thinking_kwarg", False),
                        "diffusion_layout": main_meta.get("diffusion_layout", ""),
                        "has_guidance_embed": main_meta.get("has_guidance_embed", False),
                        "languages": mm_meta.get("languages") or main_meta.get("languages") or [],
                        "embedded_voices": mm_meta.get("embedded_voices") or main_meta.get("embedded_voices") or [],
                    },
                    "size_bytes": completed_prior,
                    "remote_sha256": str(variant["files"][0].get("sha256") or ""),
                    "remote_rel_path": str(variant["files"][0].get("path") or ""),
                    "update_available": False,
                    "managed": True,
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                with self._lock:
                    items = [
                        x for x in self._load_installed_raw()
                        if x.get("id") != model_id
                        and not (
                            x.get("repo_id") == repo_id
                            and _is_ple_or_ngram_gguf(Path(str(x.get("model_path") or "")).name)
                        )
                    ]
                    items.insert(0, record)
                    self._save_installed_raw(items)

                task.state = "complete"
                task.progress = 1.0
                task.message = "下载完成，可立即加载使用"
                _emit(force=True)
            except InterruptedError:
                task.state = "paused"
                task.message = "已暂停（已下载进度已保存，随时可续传）"
                _emit(force=True)
            except Exception as exc:
                task.state = "error"
                task.message = f"下载中断: {exc}"
                _emit(force=True)

        threading.Thread(target=_worker, daemon=True, name=f"gguf-dl-{task.task_id}").start()
        return task

    def pause_download(self, model_id: str) -> None:
        with self._lock:
            t = self.tasks.get(model_id)
            if t and t.state in ("queued", "downloading"):
                t.cancel_event.set()

    def resume_download(
        self,
        model_id: str,
        *,
        on_update: Optional[Callable[[GgufDownloadTask], None]] = None,
    ) -> Optional[GgufDownloadTask]:
        """从「我的模型」一键恢复任意已暂停或未完成的断点下载任务（若缺少远程分片清单则自动联网补齐）。"""
        with self._lock:
            old = self.tasks.get(model_id)
            if old is None:
                return None
            if old.state in ("queued", "downloading"):
                return old
            if old.variant and old.variant.get("files") and old.repo_id:
                return self.start_variant_download(
                    old.repo_id,
                    old.variant,
                    source=old.source or "modelscope",
                    capability=old.capability or "chat",
                    on_update=on_update,
                )
            old.cancel_event = threading.Event()
            old.state = "queued"
            old.message = "正在校验远程分片信息准备续传…"

        self._notify_task_listeners(old)

        def _resolve_and_start() -> None:
            try:
                detail = self.inspect_repo_variants(old.repo_id, source=old.source or "modelscope")
                variants = list(detail.get("variants") or [])
                q_up = (old.quant or "").upper()
                chosen = next((v for v in variants if str(v.get("quant") or "").upper() == q_up), None)
                if chosen is None and old.part_files:
                    part_stem = Path(old.part_files[0]).name[:-5].lower()
                    chosen = next(
                        (v for v in variants if any(Path(str(f.get("path") or "")).name.lower() == part_stem for f in (v.get("files") or []))),
                        None,
                    )
                if chosen is None and variants:
                    chosen = variants[0]
                if chosen is None:
                    raise RuntimeError(f"未能在仓库 {old.repo_id} 中定位对应量化版本")
                with self._lock:
                    old.state = "paused"
                self.start_variant_download(
                    old.repo_id,
                    chosen,
                    source=str(detail.get("source") or old.source or "modelscope"),
                    capability=str(detail.get("capability") or old.capability or "chat"),
                    on_update=on_update,
                )
            except Exception as exc:
                with self._lock:
                    old.state = "error"
                    old.message = f"获取续传信息失败: {exc}"
                    self._save_unfinished_tasks_unlocked()
                if on_update:
                    try:
                        on_update(old)
                    except Exception:
                        pass
                self._notify_task_listeners(old)

        threading.Thread(target=_resolve_and_start, daemon=True, name="gguf-dl-resume").start()
        return old

    def discard_download(self, model_id: str) -> bool:
        """取消下载任务并彻底清理磁盘上的 .part 临时分片缓存。"""
        with self._lock:
            t = self.tasks.get(model_id)
            if t is None:
                return False
            t.cancel_event.set()

        # 等待下载线程退出文件写入句柄
        deadline = time.monotonic() + 1.2
        while t.state in ("queued", "downloading") and time.monotonic() < deadline:
            time.sleep(0.05)

        with self._lock:
            installed = self._load_installed_raw()
            used_files: set[Path] = set()
            for it in installed:
                for k in (
                    "model_path", "mmproj_path", "ple_path", "vae_path", "audio_vae_path",
                    "te_path", "llm_vision_path", "embeddings_connectors_path",
                    "clip_l_path", "clip_g_path", "clip_vision_path",
                ):
                    if it.get(k):
                        used_files.add(Path(str(it[k])).resolve())
                for sp in (it.get("shard_paths") or []):
                    if sp:
                        used_files.add(Path(str(sp)).resolve())

            candidate_Write_paths: list[Path] = [Path(p) for p in (t.part_files or []) if p]
            if t.repo_id:
                slug = re.sub(r"[^A-Za-z0-9._-]+", "__", t.repo_id)
                dest_dir = self.models_root / slug
                if dest_dir.is_dir() and dest_dir.resolve().is_relative_to(self.models_root.resolve()):
                    for fm in list((t.variant or {}).get("files") or []):
                        fn = Path(str(fm.get("path") or "")).name
                        if fn:
                            candidate_Write_paths.append(dest_dir / f"{fn}.part")
                            shard_fp = dest_dir / fn
                            if shard_fp.is_file() and shard_fp.resolve() not in used_files:
                                candidate_Write_paths.append(shard_fp)

            touched_dirs: set[Path] = set()
            for cp in candidate_Write_paths:
                try:
                    if cp.is_file() and cp.resolve().is_relative_to(self.models_root.resolve()):
                        touched_dirs.add(cp.parent)
                        cp.unlink(missing_ok=True)
                except Exception:
                    pass

            for d in touched_dirs:
                try:
                    if d.is_dir() and d != self.models_root and not any(d.iterdir()):
                        d.rmdir()
                except Exception:
                    pass

            self.tasks.pop(model_id, None)
            self._save_unfinished_tasks_unlocked()
        self._notify_task_listeners(t)
        return True

    def cancel_all_downloads(self) -> None:
        with self._lock:
            for t in self.tasks.values():
                if t.state in ("queued", "downloading"):
                    t.cancel_event.set()

    def check_installed_updates(self) -> int:
        """检查本地托管安装的 GGUF 模型在上游官方仓库是否有哈希修复更新。"""
        items = self.list_installed_models()
        updated_flags = 0
        by_repo: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for it in items:
            if it.get("managed") and it.get("repo_id") and it.get("source") in ("modelscope", "huggingface"):
                by_repo.setdefault((it["repo_id"], it["source"]), []).append(it)

        for (repo_id, src), repo_items in by_repo.items():
            try:
                _, remote_files = self._list_remote_repo_files(repo_id, src)
                sha_map = {f["path"]: f["sha256"] for f in remote_files if f.get("sha256")}
                for it in repo_items:
                    rel = it.get("remote_rel_path") or Path(it["model_path"]).name
                    new_sha = sha_map.get(rel, "")
                    old_sha = it.get("remote_sha256") or ""
                    has_upd = bool(new_sha and old_sha and new_sha != old_sha)
                    it["update_available"] = has_upd
                    if has_upd:
                        updated_flags += 1
            except Exception:
                continue

        with self._lock:
            self._save_installed_raw(items)
        return updated_flags

    def ensure_diffusion_companions(
        self,
        model_record: dict[str, Any],
        *,
        need_vision: bool = False,
        on_progress: Optional[Callable[[float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """为已安装的独立扩散模型（如 unsloth/flux-3-image-klein-GGUF 等）按需自动补齐并绑定跨仓共享的 VAE 与文本编码器。"""
        rec = dict(model_record or {})
        model_path_str = str(rec.get("model_path") or "")
        if not model_path_str or not Path(model_path_str).is_file():
            return rec

        meta = dict(rec.get("gguf_meta") or {})
        if not meta.get("diffusion_layout"):
            inspected = inspect_gguf_file(Path(model_path_str))
            meta.update(inspected)
            rec["gguf_meta"] = meta
        if str(meta.get("diffusion_layout") or "") == "bundled":
            return rec

        repo_id = str(rec.get("repo_id") or "")
        ext_comp = resolve_external_diffusion_companions(
            repo_id,
            Path(model_path_str).name,
            architecture=str(meta.get("architecture") or ""),
            tensor_family=str(meta.get("tensor_family") or ""),
        )
        if not ext_comp:
            return rec

        existing_te_name = Path(str(rec.get("te_path") or "")).name.lower()
        is_32b_te = "32b" in existing_te_name and Path(str(rec.get("te_path") or "")).is_file()

        slot_defs: list[tuple[str, str, str, dict[str, Any]]] = []
        for slot_key, path_field, rel_field in (
            ("vae", "vae_path", "rel_vae_path"),
            ("audio_vae", "audio_vae_path", "rel_audio_vae_path"),
            ("te", "te_path", "rel_te_path"),
            ("embeddings_connectors", "embeddings_connectors_path", "rel_embeddings_connectors_path"),
            ("clip_l", "clip_l_path", "rel_clip_l_path"),
            ("llm_vision", "llm_vision_path", "rel_llm_vision_path"),
        ):
            if slot_key == "embeddings_connectors" and is_32b_te:
                continue
            if slot_key == "llm_vision" and (not need_vision or is_32b_te):
                # 仅在上传了参考图进行图像编辑时才按需拉取视觉投影头，文生图免额外下载
                cur_vis = str(rec.get(path_field) or "")
                if cur_vis and Path(cur_vis).is_file():
                    continue
                cand_shared = self.models_root / "_shared_aux" / Path(str((ext_comp.get(slot_key) or {}).get("path") or "x")).name
                if ext_comp.get(slot_key) and cand_shared.is_file():
                    rec[path_field] = str(cand_shared)
                    rec[rel_field] = cand_shared.relative_to(self.models_root).as_posix()
                continue
            comp_info = ext_comp.get(slot_key)
            if not comp_info:
                continue
            cur_p = str(rec.get(path_field) or "").strip()
            if cur_p and Path(cur_p).is_file() and Path(cur_p).stat().st_size > 1024:
                continue
            slot_defs.append((slot_key, path_field, rel_field, dict(comp_info)))

        if ext_comp.get("te_kind") and not rec.get("te_kind"):
            rec["te_kind"] = str(ext_comp["te_kind"])

        if not slot_defs:
            return rec

        shared_dir = self.models_root / "_shared_aux"
        shared_dir.mkdir(parents=True, exist_ok=True)
        sib_dir = Path(model_path_str).parent

        # 先检查本地 _shared_aux/ 或同目录是否已有现成文件可零流量秒绑
        to_download: list[tuple[str, str, str, dict[str, Any], Path]] = []
        changed_local = False
        for slot_key, path_field, rel_field, comp_info in slot_defs:
            fname = Path(str(comp_info["path"])).name
            exp_sz = int(comp_info.get("size") or 0)
            found_p: Optional[Path] = None
            for cand_dir in (sib_dir, shared_dir):
                cp = cand_dir / fname
                if self._is_ready_weight_file(cp, exp_sz, is_shared_aux=True):
                    found_p = cp
                    break
            if found_p is not None:
                rec[path_field] = str(found_p)
                try:
                    rec[rel_field] = found_p.relative_to(self.models_root).as_posix()
                except ValueError:
                    rec[rel_field] = ""
                changed_local = True
            else:
                to_download.append((slot_key, path_field, rel_field, comp_info, shared_dir / fname))

        if to_download:
            total_b = sum(max(1, int(it[3].get("size") or 0)) for it in to_download)
            done_prior = 0
            for idx, (slot_key, path_field, rel_field, comp_info, dst_file) in enumerate(to_download):
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("已取消配套编码器下载")
                fname = dst_file.name
                exp_sz = int(comp_info.get("size") or 0)
                part_file = shared_dir / f"{fname}.part"
                urls = self._build_download_urls(
                    str(comp_info["repo_id"]),
                    str(comp_info["path"]),
                    str(comp_info.get("source") or "modelscope"),
                )
                ok = False
                last_err: Optional[Exception] = None
                for cand_url in urls:
                    if ok:
                        break
                    for _attempt_aux in range(3):
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("已取消配套编码器下载")
                        offset = part_file.stat().st_size if part_file.is_file() else 0
                        headers = {"User-Agent": "MTools-Desktop"}
                        if offset > 0:
                            headers["Range"] = f"bytes={offset}-"
                        made_progress = False
                        hard_skip = False
                        try:
                            with httpx.Client(follow_redirects=True, timeout=45.0, headers=headers) as client:
                                with client.stream("GET", cand_url) as resp:
                                    srv_total = self._extract_http_total_size(resp, offset)
                                    if resp.status_code == 416:
                                        auth_sz = srv_total if srv_total > 1024 else exp_sz
                                        if auth_sz > 0 and offset == auth_sz:
                                            part_file.replace(dst_file)
                                            ok = True
                                            break
                                        if offset > 0:
                                            part_file.unlink(missing_ok=True)
                                            made_progress = True
                                            continue
                                        hard_skip = True
                                        break
                                    if resp.status_code not in (200, 206):
                                        hard_skip = True
                                        break
                                    if srv_total > 1024:
                                        if exp_sz > 0 and srv_total != exp_sz:
                                            total_b = max(1, total_b + (srv_total - exp_sz))
                                        exp_sz = srv_total
                                    mode = "ab" if resp.status_code == 206 and offset > 0 else "wb"
                                    if mode == "wb":
                                        offset = 0
                                    cur_b = offset
                                    t_win = time.monotonic()
                                    win_b = 0
                                    spd = 0.0
                                    last_ui = 0.0
                                    with part_file.open(mode) as fh:
                                        for chunk in resp.iter_bytes(131072):
                                            if cancel_event and cancel_event.is_set():
                                                raise InterruptedError("已取消配套编码器下载")
                                            fh.write(chunk)
                                            n = len(chunk)
                                            if n > 0:
                                                made_progress = True
                                            cur_b += n
                                            win_b += n
                                            now = time.monotonic()
                                            if now - t_win >= 0.4:
                                                spd = round((win_b / 1048576.0) / (now - t_win), 1)
                                                t_win = now
                                                win_b = 0
                                            if on_progress and (now - last_ui >= 0.15):
                                                last_ui = now
                                                overall = done_prior + cur_b
                                                ratio = min(0.95, max(0.02, overall / float(total_b)))
                                                pct = int(ratio * 100)
                                                spd_txt = f" · {spd} MB/s" if spd > 0 else ""
                                                on_progress(
                                                    ratio * 0.45,
                                                    f"首次使用自动配齐配套编码器/VAE [{idx + 1}/{len(to_download)}] {fname} ({pct}%{spd_txt})…",
                                                )
                            got_sz = part_file.stat().st_size if part_file.is_file() else 0
                            auth_expected = srv_total if srv_total > 1024 else exp_sz
                            if got_sz == 0 or (auth_expected > 0 and got_sz != auth_expected):
                                raise RuntimeError("连接中断，再次点击生成即可接着上次进度续传")
                            part_file.replace(dst_file)
                            ok = True
                            break
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            last_err = exc
                            if hard_skip or not made_progress:
                                break
                            continue
                if not ok:
                    raise RuntimeError(
                        f"自动下载该扩散模型所需的配套组件 {fname} 失败（断点进度已保留，再次点击生成即可续传）。"
                        + (f" 详情：{last_err}" if last_err else "")
                    )
                done_prior += dst_file.stat().st_size
                rec[path_field] = str(dst_file)
                rec[rel_field] = dst_file.relative_to(self.models_root).as_posix()
                changed_local = True

        if changed_local and rec.get("id"):
            with self._lock:
                items = self._load_installed_raw()
                for it in items:
                    if it.get("id") == rec["id"]:
                        for k in (
                            "vae_path", "rel_vae_path",
                            "audio_vae_path", "rel_audio_vae_path",
                            "te_path", "rel_te_path", "te_kind",
                            "llm_vision_path", "rel_llm_vision_path",
                            "embeddings_connectors_path", "rel_embeddings_connectors_path",
                            "clip_l_path", "rel_clip_l_path",
                            "gguf_meta",
                        ):
                            if rec.get(k):
                                it[k] = rec[k]
                        break
                self._save_installed_raw(items)
        return rec
