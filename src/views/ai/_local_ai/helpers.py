# -*- coding: utf-8 -*-
"""本地 AI 工作台能力徽标、预设角色、SVG 解析与友好文案转换辅助函数。"""

from __future__ import annotations

from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET
from typing import Any, Optional
import flet as ft
from components.workspace_ui import (
    workspace_switch,
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from services.gguf_model_service import (
    GgufDownloadTask,
    GgufModelService,
    OFFICIAL_SEED_REPOS,
    _is_ple_or_ngram_gguf,
    evaluate_model_fit_detail,
    inspect_gguf_file,
    is_image_to_svg_model,
    resolve_model_io_modalities,
    resolve_model_reference_policy,
)


CAPABILITY_META: dict[str, tuple[str, str, object]] = {
    "chat": ("文本对话", "info", ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED),
    "vision": ("视觉多模态", "ok", ft.Icons.VISIBILITY_OUTLINED),
    "image_gen": ("图片生成", "warn", ft.Icons.PALETTE_OUTLINED),
    "video_gen": ("视频生成", "warn", ft.Icons.MOVIE_CREATION_OUTLINED),
    "tts": ("语音生成", "ok", ft.Icons.RECORD_VOICE_OVER_OUTLINED),
    "music_gen": ("音乐创作", "info", ft.Icons.MUSIC_NOTE_OUTLINED),
    "svg": ("矢量图标", "info", ft.Icons.POLYLINE_OUTLINED),
}


def _compact_ref_quota_label(pol: dict[str, Any]) -> str:
    """将模型参考策略浓缩为短小直观的胶囊标签（用于模型广场、下载栏与我的模型卡片）。"""
    mode = str(pol.get("mode") or "")
    mi = int(pol.get("max_images") or 0)
    mv = int(pol.get("max_videos") or 0)
    ma = int(pol.get("max_audios") or 0)
    if mode == "img2svg":
        return "参考: 固定1张图"
    if mode == "multi_ref_image":
        return f"参考: 1~{mi}张图"
    if mode in ("z_image_init", "single_init_image"):
        return "参考: 底图×1"
    if mode == "t2i_only":
        return "纯文生图"
    if mode == "t2v_only":
        return "纯文生视频"
    if mode == "first_last_frame":
        return "参考: 首帧+尾帧"
    if mode == "ref2va":
        return f"参考: 图×{mi}·视频×{mv}·音频×{ma}"
    if mode == "speech_to_video":
        return "参考: 人物图×1+驱动音频×1"
    if mode == "control_video":
        return "参考: 首帧×1+控制视频×1"
    if mode == "first_frame":
        return "参考: 首帧×1"
    if mode == "voice_clone":
        return "参考: 人声×1(3~15s)"
    if mode in ("vision_chat", "vision_video_chat", "omni_chat"):
        segs = [f"图≤{mi}"]
        if mv > 0:
            segs.append(f"视频≤{mv}")
        if ma > 0:
            segs.append(f"语音≤{ma}")
        return "参考: " + "·".join(segs)
    return ""


def _build_io_pills(item: dict[str, Any]) -> list[ft.Control]:
    """根据模型的真实输入输出模态与多模态参考上限生成直观胶囊标识。"""
    io = resolve_model_io_modalities(item)
    pol = resolve_model_reference_policy(item)
    in_mods = io["inputs"]
    out_mods = io["outputs"]
    in_tone = "ok" if len(in_mods) > 1 else "neutral"
    out_tone = "warn" if out_mods and out_mods[0] in ("图片", "视频", "音乐") else "info"
    pills: list[ft.Control] = [
        status_pill(f"输入: {' / '.join(in_mods)}", tone=in_tone),
        status_pill(f"输出: {' / '.join(out_mods)}", tone=out_tone),
    ]
    quota_lbl = _compact_ref_quota_label(pol)
    if quota_lbl:
        pills.append(status_pill(quota_lbl, tone="neutral"))
    return pills


ROLE_PRESETS: dict[str, tuple[str, str]] = {
    "general": ("通用助手", "你是一个温和、严谨、表达清晰的 AI 助手。请直接给出准确易懂的回答。"),
    "translate": ("中英翻译", "你是专业翻译助手。请将用户输入自然准确地翻译为目标语言（中文译英文，外文译中文），保留原有段落格式，不要附加多余解释。"),
    "summary": ("总结提炼", "请提炼核心结论、关键要点与待办事项，使用清晰的条目列表输出。"),
    "coder": ("编程助手", "你是资深软件工程师。请提供可直接运行的高质量代码，并附简短说明。"),
    "vl_ocr": ("提取表格文字", "请完整识别图片或文档中的全部文字、表格与公式，整理为清晰工整的排版输出。"),
}


STARTER_PROMPTS: dict[str, list[tuple[str, str]]] = {
    "chat": [
        ("润色工作周报", "帮我把本周零散的工作内容整理成条理清晰的周报，包含本周进展、亮点成果和下周计划。"),
        ("地道中英互译", "请将下面这段话翻译成自然地道的英文邮件表达，语气礼貌专业："),
        ("通俗解释概念", "请用通俗易懂的生活例子，给我讲清楚什么是复利效应？"),
    ],
    "vision": [
        ("提取图中表格与文字", "请完整识别图片中的文字与表格内容，整理成清晰工整的表格排版。"),
        ("看图问答分析", "请详细描述这张图片里的关键内容，并提取其中的重点信息。"),
        ("总结文档要点", "请帮我阅读附件文档，提炼出最核心的 5 个要点。"),
    ],
    "image_gen": [
        ("雨夜霓虹街景", "赛博朋克风格的雨夜城市街景，柔和的霓虹灯倒映在湿润地面，电影级光影质感，高清细节"),
        ("夏日海边小站", "温暖治愈的手绘动画风格，晴朗夏日的海边小火车站，蓝天白云与波光粼粼的海面"),
        ("极简立体图标", "极简现代 3D 玻璃质感悬浮图标，柔和蓝紫渐变灯光，干净深色背景"),
    ],
    "video_gen": [
        ("海浪拍打礁石", "夕阳余晖下的金色海面，海浪缓慢拍打岸边礁石，镜头平稳推进，电影级自然光效"),
        ("雨中咖啡馆窗景", "温暖灯光的街角咖啡馆玻璃窗，窗外细雨轻落，热咖啡升起袅袅热气"),
        ("云海日出延时", "高山云海翻涌流动，晨光穿透云层洒向山巅，大气壮阔延时摄影质感"),
    ],
    "tts": [
        ("自然中文旁白", "欢迎使用本地离线语音工作台，所有音频均在你的电脑本机合成，支持上传几秒人声样本克隆音色。"),
        ("英文播客开场", "Welcome back to today's tech briefing, generated completely offline on your personal computer."),
        ("双语通知播报", "温馨提示：下午三点的项目评审会议即将开始，请准备好演示文稿。"),
    ],
    "music_gen": [
        ("温暖木吉他民谣", "[verse]\nMorning sunlight through the quiet window\nGentle breeze across the open road\n[chorus]\nTake it slow and let the melody flow"),
        ("轻快城市流行曲", "[verse]\nCity lights are shining in the midnight rain\nWalking down the avenue again\n[chorus]\nDancing through the neon glow tonight"),
        ("治愈纯钢琴旋律", "[instrumental]\nSoft solo piano with warm ambient strings, peaceful evening atmosphere"),
    ],
    "svg": [
        ("扁平火箭图标", "生成一个现代简约扁平风格的火箭升空矢量图标，配色柔和协调，viewBox 0 0 256 256。"),
        ("自然树叶徽标", "生成一个极简几何线条风格的绿色树叶徽标矢量图形，viewBox 0 0 256 256。"),
        ("数据增长图标", "生成一个干净现代的数据柱状图与上升趋势箭头矢量图标，viewBox 0 0 256 256。"),
    ],
}


_QUANT_CLEAN_RE = re.compile(
    r"([-_\s]*(?:GGUF|I?Q\d(?:_[A-Z0-9]+)*|BF16|FP16|F16|F32|PQ\d_\d|PTQ\d_\d))+$",
    re.IGNORECASE,
)


def _inspect_svg_preview_meta(svg_code: str) -> str:
    """解析 SVG 尺寸、图形元素数量与字节大小，用于预览卡片元信息栏展示。"""
    parts: list[str] = []
    try:
        root = ET.fromstring(svg_code)
        vb = (root.attrib.get("viewBox") or "").strip().split()
        if len(vb) == 4:
            parts.append(f"{vb[2]}×{vb[3]}")
        else:
            w = (root.attrib.get("width") or "").strip()
            h = (root.attrib.get("height") or "").strip()
            if w and h:
                parts.append(f"{w}×{h}")
        shape_tags = {"path", "circle", "rect", "ellipse", "polygon", "polyline", "line", "text", "image"}
        elem_cnt = sum(
            1
            for el in root.iter()
            if (el.tag.rsplit("}", 1)[-1].lower() if "}" in el.tag else el.tag.lower()) in shape_tags
        )
        if elem_cnt > 0:
            parts.append(f"{elem_cnt} 个矢量元素")
    except Exception:
        pass
    raw_bytes = len(svg_code.encode("utf-8", errors="ignore"))
    if raw_bytes >= 1024:
        parts.append(f"{raw_bytes / 1024.0:.1f} KB")
    elif raw_bytes > 0:
        parts.append(f"{raw_bytes} B")
    return " · ".join(parts) if parts else "SVG 矢量图"


def _strip_svg_block_from_markdown(ans_txt: str, svg_code: str) -> str:
    """当消息已提取完整 SVG 预览卡片时，剔除正文中的大段原始 <svg> XML 代码，仅保留伴随文字说明。"""
    if not ans_txt or not svg_code:
        return ans_txt
    cleaned = re.sub(
        r"```(?:svg|xml|html)?\s*<svg\b[^>]*>.*?</svg>\s*```",
        "",
        ans_txt,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(
        r"<svg\b[^>]*>.*?</svg>",
        "",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned.strip()


def _friendly_model_name(raw: str) -> str:
    """去除文件名中的量化代号、GGUF 后缀与分卷括号，保留清爽可读的模型名称。"""
    s = str(raw or "").strip()
    if s.startswith("local:"):
        s = s[6:]
    s = re.sub(r"\s*\((?:I?Q\d[^)]*|BF16|FP16|F16|FP32|F32|GGUF)\)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"-\d{5}-of-\d{5}$", "", s, flags=re.IGNORECASE)
    s = _QUANT_CLEAN_RE.sub("", s).strip("-_ ")
    return s or str(raw or "本地模型")


def _friendly_edition_info(
    quant: str,
    *,
    recommended: bool,
    index: int,
    variant_bytes: int = 0,
    ref_bytes: int = 0,
) -> tuple[str, str]:
    """根据真实量化精度档位与同仓库体积关系生成前后自洽的版本标题与说明（绝不把更大体积版本描述为更省内存）。"""
    q = (quant or "").upper()
    is_larger_than_ref = bool(ref_bytes > 0 and variant_bytes > ref_bytes + 50_000_000)

    if any(k in q for k in ("Q4_K_M", "Q4_K_L", "Q4_K_XL")) or q == "Q4_K":
        return "标准均衡版", "效果与速度均衡，适合大多数电脑日常使用"
    if any(k in q for k in ("IQ1", "IQ2", "Q2", "PQ", "PTQ")):
        if is_larger_than_ref:
            return "超轻进阶版", "在超轻体积基础上提升量化精度，表现更稳"
        return "超轻省内存版", "极限压缩体积，尽可能降低内存门槛"
    if any(k in q for k in ("IQ3", "Q3")):
        if is_larger_than_ref:
            return "轻量精简版", "中等压缩精度，推理细节优于超轻版"
        return "轻量精简版", "压缩体积，占用内存比标准版更少"
    if any(k in q for k in ("IQ4", "Q4_K_S", "Q4_0", "Q4_1", "Q4")):
        if is_larger_than_ref:
            return "轻量均衡版", "均衡压缩精度，兼顾响应速度与回答质量"
        return "轻量均衡版", "占用内存适中，兼顾启动速度与日常效果"
    if any(k in q for k in ("Q5", "Q6")):
        return "高精增强版", "保留更多原版细节，复杂推理与创作表现更稳"
    if any(k in q for k in ("Q8", "F16", "FP16", "BF16", "F32", "FP32")):
        return "高精完整版", "接近原版最高精度，适合大内存电脑"
    if recommended:
        return "标准均衡版", "效果与速度均衡，适合大多数电脑日常使用"
    return f"标准版本 {index + 1}", "支持离线本地运行"


def _split_installed_resident_and_mmap_bytes(m: dict[str, Any]) -> tuple[int, int]:
    """区分已安装模型的常驻内存权重体积与按需磁盘映射 (PLE/Engram/N-gram) 词表体积，确保与模型广场口径完全一致。"""
    total_sz = int(m.get("size_bytes") or 0)
    if total_sz <= 0:
        return 0, 0
    mmap_sz = 0
    counted_paths: set[Path] = set()
    ple_p_str = str(m.get("ple_path") or "").strip()
    if ple_p_str:
        pp = Path(ple_p_str)
        if pp.is_file():
            rp = pp.resolve()
            counted_paths.add(rp)
            mmap_sz += pp.stat().st_size
    shards = list(m.get("shard_paths") or [])
    if len(shards) >= 2:
        for sp_str in shards[1:]:
            sp = Path(str(sp_str))
            if not sp.is_file():
                continue
            rp = sp.resolve()
            if rp in counted_paths:
                continue
            if _is_ple_or_ngram_gguf(sp.name) or _is_ple_or_ngram_gguf(rp.name) or inspect_gguf_file(sp).get("aux_role") == "ple":
                counted_paths.add(rp)
                mmap_sz += sp.stat().st_size
    if 0 < mmap_sz < total_sz:
        return total_sz - mmap_sz, mmap_sz
    return total_sz, 0


def _fmt_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    gb = num_bytes / (1024 ** 3)
    if gb >= 0.1:
        return f"{gb:.2f} GB"
    mb = num_bytes / (1024 ** 2)
    if mb >= 10:
        return f"{int(round(mb))} MB"
    if mb >= 1:
        return f"{mb:.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024.0:.1f} KB"
    return f"{num_bytes} B"


def _fmt_downloads(count: int) -> str:
    n = int(count or 0)
    if n <= 0:
        return ""
    if n < 1000:
        return f"{n} 下载"
    if n < 10_000:
        return f"{n / 1000.0:.1f}k 下载"
    if n >= 1_000_000:
        return f"{int(round(n / 10_000.0))}万下载"
    return f"{n / 10_000.0:.1f}万下载"


def _fmt_relative_time(ts: int) -> str:
    epoch = int(ts or 0)
    if epoch <= 946684800:
        return ""
    age = max(0.0, time.time() - float(epoch))
    if age < 86400:
        return "今日更新"
    if age < 86400 * 2:
        return "昨日更新"
    if age < 86400 * 30:
        return f"{max(1, int(age // 86400))}天前"
    if age < 86400 * 365:
        return f"{max(1, int(age // (86400 * 30)))}个月前"
    return time.strftime("%Y-%m", time.localtime(epoch))
