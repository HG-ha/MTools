# -*- coding: utf-8 -*-
"""极简跨平台系统级随手记事本悬浮便签（零新增依赖）。

设计目标：
- 呼出即写：按全局快捷键（默认 Ctrl+Shift+N / ⌃+⇧+N）即在光标所在屏幕弹出干净便签，光标自动落于文末；
- 极简顶栏：仅保留「便签切换 + 新建(+)」与右侧「置顶 / 复制 / 展开」三枚清爽按钮，拖动顶栏可任意移动位置；
- 实时自动保存：每输入一字自动原子落盘，按 Esc、失焦（未开启置顶时）或再次按全局快捷键即收起并归还焦点；
- Windows 64 位安全 + 双缓冲无闪烁 + 高分屏 DPI 缩放 + Win11 原生圆角 + Ctrl+A/N/S/Enter 全快捷键支持；
- macOS 原生暗色圆角 NSPanel + ⌘A/C/V/X/Z/N/↩ 全快捷键支持。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional

from services.notepad_service import NotepadService
from utils.logger import logger

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_WIN32_HWND: Optional[int] = None
_ACTIVE_MAC_PROC: Optional[subprocess.Popen] = None
_ACTIVE_MAC_CTRL: Any = None


def compute_notepad_topbar_layout(
    width: float,
    *,
    scale: float = 1.0,
) -> dict[str, tuple[float, float, float, float]]:
    """计算随手记事本悬浮窗顶栏布局矩形 (x1, y1, x2, y2)，顶部原点向下。

    顶部抓手带 y = [4*s, 8*s] 与下方工具按钮行 y = [18*s, 42*s] 保持 10*s 垂直净距，杜绝任何重叠。
    """
    s = float(scale)
    w = float(width)
    pad = 10.0 * s
    grip_w = 40.0 * s
    return {
        "grip": ((w - grip_w) * 0.5, 4.0 * s, (w + grip_w) * 0.5, 8.0 * s),
        "prev_btn": (pad, 18.0 * s, pad + 24.0 * s, 42.0 * s),
        "title_pill": (pad + 26.0 * s, 18.0 * s, pad + 168.0 * s, 42.0 * s),
        "next_btn": (pad + 170.0 * s, 18.0 * s, pad + 194.0 * s, 42.0 * s),
        "new_btn": (pad + 198.0 * s, 18.0 * s, pad + 228.0 * s, 42.0 * s),
        "pin_btn": (w - pad - 156.0 * s, 18.0 * s, w - pad - 104.0 * s, 42.0 * s),
        "copy_btn": (w - pad - 100.0 * s, 18.0 * s, w - pad - 52.0 * s, 42.0 * s),
        "open_btn": (w - pad - 48.0 * s, 18.0 * s, w - pad, 42.0 * s),
    }


def dismiss_active_notepad_popup() -> bool:
    """若随手记事本浮窗当前已打开，主动保存并收起（支持再次按下全局快捷键开关便签）。"""
    with _ACTIVE_LOCK:
        hwnd = _ACTIVE_WIN32_HWND
        proc = _ACTIVE_MAC_PROC
        ctrl = _ACTIVE_MAC_CTRL

    if sys.platform == "win32" and hwnd:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            WM_CLOSE = 0x0010
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return True
        except Exception:
            return False

    if sys.platform == "darwin":
        if ctrl is not None:
            try:
                from Foundation import NSOperationQueue
                NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.closeAndSave())
                return True
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                return True
            except Exception:
                pass
    return False


def show_notepad_popup(
    store_path: Path,
    *,
    title: str = "随手记",
    hotkey_hint: str = "",
) -> Optional[Dict[str, Any]]:
    """弹出系统级随手记事本悬浮窗口。"""
    if sys.platform == "darwin":
        return _show_macos_notepad(Path(store_path), title=title, hotkey_hint=hotkey_hint)
    if sys.platform == "win32":
        return _show_win32_notepad(Path(store_path), title=title, hotkey_hint=hotkey_hint)
    return {"action": "open_full"}


# ═══════════════════════════════════════════════════════════════════
#  macOS 原生极简 NSPanel 悬浮便签（PyObjC）
# ═══════════════════════════════════════════════════════════════════

_MAC_NOTEPAD_LOCK = threading.Lock()
_MAC_NOTEPAD_CLASSES: Optional[tuple] = None


def _show_macos_notepad(
    store_path: Path,
    *,
    title: str,
    hotkey_hint: str,
) -> Optional[Dict[str, Any]]:
    global _ACTIVE_MAC_PROC
    try:
        from AppKit import NSApplication
    except ImportError:
        return {"action": "open_full"}

    app = NSApplication.sharedApplication()
    if app is not None and app.isRunning():
        return _run_macos_notepad_embedded(store_path, title=title, hotkey_hint=hotkey_hint)

    payload = json.dumps(
        {
            "store_path": str(store_path),
            "title": title,
            "hotkey_hint": hotkey_hint,
        },
        ensure_ascii=False,
    )
    src_dir = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else src_dir

    proc: Optional[subprocess.Popen] = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "utils.notepad_popup"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        with _ACTIVE_LOCK:
            _ACTIVE_MAC_PROC = proc
        out_bytes, _ = proc.communicate(payload.encode("utf-8"), timeout=3600)
        out = out_bytes.decode("utf-8", errors="replace").strip()
        if not out:
            return None
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                return json.loads(line)
        return None
    except Exception as ex:
        logger.warning(f"macOS 随手记事本浮窗子进程执行失败: {ex}")
        return None
    finally:
        with _ACTIVE_LOCK:
            if _ACTIVE_MAC_PROC is proc:
                _ACTIVE_MAC_PROC = None


def _ensure_macos_notepad_classes():
    global _MAC_NOTEPAD_CLASSES
    with _MAC_NOTEPAD_LOCK:
        if _MAC_NOTEPAD_CLASSES is not None:
            return _MAC_NOTEPAD_CLASSES

        import objc
        from AppKit import NSBezierPath, NSColor, NSPanel, NSView
        from Foundation import NSObject

        try:
            PanelCls = objc.lookUpClass("MToolsNotepadPanelV2")
            BgCls = objc.lookUpClass("MToolsNotepadBgViewV2")
            CtrlCls = objc.lookUpClass("MToolsNotepadControllerV2")
            _MAC_NOTEPAD_CLASSES = (PanelCls, BgCls, CtrlCls)
            return _MAC_NOTEPAD_CLASSES
        except Exception:
            pass

        _NSCommandKeyMask = 1 << 20
        _NSShiftKeyMask = 1 << 17

        class MToolsNotepadPanelV2(NSPanel):
            def canBecomeKeyWindow(self):
                return True

            def canBecomeMainWindow(self):
                return True

            def sendEvent_(self, event):
                try:
                    if event.type() == 10:  # NSEventTypeKeyDown
                        kc = event.keyCode()
                        flags = event.modifierFlags()
                        ctrl = getattr(self, "_controller", None)
                        has_cmd = bool(flags & _NSCommandKeyMask)
                        has_shift = bool(flags & _NSShiftKeyMask)

                        if ctrl is not None:
                            if kc == 53:  # Esc
                                ctrl.closeAndSave()
                                return
                            if has_cmd and kc == 45:  # Cmd+N -> 新建便签
                                ctrl.onNewNote_(None)
                                return
                            if has_cmd and kc in (36, 76):  # Cmd+Return -> 复制并收起
                                ctrl.onCopyAndClose_(None)
                                return
                            if has_cmd and kc == 1:  # Cmd+S -> 保存
                                ctrl.saveCurrentNote()
                                return
                            if has_cmd and kc == 33:  # Cmd+[ -> 上一篇
                                ctrl.stepNote_(-1)
                                return
                            if has_cmd and kc == 30:  # Cmd+] -> 下一篇
                                ctrl.stepNote_(1)
                                return
                            if has_cmd:
                                responder = self.firstResponder()
                                if responder is not None:
                                    if kc == 0:
                                        responder.selectAll_(None)
                                        return
                                    if kc == 8:
                                        responder.copy_(None)
                                        return
                                    if kc == 9:
                                        responder.paste_(None)
                                        return
                                    if kc == 7:
                                        responder.cut_(None)
                                        return
                                    if kc == 6:
                                        um = responder.undoManager()
                                        if um is not None:
                                            if has_shift:
                                                um.redo()
                                            else:
                                                um.undo()
                                            return
                except Exception:
                    pass
                objc.super(MToolsNotepadPanelV2, self).sendEvent_(event)

        class MToolsNotepadBgViewV2(NSView):
            def mouseDown_(self, event):
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)
                else:
                    objc.super(MToolsNotepadBgViewV2, self).mouseDown_(event)

            def drawRect_(self, dirty):
                from Foundation import NSMakeRect
                bounds = self.bounds()
                path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 14.0, 14.0)
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.095, 0.106, 0.133, 0.97).setFill()
                path.fill()
                NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 1.0, 1.0, 0.13).setStroke()
                path.setLineWidth_(1.0)
                path.stroke()

                # 顶部独立抓手带（居中圆角横条，下方留足 12px 净距后再排布工具按钮）
                grip_rc = NSMakeRect((bounds.size.width - 40.0) * 0.5, bounds.size.height - 9.0, 40.0, 4.0)
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.28).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(grip_rc, 2.0, 2.0).fill()

                # 编辑区圆角底衬
                ed_rc = NSMakeRect(10.0, 28.0, bounds.size.width - 20.0, bounds.size.height - 82.0)
                ed_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(ed_rc, 9.0, 9.0)
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.125, 0.141, 0.176, 1.0).setFill()
                ed_path.fill()

        class MToolsNotepadControllerV2(NSObject):
            def initWithStore_title_hint_done_result_standalone_(
                self, store_path, title, hint, done_event, result_box, standalone
            ):
                self = objc.super(MToolsNotepadControllerV2, self).init()
                if self is None:
                    return None
                self._svc = NotepadService(store_path=Path(store_path))
                self._title = title
                self._hint = hint
                self._done_event = done_event
                self._result_box = result_box
                self._standalone = standalone
                self._closed = False
                self._pin_on_top = False
                self._suppress_change = False
                self._prev_app = None
                self._panel = None
                self._text_view = None
                self._note_popup = None
                self._pin_btn = None
                self._status_left = None
                self._status_right = None
                self._current_note_id = ""
                return self

            @objc.python_method
            def _update_status_text(self, text: str, state_label: str = "自动保存"):
                if self._status_left is not None:
                    self._status_left.setStringValue_(f"{state_label}  ·  {len(text)} 字")
                if self._status_right is not None:
                    self._status_right.setStringValue_(
                        "置顶中 · Esc 收起" if self._pin_on_top else "⌘N 新建 · Esc 收起"
                    )

            @objc.python_method
            def _reload_note_menu(self):
                if self._note_popup is None:
                    return
                self._note_popup.removeAllItems()
                notes = self._svc.list_notes()
                sel_idx = 0
                for idx, n in enumerate(notes):
                    prefix = "★ " if n.get("pinned") else ""
                    label = f"{prefix}{n.get('display_title') or '随手便签'}"
                    self._note_popup.addItemWithTitle_(label[:24])
                    item = self._note_popup.lastItem()
                    if item is not None:
                        item.setRepresentedObject_(n["id"])
                    if n["id"] == self._current_note_id:
                        sel_idx = idx
                if notes:
                    self._note_popup.selectItemAtIndex_(sel_idx)

            @objc.python_method
            def _load_note_into_editor(self, note: Dict[str, Any]):
                self._current_note_id = note["id"]
                self._svc.set_active_note(self._current_note_id)
                self._suppress_change = True
                try:
                    txt = note.get("content") or ""
                    if self._text_view is not None:
                        self._text_view.setString_(txt)
                    self._update_status_text(txt, state_label="自动保存")
                    self._reload_note_menu()
                finally:
                    self._suppress_change = False

            def saveCurrentNote(self):
                if not self._current_note_id or self._text_view is None:
                    return
                txt = str(self._text_view.string() or "")
                self._svc.update_note(self._current_note_id, content=txt, notify=False)
                self._update_status_text(txt, state_label="已保存")
                self._reload_note_menu()

            def textDidChange_(self, _notification):
                if self._suppress_change:
                    return
                self.saveCurrentNote()

            def stepNote_(self, delta):
                self.saveCurrentNote()
                notes = self._svc.list_notes()
                if len(notes) <= 1:
                    return
                ids = [n["id"] for n in notes]
                cur_i = ids.index(self._current_note_id) if self._current_note_id in ids else 0
                nxt = notes[(cur_i + int(delta)) % len(notes)]
                self._load_note_into_editor(nxt)

            def onSelectNote_(self, sender):
                self.saveCurrentNote()
                item = sender.selectedItem()
                if item is not None:
                    nid = str(item.representedObject() or "")
                    note = self._svc.get_note(nid)
                    if note is not None:
                        self._load_note_into_editor(note)
                        if self._panel is not None and self._text_view is not None:
                            self._panel.makeFirstResponder_(self._text_view)

            def onNewNote_(self, _sender):
                self.saveCurrentNote()
                created = self._svc.create_note(title="", content="")
                self._load_note_into_editor(created)
                if self._panel is not None and self._text_view is not None:
                    self._panel.makeFirstResponder_(self._text_view)

            def onTogglePin_(self, _sender):
                self._pin_on_top = not self._pin_on_top
                if self._pin_btn is not None:
                    self._pin_btn.setTitle_("已置顶" if self._pin_on_top else "置顶")
                txt = str(self._text_view.string() or "") if self._text_view is not None else ""
                self._update_status_text(txt, state_label="已固定在桌面" if self._pin_on_top else "自动保存")

            def onCopyNote_(self, _sender):
                self.saveCurrentNote()
                if self._text_view is None:
                    return
                txt = str(self._text_view.string() or "")
                from AppKit import NSPasteboard, NSPasteboardTypeString
                pb = NSPasteboard.generalPasteboard()
                pb.clearContents()
                pb.setString_forType_(txt, NSPasteboardTypeString)
                self._update_status_text(txt, state_label="已复制到剪贴板")

            def onCopyAndClose_(self, _sender):
                self.saveCurrentNote()
                txt = str(self._text_view.string() or "") if self._text_view is not None else ""
                self.finishWithResult_(
                    {"action": "copy", "note_id": self._current_note_id, "content": txt}
                )

            def onOpenFull_(self, _sender):
                self.saveCurrentNote()
                self.finishWithResult_(
                    {"action": "open_full", "note_id": self._current_note_id}
                )

            def closeAndSave(self):
                self.saveCurrentNote()
                self.finishWithResult_(
                    {"action": "saved", "note_id": self._current_note_id}
                )

            def windowDidResignKey_(self, _notification):
                if not self._pin_on_top:
                    self.closeAndSave()

            @objc.python_method
            def finishWithResult_(self, res: Optional[Dict[str, Any]]):
                if self._closed:
                    return
                self._closed = True
                self._result_box[0] = res
                try:
                    if self._panel is not None:
                        self._panel.orderOut_(None)
                except Exception:
                    pass
                if (not res or res.get("action") != "open_full") and self._prev_app is not None:
                    try:
                        self._prev_app.activateWithOptions_(1 << 1)
                    except Exception:
                        pass
                if self._done_event is not None:
                    self._done_event.set()
                if self._standalone:
                    from AppKit import NSApplication, NSEvent
                    from Foundation import NSPoint
                    NSApplication.sharedApplication().stop_(None)
                    ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                        15, NSPoint(0, 0), 0, 0, 0, None, 0, 0, 0
                    )
                    if ev is not None:
                        NSApplication.sharedApplication().postEvent_atStart_(ev, True)

        _MAC_NOTEPAD_CLASSES = (MToolsNotepadPanelV2, MToolsNotepadBgViewV2, MToolsNotepadControllerV2)
        return _MAC_NOTEPAD_CLASSES


def _build_and_show_macos_notepad(
    store_path: Path,
    *,
    title: str,
    hotkey_hint: str,
    done_event: Optional[threading.Event] = None,
    result_box: list,
    standalone: bool,
):
    from AppKit import (
        NSAppearance,
        NSApplication,
        NSBackingStoreBuffered,
        NSBezelStyleRounded,
        NSButton,
        NSColor,
        NSEvent,
        NSFloatingWindowLevel,
        NSFont,
        NSPopUpButton,
        NSScreen,
        NSScrollView,
        NSTextField,
        NSTextView,
        NSWindowCollectionBehaviorCanJoinAllSpaces,
        NSWindowCollectionBehaviorFullScreenAuxiliary,
        NSWindowStyleMaskBorderless,
    )
    from Foundation import NSMakeRect, NSSize

    PanelCls, BgCls, CtrlCls = _ensure_macos_notepad_classes()

    prev_app = None
    try:
        from AppKit import NSWorkspace
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None and front.processIdentifier() != os.getpid():
            prev_app = front
    except Exception:
        pass

    ctrl = CtrlCls.alloc().initWithStore_title_hint_done_result_standalone_(
        str(store_path), title, hotkey_hint, done_event, result_box, standalone
    )
    ctrl._prev_app = prev_app

    win_w, win_h = 440.0, 346.0
    mouse = NSEvent.mouseLocation()
    screen = NSScreen.mainScreen()
    for sc in NSScreen.screens() or []:
        fr = sc.frame()
        if fr.origin.x <= mouse.x <= fr.origin.x + fr.size.width and fr.origin.y <= mouse.y <= fr.origin.y + fr.size.height:
            screen = sc
            break
    vis = screen.visibleFrame() if screen is not None else NSMakeRect(100, 100, 1280, 800)
    wx = max(vis.origin.x + 16, min(mouse.x - win_w * 0.45, vis.origin.x + vis.size.width - win_w - 16))
    wy = max(vis.origin.y + 16, min(mouse.y - win_h + 34, vis.origin.y + vis.size.height - win_h - 16))

    panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(wx, wy, win_w, win_h),
        NSWindowStyleMaskBorderless,
        NSBackingStoreBuffered,
        False,
    )
    panel._controller = ctrl
    ctrl._panel = panel
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setLevel_(NSFloatingWindowLevel + 4)
    panel.setFloatingPanel_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setMovableByWindowBackground_(True)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
    )
    panel.setDelegate_(ctrl)
    try:
        dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
        if dark is not None:
            panel.setAppearance_(dark)
    except Exception:
        pass

    bg = BgCls.alloc().initWithFrame_(NSMakeRect(0, 0, win_w, win_h))
    panel.setContentView_(bg)

    # 极简顶栏（上方留出 18px 独立拖动手柄带）：左侧 [便签选择下拉] [+]，右侧 [置顶] [复制] [展开]
    note_popup = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(10, win_h - 46, 188, 25), False)
    note_popup.setFont_(NSFont.systemFontOfSize_(12.0))
    note_popup.setTarget_(ctrl)
    note_popup.setAction_("onSelectNote:")
    bg.addSubview_(note_popup)
    ctrl._note_popup = note_popup

    def _make_btn(x: float, w: float, label: str, action: str):
        b = NSButton.alloc().initWithFrame_(NSMakeRect(x, win_h - 45, w, 24))
        b.setTitle_(label)
        b.setBezelStyle_(NSBezelStyleRounded)
        b.setFont_(NSFont.systemFontOfSize_(11.5))
        b.setTarget_(ctrl)
        b.setAction_(action)
        bg.addSubview_(b)
        return b

    _make_btn(202, 34, "+", "onNewNote:")
    ctrl._pin_btn = _make_btn(win_w - 158, 50, "置顶", "onTogglePin:")
    _make_btn(win_w - 106, 46, "复制", "onCopyNote:")
    _make_btn(win_w - 58, 48, "展开", "onOpenFull:")

    # 干净无边框多行编辑画布
    scroll_frame = NSMakeRect(14, 32, win_w - 28, win_h - 90)
    scroll = NSScrollView.alloc().initWithFrame_(scroll_frame)
    scroll.setHasVerticalScroller_(True)
    scroll.setDrawsBackground_(False)
    scroll.setBorderType_(0)

    tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, scroll_frame.size.width, scroll_frame.size.height))
    tv.setMinSize_(NSSize(0.0, scroll_frame.size.height))
    tv.setMaxSize_(NSSize(1e7, 1e7))
    tv.setVerticallyResizable_(True)
    tv.setHorizontallyResizable_(False)
    tv.setAutoresizingMask_(2)
    if tv.textContainer() is not None:
        tv.textContainer().setContainerSize_(NSSize(scroll_frame.size.width, 1e7))
        tv.textContainer().setWidthTracksTextView_(True)
    tv.setRichText_(False)
    tv.setAllowsUndo_(True)
    tv.setAutomaticQuoteSubstitutionEnabled_(False)
    tv.setAutomaticDashSubstitutionEnabled_(False)
    tv.setDrawsBackground_(False)
    tv.setTextColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.94, 0.96, 0.99, 1.0))
    tv.setInsertionPointColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.40, 0.68, 1.0, 1.0))
    tv.setFont_(NSFont.systemFontOfSize_(13.5))
    tv.setTextContainerInset_(NSSize(6.0, 6.0))
    tv.setDelegate_(ctrl)
    scroll.setDocumentView_(tv)
    bg.addSubview_(scroll)
    ctrl._text_view = tv

    # 极简左右分栏底栏
    status_left = NSTextField.labelWithString_("自动保存  ·  0 字")
    status_left.setFrame_(NSMakeRect(14, 6, 220, 16))
    status_left.setFont_(NSFont.systemFontOfSize_(10.5))
    status_left.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.50, 1.0))
    bg.addSubview_(status_left)
    ctrl._status_left = status_left

    status_right = NSTextField.labelWithString_("⌘N 新建 · Esc 收起")
    status_right.setFrame_(NSMakeRect(win_w - 174, 6, 160, 16))
    status_right.setAlignment_(2)
    status_right.setFont_(NSFont.systemFontOfSize_(10.5))
    status_right.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.46, 1.0))
    bg.addSubview_(status_right)
    ctrl._status_right = status_right

    active_note = ctrl._svc.get_or_create_active_note()
    ctrl._load_note_into_editor(active_note)

    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    panel.makeKeyAndOrderFront_(None)
    panel.makeFirstResponder_(tv)
    txt_len = len(active_note.get("content") or "")
    tv.setSelectedRange_((txt_len, 0))
    return ctrl


def _run_macos_notepad_embedded(
    store_path: Path,
    *,
    title: str,
    hotkey_hint: str,
) -> Optional[Dict[str, Any]]:
    global _ACTIVE_MAC_CTRL
    from Foundation import NSOperationQueue

    done = threading.Event()
    result_box: list[Optional[Dict[str, Any]]] = [None]

    def _show():
        global _ACTIVE_MAC_CTRL
        try:
            ctrl = _build_and_show_macos_notepad(
                store_path,
                title=title,
                hotkey_hint=hotkey_hint,
                done_event=done,
                result_box=result_box,
                standalone=False,
            )
            with _ACTIVE_LOCK:
                _ACTIVE_MAC_CTRL = ctrl
        except Exception as ex:
            logger.error(f"macOS 嵌入式随手记事本浮窗创建失败: {ex}")
            done.set()

    NSOperationQueue.mainQueue().addOperationWithBlock_(_show)
    done.wait(timeout=3600)
    with _ACTIVE_LOCK:
        _ACTIVE_MAC_CTRL = None
    return result_box[0]


def _run_macos_notepad_standalone_cli() -> None:
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    from AppKit import NSApplication
    from Foundation import NSOperationQueue

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)
    result_box: list[Optional[Dict[str, Any]]] = [None]
    ctrl = _build_and_show_macos_notepad(
        Path(data.get("store_path") or "notepad_notes.json"),
        title=data.get("title") or "随手记",
        hotkey_hint=data.get("hotkey_hint") or "",
        result_box=result_box,
        standalone=True,
    )

    def _on_sigterm(_signum, _frame):
        try:
            NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.closeAndSave())
        except Exception:
            os._exit(0)

    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except Exception:
        pass

    app.run()
    if result_box[0] is not None:
        sys.stdout.write(json.dumps(result_box[0], ensure_ascii=False) + "\n")
        sys.stdout.flush()


# ═══════════════════════════════════════════════════════════════════
#  Windows 64 位安全原生极简随手记事本浮窗（ctypes + 双缓冲 GDI）
# ═══════════════════════════════════════════════════════════════════

def _show_win32_notepad(
    store_path: Path,
    *,
    title: str,
    hotkey_hint: str,
) -> Optional[Dict[str, Any]]:
    global _ACTIVE_WIN32_HWND
    try:
        import ctypes
        from ctypes import wintypes
        from utils.win32_popup_utils import (
            PAINTSTRUCT,
            WNDPROC_TYPE,
            Win32ModernCanvas,
            apply_dark_control_theme,
            apply_win11_dark_rounded_window,
            bind_win32_popup_apis,
            compute_win32_popup_rect,
            draw_bgra_dib,
            force_foreground_and_focus,
            restore_foreground_window,
            rgb,
        )
    except Exception as ex:
        logger.warning(f"加载 Win32 记事本浮窗模块失败: {ex}")
        return {"action": "open_full"}

    svc = NotepadService(store_path=store_path)
    note = svc.get_or_create_active_note()

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    bind_win32_popup_apis(user32, gdi32, kernel32)

    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    WS_CHILD = 0x40000000
    WS_VSCROLL = 0x00200000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    ES_MULTILINE = 0x0004
    ES_AUTOVSCROLL = 0x0040
    ES_WANTRETURN = 0x1000
    WM_DESTROY = 0x0002
    WM_ACTIVATE = 0x0006
    WM_PAINT = 0x000F
    WM_CLOSE = 0x0010
    WM_ERASEBKGND = 0x0014
    WM_SETFONT = 0x0030
    WM_KEYDOWN = 0x0100
    WM_SYSKEYDOWN = 0x0104
    WM_NCLBUTTONDOWN = 0x00A1
    WM_COMMAND = 0x0111
    WM_CTLCOLOREDIT = 0x0133
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_MOUSEWHEEL = 0x020A
    EM_SETSEL = 0x00B1
    EM_LINESCROLL = 0x00B6
    EM_GETLINECOUNT = 0x00BA
    EM_GETFIRSTVISIBLELINE = 0x00CE
    EM_SETMARGINS = 0x00D3
    EN_CHANGE = 0x0300
    EN_VSCROLL = 0x0602
    SW_SHOW = 5
    WA_INACTIVE = 0
    HTCAPTION = 2
    VK_RETURN = 0x0D
    VK_CONTROL = 0x11
    VK_ESCAPE = 0x1B
    VK_LEFT = 0x25
    VK_RIGHT = 0x27
    IDC_ARROW = 32512
    TRANSPARENT = 1
    DT_LEFT = 0x0000
    DT_CENTER = 0x0001
    DT_RIGHT = 0x0002
    DT_VCENTER = 0x0004
    DT_SINGLELINE = 0x0020
    DT_END_ELLIPSIS = 0x8000
    DT_NOPREFIX = 0x0800
    SRCCOPY = 0x00CC0020

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC_TYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    prev_hwnd = user32.GetForegroundWindow()
    wx, wy, win_w, win_h, sc = compute_win32_popup_rect(user32, 440, 346)

    def S(px: int) -> int:
        return int(round(px * sc))

    pad = S(10)
    top_h = S(50)
    foot_h = S(26)

    state: Dict[str, Any] = {
        "note_id": note["id"],
        "pinned_top": False,
        "hover_btn": "",
        "status_msg": "自动保存",
        "suppress_change": False,
        "edit_hwnd": None,
        "ready": False,
        "shown_at": 0.0,
        "result": {"action": "saved", "note_id": note["id"]},
        "closed": False,
    }

    BG_RGB = (22, 25, 32)
    EDIT_RGB = (30, 35, 45)
    bg_brush = gdi32.CreateSolidBrush(rgb(*BG_RGB))
    border_brush = gdi32.CreateSolidBrush(rgb(54, 60, 74))
    edit_brush = gdi32.CreateSolidBrush(rgb(*EDIT_RGB))
    btn_brush = gdi32.CreateSolidBrush(rgb(36, 42, 54))
    pin_act_brush = gdi32.CreateSolidBrush(rgb(36, 66, 116))

    font_ui = gdi32.CreateFontW(-S(12), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_edit = gdi32.CreateFontW(-S(14), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_meta = gdi32.CreateFontW(-S(11), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")

    def read_edit_text() -> str:
        eh = state["edit_hwnd"]
        if not eh:
            return ""
        length = user32.GetWindowTextLengthW(eh)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(eh, buf, length + 1)
        return (buf.value or "").replace("\r\n", "\n")

    def set_edit_text(txt: str) -> None:
        eh = state["edit_hwnd"]
        if not eh:
            return
        state["suppress_change"] = True
        try:
            win_txt = (txt or "").replace("\r\n", "\n").replace("\n", "\r\n")
            user32.SetWindowTextW(eh, win_txt)
            end_pos = len(win_txt)
            user32.SendMessageW(eh, EM_SETSEL, end_pos, end_pos)
        finally:
            state["suppress_change"] = False

    def save_now(hwnd=None, status: str = "已保存") -> str:
        txt = read_edit_text()
        svc.update_note(state["note_id"], content=txt, notify=False)
        state["status_msg"] = status
        if hwnd:
            user32.InvalidateRect(hwnd, None, False)
        return txt

    def switch_note_delta(hwnd, delta: int) -> None:
        save_now()
        notes = svc.list_notes()
        if len(notes) <= 1:
            return
        ids = [n["id"] for n in notes]
        cur_i = ids.index(state["note_id"]) if state["note_id"] in ids else 0
        target = notes[(cur_i + delta) % len(notes)]
        state["note_id"] = target["id"]
        svc.set_active_note(target["id"])
        set_edit_text(target.get("content") or "")
        state["status_msg"] = "自动保存"
        user32.InvalidateRect(hwnd, None, False)

    def create_new_note(hwnd) -> None:
        save_now()
        created = svc.create_note(title="", content="")
        state["note_id"] = created["id"]
        set_edit_text("")
        state["status_msg"] = "已新建便签"
        user32.InvalidateRect(hwnd, None, False)
        if state["edit_hwnd"]:
            user32.SetFocus(state["edit_hwnd"])

    def copy_current(hwnd, and_close: bool = False) -> None:
        txt = save_now(hwnd, status="已复制到剪贴板")
        if and_close:
            close_with(hwnd, {"action": "copy", "note_id": state["note_id"], "content": txt})
            return
        from services.platform_productivity_service import ClipboardHistoryService
        ClipboardHistoryService.write_system_clipboard(txt)
        user32.InvalidateRect(hwnd, None, False)

    def close_with(hwnd, res: Dict[str, Any]) -> None:
        if state["closed"]:
            return
        state["closed"] = True
        save_now()
        state["result"] = res
        user32.DestroyWindow(hwnd)

    # 顶栏按钮水平布局坐标（顶部留出独立抓手带，严格零重叠）
    _np_layout = compute_notepad_topbar_layout(float(win_w), scale=sc)

    def _ibox(rc: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        return (int(round(rc[0])), int(round(rc[1])), int(round(rc[2])), int(round(rc[3])))

    grip_box = _ibox(_np_layout["grip"])
    prev_btn_rc = _ibox(_np_layout["prev_btn"])
    title_pill_rc = _ibox(_np_layout["title_pill"])
    next_btn_rc = _ibox(_np_layout["next_btn"])
    new_btn_rc = _ibox(_np_layout["new_btn"])

    open_btn_rc = _ibox(_np_layout["open_btn"])
    copy_btn_rc = _ibox(_np_layout["copy_btn"])
    pin_btn_rc = _ibox(_np_layout["pin_btn"])

    def _in_box(mx: int, my: int, box: tuple[int, int, int, int]) -> bool:
        return box[0] <= mx <= box[2] and box[1] <= my <= box[3]

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_CLOSE:
            close_with(hwnd, {"action": "saved", "note_id": state["note_id"]})
            return 0
        if msg == WM_ACTIVATE:
            if (wparam & 0xFFFF) == WA_INACTIVE and state["ready"] and not state["pinned_top"]:
                if (time.monotonic() - state["shown_at"]) >= 0.30:
                    other_is_child = bool(
                        lparam
                        and (
                            (state["edit_hwnd"] and int(lparam) == int(state["edit_hwnd"]))
                            or user32.IsChild(hwnd, lparam)
                        )
                    )
                    if not other_is_child:
                        close_with(hwnd, {"action": "saved", "note_id": state["note_id"]})
            return 0
        if msg == WM_CTLCOLOREDIT:
            gdi32.SetTextColor(wparam, rgb(240, 244, 250))
            gdi32.SetBkColor(wparam, rgb(*EDIT_RGB))
            return edit_brush
        if msg == WM_COMMAND:
            code = (wparam >> 16) & 0xFFFF
            if code == EN_CHANGE and not state["suppress_change"]:
                save_now(hwnd, status="已保存")
            elif code == EN_VSCROLL:
                user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSEWHEEL:
            if state["edit_hwnd"]:
                delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
                lines = -int(round((delta / 120.0) * 3))
                if lines != 0:
                    user32.SendMessageW(state["edit_hwnd"], EM_LINESCROLL, 0, lines)
                    user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSEMOVE:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            nh = ""
            for bid, brc in (
                ("prev", prev_btn_rc),
                ("title", title_pill_rc),
                ("next", next_btn_rc),
                ("new", new_btn_rc),
                ("pin", pin_btn_rc),
                ("copy", copy_btn_rc),
                ("open", open_btn_rc),
            ):
                if _in_box(mx, my, brc):
                    nh = bid
                    break
            if nh != state["hover_btn"]:
                state["hover_btn"] = nh
                user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if _in_box(mx, my, prev_btn_rc):
                switch_note_delta(hwnd, -1)
                return 0
            if _in_box(mx, my, next_btn_rc) or _in_box(mx, my, title_pill_rc):
                switch_note_delta(hwnd, 1)
                return 0
            if _in_box(mx, my, new_btn_rc):
                create_new_note(hwnd)
                return 0
            if _in_box(mx, my, pin_btn_rc):
                state["pinned_top"] = not state["pinned_top"]
                state["status_msg"] = "已固定在桌面" if state["pinned_top"] else "自动保存"
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if _in_box(mx, my, copy_btn_rc):
                copy_current(hwnd, and_close=False)
                return 0
            if _in_box(mx, my, open_btn_rc):
                save_now()
                close_with(hwnd, {"action": "open_full", "note_id": state["note_id"]})
                return 0
            # 点击顶栏、边距或底栏任意空白处均支持自由拖动浮窗
            if my <= top_h or my >= win_h - foot_h or mx <= pad or mx >= win_w - pad:
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
                return 0
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc_screen = user32.BeginPaint(hwnd, ctypes.byref(ps))
            hdc = gdi32.CreateCompatibleDC(hdc_screen)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, win_w, win_h)
            old_bmp = gdi32.SelectObject(hdc, hbmp)

            # 1. 2x 超采样抗锯齿圆角画布（消除直角按钮与亮白经典滚动条）
            cv_bg = Win32ModernCanvas(win_w, win_h, BG_RGB, ss=2)

            # 顶部圆角抓手胶囊
            cv_bg.round_rect(grip_box, radius=S(2), fill=(76, 86, 106))

            # 顶栏圆角胶囊按钮
            for bid, box, is_act in (
                ("prev", prev_btn_rc, False),
                ("title", title_pill_rc, False),
                ("next", next_btn_rc, False),
                ("new", new_btn_rc, False),
                ("pin", pin_btn_rc, state["pinned_top"]),
                ("copy", copy_btn_rc, False),
                ("open", open_btn_rc, False),
            ):
                is_h = state["hover_btn"] == bid
                if is_act:
                    fill_c = (40, 74, 128) if is_h else (34, 62, 108)
                    bdr_c = (82, 146, 242)
                else:
                    fill_c = (42, 49, 63) if is_h else (31, 36, 46)
                    bdr_c = (66, 76, 96) if is_h else (48, 56, 72)
                cv_bg.round_rect(box, radius=S(7), fill=fill_c, outline=bdr_c, width=1.0)

            # 圆角编辑区卡片 + 按需显示的极简纤细暗色滚动条
            ed_focused = bool(state["edit_hwnd"] and user32.GetFocus() == state["edit_hwnd"])
            cv_bg.round_rect(
                (pad, top_h, win_w - pad, win_h - foot_h),
                radius=S(10),
                fill=EDIT_RGB,
                outline=(68, 124, 214) if ed_focused else (50, 58, 74),
                width=1.0,
            )
            if state["edit_hwnd"]:
                total_lines = max(1, int(user32.SendMessageW(state["edit_hwnd"], EM_GETLINECOUNT, 0, 0)))
                first_vis = max(0, int(user32.SendMessageW(state["edit_hwnd"], EM_GETFIRSTVISIBLELINE, 0, 0)))
                vis_lines = max(1, (win_h - top_h - foot_h - S(16)) // max(14, S(20)))
                if total_lines > vis_lines:
                    cv_bg.scrollbar(
                        win_w - pad - S(4),
                        top_h + S(8),
                        win_h - foot_h - S(8),
                        first_vis,
                        vis_lines,
                        total_lines,
                        bar_width=max(3.0, 3.5 * sc),
                        thumb_color=(86, 98, 122),
                    )

            draw_bgra_dib(gdi32, hdc, 0, 0, win_w, win_h, win_w, win_h, cv_bg.to_bgra_bytes())
            gdi32.SetBkMode(hdc, TRANSPARENT)

            # 2. 原生 ClearType 文字绘制
            notes = svc.list_notes()
            ids = [n["id"] for n in notes]
            cur_idx = (ids.index(state["note_id"]) + 1) if state["note_id"] in ids else 1
            cur_note = svc.get_note(state["note_id"]) or {"display_title": "随手便签"}
            cur_title = cur_note.get("display_title") or "随手便签"
            pill_txt = f"{cur_idx}/{max(1, len(notes))} · {cur_title}"

            gdi32.SelectObject(hdc, font_ui)
            for box, label, col in (
                (prev_btn_rc, "‹", rgb(196, 206, 224)),
                (title_pill_rc, pill_txt, rgb(236, 241, 250)),
                (next_btn_rc, "›", rgb(196, 206, 224)),
                (new_btn_rc, "+", rgb(150, 198, 255)),
                (
                    pin_btn_rc,
                    "已置顶" if state["pinned_top"] else "置顶",
                    rgb(235, 244, 255) if state["pinned_top"] else rgb(206, 214, 228),
                ),
                (copy_btn_rc, "复制", rgb(206, 214, 228)),
                (open_btn_rc, "展开", rgb(150, 198, 255)),
            ):
                gdi32.SetTextColor(hdc, col)
                align = DT_LEFT if box == title_pill_rc else DT_CENTER
                draw_rc = wintypes.RECT(
                    box[0] + (S(8) if box == title_pill_rc else 0),
                    box[1],
                    box[2] - (S(6) if box == title_pill_rc else 0),
                    box[3],
                )
                user32.DrawTextW(
                    hdc, label, -1, ctypes.byref(draw_rc),
                    align | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX,
                )

            # 极简底栏状态
            cur_len = len(read_edit_text())
            gdi32.SelectObject(hdc, font_meta)
            gdi32.SetTextColor(hdc, rgb(132, 142, 160))
            l_rc = wintypes.RECT(pad + S(4), win_h - foot_h, win_w // 2, win_h - S(2))
            user32.DrawTextW(
                hdc, f"{state['status_msg']}  ·  {cur_len} 字", -1, ctypes.byref(l_rc),
                DT_LEFT | DT_VCENTER | DT_SINGLELINE,
            )
            r_rc = wintypes.RECT(win_w // 2, win_h - foot_h, win_w - pad - S(4), win_h - S(2))
            right_hint = "置顶中 · Esc 收起" if state["pinned_top"] else "Ctrl+N 新建 · Esc 收起"
            user32.DrawTextW(
                hdc, right_hint, -1, ctypes.byref(r_rc),
                DT_RIGHT | DT_VCENTER | DT_SINGLELINE,
            )

            gdi32.BitBlt(hdc_screen, 0, 0, win_w, win_h, hdc, 0, 0, SRCCOPY)
            gdi32.SelectObject(hdc, old_bmp)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"MToolsNotepadPopupV2_{os.getpid()}_{threading.get_ident()}"
    proc_cb = WNDPROC_TYPE(wnd_proc)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = proc_cb
    wc.hInstance = hinst
    wc.hCursor = user32.LoadCursorW(None, ctypes.cast(IDC_ARROW, wintypes.LPCWSTR))
    wc.hbrBackground = bg_brush
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        cls_name,
        title,
        WS_POPUP,
        wx, wy, win_w, win_h,
        None, None, hinst, None,
    )
    if not hwnd:
        for obj in (bg_brush, border_brush, edit_brush, btn_brush, pin_act_brush, font_ui, font_edit, font_meta):
            try:
                gdi32.DeleteObject(obj)
            except Exception:
                pass
        try:
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass
        return {"action": "open_full"}

    msg = wintypes.MSG()
    try:
        with _ACTIVE_LOCK:
            _ACTIVE_WIN32_HWND = int(hwnd)

        apply_win11_dark_rounded_window(hwnd)

        # 移除原生 WS_VSCROLL（避免空文本时也永久露出刺眼的亮白色经典 Win32 滚动条），
        # 保留 ES_AUTOVSCROLL 原生滚轮/方向键滚动，并由外层圆角画布按需绘制纤细暗色滚动指示条。
        edit_hwnd = user32.CreateWindowExW(
            0,
            "EDIT",
            "",
            WS_CHILD | WS_VISIBLE | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN,
            pad + S(9),
            top_h + S(8),
            win_w - (pad + S(9)) * 2 - S(4),
            win_h - top_h - foot_h - S(16),
            hwnd,
            None,
            hinst,
            None,
        )
        state["edit_hwnd"] = edit_hwnd
        if edit_hwnd:
            apply_dark_control_theme(edit_hwnd)
            user32.SendMessageW(edit_hwnd, WM_SETFONT, font_edit, 1)
            margin_px = S(4)
            user32.SendMessageW(edit_hwnd, EM_SETMARGINS, 3, (margin_px & 0xFFFF) | ((margin_px & 0xFFFF) << 16))
            set_edit_text(note.get("content") or "")

        user32.ShowWindow(hwnd, SW_SHOW)
        user32.UpdateWindow(hwnd)
        force_foreground_and_focus(user32, kernel32, hwnd, focus_hwnd=edit_hwnd)
        state["shown_at"] = time.monotonic()
        state["ready"] = True

        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message in (WM_KEYDOWN, WM_SYSKEYDOWN):
                vk = int(msg.wParam)
                ctrl_down = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
                if vk == VK_ESCAPE:
                    close_with(hwnd, {"action": "saved", "note_id": state["note_id"]})
                    continue
                if ctrl_down and vk == 0x41:  # Ctrl+A 全选
                    user32.SendMessageW(edit_hwnd, EM_SETSEL, 0, -1)
                    continue
                if ctrl_down and vk == 0x4E:  # Ctrl+N 新建
                    create_new_note(hwnd)
                    continue
                if ctrl_down and vk == 0x53:  # Ctrl+S 保存
                    save_now(hwnd, status="已保存")
                    continue
                if ctrl_down and vk == VK_RETURN:  # Ctrl+Enter 复制并收起
                    copy_current(hwnd, and_close=True)
                    continue
                if ctrl_down and vk in (0xDB, VK_LEFT) and msg.message == WM_SYSKEYDOWN:
                    switch_note_delta(hwnd, -1)
                    continue
                if ctrl_down and vk in (0xDD, VK_RIGHT) and msg.message == WM_SYSKEYDOWN:
                    switch_note_delta(hwnd, 1)
                    continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        if not state["closed"] and user32.IsWindow(hwnd):
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
        with _ACTIVE_LOCK:
            if _ACTIVE_WIN32_HWND == int(hwnd):
                _ACTIVE_WIN32_HWND = None
        for obj in (bg_brush, border_brush, edit_brush, btn_brush, pin_act_brush, font_ui, font_edit, font_meta):
            try:
                gdi32.DeleteObject(obj)
            except Exception:
                pass
        try:
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass

    if state["result"].get("action") != "open_full" and prev_hwnd:
        restore_foreground_window(user32, kernel32, prev_hwnd)

    return state["result"]


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_macos_notepad_standalone_cli()
