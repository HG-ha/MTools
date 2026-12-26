# -*- coding: utf-8 -*-
"""二进制 Hex 剖析、Git 仓库分析、Mermaid 图表与表格工坊服务（零新增依赖）。"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import struct
import subprocess
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


class _SimpleHtmlToMarkdown(HTMLParser):
    """轻量零依赖 HTML → Markdown 转换器。"""

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self._link_href: str | None = None
        self._in_pre = False
        self._list_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = dict(attrs)
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n" + "#" * int(t[1]) + " ")
        elif t == "p":
            self.out.append("\n\n")
        elif t == "br":
            self.out.append("  \n")
        elif t in ("strong", "b"):
            self.out.append("**")
        elif t in ("em", "i"):
            self.out.append("*")
        elif t == "code" and not self._in_pre:
            self.out.append("`")
        elif t == "pre":
            self._in_pre = True
            self.out.append("\n```\n")
        elif t in ("ul", "ol"):
            self._list_depth += 1
        elif t == "li":
            indent = "  " * max(0, self._list_depth - 1)
            self.out.append(f"\n{indent}- ")
        elif t == "blockquote":
            self.out.append("\n> ")
        elif t == "a":
            self._link_href = attr_map.get("href") or ""
            self.out.append("[")
        elif t == "img":
            alt = attr_map.get("alt") or ""
            src = attr_map.get("src") or ""
            self.out.append(f"![{alt}]({src})")
        elif t == "hr":
            self.out.append("\n\n---\n\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n")
        elif t in ("strong", "b"):
            self.out.append("**")
        elif t in ("em", "i"):
            self.out.append("*")
        elif t == "code" and not self._in_pre:
            self.out.append("`")
        elif t == "pre":
            self._in_pre = False
            self.out.append("\n```\n")
        elif t in ("ul", "ol"):
            self._list_depth = max(0, self._list_depth - 1)
            self.out.append("\n")
        elif t == "a":
            self.out.append(f"]({self._link_href or ''})")
            self._link_href = None

    def handle_data(self, data: str) -> None:
        if self._in_pre:
            self.out.append(data)
        else:
            collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if collapsed:
                self.out.append(collapsed)

    def get_markdown(self) -> str:
        raw = "".join(self.out)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


class DevBinaryGitService:
    """Hex 二进制剖析、Git 仓库/Changelog 分析、Mermaid 与表格工坊服务。"""

    MAGIC_SIGNATURES: list[tuple[int, bytes, str, set[str]]] = [
        (0, b"\x89PNG\r\n\x1a\n", "PNG 图片", {".png"}),
        (0, b"\xff\xd8\xff", "JPEG 图片", {".jpg", ".jpeg"}),
        (0, b"GIF87a", "GIF87a 动图", {".gif"}),
        (0, b"GIF89a", "GIF89a 动图", {".gif"}),
        (0, b"RIFF", "RIFF 容器 (WebP/WAV/AVI)", {".webp", ".wav", ".avi"}),
        (0, b"%PDF-", "PDF 文档", {".pdf"}),
        (0, b"PK\x03\x04", "ZIP / Office OpenXML (ZIP/DOCX/XLSX/JAR)", {".zip", ".docx", ".xlsx", ".pptx", ".jar", ".apk", ".epub"}),
        (0, b"\x1f\x8b\x08", "GZIP 压缩包", {".gz", ".tgz"}),
        (0, b"BZh", "BZIP2 压缩包", {".bz2"}),
        (0, b"\xfd7zXZ\x00", "XZ 压缩包", {".xz"}),
        (0, b"7z\xbc\xaf\x27\x1c", "7-Zip 压缩包", {".7z"}),
        (0, b"Rar!\x1a\x07", "RAR 压缩包", {".rar"}),
        (0, b"SQLite format 3\x00", "SQLite 3 数据库", {".db", ".sqlite", ".sqlite3"}),
        (0, b"\x7fELF", "Linux ELF 可执行/动态库", {"", ".so", ".elf", ".bin", ".o"}),
        (0, b"\xcf\xfa\xed\xfe", "macOS Mach-O 64-bit 二进制", {"", ".dylib", ".so", ".o"}),
        (0, b"\xca\xfe\xba\xbe", "Mach-O Fat Binary / Java Class", {"", ".class", ".dylib"}),
        (0, b"MZ", "Windows PE/EXE/DLL 可执行文件", {".exe", ".dll", ".sys"}),
        (0, b"\x00asm", "WebAssembly (WASM) 模块", {".wasm"}),
        (0, b"ID3", "MP3 音频 (ID3v2)", {".mp3"}),
        (0, b"fLaC", "FLAC 无损音频", {".flac"}),
        (0, b"OggS", "OGG 音视频容器", {".ogg", ".oga", ".ogv", ".opus"}),
        (4, b"ftyp", "ISO BMFF (MP4/MOV/M4A/HEIC)", {".mp4", ".mov", ".m4a", ".m4v", ".heic", ".avif"}),
        (0, b"\x1a\x45\xdf\xa3", "Matroska / WebM (MKV/WEBM)", {".mkv", ".webm"}),
        (0, b"BM", "BMP 位图", {".bmp"}),
        (0, b"\x00\x00\x01\x00", "Windows ICO 图标", {".ico"}),
        (0, b"icns", "macOS ICNS 图标", {".icns"}),
    ]

    # ------------------------------------------------------------------ #
    # 1. Hex 十六进制浏览器 & 魔数识别
    # ------------------------------------------------------------------ #

    @classmethod
    def detect_magic_bytes(cls, data: bytes, filename: str = "") -> dict[str, Any]:
        """根据文件头 Magic Bytes 检测真实文件格式，并检查扩展名是否伪装。"""
        detected = "未知二进制 / 纯文本"
        expected_exts: set[str] = set()
        for off, sig, label, exts in cls.MAGIC_SIGNATURES:
            if len(data) >= off + len(sig) and data[off : off + len(sig)] == sig:
                detected = label
                expected_exts = exts
                if label.startswith("RIFF") and len(data) >= 12:
                    sub = data[8:12]
                    if sub == b"WEBP":
                        detected, expected_exts = "WebP 图片", {".webp"}
                    elif sub == b"WAVE":
                        detected, expected_exts = "WAV 音频", {".wav"}
                    elif sub == b"AVI ":
                        detected, expected_exts = "AVI 视频", {".avi"}
                break
        else:
            # 判断是否为可打印 UTF-8 文本
            sample = data[:1024]
            try:
                sample.decode("utf-8")
                if all(b >= 32 or b in (9, 10, 13) for b in sample):
                    detected = "UTF-8 纯文本文件"
            except Exception:
                pass

        ext = Path(filename).suffix.lower() if filename else ""
        mismatch = bool(ext and expected_exts and ext not in expected_exts)
        return {
            "detected_type": detected,
            "file_extension": ext,
            "extension_mismatch": mismatch,
            "head_hex": data[:16].hex(" ").upper(),
            "size_bytes": len(data),
        }

    @staticmethod
    def hex_dump(data: bytes, offset: int = 0, length: int = 2048, width: int = 16) -> str:
        """生成经典 Offset | Hex | ASCII 三栏十六进制视图。"""
        start = max(0, min(int(offset), len(data)))
        end = min(len(data), start + max(16, min(int(length), 32768)))
        chunk = data[start:end]
        lines = []
        for rel in range(0, len(chunk), width):
            row = chunk[rel : rel + width]
            hex_left = " ".join(f"{b:02X}" for b in row[:8])
            hex_right = " ".join(f"{b:02X}" for b in row[8:])
            hex_col = f"{hex_left:<23}  {hex_right:<23}"
            ascii_col = "".join(chr(b) if 32 <= b <= 126 else "." for b in row)
            lines.append(f"{start + rel:08X}  {hex_col}  |{ascii_col}|")
        return "\n".join(lines)

    @staticmethod
    def search_hex_pattern(data: bytes, query: str, mode: str = "hex", max_hits: int = 100) -> list[int]:
        """在二进制字节流中搜索十六进制序列（如 `89 50 4E 47`）或 ASCII 字符串。"""
        q = (query or "").strip()
        if not q:
            return []
        if mode == "hex":
            cleaned = re.sub(r"[^0-9a-fA-F]", "", q)
            if len(cleaned) % 2 != 0 or not cleaned:
                raise ValueError("十六进制搜索串必须是偶数位 0-9/A-F")
            needle = bytes.fromhex(cleaned)
        else:
            needle = q.encode("utf-8")

        hits = []
        pos = 0
        while len(hits) < max_hits:
            idx = data.find(needle, pos)
            if idx == -1:
                break
            hits.append(idx)
            pos = idx + 1
        return hits

    @staticmethod
    def decode_at_offset(data: bytes, offset: int = 0) -> dict[str, Any]:
        """从指定偏移量解码常见整数/浮点大小端数值与 UTF-8 预览。"""
        off = max(0, int(offset))
        seg = data[off : off + 16]
        if not seg:
            raise ValueError("偏移量超出文件末尾")
        res: dict[str, Any] = {
            "offset_dec": off,
            "offset_hex": f"0x{off:08X}",
            "raw_bytes": seg[:8].hex(" ").upper(),
            "int8": struct.unpack("<b", seg[:1])[0],
            "uint8": struct.unpack("<B", seg[:1])[0],
        }
        if len(seg) >= 2:
            res["int16_le"] = struct.unpack("<h", seg[:2])[0]
            res["uint16_le"] = struct.unpack("<H", seg[:2])[0]
            res["int16_be"] = struct.unpack(">h", seg[:2])[0]
            res["uint16_be"] = struct.unpack(">H", seg[:2])[0]
        if len(seg) >= 4:
            res["int32_le"] = struct.unpack("<i", seg[:4])[0]
            res["uint32_le"] = struct.unpack("<I", seg[:4])[0]
            res["int32_be"] = struct.unpack(">i", seg[:4])[0]
            res["uint32_be"] = struct.unpack(">I", seg[:4])[0]
            res["float32_le"] = round(struct.unpack("<f", seg[:4])[0], 6)
            res["float32_be"] = round(struct.unpack(">f", seg[:4])[0], 6)
        if len(seg) >= 8:
            res["int64_le"] = struct.unpack("<q", seg[:8])[0]
            res["uint64_le"] = struct.unpack("<Q", seg[:8])[0]
            res["float64_le"] = struct.unpack("<d", seg[:8])[0]
        res["utf8_preview"] = seg.decode("utf-8", errors="replace")
        return res

    # ------------------------------------------------------------------ #
    # 2. Git 仓库分析、Changelog 生成与 Patch 解析
    # ------------------------------------------------------------------ #

    @staticmethod
    def analyze_git_repo(repo_dir: Path, max_commits: int = 300) -> dict[str, Any]:
        """分析本地 Git 仓库提交历史并按 Conventional Commits 生成 CHANGELOG.md。"""
        root = Path(repo_dir)
        if not root.exists():
            raise FileNotFoundError(f"目录不存在: {root}")

        sep = "\x1f"
        cmd = [
            "git",
            "-C",
            str(root),
            "log",
            f"-n{max(1, min(int(max_commits), 2000))}",
            f"--pretty=format:%h{sep}%an{sep}%ad{sep}%s",
            "--date=short",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        if proc.returncode != 0:
            raise RuntimeError(f"不是有效的 Git 仓库或 git 执行失败: {proc.stderr.strip()}")

        branch_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else "HEAD"

        authors: Counter[str] = Counter()
        dates: Counter[str] = Counter()
        groups: dict[str, list[dict[str, str]]] = {
            "feat": [],
            "fix": [],
            "perf": [],
            "refactor": [],
            "docs": [],
            "other": [],
        }
        commits = []
        cc_pat = re.compile(r"^(feat|fix|perf|refactor|docs|style|test|chore|build|ci)(\([^)]+\))?!?:\s*(.+)$", re.I)

        for line in proc.stdout.splitlines():
            parts = line.split(sep)
            if len(parts) < 4:
                continue
            sha, author, date_str, subject = parts[0], parts[1], parts[2], parts[3]
            authors[author] += 1
            dates[date_str] += 1
            commits.append({"hash": sha, "author": author, "date": date_str, "subject": subject})
            m = cc_pat.match(subject)
            if m:
                ctype = m.group(1).lower()
                bucket = ctype if ctype in groups else "other"
                scope = m.group(2) or ""
                msg = m.group(3)
                groups[bucket].append({"hash": sha, "scope": scope, "message": msg, "author": author, "date": date_str})
            else:
                groups["other"].append({"hash": sha, "scope": "", "message": subject, "author": author, "date": date_str})

        labels = {
            "feat": "Features",
            "fix": "Bug Fixes",
            "perf": "Performance",
            "refactor": "Refactors",
            "docs": "Documentation",
            "other": "Other Changes",
        }
        md_lines = [f"# Changelog ({root.name} @ `{branch}`)", ""]
        for key in ("feat", "fix", "perf", "refactor", "docs", "other"):
            items = groups[key]
            if not items:
                continue
            md_lines.append(f"## {labels[key]} ({len(items)})")
            for it in items[:80]:
                sc = f"**{it['scope'][1:-1]}**: " if it["scope"] else ""
                md_lines.append(f"- {sc}{it['message']} (`{it['hash']}`, {it['date']})")
            md_lines.append("")

        return {
            "repo": str(root.resolve()),
            "branch": branch,
            "commit_count": len(commits),
            "top_authors": [{"author": a, "commits": c} for a, c in authors.most_common(15)],
            "recent_dates": [{"date": d, "commits": c} for d, c in sorted(dates.items(), reverse=True)[:14]],
            "changelog_markdown": "\n".join(md_lines).strip(),
        }

    @staticmethod
    def parse_patch_summary(diff_text: str) -> dict[str, Any]:
        """解析 Unified Diff / Git Patch 文件统计每个文件的增删行数与代码块数。"""
        files: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for line in (diff_text or "").splitlines():
            if line.startswith("diff --git "):
                parts = line.split()
                fname = parts[-1].removeprefix("b/") if len(parts) >= 4 else line
                current = {"file": fname, "added": 0, "deleted": 0, "hunks": 0}
                files.append(current)
            elif line.startswith("+++ "):
                fname = line[4:].strip().removeprefix("b/")
                if current is None:
                    current = {"file": fname, "added": 0, "deleted": 0, "hunks": 0}
                    files.append(current)
                else:
                    current["file"] = fname
            elif line.startswith("@@ ") and current is not None:
                current["hunks"] += 1
            elif current is not None:
                if line.startswith("+") and not line.startswith("+++"):
                    current["added"] += 1
                elif line.startswith("-") and not line.startswith("---"):
                    current["deleted"] += 1

        return {
            "file_count": len(files),
            "total_added": sum(f["added"] for f in files),
            "total_deleted": sum(f["deleted"] for f in files),
            "files": files,
        }

    # ------------------------------------------------------------------ #
    # 3. SQL DDL / JSON → Mermaid 图表 & 表格工坊 & HTML → Markdown
    # ------------------------------------------------------------------ #

    @staticmethod
    def _strip_sql_comments(sql_text: str) -> str:
        """移除 SQL 中的 -- / # 行注释和 /* ... */ 块注释，同时保留字符串字面量内的所有字符。"""
        out: list[str] = []
        i, n = 0, len(sql_text)
        quote_ch = ""
        while i < n:
            ch = sql_text[i]
            nxt = sql_text[i + 1] if i + 1 < n else ""
            if quote_ch:
                out.append(ch)
                if ch == "\\" and quote_ch in ("'", '"') and i + 1 < n:
                    out.append(nxt)
                    i += 2
                    continue
                if ch == quote_ch:
                    if quote_ch in ("'", '"', "`") and nxt == quote_ch:
                        out.append(nxt)
                        i += 2
                        continue
                    quote_ch = ""
                i += 1
                continue
            if ch in ("'", '"', "`"):
                quote_ch = ch
                out.append(ch)
                i += 1
                continue
            if ch == "-" and nxt == "-":
                # -- 行注释
                nl = sql_text.find("\n", i)
                if nl == -1:
                    break
                out.append("\n")
                i = nl + 1
                continue
            if ch == "#":
                nl = sql_text.find("\n", i)
                if nl == -1:
                    break
                out.append("\n")
                i = nl + 1
                continue
            if ch == "/" and nxt == "*":
                end = sql_text.find("*/", i + 2)
                if end == -1:
                    break
                out.append(" ")
                i = end + 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    @staticmethod
    def _find_matching_paren(text: str, open_idx: int) -> int:
        """在忽略字符串/标识符引号的情况下，从 open_idx 处的 '(' 找到匹配的 ')'。"""
        depth = 0
        i, n = open_idx, len(text)
        quote_ch = ""
        while i < n:
            ch = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            if quote_ch:
                if ch == "\\" and quote_ch in ("'", '"') and i + 1 < n:
                    i += 2
                    continue
                if ch == quote_ch:
                    if nxt == quote_ch:
                        i += 2
                        continue
                    quote_ch = ""
                i += 1
                continue
            if ch in ("'", '"', "`"):
                quote_ch = ch
                i += 1
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return -1

    @staticmethod
    def _split_top_level_commas(body: str) -> list[str]:
        """按顶层逗号拆分表体定义，正确跳过嵌套括号与字符串字面量内的逗号。"""
        items: list[str] = []
        buf: list[str] = []
        depth = 0
        quote_ch = ""
        i, n = 0, len(body)
        while i < n:
            ch = body[i]
            nxt = body[i + 1] if i + 1 < n else ""
            if quote_ch:
                buf.append(ch)
                if ch == "\\" and quote_ch in ("'", '"') and i + 1 < n:
                    buf.append(nxt)
                    i += 2
                    continue
                if ch == quote_ch:
                    if nxt == quote_ch:
                        buf.append(nxt)
                        i += 2
                        continue
                    quote_ch = ""
                i += 1
                continue
            if ch in ("'", '"', "`"):
                quote_ch = ch
                buf.append(ch)
                i += 1
                continue
            if ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                part = "".join(buf).strip()
                if part:
                    items.append(part)
                buf.clear()
            else:
                buf.append(ch)
            i += 1
        tail = "".join(buf).strip()
        if tail:
            items.append(tail)
        return items

    @staticmethod
    def _clean_sql_ident(raw: str) -> str:
        """去掉标识符的引号与 schema 前缀（如 `shop`.`order_items` -> order_items）。"""
        s = (raw or "").strip()
        if "." in s:
            s = s.rsplit(".", 1)[-1].strip()
        return s.strip('`"[] ')

    @staticmethod
    def _strip_single_quoted_strings(clause: str) -> str:
        """把单引号字符串替换为空占位，防止 COMMENT/DEFAULT 内容干扰约束关键字匹配。"""
        return re.sub(r"'(?:\\.|''|[^'\\])*'", "''", clause)

    @staticmethod
    def _extract_sql_comment(clause: str) -> str:
        """提取 MySQL/MariaDB 列定义中的 COMMENT '...' 文本。"""
        m = re.search(r"\bCOMMENT\s+'((?:\\.|''|[^'\\])*)'", clause, re.I)
        if not m:
            return ""
        text = m.group(1).replace("''", "'").replace("\\'", "'").replace('"', "'")
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _normalize_mermaid_type(col_rest: str) -> str:
        """从列定义类型段提取兼容所有 Mermaid 版本的简洁类型名。"""
        s = col_rest.strip()
        multi_map = [
            (r"^CHARACTER\s+VARYING\b", "varchar"),
            (r"^DOUBLE\s+PRECISION\b", "double"),
            (r"^TIMESTAMP\s+WITH\s+TIME\s+ZONE\b", "timestamptz"),
            (r"^TIMESTAMP\s+WITHOUT\s+TIME\s+ZONE\b", "timestamp"),
            (r"^TIME\s+WITH\s+TIME\s+ZONE\b", "timetz"),
            (r"^TIME\s+WITHOUT\s+TIME\s+ZONE\b", "time"),
            (r"^BIT\s+VARYING\b", "varbit"),
        ]
        for pat, norm in multi_map:
            if re.match(pat, s, re.I):
                return norm
        m = re.match(r"^[`\"\[]?([a-zA-Z_][a-zA-Z0-9_]*)[`\"\]]?", s)
        return m.group(1).lower() if m else "string"

    @classmethod
    def ddl_to_mermaid_er(cls, sql_text: str) -> str:
        """解析 MySQL / PostgreSQL / SQLite / SQL Server CREATE TABLE / ALTER TABLE 语句并生成 Mermaid erDiagram 源码。"""
        cleaned = cls._strip_sql_comments(sql_text or "")
        create_pat = re.compile(
            r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:GLOBAL|LOCAL)\s+)?(?:TEMP|TEMPORARY|UNLOGGED)?\s*"
            r"TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
            r"((?:[`\"\[]?[\w$]+[`\"\]]?\s*\.\s*)?[`\"\[]?[\w$]+[`\"\]]?)\s*\(",
            re.I,
        )

        # tables[tname] = {"cols": [{"name":..., "type":..., "keys": set(), "comment":...}], "col_map": {lower: col}}
        tables: dict[str, dict[str, Any]] = {}
        relations: list[str] = []
        seen_rels: set[str] = set()

        def _add_relation(parent: str, child: str, label: str) -> None:
            rel = f'    {parent} ||--o{{ {child} : "{label}"'
            if rel not in seen_rels:
                seen_rels.add(rel)
                relations.append(rel)

        def _parse_col_list(raw_list: str) -> list[str]:
            cols: list[str] = []
            for item in cls._split_top_level_commas(raw_list):
                # 去掉 MySQL 前缀长度 col(20) 与 ASC/DESC
                tok = re.sub(r"\([^)]*\)", "", item).strip()
                tok = re.split(r"\s+", tok)[0] if tok else ""
                ident = cls._clean_sql_ident(tok)
                if ident:
                    cols.append(ident)
            return cols

        ident_pat = r"(?:[`\"\[]?[\w$]+[`\"\]]?\s*\.\s*)?[`\"\[]?[\w$]+[`\"\]]?"
        fk_pat = re.compile(
            rf"\bFOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+({ident_pat})",
            re.I | re.S,
        )
        pk_pat = re.compile(r"^(?:CONSTRAINT\s+" + ident_pat + r"\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)", re.I | re.S)
        uk_pat = re.compile(
            r"^(?:CONSTRAINT\s+" + ident_pat + r"\s+)?UNIQUE\s*(?:KEY|INDEX)?\s*(?:" + ident_pat + r"\s*)?\(([^)]+)\)",
            re.I | re.S,
        )
        skip_table_clause_pat = re.compile(
            r"^(?:PRIMARY|UNIQUE|FOREIGN|CONSTRAINT|KEY|INDEX|FULLTEXT|SPATIAL|CHECK|EXCLUDE|LIKE|PERIOD)\b",
            re.I,
        )

        pos = 0
        while True:
            m = create_pat.search(cleaned, pos)
            if not m:
                break
            open_paren = m.end() - 1
            close_paren = cls._find_matching_paren(cleaned, open_paren)
            if close_paren == -1:
                pos = m.end()
                continue
            pos = close_paren + 1

            tname = cls._clean_sql_ident(m.group(1))
            body = cleaned[open_paren + 1 : close_paren]
            cols: list[dict[str, Any]] = []
            col_map: dict[str, dict[str, Any]] = {}
            pk_cols: list[str] = []
            uk_cols: list[str] = []
            fk_cols: list[str] = []

            for raw_item in cls._split_top_level_commas(body):
                item = raw_item.strip()
                if not item:
                    continue
                item_no_str = cls._strip_single_quoted_strings(item)

                # 表级 FOREIGN KEY（支持多行及 CONSTRAINT 命名）
                fk_m = fk_pat.search(item_no_str)
                if fk_m and skip_table_clause_pat.match(item_no_str):
                    fcols = _parse_col_list(fk_m.group(1))
                    parent = cls._clean_sql_ident(fk_m.group(2))
                    for fc in fcols:
                        fk_cols.append(fc)
                    if parent and fcols:
                        _add_relation(parent, tname, ", ".join(fcols))
                    continue

                # 表级 PRIMARY KEY (...)
                pk_m = pk_pat.match(item_no_str)
                if pk_m:
                    pk_cols.extend(_parse_col_list(pk_m.group(1)))
                    continue

                # 表级 UNIQUE KEY/INDEX (...)
                uk_m = uk_pat.match(item_no_str)
                if uk_m:
                    uk_cols.extend(_parse_col_list(uk_m.group(1)))
                    continue

                # 其他索引/约束行（KEY / INDEX / CHECK / FULLTEXT / CONSTRAINT 等）
                if skip_table_clause_pat.match(item_no_str):
                    continue

                # 普通列定义
                cm = re.match(r"^([`\"\[]?[\w$]+[`\"\]]?)\s+(.+)$", item, re.S)
                if not cm:
                    continue
                cname = cls._clean_sql_ident(cm.group(1))
                rest = cm.group(2).strip()
                rest_no_str = cls._strip_single_quoted_strings(rest)
                ctype = cls._normalize_mermaid_type(rest_no_str)
                keys: set[str] = set()
                if re.search(r"\bPRIMARY\s+KEY\b", rest_no_str, re.I):
                    keys.add("PK")
                if re.search(r"\bUNIQUE\b", rest_no_str, re.I):
                    keys.add("UK")
                ref_m = re.search(rf"\bREFERENCES\s+({ident_pat})", rest_no_str, re.I)
                if ref_m:
                    parent = cls._clean_sql_ident(ref_m.group(1))
                    if parent:
                        keys.add("FK")
                        _add_relation(parent, tname, cname)

                col_rec = {
                    "name": cname,
                    "type": ctype,
                    "keys": keys,
                    "comment": cls._extract_sql_comment(rest),
                }
                cols.append(col_rec)
                col_map[cname.lower()] = col_rec

            # 将表级 PK / FK / UK 回填到对应列
            for c in pk_cols:
                if c.lower() in col_map:
                    col_map[c.lower()]["keys"].add("PK")
            for c in fk_cols:
                if c.lower() in col_map:
                    col_map[c.lower()]["keys"].add("FK")
            for c in uk_cols:
                if c.lower() in col_map:
                    col_map[c.lower()]["keys"].add("UK")

            tables[tname] = {"cols": cols, "col_map": col_map}

        # 解析独立的 ALTER TABLE ... ADD [CONSTRAINT ...] FOREIGN KEY (...) REFERENCES ...
        alter_fk_pat = re.compile(
            rf"\bALTER\s+TABLE\s+(?:ONLY\s+)?({ident_pat})\s+ADD\s+"
            rf"(?:CONSTRAINT\s+{ident_pat}\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+({ident_pat})",
            re.I | re.S,
        )
        for am in alter_fk_pat.finditer(cleaned):
            child = cls._clean_sql_ident(am.group(1))
            fcols = _parse_col_list(am.group(2))
            parent = cls._clean_sql_ident(am.group(3))
            if child in tables:
                for fc in fcols:
                    if fc.lower() in tables[child]["col_map"]:
                        tables[child]["col_map"][fc.lower()]["keys"].add("FK")
            if parent and child and fcols:
                _add_relation(parent, child, ", ".join(fcols))

        if not tables:
            raise ValueError("未检测到有效的 CREATE TABLE (...) 语句")

        lines = ["erDiagram"]
        key_order = ("PK", "FK", "UK")
        for tname, tinfo in tables.items():
            lines.append(f"    {tname} {{")
            for col in tinfo["cols"]:
                ordered_keys = [k for k in key_order if k in col["keys"]]
                key_part = f" {','.join(ordered_keys)}" if ordered_keys else ""
                cmt_part = f' "{col["comment"]}"' if col["comment"] else ""
                lines.append(f"        {col['type']} {col['name']}{key_part}{cmt_part}")
            lines.append("    }")
        lines.extend(relations)
        return "\n".join(lines)

    @staticmethod
    def json_to_mermaid_class(json_text: str, root_name: str = "Root") -> str:
        """从 JSON 示例推导 Mermaid classDiagram 类图源码。"""
        data = json.loads(json_text or "{}")
        classes: dict[str, list[tuple[str, str]]] = {}
        edges: list[str] = []

        def _pascal(s: str) -> str:
            parts = re.split(r"[^a-zA-Z0-9]+", s)
            return "".join(p[:1].upper() + p[1:] for p in parts if p) or "Item"

        def _visit(obj: Any, cls_name: str) -> str:
            if isinstance(obj, dict):
                fields = []
                for k, v in obj.items():
                    if isinstance(v, dict):
                        child = _pascal(k)
                        _visit(v, child)
                        fields.append((k, child))
                        edges.append(f"    {cls_name} --> {child} : {k}")
                    elif isinstance(v, list):
                        if v and isinstance(v[0], dict):
                            child = _pascal(k.rstrip("s") or k)
                            _visit(v[0], child)
                            fields.append((k, f"List~{child}~"))
                            edges.append(f'    {cls_name} "1" --> "*" {child} : {k}')
                        else:
                            elem = type(v[0]).__name__ if v else "any"
                            fields.append((k, f"List~{elem}~"))
                    else:
                        tname = "null" if v is None else type(v).__name__
                        fields.append((k, tname))
                classes[cls_name] = fields
                return cls_name
            if isinstance(obj, list) and obj and isinstance(obj[0], dict):
                return _visit(obj[0], cls_name)
            return type(obj).__name__

        _visit(data, root_name or "Root")
        if not classes:
            raise ValueError("请输入 JSON 对象或对象数组以生成类图")

        lines = ["classDiagram"]
        for cname, fields in classes.items():
            lines.append(f"    class {cname} {{")
            for k, t in fields:
                lines.append(f"        +{t} {k}")
            lines.append("    }")
        lines.extend(edges)
        return "\n".join(lines)

    @staticmethod
    def convert_table_text(raw_text: str, output_format: str = "markdown") -> str:
        """自动识别 TSV（Excel/飞书复制）/ CSV / Markdown 表格并互转为 Markdown/HTML/LaTeX/CSV。"""
        text = (raw_text or "").strip()
        if not text:
            return ""
        lines = [ln for ln in text.splitlines() if ln.strip()]
        rows: list[list[str]] = []

        # 判断输入格式
        if lines[0].lstrip().startswith("|") and "|" in lines[0]:
            for ln in lines:
                cells = [c.strip() for c in ln.strip().strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    continue
                rows.append(cells)
        elif "\t" in lines[0]:
            rows = [[c.strip() for c in ln.split("\t")] for ln in lines]
        else:
            reader = csv.reader(io.StringIO(text))
            rows = [[c.strip() for c in r] for r in reader if any(c.strip() for c in r)]

        if not rows:
            return ""
        ncols = max(len(r) for r in rows)
        rows = [r + [""] * (ncols - len(r)) for r in rows]

        fmt = (output_format or "markdown").lower()
        if fmt == "html":
            out = ["<table>", "  <thead>", "    <tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in rows[0]) + "</tr>", "  </thead>", "  <tbody>"]
            for r in rows[1:]:
                out.append("    <tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>")
            out.extend(["  </tbody>", "</table>"])
            return "\n".join(out)
        if fmt == "latex":
            col_spec = "|".join(["l"] * ncols)
            out = [f"\\begin{{tabular}}{{|{col_spec}|}}", "\\hline"]
            out.append(" & ".join(rows[0]) + " \\\\ \\hline")
            for r in rows[1:]:
                out.append(" & ".join(r) + " \\\\")
            out.extend(["\\hline", "\\end{tabular}"])
            return "\n".join(out)
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerows(rows)
            return buf.getvalue().strip()

        # Default: Markdown
        widths = [max(3, max(len(r[i]) for r in rows)) for i in range(ncols)]
        header = "| " + " | ".join(rows[0][i].ljust(widths[i]) for i in range(ncols)) + " |"
        sep = "| " + " | ".join("-" * widths[i] for i in range(ncols)) + " |"
        body = ["| " + " | ".join(r[i].ljust(widths[i]) for i in range(ncols)) + " |" for r in rows[1:]]
        return "\n".join([header, sep, *body])

    @staticmethod
    def html_to_markdown(html_text: str) -> str:
        """将富文本 HTML 转为干净的 Markdown。"""
        parser = _SimpleHtmlToMarkdown()
        parser.feed(html_text or "")
        return parser.get_markdown()
