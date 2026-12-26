# -*- coding: utf-8 -*-
"""高阶办公、数据图表、安全密码学与系统效率服务（零新增依赖）：
- 本地全文检索与 Dry-Run 批量替换（含代码/文本/PDF/DOCX）
- CSV / JSON 数据分组聚合与 Pillow 离线图表（柱状/折线/饼图 PNG）
- GF(256) Shamir 秘密共享分片（M-of-N 应急二维码恢复卡）& 口令强度体检
- Hosts 多环境方案管理 & 全球跨时区会议对齐 / 工作日差计算
"""

from __future__ import annotations

import base64
import csv
import io
import json
import math
import os
import platform
import re
import secrets
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import qrcode
from PIL import Image, ImageDraw
from pypdf import PdfReader


# ============================================================================ #
# 纯 Python GF(256) 有限域算术（AES 不可约多项式 x^8 + x^4 + x^3 + x + 1 = 0x11B）
# ============================================================================ #

def _gf_mul(a: int, b: int) -> int:
    res = 0
    while b:
        if b & 1:
            res ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return res


def _gf_pow(a: int, power: int) -> int:
    res = 1
    base = a
    while power:
        if power & 1:
            res = _gf_mul(res, base)
        base = _gf_mul(base, base)
        power >>= 1
    return res


def _gf_inv(a: int) -> int:
    if a == 0:
        raise ZeroDivisionError("GF(256) division by zero")
    return _gf_pow(a, 254)


class OthersAdvancedService:
    """全文搜索、数据图表、Shamir 分片、口令体检、Hosts 与跨时区服务。"""

    IGNORE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".idea", ".vscode", "dist", "build"}
    TEXT_EXTS = {
        ".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml",
        ".toml", ".ini", ".cfg", ".conf", ".env", ".html", ".css", ".scss", ".sql",
        ".sh", ".zsh", ".bash", ".go", ".rs", ".java", ".kt", ".c", ".cpp", ".h",
        ".csv", ".tsv", ".xml", ".log", ".vue", ".dart", ".rb", ".php",
    }

    # ------------------------------------------------------------------ #
    # 1. 本地全文检索与 Dry-Run 批量替换（含 PDF / DOCX）
    # ------------------------------------------------------------------ #

    @classmethod
    def _extract_docx_text(cls, path: Path) -> str:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            root = ET.fromstring(zf.read("word/document.xml"))
            paras = []
            for p in root.iter():
                if p.tag.endswith("}p"):
                    texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
                    if texts:
                        paras.append("".join(texts))
            return "\n".join(paras)

    @classmethod
    def search_files_content(
        cls,
        root_dir: Path,
        query: str,
        use_regex: bool = False,
        case_sensitive: bool = False,
        extensions: Optional[list[str]] = None,
        include_docs: bool = True,
        max_results: int = 300,
    ) -> dict[str, Any]:
        """跨目录全文检索文本/代码及 PDF/DOCX 文档内容。"""
        root = Path(root_dir)
        if not root.exists():
            raise FileNotFoundError(f"目录不存在: {root}")
        q = query or ""
        if not q:
            raise ValueError("请输入搜索关键字或正则表达式")

        flags = 0 if case_sensitive else re.I
        pattern = re.compile(q if use_regex else re.escape(q), flags)
        ext_filter = {("." + e.lower().lstrip(".")) for e in (extensions or []) if e.strip()}

        matches: list[dict[str, Any]] = []
        files_scanned = 0
        files_matched: set[str] = set()

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in cls.IGNORE_DIRS]
            for fn in filenames:
                if len(matches) >= max_results:
                    break
                fp = Path(dirpath) / fn
                ext = fp.suffix.lower()
                if ext_filter and ext not in ext_filter:
                    continue
                is_pdf = include_docs and ext == ".pdf"
                is_docx = include_docs and ext == ".docx"
                is_text = ext in cls.TEXT_EXTS or (ext_filter and ext in ext_filter)
                if not (is_pdf or is_docx or is_text):
                    continue
                try:
                    if fp.stat().st_size > 15 * 1024 * 1024:
                        continue
                except OSError:
                    continue

                files_scanned += 1
                rel = str(fp.relative_to(root))
                try:
                    if is_pdf:
                        reader = PdfReader(str(fp))
                        for pno, pg in enumerate(reader.pages, start=1):
                            txt = pg.extract_text() or ""
                            for m in pattern.finditer(txt):
                                s = max(0, m.start() - 40)
                                e = min(len(txt), m.end() + 60)
                                snippet = txt[s:e].replace("\n", " ")
                                matches.append({"file": rel, "location": f"Page {pno}", "snippet": snippet})
                                files_matched.add(rel)
                                if len(matches) >= max_results:
                                    break
                            if len(matches) >= max_results:
                                break
                    elif is_docx:
                        txt = cls._extract_docx_text(fp)
                        for idx, line in enumerate(txt.splitlines(), start=1):
                            if pattern.search(line):
                                matches.append({"file": rel, "location": f"Para {idx}", "snippet": line[:180]})
                                files_matched.add(rel)
                                if len(matches) >= max_results:
                                    break
                    else:
                        txt = fp.read_text(encoding="utf-8", errors="ignore")
                        for idx, line in enumerate(txt.splitlines(), start=1):
                            if pattern.search(line):
                                matches.append({"file": rel, "location": f"L{idx}", "snippet": line.strip()[:180]})
                                files_matched.add(rel)
                                if len(matches) >= max_results:
                                    break
                except Exception:
                    continue

        return {
            "root": str(root.resolve()),
            "query": q,
            "files_scanned": files_scanned,
            "matched_file_count": len(files_matched),
            "match_count": len(matches),
            "truncated": len(matches) >= max_results,
            "matches": matches,
        }

    @classmethod
    def replace_in_files(
        cls,
        root_dir: Path,
        query: str,
        replacement: str,
        use_regex: bool = False,
        case_sensitive: bool = False,
        extensions: Optional[list[str]] = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """在纯文本/代码文件中批量替换文本（默认 Dry-Run 仅预览变更次数）。"""
        root = Path(root_dir)
        if not root.exists():
            raise FileNotFoundError(f"目录不存在: {root}")
        if not query:
            raise ValueError("请输入查找内容")
        flags = 0 if case_sensitive else re.I
        pattern = re.compile(query if use_regex else re.escape(query), flags)
        ext_filter = {("." + e.lower().lstrip(".")) for e in (extensions or []) if e.strip()}

        changed: list[dict[str, Any]] = []
        total_replacements = 0

        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in cls.IGNORE_DIRS and not (Path(dirpath) / d).is_symlink()]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if fp.is_symlink():
                    continue
                ext = fp.suffix.lower()
                if ext_filter:
                    if ext not in ext_filter:
                        continue
                elif ext not in cls.TEXT_EXTS:
                    continue
                try:
                    if fp.stat().st_size > 5 * 1024 * 1024:
                        continue
                    with fp.open("r", encoding="utf-8", newline="") as rf:
                        orig = rf.read()
                except Exception:
                    continue
                new_text, n = pattern.subn(replacement, orig)
                if n > 0:
                    total_replacements += n
                    changed.append({"file": str(fp.relative_to(root)), "replacements": n})
                    if not dry_run:
                        with fp.open("w", encoding="utf-8", newline="") as wf:
                            wf.write(new_text)

        return {
            "dry_run": dry_run,
            "changed_files": len(changed),
            "total_replacements": total_replacements,
            "details": changed[:200],
        }

    # ------------------------------------------------------------------ #
    # 2. CSV / JSON 聚合与 Pillow 离线图表生成
    # ------------------------------------------------------------------ #

    @staticmethod
    def aggregate_tabular_data(
        raw_text: str,
        group_by: str,
        value_col: str = "",
        agg: str = "sum",
        top_n: int = 12,
    ) -> dict[str, Any]:
        """解析 CSV/TSV/JSON 数组并按指定列分组聚合（count/sum/avg/min/max）。"""
        text = (raw_text or "").strip()
        if not text:
            raise ValueError("请输入 CSV 或 JSON 数组数据")

        records: list[dict[str, Any]] = []
        if text.startswith("["):
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError("JSON 顶层必须是数组")
            records = [r for r in parsed if isinstance(r, dict)]
        else:
            delim = "\t" if "\t" in text.splitlines()[0] else ","
            reader = csv.DictReader(io.StringIO(text), delimiter=delim)
            records = [dict(r) for r in reader]

        if not records:
            raise ValueError("未解析到任何数据记录")
        columns = list(records[0].keys())
        gb = group_by.strip() or columns[0]
        if gb not in columns:
            raise ValueError(f"分组列 '{gb}' 不存在，可选列: {', '.join(columns)}")

        agg_mode = (agg or "count").lower()
        vc = value_col.strip()
        if agg_mode != "count" and not vc:
            # 自动挑第一个数值列
            for c in columns:
                if c == gb:
                    continue
                try:
                    float(str(records[0].get(c, "")).replace(",", ""))
                    vc = c
                    break
                except Exception:
                    continue

        buckets: dict[str, list[float]] = defaultdict(list)
        for row in records:
            key = str(row.get(gb, "(空)")).strip() or "(空)"
            if agg_mode == "count":
                buckets[key].append(1.0)
            else:
                try:
                    val = float(str(row.get(vc, "0")).replace(",", "").strip())
                except Exception:
                    val = 0.0
                buckets[key].append(val)

        summary = []
        for k, vals in buckets.items():
            if agg_mode == "count":
                v = float(len(vals))
            elif agg_mode == "sum":
                v = sum(vals)
            elif agg_mode == "avg":
                v = sum(vals) / len(vals)
            elif agg_mode == "min":
                v = min(vals)
            else:
                v = max(vals)
            summary.append({"label": k, "value": round(v, 4), "count": len(vals)})

        summary.sort(key=lambda x: x["value"], reverse=True)
        summary = summary[: max(1, min(int(top_n), 50))]
        return {
            "row_count": len(records),
            "columns": columns,
            "group_by": gb,
            "value_col": vc,
            "agg": agg_mode,
            "items": summary,
        }

    @staticmethod
    def render_chart_png(
        labels: list[str],
        values: list[float],
        output_path: Path,
        chart_type: str = "bar",
        title: str = "Data Chart",
        width: int = 1000,
        height: int = 600,
        dark_theme: bool = True,
    ) -> dict[str, Any]:
        """零依赖 Pillow 渲染高颜值柱状图 / 折线图 / 饼图 PNG。"""
        if not labels or len(labels) != len(values):
            raise ValueError("图表标签与数值长度必须一致且非空")
        w, h = max(480, int(width)), max(320, int(height))
        bg = (22, 25, 34) if dark_theme else (250, 251, 254)
        fg = (232, 236, 245) if dark_theme else (30, 36, 48)
        grid_col = (48, 54, 68) if dark_theme else (218, 224, 234)
        palette = [
            (79, 172, 254), (102, 126, 234), (240, 147, 251), (67, 233, 123),
            (250, 112, 154), (254, 225, 64), (56, 249, 215), (255, 154, 158),
            (161, 140, 209), (251, 194, 235),
        ]

        img = Image.new("RGB", (w, h), bg)
        draw = ImageDraw.Draw(img)
        draw.text((36, 22), title, fill=fg)

        ctype = (chart_type or "bar").lower()
        if ctype == "pie":
            total = sum(max(0.0, float(v)) for v in values) or 1.0
            cx, cy = int(w * 0.36), int(h * 0.54)
            r = int(min(w * 0.28, h * 0.36))
            bbox = [cx - r, cy - r, cx + r, cy + r]
            start_ang = -90.0
            for idx, (lbl, val) in enumerate(zip(labels, values)):
                frac = max(0.0, float(val)) / total
                sweep = frac * 360.0
                col = palette[idx % len(palette)]
                draw.pieslice(bbox, start=start_ang, end=start_ang + sweep, fill=col, outline=bg, width=2)
                start_ang += sweep
                # 右侧图例
                ly = 85 + idx * 28
                if ly < h - 30:
                    lx = int(w * 0.68)
                    draw.rectangle([lx, ly, lx + 16, ly + 16], fill=col)
                    draw.text((lx + 24, ly + 2), f"{lbl[:18]}: {val:g} ({frac*100:.1f}%)", fill=fg)
        else:
            ml, mr, mt, mb = 74, 36, 68, 84
            pw, ph = w - ml - mr, h - mt - mb
            vmax = max(max(values), 0.0)
            vmin = min(min(values), 0.0)
            span = (vmax - vmin) or 1.0
            vmax_pad = vmax + span * 0.12
            span = (vmax_pad - vmin) or 1.0

            # 网格与 Y 轴刻度
            for step in range(6):
                frac = step / 5.0
                gy = int(mt + ph * (1 - frac))
                gv = vmin + span * frac
                draw.line([(ml, gy), (ml + pw, gy)], fill=grid_col, width=1)
                draw.text((12, gy - 6), f"{gv:.1f}" if abs(gv) < 100 else f"{gv:.0f}", fill=fg)

            n = len(labels)
            if ctype == "line":
                pts = []
                for i, (lbl, val) in enumerate(zip(labels, values)):
                    px = int(ml + (i + 0.5) * pw / n)
                    py = int(mt + ph * (1 - (val - vmin) / span))
                    pts.append((px, py))
                    draw.text((px - 18, mt + ph + 12), str(lbl)[:10], fill=fg)
                if len(pts) >= 2:
                    draw.line(pts, fill=palette[0], width=3)
                for idx, (px, py) in enumerate(pts):
                    draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=palette[1], outline=fg)
                    draw.text((px - 12, py - 20), f"{values[idx]:g}", fill=fg)
            else:
                slot = pw / n
                bw = max(10, int(slot * 0.58))
                base_y = int(mt + ph * (1 - (0 - vmin) / span))
                for i, (lbl, val) in enumerate(zip(labels, values)):
                    cx = int(ml + (i + 0.5) * slot)
                    py = int(mt + ph * (1 - (val - vmin) / span))
                    y0, y1 = min(base_y, py), max(base_y, py)
                    col = palette[i % len(palette)]
                    draw.rounded_rectangle([cx - bw // 2, y0, cx + bw // 2, y1], radius=5, fill=col)
                    draw.text((cx - bw // 2, y0 - 18), f"{val:g}", fill=fg)
                    draw.text((cx - bw // 2, mt + ph + 12), str(lbl)[:10], fill=fg)

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        return {"output_path": str(out), "chart_type": ctype, "width": w, "height": h}

    # ------------------------------------------------------------------ #
    # 3. GF(256) Shamir 秘密共享分片（M-of-N） & 口令强度体检
    # ------------------------------------------------------------------ #

    @staticmethod
    def shamir_split(secret_text: str, total_shares: int = 5, threshold: int = 3) -> list[str]:
        """将任意 UTF-8 密钥按 GF(256) Shamir 门限拆分为 N 份（任意 K 份即可还原）。"""
        n = int(total_shares)
        k = int(threshold)
        if not secret_text:
            raise ValueError("请输入要分片的密钥文本")
        if not (2 <= k <= n <= 20):
            raise ValueError("需满足 2 <= 门限 K <= 总份数 N <= 20")

        raw = secret_text.encode("utf-8")
        shares_bytes = [bytearray() for _ in range(n)]
        for byte in raw:
            coeffs = [byte] + [secrets.randbelow(256) for _ in range(k - 1)]
            for idx in range(n):
                x = idx + 1
                y = 0
                for c in reversed(coeffs):
                    y = _gf_mul(y, x) ^ c
                shares_bytes[idx].append(y)

        encoded = []
        for idx, buf in enumerate(shares_bytes, start=1):
            b64 = base64.urlsafe_b64encode(bytes(buf)).decode("ascii").rstrip("=")
            encoded.append(f"MTOOLS-SSS-v1:{k}/{n}:{idx}:{b64}")
        return encoded

    @staticmethod
    def shamir_combine(shares: list[str]) -> str:
        """从至少 K 份 Shamir 分片中离线拉格朗日插值还原原始密钥。"""
        parsed = []
        expected_k = None
        expected_n = None
        for line in shares:
            s = line.strip()
            if not s:
                continue
            parts = s.split(":")
            if len(parts) != 4 or parts[0] != "MTOOLS-SSS-v1":
                raise ValueError(f"无效的分片格式: {s[:40]}")
            kn_parts = parts[1].split("/")
            if len(kn_parts) != 2:
                raise ValueError(f"无效的门限参数: {parts[1]}")
            try:
                k = int(kn_parts[0])
                n = int(kn_parts[1])
                x = int(parts[2])
            except ValueError as exc:
                raise ValueError(f"分片序号或门限必须为整数: {s[:40]}") from exc
            if not (2 <= k <= n <= 20):
                raise ValueError(f"无效的门限参数 {k}/{n}，需满足 2 <= K <= N <= 20")
            if not (1 <= x <= 255):
                raise ValueError(f"无效的分片序号 x={x}，需满足 1 <= x <= 255")
            if expected_k is None:
                expected_k = k
                expected_n = n
            elif k != expected_k or n != expected_n:
                raise ValueError("分片门限参数 (K/N) 不一致，无法合并不同秘密的分片")
            pad = "=" * (-len(parts[3]) % 4)
            y_bytes = base64.urlsafe_b64decode(parts[3] + pad)
            parsed.append((x, y_bytes))

        if expected_k is None or len(parsed) < expected_k:
            raise ValueError(f"分片数量不足：需要至少 {expected_k or 2} 份，当前仅 {len(parsed)} 份")
        used = parsed[:expected_k]
        xs = [p[0] for p in used]
        if len(set(xs)) != len(xs):
            raise ValueError("存在重复编号的分片")
        length = len(used[0][1])
        if any(len(p[1]) != length for p in used):
            raise ValueError("分片长度不一致，可能不属于同一秘密")

        out = bytearray(length)
        for bi in range(length):
            val = 0
            for j, (xj, yj_bytes) in enumerate(used):
                num, den = 1, 1
                for m, (xm, _) in enumerate(used):
                    if m != j:
                        num = _gf_mul(num, xm)          # 0 ^ xm = xm
                        den = _gf_mul(den, xj ^ xm)
                lagrange = _gf_mul(num, _gf_inv(den))
                val ^= _gf_mul(yj_bytes[bi], lagrange)
            out[bi] = val
        return out.decode("utf-8")

    @staticmethod
    def render_shamir_cards(shares: list[str], output_dir: Path, title: str = "MTools Emergency Key") -> list[str]:
        """将每份 Shamir 分片渲染为带二维码的可打印纸质应急备份卡 PNG。"""
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for idx, sh in enumerate(shares, start=1):
            qr = qrcode.QRCode(box_size=6, border=2)
            qr.add_data(sh)
            qr.make(fit=True)
            qr_im = qr.make_image(fill_color="black", back_color="white").convert("RGB").resize((240, 240))
            card = Image.new("RGB", (680, 300), (252, 253, 255))
            draw = ImageDraw.Draw(card)
            draw.rectangle([8, 8, 671, 291], outline=(50, 60, 80), width=2)
            card.paste(qr_im, (24, 30))
            draw.text((286, 36), f"{title}", fill=(20, 26, 40))
            draw.text((286, 66), f"Share #{idx} / {len(shares)}", fill=(79, 70, 229))
            # 折行展示分片字符串
            for line_i in range(0, min(len(sh), 240), 34):
                draw.text((286, 102 + (line_i // 34) * 20), sh[line_i : line_i + 34], fill=(40, 46, 60))
            p = out_dir / f"shamir_card_{idx:02d}.png"
            card.save(p)
            files.append(str(p))
        return files

    @staticmethod
    def audit_passwords(passwords_text: str) -> list[dict[str, Any]]:
        """批量体检口令强度、字符池熵值、常见弱模式与离线暴力破解预估耗时。"""
        weak_words = {"password", "123456", "qwerty", "admin", "root", "abc123", "iloveyou", "welcome", "letmein", "000000"}
        results = []
        for raw in (passwords_text or "").splitlines():
            pw = raw.strip()
            if not pw:
                continue
            pool = 0
            if re.search(r"[a-z]", pw): pool += 26
            if re.search(r"[A-Z]", pw): pool += 26
            if re.search(r"[0-9]", pw): pool += 10
            if re.search(r"[^a-zA-Z0-9]", pw): pool += 33
            entropy = len(pw) * math.log2(max(1, pool))
            issues = []
            if len(pw) < 12:
                issues.append("长度少于 12 位")
            if pw.lower() in weak_words or any(w in pw.lower() for w in ("1234", "qwerty", "password", "admin")):
                issues.append("包含高频弱口令/键盘序列")
                entropy *= 0.45
            if len(set(pw)) <= max(3, len(pw) // 3):
                issues.append("重复字符过多")
                entropy *= 0.65

            # 假设离线高速 GPU 10^10 次/秒猜测
            sec = (2 ** min(entropy, 120)) / 1e10
            if sec < 60:
                crack = f"{sec:.2f} 秒"
            elif sec < 3600:
                crack = f"{sec / 60:.1f} 分钟"
            elif sec < 86400:
                crack = f"{sec / 3600:.1f} 小时"
            elif sec < 86400 * 365:
                crack = f"{sec / 86400:.1f} 天"
            elif sec < 86400 * 365 * 1000:
                crack = f"{sec / (86400 * 365):.1f} 年"
            else:
                crack = "数千年+"

            grade = "A+" if entropy >= 80 else "A" if entropy >= 65 else "B" if entropy >= 50 else "C" if entropy >= 36 else "D" if entropy >= 24 else "F"
            masked = pw[:2] + "*" * max(2, len(pw) - 3) + (pw[-1] if len(pw) > 2 else "")
            results.append({
                "masked": masked,
                "length": len(pw),
                "entropy_bits": round(entropy, 1),
                "grade": grade,
                "crack_time_gpu": crack,
                "issues": issues,
            })
        return results

    # ------------------------------------------------------------------ #
    # 4. Hosts 管理与校验 & 全球跨时区会议时间对齐 / 工作日计算
    # ------------------------------------------------------------------ #

    @staticmethod
    def get_system_hosts_path() -> Path:
        if platform.system() == "Windows":
            return Path(r"C:\Windows\System32\drivers\etc\hosts")
        return Path("/etc/hosts")

    @classmethod
    def read_system_hosts(cls) -> str:
        p = cls.get_system_hosts_path()
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    @staticmethod
    def validate_hosts(text: str) -> dict[str, Any]:
        """校验 Hosts 文本语法，检查重复域名与非法 IP。"""
        import ipaddress

        entries = []
        errors = []
        seen_domains: dict[str, str] = {}
        duplicates = []

        for idx, raw in enumerate((text or "").splitlines(), start=1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2:
                errors.append(f"第 {idx} 行格式错误: {raw}")
                continue
            ip_str, domains = parts[0], parts[1:]
            try:
                ipaddress.ip_address(ip_str)
            except ValueError:
                errors.append(f"第 {idx} 行 IP 无效: {ip_str}")
                continue
            for dom in domains:
                if dom in seen_domains and seen_domains[dom] != ip_str:
                    duplicates.append(f"域名 {dom} 存在冲突映射: {seen_domains[dom]} vs {ip_str} (第 {idx} 行)")
                seen_domains[dom] = ip_str
                entries.append({"line": idx, "ip": ip_str, "domain": dom})

        return {
            "valid": len(errors) == 0,
            "entry_count": len(entries),
            "error_count": len(errors),
            "duplicate_count": len(duplicates),
            "errors": errors,
            "duplicates": duplicates,
        }

    @staticmethod
    def world_meeting_planner(
        base_tz: str = "Asia/Shanghai",
        target_tzs: Optional[list[str]] = None,
        date_str: str = "",
    ) -> dict[str, Any]:
        """生成全球多城市 24 小时会议对齐表并标出共同工作时段 (09:00-18:00)。"""
        tz_list = [base_tz] + [z for z in (target_tzs or ["America/New_York", "Europe/London", "Asia/Tokyo", "America/Los_Angeles"]) if z != base_tz]
        ref_date = date.fromisoformat(date_str) if date_str.strip() else date.today()
        base_zone = ZoneInfo(base_tz)
        zones = [(z, ZoneInfo(z)) for z in tz_list]

        slots = []
        golden_hours = []
        for hour in range(24):
            dt_base = datetime(ref_date.year, ref_date.month, ref_date.day, hour, 0, tzinfo=base_zone)
            row = {"base_hour": f"{hour:02d}:00", "cities": {}}
            all_work = True
            for zname, zobj in zones:
                local_dt = dt_base.astimezone(zobj)
                in_work = 9 <= local_dt.hour < 18
                if not in_work:
                    all_work = False
                row["cities"][zname] = {
                    "time": local_dt.strftime("%m-%d %H:%M"),
                    "working": in_work,
                }
            row["all_working"] = all_work
            if all_work:
                golden_hours.append(f"{hour:02d}:00 ({base_tz})")
            slots.append(row)

        return {
            "date": ref_date.isoformat(),
            "base_tz": base_tz,
            "timezones": tz_list,
            "golden_hours": golden_hours,
            "slots": slots,
        }

    @staticmethod
    def date_diff_workdays(start_date: str, end_date: str) -> dict[str, Any]:
        """计算两个日期之间的自然日、周数与工作日（排除周六周日）。"""
        d1 = date.fromisoformat(start_date.strip())
        d2 = date.fromisoformat(end_date.strip())
        sign = 1 if d2 >= d1 else -1
        lo, hi = (d1, d2) if d2 >= d1 else (d2, d1)
        total_days = (hi - lo).days
        workdays = 0
        weekends = 0
        cur = lo
        while cur < hi:
            if cur.weekday() < 5:
                workdays += 1
            else:
                weekends += 1
            cur += timedelta(days=1)
        return {
            "start": d1.isoformat(),
            "end": d2.isoformat(),
            "calendar_days": total_days * sign,
            "weeks": round((total_days / 7.0) * sign, 2),
            "workdays": workdays * sign,
            "weekend_days": weekends * sign,
        }
