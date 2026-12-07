# -*- coding: utf-8 -*-
"""平台级效率服务（零新增依赖）：
- ClipboardHistoryService：本地剪贴板历史持久化 + 智能识别内容类型一键直达对应工具
- FolderWatcherService：目录监控自动流水线（后台轮询 + 复用 WorkflowService）
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from services.config_service import ConfigService
from services.workflow_service import WorkflowService


class ClipboardHistoryService:
    """本地剪贴板历史存储、后台自动监听与内容类型智能路由引擎。"""

    MAX_ITEMS = 120
    MAX_ENTRY_CHARS = 200_000

    def __init__(self, config_service: Optional[ConfigService] = None) -> None:
        self.config_service = config_service
        base = config_service.get_data_dir() if config_service else Path.cwd()
        self.store_path = Path(base) / "clipboard_history.json"
        self._lock = threading.RLock()
        self._listeners: list[Callable[[], None]] = []
        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._last_change_token: Optional[int] = None
        self._last_seen_text: Optional[str] = None
        self.items: list[dict[str, Any]] = self._load()

    def _max_items(self) -> int:
        if self.config_service is not None:
            try:
                val = int(self.config_service.get_config_value("clipboard_max_items", self.MAX_ITEMS))
                return max(20, min(1000, val))
            except Exception:
                pass
        return self.MAX_ITEMS

    def _load(self) -> list[dict[str, Any]]:
        if self.store_path.is_file():
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[: self._max_items()]
            except Exception:
                pass
        return []

    def reload(self) -> None:
        with self._lock:
            self.items = self._load()

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(json.dumps(self.items, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _notify_listeners(self) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    # ── 跨平台原生系统剪贴板读写与粘贴辅助（零新增依赖） ──

    @staticmethod
    def get_system_clipboard_change_token() -> Optional[int]:
        """O(1) 检测系统剪贴板是否发生变化（未变化时不读取内容，几乎零 CPU 占用）。"""
        if sys.platform == "darwin":
            try:
                from AppKit import NSPasteboard
                return int(NSPasteboard.generalPasteboard().changeCount())
            except Exception:
                return None
        if sys.platform == "win32":
            try:
                import ctypes
                return int(ctypes.windll.user32.GetClipboardSequenceNumber())
            except Exception:
                return None
        return None

    @staticmethod
    def read_system_clipboard() -> Optional[str]:
        """跨平台读取系统剪贴板纯文本。"""
        if sys.platform == "darwin":
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                val = NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
                return str(val) if val is not None else None
            except Exception:
                pass
            try:
                res = subprocess.run(
                    ["pbpaste"],
                    capture_output=True,
                    timeout=1.5,
                    env={"LANG": "en_US.UTF-8"},
                )
                if res.returncode == 0:
                    return res.stdout.decode("utf-8", errors="replace")
            except Exception:
                return None
            return None

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                CF_UNICODETEXT = 13

                user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
                user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
                if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return None

                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.GetClipboardData.argtypes = [wintypes.UINT]
                user32.GetClipboardData.restype = wintypes.HANDLE
                kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalLock.restype = ctypes.c_void_p
                kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalUnlock.restype = wintypes.BOOL

                opened = False
                for _ in range(3):
                    if user32.OpenClipboard(None):
                        opened = True
                        break
                    time.sleep(0.02)
                if not opened:
                    return None
                try:
                    handle = user32.GetClipboardData(CF_UNICODETEXT)
                    if not handle:
                        return None
                    ptr = kernel32.GlobalLock(handle)
                    if not ptr:
                        return None
                    try:
                        return ctypes.wstring_at(ptr)
                    finally:
                        kernel32.GlobalUnlock(handle)
                finally:
                    user32.CloseClipboard()
            except Exception:
                return None

        # Linux 回退
        for cmd in (
            ["wl-paste", "--no-newline"],
            ["xclip", "-o", "-selection", "clipboard"],
            ["xsel", "-ob"],
        ):
            if shutil.which(cmd[0]):
                try:
                    res = subprocess.run(cmd, capture_output=True, timeout=1.5)
                    if res.returncode == 0:
                        return res.stdout.decode("utf-8", errors="replace")
                except Exception:
                    continue
        return None

    @staticmethod
    def write_system_clipboard(text: str) -> bool:
        """跨平台写入纯文本到系统剪贴板。"""
        if text is None:
            return False
        if sys.platform == "darwin":
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                pb = NSPasteboard.generalPasteboard()
                pb.clearContents()
                ok = pb.setString_forType_(text, NSPasteboardTypeString)
                if ok:
                    return True
            except Exception:
                pass
            try:
                proc = subprocess.Popen(
                    ["pbcopy"],
                    stdin=subprocess.PIPE,
                    env={"LANG": "en_US.UTF-8"},
                )
                proc.communicate(text.encode("utf-8"), timeout=2.0)
                return proc.returncode == 0
            except Exception:
                return False

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                CF_UNICODETEXT = 13
                GMEM_MOVEABLE = 0x0002

                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.EmptyClipboard.argtypes = []
                user32.EmptyClipboard.restype = wintypes.BOOL
                user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
                user32.SetClipboardData.restype = wintypes.HANDLE
                kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
                kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
                kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalLock.restype = ctypes.c_void_p
                kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalUnlock.restype = wintypes.BOOL
                kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalFree.restype = wintypes.HGLOBAL

                opened = False
                for _ in range(5):
                    if user32.OpenClipboard(None):
                        opened = True
                        break
                    time.sleep(0.03)
                if not opened:
                    return False
                try:
                    user32.EmptyClipboard()
                    data = (text + "\0").encode("utf-16-le")
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    if not h_mem:
                        return False
                    ptr = kernel32.GlobalLock(h_mem)
                    if not ptr:
                        kernel32.GlobalFree(h_mem)
                        return False
                    ctypes.memmove(ptr, data, len(data))
                    kernel32.GlobalUnlock(h_mem)
                    if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                        kernel32.GlobalFree(h_mem)
                        return False
                    return True
                finally:
                    user32.CloseClipboard()
            except Exception:
                return False

        for cmd in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "-ib"],
        ):
            if shutil.which(cmd[0]):
                try:
                    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
                    proc.communicate(text.encode("utf-8"), timeout=2.0)
                    if proc.returncode == 0:
                        return True
                except Exception:
                    continue
        return False

    @staticmethod
    def simulate_paste() -> bool:
        """向当前前台聚焦应用发送一次粘贴按键（Windows Ctrl+V / macOS ⌘+V）。"""
        if sys.platform == "darwin":
            try:
                from Quartz import (
                    CGEventCreateKeyboardEvent,
                    CGEventPost,
                    CGEventSetFlags,
                    kCGEventFlagMaskCommand,
                    kCGHIDEventTap,
                )
                # macOS 虚拟键码: V = 9
                ev_down = CGEventCreateKeyboardEvent(None, 9, True)
                CGEventSetFlags(ev_down, kCGEventFlagMaskCommand)
                ev_up = CGEventCreateKeyboardEvent(None, 9, False)
                CGEventSetFlags(ev_up, kCGEventFlagMaskCommand)
                CGEventPost(kCGHIDEventTap, ev_down)
                CGEventPost(kCGHIDEventTap, ev_up)
                return True
            except Exception:
                return False

        if sys.platform == "win32":
            try:
                import ctypes
                user32 = ctypes.windll.user32
                VK_CONTROL = 0x11
                VK_V = 0x56
                KEYEVENTF_KEYUP = 0x0002
                user32.keybd_event(VK_CONTROL, 0, 0, 0)
                user32.keybd_event(VK_V, 0, 0, 0)
                user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
                user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
                return True
            except Exception:
                return False

        return False

    @property
    def is_monitoring(self) -> bool:
        return self._monitor_thread is not None and self._monitor_thread.is_alive()

    def start_monitoring(self, interval: float = 0.45) -> bool:
        """启动后台轻量级剪贴板变更监听线程（自动入库每次复制内容）。"""
        if self.is_monitoring:
            return True
        self._monitor_stop.clear()
        self._last_change_token = self.get_system_clipboard_change_token()
        initial = self.read_system_clipboard()
        if initial and initial.strip() and len(initial) <= self.MAX_ENTRY_CHARS:
            self._last_seen_text = initial
            # 如果历史为空，顺带收录当前剪贴板作为首条
            if not self.items:
                self.add_entry(initial)

        def _loop() -> None:
            while not self._monitor_stop.is_set():
                try:
                    token = self.get_system_clipboard_change_token()
                    should_read = False
                    if token is not None:
                        if token != self._last_change_token:
                            self._last_change_token = token
                            should_read = True
                    else:
                        should_read = True

                    if should_read:
                        txt = self.read_system_clipboard()
                        if (
                            txt
                            and txt.strip()
                            and len(txt) <= self.MAX_ENTRY_CHARS
                            and txt != self._last_seen_text
                        ):
                            self._last_seen_text = txt
                            self.add_entry(txt)
                except Exception:
                    pass
                self._monitor_stop.wait(interval)

        self._monitor_thread = threading.Thread(target=_loop, name="MToolsClipboardMonitor", daemon=True)
        self._monitor_thread.start()
        return True

    def stop_monitoring(self) -> None:
        self._monitor_stop.set()
        self._monitor_thread = None

    def copy_and_mark(self, text: str) -> bool:
        """写入系统剪贴板并同步更新历史顺序，避免后台监听重复抖动。"""
        with self._lock:
            self._last_seen_text = text
        ok = self.write_system_clipboard(text)
        with self._lock:
            self._last_change_token = self.get_system_clipboard_change_token()
        if ok:
            self.add_entry(text)
        return ok

    @staticmethod
    def detect_smart_actions(text: str) -> list[dict[str, str]]:
        """自动识别文本内容特征，推荐最匹配的 MTools 目标工具列表。"""
        s = (text or "").strip()
        if not s:
            return []
        actions: list[dict[str, str]] = []

        def _add(tool_id: str, label: str, reason: str) -> None:
            if not any(a["tool_id"] == tool_id for a in actions):
                actions.append({"tool_id": tool_id, "label": label, "reason": reason})

        # JWT
        if re.fullmatch(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", s):
            _add("dev.jwt_tool", "解析 JWT", "检测到 JWT Token")

        # cURL 命令
        if re.match(r"^curl\s+", s, re.I):
            _add("dev.curl_convert", "cURL 转代码", "检测到 cURL 命令")
            _add("dev.http_client", "HTTP 客户端", "导入请求测试")

        # docker run / compose
        if re.match(r"^docker\s+run\b", s, re.I) or ("services:" in s and "image:" in s):
            _add("dev.docker_convert", "Docker 互转", "检测到 Docker 配置")

        # Data URI / Base64 图片
        if s.startswith("data:image/"):
            _add("dev.base64_to_image", "Base64 转图片", "检测到图片 Data URI")

        # GitHub 链接
        if re.match(r"^https?://(github\.com|raw\.githubusercontent\.com|gist\.github\.com)/\S+$", s, re.I):
            _add("dev.github_accel", "GitHub 加速", "检测到 GitHub 链接")

        # URL
        if re.match(r"^https?://\S+$", s):
            _add("dev.url_parser", "URL 解析构造", "检测到 URL 链接")
            _add("dev.http_probe", "链路耗时体检", "检测响应速度与安全头")

        # JSON
        if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                json.loads(s)
                _add("dev.json_query_diff", "JSON 查询/对比", "检测到有效 JSON")
                _add("dev.json_to_code", "JSON 转代码模型", "生成 TS/Python/Go 类型")
            except Exception:
                pass

        # SQL
        if re.match(r"^(SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE|WITH)\b", s, re.I):
            _add("dev.sql_formatter", "SQL 格式化", "检测到 SQL 语句")
            if re.search(r"CREATE\s+TABLE", s, re.I):
                _add("dev.mermaid_table", "生成 ER 图", "检测到建表 DDL")

        # 时间戳
        if re.fullmatch(r"\d{10}|\d{13}", s):
            _add("dev.timestamp_tool", "时间戳转换", "检测到 Unix 时间戳")

        # Cron
        if len(s.split()) in (5, 6) and all(re.fullmatch(r"[\d*/,\-?LW#]+", p) for p in s.split()):
            _add("dev.cron_tool", "Cron 解析", "检测到 Cron 表达式")

        # CIDR / IP
        if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?", s):
            _add("dev.subnet_calc", "IP / 子网计算", "检测到 IP/CIDR")

        # PEM 证书
        if "-----BEGIN CERTIFICATE-----" in s:
            _add("dev.ssl_cert", "SSL 证书解析", "检测到 PEM 证书")

        # UUID / ULID / ObjectId
        if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", s) or re.fullmatch(r"[0-9a-fA-F]{24}", s):
            _add("dev.id_inspector", "ID 反解器", "检测到 UUID / ObjectId")

        # 隐形字符
        if any(ord(c) in (0x200B, 0x200C, 0x200D, 0xFEFF) for c in s):
            _add("dev.unicode_inspector", "清理隐形字符", "检测到零宽/BOM 字符")

        # 敏感信息
        if re.search(r"(?:1[3-9]\d{9}|sk-[A-Za-z0-9]{16,}|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", s):
            _add("others.pii_redact", "敏感信息脱敏", "检测到手机号/邮箱/Key")

        # 通用兜底
        _add("dev.llm_token", "估算 Token", "查看长度与费用")
        return actions[:6]

    def add_entry(self, text: str) -> Optional[dict[str, Any]]:
        content = text or ""
        if not content.strip():
            return None
        if len(content) > self.MAX_ENTRY_CHARS:
            content = content[: self.MAX_ENTRY_CHARS]
        with self._lock:
            # 去重：如果完全相同，更新到顶部并保留置顶状态
            existing = next((it for it in self.items if it["content"] == content), None)
            pinned = existing["pinned"] if existing else False
            if existing:
                self.items.remove(existing)
            entry = {
                "id": str(int(time.time() * 1000)),
                "content": content,
                "preview": content.strip().replace("\n", " ")[:140],
                "pinned": pinned,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "actions": self.detect_smart_actions(content),
            }
            self.items.insert(0, entry)
            limit = self._max_items()
            pinned_items = [x for x in self.items if x.get("pinned")]
            unpinned_items = [x for x in self.items if not x.get("pinned")]
            self.items = pinned_items + unpinned_items[: max(0, limit - len(pinned_items))]
            self._save()
        self._notify_listeners()
        return entry

    def list_entries(self, query: str = "") -> list[dict[str, Any]]:
        q = (query or "").strip().lower()
        with self._lock:
            pinned = [dict(x) for x in self.items if x.get("pinned")]
            normal = [dict(x) for x in self.items if not x.get("pinned")]
        ordered = pinned + normal
        if not q:
            return ordered
        return [
            it
            for it in ordered
            if q in it["content"].lower()
            or any(q in a["label"].lower() for a in it.get("actions", []))
        ]

    def toggle_pin(self, entry_id: str) -> None:
        with self._lock:
            for it in self.items:
                if it["id"] == entry_id:
                    it["pinned"] = not it.get("pinned", False)
                    break
            self._save()
        self._notify_listeners()

    def delete_entry(self, entry_id: str) -> None:
        with self._lock:
            self.items = [it for it in self.items if it["id"] != entry_id]
            self._save()
        self._notify_listeners()

    def clear_unpinned(self) -> int:
        with self._lock:
            before = len(self.items)
            self.items = [it for it in self.items if it.get("pinned")]
            self._save()
            removed = before - len(self.items)
        self._notify_listeners()
        return removed


class FolderWatcherService:
    """目录监控自动流水线服务（显式启停，零额外依赖）。"""

    def __init__(self, config_service: Optional[ConfigService] = None) -> None:
        self.config_service = config_service or ConfigService()
        self.workflow_service = WorkflowService(self.config_service)
        self.store_path = Path(self.config_service.get_data_dir()) / "folder_watcher_rules.json"
        self.rules: list[dict[str, Any]] = self._load_rules()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seen: dict[str, tuple[float, int]] = {}
        self._logs: list[str] = []
        self._lock = threading.Lock()
        self._on_log: Optional[Callable[[str], None]] = None

    def _load_rules(self) -> list[dict[str, Any]]:
        if self.store_path.is_file():
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
        return []

    def _save_rules(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(json.dumps(self.rules, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_rule(
        self,
        name: str,
        watch_dir: str,
        output_dir: str,
        preset_name: str,
        extensions: list[str],
        enabled: bool = True,
        custom_steps: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        rule: dict[str, Any] = {
            "id": str(int(time.time() * 1000)),
            "name": name.strip() or "未命名监控规则",
            "watch_dir": str(Path(watch_dir.strip())),
            "output_dir": str(Path(output_dir.strip())),
            "preset_name": preset_name,
            "extensions": [("." + e.lower().lstrip(".")) for e in extensions if e.strip()],
            "enabled": bool(enabled),
        }
        if custom_steps:
            rule["steps"] = list(custom_steps)
        self.rules.append(rule)
        self._save_rules()
        return rule

    def delete_rule(self, rule_id: str) -> None:
        self.rules = [r for r in self.rules if r["id"] != rule_id]
        self._save_rules()

    def toggle_rule(self, rule_id: str, enabled: bool) -> None:
        for r in self.rules:
            if r["id"] == rule_id:
                r["enabled"] = bool(enabled)
                break
        self._save_rules()

    def _log(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        with self._lock:
            self._logs.insert(0, line)
            del self._logs[200:]
        if self._on_log:
            try:
                self._on_log(line)
            except Exception:
                pass

    def get_logs(self) -> list[str]:
        with self._lock:
            return list(self._logs)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _snapshot_existing(self) -> None:
        """启动时快照当前已有文件，仅对后续新增/修改文件触发自动处理。"""
        for rule in self.rules:
            if not rule.get("enabled"):
                continue
            wdir = Path(rule["watch_dir"])
            if not wdir.is_dir():
                continue
            for fp in wdir.iterdir():
                if fp.is_file():
                    try:
                        st = fp.stat()
                        self._seen[f"{rule['id']}::{fp}"] = (st.st_mtime, st.st_size)
                    except OSError:
                        pass

    def scan_once(self) -> int:
        """扫描所有启用规则一次，处理新落盘文件并返回触发数。"""
        presets = {p["name"]: p["steps"] for p in self.workflow_service.list_presets()}
        triggered = 0
        for rule in list(self.rules):
            if not rule.get("enabled"):
                continue
            wdir = Path(rule["watch_dir"])
            if not wdir.is_dir():
                continue
            steps = rule.get("steps") or presets.get(rule["preset_name"])
            if not steps:
                continue
            exts = set(rule.get("extensions") or [])
            out_dir = Path(rule["output_dir"])
            for fp in wdir.iterdir():
                if not fp.is_file() or fp.name.startswith("."):
                    continue
                if exts and fp.suffix.lower() not in exts:
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                sig = (st.st_mtime, st.st_size)
                key = f"{rule['id']}::{fp}"
                if self._seen.get(key) == sig:
                    continue
                self._seen[key] = sig
                try:
                    res = self.workflow_service.run_workflow(steps, [fp], output_dir=out_dir)
                    out_list = res.get("output_files") or res.get("outputs") or []
                    self._log(f"规则「{rule['name']}」处理 {fp.name} 完成 (输出 {len(out_list)} 个文件)")
                    triggered += 1
                except Exception as exc:
                    self._log(f"规则「{rule['name']}」处理 {fp.name} 失败: {exc}")
        return triggered

    def start(self, interval_seconds: float = 2.0, on_log: Optional[Callable[[str], None]] = None) -> None:
        if self.is_running:
            return
        self._on_log = on_log
        self._stop_event.clear()
        self._snapshot_existing()
        self._log("目录监控服务已启动，等待新文件落盘...")

        def _loop():
            while not self._stop_event.is_set():
                self.scan_once()
                self._stop_event.wait(max(0.5, float(interval_seconds)))

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self.is_running:
            self._stop_event.set()
            if self._thread:
                self._thread.join(timeout=3.0)
            self._thread = None
            self._log("目录监控服务已停止")
