# -*- coding: utf-8 -*-
"""零新增依赖 HAR (HTTP Archive v1.2) 抓包瀑布流分析、cURL 还原与敏感凭证脱敏导出服务。"""

from __future__ import annotations

import copy
import datetime as dt
import json
import shlex
import urllib.parse
from pathlib import Path
from typing import Any, Optional


_SENSITIVE_HEADER_NAMES = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-csrf-token",
    "api-key",
}

_SENSITIVE_PARAM_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "api_key",
    "apikey",
    "secret",
    "client_secret",
    "password",
    "passwd",
    "pwd",
    "session",
    "sessionid",
    "jwt",
    "auth",
}


def _fmt_bytes(num: float) -> str:
    val = float(max(0.0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


def _parse_iso_ms(ts: str) -> Optional[float]:
    if not ts:
        return None
    try:
        norm = ts.strip()
        if norm.endswith("Z"):
            norm = norm[:-1] + "+00:00"
        return dt.datetime.fromisoformat(norm).timestamp() * 1000.0
    except Exception:
        return None


class HarAnalyzerService:
    """解析浏览器/代理导出的 .har 文件，提供瀑布流耗时分解、慢请求定位、cURL 生成与安全脱敏。"""

    @staticmethod
    def load_har_source(source: str | Path) -> dict[str, Any]:
        if isinstance(source, Path):
            raw_text = source.read_text(encoding="utf-8-sig", errors="replace")
        else:
            s = str(source).strip()
            if not s:
                raise ValueError("HAR 内容为空")
            if not s.startswith("{") and Path(s).is_file():
                raw_text = Path(s).read_text(encoding="utf-8-sig", errors="replace")
            else:
                raw_text = s
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("log"), dict):
            raise ValueError("不是合法的 HAR JSON（缺少顶层 log 对象）")
        return parsed

    @classmethod
    def analyze_har(
        cls,
        source: str | Path | dict[str, Any],
        *,
        slow_threshold_ms: float = 500.0,
    ) -> dict[str, Any]:
        doc = source if isinstance(source, dict) else cls.load_har_source(source)
        log = doc.get("log") or {}
        raw_entries = log.get("entries")
        if not isinstance(raw_entries, list):
            raise ValueError("HAR log.entries 必须是数组")

        start_epochs: list[float] = []
        for item in raw_entries:
            if isinstance(item, dict):
                ep = _parse_iso_ms(str(item.get("startedDateTime") or ""))
                if ep is not None:
                    start_epochs.append(ep)
        min_epoch = min(start_epochs) if start_epochs else 0.0

        entries: list[dict[str, Any]] = []
        domain_counts: dict[str, int] = {}
        total_bytes = 0
        error_count = 0
        slow_count = 0
        max_time_ms = 0.0
        max_end_offset_ms = 0.0

        for idx, item in enumerate(raw_entries):
            if not isinstance(item, dict):
                continue
            req = item.get("request") or {}
            resp = item.get("response") or {}
            content = resp.get("content") or {}
            timings_raw = item.get("timings") or {}

            url = str(req.get("url") or "")
            parsed_url = urllib.parse.urlsplit(url)
            domain = parsed_url.netloc or "(local)"
            path_with_query = (parsed_url.path or "/") + (f"?{parsed_url.query}" if parsed_url.query else "")
            domain_counts[domain] = domain_counts.get(domain, 0) + 1

            method = str(req.get("method") or "GET").upper()
            status = int(resp.get("status") or 0)
            status_text = str(resp.get("statusText") or "")
            mime_type = str(content.get("mimeType") or "").split(";")[0].strip()

            timings: dict[str, float] = {}
            for k in ("blocked", "dns", "connect", "ssl", "send", "wait", "receive"):
                v = timings_raw.get(k)
                try:
                    fv = float(v) if v is not None else 0.0
                except (TypeError, ValueError):
                    fv = 0.0
                timings[k] = round(max(0.0, fv), 2)

            raw_time = item.get("time")
            try:
                time_ms = round(max(0.0, float(raw_time)), 2) if raw_time is not None else 0.0
            except (TypeError, ValueError):
                time_ms = 0.0
            if time_ms <= 0.0:
                time_ms = round(sum(v for k, v in timings.items() if k != "ssl"), 2)

            ep = _parse_iso_ms(str(item.get("startedDateTime") or ""))
            start_offset_ms = round(max(0.0, (ep - min_epoch) if (ep is not None and min_epoch > 0) else 0.0), 2)
            end_offset_ms = round(start_offset_ms + time_ms, 2)
            max_end_offset_ms = max(max_end_offset_ms, end_offset_ms)
            max_time_ms = max(max_time_ms, time_ms)

            # 估算传输体积
            xfer = resp.get("_transferSize")
            if xfer is None or int(xfer) < 0:
                body_sz = int(resp.get("bodySize") or 0)
                cnt_sz = int(content.get("size") or 0)
                xfer = body_sz if body_sz > 0 else max(0, cnt_sz)
            transfer_bytes = max(0, int(xfer))
            total_bytes += transfer_bytes

            is_error = status >= 400 or status == 0
            is_slow = time_ms >= slow_threshold_ms
            if is_error:
                error_count += 1
            if is_slow:
                slow_count += 1

            req_headers = [
                {"name": str(h.get("name") or ""), "value": str(h.get("value") or "")}
                for h in (req.get("headers") or [])
                if isinstance(h, dict) and h.get("name")
            ]
            resp_headers = [
                {"name": str(h.get("name") or ""), "value": str(h.get("value") or "")}
                for h in (resp.get("headers") or [])
                if isinstance(h, dict) and h.get("name")
            ]
            query_params = [
                {"name": str(q.get("name") or ""), "value": str(q.get("value") or "")}
                for q in (req.get("queryString") or [])
                if isinstance(q, dict) and q.get("name")
            ]
            post_data = req.get("postData") or {}
            req_body = str(post_data.get("text") or "")
            req_mime = str(post_data.get("mimeType") or "")

            resp_body = str(content.get("text") or "")
            resp_encoding = str(content.get("encoding") or "")

            entries.append(
                {
                    "index": idx,
                    "method": method,
                    "url": url,
                    "domain": domain,
                    "path": path_with_query,
                    "status": status,
                    "status_text": status_text,
                    "mime_type": mime_type or "-",
                    "started_datetime": str(item.get("startedDateTime") or ""),
                    "server_ip": str(item.get("serverIPAddress") or ""),
                    "start_offset_ms": start_offset_ms,
                    "time_ms": time_ms,
                    "timings": timings,
                    "transfer_bytes": transfer_bytes,
                    "transfer_human": _fmt_bytes(transfer_bytes),
                    "is_error": is_error,
                    "is_slow": is_slow,
                    "request_headers": req_headers,
                    "query_params": query_params,
                    "request_mime": req_mime,
                    "request_body": req_body,
                    "response_headers": resp_headers,
                    "response_body": resp_body,
                    "response_encoding": resp_encoding,
                }
            )

        sorted_domains = [
            {"domain": d, "count": cnt}
            for d, cnt in sorted(domain_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        return {
            "creator": (log.get("creator") or {}).get("name", ""),
            "version": str(log.get("version") or "1.2"),
            "summary": {
                "total_requests": len(entries),
                "total_bytes": total_bytes,
                "total_size_human": _fmt_bytes(total_bytes),
                "error_count": error_count,
                "slow_count": slow_count,
                "max_time_ms": round(max_time_ms, 1),
                "total_span_ms": round(max(max_end_offset_ms, max_time_ms), 1),
            },
            "domains": sorted_domains,
            "entries": entries,
        }

    @staticmethod
    def filter_entries(
        entries: list[dict[str, Any]],
        *,
        status_filter: str = "all",
        domain: str = "",
        keyword: str = "",
    ) -> list[dict[str, Any]]:
        kw = (keyword or "").strip().lower()
        dom = (domain or "").strip()
        sf = (status_filter or "all").strip().lower()

        out: list[dict[str, Any]] = []
        for e in entries:
            if dom and dom != "ALL" and e.get("domain") != dom:
                continue
            st = int(e.get("status") or 0)
            if sf == "slow" and not e.get("is_slow"):
                continue
            if sf == "error" and not e.get("is_error"):
                continue
            if sf == "2xx" and not (200 <= st < 300):
                continue
            if sf == "3xx" and not (300 <= st < 400):
                continue
            if kw:
                hay = f"{e.get('method', '')} {e.get('url', '')} {e.get('mime_type', '')} {st}".lower()
                if kw not in hay:
                    continue
            out.append(e)
        return out

    @staticmethod
    def entry_to_curl(entry: dict[str, Any]) -> str:
        method = str(entry.get("method") or "GET").upper()
        url = str(entry.get("url") or "")
        parts = ["curl", "-X", method, shlex.quote(url)]
        skip_pseudo = {":method", ":path", ":scheme", ":authority", "content-length", "host"}
        for h in entry.get("request_headers") or []:
            name = str(h.get("name") or "")
            val = str(h.get("value") or "")
            if not name or name.lower() in skip_pseudo or name.startswith(":"):
                continue
            parts.extend(["-H", shlex.quote(f"{name}: {val}")])
        body = str(entry.get("request_body") or "")
        if body and method not in ("GET", "HEAD"):
            parts.extend(["--data-raw", shlex.quote(body)])
        return " \\\n  ".join([f"{parts[0]} {parts[1]} {parts[2]} {parts[3]}"] + [f"{parts[i]} {parts[i + 1]}" for i in range(4, len(parts), 2)])

    @staticmethod
    def entry_to_http_handoff(entry: dict[str, Any]) -> dict[str, Any]:
        headers_dict: dict[str, str] = {}
        for h in entry.get("request_headers") or []:
            name = str(h.get("name") or "")
            if name and not name.startswith(":") and name.lower() not in ("content-length", "host"):
                headers_dict[name] = str(h.get("value") or "")
        return {
            "method": str(entry.get("method") or "GET").upper(),
            "url": str(entry.get("url") or ""),
            "headers": headers_dict,
            "body": str(entry.get("request_body") or ""),
        }

    @classmethod
    def sanitize_har(cls, source: str | Path | dict[str, Any]) -> str:
        """脱敏导出 HAR：抹除 Cookie / Authorization / API Key 请求响应头及 URL/表单中的敏感 Token。"""
        doc = copy.deepcopy(source if isinstance(source, dict) else cls.load_har_source(source))
        entries = (doc.get("log") or {}).get("entries") or []

        def _scrub_headers(hdrs: Any) -> None:
            if not isinstance(hdrs, list):
                return
            for h in hdrs:
                if isinstance(h, dict):
                    hname = str(h.get("name") or "").strip().lower()
                    if hname in _SENSITIVE_HEADER_NAMES:
                        h["value"] = "[REDACTED]"

        def _scrub_kv_list(items: Any) -> None:
            if not isinstance(items, list):
                return
            for p in items:
                if isinstance(p, dict):
                    pk = str(p.get("name") or "").strip().lower()
                    if pk in _SENSITIVE_PARAM_KEYS:
                        p["value"] = "[REDACTED]"

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            req = entry.get("request")
            if isinstance(req, dict):
                _scrub_headers(req.get("headers"))
                _scrub_kv_list(req.get("queryString"))
                req["cookies"] = []
                # 同步脱敏 URL 查询串中的敏感键
                raw_url = str(req.get("url") or "")
                if "?" in raw_url:
                    sp = urllib.parse.urlsplit(raw_url)
                    q_pairs = urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
                    redacted_pairs = [
                        (k, "[REDACTED]" if k.lower() in _SENSITIVE_PARAM_KEYS else v)
                        for k, v in q_pairs
                    ]
                    req["url"] = urllib.parse.urlunsplit(
                        (sp.scheme, sp.netloc, sp.path, urllib.parse.urlencode(redacted_pairs), sp.fragment)
                    )
                def _scrub_json(obj: Any) -> Any:
                    if isinstance(obj, dict):
                        return {
                            k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_PARAM_KEYS else _scrub_json(v))
                            for k, v in obj.items()
                        }
                    if isinstance(obj, list):
                        return [_scrub_json(it) for it in obj]
                    return obj

                post = req.get("postData")
                if isinstance(post, dict):
                    _scrub_kv_list(post.get("params"))
                    txt = str(post.get("text") or "").strip()
                    mime = str(post.get("mimeType") or "").lower()
                    if txt.startswith(("{", "[")):
                        try:
                            jobj = json.loads(txt)
                            post["text"] = json.dumps(_scrub_json(jobj), ensure_ascii=False)
                        except Exception:
                            pass
                    elif ("x-www-form-urlencoded" in mime or "=" in txt) and txt:
                        q_pairs = urllib.parse.parse_qsl(txt, keep_blank_values=True)
                        if q_pairs:
                            redacted_pairs = [
                                (k, "[REDACTED]" if k.lower() in _SENSITIVE_PARAM_KEYS else v)
                                for k, v in q_pairs
                            ]
                            post["text"] = urllib.parse.urlencode(redacted_pairs)

            resp = entry.get("response")
            if isinstance(resp, dict):
                _scrub_headers(resp.get("headers"))
                resp["cookies"] = []
                content = resp.get("content")
                if isinstance(content, dict):
                    rtxt = str(content.get("text") or "").strip()
                    if rtxt.startswith(("{", "[")):
                        try:
                            def _scrub_resp_json(obj: Any) -> Any:
                                if isinstance(obj, dict):
                                    return {
                                        k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_PARAM_KEYS else _scrub_resp_json(v))
                                        for k, v in obj.items()
                                    }
                                if isinstance(obj, list):
                                    return [_scrub_resp_json(it) for it in obj]
                                return obj
                            content["text"] = json.dumps(_scrub_resp_json(json.loads(rtxt)), ensure_ascii=False)
                        except Exception:
                            pass

        return json.dumps(doc, ensure_ascii=False, indent=2)
