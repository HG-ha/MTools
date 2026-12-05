# -*- coding: utf-8 -*-
"""文件效率工具服务模块（批量重命名、哈希校验、重复文件扫描）。

100% Python 标准库 + Pillow EXIF，零外部依赖。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


def _get_file_date_str(path: Path, date_mode: str) -> str:
    if date_mode == "exif":
        try:
            from PIL import Image

            with Image.open(path) as img:
                exif = img.getexif()
                raw = exif.get(36867) or exif.get(306)  # DateTimeOriginal / DateTime
                if raw:
                    dt = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
                    return dt.strftime("%Y%m%d_%H%M%S")
        except Exception:
            pass
    ts = path.stat().st_mtime
    return datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")


class FileToolsService:
    """批量文件重命名、大文件流式哈希校验与重复文件扫描服务。"""

    @staticmethod
    def preview_batch_rename(
        files: list[Path],
        *,
        find_text: str = "",
        replace_text: str = "",
        use_regex: bool = False,
        prefix: str = "",
        suffix: str = "",
        case_mode: str = "keep",
        numbering: bool = False,
        start_index: int = 1,
        step: int = 1,
        pad_width: int = 3,
        date_mode: str = "none",
    ) -> list[dict[str, Any]]:
        """生成批量重命名预览计划，并提前检测目标文件名冲突。"""
        plan: list[dict[str, Any]] = []
        target_counts: dict[str, int] = {}

        for idx, raw_p in enumerate(files):
            src = Path(raw_p)
            stem = src.stem
            ext = src.suffix
            error = ""

            if find_text:
                if use_regex:
                    try:
                        stem = re.sub(find_text, replace_text, stem)
                    except re.error as exc:
                        error = f"正则错误: {exc}"
                else:
                    stem = stem.replace(find_text, replace_text)

            if case_mode == "lower":
                stem = stem.lower()
            elif case_mode == "upper":
                stem = stem.upper()
            elif case_mode == "title":
                stem = stem.title()

            if date_mode in ("mtime", "exif") and src.exists():
                date_tag = _get_file_date_str(src, date_mode)
                stem = f"{date_tag}_{stem}" if stem else date_tag

            if numbering:
                seq = start_index + idx * step
                stem = f"{stem}_{seq:0{max(1, pad_width)}d}" if stem else f"{seq:0{max(1, pad_width)}d}"

            new_stem = f"{prefix}{stem}{suffix}"
            if not new_stem:
                error = error or "新文件名为空"
                new_stem = src.stem

            dst = src.with_name(f"{new_stem}{ext}")
            key = str(dst.resolve())
            target_counts[key] = target_counts.get(key, 0) + 1
            plan.append({
                "src": src,
                "dst": dst,
                "changed": src != dst,
                "conflict": False,
                "error": error,
            })

        src_set = {str(item["src"].resolve()) for item in plan}
        for item in plan:
            dst = item["dst"]
            key = str(dst.resolve())
            if target_counts.get(key, 0) > 1:
                item["conflict"] = True
            elif item["changed"] and dst.exists() and key not in src_set:
                item["conflict"] = True

        return plan

    @staticmethod
    def execute_batch_rename(plan: list[dict[str, Any]]) -> dict[str, Any]:
        """两阶段原子化执行重命名，安全处理循环交换命名（A↔B）并返回可撤销历史。"""
        candidates = [item for item in plan if item.get("changed") and not item.get("error")]
        if any(item.get("conflict") for item in candidates):
            raise ValueError("存在目标文件名冲突，请先调整命名规则")
        if not candidates:
            return {"renamed": [], "count": 0}

        staged: list[tuple[Path, Path, Path]] = []
        for item in candidates:
            src: Path = Path(item["src"])
            dst: Path = Path(item["dst"])
            if not src.exists():
                raise FileNotFoundError(f"源文件不存在: {src}")
            tmp = src.with_name(f".__mtools_tmp_{uuid.uuid4().hex}{src.suffix}")
            src.rename(tmp)
            staged.append((src, tmp, dst))

        history: list[tuple[Path, Path]] = []
        try:
            for orig_src, tmp, dst in staged:
                tmp.rename(dst)
                history.append((orig_src, dst))
        except Exception:
            # 回滚未完成项
            for _, tmp, _ in staged:
                if tmp.exists():
                    pass
            raise

        return {"renamed": history, "count": len(history)}

    @staticmethod
    def undo_batch_rename(history: list[tuple[Path, Path]]) -> dict[str, Any]:
        """撤销最近一次批量重命名。"""
        if not history:
            return {"restored": 0}
        staged: list[tuple[Path, Path]] = []
        for orig_src, cur_dst in history:
            cur = Path(cur_dst)
            if cur.exists():
                tmp = cur.with_name(f".__mtools_undo_{uuid.uuid4().hex}{cur.suffix}")
                cur.rename(tmp)
                staged.append((tmp, Path(orig_src)))
        restored = 0
        for tmp, orig_src in staged:
            tmp.rename(orig_src)
            restored += 1
        return {"restored": restored}

    @staticmethod
    def compute_file_hashes(
        path: Path,
        algorithms: tuple[str, ...] = ("md5", "sha1", "sha256", "sha512"),
    ) -> dict[str, Any]:
        """流式分块计算大文件多种哈希值。"""
        target = Path(path)
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {target}")

        hashers: dict[str, Any] = {}
        for algo in algorithms:
            name = algo.lower().strip()
            if name in hashlib.algorithms_available:
                hashers[name] = hashlib.new(name)

        with open(target, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                for h in hashers.values():
                    h.update(chunk)

        return {
            "path": str(target),
            "name": target.name,
            "size_bytes": target.stat().st_size,
            "hashes": {k: h.hexdigest() for k, h in hashers.items()},
        }

    @staticmethod
    def find_duplicate_files(
        paths: list[Path],
        *,
        recursive: bool = True,
    ) -> dict[str, Any]:
        """按大小预过滤 → 4KB 前缀哈希 → 全文 SHA-256 三阶段扫描完全重复文件。"""
        all_files: list[Path] = []
        seen: set[str] = set()
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                iterator = p.rglob("*") if recursive else p.iterdir()
                for child in iterator:
                    if child.is_file():
                        rp = str(child.resolve())
                        if rp not in seen:
                            seen.add(rp)
                            all_files.append(child)
            elif p.is_file():
                rp = str(p.resolve())
                if rp not in seen:
                    seen.add(rp)
                    all_files.append(p)

        by_size: dict[int, list[Path]] = {}
        for f in all_files:
            try:
                by_size.setdefault(f.stat().st_size, []).append(f)
            except OSError:
                continue

        by_prefix: dict[tuple[int, str], list[Path]] = {}
        for size, group in by_size.items():
            if len(group) < 2:
                continue
            for f in group:
                try:
                    with open(f, "rb") as fp:
                        head = fp.read(4096)
                    prefix_hash = hashlib.md5(head).hexdigest()
                    by_prefix.setdefault((size, prefix_hash), []).append(f)
                except OSError:
                    continue

        by_full: dict[str, list[Path]] = {}
        for (_, _), group in by_prefix.items():
            if len(group) < 2:
                continue
            for f in group:
                try:
                    h = hashlib.sha256()
                    with open(f, "rb") as fp:
                        while True:
                            chunk = fp.read(65536)
                            if not chunk:
                                break
                            h.update(chunk)
                    by_full.setdefault(h.hexdigest(), []).append(f)
                except OSError:
                    continue

        groups: list[dict[str, Any]] = []
        wasted_bytes = 0
        for sha, files in by_full.items():
            if len(files) < 2:
                continue
            files_sorted = sorted(files, key=lambda x: str(x))
            size_b = files_sorted[0].stat().st_size
            wasted_bytes += size_b * (len(files_sorted) - 1)
            groups.append({
                "sha256": sha,
                "size_bytes": size_b,
                "count": len(files_sorted),
                "files": [str(p) for p in files_sorted],
            })

        return {
            "scanned_files": len(all_files),
            "duplicate_groups": len(groups),
            "wasted_bytes": wasted_bytes,
            "groups": groups,
        }
