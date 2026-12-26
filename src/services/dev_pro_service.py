# -*- coding: utf-8 -*-
"""零依赖进阶开发服务：SQLite 沙盒、局域网静态服务器、Webhook 抓包、HTTP 压测、TOTP/2FA。"""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import http.server
import io
import json
import secrets
import socket
import sqlite3
import struct
import threading
import time
from collections import deque
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import httpx
import qrcode


class LocalStaticServer:
    """线程安全的本地/局域网静态 HTTP 文件服务器（基于标准库 http.server）。"""

    def __init__(self) -> None:
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._access_logs: deque[dict[str, Any]] = deque(maxlen=200)
        self.on_event: Optional[Any] = None
        self.root_dir: Optional[Path] = None
        self.port: int = 0
        self.cors: bool = False

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def get_access_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._access_logs)

    def clear_access_logs(self) -> None:
        with self._lock:
            self._access_logs.clear()

    def start(self, directory: Path, host: str = "127.0.0.1", port: int = 0, cors: bool = False) -> dict[str, Any]:
        self.stop()
        root = Path(directory).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise ValueError(f"目录不存在: {root}")

        bind_host = (host or "127.0.0.1").strip()
        enable_cors = bool(cors)
        parent = self

        class _CorsHandler(http.server.SimpleHTTPRequestHandler):
            def _is_within_root(self, candidate: str) -> bool:
                try:
                    real = Path(candidate).resolve()
                    return real == root or root in real.parents
                except Exception:
                    return False

            def send_head(self):
                target = self.translate_path(self.path)
                if not self._is_within_root(target):
                    self.send_error(403, "Forbidden")
                    return None
                return super().send_head()

            def end_headers(self) -> None:
                if enable_cors:
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "*")
                super().end_headers()

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.end_headers()

            def log_request(self, code: Any = "-", size: Any = "-") -> None:
                code_val = int(code.value) if hasattr(code, "value") else (int(code) if str(code).isdigit() else 200)
                with parent._lock:
                    parent._access_logs.appendleft({
                        "time": datetime.now().strftime("%H:%M:%S"),
                        "client_ip": self.client_address[0] if self.client_address else "",
                        "method": getattr(self, "command", "GET") or "GET",
                        "path": getattr(self, "path", "/") or "/",
                        "status": code_val,
                    })
                cb = parent.on_event
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        handler = partial(_CorsHandler, directory=str(root))
        http.server.ThreadingHTTPServer.allow_reuse_address = True
        srv = http.server.ThreadingHTTPServer((bind_host, int(port)), handler)
        actual_port = int(srv.server_address[1])
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        self._server = srv
        self._thread = t
        self.root_dir = root
        self.port = actual_port
        self.cors = enable_cors
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"static_srv:{id(self)}", self.stop)

        is_local_only = bind_host in ("127.0.0.1", "localhost", "::1")
        lan_ip = DevProService.get_lan_ip()
        return {
            "running": True,
            "root_dir": str(root),
            "host": bind_host,
            "lan_exposed": not is_local_only,
            "port": actual_port,
            "local_url": f"http://127.0.0.1:{actual_port}/",
            "lan_url": f"http://{lan_ip}:{actual_port}/" if not is_local_only else f"http://127.0.0.1:{actual_port}/",
            "cors": enable_cors,
        }

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"static_srv:{id(self)}")
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
        self._server = None
        self._thread = None


class WebhookCaptureServer:
    """本地临时 HTTP Webhook 抓包与自定义 Mock 响应服务器。"""

    def __init__(self, max_records: int = 200) -> None:
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._records: deque[dict[str, Any]] = deque(maxlen=max_records)
        self._seq: int = 0
        self.on_event: Optional[Any] = None
        self.port: int = 0
        self.mock_status: int = 200
        self.mock_content_type: str = "application/json; charset=utf-8"
        self.mock_body: str = '{"ok": true, "captured": true}'

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def set_mock_response(self, status_code: int = 200, body: str = '{"ok": true}', content_type: str = "application/json; charset=utf-8") -> None:
        with self._lock:
            self.mock_status = max(100, min(int(status_code), 599))
            self.mock_body = body
            self.mock_content_type = content_type

    def get_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._records)

    def clear_records(self) -> None:
        with self._lock:
            self._records.clear()

    def start(self, host: str = "127.0.0.1", port: int = 0) -> dict[str, Any]:
        self.stop()
        parent = self

        class _CaptureHandler(http.server.BaseHTTPRequestHandler):
            def _handle_any(self) -> None:
                raw_cl = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_cl) if raw_cl not in (None, "") else 0
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return
                max_body = 2 * 1024 * 1024
                if length < 0 or length > max_body:
                    self.send_response(413 if length > max_body else 400)
                    self.end_headers()
                    return
                raw_body = self.rfile.read(length) if length > 0 else b""
                parsed = urlparse(self.path)
                with parent._lock:
                    parent._seq += 1
                    rec = {
                        "id": parent._seq,
                        "time": datetime.now().strftime("%H:%M:%S.%f")[:-3],
                        "method": self.command,
                        "path": parsed.path,
                        "query": parse_qs(parsed.query, keep_blank_values=True),
                        "headers": dict(self.headers.items()),
                        "body": raw_body.decode("utf-8", errors="replace"),
                        "client_ip": self.client_address[0] if self.client_address else "",
                        "size_bytes": len(raw_body),
                    }
                    parent._records.appendleft(rec)
                    status = parent.mock_status
                    ctype = parent.mock_content_type
                    resp_bytes = parent.mock_body.encode("utf-8")

                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(resp_bytes)
                cb = parent.on_event
                if callable(cb):
                    try:
                        cb()
                    except Exception:
                        pass

            def do_GET(self) -> None:
                self._handle_any()

            def do_POST(self) -> None:
                self._handle_any()

            def do_PUT(self) -> None:
                self._handle_any()

            def do_PATCH(self) -> None:
                self._handle_any()

            def do_DELETE(self) -> None:
                self._handle_any()

            def do_OPTIONS(self) -> None:
                self._handle_any()

            def do_HEAD(self) -> None:
                self._handle_any()

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        bind_host = (host or "127.0.0.1").strip()
        http.server.ThreadingHTTPServer.allow_reuse_address = True
        srv = http.server.ThreadingHTTPServer((bind_host, int(port)), _CaptureHandler)
        actual_port = int(srv.server_address[1])
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self._server = srv
        self._thread = t
        self.port = actual_port
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"webhook_srv:{id(self)}", self.stop)
        is_local_only = bind_host in ("127.0.0.1", "localhost", "::1")
        return {
            "running": True,
            "host": bind_host,
            "lan_exposed": not is_local_only,
            "url": f"http://{bind_host}:{actual_port}/webhook",
            "lan_url": f"http://{DevProService.get_lan_ip()}:{actual_port}/webhook" if not is_local_only else f"http://127.0.0.1:{actual_port}/webhook",
            "port": actual_port,
        }

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"webhook_srv:{id(self)}")
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
        self._server = None
        self._thread = None


class DevProService:
    """SQLite / 局域网 / HTTP 压测 / TOTP-2FA 综合服务。"""

    @staticmethod
    def get_lan_ip() -> str:
        """获取本机局域网 IPv4 地址，无网络时回退 127.0.0.1。"""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return "127.0.0.1"

    @staticmethod
    def qr_base64(text: str) -> str:
        """将任意文本渲染为 PNG 二维码的 Base64 字符串（供 Flet Image 显示）。"""
        qr = qrcode.QRCode(box_size=6, border=2)
        qr.add_data(text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    # ==================== 1. SQLite 浏览器与沙盒 ====================

    @classmethod
    def sqlite_create_sample(cls, db_path: Path) -> Path:
        """在指定路径创建一份演示用 SQLite 数据库。"""
        p = Path(db_path).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(p)) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE,
                    role TEXT DEFAULT 'member',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER REFERENCES users(id),
                    title TEXT NOT NULL,
                    done INTEGER DEFAULT 0
                );
                """
            )
            if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                conn.executemany(
                    "INSERT INTO users(name, email, role) VALUES (?, ?, ?)",
                    [
                        ("Alice", "alice@example.com", "admin"),
                        ("Bob", "bob@example.com", "dev"),
                        ("Charlie", "charlie@example.com", "qa"),
                    ],
                )
                conn.executemany(
                    "INSERT INTO tasks(user_id, title, done) VALUES (?, ?, ?)",
                    [(1, "搭建 MCP 服务", 1), (2, "编写单元测试", 1), (3, "桌面端验收", 0)],
                )
        return p

    @classmethod
    def sqlite_inspect(cls, db_path: Path) -> dict[str, Any]:
        """读取 SQLite 数据库的全部表、列定义、索引与行数统计。"""
        p = Path(db_path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"数据库文件不存在: {p}")
        uri = f"{p.as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            cur = conn.cursor()
            tables_raw = cur.execute(
                "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            tables: list[dict[str, Any]] = []
            for name, obj_type, ddl in tables_raw:
                safe_name = name.replace('"', '""')
                cols = [
                    {
                        "cid": c[0],
                        "name": c[1],
                        "type": c[2],
                        "notnull": bool(c[3]),
                        "default": c[4],
                        "pk": bool(c[5]),
                    }
                    for c in cur.execute(f'PRAGMA table_info("{safe_name}")').fetchall()
                ]
                try:
                    row_count = int(cur.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0])
                except Exception:
                    row_count = -1
                tables.append({
                    "name": name,
                    "type": obj_type,
                    "row_count": row_count,
                    "columns": cols,
                    "ddl": ddl or "",
                })
            indexes = [
                {"name": r[0], "table": r[1], "sql": r[2] or ""}
                for r in cur.execute(
                    "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
        return {
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "table_count": len(tables),
            "tables": tables,
            "indexes": indexes,
        }

    @classmethod
    def sqlite_query(
        cls,
        db_path: Path,
        sql: str,
        limit: int = 200,
        read_only: bool = True,
    ) -> dict[str, Any]:
        """执行 SQL 查询并返回列名、行数据、耗时与影响行数。"""
        p = Path(db_path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"数据库文件不存在: {p}")
        stmt = (sql or "").strip()
        if not stmt:
            raise ValueError("SQL 语句不能为空")

        t0 = time.perf_counter()
        if read_only:
            conn = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True)
        else:
            conn = sqlite3.connect(str(p))

        try:
            cur = conn.cursor()
            cur.execute(stmt)
            if cur.description:
                columns = [d[0] for d in cur.description]
                rows_raw = cur.fetchmany(max(1, min(int(limit), 5000)))
                rows = [
                    [v.hex() if isinstance(v, bytes) else v for v in r]
                    for r in rows_raw
                ]
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return {
                    "columns": columns,
                    "rows": rows,
                    "row_count": len(rows),
                    "elapsed_ms": elapsed_ms,
                }
            if not read_only:
                conn.commit()
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "columns": [],
                "rows": [],
                "row_count": 0,
                "affected_rows": cur.rowcount,
                "elapsed_ms": elapsed_ms,
            }
        finally:
            conn.close()

    @classmethod
    def sqlite_export_table(cls, db_path: Path, table: str, fmt: str = "json", limit: int = 2000) -> str:
        """导出指定数据表为 JSON / CSV / SQL INSERT。"""
        safe_tbl = table.replace('"', '""')
        res = cls.sqlite_query(db_path, f'SELECT * FROM "{safe_tbl}" LIMIT {int(limit)}', limit=limit, read_only=True)
        cols, rows = res["columns"], res["rows"]
        f = fmt.strip().lower()
        if f == "json":
            objs = [{cols[i]: r[i] for i in range(len(cols))} for r in rows]
            return json.dumps(objs, ensure_ascii=False, indent=2)
        if f == "csv":
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(cols)
            w.writerows(rows)
            return buf.getvalue().rstrip("\n")
        if f == "sql":
            col_list = ", ".join(f'"{c}"' for c in cols)
            stmts = []
            for r in rows:
                vals = []
                for v in r:
                    if v is None:
                        vals.append("NULL")
                    elif isinstance(v, (int, float)):
                        vals.append(str(v))
                    else:
                        vals.append("'" + str(v).replace("'", "''") + "'")
                stmts.append(f'INSERT INTO "{safe_tbl}" ({col_list}) VALUES ({", ".join(vals)});')
            return "\n".join(stmts)
        raise ValueError(f"不支持的导出格式: {fmt}")

    # ==================== 2. HTTP 压测与延迟百分位统计 ====================

    @classmethod
    async def http_benchmark_async(
        cls,
        url: str,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        body: Optional[str] = None,
        total_requests: int = 20,
        concurrency: int = 5,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """异步并发 HTTP 压测，返回 QPS、P50/P90/P95/P99 延迟与状态码分布。"""
        target = (url or "").strip()
        if not target:
            raise ValueError("URL 不能为空")
        total = max(1, min(int(total_requests), 1000))
        conc = max(1, min(int(concurrency), min(100, total)))
        sem = asyncio.Semaphore(conc)

        latencies: list[float] = []
        status_counts: dict[str, int] = {}
        errors: list[str] = []
        bytes_total = 0

        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async def _one() -> None:
                nonlocal bytes_total
                async with sem:
                    t0 = time.perf_counter()
                    try:
                        resp = await client.request(
                            method.upper(),
                            target,
                            headers=headers or {},
                            content=body.encode("utf-8") if body else None,
                        )
                        dt_ms = (time.perf_counter() - t0) * 1000.0
                        latencies.append(dt_ms)
                        code_key = str(resp.status_code)
                        status_counts[code_key] = status_counts.get(code_key, 0) + 1
                        bytes_total += len(resp.content)
                    except Exception as exc:
                        dt_ms = (time.perf_counter() - t0) * 1000.0
                        latencies.append(dt_ms)
                        if len(errors) < 10:
                            errors.append(str(exc))

            wall_start = time.perf_counter()
            await asyncio.gather(*[_one() for _ in range(total)])
            wall_elapsed = max(1e-6, time.perf_counter() - wall_start)

        lat_sorted = sorted(latencies)
        def _pct(p: float) -> float:
            if not lat_sorted:
                return 0.0
            idx = min(len(lat_sorted) - 1, max(0, int(round((p / 100.0) * (len(lat_sorted) - 1)))))
            return round(lat_sorted[idx], 2)

        succeeded = sum(v for k, v in status_counts.items() if k.startswith(("2", "3")))
        failed = total - succeeded
        return {
            "url": target,
            "method": method.upper(),
            "total_requests": total,
            "concurrency": conc,
            "succeeded": succeeded,
            "failed": failed,
            "elapsed_s": round(wall_elapsed, 3),
            "qps": round(total / wall_elapsed, 2),
            "bytes_received": bytes_total,
            "latency_ms": {
                "min": round(lat_sorted[0], 2) if lat_sorted else 0.0,
                "avg": round(sum(lat_sorted) / len(lat_sorted), 2) if lat_sorted else 0.0,
                "p50": _pct(50),
                "p90": _pct(90),
                "p95": _pct(95),
                "p99": _pct(99),
                "max": round(lat_sorted[-1], 2) if lat_sorted else 0.0,
            },
            "status_codes": status_counts,
            "sample_errors": errors,
        }

    @classmethod
    def http_benchmark(cls, **kwargs: Any) -> dict[str, Any]:
        return asyncio.run(cls.http_benchmark_async(**kwargs))

    # ==================== 3. TOTP / HOTP 2FA 验证码工具 ====================

    @staticmethod
    def generate_totp_secret(length: int = 32) -> str:
        """生成标准 Base32 随机 2FA Secret。"""
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
        return "".join(secrets.choice(alphabet) for _ in range(max(16, length)))

    @classmethod
    def _decode_base32_secret(cls, secret: str) -> bytes:
        clean = "".join(ch for ch in (secret or "").upper() if ch not in " -_\t\n")
        if not clean:
            raise ValueError("Secret 不能为空")
        padded = clean + "=" * ((8 - len(clean) % 8) % 8)
        return base64.b32decode(padded, casefold=True)

    @classmethod
    def hotp_generate(
        cls,
        secret: str,
        counter: int = 0,
        digits: int = 6,
        algorithm: str = "sha1",
    ) -> str:
        """RFC 4226 HOTP 计算。"""
        key = cls._decode_base32_secret(secret)
        algo_map = {"sha1": hashlib.sha1, "sha256": hashlib.sha256, "sha512": hashlib.sha512}
        hash_fn = algo_map.get(algorithm.strip().lower())
        if hash_fn is None:
            raise ValueError(f"不支持的 TOTP 算法: {algorithm}")
        msg = struct.pack(">Q", int(counter))
        digest = hmac.new(key, msg, hash_fn).digest()
        offset = digest[-1] & 0x0F
        code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
        d = max(6, min(int(digits), 8))
        return str(code_int % (10 ** d)).zfill(d)

    @classmethod
    def totp_generate(
        cls,
        secret: str,
        digits: int = 6,
        period: int = 30,
        algorithm: str = "sha1",
        timestamp: Optional[float] = None,
    ) -> dict[str, Any]:
        """RFC 6238 TOTP 动态验证码与剩余有效秒数。"""
        now = float(timestamp) if timestamp is not None else time.time()
        step = max(5, int(period))
        counter = int(now // step)
        code = cls.hotp_generate(secret, counter=counter, digits=digits, algorithm=algorithm)
        remaining = step - int(now % step)
        return {
            "code": code,
            "period": step,
            "remaining_seconds": remaining,
            "digits": max(6, min(int(digits), 8)),
            "algorithm": algorithm.upper(),
            "counter": counter,
        }

    @classmethod
    def parse_otpauth_uri(cls, uri: str) -> dict[str, Any]:
        """解析 otpauth://totp/... URI。"""
        raw = (uri or "").strip()
        parsed = urlparse(raw)
        if parsed.scheme != "otpauth":
            raise ValueError("URI 必须以 otpauth:// 开头")
        otp_type = parsed.netloc.lower()
        label = unquote(parsed.path.lstrip("/"))
        qs = parse_qs(parsed.query)
        secret = (qs.get("secret", [""])[0]).strip()
        issuer = (qs.get("issuer", [""])[0]).strip()
        account = label
        if ":" in label:
            iss_part, acc_part = label.split(":", 1)
            issuer = issuer or iss_part.strip()
            account = acc_part.strip()
        digits = int(qs.get("digits", ["6"])[0])
        period = int(qs.get("period", ["30"])[0])
        algo = (qs.get("algorithm", ["SHA1"])[0]).lower()
        return {
            "type": otp_type,
            "issuer": issuer,
            "account": account,
            "secret": secret,
            "digits": digits,
            "period": period,
            "algorithm": algo,
        }

    @classmethod
    def build_otpauth_uri(
        cls,
        secret: str,
        account: str = "user@example.com",
        issuer: str = "MTools",
        digits: int = 6,
        period: int = 30,
        algorithm: str = "SHA1",
    ) -> str:
        """组装标准 otpauth://totp/... URI（可直接生成供 Authenticator 扫描的二维码）。"""
        label = f"{quote(issuer)}:{quote(account)}" if issuer else quote(account)
        params = urlencode({
            "secret": secret.strip().upper().replace(" ", ""),
            "issuer": issuer,
            "algorithm": algorithm.upper(),
            "digits": int(digits),
            "period": int(period),
        })
        return f"otpauth://totp/{label}?{params}"
