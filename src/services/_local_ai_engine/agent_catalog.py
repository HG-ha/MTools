# -*- coding: utf-8 -*-
"""本地 Agent 的工具检索。只索引 MCP 可寻址的条目，复用桌面端的名称和关键词。"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from pathlib import Path
import re
from typing import Any
import unicodedata

from mcp_server.action_guides import TOOL_GUIDES
from mcp_server.schema_types import PARAM_SPECS, atomic_tool_name
from mcp_server.tool_ids import TOOL_ID_MAP


_ATOMIC_IDS = {atomic_tool_name(tid): tid for tid in TOOL_ID_MAP}
_MEDIA = {
    "image": {"图片", "图像", "照片", "截图", "图标", "image", "张图", "的图"},
    "video": {"视频", "影片", "video"},
    "audio": {"音频", "音效", "audio"},
}
_TYPE_WORDS = set().union(*_MEDIA.values())
_FORMATS = {
    "image": {"png", "jpg", "jpeg", "webp", "bmp", "tiff", "heic", "avif"},
    "audio": {"wav", "mp3", "aac", "m4a", "flac", "ogg"},
    "video": {"mp4", "webm", "mkv", "mov", "avi"},
}
_FORMAT_TARGET = re.compile(r"(?:转(?:换)?(?:为|成)?|导出(?:为)?|另存为|convert to)\s*\.?([a-z0-9]+)", re.I)


def canonical_id(raw: str) -> str:
    key = raw.strip().casefold()
    return _ATOMIC_IDS.get(key, key)


def _normalize(s: str) -> str:
    return unicodedata.normalize("NFKC", s).casefold().strip()


@lru_cache(maxsize=1)
def _index() -> dict[str, tuple[str, set[str], set[str]]]:
    from utils.tool_registry import register_all_tools

    # MCP 独立进程中可能没有创建主窗口。单独收集元数据，不修改桌面全局注册表。
    metadata = {}

    def collect(*, tool_id, name, keywords, **_):
        metadata[tool_id] = (name, keywords)

    register_all_tools(collect)
    result = {}
    for tid in TOOL_ID_MAP:
        guide = TOOL_GUIDES.get(tid, {})
        title, keywords = metadata.get(tid, ("", ()))
        summary = guide.get("summary") or ""
        names = {_normalize(s) for s in (title, summary, tid, atomic_tool_name(tid)) if s}
        terms = {_normalize(s) for s in (*keywords, *tid.split(".")[1:]) if len(s) >= 2}
        terms.update(re.findall(r"[a-z]{2,}|[\u4e00-\u9fff]{2,}", summary.casefold()))
        result[tid] = (summary, names, terms)
    return result


def rank_tools(query: str, files: list[str] | None = None, *, limit: int = 5) -> list[str]:
    """短语和别名优先；只用附件格式消歧，不能因上传图片就推断用户想执行操作。"""
    q = _normalize(query)[:512]
    exact = canonical_id(q)
    if exact in TOOL_ID_MAP:
        return [exact]
    if not q:
        return []
    if re.search(r"压到|压成|压至|降低.{0,4}体积|减小.{0,4}大小", q):
        q += " 压缩"
    if re.search(r"背景.{0,4}(?:去掉|去除|移除|透明)|去掉.{0,4}背景", q):
        q += " 抠图"
    if re.search(r"缩小到|改成?宽|宽度?\s*\d+\s*(像素|px)|调整大小", q):
        q += " 调整图片尺寸"
    target = _FORMAT_TARGET.search(q)
    source = {Path(f).suffix.lower().lstrip(".") for f in files or []}
    domains = {k for k, words in _MEDIA.items() if any(w in q for w in words) or source & _FORMATS[k]}
    target_type = next((k for k, exts in _FORMATS.items() if target and target[1] in exts), "")
    if target_type == "audio" and "video" in domains:
        q += " 提取音频"
    elif target_type:
        q += " " + {"image": "图片格式转换", "video": "视频格式转换", "audio": "音频格式转换"}[target_type]
    words = set(re.findall(r"[a-z][a-z0-9_]+", q))
    ranked = []
    for tid, (summary, names, terms) in _index().items():
        domain = tid.split(".")[0]
        # 不把“2 倍”中的 2、示例路径或参数默认值当作关键词。
        hits = [w for w in terms if (w in words if w.isascii() else w in q)]
        score = sum(1 if w in _TYPE_WORDS else min(len(w) + 1, 7) for w in hits)
        if any(name in q for name in names):
            score += 14
        if tid.endswith("_tool") and q == tid.split(".")[-1].removesuffix("_tool"):
            score += 18
        if q == domain or q == TOOL_ID_MAP[tid][0]:
            score += 10
        if q in names:
            score += 30
        if len(q) >= 2 and q in summary.casefold():
            score += 5
        if score and domain in domains:
            score += 5
        if score:
            ranked.append((score, tid))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [tid for score, tid in ranked[:limit] if score >= ranked[0][0] * 0.35]


def tool_brief(tid: str) -> dict[str, Any]:
    guide = TOOL_GUIDES.get(tid, {})
    return {
        "tool_id": tid, "summary": guide.get("summary", ""),
        "required_params": guide.get("required_params", []),
        "optional_params": guide.get("optional_params", []),
    }


def search_tools(query: str, files: list[str] | None = None) -> dict[str, Any]:
    tid = canonical_id(query)
    if tid in ("mtools_local_ai", "local_ai"):
        from mcp_server.action_guides import get_help

        guide = dict(get_help("mtools_local_ai"))
        return {
            "ok": True,
            "exact_match": "mtools_local_ai",
            "mcp_tool": "mtools_local_ai",
            "default_action": "",
            "atomic_tool": "mtools_local_ai",
            "guide": guide,
        }
    if tid in TOOL_ID_MAP:
        handler, action = TOOL_ID_MAP[tid]
        guide = dict(TOOL_GUIDES.get(tid, {}))
        fields = guide.get("required_params", []) + guide.get("optional_params", [])
        guide["param_docs"] = {**{k: PARAM_SPECS[k][3] for k in fields if k in PARAM_SPECS},
                               **guide.get("param_docs", {})}
        return {"ok": True, "exact_match": tid, "mcp_tool": handler, "default_action": action,
                "atomic_tool": atomic_tool_name(tid), "guide": guide}
    result = {"ok": True, "query": query, "total_builtin_tools": len(TOOL_ID_MAP)}
    if not query.strip():
        result["categories"] = dict(Counter(k.split(".")[0] for k in TOOL_ID_MAP))
        result["matches"] = []
        result["hint"] = "按用途、工具名或分类检索，用精确 tool_id 查询参数与示例。"
        return result
    top = rank_tools(query, files)
    result["matches"] = [tool_brief(k) for k in top]
    result["hint"] = "用精确 tool_id 搜索详细参数，使用 mtools_invoke 执行。" if top else "请换用简短的操作名或文件类型检索。"
    return result
