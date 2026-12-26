# -*- coding: utf-8 -*-
"""全局热键服务模块。

在应用启动时注册全局热键，支持 OCR 截图识别和屏幕录制功能。
"""

import gc
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional

from utils import logger

# 跨平台图像处理模块
try:
    from PIL import Image, ImageGrab
except ImportError:
    Image = None
    ImageGrab = None
try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

# Windows 专用模块（条件导入）
if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes, POINTER
else:
    ctypes = None
    wintypes = None
    POINTER = None


class GlobalHotkeyService:
    """全局热键服务类。
    
    管理应用级别的全局热键注册和响应。
    """
    
    # Windows 虚拟键码映射
    VK_CODES = {
        "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
        "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
        "A": 0x41, "B": 0x42, "C": 0x43, "D": 0x44, "E": 0x45, "F": 0x46,
        "G": 0x47, "H": 0x48, "I": 0x49, "J": 0x4A, "K": 0x4B, "L": 0x4C,
        "M": 0x4D, "N": 0x4E, "O": 0x4F, "P": 0x50, "Q": 0x51, "R": 0x52,
        "S": 0x53, "T": 0x54, "U": 0x55, "V": 0x56, "W": 0x57, "X": 0x58,
        "Y": 0x59, "Z": 0x5A,
        "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
        "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    }
    
    # 热键 ID
    HOTKEY_OCR = 1001
    HOTKEY_SCREEN_RECORD = 1002
    HOTKEY_OCR_TRANSLATE = 1003
    HOTKEY_CLIPBOARD = 1004
    HOTKEY_NOTEPAD = 1005
    
    def __init__(self, config_service, page=None, clipboard_service=None, notepad_service=None):
        """初始化全局热键服务。
        
        Args:
            config_service: 配置服务实例
            page: Flet 页面对象（用于 UI 回调）
            clipboard_service: 共享的剪贴板历史服务实例（可选）
            notepad_service: 共享的随手记事本服务实例（可选）
        """
        self.config_service = config_service
        self._page = page
        self.clipboard_service = clipboard_service
        self.notepad_service = notepad_service
        
        self._hotkey_thread: Optional[threading.Thread] = None
        self._hotkey_stop_event: Optional[threading.Event] = None
        self._hotkey_thread_id: Optional[int] = None
        self._mac_helper_proc = None
        self._mac_embedded_registry = None
        
        # 回调函数
        self._callbacks: Dict[int, Callable] = {}
        
        # OCR 区域选择锁、录屏锁、剪贴板浮窗锁与记事本浮窗锁，防止同时运行多个
        self._ocr_lock = threading.Lock()
        self._screen_record_lock = threading.Lock()
        self._clipboard_popup_lock = threading.Lock()
        self._notepad_popup_lock = threading.Lock()
        self._last_paste_perm_warn_ts: float = 0.0

    @property
    def is_running(self) -> bool:
        """当前系统级全局热键监听是否已激活。"""
        if self._mac_embedded_registry is not None:
            return True
        return bool(self._hotkey_thread and self._hotkey_thread.is_alive())
    
    def set_page(self, page) -> None:
        """设置页面对象。"""
        self._page = page
    
    def set_callback(self, hotkey_id: int, callback: Callable) -> None:
        """设置热键回调函数。"""
        self._callbacks[hotkey_id] = callback
    
    
    def _get_hotkey_display(self, config: dict) -> str:
        """获取快捷键显示文本（macOS 使用符号）。"""
        is_mac = sys.platform == 'darwin'
        parts = []
        if config.get("ctrl"):
            parts.append("⌃" if is_mac else "Ctrl")
        if config.get("alt"):
            parts.append("⌥" if is_mac else "Alt")
        if config.get("shift"):
            parts.append("⇧" if is_mac else "Shift")
        parts.append(config.get("key", ""))
        return "+".join(parts) if parts else "未设置"
    
    # ── macOS 辅助功能权限检查 ──────────────────────────────────
    @staticmethod
    def _check_accessibility_permission() -> bool:
        """检查 macOS 辅助功能 / 自动粘贴事件发送权限。"""
        from utils.macos_permissions import can_auto_paste_macos

        return can_auto_paste_macos()

    @staticmethod
    def _prompt_accessibility_settings() -> None:
        """触发 macOS 辅助功能权限请求并打开系统设置页。"""
        from utils.macos_permissions import request_accessibility_permission

        request_accessibility_permission(open_settings=True)
    
    # macOS 虚拟键码映射（与 Windows VK_CODES 对应）
    _MAC_KEY_CODES = {
        "A": 0, "S": 1, "D": 2, "F": 3, "H": 4, "G": 5, "Z": 6, "X": 7,
        "C": 8, "V": 9, "B": 11, "Q": 12, "W": 13, "E": 14, "R": 15,
        "Y": 16, "T": 17, "U": 32, "I": 34, "O": 31, "P": 35,
        "J": 38, "K": 40, "L": 37, "N": 45, "M": 46,
        "1": 18, "2": 19, "3": 20, "4": 21, "5": 23,
        "6": 22, "7": 26, "8": 28, "9": 25, "0": 29,
        "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97,
        "F7": 98, "F8": 100, "F9": 101, "F10": 109, "F11": 103, "F12": 111,
    }

    def start(self) -> bool:
        """启动全局热键监听。
        
        Returns:
            是否成功启动
        """
        if sys.platform not in ('win32', 'darwin'):
            logger.info("全局热键仅支持 Windows / macOS 系统")
            return False
        
        # 检查是否有任何功能启用
        ocr_enabled = self.config_service.get_config_value("ocr_hotkey_enabled", True)
        record_enabled = self.config_service.get_config_value("screen_record_hotkey_enabled", True)
        ocr_translate_enabled = self.config_service.get_config_value("ocr_translate_hotkey_enabled", True)
        clipboard_enabled = self.config_service.get_config_value("clipboard_hotkey_enabled", True)
        notepad_enabled = self.config_service.get_config_value("notepad_hotkey_enabled", True)
        
        if (
            not ocr_enabled
            and not record_enabled
            and not ocr_translate_enabled
            and not clipboard_enabled
            and not notepad_enabled
        ):
            logger.info("所有全局热键功能已禁用")
            return False
        
        if self.is_running:
            return True
        
        # 加载快捷键配置
        ocr_config = self.config_service.get_config_value("ocr_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "Q"
        })
        record_config = self.config_service.get_config_value("screen_record_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "C"
        })
        ocr_translate_config = self.config_service.get_config_value("ocr_translate_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "T"
        })
        clipboard_config = self.config_service.get_config_value("clipboard_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "V"
        })
        notepad_config = self.config_service.get_config_value("notepad_hotkey", {
            "ctrl": True, "shift": True, "alt": False, "key": "N"
        })
        
        self._hotkey_stop_event = threading.Event()
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register("global_hotkey_service", self.stop)
        
        if sys.platform == 'darwin':
            return self._start_macos(
                ocr_enabled, record_enabled, ocr_config, record_config,
                ocr_translate_enabled, ocr_translate_config,
                clipboard_enabled, clipboard_config,
                notepad_enabled, notepad_config,
            )
        else:
            return self._start_win32(
                ocr_enabled, record_enabled, ocr_config, record_config,
                ocr_translate_enabled, ocr_translate_config,
                clipboard_enabled, clipboard_config,
                notepad_enabled, notepad_config,
            )
    
    # ── Windows 热键启动（64 位安全 Win32 RegisterHotKey） ─────────
    def _start_win32(
        self,
        ocr_enabled,
        record_enabled,
        ocr_config,
        record_config,
        ocr_translate_enabled=False,
        ocr_translate_config=None,
        clipboard_enabled=False,
        clipboard_config=None,
        notepad_enabled=False,
        notepad_config=None,
    ) -> bool:
        """Windows 平台系统级全局热键启动（无需管理员权限，任意前台应用中均可触发）。"""
        ready_evt = threading.Event()
        reg_ok_box = [False]

        def hotkey_loop():
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t

            user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            user32.RegisterHotKey.restype = wintypes.BOOL
            user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.UnregisterHotKey.restype = wintypes.BOOL
            user32.PeekMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
            ]
            user32.PeekMessageW.restype = wintypes.BOOL
            user32.GetMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
            ]
            user32.GetMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.TranslateMessage.restype = wintypes.BOOL
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
            user32.AllowSetForegroundWindow.restype = wintypes.BOOL
            kernel32.GetCurrentThreadId.argtypes = []
            kernel32.GetCurrentThreadId.restype = wintypes.DWORD

            WM_HOTKEY = 0x0312
            MOD_ALT = 0x0001
            MOD_CTRL = 0x0002
            MOD_SHIFT = 0x0004
            MOD_WIN = 0x0008
            MOD_NOREPEAT = 0x4000

            msg = wintypes.MSG()
            try:
                user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            except Exception:
                pass

            self._hotkey_thread_id = int(kernel32.GetCurrentThreadId())
            registered: list[int] = []

            def _reg_one(enabled: bool, cfg: Optional[dict], hid: int, label: str, default_key: str) -> None:
                if not enabled or not cfg:
                    return
                mods = MOD_NOREPEAT
                if cfg.get("ctrl"):
                    mods |= MOD_CTRL
                if cfg.get("alt"):
                    mods |= MOD_ALT
                if cfg.get("shift"):
                    mods |= MOD_SHIFT
                if cfg.get("win") or cfg.get("cmd"):
                    mods |= MOD_WIN
                key_str = str(cfg.get("key") or default_key).upper()
                vk = self.VK_CODES.get(key_str)
                if vk is None:
                    logger.warning(f"全局热键未知按键: {label} ({key_str})")
                    return
                if user32.RegisterHotKey(None, hid, mods, vk):
                    registered.append(hid)
                    logger.info(f"全局热键已注册 (Win32): {label} ({self._get_hotkey_display(cfg)})")
                else:
                    logger.warning(f"全局热键注册失败（可能被其它程序占用）: {label} ({self._get_hotkey_display(cfg)})")

            _reg_one(bool(ocr_enabled), ocr_config, self.HOTKEY_OCR, "OCR 截图识别", "Q")
            _reg_one(bool(record_enabled), record_config, self.HOTKEY_SCREEN_RECORD, "屏幕录制", "C")
            _reg_one(bool(ocr_translate_enabled), ocr_translate_config, self.HOTKEY_OCR_TRANSLATE, "OCR 截图翻译", "T")
            _reg_one(bool(clipboard_enabled), clipboard_config, self.HOTKEY_CLIPBOARD, "剪贴板历史", "V")
            _reg_one(bool(notepad_enabled), notepad_config, self.HOTKEY_NOTEPAD, "随手记事本", "N")

            reg_ok_box[0] = bool(registered)
            ready_evt.set()

            if not registered:
                self._hotkey_thread_id = None
                return

            try:
                while not (self._hotkey_stop_event and self._hotkey_stop_event.is_set()):
                    ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if ret == 0:  # WM_QUIT
                        break
                    if ret == -1:
                        continue

                    if msg.message == WM_HOTKEY:
                        hotkey_id = int(msg.wParam)
                        logger.debug(f"收到 Win32 热键消息: hotkey_id={hotkey_id}")
                        try:
                            # 传递 WM_HOTKEY 获得的前台激活许可，确保随后浮窗线程 SetForegroundWindow 稳定生效
                            user32.AllowSetForegroundWindow(0xFFFFFFFF)
                        except Exception:
                            pass
                        threading.Thread(
                            target=self._safe_dispatch_hotkey, args=(hotkey_id,), daemon=True
                        ).start()

                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                for hk_id in registered:
                    try:
                        user32.UnregisterHotKey(None, hk_id)
                    except Exception:
                        pass
                logger.info("全局热键已注销")
                self._hotkey_thread_id = None

        self._hotkey_thread = threading.Thread(target=hotkey_loop, name="MToolsWin32Hotkeys", daemon=True)
        self._hotkey_thread.start()
        ready_evt.wait(timeout=2.0)
        return reg_ok_box[0]

    def _safe_dispatch_hotkey(self, hotkey_id: int) -> None:
        try:
            self._handle_hotkey(hotkey_id)
        except Exception as ex:
            logger.error(f"热键处理异常: {ex}", exc_info=True)
    
    # ── macOS 热键启动（Carbon RegisterEventHotKey，免辅助功能权限） ──
    def _start_macos(
        self,
        ocr_enabled,
        record_enabled,
        ocr_config,
        record_config,
        ocr_translate_enabled=False,
        ocr_translate_config=None,
        clipboard_enabled=False,
        clipboard_config=None,
        notepad_enabled=False,
        notepad_config=None,
    ) -> bool:
        """macOS 平台使用 Carbon HIToolbox RegisterEventHotKey 注册系统级全局热键（无需辅助功能权限）。"""
        import json
        import os
        import subprocess
        from utils.macos_hotkey_helper import CarbonHotkeyRegistry, carbon_modifiers_from_config

        specs = []
        items = [
            (ocr_enabled, ocr_config, self.HOTKEY_OCR, "OCR 截图识别", "Q"),
            (record_enabled, record_config, self.HOTKEY_SCREEN_RECORD, "屏幕录制", "C"),
            (ocr_translate_enabled, ocr_translate_config, self.HOTKEY_OCR_TRANSLATE, "OCR 截图翻译", "T"),
            (clipboard_enabled, clipboard_config, self.HOTKEY_CLIPBOARD, "剪贴板历史", "V"),
            (notepad_enabled, notepad_config, self.HOTKEY_NOTEPAD, "随手记事本", "N"),
        ]
        label_by_id: Dict[int, str] = {}
        for enabled, cfg, hid, title, default_key in items:
            if not enabled or not cfg:
                continue
            kc = self._MAC_KEY_CODES.get(str(cfg.get("key", default_key)).upper())
            mods = carbon_modifiers_from_config(cfg)
            if kc is not None and mods:
                specs.append({"id": hid, "keycode": kc, "modifiers": mods})
                label_by_id[hid] = f"{title} ({self._get_hotkey_display(cfg)})"

        if not specs:
            logger.warning("没有可注册的 macOS 热键")
            return False

        # 形态 A：打包 .app 模式下 Cocoa NSApplication 已在主线程运行，直接在主队列注册 Carbon 热键
        try:
            from AppKit import NSApplication
            from Foundation import NSOperationQueue

            app = NSApplication.sharedApplication()
            if app is not None and app.isRunning():
                done = threading.Event()
                reg_ids: list[int] = []
                registry = CarbonHotkeyRegistry(
                    on_hotkey=lambda hid: threading.Thread(
                        target=self._handle_hotkey, args=(hid,), daemon=True
                    ).start()
                )

                def _reg_on_main():
                    try:
                        reg_ids.extend(registry.register_all(specs))
                    finally:
                        done.set()

                NSOperationQueue.mainQueue().addOperationWithBlock_(_reg_on_main)
                done.wait(timeout=3.0)
                if reg_ids:
                    self._mac_embedded_registry = registry
                    for hid in reg_ids:
                        logger.info(f"全局热键已注册 (Carbon): {label_by_id.get(hid, hid)}")
                    return True
                registry.close()
        except Exception as ex:
            logger.debug(f"macOS 进程内 Carbon 热键检测跳过，切换至独立守护子进程: {ex}")

        # 形态 B：源码/开发模式主进程运行 Python asyncio，拉起无 Dock 图标的轻量 Carbon 守护子进程
        src_dir = str(Path(__file__).resolve().parent.parent)
        env = os.environ.copy()
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else src_dir

        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "utils.macos_hotkey_helper"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                env=env,
            )
        except Exception as ex:
            logger.error(f"启动 macOS Carbon 热键守护子进程失败: {ex}")
            return False

        self._mac_helper_proc = proc
        self._hotkey_stop_event = threading.Event()
        ready_evt = threading.Event()
        reg_ok_box = [False]

        def _reader_loop() -> None:
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if self._hotkey_stop_event and self._hotkey_stop_event.is_set():
                        break
                    s = raw_line.strip()
                    if not s:
                        continue
                    try:
                        msg = json.loads(s)
                    except Exception:
                        continue
                    ev = msg.get("event")
                    if ev == "ready":
                        try:
                            if proc.stdin:
                                proc.stdin.write(
                                    json.dumps({"action": "register", "hotkeys": specs}) + "\n"
                                )
                                proc.stdin.flush()
                        except Exception:
                            ready_evt.set()
                            break
                    elif ev == "registered":
                        ids = msg.get("ids") or []
                        reg_ok_box[0] = bool(ids)
                        for hid in ids:
                            logger.info(f"全局热键已注册 (Carbon): {label_by_id.get(int(hid), hid)}")
                        ready_evt.set()
                    elif ev == "hotkey":
                        hid = int(msg.get("id", 0))
                        if hid:
                            threading.Thread(
                                target=self._handle_hotkey, args=(hid,), daemon=True
                            ).start()
            except Exception as ex:
                logger.debug(f"macOS 热键守护读取结束: {ex}")
            finally:
                ready_evt.set()

        self._hotkey_thread = threading.Thread(
            target=_reader_loop, name="MToolsMacCarbonHotkeys", daemon=True
        )
        self._hotkey_thread.start()
        ready_evt.wait(timeout=3.0)

        if not reg_ok_box[0]:
            logger.warning("macOS Carbon 全局热键未能注册（可能快捷键被其它软件占用）")
        else:
            logger.info("macOS 系统级全局热键监听已就绪 (Carbon HIToolbox, 免辅助功能权限)")
        return reg_ok_box[0]
    
    def stop(self) -> None:
        """停止全局热键监听。"""
        if sys.platform == 'darwin':
            try:
                from utils.macos_permission_helper import dismiss_macos_permission_helper
                dismiss_macos_permission_helper()
            except Exception:
                pass
            if self._hotkey_stop_event:
                self._hotkey_stop_event.set()
            if self._mac_embedded_registry is not None:
                reg = self._mac_embedded_registry
                self._mac_embedded_registry = None
                try:
                    from Foundation import NSOperationQueue
                    NSOperationQueue.mainQueue().addOperationWithBlock_(reg.close)
                except Exception:
                    try:
                        reg.close()
                    except Exception:
                        pass
            proc = self._mac_helper_proc
            self._mac_helper_proc = None
            if proc is not None:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        else:
            if not self._hotkey_thread:
                return
            # Windows: 发送 WM_QUIT 消息
            try:
                if self._hotkey_stop_event:
                    self._hotkey_stop_event.set()
            except Exception:
                pass
            
            try:
                user32 = ctypes.windll.user32
                user32.PostThreadMessageW.argtypes = [
                    wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                ]
                user32.PostThreadMessageW.restype = wintypes.BOOL
                WM_QUIT = 0x0012
                if self._hotkey_thread_id:
                    user32.PostThreadMessageW(int(self._hotkey_thread_id), WM_QUIT, 0, 0)
            except Exception:
                pass

        th = self._hotkey_thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.0)
            except Exception:
                pass

        self._hotkey_thread = None
        self._hotkey_stop_event = None
        self._hotkey_thread_id = None
    
    def restart(self) -> None:
        """重启热键监听（配置更改后调用）。"""
        self.stop()
        # 等待线程结束
        time.sleep(0.1)
        self.start()
    
    def _handle_hotkey(self, hotkey_id: int) -> None:
        """处理热键触发。"""
        logger.info(f"热键触发: ID={hotkey_id}")
        
        # 优先使用自定义回调
        if hotkey_id in self._callbacks:
            try:
                logger.debug(f"执行自定义回调: {hotkey_id}")
                self._callbacks[hotkey_id]()
            except Exception as ex:
                logger.error(f"热键回调执行失败: {ex}", exc_info=True)
            return
        
        # 默认处理
        if hotkey_id == self.HOTKEY_OCR:
            logger.info("触发 OCR 功能")
            self._trigger_ocr()
        elif hotkey_id == self.HOTKEY_SCREEN_RECORD:
            logger.info("触发屏幕录制功能")
            self._trigger_screen_record()
        elif hotkey_id == self.HOTKEY_OCR_TRANSLATE:
            logger.info("触发 OCR 截图翻译功能")
            self._trigger_ocr_translate()
        elif hotkey_id == self.HOTKEY_CLIPBOARD:
            logger.info("触发全局剪贴板历史浮窗")
            self.trigger_clipboard_popup()
        elif hotkey_id == self.HOTKEY_NOTEPAD:
            logger.info("触发全局随手记事本浮窗")
            self.trigger_notepad_popup()
        else:
            logger.warning(f"未知热键 ID: {hotkey_id}")

    def trigger_notepad_popup(self) -> None:
        """弹出系统级全局随手记事本悬浮便签窗（再次按下热键即自动保存并收起）。"""
        if not self._notepad_popup_lock.acquire(blocking=False):
            try:
                from utils.notepad_popup import dismiss_active_notepad_popup
                dismiss_active_notepad_popup()
            except Exception:
                pass
            return

        def _run() -> None:
            try:
                from services.notepad_service import NotepadService
                from utils.notepad_popup import show_notepad_popup

                svc = self.notepad_service
                if svc is None:
                    svc = NotepadService.instance(self.config_service)
                    self.notepad_service = svc
                else:
                    svc.reload()

                cfg = self.config_service.get_config_value(
                    "notepad_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "N"}
                )
                hint = self._get_hotkey_display(cfg)

                if sys.platform in ("darwin", "win32"):
                    res = show_notepad_popup(
                        store_path=svc.store_path,
                        title="随手记",
                        hotkey_hint=hint,
                    )
                else:
                    res = {"action": "open_full"}

                svc.reload_and_notify()
                if not res:
                    return
                act = res.get("action")
                if act == "copy" and res.get("content"):
                    from services.platform_productivity_service import ClipboardHistoryService
                    ClipboardHistoryService.write_system_clipboard(str(res["content"]))
                elif act == "open_full":
                    self._open_notepad_full_view(note_id=res.get("note_id"))
            except Exception as ex:
                logger.error(f"随手记事本浮窗执行异常: {ex}", exc_info=True)
            finally:
                self._notepad_popup_lock.release()

        try:
            threading.Thread(target=_run, name="MToolsNotepadPopup", daemon=True).start()
        except RuntimeError:
            self._notepad_popup_lock.release()
            raise

    def _open_notepad_full_view(self, note_id: Optional[str] = None) -> None:
        """唤起 MTools 主窗口并直达「随手记事本」完整界面。"""
        if not self._page:
            return
        try:
            if note_id:
                self._page._pending_notepad_id = note_id
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            if main_view is not None and hasattr(main_view, "title_bar") and main_view.title_bar:
                self._run_on_ui(main_view.title_bar._show_window_from_tray)
            if main_view is not None and hasattr(main_view, "_open_tool_by_id"):
                self._run_on_ui(lambda: main_view._open_tool_by_id("others.notepad"))
        except Exception as ex:
            logger.debug(f"打开随手记事本完整管理页失败: {ex}")

    def trigger_clipboard_popup(self) -> None:
        """弹出全局剪贴板历史快捷选择浮窗（支持文字+图片，再次按下热键即收起）。"""
        if not self._clipboard_popup_lock.acquire(blocking=False):
            try:
                from utils.clipboard_popup import dismiss_active_clipboard_popup
                dismiss_active_clipboard_popup()
            except Exception:
                pass
            return

        def _run():
            try:
                from services.platform_productivity_service import ClipboardHistoryService
                from utils.clipboard_popup import show_clipboard_popup

                svc = self.clipboard_service
                if svc is None:
                    svc = ClipboardHistoryService(self.config_service)
                    self.clipboard_service = svc

                # 呼出前顺手同步一次系统剪贴板（文字或截图/图片），避免刚复制的内容还没被轮询到
                try:
                    svc.capture_system_clipboard_once()
                except Exception:
                    pass

                items = svc.list_entries()
                cfg = self.config_service.get_config_value(
                    "clipboard_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "V"}
                )
                hint = self._get_hotkey_display(cfg)
                auto_paste = bool(self.config_service.get_config_value("clipboard_auto_paste", True))
                can_paste = ClipboardHistoryService.can_auto_paste()

                if sys.platform in ("darwin", "win32"):
                    res = show_clipboard_popup(
                        items,
                        title="剪贴板",
                        hotkey_hint=hint,
                        auto_paste=auto_paste,
                        can_auto_paste=can_paste,
                    )
                else:
                    res = {"action": "open_in_app_picker"}

                if not res:
                    return

                # 同步浮窗内的「自动粘贴」开关变更与授权请求
                if "auto_paste" in res and bool(res["auto_paste"]) != auto_paste:
                    auto_paste = bool(res["auto_paste"])
                    self.config_service.set_config_value("clipboard_auto_paste", auto_paste)
                    self.config_service.save_config()
                if res.get("request_permission"):
                    ClipboardHistoryService.request_auto_paste_permission(open_settings=True)

                # 同步浮窗内的快捷置顶与快捷删除变更
                for pid in res.get("toggled_pins") or []:
                    svc.toggle_pin(str(pid))
                for did in res.get("deleted_ids") or []:
                    svc.delete_entry(str(did))

                act = res.get("action")
                if act == "select":
                    item = res.get("item") or {}
                    if svc.copy_entry_and_mark(item) and auto_paste:
                        can_paste_now = ClipboardHistoryService.can_auto_paste()
                        if can_paste_now:
                            # 等待原前台目标窗口真正恢复焦点后再发送 Ctrl+V / ⌘+V（图片给足焦点切换缓冲）
                            is_img = item.get("kind") == "image"
                            if sys.platform == "darwin":
                                target_pid = int(res.get("target_pid") or 0)
                                deadline = time.time() + 0.36
                                while time.time() < deadline:
                                    try:
                                        from AppKit import NSWorkspace
                                        front = NSWorkspace.sharedWorkspace().frontmostApplication()
                                        fpid = int(front.processIdentifier()) if front is not None else 0
                                        if target_pid and fpid == target_pid:
                                            break
                                    except Exception:
                                        break
                                    time.sleep(0.025)
                                time.sleep(0.11 if is_img else 0.06)
                            else:
                                time.sleep(0.13 if is_img else 0.08)

                        pasted = ClipboardHistoryService.simulate_paste()
                        if not pasted and sys.platform == "darwin" and not can_paste_now:
                            # 未获得辅助功能权限时：已完成剪贴板复制，温和提示用户手动 ⌘+V 或去设置授权（限频不打扰）
                            now_ts = time.time()
                            if now_ts - self._last_paste_perm_warn_ts >= 45.0:
                                self._last_paste_perm_warn_ts = now_ts
                                try:
                                    from utils.desktop_notifier import send_system_notification
                                    send_system_notification(
                                        "已复制到剪贴板，请手动按 ⌘+V",
                                        "自动粘贴需在 macOS「辅助功能」中授权；可在 MTools 设置 -> 系统权限一键拖入授权",
                                        subtitle="MTools 剪贴板",
                                    )
                                except Exception:
                                    pass
                                self._show_notification(
                                    "已复制到剪贴板（手动按 ⌘+V）；开启自动粘贴需先授予 macOS 辅助功能权限"
                                )
                elif act == "open_full":
                    self._open_clipboard_full_view()
                elif act == "open_in_app_picker":
                    self._open_clipboard_in_app_picker()
            except Exception as ex:
                logger.error(f"剪贴板历史浮窗执行异常: {ex}", exc_info=True)
            finally:
                self._clipboard_popup_lock.release()

        try:
            threading.Thread(target=_run, name="MToolsClipboardPopup", daemon=True).start()
        except RuntimeError:
            self._clipboard_popup_lock.release()
            raise

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        """线程安全地把 UI 操作调度回 Flet 1.0 事件循环（兼容无 call_from_thread 的版本）。"""
        page = self._page
        if not page:
            return
        if hasattr(page, "run_task"):
            async def _task():
                try:
                    fn()
                except Exception as exc:
                    logger.debug(f"UI 调度回调失败: {exc}")
            try:
                page.run_task(_task)
                return
            except Exception:
                pass
        try:
            fn()
        except Exception as exc:
            logger.debug(f"UI 回调执行失败: {exc}")

    def _open_clipboard_full_view(self) -> None:
        """唤起 MTools 主窗口并直达「剪贴板历史与智能路由」完整界面。"""
        if not self._page:
            return
        try:
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            if main_view is not None and hasattr(main_view, "title_bar") and main_view.title_bar:
                self._run_on_ui(main_view.title_bar._show_window_from_tray)
            if main_view is not None and hasattr(main_view, "_open_tool_by_id"):
                self._run_on_ui(lambda: main_view._open_tool_by_id("others.clipboard_history"))
        except Exception as ex:
            logger.debug(f"打开剪贴板完整管理页失败: {ex}")

    def _open_clipboard_in_app_picker(self) -> None:
        """非原生浮窗平台降级：在 MTools 内打开快速剪贴板选择弹窗。"""
        if not self._page:
            return
        try:
            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            if main_view is not None and hasattr(main_view, "open_clipboard_quick_picker"):
                self._run_on_ui(main_view.open_clipboard_quick_picker)
        except Exception as ex:
            logger.debug(f"打开应用内剪贴板快选窗失败: {ex}")

    def _capture_and_ocr_region(self) -> Optional[dict]:
        """框选屏幕区域并执行本地 OCR，返回包含原始截图、屏幕坐标、缩放倍率与逐框坐标的结果字典。"""
        selected = None
        img_array = None
        img_bgr = None
        ocr_service = None
        try:
            if sys.platform == "darwin":
                from utils.macos_permissions import (
                    is_screen_recording_granted,
                    request_screen_recording_permission,
                )
                if not is_screen_recording_granted():
                    request_screen_recording_permission(open_settings=True)
                    self._show_notification("需要 macOS「屏幕录制」权限才能框选截图，已为您打开系统设置")
                    return None
            from utils.screen_selector import select_screen_region
            from utils.screen_translate_overlay import dismiss_active_translate_overlay

            dismiss_active_translate_overlay()
            region = select_screen_region(
                hint_main="🌐 点击选择窗口  |  拖拽框选翻译区域",
                hint_sub="松开即原位贴合翻译（点击画面可切换原文/译文） | ESC 取消",
            )
            if region is None:
                return None
            x, y, w, h = region[:4]
            if w < 10 or h < 10:
                self._show_notification("选择区域太小")
                return None

            scale = 1.0
            orig_rgb = None
            if sys.platform == "darwin":
                try:
                    from AppKit import NSScreen
                    scale = float(NSScreen.mainScreen().backingScaleFactor() or 1.0)
                except Exception:
                    scale = 1.0
                pt_x, pt_y, pt_w, pt_h = x / scale, y / scale, w / scale, h / scale
                from utils.screen_translate_overlay import grab_macos_retina_region
                orig_rgb = grab_macos_retina_region(pt_x, pt_y, pt_w, pt_h)
                grab_bbox = (int(pt_x), int(pt_y), int(pt_x + pt_w), int(pt_y + pt_h))
            else:
                grab_bbox = (x, y, x + w, y + h)

            if orig_rgb is None:
                selected = ImageGrab.grab(bbox=grab_bbox, all_screens=True).convert("RGB")
                orig_rgb = selected.copy()
                del selected
                selected = None
            img_array = np.array(orig_rgb)
            img_bgr = cv2.cvtColor(img_array, cv2.COLOR_RGB2BGR)
            img_h, img_w = img_bgr.shape[:2]
            del img_array
            img_array = None

            from services import OCRService
            from constants import DEFAULT_OCR_MODEL_KEY
            ocr_service = OCRService(self.config_service)
            model_key = self.config_service.get_config_value("ocr_model_key", DEFAULT_OCR_MODEL_KEY)
            success, message = ocr_service.load_model(model_key)
            if not success:
                self._show_notification(f"OCR 模型加载失败: {message}")
                return None

            success, results = ocr_service.ocr_image(img_bgr)
            del img_bgr
            img_bgr = None

            if not (success and results):
                self._show_notification("未识别到文字")
                return None

            from utils.screen_translate_overlay import merge_ocr_line_boxes
            blocks = merge_ocr_line_boxes(results, img_w, img_h)
            if not blocks:
                self._show_notification("未识别到有效文字")
                return None

            full_text = "\n".join(b["src_text"] for b in blocks)
            return {
                "orig_rgb": orig_rgb,
                "blocks": blocks,
                "full_text": full_text,
                "line_count": len(blocks),
                "region_px": (x, y, w, h),
                "scale": scale,
            }
        finally:
            try:
                if selected is not None:
                    del selected
                if img_array is not None:
                    del img_array
                if img_bgr is not None:
                    del img_bgr
            except Exception:
                pass
            if ocr_service is not None:
                ocr_service.unload_model()
            try:
                gc.collect()
            except Exception:
                pass

    def _capture_and_ocr_text(self) -> tuple[str, int]:
        """兼容接口：框选屏幕区域并执行本地 OCR，返回 (识别文本, 行数)。"""
        cap = self._capture_and_ocr_region()
        if not cap:
            return "", 0
        return str(cap["full_text"]), int(cap["line_count"])

    def _trigger_ocr_translate(self) -> None:
        """触发截图 → OCR → 原位贴合翻译浮窗（点击切换原文/译文）并复制译文到剪贴板。"""
        if not self._ocr_lock.acquire(blocking=False):
            logger.warning("截图识别正在进行中，忽略此次触发")
            return

        def do_ocr_translate():
            try:
                cap = self._capture_and_ocr_region()
                if not cap:
                    return
                import asyncio
                from services.translate_service import TranslateService, resolve_smart_target_lang
                from utils.screen_translate_overlay import (
                    render_inplace_translated_image,
                    show_screen_translate_overlay,
                )

                full_src = str(cap["full_text"])
                blocks = list(cap["blocks"])
                cfg_lang = str(self.config_service.get_config_value("ocr_translate_target_lang", "zh-Hans") or "zh-Hans")
                target_lang = resolve_smart_target_lang(full_src, configured_target=cfg_lang)

                svc = TranslateService()
                src_lines = [str(b["src_text"]) for b in blocks]
                dst_lines = asyncio.run(svc.translate_batch(src_lines, target_lang=target_lang))

                any_translated = False
                for blk, dst_line in zip(blocks, dst_lines):
                    clean_dst = str(dst_line or "").strip()
                    if clean_dst:
                        blk["dst_text"] = clean_dst
                        if clean_dst != blk["src_text"]:
                            any_translated = True
                    else:
                        blk["dst_text"] = blk["src_text"]

                full_dst = "\n".join(str(b.get("dst_text") or b["src_text"]) for b in blocks).strip()
                if not full_dst:
                    self._copy_to_clipboard(full_src)
                    self._show_notification("翻译服务未返回结果，已复制原文")
                    return

                # 若批量接口因断网全部原样退回，做一次单段兜底校验以便准确提示错误
                if not any_translated and len(blocks) == 1:
                    probe = asyncio.run(svc.translate(full_src, target_lang=target_lang))
                    if probe.get("code") != 200:
                        self._copy_to_clipboard(full_src)
                        self._show_notification(f"翻译失败({probe.get('message', '')})，已复制原文")
                        return
                    pr_txt = str((probe.get("data") or {}).get("text") or "").strip()
                    if pr_txt:
                        blocks[0]["dst_text"] = pr_txt
                        full_dst = pr_txt

                self._copy_to_clipboard(full_dst)
                trans_rgb = render_inplace_translated_image(cap["orig_rgb"], blocks)
                shown = show_screen_translate_overlay(
                    orig_rgb=cap["orig_rgb"],
                    trans_rgb=trans_rgb,
                    region_px=cap["region_px"],
                    scale=float(cap["scale"]),
                    src_text=full_src,
                    dst_text=full_dst,
                    copy_fn=self._copy_to_clipboard,
                )
                if not shown:
                    preview = full_dst.replace("\n", " ")[:48]
                    self._show_notification(f"已翻译 {len(blocks)} 行并复制: {preview}")
            except Exception as ex:
                logger.error(f"OCR 截图翻译失败: {ex}", exc_info=True)
                self._show_notification(f"截图翻译失败: {ex}")
            finally:
                self._ocr_lock.release()

        try:
            threading.Thread(target=do_ocr_translate, daemon=True).start()
        except RuntimeError:
            self._ocr_lock.release()
            raise
    
    def _trigger_ocr(self) -> None:
        """触发 OCR 截图识别。"""
        logger.info("OCR 快捷键触发")
        
        # 检查是否正在进行区域选择，防止重复触发
        if not self._ocr_lock.acquire(blocking=False):
            logger.warning("截图识别正在进行中，忽略此次触发")
            return
        
        def do_ocr():
            logger.info("OCR 线程开始执行")
            selected = None
            img_array = None
            img_bgr = None
            ocr_service = None
            
            try:
                if sys.platform == "darwin":
                    from utils.macos_permissions import (
                        is_screen_recording_granted,
                        request_screen_recording_permission,
                    )
                    if not is_screen_recording_granted():
                        request_screen_recording_permission(open_settings=True)
                        self._show_notification("需要 macOS「屏幕录制」权限才能进行 OCR 截图识别，已为您打开系统设置")
                        return
                logger.info("开始区域选择...")
                from utils.screen_selector import select_screen_region
                region = select_screen_region(
                    hint_main="🔤 点击选择窗口  |  拖拽框选区域",
                    hint_sub="按 F 识别当前屏幕  |  ESC 取消",
                )
                logger.info(f"区域选择结果: {region}")
                
                if region is None:
                    return
                
                x, y, w, h = region
                if w < 10 or h < 10:
                    self._show_notification("选择区域太小")
                    return
                
                # 截取选中区域（all_screens=True 支持多屏幕）
                # macOS: ImageGrab 使用 screencapture，期望点坐标而非像素坐标
                if sys.platform == 'darwin':
                    try:
                        from AppKit import NSScreen
                        scale = NSScreen.mainScreen().backingScaleFactor()
                    except Exception:
                        scale = 1.0
                    grab_bbox = (int(x / scale), int(y / scale), int((x + w) / scale), int((y + h) / scale))
                else:
                    grab_bbox = (x, y, x + w, y + h)
                selected = ImageGrab.grab(bbox=grab_bbox, all_screens=True)
                img_array = np.array(selected)
                img_bgr = cv2.cvtColor(img_array, cv2.COLOR_RGB2BGR)
                
                # 立即释放不再需要的图像数据
                del selected
                selected = None
                del img_array
                img_array = None
                
                from services import OCRService
                from constants import DEFAULT_OCR_MODEL_KEY
                ocr_service = OCRService(self.config_service)
                model_key = self.config_service.get_config_value("ocr_model_key", DEFAULT_OCR_MODEL_KEY)
                success, message = ocr_service.load_model(model_key)
                if not success:
                    self._show_notification(f"OCR 模型加载失败: {message}")
                    return

                # 执行识别
                success, results = ocr_service.ocr_image(img_bgr)
                
                # 释放图像数据
                del img_bgr
                img_bgr = None
                
                # 用于跟踪需要清理的变量
                sorted_results = None
                text_lines = None
                full_text = None
                line_count = 0
                
                if success and results:
                    sorted_results = sorted(
                        results,
                        key=lambda x: (min(pt[1] for pt in x[0]), min(pt[0] for pt in x[0]))
                    )
                    text_lines = [text for _, text, _ in sorted_results]
                    line_count = len(text_lines)
                    full_text = "\n".join(text_lines)
                    
                    # 清理 results（包含大量坐标数据）
                    results.clear() if hasattr(results, 'clear') else None
                    del results
                    results = None
                    
                    # 复制到剪切板（使用 Windows 原生 API）
                    clipboard_success = False
                    try:
                        clipboard_success = self._copy_to_clipboard(full_text)
                    except Exception as e:
                        logger.warning(f"Windows API 剪切板失败: {e}")
                    
                    # 清理中间变量
                    if sorted_results:
                        sorted_results.clear() if hasattr(sorted_results, 'clear') else None
                        del sorted_results
                        sorted_results = None
                    if text_lines:
                        text_lines.clear() if hasattr(text_lines, 'clear') else None
                        del text_lines
                        text_lines = None
                    
                    if clipboard_success:
                        self._show_notification(f"已识别 {line_count} 行文字并复制到剪切板")
                        logger.info(f"OCR 识别完成，已复制 {line_count} 行文字")
                    else:
                        self._show_notification(f"已识别 {line_count} 行，但复制到剪切板失败")
                    
                    # 清理 full_text
                    del full_text
                    full_text = None
                else:
                    # 清理 results
                    if results:
                        results.clear() if hasattr(results, 'clear') else None
                        del results
                        results = None
                    self._show_notification("未识别到文字")
                    
            except Exception as ex:
                logger.error(f"OCR 截图识别失败: {ex}", exc_info=True)
                self._show_notification(f"识别失败: {str(ex)}")
            finally:
                # 清理资源
                try:
                    if selected is not None:
                        del selected
                    if img_array is not None:
                        del img_array
                    if img_bgr is not None:
                        del img_bgr
                except Exception:
                    pass
                
                try:
                    if ocr_service is not None:
                        ocr_service.unload_model()
                finally:
                    self._ocr_lock.release()

                # 激进垃圾回收（回收所有代）
                try:
                    gc.collect(0)
                    gc.collect(1)
                    gc.collect(2)
                    gc.collect()
                except Exception:
                    pass
        
        try:
            threading.Thread(target=do_ocr, daemon=True).start()
        except RuntimeError:
            self._ocr_lock.release()
            raise
    
    
    
    def _trigger_screen_record(self) -> None:
        """触发屏幕录制 - 直接框选区域并开始录制。"""
        def do_screen_record():
            try:
                import subprocess

                if sys.platform == "darwin":
                    from utils.macos_permissions import (
                        is_screen_recording_granted,
                        request_screen_recording_permission,
                    )
                    if not is_screen_recording_granted():
                        request_screen_recording_permission(open_settings=True)
                        self._show_notification("需要 macOS「屏幕录制」权限才能框选录屏，已为您打开系统设置")
                        return

                from utils.screen_selector import select_screen_region
                region = select_screen_region(
                    hint_main="🎬 点击选择窗口  |  拖拽框选区域",
                    hint_sub="按 F 录制当前屏幕  |  ESC 取消",
                )
                
                if region is None:
                    return
                
                x, y, w, h = region
                if w < 10 or h < 10:
                    self._show_notification("选择区域太小")
                    return
                
                # 确保宽高为偶数（FFmpeg 要求）
                w = w if w % 2 == 0 else w - 1
                h = h if h % 2 == 0 else h - 1
                
                # 获取 FFmpeg 路径
                from services import FFmpegService
                ffmpeg_service = FFmpegService(self.config_service)
                ffmpeg_path = ffmpeg_service.get_ffmpeg_path()
                
                if not ffmpeg_path:
                    self._show_notification("FFmpeg 未安装，无法录制")
                    return
                
                # 生成输出文件名
                if sys.platform == 'darwin':
                    default_output = str(Path.home() / "Movies" / "MTools" / "录屏")
                else:
                    default_output = str(Path.home() / "Videos" / "MTools" / "录屏")
                output_dir = Path(self.config_service.get_config_value(
                    "screen_record_output_dir", default_output
                ))
                output_dir.mkdir(parents=True, exist_ok=True)
                
                timestamp = time.strftime("%Y%m%d_%H%M%S")
                output_file = output_dir / f"screen_record_{timestamp}.mp4"
                
                # 使用 ffmpeg-python 构建录制流
                import ffmpeg
                
                # 检测可用的 GPU 编码器
                encoder = "libx264"
                encoder_opts = {"preset": "ultrafast", "crf": 23}
                
                gpu_encoders = ffmpeg_service.detect_gpu_encoders()
                if gpu_encoders:
                    preferred = ["h264_videotoolbox"] if sys.platform == 'darwin' else [
                        "h264_nvenc", "h264_amf", "h264_qsv"
                    ]
                    for gpu_enc in preferred:
                        if gpu_enc in gpu_encoders:
                            encoder = gpu_enc
                            if gpu_enc == "h264_videotoolbox":
                                encoder_opts = {"q:v": 65}  # VT 质量 0-100
                            elif gpu_enc == "h264_nvenc":
                                encoder_opts = {"preset": "p4", "cq": 23}
                            elif gpu_enc == "h264_amf":
                                encoder_opts = {"quality": "speed", "rc": "cqp", "qp": 23}
                            elif gpu_enc == "h264_qsv":
                                encoder_opts = {"preset": "veryfast", "global_quality": 23}
                            break
                
                logger.info(f"屏幕录制使用编码器: {encoder}")
                
                # ── 构建 FFmpeg 流（平台差异） ─────────────────────
                if sys.platform == 'darwin':
                    # macOS: 动态查询 avfoundation 屏幕设备索引，并按 Retina backingScaleFactor 缩放裁剪坐标
                    screen_idx = "1"
                    try:
                        import re as _re
                        list_res = subprocess.run(
                            [str(ffmpeg_path), "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                            capture_output=True,
                            text=True,
                            errors="replace",
                            timeout=5.0,
                        )
                        m = _re.search(r"\[(\d+)\]\s*Capture screen 0", (list_res.stderr or "") + (list_res.stdout or ""))
                        if m:
                            screen_idx = m.group(1)
                    except Exception:
                        pass
                    scale = 1.0
                    try:
                        from AppKit import NSScreen
                        main_scr = NSScreen.mainScreen()
                        if main_scr is not None:
                            scale = max(1.0, float(main_scr.backingScaleFactor()))
                    except Exception:
                        pass
                    cx = max(0, int(round(x * scale)))
                    cy = max(0, int(round(y * scale)))
                    cw = max(2, int(round(w * scale)))
                    ch = max(2, int(round(h * scale)))
                    cw = cw if cw % 2 == 0 else cw - 1
                    ch = ch if ch % 2 == 0 else ch - 1
                    stream = ffmpeg.input(
                        f"{screen_idx}:none",
                        format="avfoundation",
                        framerate=30,
                        capture_cursor=1,
                    )
                    stream = stream.filter("crop", cw, ch, cx, cy)
                else:
                    # Windows: gdigrab 支持直接指定区域
                    input_kwargs = {
                        "f": "gdigrab",
                        "framerate": 30,
                        "offset_x": x,
                        "offset_y": y,
                        "s": f"{w}x{h}",
                    }
                    stream = ffmpeg.input("desktop", **input_kwargs)
                
                # 统一：确保输出尺寸为偶数（编码器要求）
                stream = stream.filter("scale", "trunc(iw/2)*2", "trunc(ih/2)*2")
                stream = ffmpeg.output(
                    stream,
                    str(output_file),
                    vcodec=encoder,
                    pix_fmt="yuv420p",
                    **encoder_opts
                )
                
                # 获取完整命令用于日志
                cmd_args = ffmpeg.compile(stream, cmd=str(ffmpeg_path), overwrite_output=True)
                logger.info(f"FFmpeg 命令: {' '.join(cmd_args)}")
                
                # 使用 ffmpeg-python 启动异步进程（这样 stdin 会正确设置）
                self._recording_process = ffmpeg.run_async(
                    stream,
                    cmd=str(ffmpeg_path),
                    pipe_stdin=True,
                    pipe_stderr=True,
                    overwrite_output=True,
                )
                
                # 启动线程监控 FFmpeg 输出
                self._stderr_output = []
                def read_stderr():
                    try:
                        for line in iter(self._recording_process.stderr.readline, b''):
                            if line:
                                decoded = line.decode('utf-8', errors='replace').strip()
                                self._stderr_output.append(decoded)
                                if 'error' in decoded.lower() or 'failed' in decoded.lower():
                                    logger.error(f"FFmpeg: {decoded}")
                    except Exception:
                        pass
                
                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()
                
                # 等待一小段时间检查进程是否正常启动
                time.sleep(0.5)
                if self._recording_process.poll() is not None:
                    # 进程已结束，说明启动失败
                    error_output = '\n'.join(self._stderr_output[-5:]) if self._stderr_output else "未知错误"
                    logger.error(f"FFmpeg 启动失败: {error_output}")
                    self._recording_process = None
                    self._show_notification(f"录制启动失败: {error_output[:50]}")
                    return
                
                self._recording_output_file = output_file
                self._is_recording = True
                
                self._show_notification(f"开始录制... 按 {self._get_hotkey_display(self.config_service.get_config_value('screen_record_hotkey', {}))} 停止")
                logger.info(f"屏幕录制已开始: {output_file}")
                
            except Exception as ex:
                logger.error(f"屏幕录制启动失败: {ex}", exc_info=True)
                self._show_notification(f"录制失败: {str(ex)}")
            finally:
                rec_lock.release()
        
        # 检查是否正在录制
        rec_lock = getattr(self, "_screen_record_lock", None)
        if rec_lock is None:
            rec_lock = threading.Lock()
            self._screen_record_lock = rec_lock
        if hasattr(self, '_is_recording') and self._is_recording:
            # 停止录制
            self._stop_screen_record()
        elif rec_lock.acquire(blocking=False):
            # 开始录制（防止连按热键并发拉起双录屏进程）
            try:
                thread = threading.Thread(target=do_screen_record, daemon=True)
                thread.start()
            except RuntimeError:
                rec_lock.release()
                raise
    
    def _stop_screen_record(self) -> None:
        """停止屏幕录制。"""
        def do_stop():
            try:
                if hasattr(self, '_recording_process') and self._recording_process:
                    proc = self._recording_process
                    
                    # 检查进程是否还在运行
                    if proc.poll() is None:
                        # 方法1: 发送 'q' 命令让 FFmpeg 正常退出
                        try:
                            if proc.stdin:
                                proc.stdin.write(b'q\n')
                                proc.stdin.flush()
                        except Exception as e:
                            logger.debug(f"发送 q 命令失败: {e}")
                        
                        # 等待进程结束（3秒）
                        try:
                            proc.wait(timeout=3)
                            logger.info("FFmpeg 正常退出")
                        except Exception:
                            # 方法2: 如果 'q' 命令无效，使用 terminate
                            logger.info("发送 terminate 信号...")
                            proc.terminate()
                            try:
                                proc.wait(timeout=3)
                            except Exception:
                                # 方法3: 最后使用 kill 强制终止
                                logger.info("发送 kill 信号...")
                                proc.kill()
                                try:
                                    proc.wait(timeout=2)
                                except Exception:
                                    pass
                    
                    # 关闭管道
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                        if proc.stderr:
                            proc.stderr.close()
                    except Exception:
                        pass
                    
                    self._recording_process = None
                
                self._is_recording = False
                
                # 清理 stderr 输出列表，释放内存
                if getattr(self, '_stderr_output', None) is not None:
                    self._stderr_output.clear()
                    self._stderr_output = None
                
                if hasattr(self, '_recording_output_file') and self._recording_output_file:
                    output_file = self._recording_output_file
                    self._recording_output_file = None
                    
                    # 检查文件是否有效
                    time.sleep(0.3)  # 等待文件系统同步
                    
                    if output_file.exists() and output_file.stat().st_size > 1000:
                        self._show_notification(f"录制完成: {output_file.name}")
                        logger.info(f"屏幕录制已完成: {output_file}")
                    else:
                        self._show_notification("录制完成，但文件可能不完整")
                        logger.warning(f"录制文件可能不完整: {output_file}")
                else:
                    self._show_notification("录制已停止")
                    
            except Exception as ex:
                logger.error(f"停止录制失败: {ex}", exc_info=True)
                self._show_notification(f"停止失败: {str(ex)}")
        
        # 在后台线程中停止（避免阻塞热键线程）
        thread = threading.Thread(target=do_stop, daemon=True)
        thread.start()
    
    def _copy_to_clipboard(self, text: str) -> bool:
        """复制文本到剪切板（跨平台）。
        
        Args:
            text: 要复制的文本
            
        Returns:
            是否成功
        """
        if sys.platform == 'darwin':
            return self._copy_to_clipboard_macos(text)
        
        if sys.platform != 'win32':
            logger.warning("剪切板功能仅支持 Windows / macOS")
            return False
        
        if not text:
            logger.warning("剪切板复制：文本为空")
            return False
        
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            
            # 正确设置函数参数和返回类型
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
            kernel32.GlobalLock.restype = wintypes.LPVOID
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL
            kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalFree.restype = wintypes.HGLOBAL
            
            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            
            # 打开剪切板（最多尝试 3 次）
            opened = False
            for _ in range(3):
                if user32.OpenClipboard(None):
                    opened = True
                    break
                time.sleep(0.1)
            
            if not opened:
                logger.warning("无法打开剪切板（可能被其他程序占用）")
                return False
            
            try:
                # 清空剪切板
                user32.EmptyClipboard()
                
                # 分配内存（UTF-16 编码）
                text_bytes = (text + '\0').encode('utf-16-le')
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(text_bytes))
                if not h_mem:
                    logger.warning("剪切板内存分配失败")
                    return False
                
                # 锁定内存并复制数据
                ptr = kernel32.GlobalLock(h_mem)
                if ptr:
                    ctypes.memmove(ptr, text_bytes, len(text_bytes))
                    kernel32.GlobalUnlock(h_mem)
                    
                    # 设置剪切板数据
                    result = user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    if result:
                        logger.info(f"剪切板复制成功: {len(text)} 字符")
                        return True
                    else:
                        error_code = ctypes.get_last_error()
                        logger.warning(f"SetClipboardData 失败, 错误码: {error_code}")
                        kernel32.GlobalFree(h_mem)
                        return False
                else:
                    logger.warning("GlobalLock 失败")
                    kernel32.GlobalFree(h_mem)
                    return False
                    
            finally:
                user32.CloseClipboard()
                
        except Exception as ex:
            logger.warning(f"复制到剪切板失败: {ex}", exc_info=True)
            return False
    
    def _copy_to_clipboard_macos(self, text: str) -> bool:
        """macOS: 使用 pbcopy 复制文本到剪切板。"""
        if not text:
            logger.warning("剪切板复制：文本为空")
            return False
        try:
            import subprocess
            proc = subprocess.Popen(
                ["pbcopy"],
                stdin=subprocess.PIPE,
                env={"LANG": "en_US.UTF-8"},
            )
            proc.communicate(text.encode("utf-8"))
            if proc.returncode == 0:
                logger.info(f"剪切板复制成功 (pbcopy): {len(text)} 字符")
                return True
            else:
                logger.warning(f"pbcopy 返回码: {proc.returncode}")
                return False
        except Exception as ex:
            logger.warning(f"macOS 剪切板复制失败: {ex}", exc_info=True)
            return False
    
    def _show_notification(self, message: str) -> None:
        """显示通知。窗口不在前台时跳过 UI 提示，避免下次打开窗口时弹出过期消息。"""
        logger.info(f"通知: {message}")
        if self._page:
            try:
                window_focused = getattr(self._page.window, "focused", None)
                if window_focused is False:
                    logger.debug("窗口未聚焦，跳过 SnackBar")
                    return

                def show():
                    try:
                        import flet as ft
                        snack = ft.SnackBar(content=ft.Text(message), duration=3000)
                        if hasattr(self._page, "show_dialog"):
                            self._page.show_dialog(snack)
                    except Exception as e:
                        logger.debug(f"显示通知失败: {e}")

                self._run_on_ui(show)
            except Exception:
                pass

