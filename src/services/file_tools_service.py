# -*- coding: utf-8 -*-
"""文件效率工具服务模块（批量重命名、哈希校验、重复文件扫描）。

100% Python 标准库 + Pillow EXIF，零外部依赖。
"""

from __future__ import annotations

import hashlib
import os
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
        ext_mode: str = "keep",
        custom_ext: str = "",
        per_folder_numbering: bool = False,
        treat_as_folders: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        """生成批量重命名预览计划（支持文件/文件夹单位、后缀名保留/统一修改、按文件夹独立编号与冲突检测）。"""
        plan: list[dict[str, Any]] = []
        target_counts: dict[str, int] = {}
        folder_counters: dict[str, int] = {}

        for idx, raw_p in enumerate(files):
            src = Path(raw_p)
            is_dir = bool(treat_as_folders) if treat_as_folders is not None else src.is_dir()
            orig_ext = "" if is_dir else src.suffix
            error = ""

            if is_dir:
                work_stem = src.name
                out_ext = ""
            elif ext_mode == "include":
                full_name = src.name
                if find_text:
                    if use_regex:
                        try:
                            full_name = re.sub(find_text, replace_text, full_name)
                        except re.error as exc:
                            error = f"正则错误: {exc}"
                    else:
                        full_name = full_name.replace(find_text, replace_text)
                if case_mode == "lower":
                    full_name = full_name.lower()
                elif case_mode == "upper":
                    full_name = full_name.upper()
                elif case_mode == "title":
                    full_name = full_name.title()
                tmp_p = Path(full_name) if full_name else Path(src.name)
                work_stem = tmp_p.stem if tmp_p.suffix else full_name
                out_ext = tmp_p.suffix
            else:
                work_stem = src.stem
                if find_text:
                    if use_regex:
                        try:
                            work_stem = re.sub(find_text, replace_text, work_stem)
                        except re.error as exc:
                            error = f"正则错误: {exc}"
                    else:
                        work_stem = work_stem.replace(find_text, replace_text)

                if case_mode == "lower":
                    work_stem = work_stem.lower()
                elif case_mode == "upper":
                    work_stem = work_stem.upper()
                elif case_mode == "title":
                    work_stem = work_stem.title()

                if ext_mode == "lower_ext":
                    out_ext = orig_ext.lower()
                elif ext_mode == "upper_ext":
                    out_ext = orig_ext.upper()
                elif ext_mode == "custom":
                    ce = (custom_ext or "").strip()
                    if not ce:
                        out_ext = ""
                    else:
                        out_ext = ce if ce.startswith(".") else f".{ce}"
                else:  # "keep" 默认严格保留原后缀名
                    out_ext = orig_ext

            if is_dir:
                if find_text:
                    if use_regex:
                        try:
                            work_stem = re.sub(find_text, replace_text, work_stem)
                        except re.error as exc:
                            error = f"正则错误: {exc}"
                    else:
                        work_stem = work_stem.replace(find_text, replace_text)
                if case_mode == "lower":
                    work_stem = work_stem.lower()
                elif case_mode == "upper":
                    work_stem = work_stem.upper()
                elif case_mode == "title":
                    work_stem = work_stem.title()

            if date_mode in ("mtime", "exif") and src.exists():
                date_tag = _get_file_date_str(src, "mtime" if is_dir else date_mode)
                work_stem = f"{date_tag}_{work_stem}" if work_stem else date_tag

            if numbering:
                if per_folder_numbering:
                    parent_key = str(src.parent.resolve())
                    local_idx = folder_counters.get(parent_key, 0)
                    folder_counters[parent_key] = local_idx + 1
                    seq = start_index + local_idx * step
                else:
                    seq = start_index + idx * step
                work_stem = f"{work_stem}_{seq:0{max(1, pad_width)}d}" if work_stem else f"{seq:0{max(1, pad_width)}d}"

            new_stem = f"{prefix}{work_stem}{suffix}"
            if not new_stem and not out_ext:
                error = error or "新名称为空"
                new_stem = src.name if is_dir else src.stem
                out_ext = orig_ext

            new_name = f"{new_stem}{out_ext}"
            if "/" in new_name or "\\" in new_name or new_name in (".", "..") or "\x00" in new_name:
                error = error or "新名称包含非法路径字符"
                dst = src
            else:
                dst = src.with_name(new_name)
                if dst.parent.resolve() != src.parent.resolve():
                    error = error or "新名称不得跨目录"
                    dst = src
            key = os.path.normcase(str(dst.resolve()))
            target_counts[key] = target_counts.get(key, 0) + 1
            plan.append({
                "src": src,
                "dst": dst,
                "is_dir": is_dir,
                "orig_ext": orig_ext,
                "new_ext": out_ext,
                "changed": src != dst,
                "conflict": False,
                "error": error,
            })

        src_set = {os.path.normcase(str(item["src"].resolve())) for item in plan}
        for item in plan:
            dst = item["dst"]
            key = os.path.normcase(str(dst.resolve()))
            if target_counts.get(key, 0) > 1:
                item["conflict"] = True
            elif item["changed"] and dst.exists() and key not in src_set:
                item["conflict"] = True

        return plan

    @staticmethod
    def execute_batch_rename(plan: list[dict[str, Any]]) -> dict[str, Any]:
        """两阶段原子化执行重命名（支持文件与嵌套文件夹，安全处理 A↔B 互换命名）并返回完整映射记录与撤销历史。"""
        candidates = [item for item in plan if item.get("changed") and not item.get("error")]
        if any(item.get("conflict") for item in candidates):
            raise ValueError("存在目标名称冲突，请先调整命名规则")
        if not candidates:
            records = [
                {
                    "src": Path(item["src"]),
                    "dst": Path(item["dst"]),
                    "is_dir": bool(item.get("is_dir", Path(item["src"]).is_dir())),
                    "status": "未变更",
                }
                for item in plan
            ]
            return {"renamed": [], "count": 0, "records": records}

        # 按父目录深度自底向上分层执行两阶段原子重命名：
        # 既保证同级目录内 A↔B 互换不冲突，又保证子目录先于父目录完成改名
        by_parent: dict[str, list[dict[str, Any]]] = {}
        for item in candidates:
            pkey = str(Path(item["src"]).parent.resolve())
            by_parent.setdefault(pkey, []).append(item)

        sorted_parents = sorted(by_parent.keys(), key=lambda k: len(Path(k).parts), reverse=True)
        history: list[tuple[Path, Path]] = []
        renamed_map: dict[str, Path] = {}

        try:
            for pkey in sorted_parents:
                group = by_parent[pkey]
                staged: list[tuple[Path, Path, Path]] = []
                try:
                    for item in group:
                        src = Path(item["src"])
                        dst = Path(item["dst"])
                        if not src.exists():
                            raise FileNotFoundError(f"源路径不存在: {src}")
                        tmp_suffix = "" if item.get("is_dir") else src.suffix
                        tmp = src.with_name(f".__mtools_tmp_{uuid.uuid4().hex}{tmp_suffix}")
                        src.rename(tmp)
                        staged.append((src, tmp, dst))
                    for orig_src, tmp, dst in staged:
                        if dst.exists():
                            raise FileExistsError(f"目标路径已存在（防止覆盖）: {dst}")
                        tmp.rename(dst)
                        history.append((orig_src, dst))
                        renamed_map[str(orig_src)] = dst
                except Exception:
                    for orig_src, tmp, _dst in reversed(staged):
                        if tmp.exists() and not orig_src.exists():
                            try:
                                tmp.rename(orig_src)
                            except Exception:
                                pass
                    raise
        except Exception:
            if history:
                FileToolsService.undo_batch_rename(history)
            raise

        # 若父文件夹自身也已被重命名，计算各条目在磁盘上的最终真实完整路径以便 Excel 导出准确展示
        dir_rewrites = sorted(
            [(Path(s), Path(d)) for s, d in history if d.is_dir()],
            key=lambda pair: len(pair[0].parts),
        )

        def _resolve_effective_dst(raw_dst: Path) -> Path:
            cur = raw_dst
            for old_dir, new_dir in dir_rewrites:
                if cur != old_dir:
                    try:
                        rel = cur.relative_to(old_dir)
                        cur = new_dir / rel
                    except ValueError:
                        pass
            return cur

        records: list[dict[str, Any]] = []
        for item in plan:
            src_p = Path(item["src"])
            raw_dst = renamed_map.get(str(src_p), Path(item["dst"]))
            final_dst = _resolve_effective_dst(raw_dst)
            records.append({
                "src": src_p,
                "dst": final_dst,
                "is_dir": bool(item.get("is_dir", final_dst.is_dir())),
                "orig_ext": item.get("orig_ext", "" if item.get("is_dir") else src_p.suffix),
                "new_ext": item.get("new_ext", "" if item.get("is_dir") else final_dst.suffix),
                "status": "已重命名" if str(src_p) in renamed_map else "未变更",
            })

        return {"renamed": history, "count": len(history), "records": records}

    @staticmethod
    def undo_batch_rename(history: list[tuple[Path, Path]]) -> dict[str, Any]:
        """撤销最近一次批量重命名（按目录层级自顶向下逆序恢复，兼容同级互换与嵌套文件夹）。"""
        if not history:
            return {"restored": 0}

        by_parent: dict[str, list[tuple[Path, Path]]] = {}
        parent_order: list[str] = []
        for orig_src, cur_dst in reversed(history):
            pkey = str(Path(cur_dst).parent)
            if pkey not in by_parent:
                by_parent[pkey] = []
                parent_order.append(pkey)
            by_parent[pkey].append((Path(orig_src), Path(cur_dst)))

        restored = 0
        for pkey in parent_order:
            staged: list[tuple[Path, Path]] = []
            for orig_src, cur in by_parent[pkey]:
                if cur.exists():
                    tmp_suffix = "" if cur.is_dir() else cur.suffix
                    tmp = cur.with_name(f".__mtools_undo_{uuid.uuid4().hex}{tmp_suffix}")
                    cur.rename(tmp)
                    staged.append((tmp, orig_src))
            for tmp, orig_src in staged:
                tmp.rename(orig_src)
                restored += 1
        return {"restored": restored}

    @staticmethod
    def export_rename_mapping_to_excel(
        items: list[dict[str, Any]],
        output_path: Path,
    ) -> dict[str, Any]:
        """将批量重命名结果（或预览计划）的原名 ↔ 新名对应关系导出为格式化 Excel (.xlsx)。"""
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        if not items:
            raise ValueError("当前没有可导出的重命名记录")

        out = Path(output_path).expanduser().resolve()
        if out.suffix.lower() != ".xlsx":
            out = out.with_suffix(".xlsx")
        out.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ws = wb.active
        ws.title = "重命名对应关系"

        headers = [
            "序号",
            "类型",
            "状态",
            "所属文件夹",
            "原名称",
            "重命名后名称",
            "原后缀名",
            "新后缀名",
            "原完整路径",
            "新完整路径",
        ]
        ws.append(headers)

        header_fill = PatternFill(fill_type="solid", fgColor="1E3A5F")
        header_font = Font(bold=True, color="FFFFFF", size=11)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(vertical="center", horizontal="left")
        ws.row_dimensions[1].height = 24
        ws.freeze_panes = "A2"

        col_widths = [len(h) * 2 + 4 for h in headers]
        for idx, item in enumerate(items, 1):
            src = Path(item["src"])
            dst = Path(item["dst"])
            is_dir = bool(item.get("is_dir", False))
            if "status" in item:
                status = str(item["status"])
            elif item.get("error"):
                status = f"错误: {item['error']}"
            elif item.get("conflict"):
                status = "冲突"
            elif item.get("changed", src != dst):
                status = "待重命名"
            else:
                status = "未变更"

            orig_ext = item.get("orig_ext", "" if is_dir else src.suffix)
            new_ext = item.get("new_ext", "" if is_dir else dst.suffix)
            row_vals = [
                idx,
                "文件夹" if is_dir else "文件",
                status,
                str(src.parent),
                src.name,
                dst.name,
                orig_ext,
                new_ext,
                str(src),
                str(dst),
            ]
            ws.append(row_vals)
            for c_i, val in enumerate(row_vals):
                s_len = min(72, sum(2 if ord(ch) > 127 else 1 for ch in str(val)) + 3)
                if s_len > col_widths[c_i]:
                    col_widths[c_i] = s_len

        for col_idx, width in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(col_idx)].width = max(8, width)

        wb.save(out)
        return {"output_path": str(out), "row_count": len(items)}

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
