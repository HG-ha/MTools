# -*- coding: utf-8 -*-
"""全局后台资源、本地监听服务、子进程与远程会话的生命周期注册与安全回收中心。

确保应用切换工具或退出窗口时：
1. 无孤儿监听端口（Static / Webhook / ReverseProxy / OpenAPI Mock / LAN Transfer / GitHub Accel）
2. 无孤儿 ssh / ffmpeg 子进程与未关闭管道句柄
3. 无后台悬空线程或远程 socket 连接泄漏
"""

from __future__ import annotations

import atexit
import threading
from typing import Callable


class AppLifecycleRegistry:
    """线程安全的全局可回收资源注册表（幂等执行）。"""

    _lock = threading.RLock()
    _cleanup_callbacks: dict[str, Callable[[], None]] = {}
    _cleanup_priorities: dict[str, int] = {}
    _atexit_registered = False

    @classmethod
    def register(cls, key: str, callback: Callable[[], None], *, priority: int = 50) -> None:
        if not key or not callable(callback):
            return
        with cls._lock:
            cls._cleanup_callbacks[key] = callback
            cls._cleanup_priorities[key] = int(priority)
            if not cls._atexit_registered:
                cls._atexit_registered = True
                atexit.register(cls.shutdown_all)

    @classmethod
    def unregister(cls, key: str) -> None:
        with cls._lock:
            cls._cleanup_callbacks.pop(key, None)
            cls._cleanup_priorities.pop(key, None)

    @classmethod
    def active_keys(cls) -> list[str]:
        with cls._lock:
            return list(cls._cleanup_callbacks.keys())

    @classmethod
    def shutdown_all(cls) -> None:
        with cls._lock:
            items = list(enumerate(cls._cleanup_callbacks.items()))
            priorities = dict(cls._cleanup_priorities)
            cls._cleanup_callbacks.clear()
            cls._cleanup_priorities.clear()
        # 优先级数值越小越先关闭（网关/MCP 10 -> 队列 20 -> 默认/引擎 50 -> 临时目录清理 100）；同优先级按 LIFO 逆序
        items.sort(key=lambda entry: (priorities.get(entry[1][0], 50), -entry[0]))
        for _, (_, fn) in items:
            try:
                fn()
            except Exception:
                pass


def is_control_mounted(ctrl) -> bool:
    """检查 Flet 控件当前是否仍挂载在可见页面树上（切换分类卸载槽位后返回 False）。"""
    if ctrl is None:
        return False
    try:
        return getattr(ctrl, "page", None) is not None
    except Exception:
        return False


def close_dialog(page, dialog=None) -> bool:
    """安全关闭指定弹窗（或栈顶非 SnackBar 弹窗），避免 Flet 1.0.5 中 pop_dialog() 误关顶层 SnackBar。"""
    if page is None:
        return False
    try:
        import flet as ft

        if dialog is not None:
            if getattr(dialog, "open", False):
                dialog.open = False
                try:
                    dialog.update()
                except Exception:
                    pass
                return True
            return False

        dialogs_ctrl = getattr(page, "_dialogs", None)
        controls = getattr(dialogs_ctrl, "controls", None)
        if controls:
            for dlg in reversed(controls):
                if getattr(dlg, "open", False) and not isinstance(dlg, ft.SnackBar):
                    dlg.open = False
                    try:
                        dlg.update()
                    except Exception:
                        pass
                    return True
            return False

        # Fallback for mock pages without _dialogs stack
        pop_fn = getattr(page, "pop_dialog", None)
        if callable(pop_fn):
            return pop_fn() is not None
    except Exception:
        pass
    return False


def reap_orphan_macos_flet_clients() -> int:
    """清理 macOS 开发模式下因后端进程强制终止而遗留的孤儿 Flet.app 窗口进程。"""
    import os
    import sys

    if sys.platform != "darwin":
        return 0
    try:
        import psutil

        live_open_args: list[str] = []
        flet_candidates: list[tuple[psutil.Process, list[str]]] = []

        for p in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = p.info.get("cmdline") or []
                if not cmd:
                    continue
                exe = cmd[0]
                joined = " ".join(cmd)
                if exe == "open" and "Flet.app" in joined and "-args" in cmd:
                    idx = cmd.index("-args")
                    if idx + 1 < len(cmd):
                        live_open_args.append(cmd[idx + 1].lstrip("/"))
                elif "Flet.app/Contents/MacOS/Flet" in exe:
                    flet_candidates.append((p, cmd))
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
                continue

        reaped = 0
        for proc, cmd in flet_candidates:
            sock_arg = cmd[1].lstrip("/") if len(cmd) > 1 else ""
            if sock_arg and any(sock_arg == live or sock_arg.endswith(live) for live in live_open_args):
                continue
            try:
                proc.terminate()
                reaped += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return reaped
    except Exception:
        return 0


