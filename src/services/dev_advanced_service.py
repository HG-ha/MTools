# -*- coding: utf-8 -*-
"""高阶开发与 AI 工具服务（零新增依赖）：
- LLM Token 估算、费用计算、RAG 智能切片与 Prompt 模板/对比
- 本地 HTTP 反向代理与抓包重放（LocalReverseProxyServer）
- OpenAPI / Swagger 解析、客户端代码生成与本地 Mock Server（OpenApiMockServer）
- HTTP 链路耗时瀑布剖析、安全响应头审计与批量 URL 巡检
"""

from __future__ import annotations

import asyncio
import difflib
import http.server
import json
import math
import re
import shlex
import socket
import ssl
import threading
import time
from datetime import datetime
from typing import Any, Optional
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
import yaml


class DevAdvancedService:
    """AI / HTTP / OpenAPI 高阶开发者纯 Python 工具集合。"""

    # 主流模型上下文与每百万 Token 参考单价（USD）
    MODEL_PROFILES: dict[str, dict[str, Any]] = {
        "gpt-4o": {"name": "GPT-4o", "context": 128_000, "in_per_1m": 2.50, "out_per_1m": 10.00},
        "gpt-4o-mini": {"name": "GPT-4o mini", "context": 128_000, "in_per_1m": 0.15, "out_per_1m": 0.60},
        "claude-3.7-sonnet": {"name": "Claude 3.7 Sonnet", "context": 200_000, "in_per_1m": 3.00, "out_per_1m": 15.00},
        "gemini-2.5-pro": {"name": "Gemini 2.5 Pro", "context": 1_048_576, "in_per_1m": 1.25, "out_per_1m": 10.00},
        "gemini-2.5-flash": {"name": "Gemini 2.5 Flash", "context": 1_048_576, "in_per_1m": 0.15, "out_per_1m": 0.60},
        "deepseek-v3": {"name": "DeepSeek V3", "context": 128_000, "in_per_1m": 0.27, "out_per_1m": 1.10},
        "deepseek-r1": {"name": "DeepSeek R1", "context": 128_000, "in_per_1m": 0.55, "out_per_1m": 2.19},
        "qwen-max": {"name": "Qwen Max", "context": 128_000, "in_per_1m": 0.35, "out_per_1m": 1.40},
    }

    # ------------------------------------------------------------------ #
    # 1. LLM Token 计数 / RAG 切片 / Prompt 模板与 Diff
    # ------------------------------------------------------------------ #

    @classmethod
    def estimate_tokens(cls, text: str, output_ratio: float = 0.5) -> dict[str, Any]:
        """基于 BPE 经验模型离线估算 Token 数、字符统计与多模型参考费用。"""
        if not text:
            return {
                "chars": 0,
                "utf8_bytes": 0,
                "lines": 0,
                "cjk_chars": 0,
                "latin_words": 0,
                "estimated_tokens": 0,
                "models": [],
            }

        cjk_chars = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text))
        latin_words = re.findall(r"[A-Za-z0-9_]+", text)
        punctuation = re.findall(r"[^\sA-Za-z0-9_\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text)
        newlines = text.count("\n")

        # 经验系数：汉字约 0.65~0.85 token（o200k/cl100k 折中），英文词约 1.3 token，标点/符号约 0.85
        latin_tokens = sum(max(1.0, len(w) / 3.8) for w in latin_words)
        est = int(math.ceil(cjk_chars * 0.78 + latin_tokens + len(punctuation) * 0.75 + newlines * 0.5))
        est = max(1, est)

        out_tokens = int(round(est * max(0.0, output_ratio)))
        models = []
        for mid, meta in cls.MODEL_PROFILES.items():
            in_cost = est / 1_000_000 * meta["in_per_1m"]
            out_cost = out_tokens / 1_000_000 * meta["out_per_1m"]
            models.append(
                {
                    "model": mid,
                    "name": meta["name"],
                    "context_window": meta["context"],
                    "context_usage_percent": round(est / meta["context"] * 100, 4),
                    "input_cost_usd": round(in_cost, 6),
                    "est_total_cost_usd": round(in_cost + out_cost, 6),
                }
            )

        return {
            "chars": len(text),
            "utf8_bytes": len(text.encode("utf-8")),
            "lines": len(text.splitlines()),
            "cjk_chars": cjk_chars,
            "latin_words": len(latin_words),
            "estimated_tokens": est,
            "estimated_output_tokens": out_tokens,
            "models": models,
        }

    @classmethod
    def chunk_text_rag(
        cls,
        text: str,
        max_tokens: int = 300,
        overlap_tokens: int = 40,
        strategy: str = "paragraph",
    ) -> dict[str, Any]:
        """按段落 / 句子 / 固定长度对长文本执行带重叠窗口的 RAG 切块。"""
        max_tokens = max(20, min(int(max_tokens), 32000))
        overlap_tokens = max(0, min(int(overlap_tokens), max_tokens // 2))
        raw = (text or "").strip()
        if not raw:
            return {"strategy": strategy, "chunk_count": 0, "chunks": []}

        if strategy == "sentence":
            units = [u.strip() for u in re.split(r"(?<=[。！？.!?;\n])\s*", raw) if u.strip()]
            sep = " "
        elif strategy == "fixed":
            approx_chars = max(40, int(max_tokens * 2.2))
            overlap_chars = max(0, int(overlap_tokens * 2.2))
            step = max(20, approx_chars - overlap_chars)
            chunks = []
            idx = 0
            pos = 0
            while pos < len(raw):
                piece = raw[pos : pos + approx_chars]
                idx += 1
                chunks.append(
                    {
                        "index": idx,
                        "start_char": pos,
                        "end_char": pos + len(piece),
                        "chars": len(piece),
                        "estimated_tokens": cls.estimate_tokens(piece)["estimated_tokens"],
                        "text": piece,
                    }
                )
                if pos + approx_chars >= len(raw):
                    break
                pos += step
            return {"strategy": strategy, "chunk_count": len(chunks), "chunks": chunks}
        else:
            units = [u.strip() for u in re.split(r"\n\s*\n+", raw) if u.strip()]
            sep = "\n\n"

        chunks: list[dict[str, Any]] = []
        buf: list[str] = []
        buf_toks = 0

        def _flush():
            if not buf:
                return
            joined = sep.join(buf)
            chunks.append(
                {
                    "index": len(chunks) + 1,
                    "chars": len(joined),
                    "estimated_tokens": cls.estimate_tokens(joined)["estimated_tokens"],
                    "text": joined,
                }
            )

        for unit in units:
            utoks = cls.estimate_tokens(unit)["estimated_tokens"]
            if buf and buf_toks + utoks > max_tokens:
                _flush()
                # 保留尾部重叠单元
                overlap_buf: list[str] = []
                ov = 0
                for prev in reversed(buf):
                    pt = cls.estimate_tokens(prev)["estimated_tokens"]
                    if ov + pt <= overlap_tokens:
                        overlap_buf.insert(0, prev)
                        ov += pt
                    else:
                        break
                buf = overlap_buf
                buf_toks = ov
            buf.append(unit)
            buf_toks += utoks
        _flush()
        return {"strategy": strategy, "chunk_count": len(chunks), "chunks": chunks}

    @staticmethod
    def render_prompt_template(template: str, variables: dict[str, Any]) -> dict[str, Any]:
        """渲染 `{{var}}` Prompt 模板并报告未提供变量与渲染结果。"""
        placeholders = sorted(set(re.findall(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}", template or "")))
        missing = [k for k in placeholders if k not in variables]

        def _repl(match: re.Match) -> str:
            key = match.group(1)
            return str(variables[key]) if key in variables else match.group(0)

        rendered = re.sub(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}", _repl, template or "")
        return {
            "variables_found": placeholders,
            "missing_variables": missing,
            "rendered": rendered,
            "estimated_tokens": DevAdvancedService.estimate_tokens(rendered)["estimated_tokens"],
        }

    @staticmethod
    def diff_prompts(prompt_a: str, prompt_b: str) -> str:
        """生成两版 Prompt 的 Unified Diff 对比。"""
        diff = difflib.unified_diff(
            (prompt_a or "").splitlines(keepends=True),
            (prompt_b or "").splitlines(keepends=True),
            fromfile="prompt_v1",
            tofile="prompt_v2",
        )
        return "".join(diff) or "(两版 Prompt 完全一致)"

    # ------------------------------------------------------------------ #
    # 2. OpenAPI / Swagger 解析与代码/Mock 生成
    # ------------------------------------------------------------------ #

    @classmethod
    def parse_openapi_spec(cls, raw_text: str) -> dict[str, Any]:
        """解析 OpenAPI 3.x 或 Swagger 2.0 规范（JSON 或 YAML）。"""
        raw = (raw_text or "").strip()
        if not raw:
            raise ValueError("请输入 OpenAPI/Swagger JSON 或 YAML 内容")
        try:
            spec = json.loads(raw)
        except Exception:
            spec = yaml.safe_load(raw)
        if not isinstance(spec, dict) or ("paths" not in spec and "openapi" not in spec and "swagger" not in spec):
            raise ValueError("不是有效的 OpenAPI / Swagger 规范文档（缺少 paths 字段）")

        info = spec.get("info") or {}
        version = spec.get("openapi") or spec.get("swagger") or "unknown"
        servers = []
        if "servers" in spec and isinstance(spec["servers"], list):
            servers = [s.get("url", "") for s in spec["servers"] if isinstance(s, dict)]
        elif spec.get("host"):
            scheme = (spec.get("schemes") or ["https"])[0]
            servers = [f"{scheme}://{spec['host']}{spec.get('basePath', '')}"]

        schemas = (spec.get("components") or {}).get("schemas") or spec.get("definitions") or {}
        endpoints = []
        http_methods = {"get", "post", "put", "delete", "patch", "head", "options"}
        for path_str, path_item in (spec.get("paths") or {}).items():
            if not isinstance(path_item, dict):
                continue
            path_params = path_item.get("parameters") or []
            for method, op in path_item.items():
                if method.lower() not in http_methods or not isinstance(op, dict):
                    continue
                params = list(path_params) + list(op.get("parameters") or [])
                req_schema = None
                rb = op.get("requestBody")
                if isinstance(rb, dict):
                    content = rb.get("content") or {}
                    json_ct = content.get("application/json") or next(iter(content.values()), None)
                    if isinstance(json_ct, dict):
                        req_schema = json_ct.get("schema")
                resp_schema = None
                resp_status = "200"
                responses = op.get("responses") or {}
                for code in ("200", "201", "202", "default"):
                    if code in responses and isinstance(responses[code], dict):
                        resp_status = code if code != "default" else "200"
                        r_obj = responses[code]
                        if "content" in r_obj and isinstance(r_obj["content"], dict):
                            json_ct = r_obj["content"].get("application/json") or next(iter(r_obj["content"].values()), None)
                            if isinstance(json_ct, dict):
                                resp_schema = json_ct.get("schema")
                        elif "schema" in r_obj:
                            resp_schema = r_obj.get("schema")
                        break
                endpoints.append(
                    {
                        "method": method.upper(),
                        "path": path_str,
                        "operation_id": op.get("operationId") or f"{method.lower()}_{re.sub(r'[^a-zA-Z0-9]+', '_', path_str).strip('_')}",
                        "summary": op.get("summary") or op.get("description") or "",
                        "tags": op.get("tags") or [],
                        "parameters": [
                            {
                                "name": p.get("name", ""),
                                "in": p.get("in", "query"),
                                "required": bool(p.get("required", False)),
                            }
                            for p in params
                            if isinstance(p, dict)
                        ],
                        "request_example": cls.synthesize_example_from_schema(req_schema, schemas) if req_schema else None,
                        "response_status": int(resp_status) if str(resp_status).isdigit() else 200,
                        "response_example": cls.synthesize_example_from_schema(resp_schema, schemas)
                        if resp_schema
                        else {"ok": True, "path": path_str},
                    }
                )

        return {
            "spec_version": str(version),
            "title": info.get("title", "Untitled API"),
            "api_version": str(info.get("version", "1.0.0")),
            "description": info.get("description", ""),
            "servers": servers,
            "endpoint_count": len(endpoints),
            "schema_count": len(schemas),
            "endpoints": endpoints,
        }

    @classmethod
    def synthesize_example_from_schema(
        cls,
        schema: Optional[dict[str, Any]],
        all_schemas: dict[str, Any],
        depth: int = 0,
    ) -> Any:
        """根据 JSON Schema / OpenAPI Schema 递归合成逼真 Mock 示例数据。"""
        if not isinstance(schema, dict) or depth > 6:
            return {}
        if "example" in schema:
            return schema["example"]
        if "$ref" in schema:
            ref_name = str(schema["$ref"]).split("/")[-1]
            target = all_schemas.get(ref_name)
            return cls.synthesize_example_from_schema(target, all_schemas, depth + 1)
        if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
            return schema["enum"][0]
        if "allOf" in schema and isinstance(schema["allOf"], list):
            merged: dict[str, Any] = {}
            for sub in schema["allOf"]:
                val = cls.synthesize_example_from_schema(sub, all_schemas, depth + 1)
                if isinstance(val, dict):
                    merged.update(val)
            return merged
        if "oneOf" in schema and isinstance(schema["oneOf"], list) and schema["oneOf"]:
            return cls.synthesize_example_from_schema(schema["oneOf"][0], all_schemas, depth + 1)

        stype = schema.get("type")
        if stype == "object" or "properties" in schema:
            props = schema.get("properties") or {}
            out = {}
            for k, v in props.items():
                out[k] = cls.synthesize_example_from_schema(v, all_schemas, depth + 1)
            return out
        if stype == "array":
            item_schema = schema.get("items") or {"type": "string"}
            return [cls.synthesize_example_from_schema(item_schema, all_schemas, depth + 1)]
        if stype == "integer":
            return int(schema.get("default", 42))
        if stype == "number":
            return float(schema.get("default", 99.5))
        if stype == "boolean":
            return bool(schema.get("default", True))

        fmt = schema.get("format", "")
        if fmt == "date-time":
            return "2026-12-04T08:00:00Z"
        if fmt == "date":
            return "2026-12-04"
        if fmt == "email":
            return "user@example.com"
        if fmt == "uuid":
            return "550e8400-e29b-41d4-a716-446655440000"
        if fmt == "uri":
            return "https://example.com/resource"
        return str(schema.get("default", "sample_string"))

    @classmethod
    def generate_openapi_client(cls, raw_text: str, language: str = "typescript") -> str:
        """从 OpenAPI 规范生成 TypeScript (fetch) 或 Python (httpx) 客户端代码。"""
        parsed = cls.parse_openapi_spec(raw_text)
        base_url = parsed["servers"][0] if parsed["servers"] else "http://127.0.0.1:8000"
        lang = (language or "typescript").lower()

        if lang == "python":
            lines = [
                f'"""Auto-generated httpx client for {parsed["title"]} ({parsed["api_version"]})."""',
                "from typing import Any, Optional",
                "import httpx",
                "",
                "class ApiClient:",
                f'    def __init__(self, base_url: str = "{base_url}", timeout: float = 15.0) -> None:',
                '        self.base_url = base_url.rstrip("/")',
                "        self.client = httpx.Client(base_url=self.base_url, timeout=timeout)",
                "",
            ]
            for ep in parsed["endpoints"]:
                fn = re.sub(r"[^a-zA-Z0-9_]", "_", ep["operation_id"]).lower()
                path_vars = re.findall(r"\{([^}]+)\}", ep["path"])
                args = [f"{v}: str" for v in path_vars]
                if ep["method"] in ("POST", "PUT", "PATCH"):
                    args.append("payload: Optional[dict[str, Any]] = None")
                args.append("params: Optional[dict[str, Any]] = None")
                arg_str = ", ".join(["self", *args])
                url_expr = f'f"{ep["path"]}"' if path_vars else f'"{ep["path"]}"'
                lines.append(f"    def {fn}({arg_str}) -> Any:")
                if ep["summary"]:
                    lines.append(f'        """{ep["summary"]}"""')
                if ep["method"] in ("POST", "PUT", "PATCH"):
                    lines.append(f'        resp = self.client.request("{ep["method"]}", {url_expr}, json=payload, params=params)')
                else:
                    lines.append(f'        resp = self.client.request("{ep["method"]}", {url_expr}, params=params)')
                lines.append("        resp.raise_for_status()")
                lines.append("        return resp.json()")
                lines.append("")
            return "\n".join(lines)

        # TypeScript fetch client
        lines = [
            f"// Auto-generated fetch client for {parsed['title']} ({parsed['api_version']})",
            f'export const BASE_URL = "{base_url}";',
            "",
        ]
        for ep in parsed["endpoints"]:
            fn = re.sub(r"[^a-zA-Z0-9_]", "_", ep["operation_id"])
            path_vars = re.findall(r"\{([^}]+)\}", ep["path"])
            args = [f"{v}: string" for v in path_vars]
            if ep["method"] in ("POST", "PUT", "PATCH"):
                args.append("body?: Record<string, unknown>")
            ts_path = re.sub(r"\{([^}]+)\}", r"${encodeURIComponent(\1)}", ep["path"])
            lines.append(f"export async function {fn}({', '.join(args)}): Promise<any> {{")
            if ep["method"] in ("POST", "PUT", "PATCH"):
                lines.append(f'  const res = await fetch(`${{BASE_URL}}{ts_path}`, {{')
                lines.append(f'    method: "{ep["method"]}",')
                lines.append('    headers: { "Content-Type": "application/json" },')
                lines.append("    body: body ? JSON.stringify(body) : undefined,")
                lines.append("  });")
            else:
                lines.append(f'  const res = await fetch(`${{BASE_URL}}{ts_path}`, {{ method: "{ep["method"]}" }});')
            lines.append('  if (!res.ok) throw new Error(`HTTP ${res.status}`);')
            lines.append("  return res.json();")
            lines.append("}")
            lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------ #
    # 3. HTTP 链路耗时瀑布剖析、安全头审计与批量巡检
    # ------------------------------------------------------------------ #

    @staticmethod
    def probe_http_timing(url: str, timeout: float = 10.0) -> dict[str, Any]:
        """分解单次 HTTP/HTTPS 请求的 DNS / TCP / TLS / TTFB / 下载各阶段耗时（ms）。"""
        target = (url or "").strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        parsed = urlparse(target)
        host = parsed.hostname
        if not host:
            raise ValueError("无效的 URL")
        is_https = parsed.scheme == "https"
        port = parsed.port or (443 if is_https else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        t0 = time.perf_counter()
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        t_dns = time.perf_counter()
        ip = infos[0][4][0]

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        t_tcp = time.perf_counter()
        tls_version = None
        tls_cipher = None
        sock = raw_sock
        if is_https:
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            tls_version = sock.version()
            cipher = sock.cipher()
            tls_cipher = cipher[0] if cipher else None
        t_tls = time.perf_counter()

        try:
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"User-Agent: MTools-Probe/1.0\r\n"
                f"Accept: */*\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8")
            sock.sendall(req)
            first = sock.recv(4096)
            t_ttfb = time.perf_counter()
            chunks = [first]
            total_bytes = len(first)
            while total_bytes < 2 * 1024 * 1024:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                chunks.append(chunk)
                total_bytes += len(chunk)
            t_done = time.perf_counter()
        finally:
            try:
                sock.close()
            except Exception:
                pass

        raw_resp = b"".join(chunks)
        head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
        head_lines = head_bytes.decode("iso-8859-1", errors="replace").splitlines()
        status_line = head_lines[0] if head_lines else ""
        status_code = 0
        m = re.search(r"\s(\d{3})\b", status_line)
        if m:
            status_code = int(m.group(1))
        headers: dict[str, str] = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()

        return {
            "url": target,
            "ip": ip,
            "port": port,
            "status_code": status_code,
            "tls_version": tls_version,
            "tls_cipher": tls_cipher,
            "response_bytes": len(body_bytes),
            "timings_ms": {
                "dns": round((t_dns - t0) * 1000, 2),
                "tcp": round((t_tcp - t_dns) * 1000, 2),
                "tls": round((t_tls - t_tcp) * 1000, 2) if is_https else 0.0,
                "ttfb": round((t_ttfb - t_tls) * 1000, 2),
                "download": round((t_done - t_ttfb) * 1000, 2),
                "total": round((t_done - t0) * 1000, 2),
            },
            "headers": headers,
        }

    @classmethod
    def audit_security_headers(cls, url: str, timeout: float = 10.0) -> dict[str, Any]:
        """审计目标站点 HTTP 安全响应头并给出 A+ ~ F 评级与修复建议。"""
        target = (url or "").strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        with httpx.Client(follow_redirects=True, timeout=timeout) as client:
            resp = client.get(target)
        headers_lower = {k.lower(): v for k, v in resp.headers.items()}

        checks = [
            ("strict-transport-security", "HSTS 强制 HTTPS", 20, "添加 Strict-Transport-Security: max-age=31536000; includeSubDomains"),
            ("content-security-policy", "CSP 内容安全策略", 25, "配置 Content-Security-Policy 限制脚本与资源来源"),
            ("x-content-type-options", "禁止 MIME 嗅探", 15, "添加 X-Content-Type-Options: nosniff"),
            ("x-frame-options", "防点击劫持 (XFO)", 15, "添加 X-Frame-Options: DENY 或 SAMEORIGIN"),
            ("referrer-policy", "Referrer 隐私策略", 10, "添加 Referrer-Policy: strict-origin-when-cross-origin"),
            ("permissions-policy", "浏览器权限策略", 10, "添加 Permissions-Policy 限制摄像头/麦克风/地理位置"),
        ]

        score = 5  # 基础分
        items = []
        for key, label, weight, advice in checks:
            present = key in headers_lower
            if present:
                score += weight
            items.append(
                {
                    "header": key,
                    "label": label,
                    "present": present,
                    "value": headers_lower.get(key, ""),
                    "advice": "" if present else advice,
                }
            )

        warnings = []
        if "server" in headers_lower:
            warnings.append(f"暴露 Server 指纹头: {headers_lower['server']}")
        if "x-powered-by" in headers_lower:
            warnings.append(f"暴露 X-Powered-By 技术栈: {headers_lower['x-powered-by']}")
        if headers_lower.get("access-control-allow-origin") == "*":
            warnings.append("CORS 允许任意源 (*)，若含认证接口需收敛域名白名单")

        score = max(0, min(100, score - len(warnings) * 5))
        grade = "A+" if score >= 95 else "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "F"

        return {
            "url": str(resp.url),
            "status_code": resp.status_code,
            "score": score,
            "grade": grade,
            "checks": items,
            "warnings": warnings,
        }

    @staticmethod
    async def batch_check_urls_async(urls: list[str], timeout: float = 6.0) -> list[dict[str, Any]]:
        """并发巡检多个 URL 的连通性、状态码与响应时间。"""
        clean_urls = [u.strip() for u in urls if u.strip()]
        if not clean_urls:
            return []

        async def _check(client: httpx.AsyncClient, raw_u: str) -> dict[str, Any]:
            u = raw_u if raw_u.startswith(("http://", "https://")) else "https://" + raw_u
            t0 = time.perf_counter()
            try:
                r = await client.get(u)
                return {
                    "url": u,
                    "ok": 200 <= r.status_code < 400,
                    "status_code": r.status_code,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "final_url": str(r.url),
                    "error": "",
                }
            except Exception as exc:
                return {
                    "url": u,
                    "ok": False,
                    "status_code": 0,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "final_url": "",
                    "error": str(exc),
                }

        async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
            return list(await asyncio.gather(*(_check(client, u) for u in clean_urls[:50])))


class LocalReverseProxyServer:
    """本地 HTTP 反向代理与抓包重放服务器（转发到真实上游并记录完整请求/响应）。"""

    def __init__(self) -> None:
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._seq: int = 0
        self._target_base: str = "https://httpbin.org"
        self.on_event: Optional[Any] = None
        self.port: int = 0

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def start(self, target_base: str, host: str = "127.0.0.1", port: int = 8888) -> dict[str, Any]:
        self.stop()
        target = (target_base or "").strip().rstrip("/")
        if not target.startswith(("http://", "https://")):
            raise ValueError("上游目标地址必须以 http:// 或 https:// 开头")
        self._target_base = target
        owner = self

        class _ProxyHandler(http.server.BaseHTTPRequestHandler):
            def _proxy(self):
                t0 = time.perf_counter()
                raw_cl = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_cl) if raw_cl not in (None, "") else 0
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return
                max_body = 10 * 1024 * 1024
                if length < 0 or length > max_body:
                    self.send_response(413 if length > max_body else 400)
                    self.end_headers()
                    return
                req_path = self.path or "/"
                if not req_path.startswith("/") or req_path.startswith("//"):
                    self.send_response(400)
                    self.end_headers()
                    return
                base_netloc = urlparse(owner._target_base).netloc
                upstream_url = f"{owner._target_base}{req_path}"
                if urlparse(upstream_url).netloc != base_netloc:
                    self.send_response(400)
                    self.end_headers()
                    return
                req_body = self.rfile.read(length) if length > 0 else b""

                fwd_headers = {}
                for k, v in self.headers.items():
                    if k.lower() not in ("host", "content-length", "connection", "accept-encoding"):
                        fwd_headers[k] = v

                status = 502
                resp_headers: dict[str, str] = {}
                resp_body = b""
                err_msg = ""
                try:
                    with httpx.Client(follow_redirects=False, timeout=20.0) as client:
                        resp = client.request(
                            self.command,
                            upstream_url,
                            headers=fwd_headers,
                            content=req_body if req_body else None,
                        )
                        status = resp.status_code
                        resp_body = resp.content
                        for rk, rv in resp.headers.items():
                            if rk.lower() not in ("transfer-encoding", "content-encoding", "connection", "content-length"):
                                resp_headers[rk] = rv
                except Exception as exc:
                    err_msg = str(exc)
                    resp_body = json.dumps({"proxy_error": err_msg}, ensure_ascii=False).encode("utf-8")
                    resp_headers = {"Content-Type": "application/json; charset=utf-8"}

                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                self.send_response(status)
                for rk, rv in resp_headers.items():
                    self.send_header(rk, rv)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

                curl_parts = [f"curl -X {shlex.quote(self.command)} {shlex.quote(upstream_url)}"]
                for hk, hv in fwd_headers.items():
                    curl_parts.append(f"-H {shlex.quote(f'{hk}: {hv}')}")
                if req_body:
                    body_txt = req_body.decode("utf-8", errors="replace")[:1000]
                    curl_parts.append(f"-d {shlex.quote(body_txt)}")

                with owner._lock:
                    owner._seq += 1
                    rec_id = owner._seq
                rec = {
                    "id": rec_id,
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "method": self.command,
                    "path": req_path,
                    "upstream_url": upstream_url,
                    "status_code": status,
                    "elapsed_ms": elapsed_ms,
                    "request_headers": dict(fwd_headers),
                    "request_body": req_body.decode("utf-8", errors="replace")[:20_000],
                    "response_headers": resp_headers,
                    "response_body": resp_body.decode("utf-8", errors="replace")[:40_000],
                    "curl": " ".join(curl_parts),
                    "error": err_msg,
                }
                with owner._lock:
                    owner._records.insert(0, rec)
                    del owner._records[200:]
                cb = owner.on_event
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

            def do_GET(self): self._proxy()
            def do_POST(self): self._proxy()
            def do_PUT(self): self._proxy()
            def do_DELETE(self): self._proxy()
            def do_PATCH(self): self._proxy()
            def do_OPTIONS(self): self._proxy()
            def do_HEAD(self): self._proxy()
            def log_message(self, format, *args): pass

        self._server = http.server.ThreadingHTTPServer((host, int(port)), _ProxyHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"rev_proxy:{id(self)}", self.stop)
        return {
            "proxy_url": f"http://127.0.0.1:{self.port}",
            "target_base": self._target_base,
            "port": self.port,
        }

    def get_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._records)

    def clear_records(self) -> None:
        with self._lock:
            self._records.clear()

    @staticmethod
    def replay_record(rec: dict[str, Any]) -> dict[str, Any]:
        """重放一条抓包记录并返回最新响应。"""
        t0 = time.perf_counter()
        body = rec.get("request_body") or ""
        with httpx.Client(follow_redirects=False, timeout=20.0) as client:
            resp = client.request(
                rec["method"],
                rec["upstream_url"],
                headers=rec.get("request_headers") or {},
                content=body.encode("utf-8") if body else None,
            )
        return {
            "status_code": resp.status_code,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "headers": dict(resp.headers),
            "body": resp.text[:40_000],
        }

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"rev_proxy:{id(self)}")
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
            self.port = 0


class OpenApiMockServer:
    """根据 OpenAPI 规范自动响应各路由 Mock JSON 的本地 HTTP 服务（支持热重载与实时访问日志）。"""

    def __init__(self) -> None:
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._routes: list[tuple[str, re.Pattern[str], int, Any]] = []
        self._access_logs: list[dict[str, Any]] = []
        self.on_event: Optional[Any] = None
        self.port: int = 0

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def get_access_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._access_logs)

    def clear_access_logs(self) -> None:
        with self._lock:
            self._access_logs.clear()

    def reload_routes(self, raw_spec: str) -> int:
        parsed = DevAdvancedService.parse_openapi_spec(raw_spec)
        routes = []
        for ep in parsed["endpoints"]:
            parts = re.split(r"(\{[^}]+\})", ep["path"])
            pattern_str = "^" + "".join(
                r"[^/]+" if (p.startswith("{") and p.endswith("}")) else re.escape(p)
                for p in parts
            ) + "$"
            routes.append((ep["method"], re.compile(pattern_str), ep["response_status"], ep["response_example"]))
        with self._lock:
            self._routes = routes
        return len(routes)

    def start(self, raw_spec: str, host: str = "127.0.0.1", port: int = 0) -> dict[str, Any]:
        self.stop()
        parsed = DevAdvancedService.parse_openapi_spec(raw_spec)
        route_cnt = self.reload_routes(raw_spec)
        owner = self

        class _MockHandler(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                req_path = urlparse(self.path).path
                if self.command == "OPTIONS":
                    self.send_response(204)
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "*")
                    self.send_header("Access-Control-Allow-Headers", "*")
                    self.end_headers()
                    return

                matched = None
                with owner._lock:
                    cur_routes = list(owner._routes)
                for m, pat, status, example in cur_routes:
                    if m == self.command and pat.match(req_path):
                        matched = (status, example)
                        break

                if matched is None:
                    status, payload = 404, {"error": "No matching OpenAPI route", "method": self.command, "path": req_path}
                else:
                    status, payload = matched

                body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                with owner._lock:
                    owner._access_logs.insert(0, {
                        "time": time.strftime("%H:%M:%S"),
                        "client_ip": self.client_address[0] if self.client_address else "",
                        "method": self.command,
                        "path": req_path,
                        "status": status,
                    })
                    del owner._access_logs[150:]
                cb = owner.on_event
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

            def do_GET(self): self._handle()
            def do_POST(self): self._handle()
            def do_PUT(self): self._handle()
            def do_DELETE(self): self._handle()
            def do_PATCH(self): self._handle()
            def do_OPTIONS(self): self._handle()
            def log_message(self, format, *args): pass

        http.server.ThreadingHTTPServer.allow_reuse_address = True
        self._server = http.server.ThreadingHTTPServer((host, int(port)), _MockHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"openapi_mock:{id(self)}", self.stop)
        return {
            "url": f"http://127.0.0.1:{self.port}",
            "port": self.port,
            "route_count": route_cnt,
            "title": parsed["title"],
        }

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"openapi_mock:{id(self)}")
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
            self.port = 0
