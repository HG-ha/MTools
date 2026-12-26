# -*- coding: utf-8 -*-
"""零新增依赖 MTR (My Traceroute) 逐跳路由追踪、持续丢包率/抖动统计与真实链路瓶颈诊断服务。"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Optional


_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _icmp_checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def classify_ip_scope(ip_str: str) -> str:
    if not ip_str or ip_str == "*":
        return "静默节点"
    try:
        ip = ipaddress.ip_address(ip_str)
        if ip.is_loopback:
            return "本机回环"
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            return "运营商NAT"
        if ip.is_private:
            return "局域网网关"
        if ip.is_link_local:
            return "链路本地"
        return "公网路由"
    except ValueError:
        return "未知节点"


def parse_target_host_port(raw_target: str, default_port: int = 443) -> tuple[str, int]:
    s = (raw_target or "").strip()
    if not s:
        raise ValueError("请输入目标域名、IP 或 URL")
    if "://" in s:
        u = urllib.parse.urlsplit(s)
        host = u.hostname or ""
        port = u.port or (443 if u.scheme == "https" else (80 if u.scheme == "http" else default_port))
        if not host:
            raise ValueError(f"无法从 URL 提取主机名: {s}")
        return host, int(port)
    if "/" in s:
        s = s.split("/", 1)[0]
    if ":" in s and s.count(":") == 1:
        h, p_str = s.rsplit(":", 1)
        if p_str.isdigit():
            return h.strip(), int(p_str)
    return s, int(default_port)


def probe_tcp_rtt(ip_or_host: str, port: int = 443, timeout: float = 1.2) -> Optional[float]:
    """测量单次 TCP 三次握手耗时 (ms)，连接被显式拒绝 (RST) 同样证明主机网络层可达并计入精确 RTT。"""
    t0 = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip_or_host, int(port)))
        return round((time.perf_counter() - t0) * 1000.0, 2)
    except ConnectionRefusedError:
        return round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


def probe_icmp_once(ip_addr: str, timeout: float = 0.9, seq: int = 1) -> Optional[float]:
    """优先使用免 root 的 SOCK_DGRAM IPPROTO_ICMP 探测单跳 RTT，不可用时降级调用系统 ping。"""
    # 1. 尝试无特权 ICMP Datagram Socket (macOS / Linux sysctl ping_group_range)
    if sys.platform != "win32":
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
            sock.settimeout(timeout)
            ident = os.getpid() & 0xFFFF
            hdr = struct.pack("!BBHHH", 8, 0, 0, ident, seq & 0xFFFF)
            payload = b"mtools-mtr-probe"
            chk = _icmp_checksum(hdr + payload)
            pkt = struct.pack("!BBHHH", 8, 0, chk, ident, seq & 0xFFFF) + payload
            t0 = time.perf_counter()
            sock.sendto(pkt, (ip_addr, 0))
            resp, addr = sock.recvfrom(512)
            rtt = round((time.perf_counter() - t0) * 1000.0, 2)
            sock.close()
            if addr and addr[0] == ip_addr and len(resp) >= 8:
                return rtt
        except Exception:
            try:
                sock.close()  # type: ignore[possibly-undefined]
            except Exception:
                pass

    # 2. 降级调用系统内置 ping 命令
    ping_bin = shutil.which("ping") or ("/sbin/ping" if os.path.exists("/sbin/ping") else None)
    if not ping_bin:
        return None
    try:
        if sys.platform == "win32":
            wait_ms = max(250, int(timeout * 1000))
            cmd = [ping_bin, "-n", "1", "-w", str(wait_ms), ip_addr]
        elif sys.platform == "darwin":
            wait_ms = max(250, int(timeout * 1000))
            cmd = [ping_bin, "-n", "-c", "1", "-W", str(wait_ms), ip_addr]
        else:
            wait_sec = max(1, int(math.ceil(timeout)))
            cmd = [ping_bin, "-n", "-c", "1", "-W", str(wait_sec), ip_addr]

        t0 = time.perf_counter()
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 0.8, check=False)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        if cp.returncode == 0:
            m = re.search(r"time[=<]\s*([\d.]+)\s*ms", cp.stdout, re.I)
            return round(float(m.group(1)), 2) if m else elapsed
    except Exception:
        pass
    return None


@dataclass
class HopStat:
    hop: int
    ip: str
    hostname: str = ""
    scope: str = ""
    sent: int = 0
    received: int = 0
    last_ms: Optional[float] = None
    rtts: list[float] = field(default_factory=list)

    def record(self, rtt_ms: Optional[float]) -> None:
        self.sent += 1
        self.last_ms = rtt_ms
        if rtt_ms is not None:
            self.received += 1
            self.rtts.append(rtt_ms)
            if len(self.rtts) > 200:
                self.rtts = self.rtts[-200:]

    @property
    def loss_percent(self) -> float:
        if self.sent <= 0:
            return 0.0
        return round(((self.sent - self.received) / self.sent) * 100.0, 1)

    @property
    def avg_ms(self) -> float:
        return round(sum(self.rtts) / len(self.rtts), 2) if self.rtts else 0.0

    @property
    def best_ms(self) -> float:
        return round(min(self.rtts), 2) if self.rtts else 0.0

    @property
    def worst_ms(self) -> float:
        return round(max(self.rtts), 2) if self.rtts else 0.0

    @property
    def stdev_ms(self) -> float:
        if len(self.rtts) < 2:
            return 0.0
        mean = sum(self.rtts) / len(self.rtts)
        var = sum((x - mean) ** 2 for x in self.rtts) / (len(self.rtts) - 1)
        return round(math.sqrt(var), 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hop": self.hop,
            "ip": self.ip,
            "hostname": self.hostname or self.ip,
            "scope": self.scope or classify_ip_scope(self.ip),
            "sent": self.sent,
            "received": self.received,
            "loss_percent": self.loss_percent,
            "last_ms": self.last_ms,
            "avg_ms": self.avg_ms,
            "best_ms": self.best_ms,
            "worst_ms": self.worst_ms,
            "stdev_ms": self.stdev_ms,
            "recent_rtts": list(self.rtts[-20:]),
        }


class MtrSession:
    """管理单个目标的路由发现与多轮并发 MTR 统计聚合会话。"""

    def __init__(
        self,
        target: str,
        *,
        mode: str = "icmp",  # "icmp" | "tcp"
        port: int = 443,
        max_hops: int = 20,
        resolve_ptr: bool = True,
    ) -> None:
        self.raw_target = target
        self.host, self.port = parse_target_host_port(target, default_port=port)
        infos = socket.getaddrinfo(self.host, self.port or None, type=socket.SOCK_STREAM)
        ipv4 = [i[4][0] for i in infos if i[0] == socket.AF_INET]
        self.target_ip = ipv4[0] if ipv4 else infos[0][4][0]
        self.mode = mode.lower().strip()
        self.max_hops = max(3, min(36, int(max_hops)))
        self.resolve_ptr = resolve_ptr
        self._lock = threading.RLock()
        self._hops: list[HopStat] = []
        self._rounds = 0
        self._route_discovered = False

    def discover_route_if_needed(self) -> None:
        with self._lock:
            if self._route_discovered:
                return

        if self.mode == "tcp":
            hop = HopStat(
                hop=1,
                ip=self.target_ip,
                hostname=self.host,
                scope=f"TCP :{self.port} 终点",
            )
            with self._lock:
                self._hops = [hop]
                self._route_discovered = True
            return

        discovered = MtrService.discover_hops(self.target_ip, max_hops=self.max_hops)
        if not discovered:
            discovered = [(1, self.target_ip)]

        hops_list: list[HopStat] = []
        for ttl, ip in discovered:
            scope = "目标终点" if ip == self.target_ip else classify_ip_scope(ip)
            hops_list.append(HopStat(hop=ttl, ip=ip, scope=scope))

        if self.resolve_ptr:
            MtrService._populate_ptr_names(hops_list)

        with self._lock:
            self._hops = hops_list
            self._route_discovered = True

    def run_cycle(self) -> dict[str, Any]:
        """执行一轮全跳点并发探测并更新统计表。"""
        self.discover_route_if_needed()
        with self._lock:
            hops_ref = list(self._hops)
            self._rounds += 1
            seq = self._rounds

        if self.mode == "tcp":
            rtt = probe_tcp_rtt(self.target_ip, self.port, timeout=1.5)
            with self._lock:
                hops_ref[0].record(rtt)
            return self.snapshot()

        def _probe_single(h: HopStat) -> tuple[int, Optional[float]]:
            if h.ip == "*":
                return h.hop, None
            rtt = probe_icmp_once(h.ip, timeout=0.85, seq=seq)
            # 若目标终点禁 Ping (ICMP 被防火墙丢弃)，自动用 TCP 端口握手兜底测量终点真实可达性与延迟
            if rtt is None and h.ip == self.target_ip:
                rtt = probe_tcp_rtt(h.ip, self.port, timeout=1.0)
            return h.hop, rtt

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, len(hops_ref)))) as pool:
            results = dict(pool.map(_probe_single, hops_ref))

        with self._lock:
            for h in self._hops:
                if h.ip != "*":
                    h.record(results.get(h.hop))
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            hop_dicts = [h.to_dict() for h in self._hops]
            rounds = self._rounds

        diagnosis = MtrService.diagnose_hops(hop_dicts)
        return {
            "host": self.host,
            "target_ip": self.target_ip,
            "mode": self.mode,
            "port": self.port,
            "rounds": rounds,
            "hops": hop_dicts,
            "diagnosis": diagnosis,
            "report_text": MtrService.format_ascii_report(self.host, self.target_ip, hop_dicts),
        }


class MtrService:
    """跨平台零依赖路由跳点发现、PTR 反查、链路瓶颈智能诊断与 MTR 报表生成服务。"""

    @staticmethod
    def discover_hops(target_ip: str, *, max_hops: int = 20) -> list[tuple[int, str]]:
        """发现从本机到 target_ip 的逐跳路由路径 [(hop_idx, ip_or_star), ...]。"""
        if target_ip in ("127.0.0.1", "::1"):
            return [(1, target_ip)]

        # 1. 调用系统内置 traceroute / tracert（具备系统网络权限，兼容所有家用/企业路由）
        if sys.platform == "win32":
            tr_bin = shutil.which("tracert")
            cmd = [tr_bin, "-d", "-h", str(max_hops), "-w", "800", target_ip] if tr_bin else None
        else:
            tr_bin = shutil.which("traceroute") or ("/usr/sbin/traceroute" if os.path.exists("/usr/sbin/traceroute") else None)
            cmd = [tr_bin, "-n", "-q", "1", "-w", "1", "-m", str(max_hops), target_ip] if tr_bin else None

        hops: list[tuple[int, str]] = []
        if cmd:
            try:
                cp = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=min(18.0, max_hops * 1.1 + 3.0),
                    check=False,
                )
                for raw_line in cp.stdout.splitlines():
                    line = raw_line.strip()
                    m_hop = re.match(r"^(\d+)\s+(.*)$", line)
                    if not m_hop:
                        continue
                    hop_no = int(m_hop.group(1))
                    rest = m_hop.group(2)
                    m_ip = _IPV4_RE.search(rest)
                    ip_val = m_ip.group(0) if m_ip else "*"
                    hops.append((hop_no, ip_val))
                    if ip_val == target_ip:
                        break
            except Exception:
                pass

        # 尾部连续全是 * 且尚未包含目标终点时，裁剪冗余静默尾部并追加目标终点以保障端到端可见
        while hops and hops[-1][1] == "*":
            hops.pop()
        if not hops or hops[-1][1] != target_ip:
            next_idx = (hops[-1][0] + 1) if hops else 1
            hops.append((next_idx, target_ip))
        return hops

    @staticmethod
    def _populate_ptr_names(hops: list[HopStat]) -> None:
        def _rev(h: HopStat) -> None:
            if not h.ip or h.ip == "*":
                return
            try:
                name, _, _ = socket.gethostbyaddr(h.ip)
                h.hostname = name
            except Exception:
                h.hostname = h.ip

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_rev, hops))

    @staticmethod
    def diagnose_hops(hops: list[dict[str, Any]]) -> dict[str, Any]:
        """区分「中间路由器 ICMP 限速假性丢包」与「真实端到端链路丢包 / 跨境跳点激增」。"""
        active = [h for h in hops if h.get("ip") != "*" and int(h.get("sent") or 0) > 0]
        if not active:
            return {"tone": "neutral", "summary": "等待首轮探测数据返回..."}

        dest = active[-1]
        dest_loss = float(dest.get("loss_percent") or 0.0)
        mid_losses = [h for h in active[:-1] if float(h.get("loss_percent") or 0.0) >= 10.0]

        # 查找最大单跳延迟跃迁
        spike_hop: Optional[tuple[int, float]] = None
        prev_avg = 0.0
        for h in active:
            cur_avg = float(h.get("avg_ms") or 0.0)
            if cur_avg > 0:
                delta = cur_avg - prev_avg
                if delta >= 45.0 and (spike_hop is None or delta > spike_hop[1]):
                    spike_hop = (int(h["hop"]), round(delta, 1))
                prev_avg = cur_avg

        if dest_loss == 0.0:
            if mid_losses:
                msg = f"端到端 0% 丢包（第 {mid_losses[0]['hop']} 跳丢包系中间路由器 ICMP 限速保护，不影响真实业务）"
                tone = "success"
            else:
                msg = f"全链路畅通 · 终点平均延迟 {dest.get('avg_ms', 0):.1f} ms，抖动 {dest.get('stdev_ms', 0):.1f} ms"
                tone = "success"
        elif dest_loss >= 50.0:
            first_bad = next((h for h in active if float(h.get("loss_percent") or 0.0) >= 30.0), dest)
            msg = f"严重丢包告警：终点丢包率 {dest_loss:.1f}%（始于第 {first_bad['hop']} 跳 {first_bad['ip']}）"
            tone = "error"
        else:
            msg = f"轻度链路丢包：终点丢包率 {dest_loss:.1f}%，抖动 {dest.get('stdev_ms', 0):.1f} ms"
            tone = "warning"

        if spike_hop:
            msg += f"  |  第 {spike_hop[0]} 跳延迟跃升 +{spike_hop[1]} ms"
        return {"tone": tone, "summary": msg}

    @staticmethod
    def format_ascii_report(host: str, target_ip: str, hops: list[dict[str, Any]]) -> str:
        lines = [
            f"MTools MTR Report -> {host} ({target_ip})",
            f"{'Hop':>3}  {'Host / IP':<34} {'Loss%':>6} {'Snt':>4} {'Last':>7} {'Avg':>7} {'Best':>7} {'Wrst':>7} {'StDev':>6}",
            "-" * 92,
        ]
        for h in hops:
            ip_lbl = f"{h['ip']}" if h.get("hostname") in ("", h["ip"]) else f"{h['hostname']} ({h['ip']})"
            last_s = f"{h['last_ms']:.1f}" if h.get("last_ms") is not None else "---"
            lines.append(
                f"{h['hop']:>3}. {ip_lbl[:34]:<34} {h['loss_percent']:>5.1f}% {h['sent']:>4d} "
                f"{last_s:>7} {h['avg_ms']:>7.1f} {h['best_ms']:>7.1f} {h['worst_ms']:>7.1f} {h['stdev_ms']:>6.1f}"
            )
        return "\n".join(lines)

    @classmethod
    def run_quick_report(
        cls,
        target: str,
        *,
        rounds: int = 3,
        mode: str = "icmp",
        port: int = 443,
        max_hops: int = 20,
    ) -> dict[str, Any]:
        sess = MtrSession(target, mode=mode, port=port, max_hops=max_hops, resolve_ptr=False)
        snap: dict[str, Any] = {}
        for _ in range(max(1, min(10, int(rounds)))):
            snap = sess.run_cycle()
        return snap
