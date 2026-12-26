# -*- coding: utf-8 -*-
"""统一远程多标签会话中心 (RemoteSessionHub) 与零依赖 RDP X.224 / TLS / CredSSP 握手证书预检托管服务。

架构与防泄漏保障：
1. 服务层与视图层彻底解耦：RemoteSessionHub 仅持有纯数据与底层协议会话（SshPtySession / RfbVncSession / RdpManagedSession），
   绝不持有任何 Flet Page 或 Control 强引用；视图卸载 (cleanup) 时一键 detach_ui_listener，UI 树 100% 释放。
2. 硬性并发会话上限 (MAX_TABS = 16)，超出时拒绝无限堆积句柄；关闭任意标签页即刻释放其 PTY/Socket/numpy 帧缓冲/临时文件。
3. 全局退出联动 AppLifecycleRegistry，应用关闭时自动销毁全部终端、VNC 连接、RDP 跳板隧道与临时 .rdp 配置文件。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Optional

from cryptography import x509

from services.ftp_tftp_service import FtpClientSession
from services.ipmi_bmc_service import IpmiBmcSession
from services.serial_port_service import SerialPortSession
from services.ssh_pty_service import SshPtySession
from services.vnc_rfb_service import RfbVncSession
from utils.lifecycle import AppLifecycleRegistry


# MS-RDPBCGR §2.2.1.1 / §2.2.1.2 协议常量
RDP_PROTO_STANDARD = 0x00000000
RDP_PROTO_SSL = 0x00000001
RDP_PROTO_HYBRID = 0x00000002      # CredSSP (NLA)
RDP_PROTO_RDSTLS = 0x00000004
RDP_PROTO_HYBRID_EX = 0x00000008

_RDP_NEG_FAIL_REASONS: dict[int, str] = {
    1: "服务端强制要求 SSL/TLS 连接 (SSL_REQUIRED_BY_SERVER)",
    2: "服务端不允许 SSL 连接 (SSL_NOT_ALLOWED_BY_SERVER)",
    3: "服务端无有效 TLS 证书 (SSL_CERT_NOT_ON_SERVER)",
    4: "服务端连接参数不一致 (INCONSISTENT_FLAGS)",
    5: "服务端强制要求开启 NLA 网络级身份验证 (HYBRID_REQUIRED_BY_SERVER)",
    6: "服务端要求 SSL + 用户证书认证 (SSL_WITH_USER_AUTH_REQUIRED)",
}


def inspect_rdp_endpoint(host: str, port: int = 3389, timeout: float = 4.0) -> dict[str, Any]:
    """发送真实 MS-RDPBCGR X.224 Connection Request 探测安全层模式并提取远程 Windows TLS 证书指纹。"""
    t0 = time.perf_counter()
    # 构造带 RDP_NEG_REQ 的 X.224 Connection Request PDU:
    # TPKT(4B) + X.224 LI(1B) + CR_CDT(0xE0) + DST_REF(0) + SRC_REF(1) + CLASS(0) + RDP_NEG_REQ(8B)
    req_protocols = RDP_PROTO_SSL | RDP_PROTO_HYBRID | RDP_PROTO_HYBRID_EX
    neg_req = struct.pack("<BBHI", 0x01, 0x00, 8, req_protocols)
    x224_body = struct.pack("!BHHB", 0xE0, 0, 1, 0) + neg_req
    x224_pdu = bytes([len(x224_body)]) + x224_body
    tpkt = struct.pack("!BBH", 3, 0, 4 + len(x224_pdu)) + x224_pdu

    sock = socket.create_connection((host, int(port)), timeout=timeout)
    tcp_rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    selected_proto = RDP_PROTO_STANDARD
    security_label = "Standard RDP"
    neg_warning = ""
    cert_info: dict[str, str] = {}

    try:
        sock.sendall(tpkt)
        tpkt_hdr = sock.recv(4)
        if len(tpkt_hdr) == 4 and tpkt_hdr[0] == 3:
            total_len = struct.unpack("!H", tpkt_hdr[2:4])[0]
            rem = max(0, min(1024, total_len - 4))
            body = b""
            while len(body) < rem:
                chunk = sock.recv(rem - len(body))
                if not chunk:
                    break
                body += chunk
            # X.224 CC (0xD0) 后可选跟随 8 字节 RDP_NEG_RSP (0x02) 或 RDP_NEG_FAILURE (0x03)
            if len(body) >= 7 and (body[1] & 0xF0) == 0xD0:
                ext = body[7:]
                if len(ext) >= 8:
                    neg_type, _, _, code = struct.unpack("<BBHI", ext[:8])
                    if neg_type == 0x02:
                        selected_proto = code
                        if code & (RDP_PROTO_HYBRID | RDP_PROTO_HYBRID_EX):
                            security_label = "CredSSP / NLA (网络级身份验证)"
                        elif code & RDP_PROTO_SSL:
                            security_label = "TLS 1.2/1.3 加密桌面"
                        else:
                            security_label = "Standard RDP 传统加密"
                    elif neg_type == 0x03:
                        neg_warning = _RDP_NEG_FAIL_REASONS.get(code, f"RDP 协商拒绝码: {code}")

                # 若服务端支持 SSL / Hybrid (NLA)，继续在同一条连接上执行 TLS 握手提取远程机器名与证书
                if selected_proto & (RDP_PROTO_SSL | RDP_PROTO_HYBRID | RDP_PROTO_HYBRID_EX):
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    with ctx.wrap_socket(sock, server_hostname=host) as tls_sock:
                        sock = None  # type: ignore[assignment]
                        der = tls_sock.getpeercert(binary_form=True)
                        tls_ver = tls_sock.version() or "TLS"
                        if der:
                            cert = x509.load_der_x509_certificate(der)
                            cn_attrs = cert.subject.get_attributes_for_oid(x509.oid.NameOID.COMMON_NAME)
                            cn = cn_attrs[0].value if cn_attrs else "-"
                            fp = hashlib.sha256(der).hexdigest().upper()
                            fp_colon = ":".join(fp[i : i + 2] for i in range(0, 32, 2)) + "..."
                            cert_info = {
                                "remote_computer_name": str(cn),
                                "tls_version": tls_ver,
                                "not_after": cert.not_valid_after_utc.strftime("%Y-%m-%d"),
                                "sha256_prefix": fp_colon,
                            }
    except Exception as exc:
        if not cert_info and not neg_warning:
            neg_warning = str(exc)[:120]
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    return {
        "ok": True,
        "host": host,
        "port": int(port),
        "tcp_rtt_ms": tcp_rtt_ms,
        "selected_protocol": selected_proto,
        "security_mode": security_label,
        "certificate": cert_info,
        "warning": neg_warning,
        "checked_at": time.strftime("%H:%M:%S"),
    }


class RdpManagedSession:
    """软件内标签页托管的 RDP 会话（支持自动 SSH 跳板转发、X.224/TLS 预检预览与临时 .rdp 自动清理）。"""

    def __init__(
        self,
        host_item: dict[str, Any],
        *,
        session_id: Optional[str] = None,
        ssh_jump_host: Optional[dict[str, Any]] = None,
    ) -> None:
        self.session_id = session_id or f"rdp-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        self.ssh_jump_host = dict(ssh_jump_host) if ssh_jump_host else None

        self._lock = threading.RLock()
        self._tunnel_proc: Optional[subprocess.Popen] = None
        self._temp_rdp_file: Optional[Path] = None
        self._closed = False
        self.local_tunnel_port: int = 0
        self.inspect_result: Optional[dict[str, Any]] = None
        self.last_launch_message: str = ""
        self.started_at: str = time.strftime("%H:%M:%S")
        AppLifecycleRegistry.register(f"rdp_tab:{self.session_id}", self.close)

    @property
    def effective_endpoint(self) -> tuple[str, int]:
        if self.local_tunnel_port > 0 and self._tunnel_proc and self._tunnel_proc.poll() is None:
            return "127.0.0.1", self.local_tunnel_port
        return str(self.host_item["host"]).strip(), int(self.host_item.get("port") or 3389)

    @property
    def is_tunnel_alive(self) -> bool:
        return bool(self._tunnel_proc and self._tunnel_proc.poll() is None and self.local_tunnel_port > 0)

    def ensure_tunnel_if_needed(self) -> tuple[str, int]:
        if not self.ssh_jump_host:
            return str(self.host_item["host"]).strip(), int(self.host_item.get("port") or 3389)
        with self._lock:
            if self.is_tunnel_alive:
                return "127.0.0.1", self.local_tunnel_port

            from services.remote_manager_service import RemoteManagerService
            from services.ssh_pty_service import _AskpassGuard

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                lport = int(s.getsockname()[1])

            tcfg = {
                "mode": "local",
                "bind_host": "127.0.0.1",
                "local_port": lport,
                "remote_host": str(self.host_item["host"]).strip(),
                "remote_port": int(self.host_item.get("port") or 3389),
            }
            raw_cmd = RemoteManagerService.build_tunnel_command(tcfg, self.ssh_jump_host)
            pwd = str(self.ssh_jump_host.get("password") or "")
            if pwd:
                cmd: list[str] = []
                skip = False
                for idx, tok in enumerate(raw_cmd):
                    if skip:
                        skip = False
                        continue
                    if tok == "-o" and idx + 1 < len(raw_cmd) and raw_cmd[idx + 1] == "BatchMode=yes":
                        skip = True
                        continue
                    cmd.append(tok)
            else:
                cmd = raw_cmd

            askpass = _AskpassGuard(pwd)
            env = None
            if askpass.env_patch:
                import os
                env = os.environ.copy()
                env.update(askpass.env_patch)
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                ready = False
                for _ in range(30):
                    if proc.poll() is not None:
                        break
                    try:
                        with socket.create_connection(("127.0.0.1", lport), timeout=0.15):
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
                            _, err_b = proc.communicate(timeout=2)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            _, err_b = proc.communicate(timeout=2)
                        err = (err_b.decode("utf-8", errors="replace") if err_b else "").strip()
                    except Exception:
                        pass
                    raise RuntimeError(f"RDP SSH 跳板隧道建立失败: {err or '超时'}")

                def _drain(p: subprocess.Popen) -> None:
                    try:
                        if p.stderr:
                            while p.stderr.read(4096):
                                pass
                    except Exception:
                        pass
                    finally:
                        if p.stderr:
                            try:
                                p.stderr.close()
                            except Exception:
                                pass

                threading.Thread(target=_drain, args=(proc,), daemon=True).start()
                self._tunnel_proc = proc
                self.local_tunnel_port = lport
                return "127.0.0.1", lport
            finally:
                askpass.cleanup()

    def probe_handshake(self, timeout: float = 4.0) -> dict[str, Any]:
        try:
            dial_host, dial_port = self.ensure_tunnel_if_needed()
            res = inspect_rdp_endpoint(dial_host, dial_port, timeout=timeout)
            res["via_ssh_tunnel"] = bool(self.ssh_jump_host)
            self.inspect_result = res
            return res
        except Exception as exc:
            res = {
                "ok": False,
                "host": self.host_item.get("host", ""),
                "port": int(self.host_item.get("port") or 3389),
                "error": str(exc),
                "checked_at": time.strftime("%H:%M:%S"),
            }
            self.inspect_result = res
            return res

    def launch_native_client(self, service) -> tuple[bool, str]:
        dial_host, dial_port = self.ensure_tunnel_if_needed()
        effective_item = dict(self.host_item)
        effective_item["host"] = dial_host
        effective_item["port"] = dial_port
        ok, msg = service.launch_rdp(effective_item)
        # 记录生成的临时 .rdp 路径以便关闭标签页时清理
        try:
            self._temp_rdp_file = service.export_rdp_file(effective_item)
        except Exception:
            pass
        self.last_launch_message = msg
        return ok, msg

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"rdp_tab:{self.session_id}")
        with self._lock:
            if self._closed:
                return
            self._closed = True
            tp = self._tunnel_proc
            self._tunnel_proc = None
            self.local_tunnel_port = 0
            rdp_f = self._temp_rdp_file
            self._temp_rdp_file = None

        if tp is not None:
            try:
                if tp.poll() is None:
                    tp.terminate()
                    try:
                        tp.wait(timeout=1.2)
                    except subprocess.TimeoutExpired:
                        tp.kill()
            except Exception:
                pass
            finally:
                for s in (tp.stdin, tp.stdout, tp.stderr):
                    if s:
                        try:
                            s.close()
                        except Exception:
                            pass

        if rdp_f is not None:
            try:
                rdp_f.unlink(missing_ok=True)
            except Exception:
                pass


@dataclass
class RemoteTabEntry:
    """单个打开的远程工作台标签页状态（纯数据 + 协议会话，不含任何 UI 控件对象）。"""

    tab_id: str
    protocol: str  # "ssh" | "ftp" | "vnc" | "rdp" | "ipmi" | "serial"
    title: str
    host_item: dict[str, Any]
    ssh_session: Optional[SshPtySession] = None
    ftp_session: Optional[FtpClientSession] = None
    vnc_session: Optional[RfbVncSession] = None
    rdp_session: Optional[RdpManagedSession] = None
    ipmi_session: Optional[IpmiBmcSession] = None
    serial_session: Optional[SerialPortSession] = None
    # SSH / FTP 远程文件浏览器状态与目录缓存
    file_panel_visible: bool = False
    remote_cwd: str = "~"
    remote_entries: list[dict[str, Any]] = field(default_factory=list)
    dir_cache: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    show_hidden_files: bool = True
    file_filter: str = ""
    file_loading: bool = False
    # VNC 与 SSH 交互模式状态（SSH 默认直接进入实时交互终端模式）
    vnc_interactive: bool = True
    vnc_kbd_capture: bool = True
    ssh_raw_kbd: bool = True
    # IPMI / BMC 子页签与筛选状态
    ipmi_sub_tab: str = "overview"  # "overview" | "sensors" | "sel" | "sol"
    ipmi_sensor_filter: str = "all"
    ipmi_sensor_query: str = ""
    ipmi_sel_query: str = ""
    # Serial 串口工作台模式与草稿
    serial_view_mode: str = "terminal"  # "terminal" | "hex"
    serial_raw_kbd: bool = True
    serial_send_draft: str = ""
    serial_cyclic_ms: str = "1000"

    @property
    def is_alive(self) -> bool:
        if self.protocol == "ssh" and self.ssh_session:
            return self.ssh_session.is_running
        if self.protocol == "ftp" and self.ftp_session:
            return self.ftp_session.is_running
        if self.protocol == "vnc" and self.vnc_session:
            return self.vnc_session.is_running
        if self.protocol == "rdp" and self.rdp_session:
            return bool((self.rdp_session.inspect_result or {}).get("ok")) or bool(self.rdp_session.last_launch_message)
        if self.protocol == "ipmi" and self.ipmi_session:
            return self.ipmi_session.is_running
        if self.protocol == "serial" and self.serial_session:
            return self.serial_session.is_running
        return False

    def close_resources(self) -> None:
        if self.ssh_session is not None:
            self.ssh_session.close()
            self.ssh_session = None
        if self.ftp_session is not None:
            self.ftp_session.close()
            self.ftp_session = None
        if self.vnc_session is not None:
            self.vnc_session.close()
            self.vnc_session = None
        if self.rdp_session is not None:
            self.rdp_session.close()
            self.rdp_session = None
        if self.ipmi_session is not None:
            self.ipmi_session.close()
            self.ipmi_session = None
        if self.serial_session is not None:
            self.serial_session.close()
            self.serial_session = None
        self.remote_entries.clear()
        self.dir_cache.clear()


class RemoteSessionHub:
    """进程级多标签远程连接中心（严控最大并发与零 UI 引用泄漏）。"""

    MAX_TABS = 16
    _singleton: Optional["RemoteSessionHub"] = None
    _singleton_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tabs: dict[str, RemoteTabEntry] = {}
        self._tab_order: list[str] = []
        self.active_tab_id: Optional[str] = None
        self._view_notifier: Optional[Callable[[str], None]] = None
        AppLifecycleRegistry.register(f"remote_session_hub:{id(self)}", self.close_all)

    @classmethod
    def instance(cls) -> "RemoteSessionHub":
        with cls._singleton_lock:
            if cls._singleton is None:
                cls._singleton = cls()
            return cls._singleton

    def attach_view_notifier(self, cb: Optional[Callable[[str], None]]) -> None:
        """挂载当前可见视图的刷新回调，并为所有活跃会话绑定轻量转发。"""
        with self._lock:
            self._view_notifier = cb
            for tid, entry in self._tabs.items():
                self._bind_entry_listener(tid, entry)

    def detach_view_notifier(self) -> None:
        """视图销毁或切走时调用：彻底断开所有底层会话对 UI 闭包的引用，0 控件残留。"""
        with self._lock:
            self._view_notifier = None
            for entry in self._tabs.values():
                if entry.ssh_session is not None:
                    entry.ssh_session.set_ui_listener(None)
                if entry.ftp_session is not None:
                    entry.ftp_session.set_ui_listener(None)
                if entry.vnc_session is not None:
                    entry.vnc_session.set_ui_listener(None)
                if entry.ipmi_session is not None:
                    entry.ipmi_session.set_ui_listener(None)
                if entry.serial_session is not None:
                    entry.serial_session.set_ui_listener(None)

    def _bind_entry_listener(self, tab_id: str, entry: RemoteTabEntry) -> None:
        if self._view_notifier is None:
            if entry.ssh_session:
                entry.ssh_session.set_ui_listener(None)
            if entry.ftp_session:
                entry.ftp_session.set_ui_listener(None)
            if entry.vnc_session:
                entry.vnc_session.set_ui_listener(None)
            if entry.ipmi_session:
                entry.ipmi_session.set_ui_listener(None)
            if entry.serial_session:
                entry.serial_session.set_ui_listener(None)
            return

        def _notify(tid: str = tab_id) -> None:
            cb = self._view_notifier
            if cb is not None:
                try:
                    cb(tid)
                except Exception:
                    pass

        if entry.ssh_session is not None:
            entry.ssh_session.set_ui_listener(_notify)
        if entry.ftp_session is not None:
            entry.ftp_session.set_ui_listener(_notify)
        if entry.vnc_session is not None:
            entry.vnc_session.set_ui_listener(_notify)
        if entry.ipmi_session is not None:
            entry.ipmi_session.set_ui_listener(_notify)
        if entry.serial_session is not None:
            entry.serial_session.set_ui_listener(_notify)

    def list_tabs(self) -> list[RemoteTabEntry]:
        with self._lock:
            return [self._tabs[tid] for tid in self._tab_order if tid in self._tabs]

    def get_tab(self, tab_id: Optional[str]) -> Optional[RemoteTabEntry]:
        if not tab_id:
            return None
        with self._lock:
            return self._tabs.get(tab_id)

    def open_tab(
        self,
        host_item: dict[str, Any],
        *,
        ssh_jump_host: Optional[dict[str, Any]] = None,
        reuse_existing: bool = False,
        custom_ssh_argv: Optional[list[str]] = None,
    ) -> RemoteTabEntry:
        proto = str(host_item.get("protocol") or "ssh").lower().strip()
        with self._lock:
            if reuse_existing and host_item.get("id"):
                for tid in self._tab_order:
                    ent = self._tabs[tid]
                    if ent.host_item.get("id") == host_item.get("id") and ent.is_alive:
                        self.active_tab_id = tid
                        return ent

            if len(self._tabs) >= self.MAX_TABS:
                raise RuntimeError(f"同时打开的远程标签页已达上限 ({self.MAX_TABS} 个)，请先关闭闲置标签页")

            tab_id = f"tab-{uuid.uuid4().hex[:8]}"
            base_title = str(host_item.get("name") or host_item.get("host") or proto.upper())
            # 同名主机多开标签时自动标注 #2, #3
            same_cnt = sum(1 for t in self._tabs.values() if t.host_item.get("id") and t.host_item.get("id") == host_item.get("id"))
            title = f"{base_title} #{same_cnt + 1}" if same_cnt > 0 else base_title

            entry = RemoteTabEntry(
                tab_id=tab_id,
                protocol=proto,
                title=title,
                host_item=dict(host_item),
            )
            if proto == "ssh":
                entry.ssh_session = SshPtySession(host_item, session_id=tab_id, custom_argv=custom_ssh_argv)
            elif proto == "ftp":
                init_dir = str((host_item.get("ftp_options") or {}).get("initial_dir") or "/")
                entry.remote_cwd = init_dir or "/"
                entry.file_panel_visible = True
                entry.ftp_session = FtpClientSession(host_item, session_id=tab_id)
            elif proto == "vnc":
                entry.vnc_session = RfbVncSession(host_item, session_id=tab_id, ssh_jump_host=ssh_jump_host)
            elif proto == "ipmi":
                entry.ipmi_session = IpmiBmcSession(host_item, session_id=tab_id)
            elif proto == "serial":
                entry.serial_session = SerialPortSession(host_item, session_id=tab_id)
            else:
                entry.rdp_session = RdpManagedSession(host_item, session_id=tab_id, ssh_jump_host=ssh_jump_host)

            self._tabs[tab_id] = entry
            self._tab_order.append(tab_id)
            self.active_tab_id = tab_id
            self._bind_entry_listener(tab_id, entry)
            return entry

    def close_tab(self, tab_id: str) -> None:
        with self._lock:
            entry = self._tabs.pop(tab_id, None)
            if tab_id in self._tab_order:
                self._tab_order.remove(tab_id)
            if self.active_tab_id == tab_id:
                self.active_tab_id = self._tab_order[-1] if self._tab_order else None
        if entry is not None:
            entry.close_resources()

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._tabs.values())
            self._tabs.clear()
            self._tab_order.clear()
            self.active_tab_id = None
        for ent in entries:
            try:
                ent.close_resources()
            except Exception:
                pass
