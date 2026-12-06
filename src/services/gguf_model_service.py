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
        "title": "Unlimited 矢量图标生成",
        "org": "markldn",
        "capability": "svg",
        "downloads": 21700,
        "rec_bytes": 3951234080,
        "summary": "一句话生成干净可缩放的矢量图标与扁平插画，可直接保存为 SVG",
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


def infer_repo_capability(repo_id: str, tags: Optional[list[str]] = None) -> str:
    low = repo_id.lower()
    tset = {str(t).lower() for t in (tags or [])}
    if "svg" in low:
        return "svg"
    if any(
        k in low
        for k in ("minimax-music", "yue2", "yue-", "acestep", "ace-step", "musicgen")
    ) or ("text-to-music" in tset):
        return "music_gen"
    if any(
        k in low
        for k in (
            "-tts", "_tts", "/tts", "kokoro", "voxcpm", "chatterbox",
            "outetts", "orpheus", "soprano", "tiny-voca", "zonos", "drama-3",
        )
    ) or ("text-to-speech" in tset):
        return "tts"
    if any(
        k in low
        for k in (
            "wan2.1", "wan2.2", "wan-1.3b", "wan-14b", "wan_",
            "ltx-video", "ltx2", "cogvideo", "hunyuanvideo", "mochi-1",
        )
    ) or ("text-to-video" in tset or "image-to-video" in tset):
        return "video_gen"
    if any(
        k in low
        for k in (
            "z-image", "z_image", "flux", "sdxl", "sd3", "sd-turbo", "sd_turbo",
            "dreamshaper", "stable-diffusion", "qwen-image", "hunyuanimage",
            "kolors", "playground-v",
        )
    ) or ("text-to-image" in tset):
        return "image_gen"
    if any(
        k in low
        for k in (
            "-vl", "_vl", "vision", "ocr", "molmo", "smolvlm", "pixtral",
            "minicpm-v", "minicpm-o", "qwen4-", "inkling-2", "gemma-4",
            "docling", "bonsai-2",
        )
    ) or ("image-text-to-text" in tset):
        return "vision"
    return "chat"


def extract_quant_label(filename: str) -> tuple[str, int, str]:
    up = filename.upper()
    for q_name, score, badge in _QUANT_PATTERNS:
        if q_name in up:
            return q_name, score, badge
    m = re.search(r"([I]?Q\d(?:_[A-Z0-9]+)*|BF16|FP16|F16|F32)", up)
    if m:
        return m.group(1), 60, ""
    return "GGUF", 50, ""


def _is_auxiliary_gguf(rel_path: str, *, repo_capability: str = "chat") -> bool:
    """识别非独立主模型的附属权重文件（如 mmproj 视觉/语音头、VAE 解码器、文本编码器、MTP 头、LoRA）。"""
    low = rel_path.replace("\\", "/").lower()
    fname = low.rsplit("/", 1)[-1]
    if low.startswith("old/"):
        return True
    if "mmproj" in fname:
        return True
    if "/mtp/" in f"/{low}" or fname.startswith(("mtp-", "mtp_")) or "-mtp-" in fname or "_mtp_" in fname:
        return True
    if any(k in fname for k in ("imatrix", "lora", "adapter")):
        return True
    if repo_capability in ("image_gen", "video_gen"):
        if "vae" in fname or fname.startswith(("ae-", "ae_")):
            return True
        if any(k in fname for k in ("umt5", "t5xxl", "clip_l", "clip_g", "clip-l", "qwen_3_4b")):
            return True
    return False


def _is_auxiliary_repo(repo_id: str) -> bool:
    low = repo_id.lower().split("/")[-1]
    return low.startswith(("mmproj-", "mmproj_", "mtp-", "mtp_")) or low.endswith(("-mtp-gguf", "_mtp_gguf"))


def detect_hardware_budget() -> dict[str, Any]:
    """探测本机物理内存与可用 GPU 显存预算，生成面向普通用户的硬件摘要与模型体积上限建议。"""
    ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
    vram_gb = 0.0
    gpu_name = ""
    sys_name = platform.system()

    if sys_name == "Darwin" and "arm" in (platform.machine() or "").lower():
        # Apple Silicon 统一内存架构可将 ~70% 物理内存直接用于 GPU 加速推理
        vram_gb = round(ram_gb * 0.70, 1)
        gpu_name = "Apple 芯片统一内存"
        device_summary = f"Apple 芯片 · {ram_gb:.0f} GB 统一内存"
    else:
        nvsmi = shutil.which("nvidia-smi")
        if nvsmi:
            try:
                res = subprocess.run(
                    [nvsmi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0 and res.stdout.strip():
                    first = res.stdout.strip().splitlines()[0]
                    parts = [p.strip() for p in first.split(",")]
                    if len(parts) >= 2:
                        gpu_name = parts[0]
                        vram_gb = round(float(parts[1]) / 1024.0, 1)
            except Exception:
                pass
        if gpu_name and vram_gb > 0:
            device_summary = f"{gpu_name} ({vram_gb:.0f} GB 显存) + {ram_gb:.0f} GB 内存"
        else:
            device_summary = f"本机内存 {ram_gb:.0f} GB"

    effective_fast_gb = max(vram_gb, ram_gb * 0.55)
    max_hybrid_gb = ram_gb * 0.78 + (vram_gb * 0.5 if sys_name != "Darwin" else 0.0)
    recommend_max_file_gb = round(max(0.8, (effective_fast_gb - 0.4) / 1.18), 1)
    return {
        "ram_gb": ram_gb,
        "vram_gb": vram_gb,
        "gpu_name": gpu_name or ("通用显卡 / CPU" if sys_name != "Darwin" else "Mac"),
        "device_summary": device_summary,
        "fast_budget_gb": round(effective_fast_gb, 1),
        "hybrid_budget_gb": round(max_hybrid_gb, 1),
        "recommend_max_file_gb": recommend_max_file_gb,
    }


def evaluate_model_fit_detail(size_bytes: int, hw: dict[str, Any]) -> dict[str, Any]:
    """根据真实模型文件总字节数返回流畅度等级、预估内存占用与通俗评估说明。"""
    if size_bytes <= 0:
        return {
            "tone": "neutral",
            "label": "体积待获取",
            "runtime_gb": 0.0,
            "reason": "正在读取该模型的真实文件大小…",
        }
    file_gb = size_bytes / (1024 ** 3)
    need_gb = round(file_gb * 1.18 + 0.35, 1)
    ram_txt = f"{hw.get('ram_gb', 0):.0f} GB"
    if need_gb <= hw["fast_budget_gb"]:
        return {
            "tone": "ok",
            "label": "本机流畅",
            "runtime_gb": need_gb,
            "reason": f"预计占用约 {need_gb} GB 内存，你的电脑（{ram_txt}）可流畅运行",
        }
    if need_gb <= hw["hybrid_budget_gb"]:
        return {
            "tone": "warn",
            "label": "可跑但偏慢",
            "runtime_gb": need_gb,
            "reason": f"预计占用约 {need_gb} GB 内存，接近本机可用上限，建议关闭大型软件后使用",
        }
    return {
        "tone": "error",
        "label": "带不动（内存不足）",
        "runtime_gb": need_gb,
        "reason": f"运行至少需约 {need_gb} GB 可用内存，超出本机容量（{ram_txt}），加载易卡死或失败",
    }


def evaluate_model_fit(size_bytes: int, hw: dict[str, Any]) -> tuple[str, str]:
    """兼容简版元组返回 ('ok'|'warn'|'error', 提示文案)。"""
    d = evaluate_model_fit_detail(size_bytes, hw)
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
                svc = cls(Path(config_service.get_data_dir()))
                cls._instances[root] = svc
            return svc

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.models_root = self.data_dir / "models" / "gguf"
        self.models_root.mkdir(parents=True, exist_ok=True)
        self.feed_cache_file = self.models_root / "feed_cache.json"
        self.size_cache_file = self.models_root / "repo_sizes.json"
        self.installed_file = self.models_root / "installed.json"

        self._lock = threading.RLock()
        self.tasks: dict[str, GgufDownloadTask] = {}
        self._hw_cache: Optional[dict[str, Any]] = None
        self._size_cache: dict[str, int] = self._load_size_cache()
        AppLifecycleRegistry.register(f"gguf_dl:{id(self)}", self.cancel_all_downloads)

    def _load_size_cache(self) -> dict[str, int]:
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
                        if isinstance(v, int) and v > 0:
                            out[str(k).lower()] = v
            except Exception:
                pass
        return out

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
                    for aux_key, rel_key in (("vae_path", "rel_vae_path"), ("te_path", "rel_te_path")):
                        raw_aux = str(item.get(aux_key) or "")
                        if raw_aux or item.get(rel_key):
                            aux_res = self._resolve_stored_file(raw_aux, str(item.get(rel_key) or ""))
                            new_aux = str(aux_res) if aux_res is not None else ""
                            if new_aux != raw_aux:
                                item[aux_key] = new_aux
                                changed = True
                    valid.append(item)
                else:
                    changed = True
            if changed:
                self._save_installed_raw(valid)
            return valid

    def get_installed_model(self, model_id: str) -> Optional[dict[str, Any]]:
        for m in self.list_installed_models():
            if m.get("id") == model_id:
                return m
        return None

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
                for p_str in [
                    *(target.get("shard_paths") or [target.get("model_path")]),
                    target.get("mmproj_path") or "",
                    target.get("vae_path") or "",
                    target.get("te_path") or "",
                ]:
                    if not p_str:
                        continue
                    # 保护被其他已安装量化版本共用的 mmproj / VAE / 编码器文件
                    still_used = any(
                        p_str in (
                            *(o.get("shard_paths") or [o.get("model_path")]),
                            o.get("mmproj_path") or "",
                            o.get("vae_path") or "",
                            o.get("te_path") or "",
                        )
                        for o in remaining
                    )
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

        mmp_str = ""
        if mmproj_path:
            mmp = Path(mmproj_path).expanduser().resolve()
            if mmp.is_file():
                mmp_str = str(mmp)
        else:
            # 自动探测同目录下配对的 mmproj-*.gguf
            sibling_mmprojs = sorted(p for p in mp.parent.glob("*mmproj*.gguf") if p.is_file() and p != mp)
            if sibling_mmprojs:
                mmp_str = str(sibling_mmprojs[0])

        cap = capability if capability != "auto" else (
            "vision" if mmp_str else infer_repo_capability(f"{mp.parent.name}/{mp.stem}")
        )
        quant, _, _ = extract_quant_label(mp.name)
        sz = mp.stat().st_size + (Path(mmp_str).stat().st_size if mmp_str else 0)
        entry_id = f"local:{mp.stem}"

        record = {
            "id": entry_id,
            "title": mp.stem,
            "repo_id": mp.parent.name,
            "source": "local",
            "capability": cap,
            "quant": quant,
            "model_path": str(mp),
            "shard_paths": [str(mp)],
            "mmproj_path": mmp_str,
            "size_bytes": sz,
            "remote_sha256": "",
            "update_available": False,
            "managed": False,
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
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
                if "mmproj" in p.name.lower():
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
            out.append({
                "repo_id": repo_id,
                "source": "modelscope",
                "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                "org": org,
                "capability": infer_repo_capability(repo_id, m.get("Tasks") or []),
                "downloads": dl,
                "summary": desc[:90] if desc else "支持离线本地运行的 AI 模型",
            })
        return out

    def _query_huggingface_gguf(self, keyword: str, *, limit: int = 20) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "filter": "gguf",
            "sort": "trendingScore",
            "direction": "-1",
            "limit": str(limit),
        }
        if keyword and keyword.upper() != "GGUF":
            params["search"] = keyword
        for host in ("https://huggingface.co", "https://hf-mirror.com"):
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
                    tags = list(m.get("tags") or [])
                    if m.get("pipeline_tag"):
                        tags.append(str(m["pipeline_tag"]))
                    out.append({
                        "repo_id": repo_id,
                        "source": "huggingface",
                        "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                        "org": org,
                        "capability": infer_repo_capability(repo_id, tags),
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
            for it in rows:
                sz = int(it.get("rec_bytes") or 0) or self.get_cached_repo_size(it["repo_id"])
                it["rec_bytes"] = sz
                fit = evaluate_model_fit_detail(sz, hw)
                it["fit_tone"] = fit["tone"]
                it["fit_label"] = fit["label"]
            return rows

        # 无搜索词时优先使用 4 小时内的新鲜缓存，避免每次切标签重复请求网络
        if not q and not force_refresh and self.feed_cache_file.is_file():
            try:
                cached = json.loads(self.feed_cache_file.read_text(encoding="utf-8"))
                if time.time() - float(cached.get("ts") or 0) < 14400 and cached.get("items"):
                    items = _attach_fit(cached["items"])
                    return [x for x in items if category == "all" or x.get("capability") == category]
            except Exception:
                pass

        merged_by_key: dict[str, dict[str, Any]] = {}

        def _add_many(rows: list[dict[str, Any]], *, prefer: bool = False) -> None:
            for it in rows:
                norm_key = it["repo_id"].lower()
                existing = merged_by_key.get(norm_key)
                if existing is None:
                    merged_by_key[norm_key] = dict(it)
                elif prefer:
                    # 保留种子库中已经校准的友好中文标题、简介与体积
                    merged = dict(it)
                    if existing.get("rec_bytes") and not merged.get("rec_bytes"):
                        merged["rec_bytes"] = existing["rec_bytes"]
                    if existing in OFFICIAL_SEED_REPOS or norm_key in {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}:
                        merged["title"] = existing["title"]
                        merged["summary"] = existing["summary"]
                        merged["capability"] = existing["capability"]
                    merged_by_key[norm_key] = merged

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
                    json.dumps({"ts": time.time(), "items": all_items[:60]}, ensure_ascii=False, indent=2),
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
            try:
                if src == "modelscope":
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
                else:
                    for host in ("https://hf-mirror.com", "https://huggingface.co"):
                        r = httpx.get(
                            f"{host}/api/models/{repo_id}/tree/main?recursive=true",
                            timeout=7.0,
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
        raise RuntimeError(f"无法读取仓库 {repo_id} 的模型文件列表: {last_err or '未找到模型文件'}")

    def inspect_repo_variants(self, repo_id: str, *, source: str = "modelscope") -> dict[str, Any]:
        resolved_source, gguf_files = self._list_remote_repo_files(repo_id, source)
        hw = self.hardware_info()
        inferred_cap = infer_repo_capability(repo_id)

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
        best_te: Optional[dict[str, Any]] = None
        te_kind: str = ""
        if inferred_cap in ("image_gen", "video_gen"):
            vaes = [
                f for f in gguf_files
                if "vae" in Path(f["path"]).name.lower() or Path(f["path"]).name.lower().startswith(("ae-", "ae_"))
            ]
            if vaes:
                best_vae = vaes[0]
                if int(best_vae.get("size") or 0) <= 2048:
                    best_vae["size"] = self._probe_head_size(repo_id, best_vae["path"], resolved_source)
            tes = [
                f for f in gguf_files
                if any(k in Path(f["path"]).name.lower() for k in ("umt5", "t5xxl", "qwen_3_4b"))
            ]
            if tes:
                tes.sort(key=lambda f: (1 if "q4" in f["path"].lower() else 0), reverse=True)
                best_te = tes[0]
                if int(best_te.get("size") or 0) <= 2048:
                    best_te["size"] = self._probe_head_size(repo_id, best_te["path"], resolved_source)
                te_name_low = Path(best_te["path"]).name.lower()
                te_kind = "llm" if "qwen" in te_name_low else "t5xxl"

        # 合并分卷文件 (-00001-of-0000N.gguf)，并剔除 mmproj / VAE / 编码器 / MTP 等附属文件
        candidate_files = [f for f in gguf_files if not _is_auxiliary_gguf(f["path"], repo_capability=inferred_cap)]
        if inferred_cap == "video_gen":
            t2v_only = [f for f in candidate_files if "t2v" in Path(f["path"]).name.lower()]
            if t2v_only:
                candidate_files = t2v_only

        groups: dict[str, list[dict[str, Any]]] = {}
        for f in candidate_files:
            m = _SHARD_RE.match(f["path"])
            key = m.group(1) if m else f["path"]
            groups.setdefault(key, []).append(f)

        extra_aux_bytes = (
            (int(best_mmproj.get("size") or 0) if best_mmproj else 0)
            + (int(best_vae.get("size") or 0) if best_vae else 0)
            + (int(best_te.get("size") or 0) if best_te else 0)
        )

        seen_quants: set[str] = set()
        variants: list[dict[str, Any]] = []
        for _, shard_list in groups.items():
            shard_list.sort(key=lambda x: x["path"])
            for s in shard_list:
                if int(s.get("size") or 0) <= 2048:
                    s["size"] = self._probe_head_size(repo_id, s["path"], resolved_source)
            first_file = shard_list[0]
            fname = Path(first_file["path"]).name
            quant, score, badge = extract_quant_label(fname)
            if quant in seen_quants:
                continue
            seen_quants.add(quant)
            model_bytes = sum(int(s.get("size") or 0) for s in shard_list)
            total_bytes = model_bytes + extra_aux_bytes
            fit = evaluate_model_fit_detail(total_bytes, hw)
            variants.append({
                "quant": quant,
                "score": score,
                "badge": badge,
                "display_file": fname if len(shard_list) == 1 else f"{fname} (共 {len(shard_list)} 分卷)",
                "files": shard_list,
                "mmproj": best_mmproj,
                "vae": best_vae,
                "te": best_te,
                "te_kind": te_kind,
                "total_bytes": total_bytes,
                "runtime_gb": fit["runtime_gb"],
                "fit_tone": fit["tone"],
                "fit_label": fit["label"],
                "fit_reason": fit["reason"],
                "recommended": False,
            })

        all_exceed = bool(variants) and all(v["fit_tone"] == "error" for v in variants)
        if all_exceed:
            variants.sort(key=lambda v: (v["total_bytes"] if v["total_bytes"] > 0 else 10**15, -v["score"]))
        else:
            variants.sort(
                key=lambda v: (
                    2 if v["fit_tone"] == "ok" else (1 if v["fit_tone"] == "warn" else 0),
                    v["score"],
                    -v["total_bytes"],
                ),
                reverse=True,
            )
            if variants and variants[0]["fit_tone"] != "error":
                variants[0]["recommended"] = True

        if variants and variants[0]["total_bytes"] > 0:
            self._record_repo_size(repo_id, int(variants[0]["total_bytes"]))

        cap = "vision" if (best_mmproj and inferred_cap == "chat") else inferred_cap
        return {
            "repo_id": repo_id,
            "source": resolved_source,
            "capability": cap,
            "mmproj": best_mmproj,
            "vae": best_vae,
            "te": best_te,
            "te_kind": te_kind,
            "all_exceed_hardware": all_exceed,
            "variants": variants,
        }

    def enrich_repos_with_sizes(
        self,
        repos: list[dict[str, Any]],
        *,
        max_probe: int = 12,
        on_updated: Optional[Callable[[], None]] = None,
    ) -> None:
        """并发补全列表中尚未缓存真实体积的模型卡片，并刷新硬件流畅度评估标签。"""
        hw = self.hardware_info()
        need_probe = [r for r in repos[:max_probe] if int(r.get("rec_bytes") or 0) <= 0][:10]
        if not need_probe:
            return

        def _probe_one(item: dict[str, Any]) -> bool:
            try:
                info = self.inspect_repo_variants(item["repo_id"], source=item.get("source", "modelscope"))
                vs = info.get("variants") or []
                if vs and vs[0]["total_bytes"] > 0:
                    sz = int(vs[0]["total_bytes"])
                    item["rec_bytes"] = sz
                    fit = evaluate_model_fit_detail(sz, hw)
                    item["fit_tone"] = fit["tone"]
                    item["fit_label"] = fit["label"]
                    return True
            except Exception:
                pass
            return False

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_probe_one, need_probe))
        if any(results) and callable(on_updated):
            try:
                on_updated()
            except Exception:
                pass

    # ── HTTP Range 断点续传下载与上游修订检测 ──

    @staticmethod
    def _build_download_urls(repo_id: str, rel_path: str, source: str) -> list[str]:
        encoded_path = "/".join(quote(seg, safe="") for seg in rel_path.split("/"))
        ms_url = f"https://www.modelscope.cn/models/{repo_id}/resolve/master/{encoded_path}"
        hf_mirror = f"https://hf-mirror.com/{repo_id}/resolve/main/{encoded_path}"
        hf_direct = f"https://huggingface.co/{repo_id}/resolve/main/{encoded_path}"
        if source == "modelscope":
            return [ms_url, hf_mirror, hf_direct]
        return [hf_mirror, ms_url, hf_direct]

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
            )
            self.tasks[model_id] = task

        def _worker() -> None:
            slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
            dest_dir = self.models_root / slug
            dest_dir.mkdir(parents=True, exist_ok=True)

            all_files = list(variant["files"])
            mmproj_info = variant.get("mmproj")
            vae_info = variant.get("vae")
            te_info = variant.get("te")
            te_kind = str(variant.get("te_kind") or "")
            aux_slots: list[tuple[str, dict[str, Any]]] = []
            if mmproj_info:
                aux_slots.append(("mmproj", mmproj_info))
            if vae_info:
                aux_slots.append(("vae", vae_info))
            if te_info:
                aux_slots.append(("te", te_info))
            for _, info_obj in aux_slots:
                all_files.append(info_obj)

            task.state = "downloading"
            last_notify = 0.0

            def _emit(force: bool = False) -> None:
                nonlocal last_notify
                now = time.monotonic()
                if on_update and (force or (now - last_notify) >= 0.18):
                    last_notify = now
                    try:
                        on_update(task)
                    except Exception:
                        pass

            try:
                completed_prior = 0
                final_paths: list[Path] = []
                for idx, f_meta in enumerate(all_files):
                    if task.cancel_event.is_set():
                        raise InterruptedError()
                    rel_path = str(f_meta["path"])
                    expected_sz = int(f_meta.get("size") or 0)
                    fname = Path(rel_path).name
                    final_file = dest_dir / fname
                    part_file = dest_dir / f"{fname}.part"

                    if final_file.is_file() and (expected_sz <= 0 or final_file.stat().st_size == expected_sz):
                        completed_prior += final_file.stat().st_size
                        final_paths.append(final_file)
                        task.downloaded_bytes = completed_prior
                        if task.total_bytes > 0:
                            task.progress = min(0.99, completed_prior / task.total_bytes)
                        _emit()
                        continue

                    urls = self._build_download_urls(repo_id, rel_path, source)
                    file_ok = False
                    last_err: Exception | None = None
                    for cand_url in urls:
                        if task.cancel_event.is_set():
                            raise InterruptedError()
                        offset = part_file.stat().st_size if part_file.is_file() else 0
                        headers = {"User-Agent": "MTools-Desktop"}
                        if offset > 0:
                            headers["Range"] = f"bytes={offset}-"
                        try:
                            with httpx.Client(follow_redirects=True, timeout=45.0, headers=headers) as client:
                                with client.stream("GET", cand_url) as resp:
                                    if resp.status_code == 416 and expected_sz > 0 and offset >= expected_sz:
                                        part_file.replace(final_file)
                                        file_ok = True
                                        break
                                    if resp.status_code not in (200, 206):
                                        continue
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
                                            cur_file_bytes += n
                                            bytes_window += n
                                            task.downloaded_bytes = completed_prior + cur_file_bytes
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
                            if actual_sz == 0 or (expected_sz > 0 and actual_sz != expected_sz):
                                raise RuntimeError("连接中断，支持点击继续断点续传")
                            part_file.replace(final_file)
                            file_ok = True
                            break
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            last_err = exc
                            continue

                    if not file_ok:
                        raise RuntimeError(str(last_err or "所有镜像源均无法下载该文件"))
                    completed_prior += final_file.stat().st_size
                    final_paths.append(final_file)

                shard_count = len(variant["files"])
                main_shards = [str(p) for p in final_paths[:shard_count]]
                aux_saved: dict[str, Path] = {}
                for slot_idx, (slot_name, _) in enumerate(aux_slots):
                    if shard_count + slot_idx < len(final_paths):
                        aux_saved[slot_name] = final_paths[shard_count + slot_idx]

                mmproj_saved = str(aux_saved["mmproj"]) if "mmproj" in aux_saved else ""
                vae_saved = str(aux_saved["vae"]) if "vae" in aux_saved else ""
                te_saved = str(aux_saved["te"]) if "te" in aux_saved else ""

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
                    "capability": "vision" if mmproj_saved and capability == "chat" else capability,
                    "quant": quant,
                    "model_path": main_shards[0],
                    "rel_model_path": _rel_or_empty(main_shards[0]),
                    "shard_paths": main_shards,
                    "mmproj_path": mmproj_saved,
                    "rel_mmproj_path": _rel_or_empty(mmproj_saved),
                    "vae_path": vae_saved,
                    "rel_vae_path": _rel_or_empty(vae_saved),
                    "te_path": te_saved,
                    "rel_te_path": _rel_or_empty(te_saved),
                    "te_kind": te_kind,
                    "size_bytes": completed_prior,
                    "remote_sha256": str(variant["files"][0].get("sha256") or ""),
                    "remote_rel_path": str(variant["files"][0].get("path") or ""),
                    "update_available": False,
                    "managed": True,
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                with self._lock:
                    items = [x for x in self._load_installed_raw() if x.get("id") != model_id]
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
