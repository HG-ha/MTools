# -*- coding: utf-8 -*-
"""零新增依赖纯 Python RFB 3.3/3.7/3.8 (VNC) 实时远程桌面客户端引擎（RFC 6143）。

支持特性：
- 协议握手与安全协商：None (Type 1) 与标准 VNC DES 挑战应答密码认证 (Type 2，位反转密钥)
- 帧缓冲矩形增量解码：Raw (0)、CopyRect (1)、Hextile (5)、Zlib (6) 与 DesktopSize (-223) 动态分辨率调整
- 双向交互控制：鼠标点击/拖拽/滚轮 (PointerEvent)、X11 Keysym 键盘按键/组合键 (KeyEvent) 与剪贴板同步
- 防内存泄漏设计：
  1. 全程仅分配唯一一块固定尺寸 numpy uint8 RGB 帧缓冲数组并就地覆写，不保存任何历史帧队列
  2. JPEG 编码带脏标记与最高 ~10 FPS 节流，无 UI 监听时不执行图像编码
  3. 关闭会话时立即关闭 socket / SSH 跳板子进程并置空帧缓冲引用，内存瞬时归还
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time
import uuid
import zlib
from typing import Any, Callable, Optional

from Crypto.Cipher import DES
import numpy as np
from PIL import Image

from utils.lifecycle import AppLifecycleRegistry


# 常用 X11 Keysym 映射表（RFC 6143 §7.5.4）
X11_KEYSYMS: dict[str, int] = {
    "BackSpace": 0xFF08,
    "Backspace": 0xFF08,
    "Tab": 0xFF09,
    "Return": 0xFF0D,
    "Enter": 0xFF0D,
    "Escape": 0xFF1B,
    "Esc": 0xFF1B,
    "Insert": 0xFF63,
    "Delete": 0xFFFF,
    "Home": 0xFF50,
    "Left": 0xFF51,
    "Arrow Left": 0xFF51,
    "Up": 0xFF52,
    "Arrow Up": 0xFF52,
    "Right": 0xFF53,
    "Arrow Right": 0xFF53,
    "Down": 0xFF54,
    "Arrow Down": 0xFF54,
    "Page Up": 0xFF55,
    "Page Down": 0xFF56,
    "End": 0xFF57,
    "F1": 0xFFBE,
    "F2": 0xFFBF,
    "F3": 0xFFC0,
    "F4": 0xFFC1,
    "F5": 0xFFC2,
    "F6": 0xFFC3,
    "F7": 0xFFC4,
    "F8": 0xFFC5,
    "F9": 0xFFC6,
    "F10": 0xFFC7,
    "F11": 0xFFC8,
    "F12": 0xFFC9,
    "Shift_L": 0xFFE1,
    "Control_L": 0xFFE3,
    "Alt_L": 0xFFE9,
    "Super_L": 0xFFEB,
}

_MODIFIER_ONLY_KEYS: set[str] = {
    "",
    "shift", "shift left", "shift right",
    "control", "control left", "control right",
    "alt", "alt left", "alt right",
    "meta", "meta left", "meta right", "super",
    "caps lock", "num lock", "scroll lock",
}

_SPECIAL_KEY_MAP: dict[str, int] = {
    "enter": 0xFF0D,
    "return": 0xFF0D,
    "numpad enter": 0xFF0D,
    "backspace": 0xFF08,
    "tab": 0xFF09,
    "escape": 0xFF1B,
    "esc": 0xFF1B,
    "delete": 0xFFFF,
    "insert": 0xFF63,
    "home": 0xFF50,
    "end": 0xFF57,
    "page up": 0xFF55,
    "pageup": 0xFF55,
    "page down": 0xFF56,
    "pagedown": 0xFF56,
    "arrow left": 0xFF51,
    "left": 0xFF51,
    "arrow up": 0xFF52,
    "up": 0xFF52,
    "arrow right": 0xFF53,
    "right": 0xFF53,
    "arrow down": 0xFF54,
    "down": 0xFF54,
    "space": 0x0020,
    " ": 0x0020,
    **{f"f{i}": 0xFFBD + i for i in range(1, 13)},
}

_NAMED_PUNCT_MAP: dict[str, str] = {
    "minus": "-",
    "equal": "=",
    "bracket left": "[",
    "bracket right": "]",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "backquote": "`",
    "comma": ",",
    "period": ".",
    "slash": "/",
}

_SHIFT_ASCII_MAP: dict[str, str] = {
    "1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
    "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
    "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|",
    ";": ":", "'": '"', ",": "<", ".": ">", "/": "?", "`": "~",
}


def flet_key_event_to_vnc_keysyms(
    key: str,
    *,
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    meta: bool = False,
) -> list[int]:
    """将 Flet KeyboardEvent 转换为按顺序按下的 X11 Keysym 序列（供 send_combo / tap_key 发送至远程主机）。"""
    raw = str(key or "")
    norm = raw.lower()
    if norm in _MODIFIER_ONLY_KEYS:
        return []

    mods: list[int] = []
    if ctrl:
        mods.append(X11_KEYSYMS["Control_L"])
    if alt:
        mods.append(X11_KEYSYMS["Alt_L"])
    if meta:
        mods.append(X11_KEYSYMS["Super_L"])

    if norm in _SPECIAL_KEY_MAP:
        if shift:
            mods.append(X11_KEYSYMS["Shift_L"])
        return [*mods, _SPECIAL_KEY_MAP[norm]]

    ch = _NAMED_PUNCT_MAP.get(norm, raw)
    if len(ch) != 1:
        return []

    if ch.isalpha():
        if shift:
            if mods:
                return [*mods, X11_KEYSYMS["Shift_L"], ord(ch.lower())]
            return [X11_KEYSYMS["Shift_L"], ord(ch.upper())]
        return [*mods, ord(ch.lower())]

    if shift and not mods and ch in _SHIFT_ASCII_MAP:
        return [X11_KEYSYMS["Shift_L"], ord(_SHIFT_ASCII_MAP[ch])]

    if shift:
        mods.append(X11_KEYSYMS["Shift_L"])
    code = ord(ch)
    return [*mods, code if 0x20 <= code <= 0x7E else (0x01000000 | code)]


def vnc_des_encrypt_challenge(password: str, challenge_16b: bytes) -> bytes:
    """按 VNC RFB 标准对 8 字节密码逐字节翻转比特序后执行 DES-ECB 加密 16 字节挑战码。"""
    if len(challenge_16b) != 16:
        raise ValueError("VNC challenge 长度必须为 16 字节")
    pwd_bytes = (password or "").encode("latin-1", errors="replace")[:8].ljust(8, b"\x00")
    reversed_key = bytes(int(f"{b:08b}"[::-1], 2) for b in pwd_bytes)
    cipher = DES.new(reversed_key, DES.MODE_ECB)
    return cipher.encrypt(challenge_16b)


class RfbVncSession:
    """软件内实时交互式 VNC (RFB) 会话。"""

    MAX_DIMENSION = 8192

    def __init__(
        self,
        host_item: dict[str, Any],
        *,
        session_id: Optional[str] = None,
        ssh_jump_host: Optional[dict[str, Any]] = None,
    ) -> None:
        self.session_id = session_id or f"vnc-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        self.ssh_jump_host = dict(ssh_jump_host) if ssh_jump_host else None

        self.width: int = 0
        self.height: int = 0
        self.desktop_name: str = ""
        self.remote_clipboard: str = ""
        self.started_at: str = ""
        self.last_error: str = ""
        self.frames_received: int = 0

        self._fb_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._fb: Optional[np.ndarray] = None
        self._zlib_decomp = zlib.decompressobj()

        self._sock: Optional[socket.socket] = None
        self._tunnel_proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._running = False
        self._closed = False

        self._ui_listener: Optional[Callable[[], None]] = None
        self._frame_dirty = False
        self._last_emit_ts = 0.0
        self._pending_timer: Optional[threading.Timer] = None

    @property
    def is_running(self) -> bool:
        return bool(self._running and not self._closed and self._sock is not None)

    @property
    def status_text(self) -> str:
        if self.is_running:
            return f"在线 {self.width}×{self.height}"
        if self.last_error:
            return f"断开: {self.last_error[:32]}"
        return "连接中"

    def set_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        with self._fb_lock:
            self._ui_listener = cb

    def _read_exact(self, n: int) -> bytes:
        sock = self._sock
        if sock is None:
            raise ConnectionError("VNC socket 已关闭")
        chunks: list[bytes] = []
        rem = n
        while rem > 0:
            buf = sock.recv(min(65536, rem))
            if not buf:
                raise EOFError("远程 VNC 服务已断开连接")
            chunks.append(buf)
            rem -= len(buf)
        return b"".join(chunks) if len(chunks) > 1 else (chunks[0] if chunks else b"")

    def _send_bytes(self, payload: bytes) -> bool:
        with self._send_lock:
            sock = self._sock
            if sock is None or self._closed:
                return False
            try:
                sock.sendall(payload)
                return True
            except OSError:
                return False

    def _start_optional_ssh_tunnel(self) -> tuple[str, int]:
        target_host = str(self.host_item["host"]).strip()
        target_port = int(self.host_item.get("port") or 5900)
        if not self.ssh_jump_host:
            return target_host, target_port

        from services.remote_manager_service import RemoteManagerService
        from services.ssh_pty_service import _AskpassGuard

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            local_port = int(s.getsockname()[1])

        tunnel_cfg = {
            "mode": "local",
            "bind_host": "127.0.0.1",
            "local_port": local_port,
            "remote_host": target_host,
            "remote_port": target_port,
        }
        cmd = RemoteManagerService.build_tunnel_command(tunnel_cfg, self.ssh_jump_host)
        if str(self.ssh_jump_host.get("password") or ""):
            cmd = [c for c in cmd if c != "BatchMode=yes"]
            # 移除紧邻的孤立 -o
            cleaned_cmd: list[str] = []
            skip_next = False
            raw_cmd = RemoteManagerService.build_tunnel_command(tunnel_cfg, self.ssh_jump_host)
            for idx, tok in enumerate(raw_cmd):
                if skip_next:
                    skip_next = False
                    continue
                if tok == "-o" and idx + 1 < len(raw_cmd) and raw_cmd[idx + 1] == "BatchMode=yes":
                    skip_next = True
                    continue
                cleaned_cmd.append(tok)
            cmd = cleaned_cmd

        env = None
        askpass = _AskpassGuard(str(self.ssh_jump_host.get("password") or ""))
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
            self._tunnel_proc = proc
            ready = False
            for _ in range(30):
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
                        _, err_b = proc.communicate(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        _, err_b = proc.communicate(timeout=2)
                    err = (err_b.decode("utf-8", errors="replace") if err_b else "").strip()
                except Exception:
                    pass
                raise RuntimeError(f"SSH 跳板隧道建立失败: {err or '连接超时'}")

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
            return "127.0.0.1", local_port
        finally:
            askpass.cleanup()

    def connect(self, timeout: float = 8.0) -> None:
        if self.is_running:
            return
        self._closed = False
        self.last_error = ""
        self._zlib_decomp = zlib.decompressobj()

        try:
            dial_host, dial_port = self._start_optional_ssh_tunnel()
            sock = socket.create_connection((dial_host, dial_port), timeout=timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock

            # 1. ProtocolVersion 协商
            ver_line = self._read_exact(12).decode("ascii", errors="replace")
            if not ver_line.startswith("RFB "):
                raise RuntimeError(f"目标端口返回的不是有效 VNC RFB 协议头: {ver_line!r}")
            try:
                maj_s, min_s = ver_line[4:11].split(".")
                s_maj, s_min = int(maj_s), int(min_s)
            except Exception:
                s_maj, s_min = 3, 8

            if (s_maj, s_min) >= (3, 8):
                proto = (3, 8)
                self._send_bytes(b"RFB 003.008\n")
            elif (s_maj, s_min) == (3, 7):
                proto = (3, 7)
                self._send_bytes(b"RFB 003.007\n")
            else:
                proto = (3, 3)
                self._send_bytes(b"RFB 003.003\n")

            # 2. Security 认证协商
            pwd = str(self.host_item.get("password") or "")
            if proto == (3, 3):
                sec_type = struct.unpack("!I", self._read_exact(4))[0]
                if sec_type == 0:
                    rlen = struct.unpack("!I", self._read_exact(4))[0]
                    reason = self._read_exact(min(rlen, 2048)).decode("utf-8", errors="replace")
                    raise RuntimeError(f"VNC 连接被拒绝: {reason}")
                chosen = sec_type
            else:
                num_sec = self._read_exact(1)[0]
                if num_sec == 0:
                    rlen = struct.unpack("!I", self._read_exact(4))[0]
                    reason = self._read_exact(min(rlen, 2048)).decode("utf-8", errors="replace")
                    raise RuntimeError(f"VNC 握手失败: {reason}")
                sec_types = list(self._read_exact(num_sec))
                if 2 in sec_types and pwd:
                    chosen = 2
                elif 1 in sec_types:
                    chosen = 1
                elif 2 in sec_types:
                    raise RuntimeError("该 VNC 主机需要密码认证，请在主机配置中填写 VNC 密码")
                elif 30 in sec_types:
                    raise RuntimeError(
                        "目标 macOS 仅开启了 Apple 私有认证 (ARD)，请在远程 Mac「共享 → 屏幕共享 → 电脑设置」"
                        "勾选「VNC 显示程序可以使用密码控制屏幕」，或点击「原生客户端」拉起系统屏幕共享"
                    )
                else:
                    raise RuntimeError(f"不支持的 VNC 加密扩展类型: {sec_types}")
                self._send_bytes(bytes([chosen]))

            if chosen == 2:
                challenge = self._read_exact(16)
                resp = vnc_des_encrypt_challenge(pwd, challenge)
                self._send_bytes(resp)
                sec_res = struct.unpack("!I", self._read_exact(4))[0]
                if sec_res != 0:
                    msg = "VNC 密码校验失败"
                    if proto == (3, 8):
                        try:
                            rlen = struct.unpack("!I", self._read_exact(4))[0]
                            msg += ": " + self._read_exact(min(rlen, 1024)).decode("utf-8", errors="replace")
                        except Exception:
                            pass
                    raise RuntimeError(msg)
            elif chosen == 1 and proto == (3, 8):
                sec_res = struct.unpack("!I", self._read_exact(4))[0]
                if sec_res != 0:
                    raise RuntimeError("VNC 免密握手未通过")

            # 3. ClientInit (shared = 1) & ServerInit
            self._send_bytes(b"\x01")
            init_hdr = self._read_exact(24)
            fb_w, fb_h = struct.unpack("!HH", init_hdr[:4])
            name_len = struct.unpack("!I", init_hdr[20:24])[0]
            name_bytes = self._read_exact(min(name_len, 4096))
            if name_len > 4096:
                remain = name_len - 4096
                while remain > 0:
                    step = min(remain, 65536)
                    self._read_exact(step)
                    remain -= step

            if not (1 <= fb_w <= self.MAX_DIMENSION and 1 <= fb_h <= self.MAX_DIMENSION):
                raise RuntimeError(f"远程桌面分辨率异常: {fb_w}×{fb_h}")

            with self._fb_lock:
                self.width = fb_w
                self.height = fb_h
                self.desktop_name = name_bytes.decode("utf-8", errors="replace")
                self._fb = np.zeros((fb_h, fb_w, 3), dtype=np.uint8)

            # 4. 请求统一 32-bit little-endian RGBX 像素格式（内存字节序 [R, G, B, X]，零通道转换开销）
            pix_fmt = struct.pack(
                "!B3xBBBBHHHBBB3x",
                0,
                32, 24, 0, 1,
                255, 255, 255,
                0, 8, 16,
            )
            self._send_bytes(pix_fmt)

            # 5. 声明支持的编码：CopyRect(1), Zlib(6), Hextile(5), Raw(0), DesktopSize(-223)
            encs = [1, 6, 5, 0, -223]
            enc_pkt = struct.pack(f"!BxH{len(encs)}i", 2, len(encs), *encs)
            self._send_bytes(enc_pkt)

            sock.settimeout(None)
            self._running = True
            self.started_at = time.strftime("%H:%M:%S")
            AppLifecycleRegistry.register(f"vnc_rfb:{self.session_id}", self.close)

            # 请求首帧完整画面
            self.request_update(incremental=False)

            self._reader_thread = threading.Thread(
                target=self._recv_loop,
                name=f"mtools-vnc-{self.session_id}",
                daemon=True,
            )
            self._reader_thread.start()
        except Exception as exc:
            self.last_error = str(exc)
            self.close()
            raise

    def request_update(self, *, incremental: bool = True) -> bool:
        pkt = struct.pack("!BBHHHH", 3, 1 if incremental else 0, 0, 0, self.width, self.height)
        return self._send_bytes(pkt)

    def _recv_loop(self) -> None:
        try:
            while not self._closed and self._sock is not None:
                mtype = self._read_exact(1)[0]
                if mtype == 0:  # FramebufferUpdate
                    _, nrects = struct.unpack("!BH", self._read_exact(3))
                    for _ in range(nrects):
                        rx, ry, rw, rh, enc = struct.unpack("!HHHHi", self._read_exact(12))
                        self._decode_rect(rx, ry, rw, rh, enc)
                    self.frames_received += 1
                    self._mark_dirty_and_notify()
                    # 短暂呼吸间隔后请求下一轮增量帧，防止高刷桌面占满单核 CPU（约 15~25 FPS 流畅自适应）
                    time.sleep(0.035)
                    if not self._closed:
                        self.request_update(incremental=True)
                elif mtype == 1:  # SetColourMapEntries
                    _, ncols = struct.unpack("!BH", self._read_exact(3))
                    self._read_exact(ncols * 6)
                elif mtype == 2:  # Bell
                    pass
                elif mtype == 3:  # ServerCutText
                    _, clen = struct.unpack("!3sI", self._read_exact(7))
                    raw_clip = self._read_exact(min(clen, 1_048_576))
                    if clen > 1_048_576:
                        remain = clen - 1_048_576
                        while remain > 0:
                            step = min(remain, 65536)
                            self._read_exact(step)
                            remain -= step
                    self.remote_clipboard = raw_clip.decode("utf-8", errors="replace")
                else:
                    break
        except Exception as exc:
            if not self._closed:
                self.last_error = str(exc)
        finally:
            self._running = False
            self._mark_dirty_and_notify(force=True)

    def _decode_rect(self, x: int, y: int, w: int, h: int, enc: int) -> None:
        if enc == -223:  # DesktopSize pseudo-encoding
            if 1 <= w <= self.MAX_DIMENSION and 1 <= h <= self.MAX_DIMENSION:
                with self._fb_lock:
                    self.width = w
                    self.height = h
                    self._fb = np.zeros((h, w, 3), dtype=np.uint8)
            return

        if w == 0 or h == 0:
            return

        if enc == 0:  # Raw (4 bytes/pixel RGBX)
            raw = self._read_exact(w * h * 4)
            arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 4))[:, :, :3]
            with self._fb_lock:
                if self._fb is not None:
                    ch = min(h, self.height - y)
                    cw = min(w, self.width - x)
                    if ch > 0 and cw > 0:
                        self._fb[y : y + ch, x : x + cw] = arr[:ch, :cw]
            return

        if enc == 1:  # CopyRect
            src_x, src_y = struct.unpack("!HH", self._read_exact(4))
            with self._fb_lock:
                if self._fb is not None:
                    ch = min(h, self.height - y, self.height - src_y)
                    cw = min(w, self.width - x, self.width - src_x)
                    if ch > 0 and cw > 0:
                        self._fb[y : y + ch, x : x + cw] = self._fb[src_y : src_y + ch, src_x : src_x + cw].copy()
            return

        if enc == 6:  # Zlib
            expected_len = w * h * 4
            if expected_len > self.MAX_DIMENSION * self.MAX_DIMENSION * 4:
                raise RuntimeError("Zlib 矩形尺寸超限")
            zlen = struct.unpack("!I", self._read_exact(4))[0]
            if zlen > 64 * 1024 * 1024:
                raise RuntimeError("Zlib 压缩载荷超过上限")
            zdata = self._read_exact(zlen)
            raw = self._zlib_decomp.decompress(zdata, max_length=expected_len)
            if self._zlib_decomp.unconsumed_tail or len(raw) != expected_len:
                raise RuntimeError("Zlib 解压数据长度异常")
            arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 4))[:, :, :3]
            with self._fb_lock:
                if self._fb is not None:
                    ch = min(h, self.height - y)
                    cw = min(w, self.width - x)
                    if ch > 0 and cw > 0:
                        self._fb[y : y + ch, x : x + cw] = arr[:ch, :cw]
            return

        if enc == 5:  # Hextile (16x16 tiles, RFC 6143 §7.7.4)
            bg = np.zeros(3, dtype=np.uint8)
            fg = np.zeros(3, dtype=np.uint8)
            for ty in range(y, y + h, 16):
                th = min(16, y + h - ty)
                for tx in range(x, x + w, 16):
                    tw = min(16, x + w - tx)
                    subenc = self._read_exact(1)[0]
                    if subenc & 1:  # Raw tile
                        traw = self._read_exact(tw * th * 4)
                        tarr = np.frombuffer(traw, dtype=np.uint8).reshape((th, tw, 4))[:, :, :3]
                        with self._fb_lock:
                            if self._fb is not None:
                                self._fb[ty : ty + th, tx : tx + tw] = tarr
                        continue
                    if subenc & 2:  # BackgroundSpecified
                        bg = np.frombuffer(self._read_exact(4), dtype=np.uint8)[:3].copy()
                    with self._fb_lock:
                        if self._fb is not None:
                            self._fb[ty : ty + th, tx : tx + tw] = bg
                    if subenc & 4:  # ForegroundSpecified
                        fg = np.frombuffer(self._read_exact(4), dtype=np.uint8)[:3].copy()
                    if subenc & 8:  # AnySubrects
                        nsub = self._read_exact(1)[0]
                        coloured = bool(subenc & 16)
                        for _ in range(nsub):
                            c_rgb = np.frombuffer(self._read_exact(4), dtype=np.uint8)[:3] if coloured else fg
                            xy, wh = self._read_exact(2)
                            sx, sy = (xy >> 4) & 0x0F, xy & 0x0F
                            sw, sh = ((wh >> 4) & 0x0F) + 1, (wh & 0x0F) + 1
                            with self._fb_lock:
                                if self._fb is not None:
                                    self._fb[ty + sy : ty + min(th, sy + sh), tx + sx : tx + min(tw, sx + sw)] = c_rgb

    def _mark_dirty_and_notify(self, *, force: bool = False) -> None:
        with self._fb_lock:
            self._frame_dirty = True
            cb = self._ui_listener
            if cb is None:
                return
            now = time.monotonic()
            elapsed = now - self._last_emit_ts
            if force or elapsed >= 0.095:
                self._last_emit_ts = now
                if self._pending_timer is not None:
                    self._pending_timer.cancel()
                    self._pending_timer = None
                should_call = True
            else:
                should_call = False
                if self._pending_timer is None:
                    t = threading.Timer(max(0.025, 0.10 - elapsed), self._flush_deferred)
                    t.daemon = True
                    self._pending_timer = t
                    t.start()
        if should_call:
            try:
                cb()
            except Exception:
                pass

    def _flush_deferred(self) -> None:
        with self._fb_lock:
            self._pending_timer = None
            self._last_emit_ts = time.monotonic()
            cb = self._ui_listener
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def get_jpeg_data_uri(self, *, quality: int = 76, max_width: int = 1440) -> str:
        """将当前唯一帧缓冲编码为单张 JPEG Data URI（不留任何中间缓存副本）。"""
        with self._fb_lock:
            if self._fb is None or self.width <= 0 or self.height <= 0:
                return ""
            self._frame_dirty = False
            im = Image.fromarray(self._fb, mode="RGB")

        if im.width > max_width:
            ratio = max_width / float(im.width)
            im = im.resize((max_width, max(1, int(im.height * ratio))), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=False)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        buf.close()
        im.close()
        return f"data:image/jpeg;base64,{b64}"

    def save_png_screenshot(self, output_path: Path) -> Path:
        with self._fb_lock:
            if self._fb is None:
                raise RuntimeError("当前尚无有效远程桌面画面")
            im = Image.fromarray(self._fb, mode="RGB")
        dst = Path(output_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, format="PNG")
        im.close()
        return dst

    # ── 键鼠与剪贴板交互事件发送 ──

    def send_pointer(self, x: int, y: int, button_mask: int = 0) -> bool:
        if not self.is_running or self.width <= 0 or self.height <= 0:
            return False
        cx = max(0, min(self.width - 1, int(x)))
        cy = max(0, min(self.height - 1, int(y)))
        return self._send_bytes(struct.pack("!BBHH", 5, button_mask & 0xFF, cx, cy))

    def click_at(self, x: int, y: int, *, button: int = 1) -> bool:
        """button: 1=左键, 2=中键, 4=右键, 8=滚轮上, 16=滚轮下。"""
        ok1 = self.send_pointer(x, y, button)
        ok2 = self.send_pointer(x, y, 0)
        return ok1 and ok2

    def send_key(self, keysym: int, down: bool) -> bool:
        if not self.is_running:
            return False
        return self._send_bytes(struct.pack("!BB2xI", 4, 1 if down else 0, int(keysym) & 0xFFFFFFFF))

    def tap_key(self, keysym: int) -> bool:
        return self.send_key(keysym, True) and self.send_key(keysym, False)

    def send_combo(self, keysyms: list[int]) -> bool:
        for ks in keysyms:
            self.send_key(ks, True)
        for ks in reversed(keysyms):
            self.send_key(ks, False)
        return True

    def send_text(self, text: str) -> bool:
        if not self.is_running or not text:
            return False
        for ch in text:
            if ch == "\n":
                self.tap_key(X11_KEYSYMS["Return"])
            elif ch == "\t":
                self.tap_key(X11_KEYSYMS["Tab"])
            elif 0x20 <= ord(ch) <= 0x7E:
                self.tap_key(ord(ch))
            else:
                # Unicode X11 keysym 规范: 0x01000000 | codepoint
                self.tap_key(0x01000000 | ord(ch))
        return True

    def send_clipboard(self, text: str) -> bool:
        if not self.is_running:
            return False
        raw = (text or "").encode("latin-1", errors="replace")
        return self._send_bytes(struct.pack("!B3xI", 6, len(raw)) + raw)

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"vnc_rfb:{self.session_id}")
        with self._fb_lock:
            if self._closed:
                return
            self._closed = True
            self._running = False
            self._ui_listener = None
            if self._pending_timer is not None:
                self._pending_timer.cancel()
                self._pending_timer = None
            # 立即释放大块帧缓冲内存
            self._fb = None

        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

        tp = self._tunnel_proc
        self._tunnel_proc = None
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

        t = self._reader_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._reader_thread = None
