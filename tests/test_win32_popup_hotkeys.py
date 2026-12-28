# -*- coding: utf-8 -*-
"""Windows 64 位剪贴板/便签原生浮窗及全局热键生命周期回归测试。"""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import threading
import time

from PIL import Image
import pytest


class _IsolatedConfig:
    """纯内存隔离配置桩，避免污染用户真实 config.dat。"""

    def __init__(self, data_dir: Path, values: dict | None = None) -> None:
        self._dir = data_dir
        self._data = dict(values or {})

    def get_data_dir(self) -> Path:
        return self._dir

    def get_config_value(self, key: str, default=None):
        return self._data.get(key, default)

    def set_config_value(self, key: str, value) -> bool:
        self._data[key] = value
        return True

    def save_config(self) -> bool:
        return True


def test_win32_popups_avoid_invalid_lparam_cast_and_delay_show() -> None:
    """静态回归守卫：禁止 ctypes.cast(..., wintypes.LPARAM) 与未就绪前 WS_VISIBLE。"""
    repo_root = Path(__file__).resolve().parent.parent
    clip_src = (repo_root / "src" / "utils" / "clipboard_popup.py").read_text(encoding="utf-8")
    note_src = (repo_root / "src" / "utils" / "notepad_popup.py").read_text(encoding="utf-8")
    hk_src = (repo_root / "src" / "services" / "global_hotkey_service.py").read_text(encoding="utf-8")

    assert "ctypes.cast(cue_buf, wintypes.LPARAM)" not in clip_src
    assert "ctypes.addressof(cue_buf)" in clip_src
    assert "WS_POPUP | WS_VISIBLE" not in clip_src
    assert "WS_POPUP | WS_VISIBLE" not in note_src
    assert "AllowSetForegroundWindow" in hk_src


def _wait_for_active_hwnd(getter, timeout: float = 2.0) -> int | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = getter()
        if hwnd:
            return int(hwnd)
        time.sleep(0.02)
    return None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 原生 Win32 浮窗实机回归测试")
def test_win32_clipboard_popup_stays_open_handles_grace_and_dismisses(tmp_path: Path, monkeypatch) -> None:
    """验证 Windows 剪贴板浮窗不会闪退、启动宽限期内忽略瞬时失焦、支持关闭与宽限期后失焦自动收起。"""
    from ctypes import wintypes
    from utils import clipboard_popup as cp

    # HWND 在控件初始化之前就已公布。等到显示完成再计时，测试期间不请求前台焦点。
    shown = threading.Event()
    monkeypatch.setattr("utils.win32_popup_utils.force_foreground_and_focus", lambda *a, **kw: shown.set())

    WM_ACTIVATE = 0x0006
    WA_INACTIVE = 0
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL

    img_path = tmp_path / "sample.png"
    Image.new("RGBA", (96, 64), (48, 128, 224, 255)).save(img_path)

    items = [
        {
            "id": "txt-1",
            "kind": "text",
            "content": "hello win32 clipboard popup",
            "pinned": True,
            "created_at": "2026-12-09 17:00:00",
        },
        {
            "id": "img-1",
            "kind": "image",
            "image_path": str(img_path),
            "thumb_path": str(img_path),
            "image_width": 96,
            "image_height": 64,
            "image_bytes": img_path.stat().st_size,
            "created_at": "2026-12-09 17:01:00",
        },
    ]

    # 场景 1：打开 -> 宽限期内收到 WA_INACTIVE 不会闪退 -> 主动收起
    res_box: dict = {}
    err_box: list[BaseException] = []

    def _run_popup() -> None:
        try:
            res_box["res"] = cp._show_win32_popup(
                items,
                title="剪贴板",
                hotkey_hint="Ctrl+Shift+V",
                auto_paste=True,
                can_auto_paste=True,
            )
        except BaseException as exc:
            err_box.append(exc)

    th = threading.Thread(target=_run_popup, daemon=True)
    th.start()
    try:
        hwnd = _wait_for_active_hwnd(lambda: cp._ACTIVE_WIN32_HWND, timeout=2.0)
        assert hwnd is not None, f"剪贴板浮窗未能成功创建，异常={err_box!r}"
        assert not err_box
        assert shown.wait(2.0)

        # 启动后 50ms 内模拟系统瞬时 WA_INACTIVE，不应关闭浮窗
        time.sleep(0.05)
        user32.SendMessageW(hwnd, WM_ACTIVATE, WA_INACTIVE, 0)
        time.sleep(0.15)
        assert th.is_alive(), "启动宽限期内收到瞬时 WA_INACTIVE 不应闪退关闭"
        assert user32.IsWindow(hwnd)

        # 主动调用 dismiss（等价于再次按下全局快捷键）
        assert cp.dismiss_active_clipboard_popup() is True
        th.join(timeout=3.0)
        assert not th.is_alive()
        assert not err_box
        assert res_box.get("res") == {"action": "cancel", "auto_paste": True}
        assert cp._ACTIVE_WIN32_HWND is None
    finally:
        if th.is_alive():
            cp.dismiss_active_clipboard_popup()
            th.join(timeout=3.0)

    # 场景 2：超过 0.30s 宽限期后，外部失焦 WA_INACTIVE 正常自动收起
    res_box2: dict = {}
    err_box2: list[BaseException] = []

    def _run_popup2() -> None:
        try:
            res_box2["res"] = cp._show_win32_popup(
                items,
                title="剪贴板",
                hotkey_hint="Ctrl+Shift+V",
                auto_paste=False,
                can_auto_paste=True,
            )
        except BaseException as exc:
            err_box2.append(exc)

    shown.clear()
    th2 = threading.Thread(target=_run_popup2, daemon=True)
    th2.start()
    try:
        hwnd2 = _wait_for_active_hwnd(lambda: cp._ACTIVE_WIN32_HWND, timeout=2.0)
        assert hwnd2 is not None, f"二次打开浮窗失败，异常={err_box2!r}"
        assert shown.wait(2.0)
        time.sleep(0.38)
        assert th2.is_alive()
        user32.SendMessageW(hwnd2, WM_ACTIVATE, WA_INACTIVE, 0)
        th2.join(timeout=3.0)
        assert not th2.is_alive()
        assert not err_box2
        assert res_box2.get("res") == {"action": "cancel", "auto_paste": False}
        assert cp._ACTIVE_WIN32_HWND is None
    finally:
        if th2.is_alive():
            cp.dismiss_active_clipboard_popup()
            th2.join(timeout=3.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 原生 Win32 便签浮窗实机回归测试")
def test_win32_notepad_popup_stays_open_handles_grace_and_dismisses(tmp_path: Path) -> None:
    """验证 Windows 随手记事本浮窗启动宽限期防抖与关闭清理正常。"""
    from ctypes import wintypes
    from utils import notepad_popup as np_mod

    WM_ACTIVATE = 0x0006
    WA_INACTIVE = 0
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    store_path = tmp_path / "notes.json"
    res_box: dict = {}
    err_box: list[BaseException] = []

    def _run_note() -> None:
        try:
            res_box["res"] = np_mod._show_win32_notepad(
                store_path,
                title="随手记",
                hotkey_hint="Ctrl+Shift+N",
            )
        except BaseException as exc:
            err_box.append(exc)

    th = threading.Thread(target=_run_note, daemon=True)
    th.start()
    try:
        hwnd = _wait_for_active_hwnd(lambda: np_mod._ACTIVE_WIN32_HWND, timeout=2.0)
        assert hwnd is not None, f"便签浮窗未能成功创建，异常={err_box!r}"
        time.sleep(0.05)
        user32.SendMessageW(hwnd, WM_ACTIVATE, WA_INACTIVE, 0)
        time.sleep(0.15)
        assert th.is_alive(), "便签浮窗在启动宽限期内不应因瞬时失焦闪退"

        assert np_mod.dismiss_active_notepad_popup() is True
        th.join(timeout=3.0)
        assert not th.is_alive()
        assert not err_box
        assert (res_box.get("res") or {}).get("action") == "saved"
        assert np_mod._ACTIVE_WIN32_HWND is None
    finally:
        if th.is_alive():
            np_mod.dismiss_active_notepad_popup()
            th.join(timeout=3.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 全局热键注册与浮窗切换实机测试")
def test_win32_global_hotkey_service_register_and_toggle_clipboard_popup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """验证 Win32 RegisterHotKey 注册与 WM_HOTKEY 消息派发可稳定呼出并二次切换收起剪贴板浮窗。"""
    from ctypes import wintypes
    import types
    from services.global_hotkey_service import GlobalHotkeyService
    from utils import clipboard_popup as cp

    # 无 flet 的轻量 Python 环境回退桩；完整环境直接使用真实 ClipboardHistoryService
    try:
        from services.platform_productivity_service import ClipboardHistoryService  # noqa: F401
    except ModuleNotFoundError:
        class _StubClipboardService:
            def __init__(self, _cfg) -> None:
                self._items = [
                    {
                        "id": "stub-1",
                        "kind": "text",
                        "content": "hotkey dispatch verification",
                        "pinned": False,
                        "created_at": "2026-12-09 17:10:00",
                    }
                ]

            def capture_system_clipboard_once(self):
                return None

            def list_entries(self):
                return list(self._items)

            @staticmethod
            def can_auto_paste() -> bool:
                return True

        stub_mod = types.ModuleType("services.platform_productivity_service")
        stub_mod.ClipboardHistoryService = _StubClipboardService
        monkeypatch.setitem(sys.modules, "services.platform_productivity_service", stub_mod)

    cfg = _IsolatedConfig(
        tmp_path,
        {
            "ocr_hotkey_enabled": False,
            "screen_record_hotkey_enabled": False,
            "ocr_translate_hotkey_enabled": False,
            "notepad_hotkey_enabled": False,
            "clipboard_hotkey_enabled": True,
            # 使用冷门组合键避免与本机其它软件冲突
            "clipboard_hotkey": {"ctrl": True, "alt": True, "shift": True, "key": "F11"},
            "clipboard_auto_paste": True,
        },
    )
    user32 = ctypes.windll.user32
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    WM_HOTKEY = 0x0312

    svc = GlobalHotkeyService(cfg)
    try:
        assert svc.start() is True
        assert svc.is_running is True
        assert svc._hotkey_thread_id is not None

        # 第 1 次 WM_HOTKEY：走完整 Win32 hotkey_loop -> AllowSetForegroundWindow -> 弹出浮窗
        assert user32.PostThreadMessageW(int(svc._hotkey_thread_id), WM_HOTKEY, svc.HOTKEY_CLIPBOARD, 0)
        hwnd = _wait_for_active_hwnd(lambda: cp._ACTIVE_WIN32_HWND, timeout=2.5)
        assert hwnd is not None
        time.sleep(0.35)
        assert cp._ACTIVE_WIN32_HWND == hwnd

        # 第 2 次 WM_HOTKEY：再次触发热键应自动收起浮窗并释放锁
        assert user32.PostThreadMessageW(int(svc._hotkey_thread_id), WM_HOTKEY, svc.HOTKEY_CLIPBOARD, 0)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and cp._ACTIVE_WIN32_HWND is not None:
            time.sleep(0.02)
        assert cp._ACTIVE_WIN32_HWND is None
    finally:
        cp.dismiss_active_clipboard_popup()
        svc.stop()
        assert svc.is_running is False
