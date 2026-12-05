# -*- coding: utf-8 -*-
"""零新增依赖 Docker 容器与镜像管理服务（原生 Unix Socket HTTP 直连 + docker CLI JSON 双通道降级）。"""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any, Optional


class _UnixHTTPConnection(http.client.HTTPConnection):
    """通过本机 Unix Domain Socket 访问 Docker Engine REST API 的零依赖连接器。"""

    def __init__(self, socket_path: str, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _fmt_size(num_bytes: float) -> str:
    val = float(max(0.0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def demux_docker_log_stream(raw: bytes) -> str:
    """解析 Docker Engine 非 TTY 容器日志的 8 字节多路复用流帧头；若为纯文本/TTY 流则直接解码。"""
    if not raw:
        return ""
    # 检查首帧是否符合 [stream_type(0|1|2), 0, 0, 0, uint32_be_len]
    if len(raw) >= 8 and raw[0] in (0, 1, 2) and raw[1:4] == b"\x00\x00\x00":
        chunks: list[bytes] = []
        offset = 0
        total = len(raw)
        valid_frames = 0
        while offset + 8 <= total:
            stype = raw[offset]
            pad = raw[offset + 1 : offset + 4]
            if stype not in (0, 1, 2) or pad != b"\x00\x00\x00":
                break
            frame_len = struct.unpack(">I", raw[offset + 4 : offset + 8])[0]
            end = offset + 8 + frame_len
            if end > total:
                chunks.append(raw[offset + 8 :])
                valid_frames += 1
                offset = total
                break
            chunks.append(raw[offset + 8 : end])
            valid_frames += 1
            offset = end
        if valid_frames > 0 and offset == total:
            return b"".join(chunks).decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


class DockerPanelService:
    """自动探测 Docker Desktop / OrbStack / Colima / Linux docker.sock 或 CLI 的轻量容器管理服务。"""

    def __init__(self, socket_path: Optional[str] = None) -> None:
        self._explicit_socket = socket_path

    def candidate_sockets(self) -> list[str]:
        if self._explicit_socket:
            return [self._explicit_socket]
        candidates: list[str] = []
        env_host = os.environ.get("DOCKER_HOST", "").strip()
        if env_host.startswith("unix://"):
            candidates.append(env_host[len("unix://") :])
        home = Path.home()
        candidates.extend(
            [
                "/var/run/docker.sock",
                str(home / ".orbstack/run/docker.sock"),
                str(home / ".colima/default/docker.sock"),
                str(home / ".docker/run/docker.sock"),
                str(home / ".rd/docker.sock"),
            ]
        )
        seen: set[str] = set()
        out: list[str] = []
        for p in candidates:
            if p and p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def _find_working_socket(self, timeout: float = 2.0) -> Optional[str]:
        if not hasattr(socket, "AF_UNIX"):
            return None
        for sock_path in self.candidate_sockets():
            if not os.path.exists(sock_path):
                continue
            try:
                status, _ = self._unix_request(sock_path, "GET", "/version", timeout=timeout)
                if 200 <= status < 300:
                    return sock_path
            except Exception:
                continue
        return None

    @staticmethod
    def _unix_request(
        sock_path: str,
        method: str,
        path: str,
        *,
        body: Optional[bytes] = None,
        timeout: float = 6.0,
    ) -> tuple[int, bytes]:
        conn = _UnixHTTPConnection(sock_path, timeout=timeout)
        try:
            headers = {"Host": "localhost"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return int(resp.status), data
        finally:
            conn.close()

    @staticmethod
    def _run_cli(args: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
        docker_bin = shutil.which("docker")
        if not docker_bin:
            raise RuntimeError("未找到本机 Docker Socket，且 PATH 中未安装 docker CLI")
        return subprocess.run(
            [docker_bin, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def probe_status(self) -> dict[str, Any]:
        sock_path = self._find_working_socket(timeout=1.8)
        if sock_path:
            try:
                _, raw = self._unix_request(sock_path, "GET", "/version", timeout=2.5)
                ver = json.loads(raw.decode("utf-8", errors="replace"))
                return {
                    "available": True,
                    "backend": "unix_socket",
                    "endpoint": sock_path,
                    "version": str(ver.get("Version") or ""),
                    "api_version": str(ver.get("ApiVersion") or ""),
                    "os_arch": f"{ver.get('Os', '')}/{ver.get('Arch', '')}".strip("/"),
                }
            except Exception as exc:
                return {"available": False, "reason": str(exc)}

        docker_bin = shutil.which("docker")
        if docker_bin:
            try:
                cp = self._run_cli(["version", "--format", "{{json .Server}}"], timeout=3.0)
                if cp.returncode == 0 and cp.stdout.strip():
                    srv = json.loads(cp.stdout.strip())
                    if isinstance(srv, dict) and srv.get("Version"):
                        return {
                            "available": True,
                            "backend": "cli",
                            "endpoint": docker_bin,
                            "version": str(srv.get("Version") or ""),
                            "api_version": str(srv.get("ApiVersion") or ""),
                            "os_arch": f"{srv.get('Os', '')}/{srv.get('Arch', '')}".strip("/"),
                        }
                err_txt = (cp.stderr or cp.stdout or "Docker 守护进程未启动").strip()
                return {"available": False, "reason": err_txt}
            except Exception as exc:
                return {"available": False, "reason": str(exc)}

        return {
            "available": False,
            "reason": "未检测到正在运行的 Docker / OrbStack / Colima 守护进程",
        }

    def list_containers(self, *, all_containers: bool = True) -> list[dict[str, Any]]:
        sock_path = self._find_working_socket(timeout=2.0)
        if sock_path:
            q = "1" if all_containers else "0"
            status, raw = self._unix_request(sock_path, "GET", f"/containers/json?all={q}", timeout=5.0)
            if status >= 400:
                raise RuntimeError(f"Docker API 错误 ({status}): {raw.decode('utf-8', errors='replace')}")
            items = json.loads(raw.decode("utf-8", errors="replace"))
            out: list[dict[str, Any]] = []
            for c in items:
                cid = str(c.get("Id") or "")
                names = [str(n).lstrip("/") for n in (c.get("Names") or [])]
                ports_list: list[str] = []
                for p in c.get("Ports") or []:
                    if isinstance(p, dict):
                        pub = p.get("PublicPort")
                        priv = p.get("PrivatePort")
                        typ = p.get("Type", "tcp")
                        if pub:
                            ports_list.append(f"{pub}->{priv}/{typ}")
                        elif priv:
                            ports_list.append(f"{priv}/{typ}")
                out.append(
                    {
                        "id": cid[:12],
                        "full_id": cid,
                        "name": names[0] if names else cid[:12],
                        "image": str(c.get("Image") or ""),
                        "state": str(c.get("State") or "unknown").lower(),
                        "status": str(c.get("Status") or ""),
                        "ports": ", ".join(ports_list[:4]),
                        "created": int(c.get("Created") or 0),
                    }
                )
            out.sort(key=lambda r: (r["state"] != "running", r["name"]))
            return out

        args = ["ps", "--format", "{{json .}}"]
        if all_containers:
            args.insert(1, "-a")
        cp = self._run_cli(args)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "docker ps 执行失败").strip())
        out = []
        for line in cp.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            cid = str(obj.get("ID") or "")
            state = str(obj.get("State") or "").lower()
            out.append(
                {
                    "id": cid[:12],
                    "full_id": cid,
                    "name": str(obj.get("Names") or cid[:12]),
                    "image": str(obj.get("Image") or ""),
                    "state": state or ("running" if "up" in str(obj.get("Status", "")).lower() else "exited"),
                    "status": str(obj.get("Status") or ""),
                    "ports": str(obj.get("Ports") or ""),
                    "created": 0,
                }
            )
        out.sort(key=lambda r: (r["state"] != "running", r["name"]))
        return out

    def list_images(self) -> list[dict[str, Any]]:
        sock_path = self._find_working_socket(timeout=2.0)
        if sock_path:
            status, raw = self._unix_request(sock_path, "GET", "/images/json", timeout=5.0)
            if status >= 400:
                raise RuntimeError(f"Docker API 错误 ({status})")
            items = json.loads(raw.decode("utf-8", errors="replace"))
            out: list[dict[str, Any]] = []
            for img in items:
                iid = str(img.get("Id") or "").replace("sha256:", "")[:12]
                tags = img.get("RepoTags") or ["<none>:<none>"]
                size_b = int(img.get("Size") or 0)
                created_ts = int(img.get("Created") or 0)
                created_str = dt.datetime.fromtimestamp(created_ts).strftime("%Y-%m-%d") if created_ts > 0 else "-"
                out.append(
                    {
                        "id": iid,
                        "repo_tag": str(tags[0]) if tags else "<none>:<none>",
                        "all_tags": [str(t) for t in tags],
                        "size_bytes": size_b,
                        "size_human": _fmt_size(size_b),
                        "created": created_str,
                    }
                )
            return out

        cp = self._run_cli(["images", "--format", "{{json .}}"])
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "docker images 执行失败").strip())
        out = []
        for line in cp.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            repo = str(obj.get("Repository") or "<none>")
            tag = str(obj.get("Tag") or "<none>")
            out.append(
                {
                    "id": str(obj.get("ID") or "")[:12],
                    "repo_tag": f"{repo}:{tag}",
                    "all_tags": [f"{repo}:{tag}"],
                    "size_bytes": 0,
                    "size_human": str(obj.get("Size") or "-"),
                    "created": str(obj.get("CreatedSince") or "-"),
                }
            )
        return out

    @staticmethod
    def compute_stats_metrics(stats_json: dict[str, Any]) -> dict[str, Any]:
        """根据 Docker Engine /stats JSON 计算精确的 CPU % 与内存占用。"""
        cpu_pct = 0.0
        try:
            cpu_stats = stats_json.get("cpu_stats") or {}
            precpu = stats_json.get("precpu_stats") or {}
            cpu_delta = float((cpu_stats.get("cpu_usage") or {}).get("total_usage", 0)) - float(
                (precpu.get("cpu_usage") or {}).get("total_usage", 0)
            )
            sys_delta = float(cpu_stats.get("system_cpu_usage", 0)) - float(precpu.get("system_cpu_usage", 0))
            online_cpus = int(
                cpu_stats.get("online_cpus")
                or len((cpu_stats.get("cpu_usage") or {}).get("percpu_usage") or [])
                or 1
            )
            if cpu_delta > 0.0 and sys_delta > 0.0:
                cpu_pct = round((cpu_delta / sys_delta) * online_cpus * 100.0, 2)
        except Exception:
            cpu_pct = 0.0

        mem_stats = stats_json.get("memory_stats") or {}
        raw_usage = int(mem_stats.get("usage") or 0)
        inactive = int((mem_stats.get("stats") or {}).get("inactive_file") or 0)
        mem_used = max(0, raw_usage - inactive)
        mem_limit = int(mem_stats.get("limit") or 0)
        mem_pct = round((mem_used / mem_limit) * 100.0, 2) if mem_limit > 0 else 0.0
        return {
            "cpu_percent": cpu_pct,
            "mem_used": mem_used,
            "mem_limit": mem_limit,
            "mem_used_human": _fmt_size(mem_used),
            "mem_limit_human": _fmt_size(mem_limit),
            "mem_percent": mem_pct,
        }

    def inspect_container(self, container_id: str, *, include_stats: bool = True) -> dict[str, Any]:
        cid = urllib.parse.quote(container_id.strip(), safe="")
        sock_path = self._find_working_socket(timeout=2.0)
        raw_inspect: dict[str, Any] = {}
        stats_summary = {"cpu_percent": 0.0, "mem_used_human": "-", "mem_limit_human": "-", "mem_percent": 0.0}

        if sock_path:
            status, body = self._unix_request(sock_path, "GET", f"/containers/{cid}/json", timeout=5.0)
            if status >= 400:
                raise RuntimeError(f"无法读取容器详情 ({status})")
            raw_inspect = json.loads(body.decode("utf-8", errors="replace"))
            is_running = bool((raw_inspect.get("State") or {}).get("Running"))
            if include_stats and is_running:
                try:
                    st_code, st_body = self._unix_request(
                        sock_path, "GET", f"/containers/{cid}/stats?stream=false", timeout=4.0
                    )
                    if 200 <= st_code < 300:
                        stats_summary = self.compute_stats_metrics(json.loads(st_body.decode("utf-8", errors="replace")))
                except Exception:
                    pass
        else:
            cp = self._run_cli(["inspect", container_id])
            if cp.returncode != 0:
                raise RuntimeError((cp.stderr or "docker inspect 失败").strip())
            arr = json.loads(cp.stdout)
            raw_inspect = arr[0] if isinstance(arr, list) and arr else {}

        state_obj = raw_inspect.get("State") or {}
        cfg_obj = raw_inspect.get("Config") or {}
        net_obj = raw_inspect.get("NetworkSettings") or {}
        mounts_raw = raw_inspect.get("Mounts") or []

        ip_addr = str(net_obj.get("IPAddress") or "")
        if not ip_addr and isinstance(net_obj.get("Networks"), dict):
            for net_info in net_obj["Networks"].values():
                if isinstance(net_info, dict) and net_info.get("IPAddress"):
                    ip_addr = str(net_info["IPAddress"])
                    break

        ports_map: list[str] = []
        ports_dict = net_obj.get("Ports") or {}
        if isinstance(ports_dict, dict):
            for cport, bindings in ports_dict.items():
                if isinstance(bindings, list) and bindings:
                    for b in bindings:
                        if isinstance(b, dict):
                            ports_map.append(f"{b.get('HostIp', '0.0.0.0')}:{b.get('HostPort', '')} -> {cport}")
                else:
                    ports_map.append(str(cport))

        mounts = [
            f"{m.get('Source', '')} -> {m.get('Destination', '')} ({'rw' if m.get('RW', True) else 'ro'})"
            for m in mounts_raw
            if isinstance(m, dict)
        ]
        env_list = [str(e) for e in (cfg_obj.get("Env") or [])]

        return {
            "id": str(raw_inspect.get("Id") or container_id)[:12],
            "name": str(raw_inspect.get("Name") or container_id).lstrip("/"),
            "image": str(cfg_obj.get("Image") or ""),
            "state": str(state_obj.get("Status") or "unknown"),
            "running": bool(state_obj.get("Running")),
            "started_at": str(state_obj.get("StartedAt") or ""),
            "restart_count": int(raw_inspect.get("RestartCount") or 0),
            "ip_address": ip_addr or "-",
            "ports": ports_map,
            "mounts": mounts,
            "env": env_list,
            "stats": stats_summary,
            "raw": raw_inspect,
        }

    def get_container_logs(self, container_id: str, *, tail: int = 200) -> str:
        cid = urllib.parse.quote(container_id.strip(), safe="")
        tail_n = max(10, min(5000, int(tail)))
        sock_path = self._find_working_socket(timeout=2.0)
        if sock_path:
            status, raw = self._unix_request(
                sock_path,
                "GET",
                f"/containers/{cid}/logs?stdout=1&stderr=1&tail={tail_n}",
                timeout=6.0,
            )
            if status >= 400:
                raise RuntimeError(f"获取容器日志失败 ({status})")
            return demux_docker_log_stream(raw)

        cp = self._run_cli(["logs", "--tail", str(tail_n), container_id], timeout=6.0)
        return (cp.stdout or "") + (("\n" + cp.stderr) if cp.stderr else "")

    def container_action(self, container_id: str, action: str) -> dict[str, Any]:
        act = action.strip().lower()
        if act not in ("start", "stop", "restart"):
            raise ValueError(f"不支持的容器操作: {action}")
        cid = urllib.parse.quote(container_id.strip(), safe="")
        sock_path = self._find_working_socket(timeout=2.0)
        if sock_path:
            status, raw = self._unix_request(sock_path, "POST", f"/containers/{cid}/{act}", timeout=15.0)
            if status >= 400 and status != 304:
                raise RuntimeError(f"容器 {act} 失败 ({status}): {raw.decode('utf-8', errors='replace')}")
            return {"ok": True, "container_id": container_id, "action": act}

        cp = self._run_cli([act, container_id], timeout=15.0)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or f"docker {act} 执行失败").strip())
        return {"ok": True, "container_id": container_id, "action": act}

    def prune_dangling_images(self) -> dict[str, Any]:
        sock_path = self._find_working_socket(timeout=2.0)
        if sock_path:
            status, raw = self._unix_request(sock_path, "POST", "/images/prune", timeout=15.0)
            if status >= 400:
                raise RuntimeError(f"清理镜像失败 ({status})")
            parsed = json.loads(raw.decode("utf-8", errors="replace") or "{}")
            reclaimed = int(parsed.get("SpaceReclaimed") or 0)
            deleted_cnt = len(parsed.get("ImagesDeleted") or [])
            return {"ok": True, "deleted_count": deleted_cnt, "reclaimed_human": _fmt_size(reclaimed)}

        cp = self._run_cli(["image", "prune", "-f"], timeout=15.0)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "docker image prune 失败").strip())
        return {"ok": True, "deleted_count": 0, "reclaimed_human": cp.stdout.strip() or "0 B"}
