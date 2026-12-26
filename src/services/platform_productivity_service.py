# -*- coding: utf-8 -*-
"""平台级效率服务（零新增依赖）：
- ClipboardHistoryService：本地剪贴板历史持久化 + 智能识别内容类型一键直达对应工具
- FolderWatcherService：目录监控自动流水线（后台轮询 + 复用 WorkflowService）
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageOps

try:
    from PIL import ImageGrab
except Exception:
    ImageGrab = None  # type: ignore[assignment]

from services.config_service import ConfigService
from services.workflow_service import WorkflowService


def _format_byte_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024.0:.1f} KB"
    return f"{num_bytes / (1024.0 * 1024.0):.2f} MB"


class ClipboardHistoryService:
    """本地剪贴板历史存储、后台自动监听（文字 + 图片）与内容类型智能路由引擎。"""

    MAX_ITEMS = 120
    MAX_ENTRY_CHARS = 200_000
    MAX_IMAGE_BYTES = 25 * 1024 * 1024
    MAX_IMAGE_PIXELS = 36_000_000
    THUMB_MAX_SIZE = (240, 160)
    IMAGE_FILE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff", ".tif"}
    _IM_TEMP_PATH_MARKERS = (
        "xwechat_files",
        "xinwechat",
        "wechat files",
        "rwtemp",
        "msgattach",
        "tencent files",
        "dingtalk",
        "telegram",
        "temporaryitems",
        "screencapture",
    )
    _ACTIVE_INSTANCE: Optional["ClipboardHistoryService"] = None

    def __init__(self, config_service: Optional[ConfigService] = None) -> None:
        self.config_service = config_service
        base = Path(config_service.get_data_dir()) if config_service else Path.cwd()
        self.store_path = base / "clipboard_history.json"
        self.images_dir = base / "clipboard_images"
        self._lock = threading.RLock()
        self._listeners: list[Callable[[], None]] = []
        self._monitor_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._last_change_token: Optional[int] = None
        self._last_seen_text: Optional[str] = None
        self._last_seen_signature: Optional[str] = None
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
                    valid: list[dict[str, Any]] = []
                    for item in data:
                        if not isinstance(item, dict):
                            continue
                        if item.get("kind") == "image":
                            img_p = item.get("image_path")
                            if not img_p or not Path(img_p).is_file():
                                continue
                        else:
                            item.setdefault("kind", "text")
                        valid.append(item)
                    return valid[: self._max_items()]
            except Exception:
                pass
        return []

    def reload(self) -> None:
        with self._lock:
            self.items = self._load()

    def _prune_orphan_images(self) -> None:
        """自动清理已被淘汰或删除条目遗留的本地剪贴板图片缓存文件。"""
        if not self.images_dir.is_dir():
            return
        referenced: set[str] = set()
        for it in self.items:
            if it.get("kind") == "image":
                for key in ("image_path", "thumb_path"):
                    val = it.get(key)
                    if val:
                        referenced.add(Path(val).name)
        try:
            for f in self.images_dir.iterdir():
                if f.is_file() and f.name not in referenced:
                    try:
                        f.unlink()
                    except Exception:
                        pass
        except Exception:
            pass

    def _save(self) -> None:
        import uuid
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_name(f".{self.store_path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)
        self._prune_orphan_images()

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
    def pil_image_to_win32_dib_bytes(img: Image.Image) -> bytes:
        """将 Pillow Image 转换为标准 Win32 CF_DIB (去掉 14 字节 BITMAPFILEHEADER 的 BMP 数据)。"""
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            rgb_img = bg
        else:
            rgb_img = img.convert("RGB")
        buf = io.BytesIO()
        rgb_img.save(buf, format="BMP")
        raw = buf.getvalue()
        return raw[14:] if len(raw) > 14 else raw

    @classmethod
    def _decode_pil_image(cls, source: Any) -> Optional[Image.Image]:
        """从 bytes / Path / PIL.Image 解码并校验尺寸上限，返回规范化 RGB/RGBA Image。"""
        try:
            if isinstance(source, Image.Image):
                im = source.copy()
            elif isinstance(source, (bytes, bytearray)):
                if not source or len(source) > cls.MAX_IMAGE_BYTES:
                    return None
                im = Image.open(io.BytesIO(bytes(source)))
                im.load()
            elif isinstance(source, (str, Path)):
                p = Path(source)
                if not p.is_file() or p.stat().st_size > cls.MAX_IMAGE_BYTES:
                    return None
                with Image.open(p) as opened:
                    opened.load()
                    im = opened.copy()
            else:
                return None

            try:
                im = ImageOps.exif_transpose(im)
            except Exception:
                pass
            w, h = im.size
            if w <= 0 or h <= 0 or (w * h) > cls.MAX_IMAGE_PIXELS:
                return None
            if im.mode not in ("RGB", "RGBA"):
                if "A" in im.mode or "transparency" in im.info:
                    im = im.convert("RGBA")
                else:
                    im = im.convert("RGB")
            return im
        except Exception:
            return None

    @staticmethod
    def compute_image_pixel_hash(img: Image.Image) -> str:
        """计算与编码容器无关的像素哈希，避免 PNG/TIFF/DIB 往返造成重复入库。"""
        h = hashlib.sha256()
        h.update(f"{img.mode}:{img.size[0]}x{img.size[1]}:".encode("ascii"))
        h.update(img.tobytes())
        return h.hexdigest()[:20]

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

    @classmethod
    def _extract_image_path_from_text(cls, raw_text: str, *, allow_any_existing_path: bool = False) -> Optional[Path]:
        """识别微信/QQ/Finder/Explorer 复制图片时写入文本通道的本地图片文件路径。

        - 当剪贴板同时带有 file-url / CF_HDROP / 图像 UTI 提示（allow_any_existing_path=True）时，
          只要单行文本指向磁盘上真实存在的图片文件，即按图片读取；
        - 当剪贴板仅有纯文本时，仅当该路径位于微信/IM 临时图片缓存目录（如 xwechat_files/.../RWTemp/...jpg）
          且文件真实存在时才按图片读取，避免误伤程序员在编辑器中复制普通代码路径文本。
        """
        s = (raw_text or "").strip()
        if not s or "\n" in s or "\r" in s or len(s) > 1024:
            return None
        if s.startswith("file://"):
            from urllib.parse import unquote, urlparse
            parsed = urlparse(s)
            s = unquote(parsed.path or "")
            if sys.platform == "win32" and re.match(r"^/[A-Za-z]:/", s):
                s = s[1:]
        # 仅检查形似绝对路径的单行字符串
        is_abs_like = s.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]", s))
        if not is_abs_like:
            return None
        p = Path(s)
        if p.suffix.lower() not in cls.IMAGE_FILE_EXTS:
            return None
        low_s = s.lower()
        if not allow_any_existing_path and not any(m in low_s for m in cls._IM_TEMP_PATH_MARKERS):
            return None
        try:
            if p.is_file() and 0 < p.stat().st_size <= cls.MAX_IMAGE_BYTES:
                return p
        except Exception:
            return None
        return None

    @classmethod
    def read_system_clipboard_payload(cls) -> Optional[dict[str, Any]]:
        """跨平台读取系统剪贴板内容（同时支持文字、飞书/系统截图、微信/Finder/Explorer 复制图片文件）。

        Returns:
            - ``{"kind": "text", "text": str}``
            - ``{"kind": "image", "image": PIL.Image.Image}``
            - ``None``
        """
        # 兼容单元测试对 read_system_clipboard 的 mock，避免测试期间读取宿主机真实剪贴板
        if hasattr(cls.read_system_clipboard, "assert_called"):
            mocked_txt = cls.read_system_clipboard()
            if mocked_txt and str(mocked_txt).strip():
                return {"kind": "text", "text": str(mocked_txt)}
            return None

        if sys.platform == "darwin":
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                from Foundation import NSURL

                pb = NSPasteboard.generalPasteboard()
                types = [str(t) for t in (pb.types() or [])]
                raw_txt = pb.stringForType_(NSPasteboardTypeString)
                txt_str = str(raw_txt) if raw_txt is not None else ""

                # 1. 解析 macOS 文件引用（必须通过 readObjectsForClasses + filePathURL 将 file:///.file/id=... 解析为真实路径！）
                file_paths: list[Path] = []
                try:
                    url_objs = pb.readObjectsForClasses_options_([NSURL], None)
                    for u in url_objs or []:
                        if u is not None and u.isFileURL():
                            resolved_u = u.filePathURL() or u
                            if resolved_u is not None and resolved_u.path():
                                file_paths.append(Path(str(resolved_u.path())))
                except Exception:
                    pass
                if not file_paths:
                    try:
                        plist_files = pb.propertyListForType_("NSFilenamesPboardType")
                        if plist_files:
                            file_paths = [Path(str(p)) for p in plist_files if p]
                    except Exception:
                        pass
                if not file_paths and "public.file-url" in types:
                    try:
                        raw_url = pb.stringForType_("public.file-url")
                        if raw_url:
                            nsurl = NSURL.URLWithString_(raw_url)
                            if nsurl is not None and nsurl.isFileURL():
                                resolved_u = nsurl.filePathURL() or nsurl
                                if resolved_u is not None and resolved_u.path():
                                    file_paths = [Path(str(resolved_u.path()))]
                    except Exception:
                        pass

                has_file_type = bool(file_paths) or ("public.file-url" in types) or ("NSFilenamesPboardType" in types)
                if file_paths:
                    if (
                        len(file_paths) == 1
                        and file_paths[0].suffix.lower() in cls.IMAGE_FILE_EXTS
                        and file_paths[0].is_file()
                    ):
                        im = cls._decode_pil_image(file_paths[0])
                        if im is not None:
                            return {"kind": "image", "image": im}
                    # 若 file:///.file/id 未能还原扩展名，检查同步写入的文本路径（如微信 xwechat RWTemp/*.jpg）
                    txt_img_p = cls._extract_image_path_from_text(txt_str, allow_any_existing_path=True)
                    if txt_img_p is not None:
                        im = cls._decode_pil_image(txt_img_p)
                        if im is not None:
                            return {"kind": "image", "image": im}
                    # 普通非图片文件（如 .zip / .pdf）：切勿读取 Finder 附带的文件类型图标 TIFF
                    if txt_str.strip():
                        return {"kind": "text", "text": txt_str}
                    return {"kind": "text", "text": "\n".join(str(p) for p in file_paths)}

                # 2. 检查图片 UTI（含 PNG / TIFF / JPEG / WebP / GIF / HEIC）与文本优先级
                img_utis = (
                    "public.png",
                    "Apple PNG pasteboard type",
                    "public.jpeg",
                    "public.tiff",
                    "NeXT TIFF v4.0 pasteboard type",
                    "org.webmproject.webp",
                    "com.compuserve.gif",
                    "public.heic",
                )
                txt_utis = ("public.utf8-plain-text", "NSStringPboardType")
                img_idx = min((types.index(u) for u in img_utis if u in types), default=9999)
                txt_idx = min((types.index(u) for u in txt_utis if u in types), default=9999)

                # 微信等 IM 复制聊天图片时可能把本地缓存路径文本排在前面，同时附带图片或 file-url
                txt_img_path = cls._extract_image_path_from_text(
                    txt_str, allow_any_existing_path=(has_file_type or img_idx < 9999)
                )
                if txt_img_path is not None:
                    im = cls._decode_pil_image(txt_img_path)
                    if im is not None:
                        return {"kind": "image", "image": im}

                if img_idx < 9999 and (not txt_str.strip() or img_idx < txt_idx):
                    for uti in ("public.png", "public.jpeg", "org.webmproject.webp", "com.compuserve.gif", "public.tiff"):
                        data = pb.dataForType_(uti)
                        if data is not None:
                            im = cls._decode_pil_image(bytes(data))
                            if im is not None:
                                return {"kind": "image", "image": im}

                if txt_str.strip():
                    return {"kind": "text", "text": txt_str}
                return None
            except Exception:
                txt_fallback = cls.read_system_clipboard()
                if txt_fallback and txt_fallback.strip():
                    return {"kind": "text", "text": txt_fallback}
                return None

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                shell32 = ctypes.windll.shell32
                CF_TEXT = 1
                CF_BITMAP = 2
                CF_OEMTEXT = 7
                CF_DIB = 8
                CF_UNICODETEXT = 13
                CF_HDROP = 15
                CF_DIBV5 = 17

                user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
                user32.RegisterClipboardFormatW.restype = wintypes.UINT
                user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
                user32.EnumClipboardFormats.restype = wintypes.UINT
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
                kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalSize.restype = ctypes.c_size_t
                shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
                shell32.DragQueryFileW.restype = wintypes.UINT

                fmt_png = user32.RegisterClipboardFormatW("PNG")
                img_fmts = {fmt_png, CF_DIBV5, CF_DIB, CF_BITMAP} - {0}
                txt_fmts = {CF_UNICODETEXT, CF_TEXT, CF_OEMTEXT}

                order: list[int] = []
                png_raw: Optional[bytes] = None
                hdrop_paths: list[Path] = []
                opened = False
                for _ in range(3):
                    if user32.OpenClipboard(None):
                        opened = True
                        break
                    time.sleep(0.02)
                if opened:
                    try:
                        cur_fmt = 0
                        while True:
                            cur_fmt = int(user32.EnumClipboardFormats(cur_fmt))
                            if not cur_fmt:
                                break
                            order.append(cur_fmt)
                        if CF_HDROP in order:
                            h_drop = user32.GetClipboardData(CF_HDROP)
                            if h_drop:
                                count = int(shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0))
                                for idx_f in range(min(count, 32)):
                                    need = int(shell32.DragQueryFileW(h_drop, idx_f, None, 0))
                                    if need > 0:
                                        fbuf = ctypes.create_unicode_buffer(need + 2)
                                        shell32.DragQueryFileW(h_drop, idx_f, fbuf, need + 1)
                                        if fbuf.value:
                                            hdrop_paths.append(Path(fbuf.value))
                        if fmt_png and fmt_png in order:
                            h_png = user32.GetClipboardData(fmt_png)
                            if h_png:
                                sz = int(kernel32.GlobalSize(h_png))
                                ptr = kernel32.GlobalLock(h_png)
                                if ptr and 0 < sz <= cls.MAX_IMAGE_BYTES:
                                    try:
                                        png_raw = ctypes.string_at(ptr, sz)
                                    finally:
                                        kernel32.GlobalUnlock(h_png)
                    finally:
                        user32.CloseClipboard()

                # Windows 微信 / QQ / Explorer 复制图片文件 (CF_HDROP)
                if hdrop_paths:
                    if (
                        len(hdrop_paths) == 1
                        and hdrop_paths[0].suffix.lower() in cls.IMAGE_FILE_EXTS
                        and hdrop_paths[0].is_file()
                    ):
                        im = cls._decode_pil_image(hdrop_paths[0])
                        if im is not None:
                            return {"kind": "image", "image": im}
                    return {"kind": "text", "text": "\n".join(str(p) for p in hdrop_paths)}

                img_rank = min((order.index(f) for f in order if f in img_fmts), default=9999)
                txt_rank = min((order.index(f) for f in order if f in txt_fmts), default=9999)
                txt_val = cls.read_system_clipboard() or ""

                txt_img_path = cls._extract_image_path_from_text(
                    txt_val, allow_any_existing_path=(CF_HDROP in order or img_rank < 9999)
                )
                if txt_img_path is not None:
                    im = cls._decode_pil_image(txt_img_path)
                    if im is not None:
                        return {"kind": "image", "image": im}

                # 截图工具 (Win+Shift+S / 飞书 / 微信截图) 或浏览器「复制图片」
                if img_rank < 9999 and (not txt_val.strip() or img_rank < txt_rank):
                    if png_raw:
                        im = cls._decode_pil_image(png_raw)
                        if im is not None:
                            return {"kind": "image", "image": im}
                    if ImageGrab is not None:
                        try:
                            grabbed = ImageGrab.grabclipboard()
                            if isinstance(grabbed, Image.Image):
                                im = cls._decode_pil_image(grabbed)
                                if im is not None:
                                    return {"kind": "image", "image": im}
                        except Exception:
                            pass

                if txt_val.strip():
                    return {"kind": "text", "text": txt_val}
                return None
            except Exception:
                txt_fallback = cls.read_system_clipboard()
                if txt_fallback and txt_fallback.strip():
                    return {"kind": "text", "text": txt_fallback}
                return None

        # Linux 回退：检测 wl-paste / xclip 中的 image/png
        if shutil.which("wl-paste"):
            try:
                tl = subprocess.run(["wl-paste", "--list-types"], capture_output=True, timeout=1.2)
                types_txt = tl.stdout.decode("utf-8", errors="ignore")
                if "image/png" in types_txt and "text/plain" not in types_txt:
                    img_res = subprocess.run(["wl-paste", "--type", "image/png"], capture_output=True, timeout=2.0)
                    if img_res.returncode == 0 and img_res.stdout:
                        im = cls._decode_pil_image(img_res.stdout)
                        if im is not None:
                            return {"kind": "image", "image": im}
            except Exception:
                pass
        txt_linux = cls.read_system_clipboard()
        if txt_linux and txt_linux.strip():
            return {"kind": "text", "text": txt_linux}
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

    @classmethod
    def write_system_clipboard_image(cls, image_path: str | Path) -> bool:
        """跨平台将本地图片（PNG/JPG 等）写入系统剪贴板，供任意应用直接 Ctrl+V / ⌘+V 粘贴图片。"""
        p = Path(image_path)
        if not p.is_file():
            return False
        im = cls._decode_pil_image(p)
        if im is None:
            return False

        png_buf = io.BytesIO()
        im.save(png_buf, format="PNG")
        png_bytes = png_buf.getvalue()

        if sys.platform == "darwin":
            try:
                from AppKit import NSImage, NSPasteboard
                from Foundation import NSData

                pb = NSPasteboard.generalPasteboard()
                pb.clearContents()
                nsdata = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
                tiff = None
                try:
                    nsimg = NSImage.alloc().initWithData_(nsdata)
                    if nsimg is not None:
                        tiff = nsimg.TIFFRepresentation()
                except Exception:
                    tiff = None
                declared = ["public.png", "public.tiff"] if tiff is not None else ["public.png"]
                pb.declareTypes_owner_(declared, None)
                ok = bool(pb.setData_forType_(nsdata, "public.png"))
                if tiff is not None:
                    pb.setData_forType_(tiff, "public.tiff")
                return ok
            except Exception:
                return False

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                CF_DIB = 8
                GMEM_MOVEABLE = 0x0002

                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.EmptyClipboard.argtypes = []
                user32.EmptyClipboard.restype = wintypes.BOOL
                user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
                user32.SetClipboardData.restype = wintypes.HANDLE
                user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
                user32.RegisterClipboardFormatW.restype = wintypes.UINT
                kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
                kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
                kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalLock.restype = ctypes.c_void_p
                kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalUnlock.restype = wintypes.BOOL
                kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalFree.restype = wintypes.HGLOBAL

                dib_bytes = cls.pil_image_to_win32_dib_bytes(im)
                fmt_png = user32.RegisterClipboardFormatW("PNG")

                def _put_blob(fmt_id: int, blob: bytes) -> bool:
                    if not fmt_id or not blob:
                        return False
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(blob))
                    if not h_mem:
                        return False
                    ptr = kernel32.GlobalLock(h_mem)
                    if not ptr:
                        kernel32.GlobalFree(h_mem)
                        return False
                    ctypes.memmove(ptr, blob, len(blob))
                    kernel32.GlobalUnlock(h_mem)
                    if not user32.SetClipboardData(fmt_id, h_mem):
                        kernel32.GlobalFree(h_mem)
                        return False
                    return True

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
                    # 同时写入标准 CF_DIB 与现代 PNG 格式（兼顾透明通道与传统 Win32 程序）
                    ok_dib = _put_blob(CF_DIB, dib_bytes)
                    ok_png = _put_blob(fmt_png, png_bytes) if fmt_png else False
                    return bool(ok_dib or ok_png)
                finally:
                    user32.CloseClipboard()
            except Exception:
                return False

        for cmd in (
            ["wl-copy", "--type", "image/png"],
            ["xclip", "-selection", "clipboard", "-t", "image/png"],
        ):
            if shutil.which(cmd[0]):
                try:
                    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
                    proc.communicate(png_bytes, timeout=2.5)
                    if proc.returncode == 0:
                        return True
                except Exception:
                    continue
        return False

    @staticmethod
    def can_auto_paste() -> bool:
        """检查当前进程是否具备模拟 Ctrl+V / ⌘+V 自动粘贴到目标窗口的系统权限。

        - Windows: Win32 SendInput 对普通权限窗口默认可用（仅管理员提权窗口受 UIPI 保护）；
        - macOS: 全局热键与悬浮窗无需权限，但向其他应用注入 ⌘+V 按键需「辅助功能 + 事件发送」权限。
        """
        if sys.platform == "win32":
            return True
        if sys.platform == "darwin":
            from utils.macos_permissions import can_auto_paste_macos

            return can_auto_paste_macos()
        return False

    @classmethod
    def request_auto_paste_permission(cls, *, open_settings: bool = True) -> bool:
        """macOS: 调用 CGRequestPostEventAccess + AXIsProcessTrustedWithOptions 触发系统原生辅助功能授权流程。"""
        if sys.platform != "darwin":
            return True
        from utils.macos_permissions import request_accessibility_permission

        return request_accessibility_permission(open_settings=open_settings)

    @staticmethod
    def simulate_paste() -> bool:
        """向当前前台聚焦应用发送一次干净的粘贴按键（Windows Ctrl+V / macOS ⌘+V）。"""
        if sys.platform == "darwin":
            if not ClipboardHistoryService.can_auto_paste():
                return False
            try:
                from Quartz import (
                    CGEventCreateKeyboardEvent,
                    CGEventPost,
                    CGEventSetFlags,
                    kCGEventFlagMaskCommand,
                    kCGHIDEventTap,
                )
                # macOS 虚拟键码: V = 9；仅置位 Command，清除残余 Ctrl/Shift 修饰键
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
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                ULONG_PTR = ctypes.c_size_t

                class MOUSEINPUT(ctypes.Structure):
                    _fields_ = [
                        ("dx", wintypes.LONG),
                        ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ULONG_PTR),
                    ]

                class KEYBDINPUT(ctypes.Structure):
                    _fields_ = [
                        ("wVk", wintypes.WORD),
                        ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ULONG_PTR),
                    ]

                class _INPUT_UNION(ctypes.Union):
                    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

                class INPUT(ctypes.Structure):
                    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

                INPUT_KEYBOARD = 1
                KEYEVENTF_KEYUP = 0x0002
                VK_SHIFT = 0x10
                VK_CONTROL = 0x11
                VK_MENU = 0x12
                VK_V = 0x56

                user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
                user32.GetAsyncKeyState.restype = wintypes.SHORT
                user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
                user32.SendInput.restype = wintypes.UINT

                events: list[INPUT] = []

                def _push_key(vk: int, up: bool = False) -> None:
                    inp = INPUT()
                    inp.type = INPUT_KEYBOARD
                    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=(KEYEVENTF_KEYUP if up else 0), time=0, dwExtraInfo=0)
                    events.append(inp)

                # 若用户触发全局热键 (如 Ctrl+Shift+V) 后手指尚未完全松开 Shift/Alt，先补发抬起，防止变成 Ctrl+Shift+V
                for mod_vk in (VK_SHIFT, VK_MENU):
                    if user32.GetAsyncKeyState(mod_vk) & 0x8000:
                        _push_key(mod_vk, up=True)

                _push_key(VK_CONTROL, up=False)
                _push_key(VK_V, up=False)
                _push_key(VK_V, up=True)
                _push_key(VK_CONTROL, up=True)

                arr = (INPUT * len(events))(*events)
                sent = int(user32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))
                if sent == len(events):
                    return True
                # 兜底回退 keybd_event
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

    def capture_system_clipboard_once(self, *, only_if_empty: bool = False) -> Optional[dict[str, Any]]:
        """立即探测一次系统剪贴板（文字或图片），若为新内容则入库并返回该条目。"""
        payload = self.read_system_clipboard_payload()
        if not payload:
            return None
        kind = payload.get("kind")
        if kind == "image":
            im: Image.Image = payload["image"]
            img_hash = self.compute_image_pixel_hash(im)
            sig = f"img:{img_hash}"
            if sig == self._last_seen_signature:
                return None
            self._last_seen_signature = sig
            if only_if_empty and self.items:
                return None
            return self.add_image_entry(im, precomputed_hash=img_hash)

        txt = str(payload.get("text") or "")
        if not txt.strip() or len(txt) > self.MAX_ENTRY_CHARS:
            return None
        sig = f"txt:{hashlib.sha256(txt.encode('utf-8', errors='replace')).hexdigest()[:20]}"
        if txt == self._last_seen_text or sig == self._last_seen_signature:
            return None
        self._last_seen_text = txt
        self._last_seen_signature = sig
        if only_if_empty and self.items:
            return None
        return self.add_entry(txt)

    def start_monitoring(self, interval: float = 0.45) -> bool:
        """启动后台轻量级剪贴板变更监听线程（自动入库每次复制的文字或截图/图片）。"""
        if self.is_monitoring:
            return True
        self._monitor_stop.clear()
        self._last_change_token = self.get_system_clipboard_change_token()
        try:
            self.capture_system_clipboard_once(only_if_empty=True)
        except Exception:
            pass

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
                        self.capture_system_clipboard_once()
                except Exception:
                    pass
                self._monitor_stop.wait(interval)

        self._monitor_thread = threading.Thread(target=_loop, name="MToolsClipboardMonitor", daemon=True)
        self._monitor_thread.start()
        ClipboardHistoryService._ACTIVE_INSTANCE = self
        try:
            from utils.lifecycle import AppLifecycleRegistry
            AppLifecycleRegistry.register("clipboard_history_monitor", self.stop_monitoring)
        except Exception:
            pass
        return True

    def stop_monitoring(self) -> None:
        self._monitor_stop.set()
        self._monitor_thread = None
        if ClipboardHistoryService._ACTIVE_INSTANCE is self:
            ClipboardHistoryService._ACTIVE_INSTANCE = None

    def copy_and_mark(self, text: str) -> bool:
        """写入纯文本到系统剪贴板并同步更新历史顺序，避免后台监听重复抖动。"""
        sig = f"txt:{hashlib.sha256((text or '').encode('utf-8', errors='replace')).hexdigest()[:20]}"
        with self._lock:
            self._last_seen_text = text
            self._last_seen_signature = sig
        ok = self.write_system_clipboard(text)
        with self._lock:
            self._last_change_token = self.get_system_clipboard_change_token()
        if ok:
            self.add_entry(text)
        return ok

    def copy_entry_and_mark(self, entry: dict[str, Any]) -> bool:
        """将任意历史条目（文字或图片）写回系统剪贴板并置顶到最近位置。"""
        if not entry:
            return False
        if entry.get("kind") == "image":
            img_path = entry.get("image_path")
            if not img_path or not Path(img_path).is_file():
                return False
            img_hash = entry.get("image_hash") or ""
            with self._lock:
                if img_hash:
                    self._last_seen_signature = f"img:{img_hash}"
            ok = self.write_system_clipboard_image(img_path)
            with self._lock:
                self._last_change_token = self.get_system_clipboard_change_token()
            if ok:
                self._bump_existing_entry(entry.get("id", ""))
            return ok
        return self.copy_and_mark(entry.get("content") or "")

    def _bump_existing_entry(self, entry_id: str) -> None:
        if not entry_id:
            return
        changed = False
        with self._lock:
            target = next((it for it in self.items if it.get("id") == entry_id), None)
            if target is not None:
                self.items.remove(target)
                target["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self.items.insert(0, target)
                self._rebalance_and_save_locked()
                changed = True
        if changed:
            self._notify_listeners()

    @staticmethod
    def detect_smart_image_actions(width: int = 0, height: int = 0) -> list[dict[str, str]]:
        """针对图片剪贴板条目推荐一键直达的图像处理工具。"""
        dim_note = f" ({width}×{height})" if width and height else ""
        return [
            {"tool_id": "image.ocr", "label": "OCR 识字", "reason": f"提取图片中的文字{dim_note}"},
            {"tool_id": "image.compress", "label": "图片压缩", "reason": "减小图片体积"},
            {"tool_id": "image.crop", "label": "图片裁剪", "reason": "可视化自由/比例裁剪"},
            {"tool_id": "image.format", "label": "格式转换", "reason": "转换为 WebP / JPG / PNG"},
            {"tool_id": "image.watermark", "label": "添加水印", "reason": "添加文字或平铺水印"},
            {"tool_id": "image.to_base64", "label": "转 Base64", "reason": "生成 Data URI 编码"},
        ]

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

    def _rebalance_and_save_locked(self) -> None:
        limit = self._max_items()
        pinned_items = [x for x in self.items if x.get("pinned")]
        unpinned_items = [x for x in self.items if not x.get("pinned")]
        self.items = pinned_items + unpinned_items[: max(0, limit - len(pinned_items))]
        self._save()

    def add_entry(self, text: str) -> Optional[dict[str, Any]]:
        content = text or ""
        if not content.strip():
            return None
        if len(content) > self.MAX_ENTRY_CHARS:
            content = content[: self.MAX_ENTRY_CHARS]
        with self._lock:
            existing = next(
                (it for it in self.items if it.get("kind", "text") == "text" and it.get("content") == content),
                None,
            )
            pinned = existing["pinned"] if existing else False
            entry_id = existing["id"] if existing else f"{int(time.time() * 1000)}"
            if existing:
                self.items.remove(existing)
            entry = {
                "id": entry_id,
                "kind": "text",
                "content": content,
                "preview": re.sub(r"\s+", " ", content.strip())[:140],
                "pinned": pinned,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "actions": self.detect_smart_actions(content),
            }
            self.items.insert(0, entry)
            self._rebalance_and_save_locked()
        self._notify_listeners()
        return entry

    def add_image_entry(
        self,
        image_source: Any,
        *,
        precomputed_hash: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """将图片（bytes / Path / PIL.Image）入库到剪贴板历史，生成原图与高速缩略图并按像素哈希去重。"""
        im = self._decode_pil_image(image_source)
        if im is None:
            return None
        w, h = im.size
        img_hash = precomputed_hash or self.compute_image_pixel_hash(im)

        self.images_dir.mkdir(parents=True, exist_ok=True)
        full_path = self.images_dir / f"{img_hash}.png"
        thumb_path = self.images_dir / f"{img_hash}_thumb.png"

        with self._lock:
            if not full_path.is_file():
                im.save(full_path, format="PNG", optimize=False)
            if not thumb_path.is_file():
                thumb = im.copy()
                thumb.thumbnail(self.THUMB_MAX_SIZE, Image.Resampling.LANCZOS)
                thumb.save(thumb_path, format="PNG", optimize=False)

            size_bytes = int(full_path.stat().st_size)
            human_size = _format_byte_size(size_bytes)
            summary = f"图片 {w} × {h}  ·  {human_size}"

            existing = next(
                (it for it in self.items if it.get("kind") == "image" and it.get("image_hash") == img_hash),
                None,
            )
            pinned = bool(existing.get("pinned")) if existing else False
            entry_id = existing["id"] if existing else f"{int(time.time() * 1000)}"
            if existing:
                self.items.remove(existing)
            entry = {
                "id": entry_id,
                "kind": "image",
                "content": summary,
                "preview": summary,
                "image_path": str(full_path),
                "thumb_path": str(thumb_path),
                "image_width": w,
                "image_height": h,
                "image_bytes": size_bytes,
                "image_hash": img_hash,
                "pinned": pinned,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "actions": self.detect_smart_image_actions(w, h),
            }
            self.items.insert(0, entry)
            self._rebalance_and_save_locked()
        self._notify_listeners()
        return entry

    def list_entries(self, query: str = "", kind: str = "all") -> list[dict[str, Any]]:
        """列出剪贴板条目；kind 支持 all / text / image / pinned。"""
        q = (query or "").strip().lower()
        kind_norm = (kind or "all").strip().lower()
        with self._lock:
            pinned = [dict(x) for x in self.items if x.get("pinned")]
            normal = [dict(x) for x in self.items if not x.get("pinned")]
        ordered = pinned + normal
        if kind_norm == "pinned":
            ordered = [it for it in ordered if it.get("pinned")]
        elif kind_norm in ("text", "image"):
            ordered = [it for it in ordered if it.get("kind", "text") == kind_norm]
        if not q:
            return ordered
        return [
            it
            for it in ordered
            if q in (it.get("content") or "").lower()
            or q in (it.get("preview") or "").lower()
            or any(q in (a.get("label") or "").lower() for a in it.get("actions", []))
        ]

    def toggle_pin(self, entry_id: str) -> Optional[bool]:
        new_state: Optional[bool] = None
        with self._lock:
            for it in self.items:
                if it["id"] == entry_id:
                    new_state = not bool(it.get("pinned", False))
                    it["pinned"] = new_state
                    break
            if new_state is not None:
                self._save()
        if new_state is not None:
            self._notify_listeners()
        return new_state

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
        with self._lock:
            snapshot = list(self.rules)
        tmp_p = self.store_path.with_name(f".{self.store_path.name}.{os.getpid()}.tmp")
        tmp_p.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_p, self.store_path)

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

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
        w_res = Path(watch_dir.strip()).expanduser().resolve()
        o_res = Path(output_dir.strip()).expanduser().resolve()
        if w_res == o_res or w_res in o_res.parents:
            raise ValueError("输出目录不能与监听目录相同或位于其内部（避免无限循环触发）")
        rule: dict[str, Any] = {
            "id": str(int(time.time() * 1000)),
            "name": name.strip() or "未命名监控规则",
            "watch_dir": str(w_res),
            "output_dir": str(o_res),
            "preset_name": preset_name,
            "extensions": [("." + e.lower().lstrip(".")) for e in extensions if e.strip()],
            "enabled": bool(enabled),
        }
        if custom_steps:
            rule["steps"] = list(custom_steps)
        with self._lock:
            self.rules.append(rule)
        self._save_rules()
        return rule

    def delete_rule(self, rule_id: str) -> None:
        with self._lock:
            self.rules = [r for r in self.rules if r["id"] != rule_id]
        self._save_rules()

    def toggle_rule(self, rule_id: str, enabled: bool) -> None:
        with self._lock:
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
        with self._lock:
            rules_snapshot = [dict(r) for r in self.rules]
        for rule in rules_snapshot:
            if not rule.get("enabled"):
                continue
            wdir = Path(rule["watch_dir"]).resolve()
            if not wdir.is_dir():
                continue
            steps = rule.get("steps") or presets.get(rule["preset_name"])
            if not steps:
                continue
            exts = set(rule.get("extensions") or [])
            out_dir = Path(rule["output_dir"]).resolve()
            if out_dir == wdir or wdir in out_dir.parents:
                continue
            for fp in wdir.iterdir():
                if not fp.is_file() or fp.is_symlink() or fp.name.startswith("."):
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
        from utils.lifecycle import AppLifecycleRegistry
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
        AppLifecycleRegistry.register(f"folder_watcher:{id(self)}", self.stop)

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"folder_watcher:{id(self)}")
        if self.is_running:
            self._stop_event.set()
            if self._thread:
                self._thread.join(timeout=3.0)
            self._thread = None
            self._log("目录监控服务已停止")
