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
    _atexit_registered = False

    @classmethod
    def register(cls, key: str, callback: Callable[[], None]) -> None:
        if not key or not callable(callback):
            return
        with cls._lock:
            cls._cleanup_callbacks[key] = callback
            if not cls._atexit_registered:
                cls._atexit_registered = True
                atexit.register(cls.shutdown_all)

    @classmethod
    def unregister(cls, key: str) -> None:
        with cls._lock:
            cls._cleanup_callbacks.pop(key, None)

    @classmethod
    def active_keys(cls) -> list[str]:
        with cls._lock:
            return list(cls._cleanup_callbacks.keys())

    @classmethod
    def shutdown_all(cls) -> None:
        with cls._lock:
            items = list(cls._cleanup_callbacks.items())
            cls._cleanup_callbacks.clear()
        for _, fn in reversed(items):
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

