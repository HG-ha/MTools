# -*- coding: utf-8 -*-
"""纯 Python Excel (.xlsx) 预览、格式互转、多表合并与按列拆分服务。"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, time as dt_time
from pathlib import Path
from typing import Any, Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from services.database_manager_service import DatabaseManagerService


def _norm_excel_val(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (date, dt_time)):
        return v.isoformat()
    return str(v)


def _safe_sheet_title(name: str, existing: set[str]) -> str:
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", (name or "Sheet").strip())[:28] or "Sheet"
    candidate = cleaned
    idx = 1
    while candidate in existing:
        suffix = f"_{idx}"
        candidate = f"{cleaned[: max(1, 31 - len(suffix))]}{suffix}"
        idx += 1
    existing.add(candidate)
    return candidate


def _style_worksheet(ws: Any, headers: list[str], rows: list[list[Any]]) -> None:
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(fill_type="solid", start_color="2563EB", end_color="2563EB")

    if headers:
        ws.append([str(h) for h in headers])
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center")
        ws.freeze_panes = "A2"

    for r in rows:
        ws.append([_norm_excel_val(v) for v in r])

    col_count = max(len(headers), max((len(r) for r in rows), default=0))
    sample = rows[:80]
    for idx in range(col_count):
        h_len = len(str(headers[idx])) if idx < len(headers) else 4
        max_cell = max((len(str(r[idx])) for r in sample if idx < len(r) and r[idx] is not None), default=0)
        width = min(48, max(10, max(h_len, max_cell) + 4))
        ws.column_dimensions[get_column_letter(idx + 1)].width = width


def _parse_tabular_text(raw: str, fmt: str = "auto") -> tuple[list[str], list[list[Any]]]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("输入内容为空")

    mode = (fmt or "auto").lower()
    if mode == "auto":
        if text.startswith(("[", "{")):
            mode = "json"
        elif text.startswith("|") and "\n|" in text:
            mode = "md"
        elif "\t" in text.splitlines()[0]:
            mode = "tsv"
        else:
            mode = "csv"

    if mode == "json":
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("JSON 须为非空对象数组，如 [{\"name\": \"Alice\", \"age\": 28}]")
        if isinstance(parsed[0], dict):
            headers: list[str] = []
            seen: set[str] = set()
            for obj in parsed:
                if isinstance(obj, dict):
                    for k in obj.keys():
                        ks = str(k)
                        if ks not in seen:
                            seen.add(ks)
                            headers.append(ks)
            rows = [[obj.get(h) if isinstance(obj, dict) else None for h in headers] for obj in parsed]
            return headers, rows
        if isinstance(parsed[0], list):
            headers = [str(x) for x in parsed[0]]
            return headers, [list(r) for r in parsed[1:]]
        raise ValueError("不支持的 JSON 表格结构")

    if mode == "md":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("|")]
        if len(lines) < 2:
            raise ValueError("未识别到有效的 Markdown 表格")
        def _split_md(ln: str) -> list[str]:
            return [c.strip() for c in ln.strip("|").split("|")]
        headers = _split_md(lines[0])
        data_lines = [
            ln for ln in lines[1:]
            if not re.fullmatch(r"[\s|:\-]+", ln)
        ]
        return headers, [_split_md(ln) for ln in data_lines]

    delim = "\t" if mode == "tsv" else ","
    reader = list(csv.reader(io.StringIO(text), delimiter=delim))
    non_empty = [r for r in reader if any(str(c).strip() for c in r)]
    if not non_empty:
        raise ValueError("未解析到有效行")
    return [str(c) for c in non_empty[0]], non_empty[1:]


class ExcelService:
    """无 Office 依赖的 .xlsx 多表预览、双向转换与合并拆分服务。"""

    @staticmethod
    def inspect_workbook(path: Path) -> dict[str, Any]:
        p = Path(path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Excel 文件不存在: {p}")
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            sheets = []
            for sname in wb.sheetnames:
                ws = wb[sname]
                sheets.append({
                    "name": sname,
                    "rows": int(ws.max_row or 0),
                    "cols": int(ws.max_column or 0),
                })
            return {
                "file_name": p.name,
                "path": str(p),
                "sheet_count": len(sheets),
                "sheet_names": list(wb.sheetnames),
                "sheets": sheets,
            }
        finally:
            wb.close()

    @staticmethod
    def read_sheet(
        path: Path,
        sheet_name: Optional[str] = None,
        *,
        max_rows: int = 300,
    ) -> dict[str, Any]:
        p = Path(path).expanduser()
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            if not wb.sheetnames:
                return {
                    "sheet": "",
                    "sheet_names": [],
                    "headers": [],
                    "rows": [],
                    "row_count": 0,
                    "truncated": False,
                }
            target = sheet_name if (sheet_name and sheet_name in wb.sheetnames) else wb.sheetnames[0]
            ws = wb[target]
            all_iter = ws.iter_rows(values_only=True)
            raw_rows: list[list[Any]] = []
            total_non_empty = 0
            for r in all_iter:
                vals = [_norm_excel_val(v) for v in r]
                if not any(v is not None and str(v).strip() != "" for v in vals):
                    continue
                total_non_empty += 1
                if len(raw_rows) < max_rows + 1:
                    raw_rows.append(vals)

            if not raw_rows:
                return {
                    "sheet": target,
                    "sheet_names": list(wb.sheetnames),
                    "headers": [],
                    "rows": [],
                    "row_count": 0,
                    "total_rows": 0,
                    "col_count": 0,
                }

            col_len = max(len(r) for r in raw_rows)
            first = raw_rows[0] + [None] * (col_len - len(raw_rows[0]))
            headers = [
                str(v).strip() if (v is not None and str(v).strip()) else f"Col_{i + 1}"
                for i, v in enumerate(first)
            ]
            body = [
                (r + [None] * (col_len - len(r)))[:col_len]
                for r in raw_rows[1 : max_rows + 1]
            ]
            return {
                "sheet": target,
                "sheet_names": list(wb.sheetnames),
                "headers": headers,
                "rows": body,
                "row_count": len(body),
                "total_rows": max(0, total_non_empty - 1),
                "col_count": col_len,
            }
        finally:
            wb.close()

    @classmethod
    def export_sheet(
        cls,
        path: Path,
        fmt: str = "csv",
        *,
        sheet_name: Optional[str] = None,
        max_rows: int = 50000,
    ) -> str:
        data = cls.read_sheet(path, sheet_name=sheet_name, max_rows=max_rows)
        headers = data["headers"]
        rows = data["rows"]
        target = (fmt or "csv").lower()
        if target == "tsv":
            buf = io.StringIO()
            writer = csv.writer(buf, delimiter="\t")
            writer.writerow(headers)
            for r in rows:
                writer.writerow(["" if v is None else v for v in r])
            return buf.getvalue()
        tbl_name = re.sub(r"\W+", "_", data["sheet"] or Path(path).stem).strip("_") or "sheet_data"
        return DatabaseManagerService.export_rows(headers, rows, fmt=target, table_name=tbl_name)

    @staticmethod
    def tabular_to_xlsx(
        raw_text: str,
        out_path: Path,
        *,
        src_format: str = "auto",
        sheet_name: str = "Sheet1",
    ) -> dict[str, Any]:
        headers, rows = _parse_tabular_text(raw_text, fmt=src_format)
        dest = Path(out_path).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = _safe_sheet_title(sheet_name, set())
        _style_worksheet(ws, headers, rows)
        wb.save(dest)
        return {
            "output_path": str(dest),
            "sheet": ws.title,
            "row_count": len(rows),
            "col_count": len(headers),
        }

    @classmethod
    def _load_file_table(cls, path: Path) -> tuple[list[str], list[list[Any]]]:
        p = Path(path).expanduser()
        suf = p.suffix.lower()
        if suf in (".xlsx", ".xlsm"):
            d = cls.read_sheet(p, max_rows=100000)
            return d["headers"], d["rows"]
        if suf in (".csv", ".tsv", ".json", ".md"):
            raw = p.read_text(encoding="utf-8-sig", errors="replace")
            return _parse_tabular_text(raw, fmt="auto")
        raise ValueError(f"不支持合并该文件类型: {p.name}")

    @classmethod
    def merge_files_to_xlsx(
        cls,
        paths: list[Path],
        out_path: Path,
        *,
        mode: str = "append_rows",
    ) -> dict[str, Any]:
        valid = [Path(p).expanduser() for p in paths if Path(p).expanduser().is_file()]
        if not valid:
            raise ValueError("请至少添加 1 个待合并表格文件 (.xlsx / .csv / .json)")

        dest = Path(out_path).expanduser()
        dest.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()

        if mode == "separate_sheets":
            used_names: set[str] = set()
            total_rows = 0
            for idx, fp in enumerate(valid):
                headers, rows = cls._load_file_table(fp)
                ws = wb.active if idx == 0 else wb.create_sheet()
                ws.title = _safe_sheet_title(fp.stem, used_names)
                _style_worksheet(ws, headers, rows)
                total_rows += len(rows)
            wb.save(dest)
            return {
                "output_path": str(dest),
                "mode": "separate_sheets",
                "file_count": len(valid),
                "sheet_count": len(wb.sheetnames),
                "total_rows": total_rows,
            }

        # append_rows: 统一按列名对齐纵向合并
        master_headers: list[str] = []
        seen: set[str] = set()
        per_file_records: list[tuple[list[str], list[list[Any]]]] = []
        for fp in valid:
            hdrs, rws = cls._load_file_table(fp)
            per_file_records.append((hdrs, rws))
            for h in hdrs:
                if h not in seen:
                    seen.add(h)
                    master_headers.append(h)

        merged_rows: list[list[Any]] = []
        for hdrs, rws in per_file_records:
            idx_map = {h: i for i, h in enumerate(hdrs)}
            for r in rws:
                merged_rows.append([
                    r[idx_map[mh]] if (mh in idx_map and idx_map[mh] < len(r)) else None
                    for mh in master_headers
                ])

        ws = wb.active
        ws.title = "合并汇总"
        _style_worksheet(ws, master_headers, merged_rows)
        wb.save(dest)
        return {
            "output_path": str(dest),
            "mode": "append_rows",
            "file_count": len(valid),
            "sheet_count": 1,
            "total_rows": len(merged_rows),
        }

    @classmethod
    def split_xlsx_by_column(
        cls,
        path: Path,
        column_name: str,
        out_dir: Path,
        *,
        sheet_name: Optional[str] = None,
    ) -> dict[str, Any]:
        data = cls.read_sheet(path, sheet_name=sheet_name, max_rows=200000)
        headers = data["headers"]
        rows = data["rows"]
        col = (column_name or "").strip()
        if col not in headers:
            raise ValueError(f"未找到列名「{col}」，可选列: {', '.join(headers)}")

        c_idx = headers.index(col)
        groups: dict[str, list[list[Any]]] = {}
        for r in rows:
            raw_v = r[c_idx] if c_idx < len(r) else None
            key = str(raw_v).strip() if (raw_v is not None and str(raw_v).strip()) else "_空值_"
            groups.setdefault(key, []).append(r)

        target_dir = Path(out_dir).expanduser()
        target_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(path).stem
        outputs: list[str] = []
        used_names: set[str] = set()
        for g_val, g_rows in groups.items():
            safe_val = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", g_val)[:40] or "group"
            cand_name = f"{stem}_{safe_val}.xlsx"
            seq = 1
            while cand_name.lower() in used_names:
                cand_name = f"{stem}_{safe_val}_{seq}.xlsx"
                seq += 1
            used_names.add(cand_name.lower())
            fp = target_dir / cand_name
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = _safe_sheet_title(g_val, set())
            _style_worksheet(ws, headers, g_rows)
            wb.save(fp)
            outputs.append(str(fp))

        return {
            "source": str(path),
            "column": col,
            "group_count": len(outputs),
            "total_rows": len(rows),
            "output_dir": str(target_dir),
            "files": outputs,
        }
