# -*- coding: utf-8 -*-
"""零新增依赖的 FTP/FTPS 持久客户端会话 + 本地常驻多客户端 FTP 服务器与 TFTP (UDP) 固件传输服务器。

设计要点：
1. FtpClientSession：基于标准库 ftplib.FTP / FTP_TLS，持久控制连接 + 空闲断线自动重连，
   自动支持 UTF-8 (OPTS UTF8 ON) 与 GB18030 双编码容错、MLSD 结构化目录与 UNIX/Windows IIS LIST 回退、
   64KB 分块流式上传下载与在线文本读写。
2. LocalFtpServer：基于标准库 socket + threading，实现 RFC 959 / RFC 2428 (EPSV) / RFC 3659 (MLSD/SIZE/MDTM)，
   支持匿名或账号密码认证、只读/读写权限控制、PASV 被动端口与严格根目录沙箱防穿越。
3. LocalTftpServer：基于标准库 UDP socket，实现 RFC 1350 + RFC 2347/2348 (blksize/tsize/timeout 协商)，
   每个传输分配独立临时 TID 端口支持并发刷机/PXE 传输，严格限制在托管根目录内。
4. FtpTftpServerHub：进程级常驻单例，退出工具页面不断开服务，仅在用户主动停止或软件退出时通过 AppLifecycleRegistry 回收。
"""

from __future__ import annotations

from collections import deque
import datetime as dt
import ftplib
import hmac
import io
import os
from pathlib import Path
import posixpath
import re
import socket
import ssl
import stat
import struct
import threading
import time
import uuid
from typing import Any, Callable, Optional

from utils.lifecycle import AppLifecycleRegistry


def detect_lan_ip() -> str:
    """探测本机局域网出口 IPv4 地址。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("114.114.114.114", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def default_ftp_share_dir() -> Path:
    """默认专用共享目录，避免将用户主目录暴露给 FTP/TFTP。"""
    return Path.home() / "MTools_Share"


def _has_crlf(value: str) -> bool:
    return any(ch in value for ch in ("\r", "\n", "\x00"))


def _fmt_bytes(num: float) -> str:
    val = float(max(0.0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} GB"


class _Latin1BridgeFTP(ftplib.FTP):
    """底层使用 latin-1 无损透传字节，再由上层按 UTF-8 / GB18030 智能编解码，兼容中文 Windows/NAS FTP。"""

    encoding = "latin-1"


class _Latin1BridgeFTP_TLS(ftplib.FTP_TLS):
    encoding = "latin-1"


# ══════════════════════════════════════════════════════════════════════
# 1. 远程连接工作台内置 FTP / FTPS 持久客户端会话
# ══════════════════════════════════════════════════════════════════════


class FtpClientSession:
    """软件内持久 FTP / Explicit FTPS 客户端会话（复用控制连接，毫秒级点击进入目录）。"""

    CHUNK_SIZE = 65536
    _WIN_LIST_RE = re.compile(
        r"^(\d{2}-\d{2}-\d{2,4})\s+(\d{1,2}:\d{2}(?:AM|PM)?)\s+(<DIR>|\d+)\s+(.+)$",
        re.IGNORECASE,
    )

    def __init__(self, host_item: dict[str, Any], *, session_id: Optional[str] = None) -> None:
        self.session_id = session_id or f"ftp-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        self._lock = threading.RLock()
        self._ftp: Optional[ftplib.FTP] = None
        self._connected = False
        self._closed = False
        self._wire_enc = "utf-8"
        self.welcome_banner: str = ""
        self.last_error: str = ""
        self.current_dir: str = "/"
        self._ui_listener: Optional[Callable[[], None]] = None

    @property
    def is_running(self) -> bool:
        return bool(self._connected and not self._closed and self._ftp is not None)

    @property
    def status_text(self) -> str:
        if self.is_running:
            opts = self.host_item.get("ftp_options") or {}
            proto_lbl = "FTPS 已连接" if opts.get("tls") else "FTP 已连接"
            return proto_lbl
        if self.last_error:
            return "连接失败"
        return "未连接"

    def set_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        with self._lock:
            self._ui_listener = cb

    def _notify_ui(self) -> None:
        cb = self._ui_listener
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def _encode_arg(self, s: str) -> str:
        if _has_crlf(s):
            raise ValueError("FTP 参数包含非法控制字符")
        return s.encode(self._wire_enc, errors="replace").decode("latin-1")

    def _decode_wire(self, raw_latin1: str) -> str:
        raw_bytes = raw_latin1.encode("latin-1", errors="replace")
        pref = str((self.host_item.get("ftp_options") or {}).get("encoding") or "auto").lower()
        if pref == "gbk":
            return raw_bytes.decode("gb18030", errors="replace")
        try:
            return raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return raw_bytes.decode("gb18030", errors="replace")

    def connect(self, timeout: float = 10.0) -> None:
        with self._lock:
            self._disconnect_locked()
            self._closed = False
            self.last_error = ""
            opts = dict(self.host_item.get("ftp_options") or {})
            use_tls = bool(opts.get("tls", False))
            passive = bool(opts.get("passive", True))
            enc_pref = str(opts.get("encoding") or "auto").lower()

            host = str(self.host_item.get("host") or "").strip()
            port = int(self.host_item.get("port") or 21)
            user = str(self.host_item.get("username") or "").strip() or "anonymous"
            pwd = str(self.host_item.get("password") or "")
            if user == "anonymous" and not pwd:
                pwd = "anonymous@mtools.local"

            try:
                if use_tls:
                    ctx = ssl.create_default_context()
                    allow_insecure = bool(opts.get("allow_insecure_tls", False)) or (opts.get("verify_tls") is False)
                    if allow_insecure:
                        ctx.check_hostname = False
                        ctx.verify_mode = ssl.CERT_NONE
                    client: ftplib.FTP = _Latin1BridgeFTP_TLS(context=ctx, timeout=timeout)
                else:
                    client = _Latin1BridgeFTP(timeout=timeout)

                client.connect(host=host, port=port, timeout=timeout)
                if use_tls and isinstance(client, ftplib.FTP_TLS):
                    client.auth()
                client.login(user=user.encode("utf-8").decode("latin-1"), passwd=pwd.encode("utf-8").decode("latin-1"))
                if use_tls and isinstance(client, ftplib.FTP_TLS):
                    client.prot_p()
                client.set_pasv(passive)

                if enc_pref == "gbk":
                    self._wire_enc = "gb18030"
                else:
                    self._wire_enc = "utf-8"
                    try:
                        client.sendcmd("OPTS UTF8 ON")
                    except Exception:
                        pass

                self._ftp = client
                self._connected = True
                self.welcome_banner = self._decode_wire(client.getwelcome() or "")
                init_dir = str(opts.get("initial_dir") or "").strip()
                if init_dir and init_dir != "/":
                    try:
                        client.cwd(self._encode_arg(init_dir))
                    except Exception:
                        pass
                self.current_dir = self._decode_wire(client.pwd() or "/")
                AppLifecycleRegistry.register(f"ftp_client:{self.session_id}", self.close)
            except Exception as exc:
                self.last_error = str(exc)
                self._disconnect_locked()
                raise
            finally:
                self._notify_ui()

    def _ensure_client_locked(self) -> ftplib.FTP:
        if self._closed:
            raise RuntimeError("FTP 会话已关闭")
        if self._ftp is not None and self._connected:
            try:
                self._ftp.voidcmd("NOOP")
                return self._ftp
            except Exception:
                self._disconnect_locked()
        self.connect()
        assert self._ftp is not None
        return self._ftp

    def _disconnect_locked(self) -> None:
        cli = self._ftp
        self._ftp = None
        self._connected = False
        if cli is not None:
            try:
                cli.quit()
            except Exception:
                try:
                    cli.close()
                except Exception:
                    pass

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"ftp_client:{self.session_id}")
        with self._lock:
            self._closed = True
            self._disconnect_locked()

    @staticmethod
    def _join_remote(base: str, name: str) -> str:
        clean_base = (base or "/").rstrip("/")
        return f"{clean_base}/{name}" if clean_base else f"/{name}"

    def list_dir(self, remote_dir: str = "/") -> dict[str, Any]:
        target = (remote_dir or "/").strip()
        if target == "~":
            target = "/"
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.cwd(self._encode_arg(target))
            cwd = self._decode_wire(ftp.pwd() or target)
            self.current_dir = cwd
            entries: list[dict[str, Any]] = []

            # 1) 优先尝试 RFC 3659 MLSD 结构化列表
            mlsd_ok = False
            try:
                raw_items = list(ftp.mlsd())
                mlsd_ok = True
                for raw_name, facts in raw_items:
                    name = self._decode_wire(raw_name)
                    if name in (".", ".."):
                        continue
                    ftype = str(facts.get("type") or "").lower()
                    if ftype in ("cdir", "pdir"):
                        continue
                    is_dir = ftype == "dir"
                    is_link = "os.unix=slink" in ftype or ftype == "slink"
                    size = int(facts.get("size") or 0) if str(facts.get("size") or "").isdigit() else 0
                    mod = str(facts.get("modify") or "")
                    if len(mod) >= 12 and mod[:12].isdigit():
                        mtime = f"{mod[0:4]}-{mod[4:6]}-{mod[6:8]} {mod[8:10]}:{mod[10:12]}"
                    else:
                        mtime = mod
                    umode = str(facts.get("unix.mode") or "")
                    perms = f"{'d' if is_dir else '-'}{umode}" if umode else ("drwxr-xr-x" if is_dir else "-rw-r--r--")
                    entries.append(
                        {
                            "name": name,
                            "path": self._join_remote(cwd, name),
                            "is_dir": is_dir,
                            "is_link": is_link,
                            "permissions": perms,
                            "size": size,
                            "mtime": mtime,
                        }
                    )
            except Exception:
                mlsd_ok = False

            # 2) 回退标准 LIST（同时兼容 POSIX ls -la 与 Windows IIS FTP 格式）
            if not mlsd_ok:
                raw_lines: list[str] = []
                ftp.retrlines("LIST", raw_lines.append)
                for rline in raw_lines:
                    line = self._decode_wire(rline).strip()
                    if not line or line.startswith("total "):
                        continue
                    wm = self._WIN_LIST_RE.match(line)
                    if wm:
                        d_s, t_s, dir_or_sz, name = wm.groups()
                        if name in (".", ".."):
                            continue
                        is_dir = dir_or_sz.upper() == "<DIR>"
                        sz = 0 if is_dir else int(dir_or_sz)
                        entries.append(
                            {
                                "name": name,
                                "path": self._join_remote(cwd, name),
                                "is_dir": is_dir,
                                "is_link": False,
                                "permissions": "drwxr-xr-x" if is_dir else "-rw-r--r--",
                                "size": sz,
                                "mtime": f"{d_s} {t_s}",
                            }
                        )
                        continue

                    parts = line.split(None, 8)
                    if len(parts) < 9:
                        continue
                    perms = parts[0]
                    size_s = parts[4] if parts[4].isdigit() else "0"
                    mtime_s = f"{parts[5]} {parts[6]} {parts[7]}"
                    name_raw = parts[8]
                    is_link = perms.startswith("l")
                    disp = name_raw.split(" -> ", 1)[0] if is_link and " -> " in name_raw else name_raw
                    if disp in (".", ".."):
                        continue
                    is_dir = perms.startswith("d")
                    entries.append(
                        {
                            "name": disp,
                            "path": self._join_remote(cwd, disp),
                            "is_dir": is_dir,
                            "is_link": is_link,
                            "permissions": perms,
                            "size": int(size_s),
                            "mtime": mtime_s,
                        }
                    )

            entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
            return {"cwd": cwd, "entries": entries}

    def mkdir(self, remote_path: str) -> None:
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.mkd(self._encode_arg(remote_path))

    def create_empty_file(self, remote_path: str) -> None:
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.storbinary(f"STOR {self._encode_arg(remote_path)}", io.BytesIO(b""))

    def rename(self, old_path: str, new_path: str) -> None:
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.rename(self._encode_arg(old_path), self._encode_arg(new_path))

    def chmod(self, remote_path: str, mode_octal: str) -> None:
        clean_mode = mode_octal.strip()
        if not re.fullmatch(r"[0-7]{3,4}", clean_mode):
            raise ValueError("权限格式须为 3~4 位八进制数，例如 755 或 644")
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.sendcmd(f"SITE CHMOD {clean_mode} {self._encode_arg(remote_path)}")

    def delete(self, remote_path: str, *, is_dir: bool = False) -> None:
        clean = (remote_path or "").strip()
        if not clean or clean == "/":
            raise ValueError("禁止删除根目录")
        with self._lock:
            ftp = self._ensure_client_locked()
            if not is_dir:
                ftp.delete(self._encode_arg(clean))
            else:
                self._rmtree_locked(clean)

    def _rmtree_locked(self, dir_path: str) -> None:
        sub = self.list_dir(dir_path)
        for ent in sub["entries"]:
            if ent["is_dir"] and not ent.get("is_link"):
                self._rmtree_locked(ent["path"])
            else:
                assert self._ftp is not None
                self._ftp.delete(self._encode_arg(ent["path"]))
        assert self._ftp is not None
        self._ftp.rmd(self._encode_arg(dir_path))

    def read_text_preview(self, remote_path: str, max_bytes: int = 131072) -> str:
        buf = bytearray()

        class _MaxReached(Exception):
            pass

        def _on_chunk(chunk: bytes) -> None:
            remain = max_bytes - len(buf)
            if remain > 0:
                buf.extend(chunk[:remain])
            if len(buf) >= max_bytes:
                raise _MaxReached()

        with self._lock:
            ftp = self._ensure_client_locked()
            try:
                ftp.retrbinary(f"RETR {self._encode_arg(remote_path)}", _on_chunk, blocksize=32768)
            except _MaxReached:
                self._disconnect_locked()

        raw = bytes(buf)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("gb18030", errors="replace")

    def write_text_file(self, remote_path: str, content: str) -> int:
        data = content.encode("utf-8")
        with self._lock:
            ftp = self._ensure_client_locked()
            ftp.storbinary(f"STOR {self._encode_arg(remote_path)}", io.BytesIO(data), blocksize=self.CHUNK_SIZE)
        return len(data)

    def download_file(self, remote_path: str, local_path: Path) -> int:
        dst = Path(local_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.parent / f".{dst.name}.{uuid.uuid4().hex}.part"
        total = 0
        with self._lock:
            ftp = self._ensure_client_locked()
            try:
                with tmp_dst.open("wb") as wf:
                    def _cb(chunk: bytes) -> None:
                        nonlocal total
                        wf.write(chunk)
                        total += len(chunk)

                    ftp.retrbinary(f"RETR {self._encode_arg(remote_path)}", _cb, blocksize=self.CHUNK_SIZE)
                os.replace(tmp_dst, dst)
                return total
            except Exception:
                tmp_dst.unlink(missing_ok=True)
                raise

    def upload_file(self, local_path: Path, remote_dest_path: str) -> int:
        src = Path(local_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"本地文件不存在: {src}")
        size = src.stat().st_size
        with self._lock:
            ftp = self._ensure_client_locked()
            with src.open("rb") as rf:
                ftp.storbinary(f"STOR {self._encode_arg(remote_dest_path)}", rf, blocksize=self.CHUNK_SIZE)
        return size


# ══════════════════════════════════════════════════════════════════════
# 2. 本地零依赖多客户端 FTP 服务器 (RFC 959 / EPSV / MLSD / UTF8)
# ══════════════════════════════════════════════════════════════════════


def _resolve_sandboxed_path(root_dir: Path, virt_cwd: str, arg_path: str, *, clamp_root_cdup: bool = False) -> tuple[str, Path]:
    """将虚拟路径解析为严格限制在 root_dir 内部的真实路径，彻底拦截 ../ 目录穿越与符号链接逃逸。"""
    raw = (arg_path or "").replace("\\", "/").strip()
    if not raw:
        base_parts = [p for p in (virt_cwd or "/").split("/") if p and p != "."]
    else:
        base_parts = [] if raw.startswith("/") else [p for p in (virt_cwd or "/").split("/") if p and p != "."]
        for seg in raw.split("/"):
            if not seg or seg == ".":
                continue
            if seg == "..":
                if not base_parts:
                    if clamp_root_cdup:
                        continue
                    raise PermissionError("路径越界访问被拒绝")
                base_parts.pop()
            else:
                base_parts.append(seg)

    norm_virt = "/" + "/".join(base_parts)
    rel = "/".join(base_parts)
    root_real = root_dir.resolve()
    real_target = (root_real / rel).resolve() if rel else root_real
    if real_target != root_real and root_real not in real_target.parents:
        raise PermissionError("路径越界访问被拒绝")
    return norm_virt, real_target


class LocalFtpServer:
    """纯 Python 标准库多客户端 FTP 服务器（支持匿名或账号密码、只读/读写控制与被动模式）。"""

    CHUNK_SIZE = 65536

    def __init__(self, on_event: Optional[Callable[[], None]] = None) -> None:
        self.on_event = on_event
        self._lock = threading.RLock()
        self._listen_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._client_socks: set[socket.socket] = set()
        self._running = False
        self.bind_host = "127.0.0.1"
        self.port = 0
        self.root_dir: Path = default_ftp_share_dir()
        self.allow_anonymous = False
        self.username = "admin"
        self.password = ""
        self.writable = False
        self._logs: deque[dict[str, Any]] = deque(maxlen=250)
        self._bytes_up = 0
        self._bytes_down = 0
        self._total_sessions = 0
        self._active_clients = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def get_stats(self) -> dict[str, Any]:
        lan = detect_lan_ip()
        with self._lock:
            auth_part = "" if self.allow_anonymous else f"{self.username}@"
            return {
                "running": self._running,
                "bind_host": self.bind_host,
                "port": self.port,
                "lan_ip": lan,
                "local_url": f"ftp://{auth_part}127.0.0.1:{self.port}" if self._running else "",
                "lan_url": f"ftp://{auth_part}{lan}:{self.port}" if self._running else "",
                "root_dir": str(self.root_dir),
                "allow_anonymous": self.allow_anonymous,
                "username": self.username,
                "writable": self.writable,
                "active_clients": self._active_clients,
                "total_sessions": self._total_sessions,
                "bytes_sent": self._bytes_down,
                "bytes_received": self._bytes_up,
                "sent_human": _fmt_bytes(self._bytes_down),
                "received_human": _fmt_bytes(self._bytes_up),
            }

    def get_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def _emit_log(self, client_ip: str, action: str, detail: str, *, ok: bool = True) -> None:
        rec = {
            "time": dt.datetime.now().strftime("%H:%M:%S"),
            "proto": "FTP",
            "client_ip": client_ip,
            "action": action,
            "detail": detail,
            "ok": ok,
        }
        with self._lock:
            self._logs.appendleft(rec)
        cb = self.on_event
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def start(
        self,
        root_dir: Path,
        *,
        bind_host: str = "127.0.0.1",
        port: int = 2121,
        allow_anonymous: bool = False,
        username: str = "admin",
        password: str = "",
        writable: bool = False,
    ) -> dict[str, Any]:
        self.stop()
        default_dir = default_ftp_share_dir().expanduser().resolve()
        resolved_root = Path(root_dir).expanduser().resolve()
        if resolved_root == default_dir and not resolved_root.exists():
            resolved_root.mkdir(parents=True, exist_ok=True)
        if not resolved_root.is_dir():
            raise FileNotFoundError(f"共享目录不存在: {resolved_root}")
        bind_host = (bind_host or "127.0.0.1").strip()

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((bind_host, int(port)))
        srv.listen(32)
        actual_port = int(srv.getsockname()[1])

        with self._lock:
            self._listen_sock = srv
            self.bind_host = bind_host
            self.port = actual_port
            self.root_dir = resolved_root
            self.allow_anonymous = bool(allow_anonymous)
            self.username = username.strip() or "admin"
            self.password = password
            self.writable = bool(writable)
            self._running = True

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            args=(srv,),
            name=f"mtools-ftp-srv-{actual_port}",
            daemon=True,
        )
        self._accept_thread.start()
        self._emit_log("SYSTEM", "START", f"FTP 服务已监听 {bind_host}:{actual_port} -> {resolved_root}")
        return self.get_stats()

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self._running = False
            srv = self._listen_sock
            self._listen_sock = None
            clients = list(self._client_socks)
            self._client_socks.clear()

        if srv is not None:
            try:
                srv.close()
            except Exception:
                pass
        for cs in clients:
            try:
                cs.close()
            except Exception:
                pass
        t = self._accept_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._accept_thread = None
        if was_running:
            self._emit_log("SYSTEM", "STOP", "FTP 服务已停止")

    def _accept_loop(self, srv: socket.socket) -> None:
        while self._running:
            try:
                conn, addr = srv.accept()
            except OSError:
                break
            with self._lock:
                if not self._running:
                    conn.close()
                    break
                self._client_socks.add(conn)
                self._total_sessions += 1
                self._active_clients += 1
            th = threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
            )
            th.start()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        client_ip = addr[0]
        conn.settimeout(300.0)
        pasv_listener: Optional[socket.socket] = None
        port_target: Optional[tuple[str, int]] = None
        authed = False
        pending_user = ""
        virt_cwd = "/"
        rest_offset = 0
        rnfr_path: Optional[Path] = None

        def _send(code: int, msg: str) -> None:
            lines = msg.splitlines() or [""]
            if len(lines) == 1:
                payload = f"{code} {lines[0]}\r\n"
            else:
                body = "".join(f"{code}-{ln}\r\n" for ln in lines[:-1])
                payload = f"{body}{code} {lines[-1]}\r\n"
            conn.sendall(payload.encode("utf-8", errors="replace"))

        def _close_pasv() -> None:
            nonlocal pasv_listener
            if pasv_listener is not None:
                try:
                    pasv_listener.close()
                except Exception:
                    pass
                pasv_listener = None

        def _open_data_sock() -> socket.socket:
            nonlocal pasv_listener, port_target
            if pasv_listener is not None:
                pasv_listener.settimeout(15.0)
                ds, _ = pasv_listener.accept()
                _close_pasv()
                ds.settimeout(60.0)
                return ds
            if port_target is not None:
                target = port_target
                port_target = None
                ds = socket.create_connection(target, timeout=15.0)
                ds.settimeout(60.0)
                return ds
            raise RuntimeError("No PASV/EPSV or PORT data channel")

        try:
            _send(220, "MTools Local FTP Server Ready")
            buf = b""
            while self._running:
                if b"\n" not in buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) > 32768:
                        break
                    continue
                raw_line, buf = buf.split(b"\n", 1)
                line = raw_line.rstrip(b"\r").decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                parts = line.split(" ", 1)
                cmd = parts[0].upper()
                arg = parts[1].strip() if len(parts) > 1 else ""

                if cmd == "QUIT":
                    _send(221, "Goodbye")
                    break
                if cmd == "NOOP":
                    _send(200, "NOOP ok")
                    continue
                if cmd == "SYST":
                    _send(215, "UNIX Type: L8")
                    continue
                if cmd == "FEAT":
                    _send(211, "Extensions supported:\n UTF8\n PASV\n EPSV\n SIZE\n MDTM\n MLST type*;size*;modify*;\n MLSD\n REST STREAM\nEnd")
                    continue
                if cmd == "OPTS":
                    _send(200, "OPTS UTF8 ON")
                    continue
                if cmd == "USER":
                    pending_user = arg
                    if self.allow_anonymous and pending_user.lower() in ("anonymous", "ftp", ""):
                        authed = True
                        self._emit_log(client_ip, "LOGIN", "匿名登录成功")
                        _send(230, "Anonymous login ok")
                    else:
                        authed = False
                        _send(331, "Password required")
                    continue
                if cmd == "PASS":
                    if self.allow_anonymous and pending_user.lower() in ("anonymous", "ftp"):
                        authed = True
                        self._emit_log(client_ip, "LOGIN", "匿名登录成功")
                        _send(230, "Anonymous login ok")
                    elif hmac.compare_digest(pending_user, self.username) and hmac.compare_digest(arg, self.password):
                        authed = True
                        self._emit_log(client_ip, "LOGIN", f"用户 {pending_user} 登录成功")
                        _send(230, "Login successful")
                    else:
                        authed = False
                        self._emit_log(client_ip, "LOGIN_FAIL", f"账号或密码错误 ({pending_user})", ok=False)
                        _send(530, "Login incorrect")
                    continue

                if not authed:
                    _send(530, "Please login with USER and PASS")
                    continue

                if cmd in ("TYPE", "MODE", "STRU", "ALLO"):
                    _send(200, f"{cmd} ok")
                    continue
                if cmd in ("PWD", "XPWD"):
                    _send(257, f'"{virt_cwd}" is the current directory')
                    continue
                if cmd in ("CDUP", "XCUP"):
                    virt_cwd, _ = _resolve_sandboxed_path(self.root_dir, virt_cwd, "..", clamp_root_cdup=True)
                    _send(250, f'Directory changed to "{virt_cwd}"')
                    continue
                if cmd in ("CWD", "XCWD"):
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg or "/")
                        if not rp.is_dir():
                            _send(550, "Not a directory")
                        else:
                            virt_cwd = nv
                            _send(250, f'Directory changed to "{virt_cwd}"')
                    except Exception:
                        _send(550, "Failed to change directory")
                    continue
                if cmd == "REST":
                    rest_offset = int(arg) if arg.isdigit() else 0
                    _send(350, f"Restarting at {rest_offset}")
                    continue
                if cmd == "PASV":
                    _close_pasv()
                    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    local_ip = conn.getsockname()[0]
                    ls.bind((self.bind_host, 0))
                    ls.listen(1)
                    pasv_listener = ls
                    dp = int(ls.getsockname()[1])
                    ip_parts = local_ip.split(".")
                    if len(ip_parts) != 4:
                        ip_parts = ["127", "0", "0", "1"]
                    _send(227, f"Entering Passive Mode ({','.join(ip_parts)},{dp >> 8},{dp & 0xFF})")
                    continue
                if cmd == "EPSV":
                    _close_pasv()
                    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    ls.bind((self.bind_host, 0))
                    ls.listen(1)
                    pasv_listener = ls
                    dp = int(ls.getsockname()[1])
                    _send(229, f"Entering Extended Passive Mode (|||{dp}|)")
                    continue
                if cmd == "PORT":
                    nums = [p.strip() for p in arg.split(",")]
                    if len(nums) == 6 and all(p.isdigit() and 0 <= int(p) <= 255 for p in nums):
                        h_ip = ".".join(nums[:4])
                        p_no = (int(nums[4]) << 8) + int(nums[5])
                        if h_ip == client_ip and p_no >= 1024:
                            port_target = (h_ip, p_no)
                            _send(200, "PORT command successful")
                        else:
                            _send(500, "PORT target rejected")
                    else:
                        _send(501, "Invalid PORT parameters")
                    continue
                if cmd == "SIZE":
                    try:
                        _, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if rp.is_file():
                            _send(213, str(rp.stat().st_size))
                        else:
                            _send(550, "Could not get file size")
                    except Exception:
                        _send(550, "Permission denied")
                    continue
                if cmd == "MDTM":
                    try:
                        _, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if rp.exists():
                            ts = dt.datetime.fromtimestamp(rp.stat().st_mtime, tz=dt.timezone.utc).strftime("%Y%m%d%H%M%S")
                            _send(213, ts)
                        else:
                            _send(550, "File not found")
                    except Exception:
                        _send(550, "Permission denied")
                    continue
                if cmd in ("LIST", "NLST", "MLSD"):
                    clean_arg = arg
                    if cmd in ("LIST", "NLST") and clean_arg.startswith("-"):
                        parts_a = clean_arg.split(None, 1)
                        clean_arg = parts_a[1] if len(parts_a) > 1 else ""
                    try:
                        _, target_p = _resolve_sandboxed_path(self.root_dir, virt_cwd, clean_arg)
                        if not target_p.exists():
                            _send(550, "Path not found")
                            continue
                        items = sorted(target_p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())) if target_p.is_dir() else [target_p]
                        _send(150, "Opening data connection for directory listing")
                        with _open_data_sock() as ds:
                            out_lines: list[str] = []
                            for it in items:
                                try:
                                    st = it.stat()
                                    is_d = stat.S_ISDIR(st.st_mode)
                                except OSError:
                                    st = it.lstat()
                                    is_d = False
                                if cmd == "NLST":
                                    out_lines.append(f"{it.name}\r\n")
                                elif cmd == "MLSD":
                                    mts = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y%m%d%H%M%S")
                                    tp = "dir" if is_d else "file"
                                    mode_oct = oct(st.st_mode & 0o777)[2:]
                                    out_lines.append(f"type={tp};size={0 if is_d else st.st_size};modify={mts};unix.mode=0{mode_oct}; {it.name}\r\n")
                                else:
                                    perm = "drwxr-xr-x" if is_d else "-rw-r--r--"
                                    mts = dt.datetime.fromtimestamp(st.st_mtime).strftime("%b %d %H:%M")
                                    out_lines.append(f"{perm} 1 owner group {0 if is_d else st.st_size:>10} {mts} {it.name}\r\n")
                            ds.sendall("".join(out_lines).encode("utf-8", errors="replace"))
                        _send(226, "Directory send OK")
                    except Exception as exc:
                        _close_pasv()
                        _send(550, f"Listing failed: {exc}")
                    continue

                if cmd == "RETR":
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if not rp.is_file():
                            _send(550, "File not found")
                            continue
                        _send(150, f"Opening binary mode data connection for {rp.name}")
                        sent = 0
                        with _open_data_sock() as ds, rp.open("rb") as rf:
                            if rest_offset > 0:
                                rf.seek(rest_offset)
                                rest_offset = 0
                            while self._running:
                                chunk = rf.read(self.CHUNK_SIZE)
                                if not chunk:
                                    break
                                ds.sendall(chunk)
                                sent += len(chunk)
                        with self._lock:
                            self._bytes_down += sent
                        self._emit_log(client_ip, "RETR", f"下载 {nv} ({_fmt_bytes(sent)})")
                        _send(226, "Transfer complete")
                    except Exception as exc:
                        rest_offset = 0
                        _close_pasv()
                        self._emit_log(client_ip, "RETR_ERR", str(exc), ok=False)
                        _send(550, "Transfer failed")
                    continue

                # 以下均为写操作，只读模式下统一拦截
                if cmd in ("STOR", "APPE", "DELE", "MKD", "XMKD", "RMD", "XRMD", "RNFR", "RNTO", "SITE"):
                    if not self.writable:
                        _close_pasv()
                        self._emit_log(client_ip, cmd, f"拒绝写入 ({arg})：当前为只读模式", ok=False)
                        _send(550, "Permission denied (server is in read-only mode)")
                        continue

                if cmd in ("STOR", "APPE"):
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        rp.parent.mkdir(parents=True, exist_ok=True)
                        mode = "ab" if cmd == "APPE" else ("r+b" if (rest_offset > 0 and rp.exists()) else "wb")
                        _send(150, f"Opening binary mode data connection for {rp.name}")
                        rcvd = 0
                        with _open_data_sock() as ds, rp.open(mode) as wf:
                            if rest_offset > 0 and cmd == "STOR":
                                wf.seek(rest_offset)
                                rest_offset = 0
                            while self._running:
                                chunk = ds.recv(self.CHUNK_SIZE)
                                if not chunk:
                                    break
                                wf.write(chunk)
                                rcvd += len(chunk)
                        with self._lock:
                            self._bytes_up += rcvd
                        self._emit_log(client_ip, cmd, f"上传 {nv} ({_fmt_bytes(rcvd)})")
                        _send(226, "Transfer complete")
                    except Exception as exc:
                        rest_offset = 0
                        _close_pasv()
                        self._emit_log(client_ip, "STOR_ERR", str(exc), ok=False)
                        _send(550, "Upload failed")
                    continue

                if cmd == "DELE":
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if rp.is_file() or rp.is_symlink():
                            rp.unlink()
                            self._emit_log(client_ip, "DELE", f"删除文件 {nv}")
                            _send(250, "File deleted")
                        else:
                            _send(550, "File not found")
                    except Exception:
                        _send(550, "Delete failed")
                    continue

                if cmd in ("MKD", "XMKD"):
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        rp.mkdir(parents=True, exist_ok=True)
                        self._emit_log(client_ip, "MKD", f"新建目录 {nv}")
                        _send(257, f'"{nv}" created')
                    except Exception:
                        _send(550, "Create directory failed")
                    continue

                if cmd in ("RMD", "XRMD"):
                    try:
                        nv, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if rp == self.root_dir.resolve():
                            _send(550, "Cannot remove root directory")
                        else:
                            rp.rmdir()
                            self._emit_log(client_ip, "RMD", f"删除目录 {nv}")
                            _send(250, "Directory removed")
                    except Exception:
                        _send(550, "Remove directory failed (not empty or not found)")
                    continue

                if cmd == "RNFR":
                    try:
                        _, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        if rp.exists() and rp != self.root_dir.resolve():
                            rnfr_path = rp
                            _send(350, "Ready for RNTO")
                        else:
                            _send(550, "Source not found")
                    except Exception:
                        _send(550, "RNFR failed")
                    continue

                if cmd == "RNTO":
                    try:
                        if rnfr_path is None:
                            _send(503, "RNFR required first")
                            continue
                        nv, dst_p = _resolve_sandboxed_path(self.root_dir, virt_cwd, arg)
                        os.replace(rnfr_path, dst_p)
                        rnfr_path = None
                        self._emit_log(client_ip, "RENAME", f"重命名为 {nv}")
                        _send(250, "Rename successful")
                    except Exception:
                        rnfr_path = None
                        _send(550, "Rename failed")
                    continue

                if cmd == "SITE" and arg.upper().startswith("CHMOD "):
                    try:
                        sub_parts = arg.split(None, 2)
                        mode_s, path_s = sub_parts[1], sub_parts[2]
                        if not re.fullmatch(r"[0-7]{3,4}", mode_s):
                            _send(501, "Invalid mode")
                            continue
                        _, rp = _resolve_sandboxed_path(self.root_dir, virt_cwd, path_s)
                        os.chmod(rp, int(mode_s, 8) & 0o777)
                        _send(200, "SITE CHMOD command ok")
                    except Exception:
                        _send(550, "SITE CHMOD failed")
                    continue

                _send(502, f"Command {cmd} not implemented")
        except Exception:
            pass
        finally:
            _close_pasv()
            try:
                conn.close()
            except Exception:
                pass
            with self._lock:
                self._client_socks.discard(conn)
                self._active_clients = max(0, self._active_clients - 1)


# ══════════════════════════════════════════════════════════════════════
# 3. 本地零依赖 UDP TFTP 固件/网络设备传输服务器 (RFC 1350 + RFC 2347/2348)
# ══════════════════════════════════════════════════════════════════════


class LocalTftpServer:
    """纯 Python 标准库 TFTP 服务器（支持路由器/交换机/嵌入式 U-Boot/PXE 刷机与 OACK 大块高速传输）。"""

    OP_RRQ = 1
    OP_WRQ = 2
    OP_DATA = 3
    OP_ACK = 4
    OP_ERROR = 5
    OP_OACK = 6
    MAX_UPLOAD_BYTES = 256 * 1024 * 1024
    MAX_CONCURRENT_TRANSFERS = 16

    def __init__(self, on_event: Optional[Callable[[], None]] = None) -> None:
        self.on_event = on_event
        self._lock = threading.RLock()
        self._transfer_sem = threading.BoundedSemaphore(self.MAX_CONCURRENT_TRANSFERS)
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self.bind_host = "127.0.0.1"
        self.port = 0
        self.root_dir: Path = default_ftp_share_dir()
        self.writable = False
        self._logs: deque[dict[str, Any]] = deque(maxlen=250)
        self._bytes_sent = 0
        self._bytes_rcvd = 0
        self._total_transfers = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def get_stats(self) -> dict[str, Any]:
        lan = detect_lan_ip()
        with self._lock:
            return {
                "running": self._running,
                "bind_host": self.bind_host,
                "port": self.port,
                "lan_ip": lan,
                "local_url": f"tftp://127.0.0.1:{self.port}" if self._running else "",
                "lan_url": f"tftp://{lan}:{self.port}" if self._running else "",
                "root_dir": str(self.root_dir),
                "writable": self.writable,
                "total_transfers": self._total_transfers,
                "bytes_sent": self._bytes_sent,
                "bytes_received": self._bytes_rcvd,
                "sent_human": _fmt_bytes(self._bytes_sent),
                "received_human": _fmt_bytes(self._bytes_rcvd),
            }

    def get_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def _emit_log(self, client_ip: str, action: str, detail: str, *, ok: bool = True) -> None:
        rec = {
            "time": dt.datetime.now().strftime("%H:%M:%S"),
            "proto": "TFTP",
            "client_ip": client_ip,
            "action": action,
            "detail": detail,
            "ok": ok,
        }
        with self._lock:
            self._logs.appendleft(rec)
        cb = self.on_event
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def start(
        self,
        root_dir: Path,
        *,
        bind_host: str = "127.0.0.1",
        port: int = 6969,
        writable: bool = False,
    ) -> dict[str, Any]:
        self.stop()
        default_dir = default_ftp_share_dir().expanduser().resolve()
        resolved_root = Path(root_dir).expanduser().resolve()
        if resolved_root == default_dir and not resolved_root.exists():
            resolved_root.mkdir(parents=True, exist_ok=True)
        if not resolved_root.is_dir():
            raise FileNotFoundError(f"TFTP 根目录不存在: {resolved_root}")
        bind_host = (bind_host or "127.0.0.1").strip()

        usock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        usock.bind((bind_host, int(port)))
        actual_port = int(usock.getsockname()[1])

        with self._lock:
            self._sock = usock
            self.bind_host = bind_host
            self.port = actual_port
            self.root_dir = resolved_root
            self.writable = bool(writable)
            self._running = True

        self._thread = threading.Thread(
            target=self._recv_loop,
            args=(usock,),
            name=f"mtools-tftp-srv-{actual_port}",
            daemon=True,
        )
        self._thread.start()
        self._emit_log("SYSTEM", "START", f"TFTP (UDP) 服务已监听 {bind_host}:{actual_port} -> {resolved_root}")
        return self.get_stats()

    def stop(self) -> None:
        with self._lock:
            was_running = self._running
            self._running = False
            s = self._sock
            self._sock = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._thread = None
        if was_running:
            self._emit_log("SYSTEM", "STOP", "TFTP 服务已停止")

    @classmethod
    def _send_error(cls, sock: socket.socket, addr: tuple[str, int], err_code: int, msg: str) -> None:
        pkt = struct.pack("!HH", cls.OP_ERROR, err_code) + msg.encode("utf-8", errors="replace") + b"\x00"
        try:
            sock.sendto(pkt, addr)
        except Exception:
            pass

    @staticmethod
    def _parse_req_options(payload: bytes) -> tuple[str, str, dict[str, str]]:
        parts = [p.decode("utf-8", errors="replace") for p in payload.split(b"\x00")]
        while parts and parts[-1] == "":
            parts.pop()
        if len(parts) < 2:
            raise ValueError("Malformed TFTP request")
        filename = parts[0]
        mode = parts[1].lower()
        opts: dict[str, str] = {}
        idx = 2
        while idx + 1 < len(parts):
            opts[parts[idx].lower()] = parts[idx + 1]
            idx += 2
        return filename, mode, opts

    def _recv_loop(self, usock: socket.socket) -> None:
        while self._running:
            try:
                pkt, client_addr = usock.recvfrom(65535)
            except OSError:
                break
            if len(pkt) < 4:
                continue
            opcode = struct.unpack("!H", pkt[:2])[0]
            if opcode in (self.OP_RRQ, self.OP_WRQ):
                if not self._transfer_sem.acquire(blocking=False):
                    self._send_error(usock, client_addr, 0, "Too many concurrent transfers")
                    continue
                with self._lock:
                    self._total_transfers += 1
                threading.Thread(
                    target=self._handle_transfer,
                    args=(opcode, pkt[2:], client_addr),
                    daemon=True,
                ).start()

    def _handle_transfer(self, opcode: int, req_body: bytes, client_addr: tuple[str, int]) -> None:
        client_ip = client_addr[0]
        tsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        tsock.bind((self.bind_host, 0))
        nv = ""
        try:
            filename, _mode, req_opts = self._parse_req_options(req_body)
            nv, real_path = _resolve_sandboxed_path(self.root_dir, "/", filename)
        except PermissionError:
            self._send_error(tsock, client_addr, 2, "Access violation")
            self._emit_log(client_ip, "DENY", "拦截越界路径请求", ok=False)
            tsock.close()
            self._transfer_sem.release()
            return
        except Exception as exc:
            self._send_error(tsock, client_addr, 4, str(exc))
            tsock.close()
            self._transfer_sem.release()
            return

        blksize = 512
        timeout_sec = 3.0
        ack_opts: dict[str, str] = {}
        if "blksize" in req_opts and req_opts["blksize"].isdigit():
            blksize = max(8, min(65464, int(req_opts["blksize"])))
            ack_opts["blksize"] = str(blksize)
        if "timeout" in req_opts and req_opts["timeout"].isdigit():
            timeout_sec = float(max(1, min(60, int(req_opts["timeout"]))))
            ack_opts["timeout"] = str(int(timeout_sec))
        tsock.settimeout(timeout_sec)

        try:
            if opcode == self.OP_RRQ:
                if not real_path.is_file():
                    self._send_error(tsock, client_addr, 1, "File not found")
                    self._emit_log(client_ip, "RRQ_MISS", f"文件不存在: {nv}", ok=False)
                    return
                fsize = real_path.stat().st_size
                if "tsize" in req_opts:
                    ack_opts["tsize"] = str(fsize)
                if ack_opts:
                    if not self._negotiate_oack(tsock, client_addr, ack_opts, expected_block=0):
                        return

                sent_total = 0
                block_no = 1
                with real_path.open("rb") as rf:
                    while self._running:
                        data = rf.read(blksize)
                        pkt = struct.pack("!HH", self.OP_DATA, block_no & 0xFFFF) + data
                        if not self._send_and_wait_ack(tsock, client_addr, pkt, block_no & 0xFFFF):
                            raise TimeoutError("TFTP ACK timeout")
                        sent_total += len(data)
                        if len(data) < blksize:
                            break
                        block_no += 1
                with self._lock:
                    self._bytes_sent += sent_total
                self._emit_log(client_ip, "RRQ", f"发送 {nv} ({_fmt_bytes(sent_total)})")

            elif opcode == self.OP_WRQ:
                if not self.writable:
                    self._send_error(tsock, client_addr, 2, "Read-only TFTP server")
                    self._emit_log(client_ip, "WRQ_DENY", f"只读模式拒绝上传: {nv}", ok=False)
                    return
                if "tsize" in req_opts and req_opts["tsize"].isdigit():
                    if int(req_opts["tsize"]) > self.MAX_UPLOAD_BYTES:
                        self._send_error(tsock, client_addr, 3, "File exceeds upload limit")
                        return
                    ack_opts["tsize"] = req_opts["tsize"]
                real_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_p = real_path.parent / f".{real_path.name}.{uuid.uuid4().hex}.tftp_part"

                if ack_opts:
                    oack_pkt = struct.pack("!H", self.OP_OACK) + b"".join(
                        f"{k}\x00{v}\x00".encode("ascii") for k, v in ack_opts.items()
                    )
                    tsock.sendto(oack_pkt, client_addr)
                else:
                    tsock.sendto(struct.pack("!HH", self.OP_ACK, 0), client_addr)

                rcvd_total = 0
                expected_blk = 1
                try:
                    with tmp_p.open("wb") as wf:
                        while self._running:
                            dpkt, raddr = self._recv_data_block(tsock, client_addr, expected_blk & 0xFFFF)
                            if raddr != client_addr:
                                continue
                            chunk = dpkt[4:]
                            rcvd_total += len(chunk)
                            if rcvd_total > self.MAX_UPLOAD_BYTES:
                                self._send_error(tsock, client_addr, 3, "File exceeds upload limit")
                                raise ValueError("Upload exceeds maximum size")
                            wf.write(chunk)
                            tsock.sendto(struct.pack("!HH", self.OP_ACK, expected_blk & 0xFFFF), client_addr)
                            if len(chunk) < blksize:
                                break
                            expected_blk += 1
                    os.replace(tmp_p, real_path)
                    with self._lock:
                        self._bytes_rcvd += rcvd_total
                    self._emit_log(client_ip, "WRQ", f"接收 {nv} ({_fmt_bytes(rcvd_total)})")
                except Exception:
                    tmp_p.unlink(missing_ok=True)
                    raise
        except Exception as exc:
            self._emit_log(client_ip, "TFTP_ERR", f"{nv}: {exc}", ok=False)
        finally:
            tsock.close()
            self._transfer_sem.release()

    def _negotiate_oack(
        self,
        tsock: socket.socket,
        client_addr: tuple[str, int],
        ack_opts: dict[str, str],
        *,
        expected_block: int,
    ) -> bool:
        oack_pkt = struct.pack("!H", self.OP_OACK) + b"".join(
            f"{k}\x00{v}\x00".encode("ascii") for k, v in ack_opts.items()
        )
        for _ in range(4):
            tsock.sendto(oack_pkt, client_addr)
            try:
                resp, addr = tsock.recvfrom(1024)
                if addr != client_addr or len(resp) < 4:
                    continue
                op, blk = struct.unpack("!HH", resp[:4])
                if op == self.OP_ACK and blk == expected_block:
                    return True
                if op == self.OP_ERROR:
                    return False
            except socket.timeout:
                continue
        return False

    def _send_and_wait_ack(self, tsock: socket.socket, client_addr: tuple[str, int], pkt: bytes, block_no: int) -> bool:
        for _ in range(5):
            tsock.sendto(pkt, client_addr)
            deadline = time.monotonic() + (tsock.gettimeout() or 3.0)
            while time.monotonic() < deadline:
                try:
                    resp, addr = tsock.recvfrom(1024)
                except socket.timeout:
                    break
                if addr != client_addr or len(resp) < 4:
                    continue
                op, ack_blk = struct.unpack("!HH", resp[:4])
                if op == self.OP_ACK and ack_blk == block_no:
                    return True
                if op == self.OP_ERROR:
                    return False
        return False

    def _recv_data_block(self, tsock: socket.socket, client_addr: tuple[str, int], expected_blk: int) -> tuple[bytes, tuple[str, int]]:
        for _ in range(5):
            try:
                pkt, addr = tsock.recvfrom(65535)
                if addr != client_addr or len(pkt) < 4:
                    continue
                op, blk = struct.unpack("!HH", pkt[:4])
                if op == self.OP_DATA and blk == expected_blk:
                    return pkt, addr
                if op == self.OP_DATA and blk == ((expected_blk - 1) & 0xFFFF):
                    tsock.sendto(struct.pack("!HH", self.OP_ACK, blk), client_addr)
                    continue
                if op == self.OP_ERROR:
                    raise RuntimeError("Client aborted TFTP transfer")
            except socket.timeout:
                if expected_blk > 1:
                    tsock.sendto(struct.pack("!HH", self.OP_ACK, (expected_blk - 1) & 0xFFFF), client_addr)
                continue
        raise TimeoutError("TFTP DATA receive timeout")


# ══════════════════════════════════════════════════════════════════════
# 4. 进程级常驻 FTP + TFTP 服务托管中心（退出子工具页面不断流）
# ══════════════════════════════════════════════════════════════════════


class FtpTftpServerHub:
    """常驻后台的本地 FTP / TFTP 双协议服务器托管单例。"""

    _INSTANCE: Optional["FtpTftpServerHub"] = None
    _LOCK = threading.RLock()

    def __init__(self) -> None:
        self._ui_listener: Optional[Callable[[], None]] = None
        self.ftp = LocalFtpServer(on_event=self._notify_ui)
        self.tftp = LocalTftpServer(on_event=self._notify_ui)
        AppLifecycleRegistry.register("ftp_tftp_server_hub", self.stop_all)

    @classmethod
    def instance(cls) -> "FtpTftpServerHub":
        with cls._LOCK:
            if cls._INSTANCE is None:
                cls._INSTANCE = cls()
            return cls._INSTANCE

    def attach_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        self._ui_listener = cb

    def _notify_ui(self) -> None:
        cb = self._ui_listener
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def get_combined_logs(self, limit: int = 120) -> list[dict[str, Any]]:
        merged = self.ftp.get_logs() + self.tftp.get_logs()
        merged.sort(key=lambda r: r.get("time", ""), reverse=True)
        return merged[:limit]

    def stop_all(self) -> None:
        self.ftp.stop()
        self.tftp.stop()
