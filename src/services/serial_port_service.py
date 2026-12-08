# -*- coding: utf-8 -*-
"""零新增依赖跨平台串口通信引擎（macOS / Linux termios + Windows Win32 Comm API，可选复用 pyserial）。

设计要点：
1. 跨平台自动枚举可用串口：
   - macOS：扫描 /dev/cu.*（优先 USB 串口：usbserial / usbmodem / SLAB / wchusbserial / FTDI / J-Link），
     并自动解析 ioreg USB 产品名称作为友好说明。
   - Linux：扫描 /dev/ttyUSB* / /dev/ttyACM* / /dev/ttyAMA* / /dev/ttyS* 及 /dev/serial/by-id 描述。
   - Windows：通过标准库 winreg 读取 HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM 列出所有 COM 口。
   - 若用户环境已安装 pyserial，优先通过 serial.tools.list_ports 获取完整 VID/PID 与芯片描述。
2. 零外部依赖原生驱动：
   - POSIX (macOS / Linux)：原生 os.open(O_RDWR|O_NOCTTY|O_NONBLOCK) + termios（支持 5/6/7/8 位数据位、
     N/E/O 校验、1/2 停止位、None/XON-XOFF/RTS-CTS 流控、DTR/RTS 控制与 tcsendbreak，并在 macOS 上支持
     IOSSIOSPEED ioctl 适配 460800 / 921600 / 1500000 等高波特率）。
   - Windows：纯标准库 ctypes.windll.kernel32 调用 CreateFileW / DCB / COMMTIMEOUTS / ReadFile / WriteFile /
     EscapeCommFunction（支持 DTR / RTS / Break 与任意标准波特率）。
3. 双模可视化调试会话 (SerialPortSession)：
   - 交互终端模式：复用定长内存 Vt100ScreenBuffer，适合 Linux 串口控制台、路由器/交换机 Console、AT 指令。
   - HEX / ASCII 协议监视模式：定长 deque(maxlen=400) 环形帧缓冲，带毫秒级时间戳、RX/TX 方向、HEX 与 ASCII 对照、
     HEX/文本发送、行尾符 (CRLF/LF/CR/无)、本地回显、定时循环发送与收发字节计数器。
4. 零泄漏资源治理：统一注册至 AppLifecycleRegistry，关闭标签页或退出应用时立即停止读/定时线程并关闭串口句柄。
"""

from __future__ import annotations

from collections import deque
import ctypes
from datetime import datetime
import glob
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional

from services.ssh_pty_service import Vt100ScreenBuffer
from utils.lifecycle import AppLifecycleRegistry

if sys.platform != "win32":
    import fcntl
    import termios


STANDARD_BAUDRATES: tuple[int, ...] = (
    300,
    1200,
    2400,
    4800,
    9600,
    19200,
    38400,
    57600,
    115200,
    230400,
    460800,
    921600,
    1000000,
    1500000,
    2000000,
)

LINE_ENDINGS: dict[str, tuple[bytes, str]] = {
    "crlf": (b"\r\n", "CRLF (\\r\\n)"),
    "lf": (b"\n", "LF (\\n)"),
    "cr": (b"\r", "CR (\\r)"),
    "none": (b"", "无行尾符"),
}

PARITY_LABELS: dict[str, str] = {
    "N": "无校验 (N)",
    "E": "偶校验 (E)",
    "O": "奇校验 (O)",
}

FLOW_LABELS: dict[str, str] = {
    "none": "无流控",
    "rtscts": "硬件流控 (RTS/CTS)",
    "xonxoff": "软件流控 (XON/XOFF)",
}


class SerialPortError(RuntimeError):
    """串口打开、配置或收发异常。"""


# ── HEX 与串口文本辅助函数 ──


def parse_hex_payload(text: str) -> bytes:
    """将用户输入解析为原始字节（支持 'AA 55 01 0D' / '0xAA, 0x55' / 'AA55' 等格式）。"""
    cleaned = re.sub(r"0[xX]", " ", str(text or ""))
    cleaned = re.sub(r"[\s,;:\-_]+", "", cleaned)
    if not cleaned:
        return b""
    if len(cleaned) % 2 != 0:
        raise ValueError(f"HEX 字节长度须为偶数位（当前 {len(cleaned)} 位十六进制字符）")
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError(f"包含非法十六进制字符: {exc}") from exc


def format_hex_bytes(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def format_ascii_preview(data: bytes) -> str:
    return "".join(chr(b) if 32 <= b <= 126 else "." for b in data)


# ── 跨平台串口扫描与存在性探活 ──


def _macos_ioreg_serial_descriptions() -> dict[str, str]:
    """快速从 macOS ioreg 提取 IOSerialBSDClient 设备友好名（超时 1.2s，失败静默忽略）。"""
    desc: dict[str, str] = {}
    if sys.platform != "darwin":
        return desc
    try:
        proc = subprocess.run(
            ["ioreg", "-r", "-c", "IOSerialBSDClient", "-l"],
            capture_output=True,
            text=True,
            timeout=1.2,
        )
        if proc.returncode != 0:
            return desc
        cur_callout = ""
        cur_name = ""
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if line.startswith("+-o "):
                if cur_callout and cur_name:
                    desc[cur_callout] = cur_name
                cur_callout = ""
                cur_name = ""
            elif '"IOCalloutDevice"' in line:
                m = re.search(r'=\s*"([^"]+)"', line)
                if m:
                    cur_callout = m.group(1)
            elif '"IOTTYBaseName"' in line or '"USB Product Name"' in line:
                m = re.search(r'=\s*"([^"]+)"', line)
                if m and (not cur_name or '"USB Product Name"' in line):
                    cur_name = m.group(1)
        if cur_callout and cur_name:
            desc[cur_callout] = cur_name
    except Exception:
        pass
    return desc


def list_serial_ports() -> list[dict[str, Any]]:
    """扫描当前操作系统可用串口列表，返回 [{device, name, description, is_usb}]，USB 串口优先排前。"""
    ports: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 1. 若安装了 pyserial，优先复用其丰富的 VID/PID 枚举能力
    try:
        from serial.tools import list_ports as _lp  # type: ignore[import-not-found]

        for info in _lp.comports():
            dev = str(info.device or "").strip()
            if not dev or dev in seen:
                continue
            seen.add(dev)
            hwid = str(getattr(info, "hwid", "") or "")
            is_usb = ("USB" in hwid.upper()) or any(
                k in dev.lower() for k in ("usb", "acm", "slab", "wch", "ft", "pl2303")
            )
            desc = str(getattr(info, "description", "") or dev)
            ports.append({
                "device": dev,
                "name": Path(dev).name if "/" in dev else dev,
                "description": desc,
                "hwid": hwid,
                "is_usb": is_usb,
            })
        if ports:
            ports.sort(key=lambda p: (not p["is_usb"], p["device"]))
            return ports
    except Exception:
        pass

    # 2. 零依赖系统原生扫描
    if sys.platform == "darwin":
        iodescs = _macos_ioreg_serial_descriptions()
        for dev in sorted(glob.glob("/dev/cu.*")):
            if dev in seen:
                continue
            seen.add(dev)
            base = Path(dev).name
            low = base.lower()
            is_usb = any(k in low for k in ("usbserial", "usbmodem", "slab", "wch", "ft", "pl2303", "cp210", "ch34"))
            if is_usb:
                d = iodescs.get(dev) or "USB 串口适配器"
            elif "bluetooth" in low:
                d = "蓝牙串口"
            elif "debug" in low:
                d = "系统调试控制台"
            else:
                d = iodescs.get(dev) or "串行设备"
            ports.append({"device": dev, "name": base, "description": d, "hwid": "", "is_usb": is_usb})

    elif sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                idx = 0
                while True:
                    try:
                        val_name, com_dev, _ = winreg.EnumValue(key, idx)
                        idx += 1
                        dev = str(com_dev).strip()
                        if not dev or dev in seen:
                            continue
                        seen.add(dev)
                        vn = str(val_name)
                        is_usb = any(k in vn.upper() for k in ("USB", "VCP", "CH34", "SILAB", "FTDI", "PROLIFIC"))
                        ports.append({
                            "device": dev,
                            "name": dev,
                            "description": f"{dev} ({vn.split(chr(92))[-1]})",
                            "hwid": vn,
                            "is_usb": is_usb,
                        })
                    except OSError:
                        break
        except Exception:
            pass

    else:  # Linux / BSD
        by_id_map: dict[str, str] = {}
        for link in glob.glob("/dev/serial/by-id/*"):
            try:
                target = os.path.realpath(link)
                by_id_map[target] = Path(link).name
            except Exception:
                pass
        patterns = ["/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*", "/dev/rfcomm*", "/dev/ttyS*"]
        for pat in patterns:
            for dev in sorted(glob.glob(pat)):
                if dev in seen:
                    continue
                seen.add(dev)
                is_usb = ("ttyUSB" in dev) or ("ttyACM" in dev) or (dev in by_id_map)
                desc = by_id_map.get(dev) or ("USB 串口设备" if is_usb else "板载串口")
                ports.append({"device": dev, "name": Path(dev).name, "description": desc, "hwid": "", "is_usb": is_usb})

    ports.sort(key=lambda p: (not p["is_usb"], p["device"]))
    return ports


def probe_serial_port(device: str) -> dict[str, Any]:
    """检测指定串口设备当前是否存在/已接入系统。"""
    dev = str(device or "").strip()
    if not dev:
        return {"reachable": False, "latency_ms": None, "error": "串口路径为空"}
    t0 = time.perf_counter()
    if sys.platform == "win32":
        known = {p["device"].upper() for p in list_serial_ports()}
        if dev.upper() in known:
            return {"reachable": True, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "error": ""}
        return {"reachable": False, "latency_ms": None, "error": f"未检测到串口 {dev}"}
    if os.path.exists(dev):
        return {"reachable": True, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "error": ""}
    return {"reachable": False, "latency_ms": None, "error": f"串口设备不存在: {dev}"}


# ── 底层跨平台串口字节流抽象 ──


class _PosixSerialBackend:
    """macOS / Linux 原生 termios 串口驱动（支持 macOS IOSSIOSPEED 高波特率与 DTR/RTS/Break）。"""

    _IOSSIOSPEED = 0x80045402  # macOS IOKit arbitrary baud rate ioctl

    def __init__(
        self,
        device: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        flow_control: str = "none",
    ) -> None:
        self.device = device
        self.baudrate = int(baudrate or 115200)
        self.bytesize = int(bytesize or 8)
        self.parity = (parity or "N").upper()
        self.stopbits = int(stopbits or 1)
        self.flow_control = (flow_control or "none").lower()
        self._fd: Optional[int] = None

    def open(self) -> None:
        flags = os.O_RDWR | os.O_NOCTTY | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(self.device, flags)
        except OSError as exc:
            raise SerialPortError(f"无法打开串口 {self.device}: {exc}") from exc
        self._fd = fd
        try:
            attrs = termios.tcgetattr(fd)
            # Raw mode（关闭行缓冲、回显、CR/NL 改写与信号截获）
            attrs[0] &= ~(
                termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP
                | termios.INLCR | termios.IGNCR | termios.ICRNL
                | termios.IXON | termios.IXOFF | termios.IXANY
            )
            attrs[1] &= ~termios.OPOST
            attrs[2] &= ~(termios.CSIZE | termios.PARENB | termios.PARODD | termios.CSTOPB)
            attrs[2] |= termios.CREAD | termios.CLOCAL
            cs_map = {5: termios.CS5, 6: termios.CS6, 7: termios.CS7, 8: termios.CS8}
            attrs[2] |= cs_map.get(self.bytesize, termios.CS8)
            if self.parity == "E":
                attrs[2] |= termios.PARENB
            elif self.parity == "O":
                attrs[2] |= termios.PARENB | termios.PARODD
            if self.stopbits == 2:
                attrs[2] |= termios.CSTOPB
            if self.flow_control == "xonxoff":
                attrs[0] |= termios.IXON | termios.IXOFF
            elif self.flow_control == "rtscts" and hasattr(termios, "CRTSCTS"):
                attrs[2] |= termios.CRTSCTS
            elif hasattr(termios, "CRTSCTS"):
                attrs[2] &= ~termios.CRTSCTS

            attrs[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0

            baud_const = getattr(termios, f"B{self.baudrate}", None)
            if baud_const is not None:
                attrs[4] = baud_const
                attrs[5] = baud_const
            else:
                attrs[4] = termios.B115200
                attrs[5] = termios.B115200

            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            if baud_const is None and sys.platform == "darwin":
                try:
                    fcntl.ioctl(fd, self._IOSSIOSPEED, struct.pack("I", self.baudrate))
                except OSError:
                    pass
            try:
                termios.tcflush(fd, termios.TCIOFLUSH)
            except OSError:
                pass
        except termios.error:
            # 某些虚拟 PTY 端点不支持全部串口 ioctl，保留已打开 fd 继续工作
            pass

    def read(self, max_bytes: int = 4096, timeout: float = 0.05) -> bytes:
        fd = self._fd
        if fd is None:
            return b""
        try:
            rlist, _, _ = select.select([fd], [], [], timeout)
            if not rlist:
                return b""
            return os.read(fd, max_bytes)
        except BlockingIOError:
            return b""
        except OSError as exc:
            raise SerialPortError(f"串口读取中断: {exc}") from exc

    def write(self, data: bytes) -> int:
        fd = self._fd
        if fd is None or not data:
            return 0
        total = 0
        view = memoryview(data)
        while total < len(data):
            try:
                n = os.write(fd, view[total:])
                if n <= 0:
                    break
                total += n
            except BlockingIOError:
                select.select([], [fd], [], 0.2)
            except OSError as exc:
                raise SerialPortError(f"串口写入失败: {exc}") from exc
        return total

    def set_modem_lines(self, *, dtr: Optional[bool] = None, rts: Optional[bool] = None) -> None:
        fd = self._fd
        if fd is None:
            return
        tiocmget = getattr(termios, "TIOCMGET", 0x4004746A if sys.platform == "darwin" else 0x5415)
        tiocmset = getattr(termios, "TIOCMSET", 0x8004746D if sys.platform == "darwin" else 0x5418)
        tiocm_dtr = getattr(termios, "TIOCM_DTR", 0x002)
        tiocm_rts = getattr(termios, "TIOCM_RTS", 0x004)
        try:
            buf = fcntl.ioctl(fd, tiocmget, struct.pack("I", 0))
            bits = struct.unpack("I", buf)[0]
            if dtr is not None:
                bits = (bits | tiocm_dtr) if dtr else (bits & ~tiocm_dtr)
            if rts is not None:
                bits = (bits | tiocm_rts) if rts else (bits & ~tiocm_rts)
            fcntl.ioctl(fd, tiocmset, struct.pack("I", bits))
        except OSError:
            pass

    def send_break(self) -> None:
        fd = self._fd
        if fd is not None:
            try:
                termios.tcsendbreak(fd, 0)
            except OSError:
                pass

    def close(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class _Win32SerialBackend:
    """Windows 原生 Win32 Comm API (kernel32.dll) 零依赖串口驱动。"""

    def __init__(
        self,
        device: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        flow_control: str = "none",
    ) -> None:
        self.device = device
        self.baudrate = int(baudrate or 115200)
        self.bytesize = int(bytesize or 8)
        self.parity = (parity or "N").upper()
        self.stopbits = int(stopbits or 1)
        self.flow_control = (flow_control or "none").lower()
        self._handle: Optional[int] = None

    def open(self) -> None:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        path = self.device if self.device.startswith("\\\\.\\") else f"\\\\.\\{self.device}"
        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        OPEN_EXISTING = 3
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        h = kernel32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if not h or h == INVALID_HANDLE_VALUE:
            raise SerialPortError(f"无法打开 Windows 串口 {self.device} (WinError {ctypes.GetLastError()})")
        self._handle = h

        class DCB(ctypes.Structure):
            _fields_ = [
                ("DCBlength", ctypes.c_uint32),
                ("BaudRate", ctypes.c_uint32),
                ("fFlags", ctypes.c_uint32),
                ("wReserved", ctypes.c_uint16),
                ("XonLim", ctypes.c_uint16),
                ("XoffLim", ctypes.c_uint16),
                ("ByteSize", ctypes.c_uint8),
                ("Parity", ctypes.c_uint8),
                ("StopBits", ctypes.c_uint8),
                ("XonChar", ctypes.c_char),
                ("XoffChar", ctypes.c_char),
                ("ErrorChar", ctypes.c_char),
                ("EofChar", ctypes.c_char),
                ("EvtChar", ctypes.c_char),
                ("wReserved1", ctypes.c_uint16),
            ]

        class COMMTIMEOUTS(ctypes.Structure):
            _fields_ = [
                ("ReadIntervalTimeout", ctypes.c_uint32),
                ("ReadTotalTimeoutMultiplier", ctypes.c_uint32),
                ("ReadTotalTimeoutConstant", ctypes.c_uint32),
                ("WriteTotalTimeoutMultiplier", ctypes.c_uint32),
                ("WriteTotalTimeoutConstant", ctypes.c_uint32),
            ]

        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        if not kernel32.GetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise SerialPortError("读取串口 DCB 配置失败")
        dcb.BaudRate = self.baudrate
        dcb.ByteSize = self.bytesize
        dcb.Parity = {"N": 0, "O": 1, "E": 2}.get(self.parity, 0)
        dcb.StopBits = 2 if self.stopbits == 2 else 0  # ONESTOPBIT=0, TWOSTOPBITS=2
        flags = 0x0001  # fBinary
        if self.parity != "N":
            flags |= 0x0002  # fParity
        if self.flow_control == "rtscts":
            flags |= 0x0004 | (2 << 12)  # fOutxCtsFlow | RTS_CONTROL_HANDSHAKE
        elif self.flow_control == "xonxoff":
            flags |= 0x0100 | 0x0200  # fOutX | fInX
        dcb.fFlags = flags
        if not kernel32.SetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise SerialPortError("写入串口波特率/帧格式配置失败")

        timeouts = COMMTIMEOUTS(ReadIntervalTimeout=10, ReadTotalTimeoutMultiplier=0, ReadTotalTimeoutConstant=40, WriteTotalTimeoutMultiplier=0, WriteTotalTimeoutConstant=500)
        kernel32.SetCommTimeouts(h, ctypes.byref(timeouts))

    def read(self, max_bytes: int = 4096, timeout: float = 0.05) -> bytes:
        h = self._handle
        if not h:
            return b""
        buf = ctypes.create_string_buffer(max_bytes)
        got = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.ReadFile(h, buf, max_bytes, ctypes.byref(got), None)  # type: ignore[attr-defined]
        if not ok:
            raise SerialPortError(f"串口读取失败 (WinError {ctypes.GetLastError()})")
        return buf.raw[: got.value]

    def write(self, data: bytes) -> int:
        h = self._handle
        if not h or not data:
            return 0
        written = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.WriteFile(h, data, len(data), ctypes.byref(written), None)  # type: ignore[attr-defined]
        if not ok:
            raise SerialPortError(f"串口写入失败 (WinError {ctypes.GetLastError()})")
        return int(written.value)

    def set_modem_lines(self, *, dtr: Optional[bool] = None, rts: Optional[bool] = None) -> None:
        h = self._handle
        if not h:
            return
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        if dtr is not None:
            k32.EscapeCommFunction(h, 5 if dtr else 6)  # SETDTR=5, CLRDTR=6
        if rts is not None:
            k32.EscapeCommFunction(h, 3 if rts else 4)  # SETRTS=3, CLRRTS=4

    def send_break(self) -> None:
        h = self._handle
        if not h:
            return
        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        k32.EscapeCommFunction(h, 8)  # SETBREAK
        time.sleep(0.25)
        k32.EscapeCommFunction(h, 9)  # CLRBREAK

    def close(self) -> None:
        h = self._handle
        self._handle = None
        if h:
            try:
                ctypes.windll.kernel32.CloseHandle(h)  # type: ignore[attr-defined]
            except Exception:
                pass


# ── 多标签托管串口调试与终端会话 ──


class SerialPortSession:
    """软件内标签页托管的串口终端与 HEX 协议调试会话（无任何 Flet 控件引用，恒定内存上限）。"""

    MAX_FRAMES = 400

    def __init__(self, host_item: dict[str, Any], *, session_id: Optional[str] = None) -> None:
        self.session_id = session_id or f"serial-{uuid.uuid4().hex[:8]}"
        self.host_item = dict(host_item)
        opts = dict(host_item.get("serial_options") or {})

        self.device: str = str(host_item.get("host") or "").strip()
        self.baudrate: int = int(opts.get("baudrate") or host_item.get("port") or 115200)
        self.bytesize: int = int(opts.get("bytesize") or 8)
        self.parity: str = str(opts.get("parity") or "N").upper()
        self.stopbits: int = int(opts.get("stopbits") or 1)
        self.flow_control: str = str(opts.get("flow_control") or "none").lower()
        self.line_ending: str = str(opts.get("line_ending") or "crlf").lower()
        self.encoding: str = str(opts.get("encoding") or "utf-8").strip() or "utf-8"
        self.local_echo: bool = bool(opts.get("local_echo", False))
        self.hex_send: bool = bool(opts.get("hex_send", False))
        self.dtr: bool = bool(opts.get("dtr", True))
        self.rts: bool = bool(opts.get("rts", True))

        self._lock = threading.RLock()
        self._backend: Optional[Any] = None
        self._ui_listener: Optional[Callable[[], None]] = None
        self._stop = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None
        self._timer_stop = threading.Event()
        self._timer_thread: Optional[threading.Thread] = None
        self._closed = False
        self._last_ui_notify: float = 0.0

        self.screen = Vt100ScreenBuffer(cols=110, rows=26, max_scrollback=600)
        self.frames: deque[dict[str, Any]] = deque(maxlen=self.MAX_FRAMES)
        self.rx_bytes: int = 0
        self.tx_bytes: int = 0
        self.is_running: bool = False
        self.cyclic_active: bool = False
        self.status_text: str = "未打开串口"
        self.last_error: str = ""

        AppLifecycleRegistry.register(f"serial_tab:{self.session_id}", self.close)

    @property
    def frame_spec(self) -> str:
        return f"{self.baudrate} {self.bytesize}{self.parity}{self.stopbits}"

    def set_ui_listener(self, cb: Optional[Callable[[], None]]) -> None:
        with self._lock:
            self._ui_listener = cb

    def _notify_ui(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_ui_notify) < 0.02:
            return
        self._last_ui_notify = now
        cb = self._ui_listener
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _record_frame(self, direction: str, data: bytes) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.frames.append({
            "ts": ts,
            "dir": direction,  # "RX" | "TX"
            "size": len(data),
            "hex": format_hex_bytes(data),
            "ascii": format_ascii_preview(data),
            "raw": data,
        })

    def open(self) -> None:
        with self._lock:
            if self._closed:
                return
            if self.is_running:
                return
            if not self.device:
                raise SerialPortError("未指定串口设备路径（如 /dev/cu.usbserial-* 或 COM3）")

            self.last_error = ""
            backend_cls = _Win32SerialBackend if sys.platform == "win32" else _PosixSerialBackend
            backend = backend_cls(
                self.device,
                baudrate=self.baudrate,
                bytesize=self.bytesize,
                parity=self.parity,
                stopbits=self.stopbits,
                flow_control=self.flow_control,
            )
            try:
                backend.open()
                backend.set_modem_lines(dtr=self.dtr, rts=self.rts)
            except Exception as exc:
                backend.close()
                self.last_error = str(exc)
                self.status_text = "打开失败"
                self._notify_ui(force=True)
                raise

            self._backend = backend
            self.is_running = True
            self.status_text = f"已打开 · {self.frame_spec}"
            self._stop.clear()
            self.screen.feed_text(f"[串口已打开: {self.device} ({self.frame_spec})]\r\n")
            self._reader_thread = threading.Thread(
                target=self._read_loop,
                daemon=True,
                name=f"serial-rx-{self.session_id}",
            )
            self._reader_thread.start()
        self._notify_ui(force=True)

    def _read_loop(self) -> None:
        while not self._stop.is_set() and not self._closed:
            backend = self._backend
            if backend is None:
                break
            try:
                chunk = backend.read(4096, timeout=0.05)
                if chunk:
                    with self._lock:
                        self.rx_bytes += len(chunk)
                        self._record_frame("RX", chunk)
                        if self.encoding.lower() in ("utf-8", "utf8"):
                            self.screen.feed_bytes(chunk)
                        else:
                            self.screen.feed_text(chunk.decode(self.encoding, errors="replace"))
                    self._notify_ui(force=False)
            except Exception as exc:
                if not self._stop.is_set():
                    with self._lock:
                        self.last_error = str(exc)
                        self.is_running = False
                        self.status_text = "串口已断开"
                        self.screen.feed_text(f"\r\n[串口中断] {exc}\r\n")
                    self._notify_ui(force=True)
                break

    def send_bytes(self, data: bytes) -> int:
        if not data:
            return 0
        with self._lock:
            if not self.is_running or self._backend is None:
                raise SerialPortError("串口尚未打开")
            written = self._backend.write(data)
            if written > 0:
                sent = data[:written]
                self.tx_bytes += written
                self._record_frame("TX", sent)
                if self.local_echo:
                    self.screen.feed_bytes(sent)
        self._notify_ui(force=False)
        return written

    def send_payload(self, text: str, *, as_hex: Optional[bool] = None, append_eol: bool = True) -> int:
        use_hex = self.hex_send if as_hex is None else bool(as_hex)
        if use_hex:
            raw = parse_hex_payload(text)
        else:
            raw = str(text or "").encode(self.encoding, errors="replace")
            if append_eol:
                eol = LINE_ENDINGS.get(self.line_ending, (b"\r\n", ""))[0]
                raw += eol
        return self.send_bytes(raw)

    def set_modem_lines(self, *, dtr: Optional[bool] = None, rts: Optional[bool] = None) -> None:
        with self._lock:
            if dtr is not None:
                self.dtr = bool(dtr)
            if rts is not None:
                self.rts = bool(rts)
            if self._backend is not None and self.is_running:
                self._backend.set_modem_lines(dtr=dtr, rts=rts)

    def send_break(self) -> None:
        with self._lock:
            if self._backend is not None and self.is_running:
                self._backend.send_break()

    def start_cyclic_send(self, text: str, interval_ms: int = 1000, *, as_hex: Optional[bool] = None) -> None:
        self.stop_cyclic_send()
        ms = max(50, min(60000, int(interval_ms or 1000)))
        self._timer_stop.clear()
        self.cyclic_active = True

        def _loop() -> None:
            while not self._timer_stop.is_set() and self.is_running and not self._closed:
                try:
                    self.send_payload(text, as_hex=as_hex, append_eol=not (self.hex_send if as_hex is None else as_hex))
                except Exception:
                    break
                if self._timer_stop.wait(ms / 1000.0):
                    break
            self.cyclic_active = False
            self._notify_ui(force=True)

        self._timer_thread = threading.Thread(target=_loop, daemon=True, name=f"serial-tx-{self.session_id}")
        self._timer_thread.start()
        self._notify_ui(force=True)

    def stop_cyclic_send(self) -> None:
        self._timer_stop.set()
        self.cyclic_active = False

    def clear_buffers(self) -> None:
        with self._lock:
            self.screen.clear_all()
            self.frames.clear()
            self.rx_bytes = 0
            self.tx_bytes = 0
        self._notify_ui(force=True)

    def export_log_text(self) -> str:
        with self._lock:
            lines = [f"[{f['ts']}] {f['dir']} ({f['size']}B)  {f['hex']}  |  {f['ascii']}" for f in self.frames]
        return "\n".join(lines)

    def disconnect(self) -> None:
        self.stop_cyclic_send()
        with self._lock:
            self._stop.set()
            backend = self._backend
            self._backend = None
            self.is_running = False
            self.status_text = "已断开"
        if backend is not None:
            backend.close()
        self._notify_ui(force=True)

    def close(self) -> None:
        AppLifecycleRegistry.unregister(f"serial_tab:{self.session_id}")
        self.stop_cyclic_send()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            self.is_running = False
            self._ui_listener = None
            backend = self._backend
            self._backend = None
        if backend is not None:
            backend.close()
