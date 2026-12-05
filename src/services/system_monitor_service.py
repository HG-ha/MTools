# -*- coding: utf-8 -*-
"""零新增依赖系统实时监控服务（基于 psutil 采集 CPU 分核、内存、实时网速、磁盘读写、网卡 IP 与 Top 进程）。"""

from __future__ import annotations

import os
import platform
import signal
import socket
import threading
import time
from typing import Any, Optional

import psutil


def format_bytes(num: float) -> str:
    val = float(max(0.0, num))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def format_rate(bps: float) -> str:
    return f"{format_bytes(bps)}/s"


def format_uptime(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}天 {hours}小时 {mins}分"
    if hours > 0:
        return f"{hours}小时 {mins}分"
    return f"{mins}分"


class SystemMonitorService:
    """本机系统资源快照、速率差分计算、网卡 IP 枚举与进程管理服务。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_ts: Optional[float] = None
        self._last_net: Optional[tuple[int, int]] = None
        self._last_disk: Optional[tuple[int, int]] = None
        # 预热一次非阻塞 CPU 计数基线
        try:
            psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            pass

    def sample_snapshot(
        self,
        *,
        top_n: int = 30,
        sort_by: str = "cpu",
        query: str = "",
    ) -> dict[str, Any]:
        now = time.monotonic()

        # 1. CPU 总负载与分核负载
        try:
            per_cpu = [round(float(x), 1) for x in psutil.cpu_percent(interval=None, percpu=True)]
        except Exception:
            per_cpu = []
        cpu_total = round(sum(per_cpu) / len(per_cpu), 1) if per_cpu else round(float(psutil.cpu_percent(interval=None)), 1)
        logical_cores = psutil.cpu_count(logical=True) or len(per_cpu) or 1
        physical_cores = psutil.cpu_count(logical=False) or logical_cores

        load_avg: Optional[tuple[float, float, float]] = None
        if hasattr(os, "getloadavg"):
            try:
                la = os.getloadavg()
                load_avg = (round(la[0], 2), round(la[1], 2), round(la[2], 2))
            except Exception:
                load_avg = None

        # 2. 物理内存与交换分区
        vm = psutil.virtual_memory()
        sm = psutil.swap_memory()

        # 3. 根目录磁盘空间 + 实时网络/磁盘吞吐速率差分
        try:
            root_path = os.path.abspath(os.sep)
            du = psutil.disk_usage(root_path)
            disk_used, disk_total, disk_free, disk_pct = int(du.used), int(du.total), int(du.free), round(float(du.percent), 1)
        except Exception:
            disk_used = disk_total = disk_free = 0
            disk_pct = 0.0

        try:
            nio = psutil.net_io_counters()
            net_sent, net_recv = int(nio.bytes_sent), int(nio.bytes_recv)
        except Exception:
            net_sent = net_recv = 0

        try:
            dio = psutil.disk_io_counters()
            disk_read = int(dio.read_bytes) if dio else 0
            disk_write = int(dio.write_bytes) if dio else 0
        except Exception:
            disk_read = disk_write = 0

        with self._lock:
            dt = (now - self._last_ts) if self._last_ts is not None else 0.0
            if dt > 0.05 and self._last_net is not None:
                net_up_bps = max(0.0, (net_sent - self._last_net[0]) / dt)
                net_down_bps = max(0.0, (net_recv - self._last_net[1]) / dt)
            else:
                net_up_bps = 0.0
                net_down_bps = 0.0

            if dt > 0.05 and self._last_disk is not None:
                disk_read_bps = max(0.0, (disk_read - self._last_disk[0]) / dt)
                disk_write_bps = max(0.0, (disk_write - self._last_disk[1]) / dt)
            else:
                disk_read_bps = 0.0
                disk_write_bps = 0.0

            self._last_ts = now
            self._last_net = (net_sent, net_recv)
            self._last_disk = (disk_read, disk_write)

        # 4. 电池与开机运行时长
        battery_info: Optional[dict[str, Any]] = None
        try:
            bat = psutil.sensors_battery()
            if bat is not None:
                battery_info = {
                    "percent": round(float(bat.percent), 1),
                    "power_plugged": bool(bat.power_plugged),
                    "secsleft": int(bat.secsleft) if bat.secsleft and bat.secsleft > 0 else None,
                }
        except Exception:
            battery_info = None

        try:
            uptime_sec = max(0.0, time.time() - float(psutil.boot_time()))
        except Exception:
            uptime_sec = 0.0

        # 5. 网卡接口与 IP 列表
        interfaces = self.list_network_interfaces()

        # 6. Top 进程列表
        processes = self.list_top_processes(top_n=top_n, sort_by=sort_by, query=query)

        return {
            "hostname": socket.gethostname(),
            "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "uptime_seconds": int(uptime_sec),
            "uptime_human": format_uptime(uptime_sec),
            "cpu": {
                "total_percent": cpu_total,
                "per_core_percent": per_cpu,
                "logical_cores": logical_cores,
                "physical_cores": physical_cores,
                "load_avg": load_avg,
            },
            "memory": {
                "used": int(vm.used),
                "total": int(vm.total),
                "available": int(vm.available),
                "percent": round(float(vm.percent), 1),
                "used_human": format_bytes(vm.used),
                "total_human": format_bytes(vm.total),
                "available_human": format_bytes(vm.available),
            },
            "swap": {
                "used": int(sm.used),
                "total": int(sm.total),
                "percent": round(float(sm.percent), 1),
                "used_human": format_bytes(sm.used),
                "total_human": format_bytes(sm.total),
            },
            "disk": {
                "used": disk_used,
                "total": disk_total,
                "free": disk_free,
                "percent": disk_pct,
                "used_human": format_bytes(disk_used),
                "total_human": format_bytes(disk_total),
                "free_human": format_bytes(disk_free),
                "read_bps": round(disk_read_bps, 1),
                "write_bps": round(disk_write_bps, 1),
                "read_rate": format_rate(disk_read_bps),
                "write_rate": format_rate(disk_write_bps),
            },
            "network": {
                "bytes_sent": net_sent,
                "bytes_recv": net_recv,
                "sent_human": format_bytes(net_sent),
                "recv_human": format_bytes(net_recv),
                "up_bps": round(net_up_bps, 1),
                "down_bps": round(net_down_bps, 1),
                "up_rate": format_rate(net_up_bps),
                "down_rate": format_rate(net_down_bps),
            },
            "battery": battery_info,
            "interfaces": interfaces,
            "processes": processes,
        }

    @staticmethod
    def list_network_interfaces() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            addrs_map = psutil.net_if_addrs()
            stats_map = psutil.net_if_stats()
        except Exception:
            return out

        af_link = getattr(psutil, "AF_LINK", -1)
        for name, addr_list in addrs_map.items():
            ipv4: list[str] = []
            ipv6: list[str] = []
            mac = ""
            for snic in addr_list:
                fam = snic.family
                addr = str(snic.address or "")
                if not addr:
                    continue
                if fam == socket.AF_INET:
                    ipv4.append(addr)
                elif fam == socket.AF_INET6:
                    ipv6.append(addr.split("%")[0])
                elif fam == af_link and len(addr) >= 11:
                    mac = addr
            st = stats_map.get(name)
            is_up = bool(st.isup) if st else bool(ipv4 or ipv6)
            speed_mbps = int(st.speed) if st and st.speed else 0
            if not ipv4 and not ipv6 and not is_up:
                continue
            out.append(
                {
                    "name": name,
                    "is_up": is_up,
                    "speed_mbps": speed_mbps,
                    "ipv4": ipv4,
                    "ipv6": ipv6,
                    "mac": mac,
                }
            )
        out.sort(key=lambda item: (not item["is_up"], not bool(item["ipv4"]), item["name"] == "lo0", item["name"]))
        return out

    @staticmethod
    def list_top_processes(
        *,
        top_n: int = 30,
        sort_by: str = "cpu",
        query: str = "",
    ) -> list[dict[str, Any]]:
        kw = (query or "").strip().lower()
        rows: list[dict[str, Any]] = []
        attrs = ["pid", "name", "username", "cpu_percent", "memory_info", "status"]
        try:
            for proc in psutil.process_iter(attrs):
                try:
                    info = proc.info
                    pid = int(info.get("pid") or 0)
                    name = str(info.get("name") or f"pid-{pid}")
                    user = str(info.get("username") or "")
                    if kw and kw not in name.lower() and kw not in str(pid) and kw not in user.lower():
                        continue
                    cpu_pct = round(float(info.get("cpu_percent") or 0.0), 1)
                    mem_info = info.get("memory_info")
                    rss_bytes = int(getattr(mem_info, "rss", 0) or 0)
                    rss_mb = round(rss_bytes / (1024 * 1024), 1)
                    rows.append(
                        {
                            "pid": pid,
                            "name": name,
                            "username": user.split("\\")[-1],
                            "cpu_percent": cpu_pct,
                            "rss_bytes": rss_bytes,
                            "rss_mb": rss_mb,
                            "status": str(info.get("status") or ""),
                        }
                    )
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
        except Exception:
            return []

        if sort_by == "memory":
            rows.sort(key=lambda r: (r["rss_bytes"], r["cpu_percent"]), reverse=True)
        else:
            rows.sort(key=lambda r: (r["cpu_percent"], r["rss_bytes"]), reverse=True)
        return rows[: max(1, int(top_n))]

    @staticmethod
    def terminate_process(pid: int, *, force: bool = False) -> dict[str, Any]:
        target_pid = int(pid)
        if target_pid <= 1:
            raise ValueError("禁止结束系统内核或 init 进程")
        if target_pid == os.getpid():
            raise ValueError("禁止结束当前 MTools 自身进程")
        proc = psutil.Process(target_pid)
        name = proc.name()
        if force:
            proc.kill()
            action = "SIGKILL 强制结束"
        else:
            proc.terminate()
            action = "SIGTERM 请求退出"
        return {"ok": True, "pid": target_pid, "name": name, "action": action, "signal": int(signal.SIGKILL if force else signal.SIGTERM)}
