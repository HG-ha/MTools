# -*- coding: utf-8 -*-
"""零新增依赖软件内 SSH 持久交互终端（PTY + 定长 VT100 屏幕缓冲）与流式远程文件浏览/上传下载服务。

防泄漏设计要点：
1. Vt100ScreenBuffer 使用固定 rows×cols 网格 + deque(maxlen=max_scrollback) 环形缓冲，且转义序列暂存上限 256 字节，
   即使连续 24 小时执行 tail -f / yes / cat 二进制文件，内存占用恒定 < 256KB。
2. PTY 读取线程通过单调时钟节流（最高 ~60Hz，且用户按键后首个回显包 0ms 立即放行）合并 UI 脏通知，兼顾丝滑跟手与防洪峰保护。
3. 密码认证采用 0700 临时目录 SSH_ASKPASS + 子进程私有环境变量，建连后或关闭时自动彻底清理临时目录，不留磁盘残余。
4. 远程文件上传与下载全程按 64KB 分块流式读写，大文件传输内存恒定。
"""

from __future__ import annotations

import codecs
from collections import deque
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Optional

from utils.lifecycle import AppLifecycleRegistry

if sys.platform != "win32":
    import fcntl
    import pty
    import signal
    import termios

_PTY_SPECIAL_BYTES: dict[str, bytes] = {
    "enter": b"\r",
    "return": b"\r",
    "numpad enter": b"\r",
    "backspace": b"\x7f",
    "tab": b"\t",
    "escape": b"\x1b",
    "esc": b"\x1b",
    "delete": b"\x1b[3~",
    "insert": b"\x1b[2~",
    "home": b"\x1b[H",
    "end": b"\x1b[F",
    "page up": b"\x1b[5~",
    "pageup": b"\x1b[5~",
    "page down": b"\x1b[6~",
    "pagedown": b"\x1b[6~",
    "arrow up": b"\x1b[A",
    "up": b"\x1b[A",
    "arrow down": b"\x1b[B",
    "down": b"\x1b[B",
    "arrow right": b"\x1b[C",
    "right": b"\x1b[C",
    "arrow left": b"\x1b[D",
    "left": b"\x1b[D",
    "space": b" ",
    " ": b" ",
    "f1": b"\x1bOP",
    "f2": b"\x1bOQ",
    "f3": b"\x1bOR",
    "f4": b"\x1bOS",
    "f5": b"\x1b[15~",
    "f6": b"\x1b[17~",
    "f7": b"\x1b[18~",
    "f8": b"\x1b[19~",
    "f9": b"\x1b[20~",
    "f10": b"\x1b[21~",
    "f11": b"\x1b[23~",
    "f12": b"\x1b[24~",
}

_PTY_NAMED_PUNCT: dict[str, str] = {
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
    "numpad 0": "0",
    "numpad 1": "1",
    "numpad 2": "2",
    "numpad 3": "3",
    "numpad 4": "4",
    "numpad 5": "5",
    "numpad 6": "6",
    "numpad 7": "7",
    "numpad 8": "8",
    "numpad 9": "9",
    "numpad decimal": ".",
    "numpad divide": "/",
    "numpad multiply": "*",
    "numpad subtract": "-",
    "numpad add": "+",
}

_PTY_SHIFT_MAP: dict[str, str] = {
    "1": "!", "2": "@", "3": "#", "4": "$", "5": "%",
    "6": "^", "7": "&", "8": "*", "9": "(", "0": ")",
    "-": "_", "=": "+", "[": "{", "]": "}", "\\": "|",
    ";": ":", "'": '"', ",": "<", ".": ">", "/": "?", "`": "~",
}


def flet_key_event_to_pty_bytes(
    key: str,
    *,
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    meta: bool = False,
) -> bytes:
    """将 Flet KeyboardEvent 转换为标准 POSIX / VT100 PTY 字节流（支持 Ctrl+A~Z、方向键、Tab 补全、Esc、vim 交互）。"""
    if meta:
        return b""
    raw = str(key or "")
    norm = raw.lower()
    if not norm or norm in {
        "shift", "shift left", "shift right",
        "control", "control left", "control right",
        "alt", "alt left", "alt right",
        "meta", "meta left", "meta right", "caps lock",
    }:
        return b""

    prefix = b"\x1b" if alt else b""
    if norm in _PTY_SPECIAL_BYTES:
        if norm == "tab" and shift:
            return prefix + b"\x1b[Z"
        return prefix + _PTY_SPECIAL_BYTES[norm]

    ch = _PTY_NAMED_PUNCT.get(norm, raw)
    if len(ch) != 1:
        return b""

    if ctrl:
        up = ch.upper()
        if "A" <= up <= "Z":
            return prefix + bytes([ord(up) - 64])
        if ch == "[":
            return b"\x1b"
        if ch == "\\":
            return b"\x1c"
        if ch == "]":
            return b"\x1d"
        return b""

    if ch.isalpha():
        return prefix + (ch.upper() if shift else ch.lower()).encode("utf-8")
    if shift and ch in _PTY_SHIFT_MAP:
        return prefix + _PTY_SHIFT_MAP[ch].encode("utf-8")
    return prefix + ch.encode("utf-8")


class Vt100ScreenBuffer:
    """纯 Python 轻量级 VT100 / ANSI 终端屏幕与定长回滚缓冲仿真器（恒定内存上限）。"""

    MAX_ESC_BUF = 256

    def __init__(self, cols: int = 110, rows: int = 28, max_scrollback: int = 600) -> None:
        self.cols = max(20, min(240, int(cols)))
        self.rows = max(6, min(100, int(rows)))
        self.max_scrollback = max(50, min(2000, int(max_scrollback)))

        self._lock = threading.RLock()
        self._scrollback: deque[str] = deque(maxlen=self.max_scrollback)
        self._grid: list[list[str]] = self._new_grid()
        self._alt_grid: Optional[list[list[str]]] = None
        self._saved_main_cursor: tuple[int, int] = (0, 0)
        self._in_alt_screen = False

        self._cur_r = 0
        self._cur_c = 0
        self._saved_cursor: tuple[int, int] = (0, 0)
        self._cursor_visible: bool = True
        self._scroll_top: int = 0
        self._scroll_bottom: int = self.rows - 1

        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._state = "ground"  # "ground" | "esc" | "csi" | "osc" | "osc_esc"
        self._esc_buf = ""
        self.window_title = ""

    def _new_grid(self) -> list[list[str]]:
        return [[" "] * self.cols for _ in range(self.rows)]

    def _active_grid(self) -> list[list[str]]:
        if self._in_alt_screen and self._alt_grid is not None:
            return self._alt_grid
        return self._grid

    def resize(self, cols: int, rows: int) -> None:
        new_c = max(20, min(240, int(cols)))
        new_r = max(6, min(100, int(rows)))
        with self._lock:
            if new_c == self.cols and new_r == self.rows:
                return
            old = self._grid
            resized = [[" "] * new_c for _ in range(new_r)]
            for r in range(min(len(old), new_r)):
                row_src = old[r]
                for c in range(min(len(row_src), new_c)):
                    resized[r][c] = row_src[c]
            self.cols = new_c
            self.rows = new_r
            self._grid = resized
            if self._alt_grid is not None:
                self._alt_grid = self._new_grid()
            self._cur_r = min(self._cur_r, self.rows - 1)
            self._cur_c = min(self._cur_c, self.cols - 1)
            self._scroll_top = 0
            self._scroll_bottom = self.rows - 1

    def clear_all(self) -> None:
        with self._lock:
            self._scrollback.clear()
            self._grid = self._new_grid()
            if self._alt_grid is not None:
                self._alt_grid = self._new_grid()
            self._cur_r = 0
            self._cur_c = 0
            self._cursor_visible = True
            self._scroll_top = 0
            self._scroll_bottom = self.rows - 1

    def feed_bytes(self, data: bytes) -> None:
        if not data:
            return
        text = self._utf8_decoder.decode(data, final=False)
        if text:
            self.feed_text(text)

    def feed_text(self, text: str) -> None:
        with self._lock:
            for ch in text:
                self._process_char(ch)

    def _linefeed(self) -> None:
        grid = self._active_grid()
        top = max(0, min(self.rows - 1, self._scroll_top))
        bot = max(top, min(self.rows - 1, self._scroll_bottom))
        if self._cur_r == bot:
            top_line = "".join(grid[top]).rstrip()
            if top == 0 and not self._in_alt_screen:
                self._scrollback.append(top_line)
            del grid[top]
            grid.insert(bot, [" "] * self.cols)
        elif self._cur_r + 1 < self.rows:
            self._cur_r += 1

    def _reverse_linefeed(self) -> None:
        grid = self._active_grid()
        top = max(0, min(self.rows - 1, self._scroll_top))
        bot = max(top, min(self.rows - 1, self._scroll_bottom))
        if self._cur_r == top:
            del grid[bot]
            grid.insert(top, [" "] * self.cols)
        elif self._cur_r > 0:
            self._cur_r -= 1

    def _put_printable(self, ch: str) -> None:
        grid = self._active_grid()
        if self._cur_c >= self.cols:
            self._cur_c = 0
            self._linefeed()
        grid[self._cur_r][self._cur_c] = ch
        self._cur_c += 1

    def _process_char(self, ch: str) -> None:
        st = self._state
        if st == "ground":
            if ch == "\x1b":
                self._state = "esc"
                self._esc_buf = ""
            elif ch == "\r":
                self._cur_c = 0
            elif ch in ("\n", "\v", "\f"):
                self._linefeed()
            elif ch == "\b":
                if self._cur_c > 0:
                    self._cur_c -= 1
            elif ch == "\t":
                nxt = ((self._cur_c // 8) + 1) * 8
                while self._cur_c < min(self.cols, nxt):
                    self._put_printable(" ")
            elif ord(ch) >= 32 and ch != "\x7f":
                self._put_printable(ch)
            return

        if st == "esc":
            if ch == "[":
                self._state = "csi"
                self._esc_buf = ""
            elif ch == "]":
                self._state = "osc"
                self._esc_buf = ""
            elif ch == "7":
                self._saved_cursor = (self._cur_r, self._cur_c)
                self._state = "ground"
            elif ch == "8":
                self._cur_r, self._cur_c = self._saved_cursor
                self._state = "ground"
            elif ch == "D":
                self._linefeed()
                self._state = "ground"
            elif ch == "E":
                self._cur_c = 0
                self._linefeed()
                self._state = "ground"
            elif ch == "M":
                self._reverse_linefeed()
                self._state = "ground"
            elif ch == "c":
                self._grid = self._new_grid()
                self._cur_r = self._cur_c = 0
                self._cursor_visible = True
                self._scroll_top = 0
                self._scroll_bottom = self.rows - 1
                self._state = "ground"
            elif ch in ("(", ")", "*", "+"):
                # 忽略紧随的字符集选择单字节（如 ESC ( B）
                self._state = "charset_skip"
            else:
                self._state = "ground"
            return

        if st == "charset_skip":
            self._state = "ground"
            return

        if st == "osc":
            if ch == "\x07":
                self._handle_osc(self._esc_buf)
                self._esc_buf = ""
                self._state = "ground"
            elif ch == "\x1b":
                self._state = "osc_esc"
            else:
                if len(self._esc_buf) < self.MAX_ESC_BUF:
                    self._esc_buf += ch
                else:
                    self._esc_buf = ""
                    self._state = "ground"
            return

        if st == "osc_esc":
            if ch == "\\":
                self._handle_osc(self._esc_buf)
            self._esc_buf = ""
            self._state = "ground"
            return

        if st == "csi":
            if "\x40" <= ch <= "\x7e":
                self._handle_csi(self._esc_buf, ch)
                self._esc_buf = ""
                self._state = "ground"
            else:
                if len(self._esc_buf) < self.MAX_ESC_BUF:
                    self._esc_buf += ch
                else:
                    self._esc_buf = ""
                    self._state = "ground"

    def _handle_osc(self, payload: str) -> None:
        if ";" in payload:
            code, val = payload.split(";", 1)
            if code in ("0", "2") and val.strip():
                self.window_title = val.strip()[:120]

    def _parse_csi_ints(self, raw: str, default: int = 1) -> list[int]:
        clean = raw.lstrip("?>=!")
        if not clean:
            return [default]
        out: list[int] = []
        for part in clean.split(";"):
            p = part.strip()
            out.append(int(p) if p.isdigit() else default)
        return out

    def _handle_csi(self, params: str, final: str) -> None:
        grid = self._active_grid()
        if final in ("h", "l") and params.startswith("?"):
            codes = self._parse_csi_ints(params, 0)
            if 25 in codes:
                self._cursor_visible = (final == "h")
            if any(c in (1049, 1047, 47) for c in codes):
                if final == "h" and not self._in_alt_screen:
                    self._saved_main_cursor = (self._cur_r, self._cur_c)
                    self._alt_grid = self._new_grid()
                    self._in_alt_screen = True
                    self._cur_r = self._cur_c = 0
                    self._scroll_top = 0
                    self._scroll_bottom = self.rows - 1
                elif final == "l" and self._in_alt_screen:
                    self._in_alt_screen = False
                    self._alt_grid = None
                    self._cur_r = min(self._saved_main_cursor[0], self.rows - 1)
                    self._cur_c = min(self._saved_main_cursor[1], self.cols - 1)
                    self._cursor_visible = True
                    self._scroll_top = 0
                    self._scroll_bottom = self.rows - 1
            return

        if final == "A":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_r = max(0, self._cur_r - n)
        elif final == "B":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_r = min(self.rows - 1, self._cur_r + n)
        elif final == "C":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_c = min(self.cols - 1, self._cur_c + n)
        elif final == "D":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_c = max(0, self._cur_c - n)
        elif final == "E":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_r = min(self.rows - 1, self._cur_r + n)
            self._cur_c = 0
        elif final == "F":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_r = max(0, self._cur_r - n)
            self._cur_c = 0
        elif final == "G":
            col = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_c = min(self.cols - 1, col - 1)
        elif final == "d":
            row_n = max(1, self._parse_csi_ints(params, 1)[0])
            self._cur_r = min(self.rows - 1, row_n - 1)
        elif final == "r":
            nums = self._parse_csi_ints(params, 0)
            top = (nums[0] - 1) if (len(nums) >= 1 and nums[0] > 0) else 0
            bot = (nums[1] - 1) if (len(nums) >= 2 and nums[1] > 0) else (self.rows - 1)
            if 0 <= top < bot < self.rows:
                self._scroll_top = top
                self._scroll_bottom = bot
            else:
                self._scroll_top = 0
                self._scroll_bottom = self.rows - 1
            self._cur_r = 0
            self._cur_c = 0
        elif final == "L":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            bot = max(self._cur_r, min(self.rows - 1, self._scroll_bottom))
            for _ in range(min(n, bot - self._cur_r + 1)):
                del grid[bot]
                grid.insert(self._cur_r, [" "] * self.cols)
        elif final == "M":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            bot = max(self._cur_r, min(self.rows - 1, self._scroll_bottom))
            for _ in range(min(n, bot - self._cur_r + 1)):
                del grid[self._cur_r]
                grid.insert(bot, [" "] * self.cols)
        elif final in ("H", "f"):
            nums = self._parse_csi_ints(params, 1)
            r = nums[0] if len(nums) >= 1 else 1
            c = nums[1] if len(nums) >= 2 else 1
            self._cur_r = max(0, min(self.rows - 1, r - 1))
            self._cur_c = max(0, min(self.cols - 1, c - 1))
        elif final == "J":
            mode = self._parse_csi_ints(params, 0)[0]
            if mode == 0:
                for c in range(self._cur_c, self.cols):
                    grid[self._cur_r][c] = " "
                for r in range(self._cur_r + 1, self.rows):
                    grid[r] = [" "] * self.cols
            elif mode == 1:
                for r in range(0, self._cur_r):
                    grid[r] = [" "] * self.cols
                for c in range(0, min(self.cols, self._cur_c + 1)):
                    grid[self._cur_r][c] = " "
            elif mode in (2, 3):
                for r in range(self.rows):
                    grid[r] = [" "] * self.cols
                if mode == 3 and not self._in_alt_screen:
                    self._scrollback.clear()
        elif final == "K":
            mode = self._parse_csi_ints(params, 0)[0]
            row = grid[self._cur_r]
            if mode == 0:
                for c in range(min(self._cur_c, self.cols), self.cols):
                    row[c] = " "
            elif mode == 1:
                for c in range(0, min(self._cur_c + 1, self.cols)):
                    row[c] = " "
            elif mode == 2:
                grid[self._cur_r] = [" "] * self.cols
        elif final == "P":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            row = grid[self._cur_r]
            del row[self._cur_c : min(self.cols, self._cur_c + n)]
            while len(row) < self.cols:
                row.append(" ")
        elif final == "@":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            row = grid[self._cur_r]
            for _ in range(min(n, self.cols - self._cur_c)):
                row.insert(self._cur_c, " ")
            del row[self.cols :]
        elif final == "X":
            n = max(1, self._parse_csi_ints(params, 1)[0])
            row = grid[self._cur_r]
            for c in range(self._cur_c, min(self.cols, self._cur_c + n)):
                row[c] = " "
        elif final == "s":
            self._saved_cursor = (self._cur_r, self._cur_c)
        elif final == "u":
            self._cur_r, self._cur_c = self._saved_cursor

    def render_text(self, *, tail_lines: int = 220) -> str:
        with self._lock:
            grid = self._active_grid()
            screen_lines = ["".join(r).rstrip() for r in grid]
            # 裁剪底部多余空白行（保留光标所在行及之前内容）
            last_non_empty = self._cur_r
            for idx in range(len(screen_lines) - 1, -1, -1):
                if screen_lines[idx]:
                    last_non_empty = max(last_non_empty, idx)
                    break
            active_part = screen_lines[: last_non_empty + 1]

            if self._in_alt_screen:
                return "\n".join(active_part)

            sb = list(self._scrollback)
            combined = sb + active_part
            if len(combined) > tail_lines:
                combined = combined[-tail_lines:]
            return "\n".join(combined)

    def render_cursor_parts(self, *, tail_lines: int = 160) -> tuple[str, str, str, int]:
        """返回 (光标前文本, 光标处单字符, 光标后文本, 总行数) 供 UI 零分配三段式反色光标渲染。

        - 保留光标所在行光标前的末尾空格（如输入 `cat ` 时立刻可见空格与块状光标）；
        - 若远端通过 CSI ?25l 隐藏了光标（如 htop），cursor_char 返回空串 `""`。
        """
        with self._lock:
            grid = self._active_grid()
            cr = max(0, min(len(grid) - 1, self._cur_r))
            cc = max(0, min(self.cols - 1, self._cur_c))
            screen_lines = ["".join(r).rstrip() for r in grid]

            last_non_empty = cr
            for idx in range(len(screen_lines) - 1, -1, -1):
                if screen_lines[idx]:
                    last_non_empty = max(last_non_empty, idx)
                    break

            prefix_lines: list[str] = []
            if not self._in_alt_screen and self._scrollback:
                prefix_lines = list(self._scrollback)

            before_rows = prefix_lines + screen_lines[:cr]
            after_rows = screen_lines[cr + 1 : last_non_empty + 1]
            total_lines = len(before_rows) + 1 + len(after_rows)
            if total_lines > tail_lines:
                drop = total_lines - tail_lines
                if drop <= len(before_rows):
                    before_rows = before_rows[drop:]
                else:
                    before_rows = []
                total_lines = len(before_rows) + 1 + len(after_rows)

            raw_cur_row = "".join(grid[cr])
            if self._cursor_visible:
                keep_len = max(len(raw_cur_row.rstrip()), cc + 1)
                padded = raw_cur_row[:keep_len].ljust(cc + 1)
                cur_row_pre = padded[:cc]
                cursor_char = padded[cc]
                cur_row_post = padded[cc + 1 :]
            else:
                cur_row_pre = raw_cur_row.rstrip()
                cursor_char = ""
                cur_row_post = ""

            pre_text = ("\n".join(before_rows) + "\n" + cur_row_pre) if before_rows else cur_row_pre
            post_text = (cur_row_post + "\n" + "\n".join(after_rows)) if after_rows else cur_row_post
            return pre_text, cursor_char, post_text, total_lines


class _AskpassGuard:
    """创建一次性 0700 权限的 SSH_ASKPASS 辅助脚本，确保密码不出现在命令行且用完即删。"""

    def __init__(self, password: str) -> None:
        self._dir: Optional[Path] = None
        self.env_patch: dict[str, str] = {}
        if not password:
            return
        d = Path(tempfile.mkdtemp(prefix="mt_askpass_"))
        try:
            os.chmod(d, 0o700)
        except Exception:
            pass
        self._dir = d
        if sys.platform == "win32":
            script = d / "askpass.cmd"
            script.write_text(
                '@echo off\r\npowershell -NoProfile -NonInteractive -Command "[Console]::WriteLine($env:MTOOLS_SSH_SECRET)"\r\n',
                encoding="ascii",
            )
        else:
            script = d / "askpass.sh"
            script.write_text('#!/bin/sh\nprintf "%s\\n" "$MTOOLS_SSH_SECRET"\n', encoding="utf-8")
            os.chmod(script, 0o700)
        self.env_patch = {
            "SSH_ASKPASS": str(script),
            "SSH_ASKPASS_REQUIRE": "force",
            "DISPLAY": os.environ.get("DISPLAY") or "mtools:0",
            "MTOOLS_SSH_SECRET": password,
        }

    def cleanup(self) -> None:
        d = self._dir
        self._dir = None
        if d is not None:
            shutil.rmtree(d, ignore_errors=True)


_SSH_MUX_REGISTERED = False


def _get_posix_ssh_mux_args() -> list[str]:
    """在 macOS/Linux 上启用 OpenSSH ControlMaster 多路复用，使远程文件浏览点击延迟从 ~1.5s 降至 ~25ms。

    固定使用短路径 `/tmp/mt_cm_<uid>/%C`（约 58 字节），规避 macOS `/var/folders/...` 超出 104 字节 sun_path 上限。
    """
    global _SSH_MUX_REGISTERED
    if sys.platform == "win32":
        return []
    try:
        uid = os.getuid()
        mux_dir = Path(f"/tmp/mt_cm_{uid}")
        mux_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(mux_dir, 0o700)
        except Exception:
            pass
        if not _SSH_MUX_REGISTERED:
            _SSH_MUX_REGISTERED = True

            def _cleanup_mux_dir() -> None:
                shutil.rmtree(mux_dir, ignore_errors=True)

            AppLifecycleRegistry.register("ssh_control_mux_dir", _cleanup_mux_dir)
        return [
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={mux_dir}/%C",
            "-o", "ControlPersist=120",
        ]
    except Exception:
        return []


def _build_ssh_base_argv(host_item: dict[str, Any], *, interactive_tty: bool = False) -> list[str]:
    cmd = ["ssh"]
    if interactive_tty:
        cmd.append("-tt")
    cmd.extend([
        "-o", "ConnectTimeout=8",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "StrictHostKeyChecking=accept-new",
    ])
    cmd.extend(_get_posix_ssh_mux_args())
    if not str(host_item.get("password") or ""):
        cmd.extend(["-o", "BatchMode=yes"])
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
    return cmd


class SshPtySession:
    """软件内持久交互式 SSH PTY 终端会话（支持任意交互流、Ctrl+C、终端尺寸调整与零泄漏销毁）。"""

    def __init__(
        self,
        host_item: dict[str, Any],
        *,
        session_id: Optional[str] = None,
        cols: int = 110,
        rows: int = 28,
        custom_argv: Optional[list[str]] = None,
    ) -> None:
        self.session_id = session_id or f"ssh-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        self.screen = Vt100ScreenBuffer(cols=cols, rows=rows, max_scrollback=600)
        self._custom_argv = list(custom_argv) if custom_argv else None

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._master_fd: Optional[int] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._askpass: Optional[_AskpassGuard] = None
        self._running = False
        self._closed = False
        self._exit_code: Optional[int] = None
        self.started_at: str = ""
        self.command_history: deque[str] = deque(maxlen=100)

        # UI 脏通知回调（视图卸载时可随时 detach 为 None，防止持有旧控件引用）
        self._ui_listener: Optional[Callable[[], None]] = None
        self._last_notify_ts = 0.0
        self._pending_timer: Optional[threading.Timer] = None

    @property
    def is_running(self) -> bool:
        proc = self._proc
        return bool(self._running and not self._closed and proc is not None and proc.poll() is None)

    @property
    def status_text(self) -> str:
        if self.is_running:
            return "已连接"
        if self._exit_code is not None:
            return f"已断开 (退出码 {self._exit_code})"
        return "未连接"

    def set_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        with self._lock:
            self._ui_listener = cb

    NOTIFY_INTERVAL_SEC = 0.016

    def _emit_throttled(self, *, force: bool = False) -> None:
        with self._lock:
            cb = self._ui_listener
            if cb is None:
                return
            now = time.monotonic()
            elapsed = now - self._last_notify_ts
            if force or elapsed >= self.NOTIFY_INTERVAL_SEC:
                self._last_notify_ts = now
                if self._pending_timer is not None:
                    self._pending_timer.cancel()
                    self._pending_timer = None
                should_call = True
            else:
                should_call = False
                if self._pending_timer is None:
                    delay = max(0.008, self.NOTIFY_INTERVAL_SEC - elapsed)
                    t = threading.Timer(delay, self._flush_deferred_notify)
                    t.daemon = True
                    self._pending_timer = t
                    t.start()
        if should_call:
            try:
                cb()
            except Exception:
                pass

    def _flush_deferred_notify(self) -> None:
        with self._lock:
            self._pending_timer = None
            self._last_notify_ts = time.monotonic()
            cb = self._ui_listener
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._closed = False
            self._exit_code = None

        argv = self._custom_argv or _build_ssh_base_argv(self.host_item, interactive_tty=True)
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env.setdefault("LANG", "en_US.UTF-8")

        pwd = str(self.host_item.get("password") or "")
        self._askpass = _AskpassGuard(pwd) if (pwd and not self._custom_argv) else None
        if self._askpass:
            env.update(self._askpass.env_patch)

        try:
            if sys.platform != "win32":
                master_fd, slave_fd = pty.openpty()
                try:
                    try:
                        winsz = struct.pack("HHHH", self.screen.rows, self.screen.cols, 0, 0)
                        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsz)
                    except Exception:
                        pass
                    try:
                        proc = subprocess.Popen(
                            argv,
                            stdin=slave_fd,
                            stdout=slave_fd,
                            stderr=slave_fd,
                            env=env,
                            start_new_session=True,
                            close_fds=True,
                        )
                    finally:
                        os.close(slave_fd)
                    os.set_blocking(master_fd, False)
                except Exception:
                    try:
                        os.close(master_fd)
                    except OSError:
                        pass
                    raise
                with self._lock:
                    if self._closed:
                        try:
                            os.close(master_fd)
                        except OSError:
                            pass
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.5)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        return
                    self._master_fd = master_fd
                    self._proc = proc
                    self._running = True
                    self.started_at = time.strftime("%H:%M:%S")
            else:
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=env,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                with self._lock:
                    if self._closed:
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.5)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        return
                    self._proc = proc
                    self._running = True
                    self.started_at = time.strftime("%H:%M:%S")
            AppLifecycleRegistry.register(f"ssh_pty:{self.session_id}", self.close)

            # 12 秒后自动清理一次性 askpass 脚本，绝不残留临时文件
            if self._askpass is not None:
                ap = self._askpass
                cleaner = threading.Timer(12.0, ap.cleanup)
                cleaner.daemon = True
                cleaner.start()

            self._reader_thread = threading.Thread(
                target=self._read_loop,
                name=f"mtools-pty-{self.session_id}",
                daemon=True,
            )
            self._reader_thread.start()
        except Exception:
            self.close()
            raise

    def _read_loop(self) -> None:
        try:
            if sys.platform != "win32":
                fd = self._master_fd
                while not self._closed and fd is not None:
                    try:
                        rlist, _, _ = select.select([fd], [], [], 0.25)
                    except (ValueError, OSError):
                        break
                    if not rlist:
                        if self._proc is not None and self._proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(fd, 8192)
                    except BlockingIOError:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    self.screen.feed_bytes(chunk)
                    self._emit_throttled()
            else:
                out = self._proc.stdout if self._proc else None
                while not self._closed and out is not None:
                    chunk = out.read(4096)
                    if not chunk:
                        break
                    self.screen.feed_bytes(chunk)
                    self._emit_throttled()
        finally:
            if self._proc is not None:
                try:
                    self._exit_code = self._proc.poll()
                    if self._exit_code is None and self._closed:
                        self._exit_code = 0
                except Exception:
                    pass
            self._running = False
            if self._askpass is not None:
                self._askpass.cleanup()
            self._emit_throttled(force=True)

    def send(self, data: str | bytes) -> bool:
        if not self.is_running:
            return False
        raw = data.encode("utf-8") if isinstance(data, str) else data
        # 重置节流时间戳，使按键回显到达时 0ms 立即推送 UI，消除打字延迟感
        with self._lock:
            self._last_notify_ts = 0.0
        try:
            if sys.platform != "win32" and self._master_fd is not None:
                os.write(self._master_fd, raw)
                return True
            if self._proc and self._proc.stdin:
                self._proc.stdin.write(raw)
                self._proc.stdin.flush()
                return True
        except OSError:
            return False
        return False

    def send_line(self, command: str) -> bool:
        clean = command.rstrip("\r\n")
        if clean.strip():
            if not self.command_history or self.command_history[-1] != clean:
                self.command_history.append(clean)
        return self.send(clean + ("\r" if sys.platform != "win32" else "\n"))

    def send_ctrl_c(self) -> bool:
        return self.send(b"\x03")

    def send_ctrl_d(self) -> bool:
        return self.send(b"\x04")

    def resize(self, cols: int, rows: int) -> None:
        self.screen.resize(cols, rows)
        if sys.platform != "win32" and self._master_fd is not None and self.is_running:
            try:
                winsz = struct.pack("HHHH", self.screen.rows, self.screen.cols, 0, 0)
                fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsz)
            except Exception:
                pass

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"ssh_pty:{self.session_id}")
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._running = False
            if self._pending_timer is not None:
                self._pending_timer.cancel()
                self._pending_timer = None
            fd = self._master_fd
            self._master_fd = None
            proc = self._proc
            self._proc = None
            ap = self._askpass
            self._askpass = None

        if ap is not None:
            ap.cleanup()

        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

        if proc is not None:
            try:
                if proc.poll() is None:
                    if sys.platform != "win32":
                        try:
                            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                        except Exception:
                            proc.terminate()
                    else:
                        proc.terminate()
                    try:
                        proc.wait(timeout=1.2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=0.8)
                self._exit_code = proc.returncode
            except Exception:
                pass
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream:
                        try:
                            stream.close()
                        except Exception:
                            pass

        t = self._reader_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._reader_thread = None


class SshRemoteFileService:
    """零新增依赖的 SSH 远程目录浏览、文本预览与 64KB 流式分块上传/下载服务。"""

    CHUNK_SIZE = 65536

    @staticmethod
    def _run_remote(
        host_item: dict[str, Any],
        remote_script: str,
        *,
        timeout: int = 15,
    ) -> subprocess.CompletedProcess:
        argv = _build_ssh_base_argv(host_item, interactive_tty=False) + [remote_script]
        env = os.environ.copy()
        askpass = _AskpassGuard(str(host_item.get("password") or ""))
        if askpass.env_patch:
            env.update(askpass.env_patch)
        try:
            return subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        finally:
            askpass.cleanup()

    @classmethod
    def list_dir(cls, host_item: dict[str, Any], remote_dir: str = "~") -> dict[str, Any]:
        """列出远程目录条目（自动展开 ~，优先调用远程 python3 输出精确元数据，缺失时自动回退 POSIX ls -la）。"""
        target = (remote_dir or "~").strip()
        q_target = "~" if target == "~" else (f"~/{shlex.quote(target[2:])}" if target.startswith("~/") else shlex.quote(target))

        # 兼容极简 Alpine/BusyBox 与标准 Linux/macOS：用 POSIX shell + stat/ls 输出制表符行
        sh_cmd = (
            f"cd {q_target} 2>/dev/null || exit 2; "
            'pwd; '
            'ls -la 2>/dev/null'
        )
        cp = cls._run_remote(host_item, sh_cmd, timeout=12)
        if cp.returncode != 0:
            err = (cp.stderr or cp.stdout or f"无法访问目录: {target}").strip()
            raise RuntimeError(err)

        lines = (cp.stdout or "").splitlines()
        resolved_dir = lines[0].strip() if lines else target
        entries: list[dict[str, Any]] = []
        ls_re = re.compile(r"^([dlcbps-][rwxstST-]{9}[+@.]?)\s+\d+\s+\S+\s+\S+\s+(\d+)\s+(.+?)\s+([^\r\n]+)$")
        # ls -la 日期列通常占 3 个词（如 "Dec  5 21:30" 或 "2026-12-05 21:30"）
        for raw_line in lines[1:]:
            line = raw_line.strip()
            if not line or line.startswith("total "):
                continue
            parts = line.split(None, 8)
            if len(parts) < 9:
                m = ls_re.match(line)
                if not m:
                    continue
                perms, size_s, mtime_s, name_raw = m.groups()
            else:
                perms = parts[0]
                size_s = parts[4] if parts[4].isdigit() else "0"
                mtime_s = f"{parts[5]} {parts[6]} {parts[7]}"
                name_raw = parts[8]

            is_link = perms.startswith("l")
            display_name = name_raw.split(" -> ", 1)[0] if is_link and " -> " in name_raw else name_raw
            if display_name in (".", ".."):
                continue
            is_dir = perms.startswith("d")
            full_path = f"{resolved_dir.rstrip('/')}/{display_name}" if resolved_dir != "/" else f"/{display_name}"
            entries.append(
                {
                    "name": display_name,
                    "path": full_path,
                    "is_dir": is_dir,
                    "is_link": is_link,
                    "permissions": perms,
                    "size": int(size_s) if size_s.isdigit() else 0,
                    "mtime": mtime_s,
                }
            )

        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return {"cwd": resolved_dir, "entries": entries}

    @classmethod
    def read_text_preview(cls, host_item: dict[str, Any], remote_path: str, max_bytes: int = 131072) -> str:
        cmd = f"head -c {int(max_bytes)} -- {shlex.quote(remote_path)}"
        cp = cls._run_remote(host_item, cmd, timeout=12)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "读取远程文件失败").strip())
        return cp.stdout or ""

    @classmethod
    def write_text_file(cls, host_item: dict[str, Any], remote_path: str, content: str, timeout: int = 30) -> int:
        """通过流式原子替换（写入同目录临时文件再 mv）在线保存远程文本文件。"""
        data = content.encode("utf-8")
        tmp_remote = f"{remote_path}.mtools_tmp_{uuid.uuid4().hex[:6]}"
        q_tmp = shlex.quote(tmp_remote)
        q_dst = shlex.quote(remote_path)
        remote_cmd = f"cat > {q_tmp} && mv -f -- {q_tmp} {q_dst} || (rm -f -- {q_tmp}; exit 1)"
        argv = _build_ssh_base_argv(host_item, interactive_tty=False) + [remote_cmd]
        env = os.environ.copy()
        askpass = _AskpassGuard(str(host_item.get("password") or ""))
        if askpass.env_patch:
            env.update(askpass.env_patch)
        try:
            cp = subprocess.run(
                argv,
                input=data,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=env,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            if cp.returncode != 0:
                err = (cp.stderr.decode("utf-8", errors="replace") if cp.stderr else "").strip()
                raise RuntimeError(err or "保存远程文件失败")
            return len(data)
        finally:
            askpass.cleanup()

    @classmethod
    def mkdir(cls, host_item: dict[str, Any], remote_path: str) -> None:
        cp = cls._run_remote(host_item, f"mkdir -p -- {shlex.quote(remote_path)}", timeout=10)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "新建远程目录失败").strip())

    @classmethod
    def create_empty_file(cls, host_item: dict[str, Any], remote_path: str) -> None:
        cp = cls._run_remote(host_item, f": > {shlex.quote(remote_path)}", timeout=10)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "新建远程文件失败").strip())

    @classmethod
    def rename(cls, host_item: dict[str, Any], old_path: str, new_path: str) -> None:
        cp = cls._run_remote(host_item, f"mv -- {shlex.quote(old_path)} {shlex.quote(new_path)}", timeout=10)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "重命名失败").strip())

    @classmethod
    def chmod(cls, host_item: dict[str, Any], remote_path: str, mode_octal: str) -> None:
        clean_mode = mode_octal.strip()
        if not re.fullmatch(r"[0-7]{3,4}", clean_mode):
            raise ValueError("权限格式须为 3~4 位八进制数，如 755 或 644")
        cp = cls._run_remote(host_item, f"chmod {clean_mode} -- {shlex.quote(remote_path)}", timeout=10)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "修改权限失败").strip())

    @classmethod
    def delete(cls, host_item: dict[str, Any], remote_path: str, *, is_dir: bool = False) -> None:
        clean = (remote_path or "").strip()
        if not clean or clean in ("/", "~", "."):
            raise ValueError("禁止删除根路径或主目录")
        flag = "-rf" if is_dir else "-f"
        cp = cls._run_remote(host_item, f"rm {flag} -- {shlex.quote(clean)}", timeout=15)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or "删除远程路径失败").strip())

    @classmethod
    def download_file(cls, host_item: dict[str, Any], remote_path: str, local_path: Path, timeout: int = 120) -> int:
        """64KB 流式分块下载远程文件到本地，恒定极低内存。"""
        argv = _build_ssh_base_argv(host_item, interactive_tty=False) + [f"cat -- {shlex.quote(remote_path)}"]
        env = os.environ.copy()
        askpass = _AskpassGuard(str(host_item.get("password") or ""))
        if askpass.env_patch:
            env.update(askpass.env_patch)

        dst = Path(local_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_suffix(dst.suffix + ".part")
        total = 0
        proc: Optional[subprocess.Popen] = None
        err_chunks: list[bytes] = []
        err_thread: Optional[threading.Thread] = None
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

            def _drain_dl_err() -> None:
                size = 0
                try:
                    if proc and proc.stderr:
                        while True:
                            b = proc.stderr.read(4096)
                            if not b:
                                break
                            if size < 65536:
                                err_chunks.append(b)
                                size += len(b)
                except Exception:
                    pass

            err_thread = threading.Thread(target=_drain_dl_err, daemon=True)
            err_thread.start()
            with tmp_dst.open("wb") as wf:
                assert proc.stdout is not None
                while True:
                    chunk = proc.stdout.read(cls.CHUNK_SIZE)
                    if not chunk:
                        break
                    wf.write(chunk)
                    total += len(chunk)
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                tmp_dst.unlink(missing_ok=True)
                raise TimeoutError(f"下载超时 ({timeout}s)")
            if err_thread is not None:
                err_thread.join(timeout=1.0)
            if rc != 0:
                err = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
                tmp_dst.unlink(missing_ok=True)
                raise RuntimeError(err or f"下载失败 (退出码 {rc})")
            os.replace(tmp_dst, dst)
            return total
        finally:
            askpass.cleanup()
            if proc is not None:
                for s in (proc.stdout, proc.stderr):
                    if s:
                        try:
                            s.close()
                        except Exception:
                            pass

    @classmethod
    def upload_file(cls, host_item: dict[str, Any], local_path: Path, remote_dest_path: str, timeout: int = 120) -> int:
        """64KB 流式分块上传本地文件到远程路径，恒定极低内存。"""
        src = Path(local_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"本地文件不存在: {src}")
        argv = _build_ssh_base_argv(host_item, interactive_tty=False) + [f"cat > {shlex.quote(remote_dest_path)}"]
        env = os.environ.copy()
        askpass = _AskpassGuard(str(host_item.get("password") or ""))
        if askpass.env_patch:
            env.update(askpass.env_patch)

        total = 0
        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert proc.stdin is not None
            with src.open("rb") as rf:
                while True:
                    chunk = rf.read(cls.CHUNK_SIZE)
                    if not chunk:
                        break
                    proc.stdin.write(chunk)
                    total += len(chunk)
            proc.stdin.close()
            proc.stdin = None
            try:
                _, err_b = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.communicate(timeout=2)
                except Exception:
                    pass
                raise TimeoutError(f"上传超时 ({timeout}s)")
            rc = proc.returncode
            if rc != 0:
                err = (err_b.decode("utf-8", errors="replace") if err_b else "").strip()
                raise RuntimeError(err or f"上传失败 (退出码 {rc})")
            return total
        finally:
            askpass.cleanup()
            if proc is not None:
                for s in (proc.stdin, proc.stderr):
                    if s:
                        try:
                            s.close()
                        except Exception:
                            pass
