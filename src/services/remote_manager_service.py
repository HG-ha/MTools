# -*- coding: utf-8 -*-
"""远程主机与连接管理服务（SSH / RDP / VNC，零新增依赖）。

提供：
- 加密主机与 SSH 隧道资产库（复用 ConfigService 机器密钥 + Fernet，磁盘无明文密码）
- OpenSSH ~/.ssh/config 双向解析与导入导出
- SSH 跨平台原生终端一键连接、非交互快捷命令巡检、公钥分发命令、端口转发隧道进程管理 (-L / -R / -D)
- RDP 标准 .rdp 文件生成/解析与原生客户端拉起（Windows mstsc / macOS Windows App / Linux xfreerdp）
- VNC 原生客户端拉起（macOS 内置屏幕共享 vnc:// / Windows & Linux VNC Viewer）及一键经由 SSH 隧道加密转发
- 多主机并发 TCP 探活与延迟测量
"""

from __future__ import annotations

import atexit
import base64
import concurrent.futures
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from services.config_service import ConfigService


DEFAULT_PORTS = {
    "ssh": 22,
    "ftp": 21,
    "rdp": 3389,
    "vnc": 5900,
    "ipmi": 623,
    "serial": 115200,
}


class RemoteManagerService:
    """SSH / RDP / VNC 统一远程主机与隧道管理服务。"""

    _TUNNEL_LOCK = threading.RLock()
    _ACTIVE_TUNNELS: dict[str, dict[str, Any]] = {}
    _ATEXIT_REGISTERED = False

    def __init__(self, config_service: Optional[ConfigService] = None, store_path: Optional[Path] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(store_path) if store_path else (Path(base) / "remote_hosts.dat")
        self._lock = threading.RLock()
        self._data: dict[str, list[dict[str, Any]]] = self._load()
        self._ensure_atexit()

    @classmethod
    def _ensure_atexit(cls) -> None:
        if not cls._ATEXIT_REGISTERED:
            cls._ATEXIT_REGISTERED = True
            atexit.register(cls.stop_all_tunnels)

    # ── 加密存储（复用 ConfigService 快速缓存 Fernet 密钥） ──

    def _get_crypto(self) -> tuple[str, bytes]:
        if self.config_service is not None:
            return self.config_service._secret_key, self.config_service._get_write_salt()
        secret = ConfigService._derive_secret_key()
        with ConfigService._CACHE_LOCK:
            salt = ConfigService._DEFAULT_SALT_CACHE.get(secret)
            if salt is None:
                salt = os.urandom(16)
                ConfigService._DEFAULT_SALT_CACHE[secret] = salt
        return secret, salt

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        empty: dict[str, list[dict[str, Any]]] = {"hosts": [], "tunnels": []}
        if not self.store_path.is_file():
            return empty
        try:
            raw_text = self.store_path.read_text(encoding="utf-8").strip()
            if not raw_text:
                return empty
            # 兼容明文 JSON（若用户手动放置）
            if raw_text.startswith("{"):
                parsed = json.loads(raw_text)
            else:
                raw = base64.urlsafe_b64decode(raw_text)
                secret, _ = self._get_crypto()
                salt, token = raw[:16], raw[16:]
                fernet = ConfigService._get_fernet(secret, salt)
                parsed = json.loads(fernet.decrypt(token).decode("utf-8"))
            if isinstance(parsed, dict):
                return {
                    "hosts": list(parsed.get("hosts") or []),
                    "tunnels": list(parsed.get("tunnels") or []),
                }
        except Exception:
            pass
        return empty

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, indent=2).encode("utf-8")
        secret, salt = self._get_crypto()
        fernet = ConfigService._get_fernet(secret, salt)
        encrypted = base64.urlsafe_b64encode(salt + fernet.encrypt(payload)).decode()
        tmp = self.store_path.with_name(f"{self.store_path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(encrypted, encoding="utf-8")
        os.replace(tmp, self.store_path)

    # ── 主机资产 CRUD ──

    @staticmethod
    def _normalize_host(item: dict[str, Any], existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        proto = str(item.get("protocol", (existing or {}).get("protocol", "ssh"))).lower().strip()
        if proto not in DEFAULT_PORTS:
            proto = "ssh"
        try:
            port = int(item.get("port", (existing or {}).get("port", DEFAULT_PORTS[proto])))
            max_port = 4000000 if proto == "serial" else 65535
            if not (1 <= port <= max_port):
                port = DEFAULT_PORTS[proto]
        except Exception:
            port = DEFAULT_PORTS[proto]

        host = str(item.get("host", (existing or {}).get("host", ""))).strip()
        name = str(item.get("name", (existing or {}).get("name", ""))).strip() or host or "未命名主机"
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rdp_defaults = {
            "fullscreen": True,
            "width": 1920,
            "height": 1080,
            "clipboard": True,
            "drives": False,
            "smart_sizing": True,
            "domain": "",
            "gateway": "",
        }
        rdp_opts = dict(rdp_defaults)
        if existing and isinstance(existing.get("rdp_options"), dict):
            rdp_opts.update(existing["rdp_options"])
        if isinstance(item.get("rdp_options"), dict):
            rdp_opts.update(item["rdp_options"])

        ftp_defaults = {
            "tls": False,
            "passive": True,
            "encoding": "auto",
            "initial_dir": "/",
        }
        ftp_opts = dict(ftp_defaults)
        if existing and isinstance(existing.get("ftp_options"), dict):
            ftp_opts.update(existing["ftp_options"])
        if isinstance(item.get("ftp_options"), dict):
            ftp_opts.update(item["ftp_options"])

        ipmi_defaults = {
            "transport": "auto",  # "auto" | "ipmi2" | "redfish"
            "cipher_suite": "auto",  # "auto" | "17" | "3" | "1"
            "privilege": "admin",  # "admin" | "operator" | "user"
            "redfish_port": 443,
            "verify_tls": False,
            "web_url": "",
        }
        ipmi_opts = dict(ipmi_defaults)
        if existing and isinstance(existing.get("ipmi_options"), dict):
            ipmi_opts.update(existing["ipmi_options"])
        if isinstance(item.get("ipmi_options"), dict):
            ipmi_opts.update(item["ipmi_options"])
        try:
            rp = int(ipmi_opts.get("redfish_port") or 443)
            ipmi_opts["redfish_port"] = rp if 1 <= rp <= 65535 else 443
        except Exception:
            ipmi_opts["redfish_port"] = 443
        if str(ipmi_opts.get("transport") or "auto").lower() not in ("auto", "ipmi2", "redfish"):
            ipmi_opts["transport"] = "auto"
        if str(ipmi_opts.get("cipher_suite") or "auto") not in ("auto", "17", "3", "1"):
            ipmi_opts["cipher_suite"] = "auto"
        if str(ipmi_opts.get("privilege") or "admin").lower() not in ("admin", "administrator", "operator", "user"):
            ipmi_opts["privilege"] = "admin"
        ipmi_opts["verify_tls"] = bool(ipmi_opts.get("verify_tls", False))
        ipmi_opts["web_url"] = str(ipmi_opts.get("web_url") or "").strip()

        serial_defaults = {
            "baudrate": port if proto == "serial" else 115200,
            "bytesize": 8,
            "parity": "N",
            "stopbits": 1,
            "flow_control": "none",
            "line_ending": "crlf",
            "encoding": "utf-8",
            "local_echo": False,
            "hex_send": False,
            "dtr": True,
            "rts": True,
        }
        serial_opts = dict(serial_defaults)
        if existing and isinstance(existing.get("serial_options"), dict):
            serial_opts.update(existing["serial_options"])
        if isinstance(item.get("serial_options"), dict):
            serial_opts.update(item["serial_options"])
        try:
            br = int(serial_opts.get("baudrate") or (port if proto == "serial" else 115200))
            serial_opts["baudrate"] = br if 110 <= br <= 4000000 else 115200
        except Exception:
            serial_opts["baudrate"] = 115200
        if proto == "serial":
            port = serial_opts["baudrate"]
        if int(serial_opts.get("bytesize") or 8) not in (5, 6, 7, 8):
            serial_opts["bytesize"] = 8
        else:
            serial_opts["bytesize"] = int(serial_opts.get("bytesize") or 8)
        if str(serial_opts.get("parity") or "N").upper() not in ("N", "E", "O"):
            serial_opts["parity"] = "N"
        else:
            serial_opts["parity"] = str(serial_opts.get("parity") or "N").upper()
        serial_opts["stopbits"] = 2 if int(serial_opts.get("stopbits") or 1) == 2 else 1
        if str(serial_opts.get("flow_control") or "none").lower() not in ("none", "rtscts", "xonxoff"):
            serial_opts["flow_control"] = "none"
        else:
            serial_opts["flow_control"] = str(serial_opts.get("flow_control") or "none").lower()
        if str(serial_opts.get("line_ending") or "crlf").lower() not in ("crlf", "lf", "cr", "none"):
            serial_opts["line_ending"] = "crlf"
        else:
            serial_opts["line_ending"] = str(serial_opts.get("line_ending") or "crlf").lower()
        serial_opts["encoding"] = str(serial_opts.get("encoding") or "utf-8").strip() or "utf-8"
        serial_opts["local_echo"] = bool(serial_opts.get("local_echo", False))
        serial_opts["hex_send"] = bool(serial_opts.get("hex_send", False))
        serial_opts["dtr"] = bool(serial_opts.get("dtr", True))
        serial_opts["rts"] = bool(serial_opts.get("rts", True))

        tags = item.get("tags", (existing or {}).get("tags", []))
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        elif isinstance(tags, list):
            tags = [str(t).strip() for t in tags if str(t).strip()]
        else:
            tags = []

        return {
            "id": str(item.get("id") or (existing or {}).get("id") or uuid.uuid4().hex[:10]),
            "name": name,
            "protocol": proto,
            "group": str(item.get("group", (existing or {}).get("group", "默认"))).strip() or "默认",
            "host": host,
            "port": port,
            "username": str(item.get("username", (existing or {}).get("username", ""))).strip(),
            "password": str(item.get("password", (existing or {}).get("password", ""))),
            "key_path": str(item.get("key_path", (existing or {}).get("key_path", ""))).strip(),
            "proxy_jump": str(item.get("proxy_jump", (existing or {}).get("proxy_jump", ""))).strip(),
            "extra_args": str(item.get("extra_args", (existing or {}).get("extra_args", ""))).strip(),
            "vnc_via_ssh_id": str(item.get("vnc_via_ssh_id", (existing or {}).get("vnc_via_ssh_id", ""))).strip(),
            "rdp_options": rdp_opts,
            "ftp_options": ftp_opts,
            "ipmi_options": ipmi_opts,
            "serial_options": serial_opts,
            "tags": tags,
            "notes": str(item.get("notes", (existing or {}).get("notes", ""))).strip(),
            "created_at": str((existing or {}).get("created_at") or now),
            "last_connected_at": str(item.get("last_connected_at", (existing or {}).get("last_connected_at", ""))),
        }

    def list_hosts(self, *, protocol: str = "all", group: str = "全部", query: str = "") -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(h) for h in self._data["hosts"]]
        p = (protocol or "all").lower().strip()
        if p in ("ssh", "ftp", "rdp", "vnc", "ipmi", "serial"):
            items = [h for h in items if h.get("protocol") == p]
        if group and group != "全部":
            items = [h for h in items if h.get("group") == group]
        q = (query or "").strip().lower()
        if q:
            items = [
                h for h in items
                if q in h.get("name", "").lower()
                or q in h.get("host", "").lower()
                or q in h.get("username", "").lower()
                or q in h.get("group", "").lower()
                or q in h.get("notes", "").lower()
                or any(q in t.lower() for t in h.get("tags", []))
            ]
        return items

    def list_groups(self) -> list[str]:
        with self._lock:
            groups = sorted({h.get("group", "默认") for h in self._data["hosts"] if h.get("group")})
        return ["全部"] + (groups or ["默认"])

    def get_host(self, host_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for h in self._data["hosts"]:
                if h.get("id") == host_id:
                    return dict(h)
        return None

    def save_host(self, item: dict[str, Any]) -> dict[str, Any]:
        if not str(item.get("host", "")).strip():
            raise ValueError("主机地址不能为空")
        with self._lock:
            hid = str(item.get("id") or "").strip()
            existing = None
            idx = -1
            if hid:
                for i, h in enumerate(self._data["hosts"]):
                    if h.get("id") == hid:
                        existing = h
                        idx = i
                        break
            normalized = self._normalize_host(item, existing)
            if idx >= 0:
                self._data["hosts"][idx] = normalized
            else:
                self._data["hosts"].insert(0, normalized)
            self._save()
            return dict(normalized)

    def delete_host(self, host_id: str) -> bool:
        with self._lock:
            before = len(self._data["hosts"])
            self._data["hosts"] = [h for h in self._data["hosts"] if h.get("id") != host_id]
            if len(self._data["hosts"]) < before:
                self._save()
                return True
            return False

    def mark_connected(self, host_id: str) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            for h in self._data["hosts"]:
                if h.get("id") == host_id:
                    h["last_connected_at"] = now
                    self._save()
                    return

    # ── 隧道配置 CRUD ──

    def list_tunnels(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self._data["tunnels"]]

    def save_tunnel(self, item: dict[str, Any]) -> dict[str, Any]:
        mode = str(item.get("mode", "local")).lower().strip()
        if mode not in ("local", "remote", "socks"):
            mode = "local"
        local_port = int(item.get("local_port", 10808))
        remote_port = int(item.get("remote_port", 0) or 0)
        if not (1 <= local_port <= 65535):
            raise ValueError("本地端口须在 1–65535 之间")
        if mode != "socks" and not (1 <= remote_port <= 65535):
            raise ValueError("目标端口须在 1–65535 之间")
        ssh_host_id = str(item.get("ssh_host_id", "")).strip()
        if not ssh_host_id:
            raise ValueError("请选择关联的 SSH 主机")

        tid = str(item.get("id") or uuid.uuid4().hex[:10])
        normalized = {
            "id": tid,
            "name": str(item.get("name", "")).strip() or f"{mode.upper()}:{local_port}",
            "ssh_host_id": ssh_host_id,
            "mode": mode,
            "bind_host": str(item.get("bind_host", "127.0.0.1")).strip() or "127.0.0.1",
            "local_port": local_port,
            "remote_host": str(item.get("remote_host", "127.0.0.1")).strip() or "127.0.0.1",
            "remote_port": remote_port,
        }
        with self._lock:
            for i, t in enumerate(self._data["tunnels"]):
                if t.get("id") == tid:
                    self._data["tunnels"][i] = normalized
                    self._save()
                    return dict(normalized)
            self._data["tunnels"].insert(0, normalized)
            self._save()
            return dict(normalized)

    def delete_tunnel(self, tunnel_id: str) -> bool:
        self.stop_tunnel(tunnel_id)
        with self._lock:
            before = len(self._data["tunnels"])
            self._data["tunnels"] = [t for t in self._data["tunnels"] if t.get("id") != tunnel_id]
            if len(self._data["tunnels"]) < before:
                self._save()
                return True
            return False

    # ── OpenSSH ~/.ssh/config 解析与导出 ──

    @staticmethod
    def parse_ssh_config(
        text: str,
        *,
        base_dir: Optional[Path] = None,
        _visited: Optional[set[Path]] = None,
    ) -> list[dict[str, Any]]:
        """解析 OpenSSH config 文本（支持 Include、IdentityFile ~ 展开、ProxyJump、多别名，自动忽略通配符）。"""
        hosts: list[dict[str, Any]] = []
        current_aliases: list[str] = []
        current_opts: dict[str, Any] = {}
        root_dir = Path(base_dir).expanduser() if base_dir is not None else (Path.home() / ".ssh")
        seen_files = _visited if _visited is not None else set()

        def _strip_quotes(raw_s: str) -> str:
            s = raw_s.strip()
            if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
                return s[1:-1].strip()
            return s

        def _resolve_identity_file(candidates: list[str]) -> str:
            if not candidates:
                return ""
            expanded = [str(Path(_strip_quotes(c)).expanduser()) for c in candidates if _strip_quotes(c)]
            if not expanded:
                return ""
            for ep in expanded:
                if Path(ep).is_file():
                    return ep
            return expanded[0]

        def _flush() -> None:
            if not current_aliases:
                return
            is_wildcard_block = any(a == "*" for a in current_aliases)
            if is_wildcard_block:
                for dk, dv in current_opts.items():
                    if dk == "_identity_files":
                        global_defaults.setdefault("_identity_files", []).extend(dv)
                    else:
                        global_defaults.setdefault(dk, dv)
            for alias in current_aliases:
                clean_alias = _strip_quotes(alias)
                if not clean_alias or any(ch in clean_alias for ch in ("*", "?", "!")):
                    continue
                eff_opts = dict(global_defaults)
                eff_id_files = list(current_opts.get("_identity_files") or []) + list(global_defaults.get("_identity_files") or [])
                eff_opts.update(current_opts)
                hostname = _strip_quotes(str(eff_opts.get("hostname") or clean_alias))
                try:
                    port = int(str(eff_opts.get("port", "22")).strip())
                except ValueError:
                    port = 22
                hosts.append({
                    "name": clean_alias,
                    "protocol": "ssh",
                    "group": "SSH Config",
                    "host": hostname,
                    "port": port,
                    "username": _strip_quotes(str(eff_opts.get("user", ""))),
                    "key_path": _resolve_identity_file(eff_id_files),
                    "proxy_jump": _strip_quotes(str(eff_opts.get("proxyjump", ""))),
                    "extra_args": "-A" if str(eff_opts.get("forwardagent", "")).lower() == "yes" else "",
                    "notes": f"来自 SSH Config ({clean_alias})",
                })

        global_defaults: dict[str, Any] = {}
        posix_split = os.name != "nt"

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "#" in line and '"' not in line and "'" not in line:
                line = line.split("#", 1)[0].strip()
            parts = re.split(r"[\s=]+", line, maxsplit=1)
            if len(parts) < 2:
                continue
            key, val = parts[0].lower(), parts[1].strip()
            if key == "include":
                try:
                    inc_patterns = shlex.split(val, posix=posix_split)
                except ValueError:
                    inc_patterns = val.split()
                for pat in inc_patterns:
                    exp_pat = Path(_strip_quotes(pat)).expanduser()
                    if exp_pat.is_absolute():
                        matches = sorted(Path(exp_pat.anchor).glob(str(exp_pat.relative_to(exp_pat.anchor))))
                    else:
                        matches = sorted(root_dir.glob(str(exp_pat)))
                    for inc_file in matches:
                        if not inc_file.is_file():
                            continue
                        try:
                            rp = inc_file.resolve()
                        except OSError:
                            continue
                        if rp in seen_files:
                            continue
                        seen_files.add(rp)
                        try:
                            sub_txt = rp.read_text(encoding="utf-8", errors="replace")
                            hosts.extend(
                                RemoteManagerService.parse_ssh_config(
                                    sub_txt,
                                    base_dir=rp.parent,
                                    _visited=seen_files,
                                )
                            )
                        except OSError:
                            pass
            elif key == "host":
                _flush()
                try:
                    current_aliases = [a for a in shlex.split(val, posix=posix_split) if a]
                except ValueError:
                    current_aliases = [a for a in val.split() if a]
                current_opts = {}
            elif key == "match":
                _flush()
                current_aliases = []
                current_opts = {}
            elif current_aliases:
                clean_v = _strip_quotes(val)
                if key == "identityfile":
                    current_opts.setdefault("_identity_files", []).append(clean_v)
                    if "identityfile" not in current_opts:
                        current_opts["identityfile"] = clean_v
                elif key not in current_opts:
                    current_opts[key] = clean_v

        _flush()
        # 去重同名 alias（按 OpenSSH 先匹配优先语义保留首次出现的有效定义）
        deduped: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for h in hosts:
            nm = h["name"]
            if nm not in seen_names:
                seen_names.add(nm)
                deduped.append(h)
        return deduped

    def preview_ssh_config(self, config_path: Optional[Path] = None) -> dict[str, Any]:
        """预览解析指定 ~/.ssh/config 文件并返回带是否已存在标记的候选主机列表。"""
        path = Path(config_path).expanduser() if config_path else (Path.home() / ".ssh" / "config")
        if not path.is_file():
            return {"hosts": [], "path": str(path), "error": f"未找到文件: {path}"}
        visited = {path.resolve()}
        parsed = self.parse_ssh_config(
            path.read_text(encoding="utf-8", errors="replace"),
            base_dir=path.parent,
            _visited=visited,
        )
        with self._lock:
            existing_map = {
                str(h.get("name") or ""): str(h.get("id") or "")
                for h in self._data["hosts"]
                if h.get("protocol") == "ssh"
            }
        enriched: list[dict[str, Any]] = []
        for item in parsed:
            ex_id = existing_map.get(item["name"], "")
            enriched.append({
                **item,
                "exists": bool(ex_id),
                "existing_id": ex_id,
            })
        return {"hosts": enriched, "path": str(path), "total_found": len(enriched)}

    def import_ssh_config(
        self,
        config_path: Optional[Path] = None,
        *,
        selected_names: Optional[set[str]] = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """从 ~/.ssh/config 导入 SSH 主机到加密资产库（支持勾选子集与覆盖同名已有配置）。"""
        path = Path(config_path).expanduser() if config_path else (Path.home() / ".ssh" / "config")
        if not path.is_file():
            return {"imported": 0, "updated": 0, "skipped": 0, "path": str(path), "error": f"未找到文件: {path}"}
        visited = {path.resolve()}
        parsed = self.parse_ssh_config(
            path.read_text(encoding="utf-8", errors="replace"),
            base_dir=path.parent,
            _visited=visited,
        )
        imported = 0
        updated = 0
        skipped = 0
        last_saved_id = ""
        with self._lock:
            existing_idx = {
                str(h.get("name") or ""): idx
                for idx, h in enumerate(self._data["hosts"])
                if h.get("protocol") == "ssh"
            }
            for item in parsed:
                nm = item["name"]
                if selected_names is not None and nm not in selected_names:
                    continue
                if nm in existing_idx:
                    if overwrite:
                        idx = existing_idx[nm]
                        prev = self._data["hosts"][idx]
                        merged = dict(prev)
                        merged.update(item)
                        merged["id"] = prev["id"]
                        if prev.get("group") and prev.get("group") != "默认":
                            merged["group"] = prev["group"]
                        norm_h = self._normalize_host(merged)
                        self._data["hosts"][idx] = norm_h
                        last_saved_id = norm_h["id"]
                        updated += 1
                    else:
                        skipped += 1
                    continue
                norm_h = self._normalize_host(item)
                self._data["hosts"].append(norm_h)
                existing_idx[nm] = len(self._data["hosts"]) - 1
                last_saved_id = norm_h["id"]
                imported += 1
            if imported or updated:
                self._save()
        return {
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
            "total_found": len(parsed),
            "last_saved_id": last_saved_id,
            "path": str(path),
        }

    def export_ssh_config(self, hosts: Optional[list[dict[str, Any]]] = None) -> str:
        """将 SSH 主机导出为标准 OpenSSH config 片段。"""
        items = hosts if hosts is not None else self.list_hosts(protocol="ssh")
        blocks = ["# Generated by MTools Remote Manager"]
        for h in items:
            if h.get("protocol") != "ssh" or not h.get("host"):
                continue
            alias = re.sub(r"\s+", "-", h.get("name") or h["host"])
            lines = [f"Host {alias}", f"    HostName {h['host']}"]
            if h.get("port") and int(h["port"]) != 22:
                lines.append(f"    Port {int(h['port'])}")
            if h.get("username"):
                lines.append(f"    User {h['username']}")
            if h.get("key_path"):
                lines.append(f"    IdentityFile {h['key_path']}")
            if h.get("proxy_jump"):
                lines.append(f"    ProxyJump {h['proxy_jump']}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks) + "\n"

    # ── SSH 命令构建、终端拉起、快捷命令执行与隧道进程管理 ──

    @staticmethod
    def build_ssh_command(host_item: dict[str, Any], remote_command: str = "") -> list[str]:
        cmd = ["ssh"]
        port = int(host_item.get("port") or 22)
        if port != 22:
            cmd.extend(["-p", str(port)])
        key_path = str(host_item.get("key_path") or "").strip()
        if key_path:
            cmd.extend(["-i", str(Path(key_path).expanduser())])
        proxy_jump = str(host_item.get("proxy_jump") or "").strip()
        if proxy_jump:
            cmd.extend(["-J", proxy_jump])
        extra = str(host_item.get("extra_args") or "").strip()
        if extra:
            try:
                cmd.extend(shlex.split(extra))
            except ValueError:
                cmd.extend(extra.split())
        user = str(host_item.get("username") or "").strip()
        host = str(host_item["host"]).strip()
        if host.startswith("-") or user.startswith("-"):
            raise ValueError("SSH 主机名或用户名不能以 '-' 开头")
        target = f"{user}@{host}" if user else host
        cmd.extend(["--", target])
        if remote_command:
            cmd.append(remote_command)
        return cmd

    @staticmethod
    def format_ssh_command(host_item: dict[str, Any], remote_command: str = "") -> str:
        return shlex.join(RemoteManagerService.build_ssh_command(host_item, remote_command))

    @staticmethod
    def build_ssh_copy_id_command(host_item: dict[str, Any], pubkey_path: str = "") -> str:
        pub = pubkey_path.strip()
        if not pub:
            for cand in ("id_ed25519.pub", "id_rsa.pub", "id_ecdsa.pub"):
                p = Path.home() / ".ssh" / cand
                if p.is_file():
                    pub = str(p)
                    break
        cmd = ["ssh-copy-id"]
        if pub:
            cmd.extend(["-i", pub])
        port = int(host_item.get("port") or 22)
        if port != 22:
            cmd.extend(["-p", str(port)])
        user = str(host_item.get("username") or "").strip()
        host = str(host_item["host"]).strip()
        if host.startswith("-") or user.startswith("-"):
            raise ValueError("SSH 主机名或用户名不能以 '-' 开头")
        target = f"{user}@{host}" if user else host
        cmd.extend(["--", target])
        return shlex.join(cmd)

    def launch_ssh_terminal(self, host_item: dict[str, Any], preferred_terminal: str = "auto") -> tuple[bool, str]:
        """调用系统原生终端拉起交互式 SSH 会话。"""
        cmd_str = self.format_ssh_command(host_item)
        if host_item.get("id"):
            self.mark_connected(host_item["id"])

        if sys.platform == "darwin":
            escaped = cmd_str.replace("\\", "\\\\").replace('"', '\\"')
            use_iterm = preferred_terminal == "iterm" or (
                preferred_terminal == "auto" and Path("/Applications/iTerm.app").exists()
            )
            if use_iterm:
                script = (
                    'tell application "iTerm"\n'
                    "  activate\n"
                    "  if (count of windows) = 0 then\n"
                    f'    create window with default profile command "{escaped}"\n'
                    "  else\n"
                    f'    tell current window to create tab with default profile command "{escaped}"\n'
                    "  end if\n"
                    "end tell"
                )
            else:
                script = (
                    'tell application "Terminal"\n'
                    "  activate\n"
                    f'  do script "{escaped}"\n'
                    "end tell"
                )
            try:
                proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=8)
                if proc.returncode == 0:
                    app_name = "iTerm2" if use_iterm else "Terminal"
                    return True, f"已在 {app_name} 中打开 SSH 会话：{cmd_str}"
                err_txt = proc.stderr.strip() or proc.stdout.strip()
                from utils.macos_permissions import is_automation_error, open_system_privacy_pane
                if is_automation_error(err_txt):
                    open_system_privacy_pane("automation")
                    return False, "缺少 macOS「自动化」权限以控制终端，已打开系统设置，请勾选允许后重试"
                return False, f"拉起终端失败: {err_txt}"
            except Exception as ex:
                return False, f"拉起终端失败: {ex}"

        if sys.platform == "win32":
            argv = self.build_ssh_command(host_item)
            try:
                if shutil.which("wt"):
                    subprocess.Popen(["wt", "new-tab", "--title", host_item.get("name", "SSH"), *argv])
                    return True, f"已在 Windows Terminal 中打开: {cmd_str}"
                if shutil.which("powershell"):
                    ps_cmd = "& " + " ".join("'" + a.replace("'", "''") + "'" for a in argv)
                    subprocess.Popen(["powershell", "-NoExit", "-Command", ps_cmd], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
                    return True, f"已在 PowerShell 中打开: {cmd_str}"
                subprocess.Popen(argv, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
                return True, f"已在命令行窗口打开: {cmd_str}"
            except Exception as ex:
                return False, f"拉起终端失败: {ex}"

        # Linux
        custom_term = ""
        if getattr(self, "config_service", None) is not None:
            custom_term = (self.config_service.get_config_value("custom_terminal_command", "") or "").strip()
        if custom_term:
            try:
                if "{cmd}" in custom_term:
                    argv_custom = shlex.split(custom_term.replace("{cmd}", shlex.quote(f"{cmd_str}; exec sh")))
                else:
                    parts = shlex.split(custom_term)
                    exe_base = Path(parts[0]).name if parts else ""
                    if exe_base in ("kitty", "foot"):
                        argv_custom = [*parts, "sh", "-c", f"{cmd_str}; exec sh"]
                    elif exe_base == "wezterm":
                        argv_custom = [*parts, "start", "--", "sh", "-c", f"{cmd_str}; exec sh"]
                    elif exe_base in ("gnome-terminal", "ptyxis", "kgx"):
                        argv_custom = [*parts, "--", "sh", "-c", f"{cmd_str}; exec sh"]
                    else:
                        argv_custom = [*parts, "-e", "sh", "-c", f"{cmd_str}; exec sh"]
                subprocess.Popen(argv_custom)
                return True, f"已在自定义终端 ({custom_term}) 中打开: {cmd_str}"
            except Exception as ex:
                logger.warning("自定义终端启动失败，回退自动探测: %s", ex)
        for term, args in (
            ("kitty", ["sh", "-c", f"{cmd_str}; exec sh"]),
            ("alacritty", ["-e", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("foot", ["sh", "-c", f"{cmd_str}; exec sh"]),
            ("wezterm", ["start", "--", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("ghostty", ["-e", f"sh -c {shlex.quote(cmd_str + '; exec sh')}"]),
            ("ptyxis", ["--", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("kgx", ["--", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("x-terminal-emulator", ["-e", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("gnome-terminal", ["--", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("konsole", ["-e", "sh", "-c", f"{cmd_str}; exec sh"]),
            ("xfce4-terminal", ["-e", f"sh -c {shlex.quote(cmd_str + '; exec sh')}"]),
            ("tilix", ["-e", f"sh -c {shlex.quote(cmd_str + '; exec sh')}"]),
            ("mate-terminal", ["-e", f"sh -c {shlex.quote(cmd_str + '; exec sh')}"]),
            ("lxterminal", ["-e", f"sh -c {shlex.quote(cmd_str + '; exec sh')}"]),
            ("xterm", ["-e", *self.build_ssh_command(host_item)]),
        ):
            if shutil.which(term):
                try:
                    subprocess.Popen([term, *args])
                    return True, f"已在 {term} 中打开: {cmd_str}"
                except Exception:
                    continue
        return False, f"未检测到系统终端，请手动执行: {cmd_str}"

    def run_ssh_command(
        self,
        host_item: dict[str, Any],
        command: str,
        timeout: int = 12,
        *,
        cwd: str = "",
    ) -> dict[str, Any]:
        """通过本机 ssh 执行远程命令（需已配置密钥或免密），支持跨命令保持与追踪远程工作目录 cwd。"""
        if not command.strip():
            return {"ok": False, "returncode": -1, "stdout": "", "stderr": "命令不能为空", "elapsed_ms": 0, "cwd": cwd}
        base = self.build_ssh_command(host_item)
        marker = "__MTOOLS_PWD_MARK__"
        remote_cmd = command
        if cwd:
            remote_cmd = f"cd {shlex.quote(cwd)} && {{ {command}\n}}"
        else:
            remote_cmd = f"{{ {command}\n}}"
        wrapped_cmd = f"{remote_cmd}; __m_rc=$?; printf '\\n{marker}:%s\\n' \"$PWD\"; exit $__m_rc"
        # 在 ssh 后插入非交互安全选项
        cmd = [
            base[0],
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=6",
            "-o", "StrictHostKeyChecking=accept-new",
            *base[1:],
            wrapped_cmd,
        ]
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(3, min(60, int(timeout))),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ms = round((time.perf_counter() - t0) * 1000, 1)
            raw_out = proc.stdout or ""
            new_cwd = cwd
            idx = raw_out.rfind(f"{marker}:")
            if idx != -1:
                tail = raw_out[idx + len(marker) + 1 :]
                pwd_line = tail.splitlines()[0].strip() if tail else ""
                if pwd_line:
                    new_cwd = pwd_line
                raw_out = raw_out[:idx].rstrip("\n")
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": raw_out,
                "stderr": proc.stderr,
                "elapsed_ms": ms,
                "cwd": new_cwd,
                "command": shlex.join(cmd),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"执行超时（>{timeout}s）", "elapsed_ms": timeout * 1000}
        except FileNotFoundError:
            return {"ok": False, "returncode": -1, "stdout": "", "stderr": "本机未找到 ssh 命令", "elapsed_ms": 0}
        except Exception as ex:
            return {"ok": False, "returncode": -1, "stdout": "", "stderr": str(ex), "elapsed_ms": 0}

    @staticmethod
    def build_tunnel_command(tunnel: dict[str, Any], ssh_host: dict[str, Any]) -> list[str]:
        base = RemoteManagerService.build_ssh_command(ssh_host)
        mode = tunnel.get("mode", "local")
        bind = tunnel.get("bind_host") or "127.0.0.1"
        lport = int(tunnel["local_port"])
        rhost = tunnel.get("remote_host") or "127.0.0.1"
        rport = int(tunnel.get("remote_port") or 0)
        opts = [
            "-N",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
        ]
        if mode == "local":
            opts.extend(["-L", f"{bind}:{lport}:{rhost}:{rport}"])
        elif mode == "remote":
            opts.extend(["-R", f"{bind}:{lport}:{rhost}:{rport}"])
        else:
            opts.extend(["-D", f"{bind}:{lport}"])
        return [base[0], *opts, *base[1:]]

    def start_tunnel(self, tunnel_id: str) -> tuple[bool, str]:
        tunnel = next((t for t in self.list_tunnels() if t["id"] == tunnel_id), None)
        if tunnel is None:
            return False, "未找到该隧道配置"
        ssh_host = self.get_host(tunnel["ssh_host_id"])
        if ssh_host is None:
            return False, "关联的 SSH 主机不存在"

        with self._TUNNEL_LOCK:
            existing = self._ACTIVE_TUNNELS.get(tunnel_id)
            if existing and existing["proc"].poll() is None:
                return True, f"隧道已在运行 (PID {existing['proc'].pid})"

        cmd = self.build_tunnel_command(tunnel, ssh_host)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            rc = None
            for _ in range(9):
                rc = proc.poll()
                if rc is not None:
                    break
                time.sleep(0.05)
            if rc is not None:
                err = ""
                try:
                    err = (proc.stderr.read() if proc.stderr else "").strip()
                except Exception:
                    pass
                finally:
                    if proc.stderr:
                        try:
                            proc.stderr.close()
                        except Exception:
                            pass
                return False, f"隧道启动失败 (退出码 {rc}): {err or '请检查免密密钥与端口占用'}"

            # 后台轻量排空 stderr 防止长时间运行撑满 64KB 系统管道导致 ssh 阻塞
            def _drain_stderr(p: subprocess.Popen) -> None:
                try:
                    if p.stderr:
                        for _ in p.stderr:
                            pass
                except Exception:
                    pass
                finally:
                    try:
                        if p.stderr:
                            p.stderr.close()
                    except Exception:
                        pass

            threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name=f"ssh-tunnel-drain-{tunnel_id}").start()
            with self._TUNNEL_LOCK:
                self._ACTIVE_TUNNELS[tunnel_id] = {
                    "proc": proc,
                    "started_at": datetime.now().strftime("%H:%M:%S"),
                    "command": shlex.join(cmd),
                }
            return True, f"隧道已启动 (PID {proc.pid})"
        except FileNotFoundError:
            return False, "本机未找到 ssh 可执行文件"
        except Exception as ex:
            return False, f"隧道启动异常: {ex}"

    @classmethod
    def stop_tunnel(cls, tunnel_id: str) -> bool:
        with cls._TUNNEL_LOCK:
            entry = cls._ACTIVE_TUNNELS.pop(tunnel_id, None)
        if not entry:
            return False
        proc = entry["proc"]
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
        except Exception:
            pass
        finally:
            for stream in (proc.stdout, proc.stderr, proc.stdin):
                if stream:
                    try:
                        stream.close()
                    except Exception:
                        pass
        return True

    @classmethod
    def stop_all_tunnels(cls) -> None:
        with cls._TUNNEL_LOCK:
            ids = list(cls._ACTIVE_TUNNELS.keys())
        for tid in ids:
            cls.stop_tunnel(tid)

    def list_tunnels_with_status(self) -> list[dict[str, Any]]:
        tunnels = self.list_tunnels()
        host_map = {h["id"]: h for h in self.list_hosts(protocol="ssh")}
        out = []
        with self._TUNNEL_LOCK:
            for t in tunnels:
                entry = self._ACTIVE_TUNNELS.get(t["id"])
                running = bool(entry and entry["proc"].poll() is None)
                if entry and not running:
                    self._ACTIVE_TUNNELS.pop(t["id"], None)
                host = host_map.get(t["ssh_host_id"])
                row = dict(t)
                row["running"] = running
                row["pid"] = entry["proc"].pid if running and entry else None
                row["started_at"] = entry["started_at"] if running and entry else ""
                row["ssh_host_name"] = host["name"] if host else "(主机已删除)"
                row["command_preview"] = shlex.join(self.build_tunnel_command(t, host)) if host else ""
                out.append(row)
        return out

    # ── RDP .rdp 文件生成/解析与原生客户端拉起 ──

    @staticmethod
    def generate_rdp_content(host_item: dict[str, Any]) -> str:
        def _clean(val: Any) -> str:
            return re.sub(r"[\r\n\x00]+", "", str(val or "")).strip()

        opts = host_item.get("rdp_options") or {}
        host = _clean(host_item["host"])
        port = int(host_item.get("port") or 3389)
        address = f"{host}:{port}" if port != 3389 else host
        fullscreen = bool(opts.get("fullscreen", True))
        width = int(opts.get("width") or 1920)
        height = int(opts.get("height") or 1080)
        user = _clean(host_item.get("username"))
        domain = _clean(opts.get("domain"))
        full_user = f"{domain}\\{user}" if (domain and user and "\\" not in user) else user
        lines = [
            f"full address:s:{address}",
            f"screen mode id:i:{2 if fullscreen else 1}",
            f"desktopwidth:i:{width}",
            f"desktopheight:i:{height}",
            f"smart sizing:i:{1 if opts.get('smart_sizing', True) else 0}",
            f"redirectclipboard:i:{1 if opts.get('clipboard', True) else 0}",
            "prompt for credentials:i:1",
            "administrative session:i:0",
            "negotiate security layer:i:1",
        ]
        if full_user:
            lines.append(f"username:s:{full_user}")
        if opts.get("drives"):
            lines.append("drivestoredirect:s:*")
        gateway = _clean(opts.get("gateway"))
        if gateway:
            lines.append(f"gatewayhostname:s:{gateway}")
            lines.append("gatewayusagemethod:i:1")
        return "\r\n".join(lines) + "\r\n"

    @staticmethod
    def parse_rdp_content(text: str, name_fallback: str = "导入的 RDP 主机") -> dict[str, Any]:
        kv: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            parts = line.split(":", 2)
            if len(parts) == 3:
                kv[parts[0].strip().lower()] = parts[2].strip()
        addr = kv.get("full address", "")
        host, port = addr, 3389
        if ":" in addr and not addr.startswith("["):
            h, p = addr.rsplit(":", 1)
            if p.isdigit():
                host, port = h, int(p)
        raw_user = kv.get("username", "")
        domain, user = "", raw_user
        if "\\" in raw_user:
            domain, user = raw_user.split("\\", 1)
        return {
            "name": name_fallback or host,
            "protocol": "rdp",
            "group": "RDP 导入",
            "host": host,
            "port": port,
            "username": user,
            "rdp_options": {
                "fullscreen": kv.get("screen mode id", "2") == "2",
                "width": int(kv.get("desktopwidth", "1920") or 1920),
                "height": int(kv.get("desktopheight", "1080") or 1080),
                "clipboard": kv.get("redirectclipboard", "1") != "0",
                "drives": bool(kv.get("drivestoredirect", "")),
                "smart_sizing": kv.get("smart sizing", "1") != "0",
                "domain": domain,
                "gateway": kv.get("gatewayhostname", ""),
            },
        }

    def export_rdp_file(self, host_item: dict[str, Any], output_path: Optional[Path] = None) -> Path:
        if output_path is None:
            tmp_dir = self.config_service.get_temp_dir() if self.config_service else (self.store_path.parent / "temp")
            tmp_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", host_item.get("name") or host_item["host"])[:40]
            output_path = tmp_dir / f"mtools_{safe_name}_{host_item.get('id', 'rdp')}.rdp"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(self.generate_rdp_content(host_item), encoding="utf-8")
        return output_path

    def launch_rdp(self, host_item: dict[str, Any]) -> tuple[bool, str]:
        rdp_file = self.export_rdp_file(host_item)
        if host_item.get("id"):
            self.mark_connected(host_item["id"])

        if sys.platform == "win32":
            try:
                # 不再调用 cmdkey /pass: 将明文密码暴露在命令行或持久化写入凭据库，由 mstsc 安全弹窗认证
                subprocess.Popen(["mstsc", str(rdp_file)])
                return True, f"已通过 mstsc 拉起 RDP 连接（配置：{rdp_file.name}）"
            except Exception as ex:
                return False, f"拉起 mstsc 失败: {ex}"

        if sys.platform == "darwin":
            mac_apps = [
                "Windows App",
                "Microsoft Remote Desktop",
                "Microsoft Remote Desktop Beta",
            ]
            for app_name in mac_apps:
                if (Path("/Applications") / f"{app_name}.app").exists() or (
                    Path.home() / "Applications" / f"{app_name}.app"
                ).exists():
                    try:
                        proc = subprocess.run(["open", "-a", app_name, str(rdp_file)], capture_output=True, text=True, timeout=8)
                        if proc.returncode == 0:
                            return True, f"已通过 {app_name} 打开 RDP 连接"
                    except Exception:
                        pass
            # 回退默认文件关联
            proc = subprocess.run(["open", str(rdp_file)], capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                return True, f"已调用系统关联程序打开 {rdp_file.name}"
            return False, f"未检测到 Windows App / Microsoft Remote Desktop，已导出配置至：{rdp_file}"

        # Linux
        opts = host_item.get("rdp_options") or {}
        if shutil.which("xfreerdp"):
            cmd = ["xfreerdp", f"/v:{host_item['host']}:{host_item.get('port', 3389)}"]
            if host_item.get("username"):
                cmd.append(f"/u:{host_item['username']}")
            pwd = str(host_item.get("password") or "")
            if pwd:
                cmd.append("/from-stdin")
            if opts.get("clipboard", True):
                cmd.append("+clipboard")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if pwd else subprocess.DEVNULL,
            )
            if pwd and proc.stdin is not None:
                try:
                    proc.stdin.write((pwd + "\n").encode("utf-8"))
                    proc.stdin.flush()
                except Exception:
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
            return True, "已通过 xfreerdp 拉起 RDP 连接"
        if shutil.which("remmina"):
            subprocess.Popen(["remmina", "-c", str(rdp_file)])
            return True, "已通过 Remmina 拉起 RDP 连接"
        return False, f"未检测到 xfreerdp/remmina，已导出配置至：{rdp_file}"

    # ── VNC 连接（支持 macOS 原生屏幕共享 & SSH 隧道加密转发） ──

    @staticmethod
    def build_vnc_uri(
        host_item: dict[str, Any],
        *,
        override_host: Optional[str] = None,
        override_port: Optional[int] = None,
    ) -> str:
        host = override_host or host_item["host"]
        port = int(override_port or host_item.get("port") or 5900)
        user = str(host_item.get("username") or "").strip()
        auth = f"{quote(user, safe='')}@" if user else ""
        return f"vnc://{auth}{host}:{port}"

    @staticmethod
    def _allocate_free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def launch_vnc(self, host_item: dict[str, Any]) -> tuple[bool, str]:
        override_host: Optional[str] = None
        override_port: Optional[int] = None
        tunnel_note = ""

        via_ssh_id = str(host_item.get("vnc_via_ssh_id") or "").strip()
        if via_ssh_id:
            ssh_host = self.get_host(via_ssh_id)
            if ssh_host is None:
                return False, "关联的 SSH 跳板主机不存在，请重新选择"
            local_port = self._allocate_free_port()
            temp_tid = f"vnc_{host_item.get('id', 'tmp')}_{local_port}"
            cmd = self.build_tunnel_command(
                {
                    "mode": "local",
                    "bind_host": "127.0.0.1",
                    "local_port": local_port,
                    "remote_host": host_item["host"],
                    "remote_port": int(host_item.get("port") or 5900),
                },
                ssh_host,
            )
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                ready = False
                for _ in range(25):
                    if proc.poll() is not None:
                        break
                    try:
                        with socket.create_connection(("127.0.0.1", local_port), timeout=0.15):
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.15)
                if not ready:
                    err = ""
                    try:
                        if proc.poll() is None:
                            proc.terminate()
                        try:
                            _, err_s = proc.communicate(timeout=2)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            _, err_s = proc.communicate(timeout=2)
                        err = (err_s or "").strip()
                    except Exception:
                        pass
                    return False, f"VNC-over-SSH 隧道建立失败: {err or '连接超时'}"

                def _drain_vnc_stream(stream: Any) -> None:
                    try:
                        if stream:
                            while stream.read(4096):
                                pass
                    except Exception:
                        pass
                    finally:
                        if stream:
                            try:
                                stream.close()
                            except Exception:
                                pass

                threading.Thread(target=_drain_vnc_stream, args=(proc.stderr,), daemon=True, name=f"vnc-err-{temp_tid}").start()
                threading.Thread(target=_drain_vnc_stream, args=(proc.stdout,), daemon=True, name=f"vnc-out-{temp_tid}").start()
                with self._TUNNEL_LOCK:
                    self._ACTIVE_TUNNELS[temp_tid] = {
                        "proc": proc,
                        "started_at": datetime.now().strftime("%H:%M:%S"),
                        "command": shlex.join(cmd),
                    }
                from utils.lifecycle import AppLifecycleRegistry
                AppLifecycleRegistry.register(f"vnc_tunnel:{temp_tid}", lambda tid=temp_tid: self.stop_tunnel(tid))
                override_host, override_port = "127.0.0.1", local_port
                tunnel_note = f"（已通过 SSH 隧道 127.0.0.1:{local_port} 加密转发）"
            except Exception as ex:
                return False, f"建立 VNC SSH 隧道异常: {ex}"

        uri = self.build_vnc_uri(host_item, override_host=override_host, override_port=override_port)
        display_target = f"{override_host or host_item['host']}:{override_port or host_item.get('port', 5900)}"
        if host_item.get("id"):
            self.mark_connected(host_item["id"])

        if sys.platform == "darwin":
            try:
                proc = subprocess.run(["open", uri], capture_output=True, text=True, timeout=8)
                if proc.returncode == 0:
                    return True, f"已通过 macOS 屏幕共享连接 {display_target}{tunnel_note}"
                return False, f"拉起屏幕共享失败: {proc.stderr.strip()}"
            except Exception as ex:
                return False, f"拉起屏幕共享失败: {ex}"

        if sys.platform == "win32":
            candidates = [
                shutil.which("vncviewer"),
                r"C:\Program Files\RealVNC\VNC Viewer\vncviewer.exe",
                r"C:\Program Files\TigerVNC\vncviewer.exe",
                r"C:\Program Files\TightVNC\tvnviewer.exe",
                r"C:\Program Files\uvnc bvba\UltraVNC\vncviewer.exe",
            ]
            for exe in candidates:
                if exe and Path(exe).exists():
                    subprocess.Popen([exe, display_target])
                    return True, f"已通过 {Path(exe).name} 连接 {display_target}{tunnel_note}"
            try:
                os.startfile(uri)  # type: ignore[attr-defined]
                return True, f"已通过系统 vnc:// 协议打开 {display_target}{tunnel_note}"
            except Exception as ex:
                return False, f"未检测到 VNC Viewer（如 RealVNC / TigerVNC）：{ex}"

        for exe in ("vncviewer", "remmina"):
            if shutil.which(exe):
                subprocess.Popen([exe, display_target if exe == "vncviewer" else uri])
                return True, f"已通过 {exe} 连接 {display_target}{tunnel_note}"
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", uri])
            return True, f"已通过系统协议打开 {display_target}{tunnel_note}"
        return False, f"未检测到 VNC 客户端，请连接：{display_target}"

    # ── BMC Web / KVM 外部浏览器拉起 ──

    @staticmethod
    def launch_bmc_web(host_item: dict[str, Any]) -> tuple[bool, str]:
        import webbrowser
        from services.ipmi_bmc_service import build_bmc_web_url

        url = build_bmc_web_url(host_item)
        try:
            webbrowser.open(url)
            return True, f"已在浏览器打开 BMC Web / KVM：{url}"
        except Exception as ex:
            return False, f"打开 BMC Web 失败: {ex}"

    # ── 并发 TCP / IPMI(UDP) 连通性与延迟探活 ──

    @staticmethod
    def probe_host(host: str, port: int, timeout: float = 2.5) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                ms = round((time.perf_counter() - t0) * 1000, 1)
                return {"reachable": True, "latency_ms": ms, "error": ""}
        except Exception as ex:
            return {"reachable": False, "latency_ms": None, "error": str(ex)}

    @classmethod
    def probe_host_item(cls, host_item: dict[str, Any], timeout: float = 2.5) -> dict[str, Any]:
        proto = str(host_item.get("protocol") or "ssh").lower().strip()
        host = str(host_item.get("host") or "").strip()
        port = int(host_item.get("port") or DEFAULT_PORTS.get(proto, 22))
        if proto == "ipmi":
            from services.ipmi_bmc_service import probe_ipmi_endpoint

            opts = host_item.get("ipmi_options") or {}
            return probe_ipmi_endpoint(
                host,
                port,
                redfish_port=int(opts.get("redfish_port") or 443),
                transport=str(opts.get("transport") or "auto"),
                timeout=timeout,
            )
        if proto == "serial":
            from services.serial_port_service import probe_serial_port

            return probe_serial_port(host)
        return cls.probe_host(host, port, timeout=timeout)

    @classmethod
    def probe_hosts(cls, hosts: list[dict[str, Any]], timeout: float = 2.5) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        if not hosts:
            return results
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(hosts))) as pool:
            fut_map = {
                pool.submit(cls.probe_host_item, h, timeout): h["id"]
                for h in hosts
                if h.get("host")
            }
            for fut, hid in fut_map.items():
                try:
                    results[hid] = fut.result()
                except Exception as ex:
                    results[hid] = {"reachable": False, "latency_ms": None, "error": str(ex)}
        return results
