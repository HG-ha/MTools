# -*- coding: utf-8 -*-
"""零依赖工程目录统计与 SVG 优化工具服务模块。"""

from __future__ import annotations

import base64
import fnmatch
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote


class ProjectStatsService:
    """目录树生成与代码行数统计服务。"""

    DEFAULT_IGNORE_DIRS: set[str] = {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        "dist", "build", ".idea", ".vscode", ".next", ".nuxt", "target", ".DS_Store",
    }

    _EXT_LANG_MAP: dict[str, tuple[str, str]] = {
        ".py": ("Python", "hash"),
        ".js": ("JavaScript", "c"),
        ".jsx": ("JavaScript (JSX)", "c"),
        ".ts": ("TypeScript", "c"),
        ".tsx": ("TypeScript (TSX)", "c"),
        ".go": ("Go", "c"),
        ".rs": ("Rust", "c"),
        ".java": ("Java", "c"),
        ".kt": ("Kotlin", "c"),
        ".c": ("C", "c"),
        ".h": ("C/C++ Header", "c"),
        ".cpp": ("C++", "c"),
        ".hpp": ("C++ Header", "c"),
        ".cs": ("C#", "c"),
        ".swift": ("Swift", "c"),
        ".dart": ("Dart", "c"),
        ".rb": ("Ruby", "hash"),
        ".php": ("PHP", "c"),
        ".sh": ("Shell", "hash"),
        ".zsh": ("Shell", "hash"),
        ".ps1": ("PowerShell", "hash"),
        ".sql": ("SQL", "sql"),
        ".html": ("HTML", "xml"),
        ".htm": ("HTML", "xml"),
        ".xml": ("XML", "xml"),
        ".svg": ("SVG", "xml"),
        ".css": ("CSS", "css"),
        ".scss": ("SCSS", "css"),
        ".json": ("JSON", "none"),
        ".yaml": ("YAML", "hash"),
        ".yml": ("YAML", "hash"),
        ".toml": ("TOML", "hash"),
        ".md": ("Markdown", "none"),
        ".txt": ("Text", "none"),
    }

    @classmethod
    def _is_ignored(cls, name: str, ignore_set: set[str]) -> bool:
        if name in ignore_set:
            return True
        return any(fnmatch.fnmatch(name, pat) for pat in ignore_set if any(c in pat for c in "*?[]"))

    @classmethod
    def generate_tree(
        cls,
        root: Path,
        max_depth: int = 4,
        include_files: bool = True,
        ignore_patterns: Optional[list[str]] = None,
        max_entries: int = 1000,
    ) -> dict[str, Any]:
        """生成 ASCII 与 Markdown 代码块目录树。"""
        root_path = Path(root).expanduser().resolve()
        if not root_path.exists() or not root_path.is_dir():
            raise ValueError(f"目录不存在: {root_path}")

        ignores = set(cls.DEFAULT_IGNORE_DIRS)
        if ignore_patterns:
            ignores.update(p.strip() for p in ignore_patterns if p.strip())

        lines: list[str] = [f"{root_path.name}/"]
        dir_count = 0
        file_count = 0
        truncated = False

        def _walk(cur: Path, prefix: str, depth: int) -> None:
            nonlocal dir_count, file_count, truncated
            if depth > max_depth or truncated:
                return
            try:
                entries = sorted(
                    [
                        p for p in cur.iterdir()
                        if not cls._is_ignored(p.name, ignores) and (include_files or p.is_dir())
                    ],
                    key=lambda p: (not p.is_dir(), p.name.lower()),
                )
            except PermissionError:
                return

            for idx, entry in enumerate(entries):
                if dir_count + file_count >= max_entries:
                    truncated = True
                    lines.append(f"{prefix}└── ... (已达 {max_entries} 项上限)")
                    return
                is_last = idx == len(entries) - 1
                branch = "└── " if is_last else "├── "
                next_prefix = prefix + ("    " if is_last else "│   ")
                if entry.is_dir():
                    dir_count += 1
                    lines.append(f"{prefix}{branch}{entry.name}/")
                    _walk(entry, next_prefix, depth + 1)
                else:
                    file_count += 1
                    lines.append(f"{prefix}{branch}{entry.name}")

        _walk(root_path, "", 1)
        tree_str = "\n".join(lines)
        return {
            "root": str(root_path),
            "tree": tree_str,
            "markdown": f"```text\n{tree_str}\n```",
            "dir_count": dir_count,
            "file_count": file_count,
            "truncated": truncated,
        }

    @classmethod
    def _count_file_lines(cls, file_path: Path, comment_style: str) -> tuple[int, int, int, int]:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        lines = raw.splitlines()
        total = len(lines)
        blank = 0
        comment = 0
        in_block = False

        for ln in lines:
            s = ln.strip()
            if not s:
                blank += 1
                continue

            if comment_style in ("c", "css"):
                if in_block:
                    comment += 1
                    if "*/" in s:
                        in_block = False
                    continue
                if s.startswith("/*"):
                    comment += 1
                    if "*/" not in s or s.index("/*") + 2 > s.rfind("*/"):
                        in_block = True
                    continue
                if comment_style == "c" and s.startswith("//"):
                    comment += 1
                    continue
            elif comment_style == "hash":
                if s.startswith("#"):
                    comment += 1
                    continue
            elif comment_style == "sql":
                if s.startswith("--"):
                    comment += 1
                    continue
            elif comment_style == "xml":
                if in_block:
                    comment += 1
                    if "-->" in s:
                        in_block = False
                    continue
                if s.startswith("<!--"):
                    comment += 1
                    if "-->" not in s:
                        in_block = True
                    continue

        code = max(0, total - blank - comment)
        return total, code, comment, blank

    @classmethod
    def analyze_code(
        cls,
        root: Path,
        ignore_patterns: Optional[list[str]] = None,
        max_file_size_mb: float = 2.0,
    ) -> dict[str, Any]:
        """统计工程目录下各语言文件数、代码行、注释行、空行与最大文件。"""
        root_path = Path(root).expanduser().resolve()
        if not root_path.exists() or not root_path.is_dir():
            raise ValueError(f"目录不存在: {root_path}")

        ignores = set(cls.DEFAULT_IGNORE_DIRS)
        if ignore_patterns:
            ignores.update(p.strip() for p in ignore_patterns if p.strip())

        max_bytes = int(max_file_size_mb * 1024 * 1024)
        by_lang: dict[str, dict[str, int]] = {}
        file_sizes: list[tuple[int, int, str]] = []

        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = [d for d in dirnames if not cls._is_ignored(d, ignores)]
            for fn in filenames:
                if cls._is_ignored(fn, ignores):
                    continue
                fpath = Path(dirpath) / fn
                ext = fpath.suffix.lower()
                if ext not in cls._EXT_LANG_MAP:
                    continue
                try:
                    size_b = fpath.stat().st_size
                except OSError:
                    continue
                if size_b > max_bytes:
                    continue
                lang, style = cls._EXT_LANG_MAP[ext]
                total, code, comment, blank = cls._count_file_lines(fpath, style)
                bucket = by_lang.setdefault(
                    lang,
                    {"files": 0, "total_lines": 0, "code_lines": 0, "comment_lines": 0, "blank_lines": 0, "bytes": 0},
                )
                bucket["files"] += 1
                bucket["total_lines"] += total
                bucket["code_lines"] += code
                bucket["comment_lines"] += comment
                bucket["blank_lines"] += blank
                bucket["bytes"] += size_b
                rel = str(fpath.relative_to(root_path))
                file_sizes.append((total, size_b, rel))

        languages = [
            {"language": lang, **stats}
            for lang, stats in sorted(by_lang.items(), key=lambda kv: (-kv[1]["code_lines"], kv[0]))
        ]
        totals = {
            "files": sum(r["files"] for r in languages),
            "total_lines": sum(r["total_lines"] for r in languages),
            "code_lines": sum(r["code_lines"] for r in languages),
            "comment_lines": sum(r["comment_lines"] for r in languages),
            "blank_lines": sum(r["blank_lines"] for r in languages),
            "bytes": sum(r["bytes"] for r in languages),
        }
        largest_files = [
            {"path": p, "lines": lines_cnt, "bytes": b}
            for lines_cnt, b, p in sorted(file_sizes, reverse=True)[:10]
        ]
        return {
            "root": str(root_path),
            "languages": languages,
            "totals": totals,
            "largest_files": largest_files,
        }


class SvgToolService:
    """纯 Python SVG 解析、压缩优化与 Web Data URI/JSX 转换服务。"""

    _SVG_NS = "http://www.w3.org/2000/svg"
    _XLINK_NS = "http://www.w3.org/1999/xlink"

    @classmethod
    def _register_namespaces(cls) -> None:
        ET.register_namespace("", cls._SVG_NS)
        ET.register_namespace("xlink", cls._XLINK_NS)

    @staticmethod
    def _local_tag(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    @classmethod
    def inspect_svg(cls, svg_text: str) -> dict[str, Any]:
        """解析 SVG 基础尺寸、viewBox、标签计数与调色板。"""
        raw = (svg_text or "").strip()
        if not raw:
            raise ValueError("SVG 内容不能为空")
        root = ET.fromstring(raw)
        if cls._local_tag(root.tag).lower() != "svg":
            raise ValueError("根节点不是 <svg>")

        element_counts: dict[str, int] = {}
        for elem in root.iter():
            t = cls._local_tag(elem.tag)
            element_counts[t] = element_counts.get(t, 0) + 1

        colors_raw = re.findall(r"#[0-9A-Fa-f]{3,8}|rgb\([^)]+\)|rgba\([^)]+\)", raw)
        colors = list(dict.fromkeys(c.upper() if c.startswith("#") else c for c in colors_raw))

        return {
            "width": root.attrib.get("width", ""),
            "height": root.attrib.get("height", ""),
            "viewBox": root.attrib.get("viewBox", ""),
            "size_bytes": len(raw.encode("utf-8")),
            "total_elements": sum(element_counts.values()),
            "element_counts": element_counts,
            "colors": colors,
        }

    @classmethod
    def _round_numbers_in_str(cls, val: str, precision: int) -> str:
        def _repl(m: re.Match[str]) -> str:
            num = float(m.group(0))
            rounded = round(num, precision)
            if rounded == 0:
                return "0"
            s = f"{rounded:.{precision}f}".rstrip("0").rstrip(".")
            return s or "0"
        return re.sub(r"-?\d+\.\d+", _repl, val)

    @classmethod
    def optimize_svg(
        cls,
        svg_text: str,
        precision: int = 2,
        remove_comments: bool = True,
        remove_metadata: bool = True,
        remove_empty_groups: bool = True,
        minify_whitespace: bool = True,
    ) -> dict[str, Any]:
        """纯 Python SVG 压缩优化：去注释/元数据/空分组、浮点收敛与空白折叠。"""
        raw = (svg_text or "").strip()
        if not raw:
            raise ValueError("SVG 内容不能为空")
        orig_bytes = len(raw.encode("utf-8"))

        work = raw
        if remove_comments:
            work = re.sub(r"<!--[\s\S]*?-->", "", work)
        # 移除 XML 声明与 DOCTYPE 以精简体积
        work = re.sub(r"<\?xml[\s\S]*?\?>", "", work, flags=re.IGNORECASE)
        work = re.sub(r"<!DOCTYPE[\s\S]*?>", "", work, flags=re.IGNORECASE).strip()

        cls._register_namespaces()
        root = ET.fromstring(work)
        if cls._local_tag(root.tag).lower() != "svg":
            raise ValueError("根节点不是 <svg>")

        meta_tags = {"metadata", "title", "desc"}
        numeric_attrs = {
            "d", "points", "viewBox", "x", "y", "x1", "y1", "x2", "y2",
            "cx", "cy", "r", "rx", "ry", "width", "height", "stroke-width", "opacity",
        }
        prec = max(0, min(int(precision), 6))

        def _clean_elem(elem: ET.Element) -> None:
            # 清理编辑器私有属性（inkscape/sodipodi）
            for k in list(elem.attrib.keys()):
                local_k = cls._local_tag(k)
                if "inkscape" in k.lower() or "sodipodi" in k.lower():
                    del elem.attrib[k]
                elif local_k in numeric_attrs:
                    elem.attrib[k] = cls._round_numbers_in_str(elem.attrib[k], prec)

            # 递归处理子节点
            for child in list(elem):
                tag_name = cls._local_tag(child.tag).lower()
                if remove_metadata and (tag_name in meta_tags or "sodipodi" in child.tag.lower() or "inkscape" in child.tag.lower()):
                    elem.remove(child)
                    continue
                _clean_elem(child)
                if remove_empty_groups and tag_name == "g" and len(child) == 0 and not (child.text and child.text.strip()):
                    elem.remove(child)

        _clean_elem(root)
        optimized = ET.tostring(root, encoding="unicode")
        if minify_whitespace:
            optimized = re.sub(r">\s+<", "><", optimized)
            optimized = re.sub(r"\s{2,}", " ", optimized).strip()

        opt_bytes = len(optimized.encode("utf-8"))
        saved = orig_bytes - opt_bytes
        saved_pct = round((saved / orig_bytes) * 100.0, 2) if orig_bytes > 0 else 0.0
        return {
            "optimized": optimized,
            "original_bytes": orig_bytes,
            "optimized_bytes": opt_bytes,
            "saved_bytes": saved,
            "saved_percent": saved_pct,
        }

    @classmethod
    def svg_to_web_snippets(cls, svg_text: str) -> dict[str, str]:
        """生成 UTF-8 Data URI、Base64 Data URI、CSS background 与 React JSX 代码。"""
        compact = cls.optimize_svg(svg_text)["optimized"]
        utf8_uri = "data:image/svg+xml;utf8," + quote(compact, safe="=:/,;~!*()'")
        b64_uri = "data:image/svg+xml;base64," + base64.b64encode(compact.encode("utf-8")).decode("ascii")
        css_bg = f'background-image: url("{utf8_uri}");'

        jsx = compact.replace("class=", "className=")
        jsx_attr_map = {
            "stroke-width=": "strokeWidth=",
            "stroke-linecap=": "strokeLinecap=",
            "stroke-linejoin=": "strokeLinejoin=",
            "stroke-dasharray=": "strokeDasharray=",
            "stroke-dashoffset=": "strokeDashoffset=",
            "fill-rule=": "fillRule=",
            "clip-rule=": "clipRule=",
            "clip-path=": "clipPath=",
            "stop-color=": "stopColor=",
            "stop-opacity=": "stopOpacity=",
            "xmlns:xlink=": "xmlnsXlink=",
        }
        for src_attr, dst_attr in jsx_attr_map.items():
            jsx = jsx.replace(src_attr, dst_attr)

        return {
            "data_uri_utf8": utf8_uri,
            "data_uri_base64": b64_uri,
            "css_background": css_bg,
            "jsx_snippet": jsx,
        }
