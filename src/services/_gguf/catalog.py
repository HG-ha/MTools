# -*- coding: utf-8 -*-
"""GGUF 官方种子库、标签推断、量化命名解析与跨仓扩散配套映射。"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional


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
    ("UD-Q8_K_XL", 83, "动态 8-bit 旗舰"),
    ("UD-Q6_K_XL", 85, "动态准无损"),
    ("UD-Q5_K_XL", 91, "动态高质"),
    ("UD-Q4_K_XL", 99, "动态推荐均衡"),
    ("UD-Q3_K_XL", 72, "动态省内存"),
    ("UD-Q2_K_XL", 58, "动态超紧凑"),
    ("UD-IQ4_XS", 93, "动态高压缩"),
    ("UD-IQ3_XXS", 64, "动态极小"),
    ("UD-IQ2_XXS", 52, "动态超小"),
    ("UD-IQ2_M", 56, "动态超紧凑"),
    ("UD-IQ1_M", 48, "动态极限"),
    ("UD-IQ1_S", 46, "动态极限"),
    ("Q4_0_4_4", 77, "ARM 优化 4-bit"),
    ("Q4_0_4_8", 77, "ARM 优化 4-bit"),
    ("Q4_0_8_8", 77, "AVX 优化 4-bit"),
    ("IQ4_XS", 92, "高压缩省显存"),
    ("IQ4_NL", 91, "4-bit 均衡"),
    ("IQ3_XXS", 62, "极限省内存"),
    ("IQ3_K_M", 69, "极限小体积"),
    ("IQ3_XS", 65, "极限省内存"),
    ("IQ3_M", 68, "极限省内存"),
    ("IQ3_S", 66, "极限省内存"),
    ("IQ2_XXS", 50, "超小体积"),
    ("IQ2_XS", 51, "超小体积"),
    ("IQ2_M", 54, "超小体积"),
    ("IQ2_S", 52, "超小体积"),
    ("IQ1_M", 47, "极限压缩"),
    ("IQ1_S", 45, "极限压缩"),
    ("Q8_K_XL", 82, "8-bit 动态高精"),
    ("Q6_K_XL", 84, "准无损动态高精"),
    ("Q6_K_L", 83, "准无损增强"),
    ("Q5_K_XL", 90, "进阶动态高质"),
    ("Q5_K_L", 90, "进阶高质增强"),
    ("Q5_K_M", 90, "进阶高质"),
    ("Q5_K_S", 86, "进阶均衡"),
    ("Q4_K_XL", 98, "动态 4-bit 均衡"),
    ("Q4_K_L", 97, "4-bit 增强"),
    ("Q4_K_M", 100, "推荐均衡"),
    ("Q4_K_S", 94, "轻量均衡"),
    ("Q3_K_XL", 71, "极限动态小体积"),
    ("Q3_K_L", 71, "极限小体积增强"),
    ("Q3_K_M", 70, "极限小体积"),
    ("Q3_K_S", 67, "极限小体积"),
    ("Q2_K_XL", 57, "超低动态体积"),
    ("Q2_K_L", 56, "超低体积增强"),
    ("Q2_K_S", 53, "超低体积"),
    ("Q6_K", 82, "准无损高精"),
    ("Q8_0", 80, "8-bit 高精度"),
    ("Q8_1", 79, "8-bit 增强"),
    ("Q5_0", 83, "经典 5-bit"),
    ("Q5_1", 84, "经典 5-bit"),
    ("Q4_0", 76, "经典 4-bit"),
    ("Q4_1", 77, "经典 4-bit"),
    ("Q2_K", 55, "超低体积"),
    ("PTQ1_0", 74, "1.58-bit 极速"),
    ("PQ2_0", 75, "三值超紧凑"),
    ("TQ2_0", 75, "三值超紧凑"),
    ("TQ1_0", 74, "1.58-bit 极速"),
    ("MXFP4", 78, "4-bit 浮点"),
    ("NVFP4", 78, "4-bit 浮点"),
    ("FP8_E4M3FN", 79, "8-bit 浮点"),
    ("FP8", 79, "8-bit 浮点"),
    ("BF16", 44, "BF16 原模"),
    ("FP16", 45, "半精度原模"),
    ("FP32", 40, "全精度原模"),
    ("F16", 45, "半精度原模"),
    ("F32", 40, "全精度原模"),
]


_QUANT_REGEXES: list[tuple[re.Pattern[str], str, int, str]] = [
    (re.compile(rf"(?<![A-Z0-9]){re.escape(q_name)}(?![A-Z0-9])"), q_name, score, badge)
    for q_name, score, badge in sorted(_QUANT_PATTERNS, key=lambda item: len(item[0]), reverse=True)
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
    name_no_org = " ".join(tok.rsplit("/", 1)[-1] for tok in low.split())
    is_captioner_or_prompter = any(
        k in name_no_org
        for k in ("captioner", "caption", "prompt-writer", "prompt_writer", "prompt-enhancer", "prompt_enhancer", "prompter", "svg2text", "svg-to-text")
    )
    if (
        not is_captioner_or_prompter
        and (
            bool(re.search(r"(?:^|[-_.\s])svg(?:$|[-_.\s])", name_no_org))
            or any(k in name_no_org for k in ("unlimitedsvg", "img2svg", "text2svg", "vecsvg"))
            or bool(tset & {"text-to-svg", "image-to-svg"})
        )
    ):
        return "svg"
    if any(
        k in low
        for k in (
            "minimax-music", "yue2", "yue-", "acestep", "ace-step",
            "ace-music", "acemusic", "yingmusic", "songbloom", "diffrhythm", "musicgen",
        )
    ) or bool(tset & _MUSIC_GEN_TAGS):
        return "music_gen"
    if any(
        k in low
        for k in (
            "-tts", "_tts", "/tts", "indextts", "kokoro", "voxcpm", "chatterbox",
            "outetts", "orpheus", "soprano", "tiny-voca", "zonos", "drama-3",
            "cosyvoice", "sparktts", "f5-tts", "f5_tts", "pocket-tts", "pocket_tts",
            "fish-speech", "fish_speech", "vibevoice",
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
        has_flux_name = (
            not is_captioner_or_prompter
            and bool(re.search(r"(?:^|[-_.\s])flux(?:\.?[123])?(?:$|[-_.\s])", name_no_org))
        )
        if is_explicit_h3_image or has_flux_name or any(
            k in name_no_org
            for k in (
                "z-image", "z_image", "sdxl", "sd3", "sd-turbo", "sd_turbo",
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
                "wan2.1", "wan2.2", "wan2.5", "wan-2.1", "wan-2.2", "wan-2.5",
                "wan-1.3b", "wan-14b", "wan_",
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


def _is_audio_vae_name(path_or_name: str) -> bool:
    """判断路径或文件名是否为音频专用 VAE（仅检查文件名，避免父目录路径干扰）。"""
    fname = str(path_or_name or "").replace("\\", "/").lower().rsplit("/", 1)[-1]
    return any(k in fname for k in ("audio_vae", "audio-vae", "audiovae"))


def _is_visual_vae_name(path_or_name: str) -> bool:
    """判断路径或文件名是否为视觉图像/视频 VAE（严格排除 audio_vae）。"""
    low = str(path_or_name or "").replace("\\", "/").lower()
    if not low or _is_audio_vae_name(low):
        return False
    fname = low.rsplit("/", 1)[-1]
    return "vae" in fname or "/vae/" in f"/{low}" or fname.startswith(("ae-", "ae_", "ae."))


def resolve_external_diffusion_companions(
    repo_id: str,
    sample_names: str = "",
    *,
    architecture: str = "",
    tensor_family: str = "",
    qwen_image_v21: bool = False,
) -> dict[str, Any]:
    """当独立扩散模型仓库（如 MiniMax-H3、MiniMax-H3-Image、unsloth/flux-3-image-klein-GGUF、unsloth/Z-Image-Turbo-GGUF 等）
    仅存放量化 DiT 权重而未随仓打包文本编码器与 VAE 时，自动匹配公开免鉴权的官方配套组件（跨模型共享缓存至 _shared_aux/）。
    """
    low = f"{repo_id} {sample_names}".lower()
    repo_low = str(repo_id or "").lower()
    arch_low = str(architecture or "").lower()
    tf_low = str(tensor_family or "").lower()
    is_h3_aux_repo = any(k in repo_low for k in ("qwen3-vl", "qwen3_vl", "qwen3vl", "clipproj"))
    # 0a. MiniMax-H3-Image 6-step PDD 图像生成 DiT（专属 2D Image VAE + Qwen3-VL-4B + 25MB ClipProj 连接器）
    is_h3_img = (
        tf_low == "minimax_h3_image"
        or (
            not is_h3_aux_repo
            and any(k in low for k in ("minimax-h3-image", "minimax_h3_image", "h3-image", "h3_image"))
            and not any(k in low for k in ("p-h3-image", "p_h3_image"))
        )
    )
    if is_h3_img:
        return {
            "vae": {
                "repo_id": "Comfy-Org/MiniMax-H3-Image",
                "path": "vae/minimax_h3_image_vae_fp16.safetensors",
                "size": 1168505312,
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
    # 0b. MiniMax-H3 / HyperFlow-H3 音视频联合生成 DiT（原生 Video VAE + Audio VAE + Qwen3-VL-4B + 25MB ClipProj 连接器）
    has_h3_marker = (
        not is_h3_aux_repo
        and any(k in low for k in ("minimax-h3", "minimax_h3", "minimaxh3", "hyperflow-h3", "hyperflow_h3", "mmh3"))
        and not any(k in low for k in ("h3-image", "h3_image"))
    )
    is_h3_vid = (
        tf_low == "minimax_h3_av"
        or (arch_low == "ltx2" and has_h3_marker)
        or has_h3_marker
    )
    if is_h3_vid:
        return {
            "vae": {
                "repo_id": "Comfy-Org/MiniMax-H3",
                "path": "vae/minimax_h3_video_vae_fp16.safetensors",
                "size": 5207808496,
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
    # 0c. Qwen-Image 系列（stable-diffusion.cpp 要求 --vae + --llm，缺文本编码器会报
    #     "a checkpoint or text encoder path is required"）
    #     - 2.1 / 2.1 Turbo：Qwen3-VL-8B-Instruct 文本编码器 + 专属 qwen_image_2.1 VAE（与 1.0 的 VAE 不通用）
    #     - 1.0 / Edit：Qwen2.5-VL-7B-Instruct 文本编码器 + qwen_image VAE
    is_qwen_img = (
        tf_low == "qwen_image"
        or arch_low == "qwen_image"
        or any(k in low for k in ("qwen-image", "qwen_image", "qwenimage"))
    ) and "layered" not in low and arch_low != "qwen_image_layered"
    if is_qwen_img:
        is_v21 = bool(qwen_image_v21) or bool(re.search(r"qwen[-_ ]?image[-_ ]?2[._-]?1", low))
        if is_v21:
            return {
                "vae": {
                    "repo_id": "Comfy-Org/Qwen-Image-2.1",
                    "path": "vae/qwen_image_2.1_vae_bf16.safetensors",
                    "size": 675509688,
                    "source": "modelscope",
                    "shared": True,
                },
                "te": {
                    "repo_id": "Qwen/Qwen3-VL-8B-Instruct-GGUF",
                    "path": "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                    "size": 5027784800,
                    "source": "modelscope",
                    "shared": True,
                },
                "te_kind": "llm",
                "llm_vision": {
                    "repo_id": "Qwen/Qwen3-VL-8B-Instruct-GGUF",
                    "path": "mmproj-Qwen3VL-8B-Instruct-F16.gguf",
                    "size": 1159029824,
                    "source": "modelscope",
                    "shared": True,
                },
            }
        return {
            "vae": {
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "path": "split_files/vae/qwen_image_vae.safetensors",
                "size": 253806246,
                "source": "modelscope",
                "shared": True,
            },
            "te": {
                "repo_id": "ggml-org/Qwen2.5-VL-7B-Instruct-GGUF",
                "path": "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf",
                "size": 4683072032,
                "source": "modelscope",
                "shared": True,
            },
            "te_kind": "llm",
            "llm_vision": {
                "repo_id": "ggml-org/Qwen2.5-VL-7B-Instruct-GGUF",
                "path": "mmproj-Qwen2.5-VL-7B-Instruct-f16.gguf",
                "size": 1354162912,
                "source": "modelscope",
                "shared": True,
            },
        }
    # 0d. Wan2.1 / Wan2.2 视频生成系列（社区量化仓库通常仅含独立 DiT 权重，缺文本编码器会报
    #     "a checkpoint or text encoder path is required"）
    #     - Wan2.2-TI2V-5B / Fun-5B：使用 wan2.2_vae.safetensors + umt5-xxl-encoder
    #     - Wan2.1 (1.3B/14B) 与 Wan2.2-14B (T2V/I2V/S2V/VACE/Animate)：使用 wan_2.1_vae.safetensors + umt5-xxl-encoder
    #     - Wan2.1 图生视频/首尾帧变体额外按需配对 clip_vision_h.safetensors（Wan2.2 A14B 不需要）
    is_wan_aux_only = any(
        k in low for k in ("umt5-xxl-encoder", "umt5_xxl", "wan_2.1_vae", "wan2.2_vae", "clip_vision_h")
    )
    is_wan_vid = (
        not is_wan_aux_only
        and (
            arch_low in ("wan", "wan2")
            or bool(re.search(r"(?:^|[-_.\s/])wan[-_.]?2[._]?(?:1|2|5)(?:$|[-_.\s/])", low))
            or bool(re.search(r"(?:^|[-_.\s/])wan[-_.]?(?:14b|1\.3b|5b)(?:$|[-_.\s/])", low))
            or "dasiwa-wan" in low
            or "turbowan" in low
            or "nsfw_wan" in low
        )
    )
    if is_wan_vid:
        is_wan_5b = bool(re.search(r"(?:^|[-_.\s/])5b(?:$|[-_.\s/])", low))
        is_wan21 = bool(re.search(r"wan[-_.]?2[._]?1", low)) and not bool(re.search(r"wan[-_.]?2[._]?2", low))
        needs_wan21_clip_vis = is_wan21 and any(
            k in low for k in ("i2v", "flf2v", "inp", "vace", "humo", "magref")
        )
        wan_comp: dict[str, Any] = {
            "vae": (
                {
                    "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                    "path": "split_files/vae/wan2.2_vae.safetensors",
                    "size": 1409400960,
                    "source": "modelscope",
                    "shared": True,
                }
                if is_wan_5b
                else {
                    "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
                    "path": "split_files/vae/wan_2.1_vae.safetensors",
                    "size": 253815318,
                    "source": "modelscope",
                    "shared": True,
                }
            ),
            "te": {
                "repo_id": "city96/umt5-xxl-encoder-gguf",
                "path": "umt5-xxl-encoder-Q4_K_M.gguf",
                "size": 3655145312,
                "source": "modelscope",
                "shared": True,
            },
            "te_kind": "t5xxl",
        }
        if needs_wan21_clip_vis:
            wan_comp["clip_vision"] = {
                "repo_id": "Comfy-Org/Wan_2.1_ComfyUI_repackaged",
                "path": "split_files/clip_vision/clip_vision_h.safetensors",
                "size": 1264219396,
                "source": "modelscope",
                "shared": True,
            }
        return wan_comp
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
    sample_no_org = " ".join(tok.rsplit("/", 1)[-1] for tok in low.split())
    is_non_dit_flux = any(
        k in sample_no_org
        for k in ("captioner", "caption", "prompt-writer", "prompt_writer", "prompt-enhancer", "prompt_enhancer", "prompter")
    )
    if not is_non_dit_flux and (
        any(k in sample_no_org for k in ("flux.1", "flux-1", "flux1"))
        or (
            bool(re.search(r"(?:^|[-_.\s])flux(?:$|[-_.\s])", sample_no_org))
            and not any(x in sample_no_org for x in ("flux-2", "flux2", "flux.2", "flux_2", "flux-3", "flux3", "flux.3", "flux_3"))
        )
    ):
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


def extract_quant_label(filename: str) -> tuple[str, int, str]:
    up = filename.upper()
    for pat, q_name, score, badge in _QUANT_REGEXES:
        m = pat.search(up)
        if m:
            if not q_name.startswith("UD-") and m.start() >= 3 and up[m.start() - 3 : m.start()] == "UD-":
                if m.start() == 3 or not up[m.start() - 4].isalnum():
                    return f"UD-{q_name}", score, badge
            return q_name, score, badge
    m = re.search(
        r"(?<![A-Z0-9])((?:UD-)?(?:I?Q|TQ|PQ)\d(?:_[A-Z0-9]+)*|BF16|FP16|FP32|F16|F32|FP8|NVFP4|MXFP4)(?![A-Z0-9])",
        up,
    )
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
