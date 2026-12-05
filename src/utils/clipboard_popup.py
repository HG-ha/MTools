# -*- coding: utf-8 -*-
"""Windows Win+V / macOS Paste 风格独立全局浮窗剪贴板选择器（零新增依赖）。

支持：
- macOS: PyObjC 原生暗色圆角 NSPanel 浮窗（鼠标位置就近弹出、实时搜索、↑↓/Enter/1-9/单击选中、失焦自动关闭、自动切回原应用）
- Windows: ctypes Win32 原生置顶暗色卡片浮窗（就近鼠标弹出、搜索框、滚轮、↑↓/Enter/1-9/单击选中、自动切回原前台窗口）
- Linux / 无原生窗口环境: 返回 None，由调用方优雅降级为应用内 Flet 快捷选单
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from utils.logger import logger


def show_clipboard_popup(
    items: list[dict[str, Any]],
    *,
    title: str = "剪贴板历史",
    hotkey_hint: str = "",
    auto_paste: bool = True,
) -> Optional[dict[str, Any]]:
    """弹出系统级剪贴板历史快速选择浮窗。

    Returns:
        - ``{"action": "select", "item": dict}`` 选中某条记录
        - ``{"action": "open_full"}`` 点击「打开完整管理」
        - ``None`` 取消 / 失焦关闭 / 当前平台不支持原生浮窗
    """
    if sys.platform == "darwin":
        return _show_macos_popup(items, title=title, hotkey_hint=hotkey_hint, auto_paste=auto_paste)
    if sys.platform == "win32":
        return _show_win32_popup(items, title=title, hotkey_hint=hotkey_hint, auto_paste=auto_paste)
    return None


def _item_tag(item: dict[str, Any]) -> str:
    actions = item.get("actions") or []
    for a in actions:
        tid = a.get("tool_id", "")
        if tid and tid != "dev.llm_token":
            return a.get("label", "")[:10]
    return ""


# ═══════════════════════════════════════════════════════════════════
#  macOS 原生 NSPanel 浮窗实现（PyObjC）
# ═══════════════════════════════════════════════════════════════════

_MAC_POPUP_CLASSES_LOCK = threading.Lock()
_MAC_POPUP_CLASSES: Optional[tuple] = None


def _show_macos_popup(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
) -> Optional[dict[str, Any]]:
    try:
        from AppKit import NSApplication
    except ImportError:
        return None

    app = NSApplication.sharedApplication()
    # 打包模式下 Cocoa 主循环已在运行：直接在主队列弹出原生浮窗（零延迟）
    if app is not None and app.isRunning():
        return _run_macos_panel_embedded(items, title=title, hotkey_hint=hotkey_hint, auto_paste=auto_paste)

    # 源码开发模式下 Python 主线程运行 asyncio，无法在后台线程启动 NSApp.run()：
    # 拉起轻量独立子进程运行同一个 PyObjC 浮窗，关闭后瞬间退出并还原原前台应用
    payload = json.dumps(
        {
            "items": items[:60],
            "title": title,
            "hotkey_hint": hotkey_hint,
            "auto_paste": auto_paste,
        },
        ensure_ascii=False,
    )
    src_dir = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}:{existing_pp}" if existing_pp else src_dir

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "utils.clipboard_popup"],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=120,
            env=env,
        )
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        if not out:
            return None
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                return json.loads(line)
        return None
    except Exception as ex:
        logger.warning(f"macOS 剪贴板浮窗子进程执行失败: {ex}")
        return None


def _ensure_macos_classes():
    global _MAC_POPUP_CLASSES
    with _MAC_POPUP_CLASSES_LOCK:
        if _MAC_POPUP_CLASSES is not None:
            return _MAC_POPUP_CLASSES

        import objc
        from AppKit import (
            NSBezierPath,
            NSColor,
            NSCursor,
            NSFont,
            NSFontAttributeName,
            NSForegroundColorAttributeName,
            NSMutableParagraphStyle,
            NSParagraphStyleAttributeName,
            NSPanel,
            NSTrackingActiveAlways,
            NSTrackingArea,
            NSTrackingInVisibleRect,
            NSTrackingMouseEnteredAndExited,
            NSTrackingMouseMoved,
            NSView,
        )
        from Foundation import NSDictionary, NSMakeRect, NSObject

        try:
            PanelCls = objc.lookUpClass("MToolsClipboardPanel")
            ListViewCls = objc.lookUpClass("MToolsClipboardListView")
            CtrlCls = objc.lookUpClass("MToolsClipboardController")
            _MAC_POPUP_CLASSES = (PanelCls, ListViewCls, CtrlCls)
            return _MAC_POPUP_CLASSES
        except Exception:
            pass

        class MToolsClipboardPanel(NSPanel):
            def canBecomeKeyWindow(self):
                return True

            def canBecomeMainWindow(self):
                return True

            def sendEvent_(self, event):
                # 捕获 ESC / 上下方向键 / 回车 / Command+1..9
                try:
                    if event.type() == 10:  # NSEventTypeKeyDown
                        kc = event.keyCode()
                        flags = event.modifierFlags()
                        ctrl = getattr(self, "_controller", None)
                        if ctrl is not None:
                            if kc == 53:  # Esc
                                ctrl.finishWithResult_(None)
                                return
                            if kc == 125:  # Down
                                ctrl.moveSelection_(1)
                                return
                            if kc == 126:  # Up
                                ctrl.moveSelection_(-1)
                                return
                            if kc in (36, 76):  # Return / Enter
                                ctrl.selectCurrent()
                                return
                            # ⌘+1..9 或 ⌥+1..9 快捷选择（避免干扰搜索框输入数字如手机号/端口）
                            digit_codes = {18: 0, 19: 1, 20: 2, 21: 3, 23: 4, 22: 5, 26: 6, 28: 7, 25: 8}
                            if kc in digit_codes:
                                has_cmd_or_alt = bool(flags & ((1 << 20) | (1 << 19)))
                                if has_cmd_or_alt:
                                    ctrl.selectIndex_(digit_codes[kc])
                                    return
                except Exception:
                    pass
                objc.super(MToolsClipboardPanel, self).sendEvent_(event)

        class MToolsClipboardListView(NSView):
            ROW_H = 56.0

            def isFlipped(self):
                return True

            def initWithFrame_controller_(self, frame, controller):
                self = objc.super(MToolsClipboardListView, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._ctrl = controller
                self._hover_idx = -1
                self._tracking = None
                self._rebuild_tracking()
                return self

            @objc.python_method
            def _rebuild_tracking(self):
                if self._tracking is not None:
                    self.removeTrackingArea_(self._tracking)
                self._tracking = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                    self.bounds(),
                    NSTrackingMouseMoved | NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways | NSTrackingInVisibleRect,
                    self,
                    None,
                )
                self.addTrackingArea_(self._tracking)

            def updateTrackingAreas(self):
                objc.super(MToolsClipboardListView, self).updateTrackingAreas()
                self._rebuild_tracking()

            def resetCursorRects(self):
                self.addCursorRect_cursor_(self.bounds(), NSCursor.pointingHandCursor())

            def mouseMoved_(self, event):
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                idx = int(pt.y // self.ROW_H)
                items = self._ctrl._filtered
                new_hover = idx if 0 <= idx < len(items) else -1
                if new_hover != self._hover_idx:
                    self._hover_idx = new_hover
                    self.setNeedsDisplay_(True)

            def mouseExited_(self, event):
                if self._hover_idx != -1:
                    self._hover_idx = -1
                    self.setNeedsDisplay_(True)

            def mouseDown_(self, event):
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                idx = int(pt.y // self.ROW_H)
                if 0 <= idx < len(self._ctrl._filtered):
                    self._ctrl.selectIndex_(idx)

            def drawRect_(self, dirty):
                items = self._ctrl._filtered
                sel = self._ctrl._selected_idx
                w = self.bounds().size.width

                if not items:
                    para = NSMutableParagraphStyle.alloc().init()
                    para.setAlignment_(1)
                    attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            NSFont.systemFontOfSize_(13),
                            NSColor.colorWithCalibratedWhite_alpha_(0.62, 1.0),
                            para,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    from Foundation import NSString
                    NSString.stringWithString_("暂无剪贴板记录，复制任意文本即可自动收录").drawInRect_withAttributes_(
                        NSMakeRect(16, 42, w - 32, 30), attrs
                    )
                    return

                from Foundation import NSString

                font_main = NSFont.systemFontOfSize_(13)
                font_meta = NSFont.systemFontOfSize_(10.5)
                font_badge = NSFont.boldSystemFontOfSize_(11)
                para_clip = NSMutableParagraphStyle.alloc().init()
                para_clip.setLineBreakMode_(4)  # NSLineBreakByTruncatingTail

                for i, item in enumerate(items):
                    y = i * self.ROW_H
                    row_rect = NSMakeRect(6, y + 3, w - 12, self.ROW_H - 6)
                    if i == sel:
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.48, 0.96, 0.34).setFill()
                        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8)
                        path.fill()
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.38, 0.65, 1.0, 0.72).setStroke()
                        path.setLineWidth_(1.0)
                        path.stroke()
                    elif i == self._hover_idx:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.08).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8).fill()
                    else:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.035).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8).fill()

                    # 左侧序号或置顶徽标
                    badge_rect = NSMakeRect(14, y + 15, 22, 22)
                    is_pinned = bool(item.get("pinned"))
                    if is_pinned:
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.66, 0.16, 0.28).setFill()
                    else:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.10).setFill()
                    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(badge_rect, 5, 5).fill()
                    badge_txt = "★" if is_pinned else (str(i + 1) if i < 9 else "·")
                    para_c = NSMutableParagraphStyle.alloc().init()
                    para_c.setAlignment_(1)
                    badge_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            font_badge,
                            NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.80, 0.32, 1.0)
                            if is_pinned
                            else NSColor.colorWithCalibratedWhite_alpha_(0.85, 1.0),
                            para_c,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(badge_txt).drawInRect_withAttributes_(
                        NSMakeRect(14, y + 18, 22, 18), badge_attrs
                    )

                    # 预览文字
                    preview = (item.get("preview") or item.get("content", "")).replace("\n", " ").strip()[:90]
                    main_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [font_main, NSColor.colorWithCalibratedWhite_alpha_(0.95, 1.0), para_clip],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(preview).drawInRect_withAttributes_(
                        NSMakeRect(44, y + 10, w - 58, 19), main_attrs
                    )

                    # 时间 + 智能标签 + 字符数
                    tag = _item_tag(item)
                    chars = len(item.get("content", ""))
                    meta = f"{item.get('created_at', '')[5:16]}  ·  {chars} 字" + (f"  ·  {tag}" if tag else "")
                    meta_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [font_meta, NSColor.colorWithCalibratedWhite_alpha_(0.58, 1.0), para_clip],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(meta).drawInRect_withAttributes_(
                        NSMakeRect(44, y + 32, w - 58, 16), meta_attrs
                    )

        class MToolsClipboardController(NSObject):
            def initWithData_(self, data):
                self = objc.super(MToolsClipboardController, self).init()
                if self is None:
                    return None
                self._all_items = list(data.get("items") or [])
                self._filtered = list(self._all_items)
                self._selected_idx = 0 if self._filtered else -1
                self._result = None
                self._finished = False
                self._done_event = data.get("done_event")
                self._result_box = data.get("result_box")
                self._standalone = bool(data.get("standalone", False))
                self._prev_app = data.get("prev_app")
                self._panel = None
                self._search = None
                self._list_view = None
                self._scroll = None
                return self

            @objc.python_method
            def isSearchEmpty(self):
                if self._search is None:
                    return True
                return not str(self._search.stringValue() or "").strip()

            def controlTextDidChange_(self, notification):
                q = str(self._search.stringValue() or "").strip().lower() if self._search else ""
                if not q:
                    self._filtered = list(self._all_items)
                else:
                    self._filtered = [
                        it
                        for it in self._all_items
                        if q in (it.get("content") or "").lower()
                        or any(q in (a.get("label") or "").lower() for a in (it.get("actions") or []))
                    ]
                self._selected_idx = 0 if self._filtered else -1
                self._resize_list_view()

            @objc.python_method
            def _resize_list_view(self):
                if self._list_view is None or self._scroll is None:
                    return
                vis_h = self._scroll.contentSize().height
                vis_w = self._scroll.contentSize().width
                total_h = max(vis_h, len(self._filtered) * self._list_view.ROW_H + 8)
                self._list_view.setFrame_(NSMakeRect(0, 0, vis_w, total_h))
                self._list_view.setNeedsDisplay_(True)

            def moveSelection_(self, delta):
                if not self._filtered:
                    return
                self._selected_idx = max(0, min(len(self._filtered) - 1, self._selected_idx + int(delta)))
                if self._list_view is not None:
                    y = self._selected_idx * self._list_view.ROW_H
                    self._list_view.scrollRectToVisible_(NSMakeRect(0, y, 10, self._list_view.ROW_H))
                    self._list_view.setNeedsDisplay_(True)

            def selectCurrent(self):
                if 0 <= self._selected_idx < len(self._filtered):
                    self.selectIndex_(self._selected_idx)

            def selectIndex_(self, idx):
                idx = int(idx)
                if 0 <= idx < len(self._filtered):
                    self.finishWithResult_({"action": "select", "item": self._filtered[idx]})

            def openFullClicked_(self, sender):
                self.finishWithResult_({"action": "open_full"})

            def windowDidResignKey_(self, notification):
                if not self._finished:
                    self.finishWithResult_(None)

            def finishWithResult_(self, res):
                if self._finished:
                    return
                self._finished = True
                self._result = res
                try:
                    if self._panel is not None:
                        self._panel.orderOut_(None)
                        self._panel.close()
                except Exception:
                    pass

                # 选中某条时把焦点切回用户刚才所在的 App（为后续自动 ⌘+V 粘贴做准备）
                if res and res.get("action") == "select" and self._prev_app is not None:
                    try:
                        self._prev_app.activateWithOptions_(1 << 1)
                    except Exception:
                        pass

                if self._result_box is not None:
                    self._result_box[0] = res
                if self._done_event is not None:
                    self._done_event.set()
                if self._standalone:
                    from AppKit import NSApp, NSEvent
                    NSApp.stop_(None)
                    dummy = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                        15, NSMakeRect(0, 0, 0, 0).origin, 0, 0, 0, None, 0, 0, 0,
                    )
                    NSApp.postEvent_atStart_(dummy, True)

        _MAC_POPUP_CLASSES = (MToolsClipboardPanel, MToolsClipboardListView, MToolsClipboardController)
        return _MAC_POPUP_CLASSES


def _build_and_show_macos_panel(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
    done_event: Optional[threading.Event] = None,
    result_box: Optional[list] = None,
    standalone: bool = False,
):
    from AppKit import (
        NSAppearance,
        NSApplication,
        NSBezelStyleRounded,
        NSButton,
        NSColor,
        NSEvent,
        NSFloatingWindowLevel,
        NSFont,
        NSScreen,
        NSScrollView,
        NSTextField,
        NSVisualEffectView,
        NSWorkspace,
    )
    from Foundation import NSMakeRect

    PanelCls, ListViewCls, CtrlCls = _ensure_macos_classes()
    prev_app = None
    try:
        prev_app = NSWorkspace.sharedWorkspace().frontmostApplication()
    except Exception:
        pass

    panel_w, panel_h = 430.0, 490.0
    mouse = NSEvent.mouseLocation()
    # 找到鼠标所在屏幕并约束浮窗不出界
    target_screen = NSScreen.mainScreen()
    for s in NSScreen.screens() or []:
        f = s.frame()
        if f.origin.x <= mouse.x <= f.origin.x + f.size.width and f.origin.y <= mouse.y <= f.origin.y + f.size.height:
            target_screen = s
            break
    vf = target_screen.visibleFrame()
    px = max(vf.origin.x + 12, min(mouse.x - panel_w / 2.0, vf.origin.x + vf.size.width - panel_w - 12))
    py = max(vf.origin.y + 12, min(mouse.y - panel_h + 24, vf.origin.y + vf.size.height - panel_h - 12))

    ctrl = CtrlCls.alloc().initWithData_(
        {
            "items": items[:60],
            "done_event": done_event,
            "result_box": result_box,
            "standalone": standalone,
            "prev_app": prev_app,
        }
    )

    # 无边框圆角悬浮面板
    style = 0  # NSWindowStyleMaskBorderless
    panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(px, py, panel_w, panel_h), style, 2, False
    )
    panel._controller = ctrl
    panel.setDelegate_(ctrl)
    panel.setLevel_(NSFloatingWindowLevel + 5)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setCollectionBehavior_((1 << 0) | (1 << 4))  # CanJoinAllSpaces | Transient
    try:
        dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
        if dark is not None:
            panel.setAppearance_(dark)
    except Exception:
        pass

    root = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, panel_w, panel_h))
    root.setMaterial_(13)  # NSVisualEffectMaterialHUDWindow
    root.setBlendingMode_(0)  # BehindWindow
    root.setState_(1)  # Active
    root.setWantsLayer_(True)
    root.layer().setCornerRadius_(14.0)
    root.layer().setMasksToBounds_(True)
    root.layer().setBorderWidth_(1.0)
    try:
        from Quartz import CGColorCreateGenericRGB
        root.layer().setBorderColor_(CGColorCreateGenericRGB(1.0, 1.0, 1.0, 0.16))
    except Exception:
        pass
    panel.setContentView_(root)

    # 顶栏标题 + 快捷键提示 + 「管理」按钮
    header_txt = f"{title}  ({hotkey_hint})" if hotkey_hint else title
    lbl = NSTextField.labelWithString_(header_txt)
    lbl.setFrame_(NSMakeRect(16, panel_h - 34, panel_w - 110, 22))
    lbl.setFont_(NSFont.boldSystemFontOfSize_(13.5))
    lbl.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.96, 1.0))
    root.addSubview_(lbl)

    open_btn = NSButton.alloc().initWithFrame_(NSMakeRect(panel_w - 92, panel_h - 36, 78, 24))
    open_btn.setTitle_("完整管理 ↗")
    open_btn.setBezelStyle_(NSBezelStyleRounded)
    open_btn.setFont_(NSFont.systemFontOfSize_(11.5))
    open_btn.setTarget_(ctrl)
    open_btn.setAction_("openFullClicked:")
    root.addSubview_(open_btn)

    # 搜索框
    search = NSTextField.alloc().initWithFrame_(NSMakeRect(14, panel_h - 72, panel_w - 28, 28))
    search.setPlaceholderString_("输入关键字即时搜索剪贴板历史…")
    search.setFont_(NSFont.systemFontOfSize_(13))
    search.setBezeled_(True)
    search.setDrawsBackground_(True)
    search.setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.12, 0.9))
    search.setTextColor_(NSColor.whiteColor())
    search.setDelegate_(ctrl)
    root.addSubview_(search)

    # 滚动列表区
    scroll_h = panel_h - 112
    scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(8, 30, panel_w - 16, scroll_h))
    scroll.setHasVerticalScroller_(True)
    scroll.setDrawsBackground_(False)
    scroll.setBorderType_(0)
    list_view = ListViewCls.alloc().initWithFrame_controller_(
        NSMakeRect(0, 0, panel_w - 16, max(scroll_h, len(items[:60]) * 56.0 + 8)), ctrl
    )
    scroll.setDocumentView_(list_view)
    root.addSubview_(scroll)

    # 底部快捷键提示
    paste_txt = "点击/回车 直接粘贴" if auto_paste else "点击/回车 复制到剪贴板"
    footer = NSTextField.labelWithString_(f"↑↓ 切换  ·  {paste_txt}  ·  ⌘1-9 速选  ·  Esc 关闭")
    footer.setFrame_(NSMakeRect(14, 7, panel_w - 28, 16))
    footer.setFont_(NSFont.systemFontOfSize_(10.5))
    footer.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.58, 1.0))
    root.addSubview_(footer)

    ctrl._panel = panel
    ctrl._search = search
    ctrl._list_view = list_view
    ctrl._scroll = scroll

    app = NSApplication.sharedApplication()
    panel.makeKeyAndOrderFront_(None)
    panel.makeFirstResponder_(search)
    app.activateIgnoringOtherApps_(True)
    return ctrl


def _run_macos_panel_embedded(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
) -> Optional[dict[str, Any]]:
    from Foundation import NSOperationQueue

    done = threading.Event()
    result_box: list[Optional[dict[str, Any]]] = [None]
    holder: list[Any] = []

    def _show():
        try:
            ctrl = _build_and_show_macos_panel(
                items,
                title=title,
                hotkey_hint=hotkey_hint,
                auto_paste=auto_paste,
                done_event=done,
                result_box=result_box,
                standalone=False,
            )
            holder.append(ctrl)
        except Exception as ex:
            logger.error(f"macOS 嵌入式剪贴板浮窗创建失败: {ex}")
            done.set()

    NSOperationQueue.mainQueue().addOperationWithBlock_(_show)
    done.wait(timeout=120)
    holder.clear()
    return result_box[0]


def _run_macos_panel_standalone_cli() -> None:
    """独立子进程入口：读取 stdin JSON 并弹出 macOS 原生浮窗，输出选中 JSON 到 stdout。"""
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    from AppKit import NSApplication

    app = NSApplication.sharedApplication()
    # NSApplicationActivationPolicyAccessory (1): 不在 Dock 显示图标，纯悬浮面板！
    app.setActivationPolicy_(1)
    result_box: list[Optional[dict[str, Any]]] = [None]
    _ctrl = _build_and_show_macos_panel(
        data.get("items") or [],
        title=data.get("title") or "剪贴板历史",
        hotkey_hint=data.get("hotkey_hint") or "",
        auto_paste=bool(data.get("auto_paste", True)),
        result_box=result_box,
        standalone=True,
    )
    app.run()
    if result_box[0] is not None:
        sys.stdout.write(json.dumps(result_box[0], ensure_ascii=False) + "\n")
        sys.stdout.flush()


# ═══════════════════════════════════════════════════════════════════
#  Windows 原生 Win32 置顶暗色卡片浮窗实现（ctypes）
# ═══════════════════════════════════════════════════════════════════

def _show_win32_popup(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
) -> Optional[dict[str, Any]]:
    """Windows: 使用 ctypes Win32 API 在鼠标附近弹出类 Win+V 置顶暗色剪贴板选择窗。"""
    try:
        import ctypes
        import ctypes.wintypes as wintypes
    except Exception:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    LRESULT = ctypes.c_ssize_t

    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    WS_CHILD = 0x40000000
    WS_BORDER = 0x00800000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    ES_AUTOHSCROLL = 0x0080
    WM_DESTROY = 0x0002
    WM_ACTIVATE = 0x0006
    WM_PAINT = 0x000F
    WM_ERASEBKGND = 0x0014
    WM_KEYDOWN = 0x0100
    WM_COMMAND = 0x0111
    WM_CTLCOLOREDIT = 0x0133
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_MOUSEWHEEL = 0x020A
    EN_CHANGE = 0x0300
    WA_INACTIVE = 0
    VK_ESCAPE = 0x1B
    VK_RETURN = 0x0D
    VK_UP = 0x26
    VK_DOWN = 0x28
    DT_LEFT = 0x0000
    DT_SINGLELINE = 0x0020
    DT_VCENTER = 0x0004
    DT_END_ELLIPSIS = 0x8000
    TRANSPARENT = 1
    IDC_ARROW = 32512

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON), ("hCursor", wintypes.HCURSOR), ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", wintypes.RECT),
            ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32),
        ]

    def rgb(r: int, g: int, b: int) -> int:
        return r | (g << 8) | (b << 16)

    prev_hwnd = user32.GetForegroundWindow()

    win_w, win_h = 430, 500
    header_h = 38
    search_y = 42
    search_h = 28
    list_top = 78
    footer_h = 26
    list_h = win_h - list_top - footer_h
    row_h = 54

    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    wx = max(12, min(pt.x - win_w // 2, sw - win_w - 12))
    wy = max(12, min(pt.y - 24, sh - win_h - 48))

    state: dict[str, Any] = {
        "all_items": list(items[:60]),
        "filtered": list(items[:60]),
        "selected": 0 if items else -1,
        "hover": -1,
        "scroll": 0,
        "result": None,
        "edit_hwnd": None,
        "closed": False,
    }

    bg_brush = gdi32.CreateSolidBrush(rgb(28, 31, 38))
    edit_brush = gdi32.CreateSolidBrush(rgb(40, 44, 54))
    font_title = gdi32.CreateFontW(-15, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_item = gdi32.CreateFontW(-13, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_meta = gdi32.CreateFontW(-11, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")

    def close_with(hwnd, res):
        if state["closed"]:
            return
        state["closed"] = True
        state["result"] = res
        user32.DestroyWindow(hwnd)

    def refilter(hwnd):
        eh = state["edit_hwnd"]
        q = ""
        if eh:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(eh, buf, 256)
            q = buf.value.strip().lower()
        if not q:
            state["filtered"] = list(state["all_items"])
        else:
            state["filtered"] = [
                it
                for it in state["all_items"]
                if q in (it.get("content") or "").lower()
                or any(q in (a.get("label") or "").lower() for a in (it.get("actions") or []))
            ]
        state["selected"] = 0 if state["filtered"] else -1
        state["scroll"] = 0
        user32.InvalidateRect(hwnd, None, False)

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_ACTIVATE:
            if (wparam & 0xFFFF) == WA_INACTIVE:
                close_with(hwnd, None)
            return 0
        if msg == WM_CTLCOLOREDIT:
            gdi32.SetTextColor(wparam, rgb(240, 244, 250))
            gdi32.SetBkColor(wparam, rgb(40, 44, 54))
            return edit_brush
        if msg == WM_COMMAND:
            code = (wparam >> 16) & 0xFFFF
            if code == EN_CHANGE:
                refilter(hwnd)
            return 0
        if msg == WM_KEYDOWN:
            vk = int(wparam)
            if vk == VK_ESCAPE:
                close_with(hwnd, None)
                return 0
            if vk == VK_UP and state["filtered"]:
                state["selected"] = max(0, state["selected"] - 1)
                if state["selected"] * row_h < state["scroll"]:
                    state["scroll"] = state["selected"] * row_h
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if vk == VK_DOWN and state["filtered"]:
                state["selected"] = min(len(state["filtered"]) - 1, state["selected"] + 1)
                if (state["selected"] + 1) * row_h > state["scroll"] + list_h:
                    state["scroll"] = (state["selected"] + 1) * row_h - list_h
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if vk == VK_RETURN and 0 <= state["selected"] < len(state["filtered"]):
                close_with(hwnd, {"action": "select", "item": state["filtered"][state["selected"]]})
                return 0
            if 0x31 <= vk <= 0x39:
                idx = vk - 0x31
                if idx < len(state["filtered"]):
                    close_with(hwnd, {"action": "select", "item": state["filtered"][idx]})
                    return 0
        if msg == WM_MOUSEWHEEL:
            delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
            max_scroll = max(0, len(state["filtered"]) * row_h - list_h)
            state["scroll"] = max(0, min(max_scroll, state["scroll"] - int(delta // 3)))
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSEMOVE:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if list_top <= my < win_h - footer_h:
                idx = (my - list_top + state["scroll"]) // row_h
                nh = idx if 0 <= idx < len(state["filtered"]) else -1
            else:
                nh = -1
            if nh != state["hover"]:
                state["hover"] = nh
                user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            # 右上角「完整管理」按钮区
            if win_w - 96 <= mx <= win_w - 10 and 6 <= my <= 32:
                close_with(hwnd, {"action": "open_full"})
                return 0
            if list_top <= my < win_h - footer_h:
                idx = (my - list_top + state["scroll"]) // row_h
                if 0 <= idx < len(state["filtered"]):
                    close_with(hwnd, {"action": "select", "item": state["filtered"][idx]})
            return 0
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = wintypes.RECT(0, 0, win_w, win_h)
            user32.FillRect(hdc, ctypes.byref(rc), bg_brush)
            gdi32.SetBkMode(hdc, TRANSPARENT)

            # 顶栏标题
            gdi32.SelectObject(hdc, font_title)
            gdi32.SetTextColor(hdc, rgb(240, 244, 250))
            hdr = f"{title} ({hotkey_hint})" if hotkey_hint else title
            user32.DrawTextW(hdc, hdr, -1, ctypes.byref(wintypes.RECT(14, 8, win_w - 100, 34)), DT_LEFT | DT_SINGLELINE | DT_VCENTER)

            # 「完整管理 ↗」按钮
            btn_rc = wintypes.RECT(win_w - 94, 8, win_w - 12, 32)
            btn_br = gdi32.CreateSolidBrush(rgb(52, 58, 72))
            user32.FillRect(hdc, ctypes.byref(btn_rc), btn_br)
            gdi32.DeleteObject(btn_br)
            gdi32.SelectObject(hdc, font_meta)
            gdi32.SetTextColor(hdc, rgb(140, 190, 255))
            user32.DrawTextW(hdc, "完整管理 ↗", -1, ctypes.byref(btn_rc), 1 | DT_SINGLELINE | DT_VCENTER)

            # 列表项
            sel_br = gdi32.CreateSolidBrush(rgb(46, 78, 130))
            hov_br = gdi32.CreateSolidBrush(rgb(44, 49, 60))
            card_br = gdi32.CreateSolidBrush(rgb(35, 39, 48))

            for idx, it in enumerate(state["filtered"]):
                y = list_top + idx * row_h - state["scroll"]
                if y + row_h < list_top or y > win_h - footer_h:
                    continue
                item_rc = wintypes.RECT(10, y + 3, win_w - 10, y + row_h - 3)
                br = sel_br if idx == state["selected"] else (hov_br if idx == state["hover"] else card_br)
                user32.FillRect(hdc, ctypes.byref(item_rc), br)

                badge = "★" if it.get("pinned") else (str(idx + 1) if idx < 9 else "·")
                gdi32.SelectObject(hdc, font_meta)
                gdi32.SetTextColor(hdc, rgb(255, 204, 85) if it.get("pinned") else rgb(180, 190, 210))
                user32.DrawTextW(hdc, badge, -1, ctypes.byref(wintypes.RECT(16, y + 10, 36, y + 32)), 1 | DT_SINGLELINE | DT_VCENTER)

                preview = (it.get("preview") or it.get("content", "")).replace("\n", " ").strip()[:80]
                gdi32.SelectObject(hdc, font_item)
                gdi32.SetTextColor(hdc, rgb(242, 245, 250))
                user32.DrawTextW(hdc, preview, -1, ctypes.byref(wintypes.RECT(40, y + 8, win_w - 18, y + 28)), DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

                tag = _item_tag(it)
                meta = f"{it.get('created_at', '')[5:16]}  ·  {len(it.get('content', ''))} 字" + (f"  ·  {tag}" if tag else "")
                gdi32.SelectObject(hdc, font_meta)
                gdi32.SetTextColor(hdc, rgb(148, 158, 176))
                user32.DrawTextW(hdc, meta, -1, ctypes.byref(wintypes.RECT(40, y + 30, win_w - 18, y + 48)), DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

            gdi32.DeleteObject(sel_br)
            gdi32.DeleteObject(hov_br)
            gdi32.DeleteObject(card_br)

            # 底部提示栏
            foot_rc = wintypes.RECT(0, win_h - footer_h, win_w, win_h)
            user32.FillRect(hdc, ctypes.byref(foot_rc), bg_brush)
            gdi32.SelectObject(hdc, font_meta)
            gdi32.SetTextColor(hdc, rgb(148, 158, 176))
            hint = "↑↓ 选择  ·  点击/回车 直接粘贴  ·  1-9 速选  ·  Esc 关闭" if auto_paste else "↑↓ 选择  ·  点击/回车 复制  ·  1-9 速选  ·  Esc 关闭"
            user32.DrawTextW(hdc, hint, -1, ctypes.byref(wintypes.RECT(12, win_h - footer_h, win_w - 12, win_h)), DT_LEFT | DT_SINGLELINE | DT_VCENTER)

            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = f"MToolsClipPopup_{int(time.time() * 1000)}"
    proc_cb = WNDPROC(wnd_proc)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.lpfnWndProc = proc_cb
    wc.hInstance = hinst
    wc.hCursor = user32.LoadCursorW(None, IDC_ARROW)
    wc.hbrBackground = bg_brush
    wc.lpszClassName = cls_name
    user32.RegisterClassExW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        cls_name,
        title,
        WS_POPUP | WS_VISIBLE | WS_BORDER,
        wx, wy, win_w, win_h,
        None, None, hinst, None,
    )
    if not hwnd:
        user32.UnregisterClassW(cls_name, hinst)
        return None

    edit_hwnd = user32.CreateWindowExW(
        0, "EDIT", "",
        WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL,
        12, search_y, win_w - 24, search_h,
        hwnd, None, hinst, None,
    )
    state["edit_hwnd"] = edit_hwnd
    user32.SendMessageW(edit_hwnd, 0x0030, font_item, 1)  # WM_SETFONT

    user32.SetForegroundWindow(hwnd)
    user32.SetFocus(hwnd)

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    gdi32.DeleteObject(bg_brush)
    gdi32.DeleteObject(edit_brush)
    gdi32.DeleteObject(font_title)
    gdi32.DeleteObject(font_item)
    gdi32.DeleteObject(font_meta)
    user32.UnregisterClassW(cls_name, hinst)

    if state["result"] and state["result"].get("action") == "select" and prev_hwnd:
        try:
            user32.SetForegroundWindow(prev_hwnd)
        except Exception:
            pass

    return state["result"]


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_macos_panel_standalone_cli()
