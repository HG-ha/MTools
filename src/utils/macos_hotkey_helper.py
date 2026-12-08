# -*- coding: utf-8 -*-
"""macOS Carbon RegisterEventHotKey 系统级全局热键监听实现（免辅助功能权限）。

为什么采用 Carbon HIToolbox `RegisterEventHotKey`：
1. `NSEvent.addGlobalMonitorForEventsMatchingMask` 与 `CGEventTap` 属于全局键盘嗅探 API，
   macOS 强制要求授予「辅助功能 / 输入监控」TCC 权限，未授权时在其它应用内按快捷键完全无效；
2. Carbon `RegisterEventHotKey` 是 macOS 官方向第三方效率工具（Raycast / Alfred / Maccy 等）
   提供的系统级热键注册接口，只接收已注册的组合键，无需任何辅助功能权限即可在任意前台应用触发；
3. 兼容两种运行形态：
   - 打包 `.app` 模式（主进程已运行 `[NSApp run]`）：直接在 Cocoa 主队列注册并回调；
   - 源码开发模式（主进程运行 Python `asyncio`）：以无 Dock 图标的轻量 `Accessory` 子进程运行
     `[NSApp run]`，通过 stdin/stdout JSON 管道与主进程通信，父进程退出（stdin EOF）时自动销毁。
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from typing import Any, Callable, Dict, List, Optional


# Carbon HIToolbox 常量
_K_EVENT_CLASS_KEYBOARD = int.from_bytes(b"keyb", "big")
_K_EVENT_HOTKEY_PRESSED = 6
_K_EVENT_PARAM_DIRECT_OBJECT = int.from_bytes(b"----", "big")
_TYPE_EVENT_HOTKEY_ID = int.from_bytes(b"hkid", "big")
_HOTKEY_SIGNATURE = int.from_bytes(b"MTLS", "big")

# Carbon 修饰键掩码
CARBON_CMD_KEY = 1 << 8       # 256 (⌘)
CARBON_SHIFT_KEY = 1 << 9     # 512 (⇧)
CARBON_OPTION_KEY = 1 << 11   # 2048 (⌥)
CARBON_CONTROL_KEY = 1 << 12  # 4096 (⌃)


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [
        ("eventClass", ctypes.c_uint32),
        ("eventKind", ctypes.c_uint32),
    ]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [
        ("signature", ctypes.c_uint32),
        ("id", ctypes.c_uint32),
    ]


_HANDLER_FUNC_TYPE = ctypes.CFUNCTYPE(
    ctypes.c_int32,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
)


def carbon_modifiers_from_config(cfg: Dict[str, Any]) -> int:
    """将 MTools 热键配置字典转换为 Carbon 修饰键位掩码。"""
    mods = 0
    if cfg.get("ctrl"):
        mods |= CARBON_CONTROL_KEY
    if cfg.get("alt"):
        mods |= CARBON_OPTION_KEY
    if cfg.get("shift"):
        mods |= CARBON_SHIFT_KEY
    if cfg.get("cmd") or cfg.get("meta"):
        mods |= CARBON_CMD_KEY
    return mods


class CarbonHotkeyRegistry:
    """进程内 Carbon HIToolbox 热键注册器（需在运行 Cocoa/Carbon 主事件循环的进程主线程使用）。"""

    def __init__(self, on_hotkey: Callable[[int], None]) -> None:
        self._on_hotkey = on_hotkey
        self._ht = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/Carbon.framework/Frameworks/HIToolbox.framework/HIToolbox"
        )
        self._ht.GetApplicationEventTarget.restype = ctypes.c_void_p
        self._ht.GetApplicationEventTarget.argtypes = []
        self._ht.InstallEventHandler.restype = ctypes.c_int32
        self._ht.InstallEventHandler.argtypes = [
            ctypes.c_void_p,
            _HANDLER_FUNC_TYPE,
            ctypes.c_uint32,
            ctypes.POINTER(_EventTypeSpec),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ht.RemoveEventHandler.restype = ctypes.c_int32
        self._ht.RemoveEventHandler.argtypes = [ctypes.c_void_p]
        self._ht.RegisterEventHotKey.restype = ctypes.c_int32
        self._ht.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            _EventHotKeyID,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ht.UnregisterEventHotKey.restype = ctypes.c_int32
        self._ht.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        self._ht.GetEventParameter.restype = ctypes.c_int32
        self._ht.GetEventParameter.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(_EventHotKeyID),
        ]

        self._handler_ref = ctypes.c_void_p()
        self._hotkey_refs: Dict[int, ctypes.c_void_p] = {}
        self._c_callback = _HANDLER_FUNC_TYPE(self._event_callback)
        self._installed = False

    def _ensure_handler(self) -> bool:
        if self._installed:
            return True
        spec = _EventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOTKEY_PRESSED)
        target = ctypes.c_void_p(self._ht.GetApplicationEventTarget())
        status = self._ht.InstallEventHandler(
            target,
            self._c_callback,
            1,
            ctypes.byref(spec),
            None,
            ctypes.byref(self._handler_ref),
        )
        self._installed = status == 0
        return self._installed

    def _event_callback(self, _next_handler: int, event_ref: int, _user_data: int) -> int:
        try:
            hk_id = _EventHotKeyID()
            st = self._ht.GetEventParameter(
                ctypes.c_void_p(event_ref),
                _K_EVENT_PARAM_DIRECT_OBJECT,
                _TYPE_EVENT_HOTKEY_ID,
                None,
                ctypes.sizeof(_EventHotKeyID),
                None,
                ctypes.byref(hk_id),
            )
            if st == 0 and hk_id.signature == _HOTKEY_SIGNATURE:
                self._on_hotkey(int(hk_id.id))
        except Exception:
            pass
        return 0

    def register_all(self, specs: List[Dict[str, int]]) -> List[int]:
        """批量注册热键列表 `[{"id": 1004, "keycode": 9, "modifiers": 4608}, ...]`，返回成功注册的 ID。"""
        self.unregister_all()
        if not specs or not self._ensure_handler():
            return []

        target = ctypes.c_void_p(self._ht.GetApplicationEventTarget())
        ok_ids: List[int] = []
        for item in specs:
            hid = int(item["id"])
            keycode = int(item["keycode"])
            modifiers = int(item["modifiers"])
            ref = ctypes.c_void_p()
            hk_struct = _EventHotKeyID(_HOTKEY_SIGNATURE, hid)
            st = self._ht.RegisterEventHotKey(
                ctypes.c_uint32(keycode),
                ctypes.c_uint32(modifiers),
                hk_struct,
                target,
                ctypes.c_uint32(0),
                ctypes.byref(ref),
            )
            if st == 0 and ref.value:
                self._hotkey_refs[hid] = ref
                ok_ids.append(hid)
        return ok_ids

    def unregister_all(self) -> None:
        for ref in list(self._hotkey_refs.values()):
            try:
                if ref and ref.value:
                    self._ht.UnregisterEventHotKey(ref)
            except Exception:
                pass
        self._hotkey_refs.clear()

    def close(self) -> None:
        self.unregister_all()
        if self._installed and self._handler_ref.value:
            try:
                self._ht.RemoveEventHandler(self._handler_ref)
            except Exception:
                pass
            self._handler_ref = ctypes.c_void_p()
            self._installed = False


def _run_helper_daemon() -> None:
    """独立后台进程主循环：无 Dock 图标运行 NSApplication，接收 stdin 注册指令并输出触发事件。"""
    from AppKit import NSApplication
    from Foundation import NSOperationQueue

    app = NSApplication.sharedApplication()
    # NSApplicationActivationPolicyAccessory = 1：无 Dock 图标、无菜单栏、不抢焦点，且连接 WindowServer 接收全局热键
    app.setActivationPolicy_(1)

    write_lock = threading.Lock()

    def _emit(payload: Dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with write_lock:
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except Exception:
                os._exit(0)

    registry = CarbonHotkeyRegistry(on_hotkey=lambda hid: _emit({"event": "hotkey", "id": hid}))

    def _stdin_reader() -> None:
        try:
            for raw_line in sys.stdin:
                s = raw_line.strip()
                if not s:
                    continue
                try:
                    cmd = json.loads(s)
                except Exception:
                    continue
                action = cmd.get("action")
                if action == "stop":
                    break
                if action == "register":
                    specs = cmd.get("hotkeys") or []
                    done = threading.Event()
                    box: List[List[int]] = [[]]

                    def _do_reg(sp=specs):
                        try:
                            box[0] = registry.register_all(sp)
                        finally:
                            done.set()

                    NSOperationQueue.mainQueue().addOperationWithBlock_(_do_reg)
                    done.wait(timeout=3.0)
                    _emit({"event": "registered", "ids": box[0]})
        except Exception:
            pass
        finally:
            def _quit():
                try:
                    registry.close()
                except Exception:
                    pass
                os._exit(0)

            try:
                NSOperationQueue.mainQueue().addOperationWithBlock_(_quit)
            except Exception:
                os._exit(0)

    threading.Thread(target=_stdin_reader, name="MToolsMacHotkeyStdin", daemon=True).start()
    _emit({"event": "ready"})
    app.run()


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_helper_daemon()
