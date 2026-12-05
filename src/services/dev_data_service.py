# -*- coding: utf-8 -*-
"""零依赖开发数据处理服务模块（JSON 查询对比/CSV 表格/URL/Env/文本处理/Mock 数据）。"""

from __future__ import annotations

import csv
import io
import json
import random
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

import yaml


class DevDataService:
    """无新增依赖的开发数据处理工具服务。"""

    # ==================== 1. JSON Path / Diff / Flatten / Schema ====================

    @classmethod
    def json_path_query(cls, json_text: str, expression: str) -> list[Any]:
        """纯 Python JSONPath 求值器。

        支持语法: `$`、`.key`、`['key']`、`[0]`、`[-1]`、`[start:end]`、`[*]`、`..key`、
        过滤 `[?(@.field == val)]` / `!=` / `>` / `>=` / `<` / `<=` / `[?(@.field)]`。
        """
        data = json.loads(json_text)
        expr = (expression or "$").strip()
        if not expr:
            return [data]
        if not expr.startswith("$"):
            expr = "$." + expr.lstrip(".")

        tokens = cls._tokenize_jsonpath(expr)
        nodes: list[Any] = [data]

        for kind, val in tokens:
            next_nodes: list[Any] = []
            if kind == "root":
                next_nodes = [data]
            elif kind == "child":
                for node in nodes:
                    if isinstance(node, dict) and val in node:
                        next_nodes.append(node[val])
            elif kind == "wildcard":
                for node in nodes:
                    if isinstance(node, dict):
                        next_nodes.extend(node.values())
                    elif isinstance(node, list):
                        next_nodes.extend(node)
            elif kind == "descendant":
                for node in nodes:
                    next_nodes.extend(cls._recursive_descend(node, val))
            elif kind == "index":
                idx = int(val)
                for node in nodes:
                    if isinstance(node, list) and -len(node) <= idx < len(node):
                        next_nodes.append(node[idx])
            elif kind == "slice":
                start_s, end_s = val
                start = int(start_s) if start_s != "" else None
                end = int(end_s) if end_s != "" else None
                for node in nodes:
                    if isinstance(node, list):
                        next_nodes.extend(node[start:end])
            elif kind == "filter":
                for node in nodes:
                    items = node if isinstance(node, list) else [node]
                    for item in items:
                        if cls._eval_filter(item, val):
                            next_nodes.append(item)
            nodes = next_nodes
        return nodes

    @classmethod
    def _tokenize_jsonpath(cls, expr: str) -> list[tuple[str, Any]]:
        tokens: list[tuple[str, Any]] = []
        i = 0
        n = len(expr)
        if expr.startswith("$"):
            tokens.append(("root", "$"))
            i = 1

        while i < n:
            if expr[i : i + 2] == "..":
                i += 2
                if i < n and expr[i] == "*":
                    tokens.append(("descendant", "*"))
                    i += 1
                else:
                    m = re.match(r"([A-Za-z0-9_\-$]+)", expr[i:])
                    if not m:
                        raise ValueError(f"无效的递归路径语法: {expr[i:]}")
                    tokens.append(("descendant", m.group(1)))
                    i += len(m.group(1))
            elif expr[i] == ".":
                i += 1
                if i < n and expr[i] == "*":
                    tokens.append(("wildcard", "*"))
                    i += 1
                else:
                    m = re.match(r"([A-Za-z0-9_\-$]+)", expr[i:])
                    if not m:
                        raise ValueError(f"无效的属性名语法: {expr[i:]}")
                    tokens.append(("child", m.group(1)))
                    i += len(m.group(1))
            elif expr[i] == "[":
                end = cls._find_matching_bracket(expr, i)
                inner = expr[i + 1 : end].strip()
                i = end + 1
                if inner == "*":
                    tokens.append(("wildcard", "*"))
                elif inner.startswith("?(") and inner.endswith(")"):
                    tokens.append(("filter", inner[2:-1].strip()))
                elif (inner.startswith("'") and inner.endswith("'")) or (
                    inner.startswith('"') and inner.endswith('"')
                ):
                    tokens.append(("child", inner[1:-1]))
                elif ":" in inner:
                    parts = inner.split(":", 1)
                    tokens.append(("slice", (parts[0].strip(), parts[1].strip())))
                elif re.fullmatch(r"-?\d+", inner):
                    tokens.append(("index", inner))
                else:
                    raise ValueError(f"不支持的下标/切片语法: [{inner}]")
            else:
                raise ValueError(f"无法解析 JSONPath 位置 {i}: {expr[i:]}")
        return tokens

    @staticmethod
    def _find_matching_bracket(expr: str, start: int) -> int:
        depth = 0
        quote: Optional[str] = None
        for idx in range(start, len(expr)):
            ch = expr[idx]
            if quote:
                if ch == quote and (idx == 0 or expr[idx - 1] != "\\"):
                    quote = None
                continue
            if ch in ("'", '"'):
                quote = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return idx
        raise ValueError("JSONPath 缺少闭合括号 ']'")

    @classmethod
    def _recursive_descend(cls, node: Any, target_key: str) -> list[Any]:
        results: list[Any] = []
        if isinstance(node, dict):
            for k, v in node.items():
                if target_key == "*" or k == target_key:
                    results.append(v)
                results.extend(cls._recursive_descend(v, target_key))
        elif isinstance(node, list):
            for item in node:
                results.extend(cls._recursive_descend(item, target_key))
        return results

    @classmethod
    def _eval_filter(cls, item: Any, expr: str) -> bool:
        if not isinstance(item, dict):
            return False
        m = re.fullmatch(
            r"@\.([A-Za-z0-9_.]+)\s*(==|!=|>=|<=|>|<)\s*(.+)",
            expr.strip(),
        )
        if not m:
            # 存在性检查: @.field
            m_exist = re.fullmatch(r"@\.([A-Za-z0-9_.]+)", expr.strip())
            if m_exist:
                found, val = cls._get_nested_attr(item, m_exist.group(1))
                return found and val is not None and val is not False
            raise ValueError(f"不支持的过滤表达式: {expr}")

        field_path, op, raw_rhs = m.group(1), m.group(2), m.group(3).strip()
        found, lhs = cls._get_nested_attr(item, field_path)
        if not found:
            return False
        rhs = cls._parse_literal(raw_rhs)

        try:
            if op == "==":
                return lhs == rhs
            if op == "!=":
                return lhs != rhs
            if op == ">":
                return lhs > rhs  # type: ignore[operator]
            if op == ">=":
                return lhs >= rhs  # type: ignore[operator]
            if op == "<":
                return lhs < rhs  # type: ignore[operator]
            if op == "<=":
                return lhs <= rhs  # type: ignore[operator]
        except TypeError:
            return False
        return False

    @staticmethod
    def _get_nested_attr(obj: Any, dotted_path: str) -> tuple[bool, Any]:
        cur = obj
        for part in dotted_path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return False, None
        return True, cur

    @staticmethod
    def _parse_literal(raw: str) -> Any:
        if (raw.startswith("'") and raw.endswith("'")) or (raw.startswith('"') and raw.endswith('"')):
            return raw[1:-1]
        low = raw.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        if low == "null":
            return None
        try:
            return int(raw)
        except ValueError:
            pass
        try:
            return float(raw)
        except ValueError:
            return raw

    @classmethod
    def json_semantic_diff(cls, left_text: str, right_text: str) -> dict[str, Any]:
        """递归对比两份 JSON 结构差异（忽略键顺序）。"""
        left = json.loads(left_text)
        right = json.loads(right_text)
        added: list[dict[str, Any]] = []
        removed: list[dict[str, Any]] = []
        changed: list[dict[str, Any]] = []

        def _walk(a: Any, b: Any, path: str) -> None:
            if type(a) is not type(b):
                # 允许 int/float 数值精确比较时单独区分类型或值
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
                    if a != b:
                        changed.append({"path": path, "old": a, "new": b})
                else:
                    changed.append({"path": path, "old": a, "new": b})
                return

            if isinstance(a, dict):
                a_keys = set(a.keys())
                b_keys = set(b.keys())
                for k in sorted(b_keys - a_keys):
                    p = f"{path}.{k}"
                    added.append({"path": p, "value": b[k]})
                for k in sorted(a_keys - b_keys):
                    p = f"{path}.{k}"
                    removed.append({"path": p, "value": a[k]})
                for k in sorted(a_keys & b_keys):
                    _walk(a[k], b[k], f"{path}.{k}")
                return

            if isinstance(a, list):
                min_len = min(len(a), len(b))
                for idx in range(min_len):
                    _walk(a[idx], b[idx], f"{path}[{idx}]")
                for idx in range(min_len, len(b)):
                    added.append({"path": f"{path}[{idx}]", "value": b[idx]})
                for idx in range(min_len, len(a)):
                    removed.append({"path": f"{path}[{idx}]", "value": a[idx]})
                return

            if a != b:
                changed.append({"path": path, "old": a, "new": b})

        _walk(left, right, "$")
        equal = not added and not removed and not changed
        summary = f"新增 {len(added)} 项，删除 {len(removed)} 项，变更 {len(changed)} 项"
        if equal:
            summary = "两份 JSON 结构与内容完全一致"
        return {
            "equal": equal,
            "added": added,
            "removed": removed,
            "changed": changed,
            "summary": summary,
        }

    @classmethod
    def json_flatten(cls, json_text: str, separator: str = ".") -> dict[str, Any]:
        """将嵌套 JSON 扁平化为单层键值对。"""
        data = json.loads(json_text)
        out: dict[str, Any] = {}

        def _walk(node: Any, prefix: str) -> None:
            if isinstance(node, dict):
                if not node and prefix:
                    out[prefix] = {}
                    return
                for k, v in node.items():
                    key = f"{prefix}{separator}{k}" if prefix else str(k)
                    _walk(v, key)
            elif isinstance(node, list):
                if not node and prefix:
                    out[prefix] = []
                    return
                for idx, v in enumerate(node):
                    key = f"{prefix}[{idx}]" if prefix else f"[{idx}]"
                    _walk(v, key)
            else:
                out[prefix or "$"] = node

        _walk(data, "")
        return out

    @classmethod
    def json_unflatten(cls, json_text: str, separator: str = ".") -> Any:
        """将扁平化键值对还原为嵌套 JSON 结构。"""
        flat = json.loads(json_text)
        if not isinstance(flat, dict):
            raise ValueError("反扁平化输入必须是单层 JSON 对象")
        if not flat:
            return {}

        root: Any = [] if all(k.startswith("[") for k in flat) else {}
        seg_pattern = re.compile(r"\[(\d+)\]|([^." + re.escape(separator) + r"\[\]]+)")

        for full_key, val in flat.items():
            # 按 separator 切分，但兼容 foo[0] 形式
            parts: list[str | int] = []
            for raw_part in full_key.split(separator):
                if not raw_part:
                    continue
                for m in seg_pattern.finditer(raw_part):
                    if m.group(1) is not None:
                        parts.append(int(m.group(1)))
                    elif m.group(2) is not None:
                        parts.append(m.group(2))

            if not parts:
                continue

            cur = root
            for idx, token in enumerate(parts[:-1]):
                nxt = parts[idx + 1]
                container_factory = list if isinstance(nxt, int) else dict
                if isinstance(token, int):
                    if not isinstance(cur, list):
                        raise ValueError(f"路径冲突: {full_key}")
                    while len(cur) <= token:
                        cur.append(None)
                    if cur[token] is None:
                        cur[token] = container_factory()
                    cur = cur[token]
                else:
                    if not isinstance(cur, dict):
                        raise ValueError(f"路径冲突: {full_key}")
                    if token not in cur or cur[token] is None:
                        cur[token] = container_factory()
                    cur = cur[token]

            last = parts[-1]
            if isinstance(last, int):
                if not isinstance(cur, list):
                    raise ValueError(f"路径冲突: {full_key}")
                while len(cur) <= last:
                    cur.append(None)
                cur[last] = val
            else:
                if not isinstance(cur, dict):
                    raise ValueError(f"路径冲突: {full_key}")
                cur[last] = val

        return root

    @classmethod
    def json_to_schema(cls, json_text: str, title: str = "Root") -> dict[str, Any]:
        """根据 JSON 样本推导 Draft 2020-12 JSON Schema。"""
        data = json.loads(json_text)
        schema = cls._infer_schema(data)
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["title"] = title or "Root"
        return schema

    @classmethod
    def _infer_schema(cls, val: Any) -> dict[str, Any]:
        if val is None:
            return {"type": "null"}
        if isinstance(val, bool):
            return {"type": "boolean"}
        if isinstance(val, int):
            return {"type": "integer"}
        if isinstance(val, float):
            return {"type": "number"}
        if isinstance(val, str):
            res: dict[str, Any] = {"type": "string"}
            fmt = cls._detect_string_format(val)
            if fmt:
                res["format"] = fmt
            return res
        if isinstance(val, list):
            if not val:
                return {"type": "array", "items": {}}
            item_schemas = [cls._infer_schema(item) for item in val]
            merged = cls._merge_schemas(item_schemas)
            return {"type": "array", "items": merged}
        if isinstance(val, dict):
            props = {k: cls._infer_schema(v) for k, v in val.items()}
            out: dict[str, Any] = {"type": "object", "properties": props}
            if props:
                out["required"] = list(props.keys())
            return out
        return {}

    @staticmethod
    def _detect_string_format(val: str) -> Optional[str]:
        if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", val):
            return "uuid"
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", val):
            return "email"
        if re.fullmatch(r"https?://[^\s]+", val):
            return "uri"
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?", val):
            return "date-time"
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
            return "date"
        return None

    @classmethod
    def _merge_schemas(cls, schemas: list[dict[str, Any]]) -> dict[str, Any]:
        if len(schemas) == 1:
            return schemas[0]
        types = []
        for s in schemas:
            t = s.get("type")
            if isinstance(t, str) and t not in types:
                types.append(t)
        if len(types) == 1 and types[0] == "object":
            all_keys: list[str] = []
            for s in schemas:
                for k in s.get("properties", {}):
                    if k not in all_keys:
                        all_keys.append(k)
            props: dict[str, Any] = {}
            req: list[str] = []
            for k in all_keys:
                sub = [s["properties"][k] for s in schemas if k in s.get("properties", {})]
                props[k] = cls._merge_schemas(sub)
                if len(sub) == len(schemas):
                    req.append(k)
            out: dict[str, Any] = {"type": "object", "properties": props}
            if req:
                out["required"] = req
            return out
        if len(types) == 1:
            return schemas[0]
        if {"integer", "number"}.issubset(set(types)) and len(types) == 2:
            return {"type": "number"}
        return {"type": types} if types else {}

    # ==================== 2. CSV / TSV / JSON / Markdown / SQL 互转 ====================

    @classmethod
    def parse_csv_text(
        cls,
        text: str,
        delimiter: str = ",",
        trim: bool = True,
        dedup: bool = False,
        sort_col: str = "",
    ) -> tuple[list[str], list[dict[str, str]]]:
        """解析 CSV/TSV 文本并返回 (headers, rows)。"""
        clean = (text or "").lstrip("\ufeff").strip()
        if not clean:
            return [], []
        delim = "\t" if delimiter in ("\\t", "tab") else delimiter
        reader = csv.reader(io.StringIO(clean), delimiter=delim)
        raw_rows = list(reader)
        if not raw_rows:
            return [], []

        headers = [h.strip() if trim else h for h in raw_rows[0]]
        rows: list[dict[str, str]] = []
        seen: set[tuple[str, ...]] = set()
        for raw in raw_rows[1:]:
            if not any(cell.strip() for cell in raw):
                continue
            row_dict: dict[str, str] = {}
            for idx, col in enumerate(headers):
                cell = raw[idx] if idx < len(raw) else ""
                row_dict[col] = cell.strip() if trim else cell
            if dedup:
                sig = tuple(row_dict.get(h, "") for h in headers)
                if sig in seen:
                    continue
                seen.add(sig)
            rows.append(row_dict)

        if sort_col and sort_col in headers:
            def _sort_key(r: dict[str, str]):
                v = r.get(sort_col, "")
                try:
                    return (0, float(v), "")
                except ValueError:
                    return (1, 0.0, v.lower())
            rows.sort(key=_sort_key)

        return headers, rows

    @classmethod
    def _parse_markdown_table(cls, text: str, trim: bool = True) -> tuple[list[str], list[dict[str, str]]]:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2:
            raise ValueError("Markdown 表格至少需要表头行和分隔行")

        def _split_row(line: str) -> list[str]:
            if line.startswith("|"):
                line = line[1:]
            if line.endswith("|"):
                line = line[:-1]
            # 处理转义 \|
            cells = re.split(r"(?<!\\)\|", line)
            return [(c.replace("\\|", "|").strip() if trim else c.replace("\\|", "|")) for c in cells]

        headers = _split_row(lines[0])
        start_idx = 2 if re.fullmatch(r"[\s|:\-]+", lines[1]) else 1
        rows: list[dict[str, str]] = []
        for ln in lines[start_idx:]:
            vals = _split_row(ln)
            row = {h: (vals[i] if i < len(vals) else "") for i, h in enumerate(headers)}
            rows.append(row)
        return headers, rows

    @classmethod
    def csv_convert(
        cls,
        text: str,
        source_format: str = "csv",
        target_format: str = "json",
        delimiter: str = ",",
        table_name: str = "my_table",
        trim: bool = True,
        dedup: bool = False,
        sort_col: str = "",
    ) -> str:
        """在 CSV / TSV / JSON / Markdown 表格 / SQL INSERT 之间转换。"""
        src = source_format.lower().strip()
        dst = target_format.lower().strip()

        if src == "tsv":
            headers, rows = cls.parse_csv_text(text, delimiter="\t", trim=trim, dedup=dedup, sort_col=sort_col)
        elif src == "csv":
            headers, rows = cls.parse_csv_text(text, delimiter=delimiter, trim=trim, dedup=dedup, sort_col=sort_col)
        elif src == "markdown":
            headers, rows = cls._parse_markdown_table(text, trim=trim)
        elif src == "json":
            data = json.loads(text)
            if not isinstance(data, list):
                raise ValueError("JSON 源数据必须是对象数组")
            headers = []
            for item in data:
                if isinstance(item, dict):
                    for k in item.keys():
                        ks = str(k)
                        if ks not in headers:
                            headers.append(ks)
            rows = []
            for item in data:
                if isinstance(item, dict):
                    rows.append({
                        h: ("" if item.get(h) is None else str(item.get(h)))
                        for h in headers
                    })
        else:
            raise ValueError(f"不支持的源格式: {source_format}")

        if src in ("markdown", "json") and (dedup or (sort_col and sort_col in headers)):
            # 复用去重与排序
            if dedup:
                seen: set[tuple[str, ...]] = set()
                uniq: list[dict[str, str]] = []
                for r in rows:
                    sig = tuple(r.get(h, "") for h in headers)
                    if sig not in seen:
                        seen.add(sig)
                        uniq.append(r)
                rows = uniq
            if sort_col and sort_col in headers:
                rows.sort(key=lambda r: r.get(sort_col, "").lower())

        if dst == "json":
            return json.dumps(rows, ensure_ascii=False, indent=2)

        if dst in ("csv", "tsv"):
            out_delim = "\t" if dst == "tsv" else (delimiter if delimiter != "\\t" else ",")
            buf = io.StringIO()
            writer = csv.writer(buf, delimiter=out_delim, lineterminator="\n")
            writer.writerow(headers)
            for r in rows:
                writer.writerow([r.get(h, "") for h in headers])
            return buf.getvalue().rstrip("\n")

        if dst == "markdown":
            if not headers:
                return ""
            def _esc(s: str) -> str:
                return s.replace("|", "\\|").replace("\n", " ")
            lines = [
                "| " + " | ".join(_esc(h) for h in headers) + " |",
                "| " + " | ".join("---" for _ in headers) + " |",
            ]
            for r in rows:
                lines.append("| " + " | ".join(_esc(r.get(h, "")) for h in headers) + " |")
            return "\n".join(lines)

        if dst == "sql":
            if not headers:
                return ""
            tbl = re.sub(r"[^A-Za-z0-9_]", "_", table_name or "my_table")
            cols = ", ".join(f"`{h}`" for h in headers)
            stmts: list[str] = []
            for r in rows:
                vals: list[str] = []
                for h in headers:
                    raw_v = r.get(h, "")
                    if raw_v == "":
                        vals.append("NULL")
                    elif re.fullmatch(r"-?\d+(?:\.\d+)?", raw_v):
                        vals.append(raw_v)
                    else:
                        escaped = raw_v.replace("'", "''")
                        vals.append(f"'{escaped}'")
                stmts.append(f"INSERT INTO `{tbl}` ({cols}) VALUES ({', '.join(vals)});")
            return "\n".join(stmts)

        raise ValueError(f"不支持的目标格式: {target_format}")

    # ==================== 3. URL 解析与构造 ====================

    @classmethod
    def parse_url(cls, url: str) -> dict[str, Any]:
        """解析 URL 各组成部分及 Query 参数列表。"""
        raw = (url or "").strip()
        if not raw:
            raise ValueError("URL 不能为空")
        parsed = urlparse(raw)
        params_list = parse_qsl(parsed.query, keep_blank_values=True)
        params = [{"key": k, "value": v} for k, v in params_list]
        params_dict: dict[str, Any] = {}
        for k, v in params_list:
            if k in params_dict:
                cur = params_dict[k]
                if isinstance(cur, list):
                    cur.append(v)
                else:
                    params_dict[k] = [cur, v]
            else:
                params_dict[k] = v

        port: Optional[int] = None
        try:
            port = parsed.port
        except ValueError:
            port = None

        origin = ""
        if parsed.scheme and parsed.netloc:
            host_part = parsed.hostname or ""
            if ":" in host_part:
                host_part = f"[{host_part}]"
            origin = f"{parsed.scheme}://{host_part}" + (f":{port}" if port else "")

        return {
            "scheme": parsed.scheme,
            "username": unquote(parsed.username) if parsed.username else "",
            "password": unquote(parsed.password) if parsed.password else "",
            "hostname": parsed.hostname or "",
            "port": port,
            "path": parsed.path,
            "decoded_path": unquote(parsed.path),
            "query": parsed.query,
            "params": params,
            "params_dict": params_dict,
            "fragment": parsed.fragment,
            "origin": origin,
            "decoded_url": unquote(raw),
        }

    @classmethod
    def build_url(
        cls,
        scheme: str,
        host: str,
        port: str = "",
        path: str = "",
        params: list[tuple[str, str]] | dict[str, Any] | None = None,
        fragment: str = "",
        username: str = "",
        password: str = "",
    ) -> str:
        """由各组件组装标准 URL。"""
        sch = (scheme or "https").strip().rstrip(":/")
        hst = (host or "").strip()
        if not hst:
            raise ValueError("主机名 host 不能为空")

        auth = ""
        if username:
            auth = username + (f":{password}" if password else "") + "@"

        port_str = f":{str(port).strip()}" if str(port or "").strip() else ""
        netloc = f"{auth}{hst}{port_str}"

        norm_path = path.strip()
        if norm_path and not norm_path.startswith("/"):
            norm_path = "/" + norm_path

        query_str = ""
        if isinstance(params, dict):
            pairs: list[tuple[str, str]] = []
            for k, v in params.items():
                if isinstance(v, list):
                    for item in v:
                        pairs.append((str(k), str(item)))
                else:
                    pairs.append((str(k), str(v)))
            query_str = urlencode(pairs)
        elif isinstance(params, list):
            pairs = [(str(k), str(v)) for k, v in params if str(k).strip()]
            query_str = urlencode(pairs)

        return urlunparse((sch, netloc, norm_path, "", query_str, fragment.lstrip("#")))

    # ==================== 4. .env / Properties 工具 ====================

    @classmethod
    def parse_env(cls, text: str) -> dict[str, str]:
        """解析 .env 文件内容为有序字典。"""
        result: dict[str, str] = {}
        for raw_line in (text or "").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue

            if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                val = val[1:-1].replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
            elif len(val) >= 2 and val[0] == "'" and val[-1] == "'":
                val = val[1:-1]
            else:
                # 去除未加引号时的行内注释 ` # comment`
                val = re.sub(r"\s+#.*$", "", val).strip()
            result[key] = val
        return result

    @classmethod
    def parse_properties(cls, text: str) -> dict[str, str]:
        """解析 Java .properties 内容（支持 `#`/`!` 注释与 `\\` 续行）。"""
        lines = (text or "").splitlines()
        merged: list[str] = []
        buf = ""
        for raw in lines:
            if raw.endswith("\\") and not raw.endswith("\\\\"):
                buf += raw[:-1]
                continue
            buf += raw
            merged.append(buf)
            buf = ""
        if buf:
            merged.append(buf)

        result: dict[str, str] = {}
        for line in merged:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("!"):
                continue
            m = re.split(r"(?<!\\)[=:]", stripped, maxsplit=1)
            if len(m) != 2:
                continue
            k = m[0].strip().replace("\\=", "=").replace("\\:", ":")
            v = m[1].strip().replace("\\n", "\n").replace("\\t", "\t")
            v = re.sub(r"\\u([0-9a-fA-F]{4})", lambda um: chr(int(um.group(1), 16)), v)
            if k:
                result[k] = v
        return result

    @classmethod
    def _dump_env(cls, data: dict[str, Any]) -> str:
        lines: list[str] = []
        for k, v in data.items():
            sv = "" if v is None else str(v)
            if any(c in sv for c in (" ", "#", "\n", "\t", '"', "'")):
                escaped = sv.replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
                lines.append(f'{k}="{escaped}"')
            else:
                lines.append(f"{k}={sv}")
        return "\n".join(lines)

    @classmethod
    def _dump_properties(cls, data: dict[str, Any]) -> str:
        lines: list[str] = []
        for k, v in data.items():
            sv = ("" if v is None else str(v)).replace("\n", "\\n").replace("\t", "\\t")
            lines.append(f"{k}={sv}")
        return "\n".join(lines)

    @classmethod
    def env_convert(cls, text: str, source_format: str = "env", target_format: str = "json") -> str:
        """在 .env / .properties / JSON / YAML 之间转换（YAML/JSON 支持扁平展开）。"""
        src = source_format.lower().strip()
        dst = target_format.lower().strip()

        if src == "env":
            data: dict[str, Any] = cls.parse_env(text)
        elif src == "properties":
            data = cls.parse_properties(text)
        elif src == "json":
            loaded = json.loads(text)
            if not isinstance(loaded, dict):
                raise ValueError("JSON 输入必须是对象")
            data = loaded
        elif src == "yaml":
            loaded = yaml.safe_load(text) or {}
            if not isinstance(loaded, dict):
                raise ValueError("YAML 输入必须是映射对象")
            data = loaded
        else:
            raise ValueError(f"不支持的源格式: {source_format}")

        # 若目标为 env/properties 且含嵌套，先做扁平化
        if dst in ("env", "properties") and any(isinstance(v, (dict, list)) for v in data.values()):
            data = cls.json_flatten(json.dumps(data, ensure_ascii=False))

        if dst == "env":
            return cls._dump_env(data)
        if dst == "properties":
            return cls._dump_properties(data)
        if dst == "json":
            return json.dumps(data, ensure_ascii=False, indent=2)
        if dst == "yaml":
            return yaml.safe_dump(data, allow_unicode=True, sort_keys=False).rstrip("\n")
        raise ValueError(f"不支持的目标格式: {target_format}")

    @classmethod
    def env_diff(cls, left_text: str, right_text: str) -> dict[str, Any]:
        """对比两份 .env 的键差异与值变更。"""
        left = cls.parse_env(left_text)
        right = cls.parse_env(right_text)
        l_keys = set(left.keys())
        r_keys = set(right.keys())

        missing_in_right = {k: left[k] for k in sorted(l_keys - r_keys)}
        extra_in_right = {k: right[k] for k in sorted(r_keys - l_keys)}
        changed = [
            {"key": k, "left": left[k], "right": right[k]}
            for k in sorted(l_keys & r_keys)
            if left[k] != right[k]
        ]
        same_count = sum(1 for k in (l_keys & r_keys) if left[k] == right[k])
        return {
            "missing_in_right": missing_in_right,
            "extra_in_right": extra_in_right,
            "changed": changed,
            "same_count": same_count,
        }

    _SECRET_KEY_RE = re.compile(
        r"(KEY|SECRET|TOKEN|PASS|PWD|AUTH|DSN|URI|CREDENTIAL|PRIVATE|SALT|CERT|SIGNATURE)",
        re.IGNORECASE,
    )

    @classmethod
    def env_redact(cls, text: str, mode: str = "mask") -> str:
        """对 .env 进行脱敏掩码或生成 .env.example 模板。"""
        out_lines: list[str] = []
        for raw_line in (text or "").splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#") or "=" not in raw_line:
                out_lines.append(raw_line)
                continue

            prefix_export = ""
            work = raw_line.lstrip()
            if work.startswith("export "):
                prefix_export = "export "
                work = work[7:].lstrip()

            key, val = work.split("=", 1)
            key_clean = key.strip()
            if mode == "template":
                out_lines.append(f"{prefix_export}{key_clean}=")
            else:
                val_clean = val.strip().strip('"').strip("'")
                if cls._SECRET_KEY_RE.search(key_clean) and val_clean:
                    if len(val_clean) <= 4:
                        masked = "****"
                    else:
                        masked = f"{val_clean[:2]}****{val_clean[-2:]}"
                    out_lines.append(f"{prefix_export}{key_clean}={masked}")
                else:
                    out_lines.append(raw_line)
        return "\n".join(out_lines)

    # ==================== 5. 文本批处理与命名风格转换 ====================

    @classmethod
    def process_text(
        cls,
        text: str,
        operations: list[str],
        prefix: str = "",
        suffix: str = "",
        separator: str = ", ",
        quote: str = "",
    ) -> str:
        """按顺序执行文本行处理管道。"""
        current = text or ""
        for op in operations:
            op = op.strip().lower()
            if op == "upper":
                current = current.upper()
                continue
            if op == "lower":
                current = current.lower()
                continue
            if op == "to_lf":
                current = current.replace("\r\n", "\n").replace("\r", "\n")
                continue
            if op == "to_crlf":
                current = current.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
                continue

            lines = current.splitlines()
            if op == "trim_lines":
                lines = [ln.strip() for ln in lines]
            elif op == "remove_empty":
                lines = [ln for ln in lines if ln.strip() != ""]
            elif op == "dedup":
                lines = list(dict.fromkeys(lines))
            elif op == "sort_asc":
                lines = sorted(lines)
            elif op == "sort_desc":
                lines = sorted(lines, reverse=True)
            elif op == "sort_natural":
                lines = sorted(
                    lines,
                    key=lambda s: [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", s)],
                )
            elif op == "sort_length":
                lines = sorted(lines, key=len)
            elif op == "reverse":
                lines = list(reversed(lines))
            elif op == "shuffle":
                lines = list(lines)
                random.shuffle(lines)
            elif op == "add_line_numbers":
                width = len(str(max(1, len(lines))))
                lines = [f"{i:0{width}d}. {ln}" for i, ln in enumerate(lines, start=1)]
            elif op == "add_affix":
                lines = [f"{prefix}{ln}{suffix}" for ln in lines]
            elif op == "join_lines":
                joined = separator.join(f"{quote}{ln}{quote}" for ln in lines if ln != "")
                current = joined
                continue
            else:
                raise ValueError(f"未知文本操作: {op}")
            current = "\n".join(lines)
        return current

    @classmethod
    def _split_identifier_words(cls, s: str) -> list[str]:
        # 在 camelCase / PascalCase 边界插入空格
        s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s.strip())
        s2 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s1)
        tokens = [t for t in re.split(r"[^A-Za-z0-9]+", s2) if t]
        return tokens

    @classmethod
    def convert_case(cls, text: str, style: str) -> str:
        """按行将标识符批量转换为目标命名风格。"""
        st = style.strip().lower()
        out_lines: list[str] = []
        for line in (text or "").splitlines():
            if not line.strip():
                out_lines.append("")
                continue
            words = cls._split_identifier_words(line)
            if not words:
                out_lines.append(line)
                continue
            low = [w.lower() for w in words]
            if st == "camel":
                out_lines.append(low[0] + "".join(w.capitalize() for w in low[1:]))
            elif st == "pascal":
                out_lines.append("".join(w.capitalize() for w in low))
            elif st == "snake":
                out_lines.append("_".join(low))
            elif st == "kebab":
                out_lines.append("-".join(low))
            elif st == "constant":
                out_lines.append("_".join(w.upper() for w in low))
            elif st == "title":
                out_lines.append(" ".join(w.capitalize() for w in low))
            elif st == "dot":
                out_lines.append(".".join(low))
            elif st == "path":
                out_lines.append("/".join(low))
            else:
                raise ValueError(f"不支持的命名风格: {style}")
        return "\n".join(out_lines)

    @classmethod
    def text_stats(cls, text: str) -> dict[str, Any]:
        """统计字符、字节、行数、词数、中文字符数与高频词。"""
        raw = text or ""
        lines = raw.splitlines()
        non_empty = sum(1 for ln in lines if ln.strip())
        cjk = len(re.findall(r"[\u4e00-\u9fff]", raw))
        digits = len(re.findall(r"\d", raw))
        words_list = re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", raw)
        freq: dict[str, int] = {}
        for w in words_list:
            wl = w.lower()
            freq[wl] = freq.get(wl, 0) + 1
        top_words = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        return {
            "chars": len(raw),
            "chars_no_space": len(re.sub(r"\s", "", raw)),
            "bytes_utf8": len(raw.encode("utf-8")),
            "lines": len(lines) if raw else 0,
            "non_empty_lines": non_empty,
            "words": len(words_list),
            "cjk_chars": cjk,
            "digits": digits,
            "top_words": [{"word": w, "count": c} for w, c in top_words],
        }

    # ==================== 6. Mock 测试数据生成 ====================

    MOCK_TEMPLATES: dict[str, dict[str, str]] = {
        "users": {
            "id": "seq",
            "uid": "uuid",
            "name": "name_zh",
            "username": "username",
            "email": "email",
            "phone": "phone_cn",
            "city": "city_zh",
            "active": "bool",
            "created_at": "datetime",
        },
        "orders": {
            "order_id": "uuid",
            "user_id": "int(1000,9999)",
            "amount": "float(9.9,1999.0)",
            "status": "choice(pending|paid|shipped|completed|cancelled)",
            "ip": "ipv4",
            "created_at": "datetime",
        },
        "products": {
            "sku_id": "seq",
            "title": "lorem",
            "price": "price",
            "stock": "int(0,500)",
            "color": "color_hex",
            "merchant": "company_zh",
        },
        "access_logs": {
            "timestamp": "datetime",
            "method": "choice(GET|POST|PUT|DELETE)",
            "status_code": "choice(200|201|400|401|404|500)",
            "latency_ms": "int(5,850)",
            "client_ip": "ipv4",
            "endpoint": "url",
        },
    }

    _SURNAMES_ZH = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华"
    _GIVEN_ZH = "明华伟芳敏静丽强磊军洋勇艳杰娟涛超秀英明轩宇晨子涵欣怡"
    _FIRST_EN = ["Alice", "Bob", "Charlie", "Diana", "Ethan", "Fiona", "Grace", "Henry", "Ivy", "Jack"]
    _LAST_EN = ["Smith", "Johnson", "Brown", "Taylor", "Wilson", "Clark", "Lewis", "Walker", "Hall", "Young"]
    _CITIES_ZH = ["北京", "上海", "广州", "深圳", "杭州", "成都", "武汉", "西安", "南京", "苏州"]
    _COMPANIES_ZH = ["星辰科技", "云帆网络", "极光软件", "数智未来", "青禾信息", "蓝鲸数据", "远景互动", "晨光智能"]
    _LOREM_WORDS = [
        "alpha", "bravo", "cloud", "delta", "edge", "fast", "grid", "hyper", "index",
        "kernel", "logic", "matrix", "nexus", "orbit", "pulse", "quantum", "stream", "vector",
    ]

    @classmethod
    def generate_mock_data(
        cls,
        schema: dict[str, str],
        count: int = 10,
        output_format: str = "json",
        table_name: str = "mock_data",
        seed: Optional[int] = None,
    ) -> str:
        """按字段规则批量生成 Mock 数据，支持 JSON / CSV / SQL INSERT 输出。"""
        if not schema:
            raise ValueError("字段定义 schema 不能为空")
        n = max(1, min(int(count), 2000))
        rng = random.Random(seed)
        rows: list[dict[str, Any]] = []
        for idx in range(1, n + 1):
            row: dict[str, Any] = {}
            for field_name, spec in schema.items():
                row[field_name] = cls._gen_field_value(spec, idx, rng)
            rows.append(row)

        fmt = output_format.lower().strip()
        if fmt == "json":
            return json.dumps(rows, ensure_ascii=False, indent=2)
        if fmt == "csv":
            headers = list(schema.keys())
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(headers)
            for r in rows:
                writer.writerow([r.get(h, "") for h in headers])
            return buf.getvalue().rstrip("\n")
        if fmt == "sql":
            headers = list(schema.keys())
            tbl = re.sub(r"[^A-Za-z0-9_]", "_", table_name or "mock_data")
            cols = ", ".join(f"`{h}`" for h in headers)
            stmts: list[str] = []
            for r in rows:
                vals: list[str] = []
                for h in headers:
                    v = r[h]
                    if v is None:
                        vals.append("NULL")
                    elif isinstance(v, bool):
                        vals.append("TRUE" if v else "FALSE")
                    elif isinstance(v, (int, float)):
                        vals.append(str(v))
                    else:
                        escaped = str(v).replace("'", "''")
                        vals.append(f"'{escaped}'")
                stmts.append(f"INSERT INTO `{tbl}` ({cols}) VALUES ({', '.join(vals)});")
            return "\n".join(stmts)
        raise ValueError(f"不支持的输出格式: {output_format}")

    @classmethod
    def _gen_field_value(cls, spec: str, seq_idx: int, rng: random.Random) -> Any:
        s = (spec or "string").strip()
        low = s.lower()

        if low == "seq":
            return seq_idx
        if low == "uuid":
            return str(uuid.UUID(int=rng.getrandbits(128), version=4))
        if low == "bool":
            return rng.choice([True, False])
        if low == "int":
            return rng.randint(0, 10000)
        m_int = re.fullmatch(r"int\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", low)
        if m_int:
            a, b = int(m_int.group(1)), int(m_int.group(2))
            return rng.randint(min(a, b), max(a, b))
        if low == "float":
            return round(rng.uniform(0.0, 1000.0), 2)
        m_flt = re.fullmatch(r"float\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", low)
        if m_flt:
            a, b = float(m_flt.group(1)), float(m_flt.group(2))
            return round(rng.uniform(min(a, b), max(a, b)), 2)
        if low == "price":
            return round(rng.uniform(1.0, 999.99), 2)
        if low == "name_zh":
            return rng.choice(cls._SURNAMES_ZH) + "".join(rng.choices(cls._GIVEN_ZH, k=rng.choice([1, 2])))
        if low == "name_en":
            return f"{rng.choice(cls._FIRST_EN)} {rng.choice(cls._LAST_EN)}"
        if low == "username":
            return f"{rng.choice(cls._FIRST_EN).lower()}_{rng.randint(10, 999)}"
        if low == "email":
            user = f"{rng.choice(cls._FIRST_EN).lower()}{rng.randint(10, 9999)}"
            dom = rng.choice(["example.com", "mail.test", "dev.local"])
            return f"{user}@{dom}"
        if low == "phone_cn":
            prefix = rng.choice(["138", "139", "150", "158", "186", "188", "199"])
            return prefix + "".join(str(rng.randint(0, 9)) for _ in range(8))
        if low == "ipv4":
            return ".".join(str(rng.randint(1, 254)) for _ in range(4))
        if low == "ipv6":
            return ":".join(f"{rng.randint(0, 0xFFFF):04x}" for _ in range(8))
        if low == "url":
            slug = rng.choice(cls._LOREM_WORDS)
            return f"https://api.example.com/v1/{slug}/{rng.randint(1, 999)}"
        if low == "date":
            base = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=rng.randint(0, 730))
            return base.strftime("%Y-%m-%d")
        if low == "datetime":
            base = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=rng.randint(0, 63072000))
            return base.strftime("%Y-%m-%d %H:%M:%S")
        if low == "timestamp":
            return 1704067200 + rng.randint(0, 63072000)
        if low == "city_zh":
            return rng.choice(cls._CITIES_ZH)
        if low == "company_zh":
            return rng.choice(cls._COMPANIES_ZH)
        if low == "color_hex":
            return f"#{rng.randint(0, 0xFFFFFF):06X}"
        if low == "lorem":
            return " ".join(rng.choices(cls._LOREM_WORDS, k=3))
        m_choice = re.fullmatch(r"choice\((.+)\)", s, flags=re.IGNORECASE)
        if m_choice:
            opts = [o.strip() for o in m_choice.group(1).split("|") if o.strip()]
            return rng.choice(opts) if opts else ""
        return f"{s}_{seq_idx}"
