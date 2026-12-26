# -*- coding: utf-8 -*-
"""零新增依赖 GitHub 智能加速服务（灵感源自 FastGitHub，免装根证书）：
1. 多源 DoH (DNS-over-HTTPS) 无污染解析 + 真实 TLS SNI 证书校验并发测速择优
2. 本地免证书 HTTP CONNECT 隧道加速代理（绕过本地 DNS 污染直连最优边缘 IP）+ URL 前缀网关
3. 仅针对 github.com / gist.github.com 的精细化 git config 一键代理开关与恢复
4. 系统 Hosts 标记段无损合并/清理 + Release/Raw/Clone 链接加速转换 + SSH 443 端口连通性体检
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

import httpx


HOSTS_MARK_START = "# === MTools GitHub Accelerator Start ==="
HOSTS_MARK_END = "# === MTools GitHub Accelerator End ==="

GITHUB_CORE_DOMAINS: list[tuple[str, str]] = [
    ("github.com", "主站与 Git 仓库克隆"),
    ("api.github.com", "REST / GraphQL 接口"),
    ("codeload.github.com", "源码 Archive 压缩包下载"),
    ("raw.githubusercontent.com", "Raw 原始文件直链"),
    ("objects.githubusercontent.com", "Release 安装包下载 CDN"),
    ("gist.github.com", "Gist 代码片段"),
    ("github.githubassets.com", "前端静态资源 JS/CSS"),
    ("avatars.githubusercontent.com", "开发者头像 CDN"),
    ("ghcr.io", "Container 容器镜像仓库"),
]

# 官方公布的高可用任播/边缘候选种子 IP（配合严格 TLS 证书校验，即便 DoH 被阻断也能安全筛出真节点）
_OFFICIAL_SEED_IPS: dict[str, list[str]] = {
    "github.com": ["140.82.112.3", "140.82.113.4", "140.82.114.4", "20.205.243.166", "20.27.177.113", "140.82.121.4"],
    "api.github.com": ["140.82.112.6", "140.82.113.5", "140.82.114.6", "20.205.243.168", "140.82.121.6"],
    "codeload.github.com": ["140.82.112.10", "140.82.113.9", "140.82.114.10", "20.205.243.165", "140.82.121.10"],
    "gist.github.com": ["140.82.112.4", "140.82.113.3", "140.82.114.3", "20.205.243.166"],
    "raw.githubusercontent.com": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
    "objects.githubusercontent.com": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
    "github.githubassets.com": ["185.199.108.154", "185.199.109.154", "185.199.110.154", "185.199.111.154"],
    "avatars.githubusercontent.com": ["185.199.108.133", "185.199.109.133", "185.199.110.133", "185.199.111.133"],
    "ghcr.io": ["140.82.112.34", "140.82.113.34", "140.82.114.34", "20.205.243.164"],
}

_DOH_JSON_ENDPOINTS: list[tuple[str, str]] = [
    ("AliDNS", "https://223.5.5.5/resolve"),
    ("DNSPod", "https://1.12.12.12/resolve"),
    ("Cloudflare", "https://1.1.1.1/dns-query"),
    ("Google", "https://8.8.8.8/resolve"),
]

# 内置高可用公开 GitHub 加速镜像列表（supports_api 标记该节点是否支持代理 api.github.com）
DEFAULT_MIRRORS: list[dict[str, Any]] = [
    {"name": "gh-proxy 主站", "base": "https://gh-proxy.org", "supports_api": True},
    {"name": "gh-proxy EdgeOne", "base": "https://edgeone.gh-proxy.org", "supports_api": True},
    {"name": "gh-proxy HK", "base": "https://hk.gh-proxy.org", "supports_api": True},
    {"name": "ghfast 镜像", "base": "https://ghfast.top", "supports_api": False},
    {"name": "gh-proxy 备用", "base": "https://gh-proxy.com", "supports_api": True},
]


_ALLOWED_GITHUB_HOSTS: frozenset[str] = frozenset(
    {dom.lower() for dom, _ in GITHUB_CORE_DOMAINS}
    | {
        "ssh.github.com",
        "gist.githubusercontent.com",
        "uploads.github.com",
        "media.githubusercontent.com",
        "cloud.githubusercontent.com",
        "user-images.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
        "pkg-containers.githubusercontent.com",
    }
)
_ALLOWED_GITHUB_SUFFIXES: tuple[str, ...] = (
    ".github.com",
    ".githubusercontent.com",
    ".githubassets.com",
    ".ghcr.io",
)
_MAX_FETCH_BYTES = 32 * 1024 * 1024


def _has_ctrl_or_crlf(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_valid_public_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.strip())
        return (
            bool(ip.is_global)
            and not ip.is_multicast
            and not ip.is_loopback
            and not ip.is_private
            and not ip.is_link_local
            and not ip.is_reserved
            and not ip.is_unspecified
        )
    except Exception:
        return False


def _is_valid_public_ipv4(ip_str: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(ip_str.strip())
        return _is_valid_public_ip(str(ip))
    except Exception:
        return False


def _is_allowed_github_host(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h or _has_ctrl_or_crlf(h) or any(ch.isspace() for ch in h):
        return False
    try:
        ipaddress.ip_address(h.strip("[]"))
        return False
    except ValueError:
        pass
    if h in _ALLOWED_GITHUB_HOSTS:
        return True
    return any(h.endswith(suf) for suf in _ALLOWED_GITHUB_SUFFIXES)


def _fmt_bytes(num: float) -> str:
    val = float(max(0.0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


class LocalGithubAccelProxy:
    """本地免安装根证书的 GitHub 智能加速代理（支持 HTTP CONNECT 净网 IP 直连隧道与 HTTP 前缀下载网关）。"""

    _SINGLETON: Optional["LocalGithubAccelProxy"] = None
    _SINGLETON_LOCK = threading.Lock()

    @classmethod
    def instance(cls) -> "LocalGithubAccelProxy":
        """获取进程级常驻单例，使退出 GitHub 加速工具视图后代理依然在后台持续服务。"""
        with cls._SINGLETON_LOCK:
            if cls._SINGLETON is None:
                cls._SINGLETON = cls()
            return cls._SINGLETON

    def __init__(
        self,
        ip_resolver: Optional[Callable[[str], str]] = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self._ip_resolver = ip_resolver
        self.on_event = on_event
        self.last_scan_result: Optional[dict[str, Any]] = None
        self._lock = threading.RLock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._server_Port = 0
        self._running = False
        self._stop_evt: Optional[asyncio.Event] = None
        self._ip_cache: dict[str, tuple[str, float]] = {}
        self._logs: list[dict[str, Any]] = []
        self._total_tunnels = 0
        self._bytes_up = 0
        self._bytes_down = 0

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def port(self) -> int:
        return self._server_Port

    @property
    def proxy_url(self) -> str:
        return f"http://127.0.0.1:{self._server_Port}" if self._running else ""

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "port": self._server_Port,
                "proxy_url": self.proxy_url,
                "total_requests": self._total_tunnels,
                "bytes_up": self._bytes_up,
                "bytes_down": self._bytes_down,
                "up_human": _fmt_bytes(self._bytes_up),
                "down_human": _fmt_bytes(self._bytes_down),
                "cached_domains": len(self._ip_cache),
            }

    def get_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def seed_optimal_ips(self, mapping: dict[str, str]) -> None:
        now = time.monotonic()
        with self._lock:
            for dom, ip in mapping.items():
                if dom and ip:
                    self._ip_cache[dom.lower()] = (ip, now + 1800.0)

    def _resolve_clean_ip(self, host: str) -> str:
        h = (host or "").strip().lower()
        if not _is_allowed_github_host(h):
            raise PermissionError(f"已拦截非 GitHub 白名单域名: {h}")

        now = time.monotonic()
        with self._lock:
            cached = self._ip_cache.get(h)
            if cached and cached[1] > now and _is_valid_public_ip(cached[0]):
                return cached[0]

        resolved_ip = ""
        if callable(self._ip_resolver):
            try:
                resolved_ip = self._ip_resolver(h) or ""
            except Exception:
                resolved_ip = ""
        if not resolved_ip:
            best = GithubAccelService.find_best_ip_for_domain(h, timeout=2.2)
            resolved_ip = str(best.get("best_ip") or "") if best else ""
        if not resolved_ip:
            resolved_ip = socket.gethostbyname(h)
        if not _is_valid_public_ip(resolved_ip):
            raise PermissionError(f"已拦截非公网目标 IP: {resolved_ip}")

        with self._lock:
            self._ip_cache[h] = (resolved_ip, now + 900.0)
        return resolved_ip

    def _append_log(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._logs.append(rec)
            if len(self._logs) > 250:
                self._logs = self._logs[-250:]
        cb = self.on_event
        if callable(cb):
            try:
                cb(rec)
            except Exception:
                pass

    def start(self, host: str = "127.0.0.1", port: int = 18443) -> dict[str, Any]:
        self.stop()
        ready = threading.Event()
        err_box: list[str] = []

        def _thread_main() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                loop.run_until_complete(self._serve_async(host, int(port), ready, err_box))
            except Exception as exc:
                if not ready.is_set():
                    err_box.append(str(exc))
                    ready.set()
            finally:
                self._running = False
                try:
                    loop.close()
                except Exception:
                    pass
                self._loop = None

        self._thread = threading.Thread(target=_thread_main, name="mtools-github-accel-proxy", daemon=True)
        self._thread.start()
        if not ready.wait(timeout=5.0):
            self.stop()
            raise TimeoutError("启动本地 GitHub 加速代理超时")
        if err_box:
            self.stop()
            raise RuntimeError(err_box[0])
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"github_accel_proxy:{id(self)}", self.stop)
        return self.get_stats()

    async def _serve_async(
        self,
        host: str,
        port: int,
        ready: threading.Event,
        err_box: list[str],
    ) -> None:
        try:
            srv = await asyncio.start_server(self._handle_client, host, port)
        except OSError:
            if port != 0:
                srv = await asyncio.start_server(self._handle_client, host, 0)
            else:
                raise
        self._server_Port = int(srv.sockets[0].getsockname()[1])
        self._stop_evt = asyncio.Event()
        self._running = True
        ready.set()
        await self._stop_evt.wait()
        srv.close()
        await srv.wait_closed()

    async def _handle_client(self, client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        t0 = time.perf_counter()
        try:
            req_line_raw = await asyncio.wait_for(client_r.readline(), timeout=8.0)
            if not req_line_raw:
                return
            req_line = req_line_raw.decode("latin-1", errors="replace").strip()
            parts = req_line.split()
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]

            # 读取并丢弃客户端代理请求头直到空行
            while True:
                hline = await asyncio.wait_for(client_r.readline(), timeout=5.0)
                if not hline or hline in (b"\r\n", b"\n"):
                    break

            if method == "CONNECT":
                host_part, _, port_part = target.rpartition(":")
                dst_host = (host_part.strip("[]") or target).strip()
                dst_port = int(port_part) if port_part.isdigit() else 443
                if not _is_allowed_github_host(dst_host) or dst_port != 443:
                    client_w.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    await client_w.drain()
                    raise PermissionError(f"已拦截非 GitHub HTTPS CONNECT 目标: {dst_host}:{dst_port}")
                clean_ip = await asyncio.to_thread(self._resolve_clean_ip, dst_host)

                up_r, up_w = await asyncio.wait_for(asyncio.open_connection(clean_ip, dst_port), timeout=8.0)
                client_w.write(b"HTTP/1.1 200 Connection Established\r\nConnection: close\r\n\r\n")
                await client_w.drain()

                with self._lock:
                    self._total_tunnels += 1

                up_bytes, down_bytes = await asyncio.gather(
                    self._pipe_stream(client_r, up_w, is_upload=True),
                    self._pipe_stream(up_r, client_w, is_upload=False),
                )
                elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
                self._append_log(
                    {
                        "time": dt.datetime.now().strftime("%H:%M:%S"),
                        "mode": "CONNECT",
                        "target": f"{dst_host}:{dst_port}",
                        "resolved_ip": clean_ip,
                        "traffic": f"↑{_fmt_bytes(up_bytes)} ↓{_fmt_bytes(down_bytes)}",
                        "elapsed_ms": elapsed,
                        "ok": True,
                    }
                )
            elif method in ("GET", "HEAD"):
                # 本地前缀网关模式：GET /https://raw.githubusercontent.com/... 或标准 HTTP 代理请求
                real_url = target.lstrip("/") if target.startswith(("/http://", "/https://")) else target
                if not real_url.startswith(("http://", "https://")):
                    body = json.dumps(self.get_stats(), ensure_ascii=False, indent=2).encode("utf-8") if "json" in globals() else b"MTools GitHub Accelerator Running\n"
                    client_w.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                        + body
                    )
                    await client_w.drain()
                    return

                u = urllib.parse.urlsplit(real_url)
                dst_host = (u.hostname or "").strip()
                dst_port = u.port or (443 if u.scheme == "https" else 80)
                if (
                    u.scheme != "https"
                    or dst_port != 443
                    or not _is_allowed_github_host(dst_host)
                    or _has_ctrl_or_crlf(real_url)
                ):
                    client_w.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    await client_w.drain()
                    raise PermissionError(f"已拦截非 GitHub HTTPS 网关请求: {real_url[:100]}")
                clean_ip = await asyncio.to_thread(self._resolve_clean_ip, dst_host)
                data, status_code, ctype = await asyncio.to_thread(
                    GithubAccelService.fetch_via_clean_ip, real_url, clean_ip, method=method
                )
                safe_ctype = "application/octet-stream" if _has_ctrl_or_crlf(ctype) else ctype
                with self._lock:
                    self._total_tunnels += 1
                    self._bytes_down += len(data)
                hdr_bytes = (
                    f"HTTP/1.1 {int(status_code)} OK\r\n"
                    f"Content-Type: {safe_ctype}\r\n"
                    f"Content-Length: {len(data)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("latin-1", errors="replace")
                client_w.write(hdr_bytes + (b"" if method == "HEAD" else data))
                await client_w.drain()
                self._append_log(
                    {
                        "time": dt.datetime.now().strftime("%H:%M:%S"),
                        "mode": "GATEWAY",
                        "target": real_url[:72],
                        "resolved_ip": clean_ip,
                        "traffic": f"↓{_fmt_bytes(len(data))}",
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "ok": status_code < 400,
                    }
                )
        except Exception as exc:
            self._append_log(
                {
                    "time": dt.datetime.now().strftime("%H:%M:%S"),
                    "mode": "ERROR",
                    "target": locals().get("target", "-")[:60],
                    "resolved_ip": "-",
                    "traffic": str(exc)[:48],
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "ok": False,
                }
            )
        finally:
            try:
                client_w.close()
                await client_w.wait_closed()
            except Exception:
                pass

    async def _pipe_stream(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, is_upload: bool) -> int:
        total = 0
        try:
            while True:
                chunk = await reader.read(32768)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
                n = len(chunk)
                total += n
                with self._lock:
                    if is_upload:
                        self._bytes_up += n
                    else:
                        self._bytes_down += n
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass
        return total

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"github_accel_proxy:{id(self)}")
        loop = self._loop
        stop_evt = self._stop_evt
        if loop and stop_evt and self._running:
            try:
                loop.call_soon_threadsafe(stop_evt.set)
            except Exception:
                pass
        self._running = False
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        self._thread = None


class GithubAccelService:
    """多源 DoH 无污染查询、TLS 严格证书校验测速、Hosts 管理、Git 代理配置与链接转换服务。"""

    @staticmethod
    def resolve_via_doh(domain: str, timeout: float = 2.2) -> list[str]:
        """并发请求多个纯净 DoH 端点提取无污染公网 IPv4 列表。"""
        found: list[str] = []
        lock = threading.Lock()

        def _query_one(provider_url: tuple[str, str]) -> None:
            _, endpoint = provider_url
            try:
                with httpx.Client(timeout=timeout, trust_env=False, verify=True) as client:
                    resp = client.get(
                        endpoint,
                        params={"name": domain, "type": "A"},
                        headers={"Accept": "application/dns-json"},
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        for ans in data.get("Answer") or []:
                            if int(ans.get("type") or 0) == 1:
                                ip = str(ans.get("data") or "").strip()
                                if _is_valid_public_ipv4(ip):
                                    with lock:
                                        if ip not in found:
                                            found.append(ip)
            except Exception:
                pass

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(_DOH_JSON_ENDPOINTS)) as pool:
            list(pool.map(_query_one, _DOH_JSON_ENDPOINTS))

        for seed_ip in _OFFICIAL_SEED_IPS.get(domain.lower(), []):
            if seed_ip not in found:
                found.append(seed_ip)
        return found

    @staticmethod
    def probe_tls_verified_ip(domain: str, ip_addr: str, port: int = 443, timeout: float = 2.2) -> dict[str, Any]:
        """对指定候选 IP 执行 TCP 建连 + 严格 SNI 证书域名核验（100% 拦截 DNS 污染假 IP）。"""
        t0 = time.perf_counter()
        raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw_sock.settimeout(timeout)
        try:
            raw_sock.connect((ip_addr, int(port)))
            tcp_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            ctx = ssl.create_default_context()
            t_tls = time.perf_counter()
            with ctx.wrap_socket(raw_sock, server_hostname=domain) as tls_sock:
                _ = tls_sock.version()
                tls_ms = round((time.perf_counter() - t_tls) * 1000.0, 1)
                total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                return {
                    "domain": domain,
                    "ip": ip_addr,
                    "ok": True,
                    "tcp_ms": tcp_ms,
                    "tls_ms": tls_ms,
                    "total_ms": total_ms,
                }
        except Exception as exc:
            return {
                "domain": domain,
                "ip": ip_addr,
                "ok": False,
                "error": str(exc)[:80],
                "total_ms": 99999.0,
            }
        finally:
            try:
                raw_sock.close()
            except Exception:
                pass

    @classmethod
    def find_best_ip_for_domain(cls, domain: str, *, timeout: float = 2.2) -> dict[str, Any]:
        candidates = cls.resolve_via_doh(domain, timeout=min(2.0, timeout))[:10]
        if not candidates:
            return {"domain": domain, "ok": False, "best_ip": "", "candidates_tested": 0}

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
            probes = list(pool.map(lambda ip: cls.probe_tls_verified_ip(domain, ip, timeout=timeout), candidates))

        valid = [p for p in probes if p.get("ok")]
        valid.sort(key=lambda r: float(r["total_ms"]))
        if not valid:
            return {
                "domain": domain,
                "ok": False,
                "best_ip": "",
                "candidates_tested": len(candidates),
                "all_probes": probes,
            }
        best = valid[0]
        return {
            "domain": domain,
            "ok": True,
            "best_ip": best["ip"],
            "tcp_ms": best["tcp_ms"],
            "tls_ms": best["tls_ms"],
            "total_ms": best["total_ms"],
            "candidates_tested": len(candidates),
            "verified_count": len(valid),
            "alternatives": [v["ip"] for v in valid[1:4]],
        }

    @classmethod
    def scan_all_github_domains(
        cls,
        domains: Optional[list[tuple[str, str]]] = None,
        *,
        timeout: float = 2.2,
    ) -> dict[str, Any]:
        target_list = domains or GITHUB_CORE_DOMAINS

        def _scan_pair(pair: tuple[str, str]) -> dict[str, Any]:
            dom, desc = pair
            res = cls.find_best_ip_for_domain(dom, timeout=timeout)
            res["description"] = desc
            return res

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(target_list))) as pool:
            rows = list(pool.map(_scan_pair, target_list))

        ok_rows = [r for r in rows if r.get("ok")]
        avg_ms = round(sum(float(r["total_ms"]) for r in ok_rows) / len(ok_rows), 1) if ok_rows else 0.0
        hosts_block = cls.build_hosts_block(rows)
        return {
            "scanned_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_domains": len(rows),
            "reachable_domains": len(ok_rows),
            "avg_tls_rtt_ms": avg_ms,
            "results": rows,
            "hosts_block": hosts_block,
        }

    @staticmethod
    def fetch_via_clean_ip(
        url: str,
        clean_ip: str,
        *,
        method: str = "GET",
        timeout: float = 15.0,
        max_bytes: int = _MAX_FETCH_BYTES,
    ) -> tuple[bytes, int, str]:
        """直连指定净网 IP 拉取 HTTPS 资源（仅限 GitHub 白名单域名，保留真实 Host 与 SNI 证书校验，自动跟随重定向）。"""
        cur_url = url
        cur_ip = clean_ip
        safe_method = (method or "GET").upper()
        if safe_method not in ("GET", "HEAD"):
            raise ValueError(f"不支持的方法: {safe_method}")
        for _ in range(4):
            u = urllib.parse.urlsplit(cur_url)
            host = (u.hostname or "").strip()
            port = u.port or (443 if u.scheme == "https" else 80)
            path_q = (u.path or "/") + (f"?{u.query}" if u.query else "")
            if (
                u.scheme != "https"
                or port != 443
                or not _is_allowed_github_host(host)
                or _has_ctrl_or_crlf(host)
                or _has_ctrl_or_crlf(path_q)
            ):
                raise PermissionError(f"已拦截非 GitHub HTTPS 或非法请求目标: {cur_url[:100]}")
            if not _is_valid_public_ip(cur_ip):
                raise PermissionError(f"已拦截非公网目标 IP: {cur_ip}")

            raw_sock = socket.create_connection((cur_ip, port), timeout=timeout)
            try:
                ctx = ssl.create_default_context()
                conn_sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
            except Exception:
                try:
                    raw_sock.close()
                except Exception:
                    pass
                raise

            try:
                req_bytes = (
                    f"{safe_method} {path_q} HTTP/1.1\r\n"
                    f"Host: {host}\r\n"
                    "User-Agent: MTools-GitHub-Accelerator/1.0\r\n"
                    "Accept: */*\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("latin-1")
                conn_sock.sendall(req_bytes)
                chunks: list[bytes] = []
                total_len = 0
                hard_cap = max(1, int(max_bytes)) + 65536
                while True:
                    buf = conn_sock.recv(32768)
                    if not buf:
                        break
                    total_len += len(buf)
                    if total_len > hard_cap:
                        raise ValueError("响应体超过大小上限")
                    chunks.append(buf)
                raw_resp = b"".join(chunks)
            finally:
                conn_sock.close()

            hdr_part, _, body = raw_resp.partition(b"\r\n\r\n")
            hdr_lines = hdr_part.decode("latin-1", errors="replace").splitlines()
            status_code = int(hdr_lines[0].split()[1]) if hdr_lines and len(hdr_lines[0].split()) >= 2 and hdr_lines[0].split()[1].isdigit() else 502
            headers_map: dict[str, str] = {}
            for hl in hdr_lines[1:]:
                if ":" in hl:
                    k, v = hl.split(":", 1)
                    headers_map[k.strip().lower()] = v.strip()

            if headers_map.get("transfer-encoding", "").lower() == "chunked":
                body = GithubAccelService._decode_chunked(body, max_bytes=max_bytes)
            if len(body) > max_bytes:
                raise ValueError("响应体超过大小上限")

            if status_code in (301, 302, 303, 307, 308) and headers_map.get("location"):
                next_url = urllib.parse.urljoin(cur_url, headers_map["location"])
                nu = urllib.parse.urlsplit(next_url)
                next_host = (nu.hostname or "").strip()
                next_port = nu.port or (443 if nu.scheme == "https" else 80)
                if nu.scheme != "https" or next_port != 443 or not _is_allowed_github_host(next_host):
                    raise PermissionError(f"已拦截非 GitHub HTTPS 重定向: {next_url[:100]}")
                cur_url = next_url
                best = GithubAccelService.find_best_ip_for_domain(next_host, timeout=2.2)
                cur_ip = str(best.get("best_ip") or socket.gethostbyname(next_host))
                if not _is_valid_public_ip(cur_ip):
                    raise PermissionError(f"已拦截非公网重定向 IP: {cur_ip}")
                continue

            return body, status_code, headers_map.get("content-type", "application/octet-stream")

        return b"Too many redirects", 502, "text/plain"

    @staticmethod
    def _decode_chunked(raw: bytes, max_bytes: int = _MAX_FETCH_BYTES) -> bytes:
        out = bytearray()
        pos = 0
        while pos < len(raw):
            rn = raw.find(b"\r\n", pos)
            if rn < 0:
                break
            size_hex = raw[pos:rn].split(b";", 1)[0].strip()
            if not size_hex:
                break
            chunk_len = int(size_hex, 16)
            if chunk_len == 0:
                break
            if len(out) + chunk_len > max_bytes:
                raise ValueError("分块响应体超过大小上限")
            start = rn + 2
            out.extend(raw[start : start + chunk_len])
            pos = start + chunk_len + 2
        return bytes(out)

    # ── Hosts 构建与无损合并/清理 ──

    @staticmethod
    def system_hosts_path() -> Path:
        if sys.platform == "win32":
            root = os.environ.get("SystemRoot", r"C:\Windows")
            return Path(root) / "System32" / "drivers" / "etc" / "hosts"
        return Path("/etc/hosts")

    @staticmethod
    def build_hosts_block(results: list[dict[str, Any]]) -> str:
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            HOSTS_MARK_START,
            f"# Updated at {ts} via DoH + TLS SNI Verification",
        ]
        for r in results:
            if r.get("ok") and r.get("best_ip") and r.get("domain"):
                lines.append(f"{r['best_ip']:<18} {r['domain']}")
        lines.append(HOSTS_MARK_END)
        return "\n".join(lines)

    @staticmethod
    def _decode_hosts_bytes(raw: bytes) -> str:
        """无损解码系统 hosts 文件：优先 UTF-8 (自动剥离 BOM)，失败时回退 GB18030，绝不破坏 Windows 原有中文注释。"""
        if not raw:
            return ""
        if raw.startswith(b"\xef\xbb\xbf"):
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                pass
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")

    @staticmethod
    def _validate_hosts_block(new_block: str) -> str:
        """校验待写入的加速段：仅允许空串（清理模式）或严格包裹在 MTools 标记内的合法 IP-域名映射行。"""
        stripped = (new_block or "").strip()
        if not stripped:
            return ""
        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if lines[0] != HOSTS_MARK_START or lines[-1] != HOSTS_MARK_END:
            lines = [
                HOSTS_MARK_START,
                *[ln for ln in lines if ln not in (HOSTS_MARK_START, HOSTS_MARK_END)],
                HOSTS_MARK_END,
            ]
        host_name_re = re.compile(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
        for ln in lines[1:-1]:
            if ln.startswith("#"):
                continue
            parts = ln.split()
            if len(parts) < 2:
                raise ValueError(f"Hosts 格式校验未通过（缺少域名）: {ln}")
            try:
                ipaddress.ip_address(parts[0])
            except ValueError as exc:
                raise ValueError(f"Hosts 格式校验未通过（非法 IP {parts[0]}）: {ln}") from exc
            for dom in parts[1:]:
                if dom.startswith("#"):
                    break
                if dom.lower() == "localhost" or not host_name_re.match(dom):
                    raise ValueError(f"Hosts 安全校验拦截非法或受保护域名: {dom}")
        return "\n".join(lines)

    @staticmethod
    def _backup_existing_hosts(raw_bytes: bytes) -> Optional[Path]:
        """每次修改前在 MTools 数据目录保留首次原始备份与滚动时间戳快照（最多保留最近 10 份）。"""
        if not raw_bytes:
            return None
        try:
            from services.config_service import ConfigService

            bak_dir = Path(ConfigService().get_data_dir()) / "backups" / "hosts"
            bak_dir.mkdir(parents=True, exist_ok=True)
            init_bak = bak_dir / "hosts_initial.bak"
            if not init_bak.exists():
                init_bak.write_bytes(raw_bytes)
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            snap = bak_dir / f"hosts_{ts}.bak"
            snap.write_bytes(raw_bytes)
            snaps = sorted(bak_dir.glob("hosts_2*.bak"))
            for old_s in snaps[:-10]:
                old_s.unlink(missing_ok=True)
            return snap
        except Exception:
            return None

    @staticmethod
    def merge_hosts_content(existing_hosts: str, new_block: str) -> str:
        validated_block = GithubAccelService._validate_hosts_block(new_block)
        pattern = re.compile(
            re.escape(HOSTS_MARK_START) + r".*?" + re.escape(HOSTS_MARK_END) + r"[ \t]*\r?\n?",
            re.DOTALL,
        )
        cleaned = pattern.sub("", existing_hosts or "").rstrip()
        if not validated_block:
            return (cleaned + "\n") if cleaned else ""
        return (cleaned + "\n\n" + validated_block + "\n") if cleaned else (validated_block + "\n")

    @classmethod
    def write_system_hosts(cls, new_block: str, *, allow_os_prompt: bool = False) -> dict[str, Any]:
        hpath = cls.system_hosts_path()
        raw_old = hpath.read_bytes() if hpath.exists() else b""
        backup_path = cls._backup_existing_hosts(raw_old)
        old_txt = cls._decode_hosts_bytes(raw_old)
        merged_lf = cls.merge_hosts_content(old_txt, new_block).replace("\r\n", "\n")
        nl = "\r\n" if sys.platform == "win32" else "\n"
        out_bytes = merged_lf.replace("\n", nl).encode("utf-8")

        try:
            # 同目录临时文件原子写入 + os.replace + 显式 0644 权限保障，防止半截断或 0600 权限导致普通进程无法解析
            fd, tmp_name = tempfile.mkstemp(prefix=".mtools_hosts_", suffix=".tmp", dir=str(hpath.parent))
            try:
                with os.fdopen(fd, "wb") as tf:
                    tf.write(out_bytes)
                    tf.flush()
                    os.fsync(tf.fileno())
                if sys.platform != "win32":
                    try:
                        os.chmod(tmp_name, 0o644)
                    except Exception:
                        pass
                os.replace(tmp_name, hpath)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            if sys.platform != "win32":
                try:
                    os.chmod(hpath, 0o644)
                except Exception:
                    pass
            cls.flush_dns_cache()
            return {"ok": True, "path": str(hpath), "backup": str(backup_path or ""), "method": "direct"}
        except PermissionError:
            if allow_os_prompt and sys.platform == "darwin":
                with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".hosts") as tf:
                    tf.write(out_bytes)
                    tmp_path = tf.name
                try:
                    os.chmod(tmp_path, 0o644)
                except Exception:
                    pass
                try:
                    shell_cmd = (
                        f"cp {shlex.quote(tmp_path)} /etc/hosts && chmod 644 /etc/hosts "
                        "&& dscacheutil -flushcache && killall -HUP mDNSResponder || true"
                    )
                    osa = f'do shell script "{shell_cmd}" with administrator privileges'
                    cp = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=45, check=False)
                    if cp.returncode == 0:
                        return {"ok": True, "path": str(hpath), "backup": str(backup_path or ""), "method": "macos_admin_prompt"}
                    raise RuntimeError((cp.stderr or "已取消管理员授权").strip())
                finally:
                    Path(tmp_path).unlink(missing_ok=True)
            raise PermissionError(f"当前账户无权直接写入 {hpath}，请点击「复制 Hosts」手动粘贴或使用本地免权限加速代理")

    @staticmethod
    def flush_dns_cache() -> None:
        try:
            if sys.platform == "darwin":
                subprocess.run(["dscacheutil", "-flushcache"], capture_output=True, timeout=3, check=False)
            elif sys.platform == "win32":
                subprocess.run(["ipconfig", "/flushdns"], capture_output=True, timeout=3, check=False)
        except Exception:
            pass

    # ── Git 全局精准加速开关 (仅作用域 https://github.com 与 gist) ──

    @staticmethod
    def get_git_proxy_status() -> dict[str, Any]:
        git_bin = shutil.which("git")
        if not git_bin:
            return {"git_installed": False, "github_proxy": "", "gist_proxy": ""}
        gh_p = subprocess.run(
            [git_bin, "config", "--global", "--get", "http.https://github.com.proxy"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip()
        gist_p = subprocess.run(
            [git_bin, "config", "--global", "--get", "http.https://gist.github.com.proxy"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip()
        return {"git_installed": True, "github_proxy": gh_p, "gist_proxy": gist_p}

    @staticmethod
    def set_git_github_proxy(proxy_url: str) -> dict[str, Any]:
        git_bin = shutil.which("git")
        if not git_bin:
            raise RuntimeError("未检测到系统安装的 git 命令行工具")
        purl = proxy_url.strip()
        if purl:
            subprocess.run([git_bin, "config", "--global", "http.https://github.com.proxy", purl], check=True, timeout=4)
            subprocess.run([git_bin, "config", "--global", "http.https://gist.github.com.proxy", purl], check=True, timeout=4)
        else:
            subprocess.run([git_bin, "config", "--global", "--unset-all", "http.https://github.com.proxy"], check=False, timeout=4)
            subprocess.run([git_bin, "config", "--global", "--unset-all", "http.https://gist.github.com.proxy"], check=False, timeout=4)
        return GithubAccelService.get_git_proxy_status()

    # ── URL 加速转换与 SSH 443 端口穿透诊断 ──

    @staticmethod
    def convert_github_url(raw_url: str, *, local_proxy_url: str = "", mirror_prefix: str = "https://ghfast.top/") -> dict[str, Any]:
        s = (raw_url or "").strip()
        if not s:
            raise ValueError("请输入 GitHub 仓库、Release、Raw 或 Blob 链接")
        # 支持 git@github.com:owner/repo.git 转 https
        m_ssh = re.match(r"^git@github\.com:([^/\s]+/[^\s]+?)(?:\.git)?$", s)
        if m_ssh:
            https_url = f"https://github.com/{m_ssh.group(1)}.git"
        else:
            https_url = s

        # blob 链接转 raw 直链
        raw_direct = ""
        m_blob = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/blob/(.+)$", https_url)
        if m_blob:
            owner, repo, rest = m_blob.groups()
            raw_direct = f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"

        proxy_base = local_proxy_url.rstrip("/") or "http://127.0.0.1:18443"
        mp = mirror_prefix.rstrip("/") + "/"

        outputs: list[tuple[str, str]] = [
            ("本机免证书代理 git clone", f"git -c http.proxy={shlex.quote(proxy_base)} clone {shlex.quote(https_url)}"),
            ("本机代理网关直链下载", f"{proxy_base}/{raw_direct or https_url}"),
            ("cURL 走本机加速隧道", f"curl -L -x {shlex.quote(proxy_base)} -O {shlex.quote(raw_direct or https_url)}"),
        ]
        if raw_direct:
            outputs.append(("Raw 原始文件直链", raw_direct))
            outputs.append(("公开镜像加速 (Raw)", f"{mp}{raw_direct}"))
        outputs.append(("公开镜像加速链接", f"{mp}{https_url}"))
        return {"input": s, "https_url": https_url, "variants": [{"label": k, "value": v} for k, v in outputs]}

    @staticmethod
    def probe_ssh_443(timeout: float = 3.0) -> dict[str, Any]:
        """探测 ssh.github.com:443 是否畅通（解决校园网/公司防火墙封禁 22 端口导致的 git push 超时）。"""
        t0 = time.perf_counter()
        try:
            best = GithubAccelService.find_best_ip_for_domain("github.com", timeout=2.0)
            ip = str(best.get("best_ip") or socket.gethostbyname("ssh.github.com"))
            with socket.create_connection((ip, 443), timeout=timeout) as sock:
                sock.settimeout(timeout)
                banner = sock.recv(128).decode("latin-1", errors="replace").strip()
            rtt = round((time.perf_counter() - t0) * 1000.0, 1)
            ssh_cfg = (
                "Host github.com\n"
                "    Hostname ssh.github.com\n"
                "    Port 443\n"
                "    User git"
            )
            return {"ok": True, "ip": ip, "rtt_ms": rtt, "banner": banner, "ssh_config_snippet": ssh_cfg}
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "ssh_config_snippet": "Host github.com\n    Hostname ssh.github.com\n    Port 443\n    User git",
            }
