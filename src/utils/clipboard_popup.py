# -*- coding: utf-8 -*-
"""极简可拖动跨平台系统级剪贴板浮窗（同时支持文字与图片缩略图预览，零新增依赖）。

设计要点：
- 自由拖动：顶部配有醒目圆角拖动手柄条（支持按住顶栏空白、筛选栏空白或底栏任意拖动浮窗位置）；
- 快捷开关：顶栏内置「自动粘贴 / 仅复制」（macOS 未授予辅助功能权限时直观显示「授权粘贴 ↗」）与「置顶」常驻开关；
- 即呼即用：打开后搜索框自动获焦，可直接打字检索，同时 ↑↓ 选条目、回车/点击立即粘贴或复制；
- 图文双栈：文字条目展示干净正文，图片条目原生渲染高清缩略图、分辨率与体积。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from utils.logger import logger

_FILTER_TABS: list[tuple[str, str]] = [
    ("all", "全部"),
    ("text", "文字"),
    ("image", "图片"),
    ("pinned", "置顶"),
]


def compute_clipboard_topbar_layout(
    width: float,
    *,
    scale: float = 1.0,
    pad_x: float = 0.0,
) -> dict[str, tuple[float, float, float, float]]:
    """计算剪贴板悬浮窗顶栏各元素布局矩形 (x1, y1, x2, y2)，顶部原点向下。

    将顶部抓手条与下方标题/按钮行拆分为完全不相交的上下两带：
    - 拖动抓手带: y = [4*s, 8*s]（独占顶部 0..14*s 整条区域，与所有按钮零重叠）
    - 标题与胶囊按钮行: y = [15*s, 37*s]
    """
    s = float(scale)
    w = float(width)
    px = float(pad_x)
    grip_w = 40.0 * s
    grip = ((w - grip_w) * 0.5, 4.0 * s, (w + grip_w) * 0.5, 8.0 * s)
    title = (px + 2.0 * s, 16.0 * s, px + 112.0 * s, 36.0 * s)
    ap_btn = (w - px - 208.0 * s, 15.0 * s, w - px - 130.0 * s, 37.0 * s)
    pin_btn = (w - px - 124.0 * s, 15.0 * s, w - px - 72.0 * s, 37.0 * s)
    open_btn = (w - px - 66.0 * s, 15.0 * s, w - px - 2.0 * s, 37.0 * s)
    return {
        "grip": grip,
        "title": title,
        "ap_btn": ap_btn,
        "pin_btn": pin_btn,
        "open_btn": open_btn,
    }

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_WIN32_HWND: Optional[int] = None
_ACTIVE_MAC_PROC: Optional[subprocess.Popen] = None
_ACTIVE_MAC_CTRL: Any = None


def dismiss_active_clipboard_popup() -> bool:
    """若剪贴板浮窗当前已打开，主动收起（支持再按一次全局快捷键开关浮窗）。"""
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
                NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.cancelPopup())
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


def show_clipboard_popup(
    items: list[dict[str, Any]],
    *,
    title: str = "剪贴板",
    hotkey_hint: str = "",
    auto_paste: bool = True,
    can_auto_paste: bool = True,
) -> Optional[dict[str, Any]]:
    """弹出系统级剪贴板历史快速选择浮窗。"""
    if sys.platform == "darwin":
        return _show_macos_popup(
            items,
            title=title,
            hotkey_hint=hotkey_hint,
            auto_paste=auto_paste,
            can_auto_paste=can_auto_paste,
        )
    if sys.platform == "win32":
        return _show_win32_popup(
            items,
            title=title,
            hotkey_hint=hotkey_hint,
            auto_paste=auto_paste,
            can_auto_paste=can_auto_paste,
        )
    return None


def _clean_short_tag(item: dict[str, Any]) -> str:
    if item.get("kind") == "image":
        return ""
    for a in item.get("actions") or []:
        tid = a.get("tool_id", "")
        if tid == "dev.url_parser":
            return "链接"
        if tid == "dev.json_query_diff":
            return "JSON"
        if tid == "dev.sql_formatter":
            return "SQL"
        if tid == "dev.jwt_tool":
            return "JWT"
        if tid == "dev.curl_convert":
            return "cURL"
    return ""


def _format_item_lines(item: dict[str, Any]) -> tuple[str, str]:
    """返回干净易读的 (主标题行, 副信息行)。"""
    ts = (item.get("created_at") or "")[11:16] or (item.get("created_at") or "")[:16]
    if item.get("kind") == "image":
        w = int(item.get("image_width") or 0)
        h = int(item.get("image_height") or 0)
        sz = int(item.get("image_bytes") or 0)
        if sz < 1024:
            sz_txt = f"{sz} B"
        elif sz < 1024 * 1024:
            sz_txt = f"{sz / 1024.0:.1f} KB"
        else:
            sz_txt = f"{sz / (1024.0 * 1024.0):.2f} MB"
        dim = f"{w} × {h}" if (w and h) else "截图"
        main_txt = f"图片  {dim}"
        sub_txt = f"{sz_txt}  ·  {ts}" if ts else sz_txt
        return main_txt, sub_txt

    raw = item.get("content") or item.get("preview") or ""
    clean = re.sub(r"\s+", " ", raw.strip())
    main_txt = clean[:96] if clean else "(空内容)"
    chars = len(raw)
    tag = _clean_short_tag(item)
    parts = [f"{chars} 字"]
    if tag:
        parts.append(tag)
    if ts:
        parts.append(ts)
    return main_txt, "  ·  ".join(parts)


def filter_popup_items(items: list[dict[str, Any]], query: str, tab_key: str) -> list[dict[str, Any]]:
    """统一的浮窗内存筛选逻辑（支持按类型/置顶 + 关键字检索，置顶项始终优先）。"""
    pinned = [it for it in items if it.get("pinned")]
    normal = [it for it in items if not it.get("pinned")]
    ordered = pinned + normal

    if tab_key == "pinned":
        ordered = [it for it in ordered if it.get("pinned")]
    elif tab_key in ("text", "image"):
        ordered = [it for it in ordered if it.get("kind", "text") == tab_key]

    q = (query or "").strip().lower()
    if not q:
        return ordered
    return [
        it
        for it in ordered
        if q in (it.get("content") or "").lower()
        or q in (it.get("preview") or "").lower()
        or (q in ("图片", "截图", "img", "image") and it.get("kind") == "image")
    ]


# ═══════════════════════════════════════════════════════════════════
#  macOS 原生 NSPanel 极简可拖动浮窗实现（PyObjC）
# ═══════════════════════════════════════════════════════════════════

_MAC_POPUP_CLASSES_LOCK = threading.Lock()
_MAC_POPUP_CLASSES: Optional[tuple] = None


def _show_macos_popup(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
    can_auto_paste: bool,
) -> Optional[dict[str, Any]]:
    global _ACTIVE_MAC_PROC
    try:
        from AppKit import NSApplication
    except ImportError:
        return None

    app = NSApplication.sharedApplication()
    if app is not None and app.isRunning():
        return _run_macos_panel_embedded(
            items,
            title=title,
            hotkey_hint=hotkey_hint,
            auto_paste=auto_paste,
            can_auto_paste=can_auto_paste,
        )

    payload = json.dumps(
        {
            "items": items[:80],
            "title": title,
            "hotkey_hint": hotkey_hint,
            "auto_paste": auto_paste,
            "can_auto_paste": can_auto_paste,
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
            [sys.executable, "-m", "utils.clipboard_popup"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        with _ACTIVE_LOCK:
            _ACTIVE_MAC_PROC = proc
        out_bytes, _ = proc.communicate(payload.encode("utf-8"), timeout=600)
        out = out_bytes.decode("utf-8", errors="replace").strip()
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
    finally:
        with _ACTIVE_LOCK:
            if _ACTIVE_MAC_PROC is proc:
                _ACTIVE_MAC_PROC = None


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
            NSImage,
            NSMutableParagraphStyle,
            NSParagraphStyleAttributeName,
            NSPanel,
            NSTrackingActiveAlways,
            NSTrackingArea,
            NSTrackingInVisibleRect,
            NSTrackingMouseEnteredAndExited,
            NSTrackingMouseMoved,
            NSView,
            NSVisualEffectView,
        )
        from Foundation import NSDictionary, NSMakeRect, NSObject, NSString

        try:
            PanelCls = objc.lookUpClass("MToolsClipboardPanelV3")
            RootCls = objc.lookUpClass("MToolsClipboardRootV3")
            TopBarCls = objc.lookUpClass("MToolsClipboardTopBarV3")
            TabBarCls = objc.lookUpClass("MToolsClipboardTabBarV3")
            ListViewCls = objc.lookUpClass("MToolsClipboardListViewV3")
            CtrlCls = objc.lookUpClass("MToolsClipboardControllerV3")
            _MAC_POPUP_CLASSES = (PanelCls, RootCls, TopBarCls, TabBarCls, ListViewCls, CtrlCls)
            return _MAC_POPUP_CLASSES
        except Exception:
            pass

        class MToolsClipboardPanelV3(NSPanel):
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
                        if ctrl is not None:
                            if kc == 53:  # Esc
                                ctrl.cancelPopup()
                                return
                            if kc == 125:  # Down
                                ctrl.moveSelection_(1)
                                return
                            if kc == 126:  # Up
                                ctrl.moveSelection_(-1)
                                return
                            if kc == 48:  # Tab
                                ctrl.cycleFilterTab()
                                return
                            if kc in (36, 76):  # Return / Enter
                                ctrl.selectCurrent()
                                return
                            digit_codes = {18: 0, 19: 1, 20: 2, 21: 3, 23: 4, 22: 5, 26: 6, 28: 7, 25: 8}
                            if kc in digit_codes and bool(flags & ((1 << 20) | (1 << 19))):
                                ctrl.selectIndex_(digit_codes[kc])
                                return
                            if bool(flags & (1 << 20)):
                                resp = self.firstResponder()
                                if resp is not None:
                                    if kc == 0:
                                        resp.selectAll_(None)
                                        return
                                    if kc == 8:
                                        resp.copy_(None)
                                        return
                                    if kc == 9:
                                        resp.paste_(None)
                                        return
                                    if kc == 7:
                                        resp.cut_(None)
                                        return
                except Exception:
                    pass
                objc.super(MToolsClipboardPanelV3, self).sendEvent_(event)

        class MToolsClipboardRootV3(NSVisualEffectView):
            def mouseDown_(self, event):
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)
                else:
                    objc.super(MToolsClipboardRootV3, self).mouseDown_(event)

        class MToolsClipboardTopBarV3(NSView):
            """顶部可拖动手柄栏 + 自动粘贴开关 / 置顶开关 / 主窗入口。"""

            def isFlipped(self):
                return True

            def initWithFrame_controller_(self, frame, controller):
                self = objc.super(MToolsClipboardTopBarV3, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._ctrl = controller
                return self

            def mouseDown_(self, event):
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                w = self.bounds().size.width
                layout = compute_clipboard_topbar_layout(w, scale=1.0, pad_x=0.0)

                def _hit(rc: tuple[float, float, float, float]) -> bool:
                    return rc[0] <= pt.x <= rc[2] and rc[1] <= pt.y <= rc[3]

                # 仅在下方按钮行内命中三枚胶囊按钮；顶部抓手带及空白处一律拖动悬浮窗
                if _hit(layout["ap_btn"]):
                    self._ctrl.toggleAutoPasteClicked()
                    return
                if _hit(layout["pin_btn"]):
                    self._ctrl.togglePinWindowClicked()
                    return
                if _hit(layout["open_btn"]):
                    self._ctrl.openFullClicked_(None)
                    return
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)

            def drawRect_(self, dirty):
                w = self.bounds().size.width
                ctrl = self._ctrl
                layout = compute_clipboard_topbar_layout(w, scale=1.0, pad_x=0.0)

                def _nsrc(rc: tuple[float, float, float, float]):
                    return NSMakeRect(rc[0], rc[1], rc[2] - rc[0], rc[3] - rc[1])

                # 1) 顶部独立抓手带（居中圆角横条，与下方标题及按钮严格分层零重叠）
                grip_rc = _nsrc(layout["grip"])
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.28).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(grip_rc, 2.0, 2.0).fill()

                # 2) 下方左侧标题
                title_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.boldSystemFontOfSize_(12.5),
                        NSColor.colorWithCalibratedWhite_alpha_(0.90, 1.0),
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName],
                )
                tr = layout["title"]
                NSString.stringWithString_(ctrl._title or "剪贴板").drawInRect_withAttributes_(
                    NSMakeRect(tr[0], tr[1] + 1.0, tr[2] - tr[0], tr[3] - tr[1]), title_attrs
                )

                para_c = NSMutableParagraphStyle.alloc().init()
                para_c.setAlignment_(1)
                font_pill = NSFont.systemFontOfSize_weight_(10.5, 0.22)

                # 3) 自动粘贴 / 授权粘贴 / 仅复制胶囊
                ap = layout["ap_btn"]
                ap_rc = _nsrc(ap)
                if not ctrl._can_auto_paste:
                    ap_label = "授权粘贴 ↗"
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.62, 0.14, 0.28).setFill()
                    ap_fg = NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.84, 0.44, 1.0)
                elif ctrl._auto_paste:
                    ap_label = "自动粘贴"
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.52, 0.96, 0.30).setFill()
                    ap_fg = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.76, 0.90, 1.0, 1.0)
                else:
                    ap_label = "仅复制"
                    NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.08).setFill()
                    ap_fg = NSColor.colorWithCalibratedWhite_alpha_(0.68, 1.0)
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(ap_rc, 5.5, 5.5).fill()
                ap_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [font_pill, ap_fg, para_c],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(ap_label).drawInRect_withAttributes_(
                    NSMakeRect(ap[0], ap[1] + 4.0, ap[2] - ap[0], 15.0), ap_attrs
                )

                # 4) 置顶胶囊（开启后失焦不自动关闭）
                pin = layout["pin_btn"]
                pin_rc = _nsrc(pin)
                if ctrl._pin_window:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.24, 0.54, 0.96, 0.36).setFill()
                    pin_fg = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.84, 0.93, 1.0, 1.0)
                    pin_txt = "已置顶"
                else:
                    NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.08).setFill()
                    pin_fg = NSColor.colorWithCalibratedWhite_alpha_(0.72, 1.0)
                    pin_txt = "置顶"
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pin_rc, 5.5, 5.5).fill()
                pin_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [font_pill, pin_fg, para_c],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(pin_txt).drawInRect_withAttributes_(
                    NSMakeRect(pin[0], pin[1] + 4.0, pin[2] - pin[0], 15.0), pin_attrs
                )

                # 5) 主窗入口
                op = layout["open_btn"]
                open_rc = _nsrc(op)
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.07).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(open_rc, 5.5, 5.5).fill()
                open_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        font_pill,
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.60, 0.80, 1.0, 0.95),
                        para_c,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_("主窗 ↗").drawInRect_withAttributes_(
                    NSMakeRect(op[0], op[1] + 4.0, op[2] - op[0], 15.0), open_attrs
                )

        class MToolsClipboardTabBarV3(NSView):
            def isFlipped(self):
                return True

            def initWithFrame_controller_(self, frame, controller):
                self = objc.super(MToolsClipboardTabBarV3, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._ctrl = controller
                return self

            def mouseDown_(self, event):
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                x = 0.0
                for key, _label in _FILTER_TABS:
                    if x <= pt.x <= x + 48.0:
                        self._ctrl.setFilterTab_(key)
                        return
                    x += 52.0
                # 点击筛选栏右侧空白处同样支持拖动浮窗
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)

            def drawRect_(self, dirty):
                w = self.bounds().size.width
                cur_tab = self._ctrl._active_tab
                font_tab = NSFont.systemFontOfSize_weight_(11.5, 0.25)
                para_c = NSMutableParagraphStyle.alloc().init()
                para_c.setAlignment_(1)

                x = 0.0
                for key, label in _FILTER_TABS:
                    is_act = key == cur_tab
                    pill_rc = NSMakeRect(x, 2, 46, 21)
                    if is_act:
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.24, 0.50, 0.96, 0.32).setFill()
                        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill_rc, 6, 6)
                        path.fill()
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.40, 0.66, 1.0, 0.55).setStroke()
                        path.setLineWidth_(1.0)
                        path.stroke()
                    else:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.05).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill_rc, 6, 6).fill()

                    attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            font_tab,
                            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.84, 0.92, 1.0, 1.0)
                            if is_act
                            else NSColor.colorWithCalibratedWhite_alpha_(0.66, 1.0),
                            para_c,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(label).drawInRect_withAttributes_(
                        NSMakeRect(x, 4.5, 46, 16), attrs
                    )
                    x += 52.0

                # 右侧计数提示
                para_r = NSMutableParagraphStyle.alloc().init()
                para_r.setAlignment_(2)
                cnt_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_(11.0),
                        NSColor.colorWithCalibratedWhite_alpha_(0.46, 1.0),
                        para_r,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(f"共 {len(self._ctrl._filtered)} 项").drawInRect_withAttributes_(
                    NSMakeRect(w - 90, 5, 88, 16), cnt_attrs
                )

        class MToolsClipboardListViewV3(NSView):
            ROW_H = 58.0

            def isFlipped(self):
                return True

            def initWithFrame_controller_(self, frame, controller):
                self = objc.super(MToolsClipboardListViewV3, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._ctrl = controller
                self._hover_idx = -1
                self._tracking = None
                self._thumb_cache = {}
                self._rebuild_tracking()
                return self

            @objc.python_method
            def _rebuild_tracking(self):
                if self._tracking is not None:
                    self.removeTrackingArea_(self._tracking)
                self._tracking = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                    self.bounds(),
                    NSTrackingMouseMoved
                    | NSTrackingMouseEnteredAndExited
                    | NSTrackingActiveAlways
                    | NSTrackingInVisibleRect,
                    self,
                    None,
                )
                self.addTrackingArea_(self._tracking)

            def updateTrackingAreas(self):
                objc.super(MToolsClipboardListViewV3, self).updateTrackingAreas()
                self._rebuild_tracking()

            def resetCursorRects(self):
                self.addCursorRect_cursor_(self.bounds(), NSCursor.pointingHandCursor())

            @objc.python_method
            def _get_nsimage(self, item: dict[str, Any]):
                p = item.get("thumb_path") or item.get("image_path")
                if not p:
                    return None
                if p in self._thumb_cache:
                    return self._thumb_cache[p]
                img = None
                if os.path.isfile(p):
                    try:
                        img = NSImage.alloc().initWithContentsOfFile_(p)
                    except Exception:
                        img = None
                self._thumb_cache[p] = img
                return img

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
                if not (0 <= idx < len(self._ctrl._filtered)):
                    return
                w = self.bounds().size.width
                ry = pt.y - idx * self.ROW_H
                if 14 <= ry <= 44:
                    if w - 62 <= pt.x <= w - 38:
                        self._ctrl.togglePinAtIndex_(idx)
                        return
                    if w - 36 <= pt.x <= w - 12:
                        self._ctrl.deleteAtIndex_(idx)
                        return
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
                            NSFont.systemFontOfSize_(12.5),
                            NSColor.colorWithCalibratedWhite_alpha_(0.55, 1.0),
                            para,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_("暂无记录，复制文字或图片即可自动收录").drawInRect_withAttributes_(
                        NSMakeRect(16, 68, w - 32, 26), attrs
                    )
                    return

                font_main = NSFont.systemFontOfSize_weight_(13.0, 0.15)
                font_meta = NSFont.systemFontOfSize_(11.0)
                font_badge = NSFont.monospacedDigitSystemFontOfSize_weight_(11.0, 0.25)
                para_clip = NSMutableParagraphStyle.alloc().init()
                para_clip.setLineBreakMode_(4)
                para_c = NSMutableParagraphStyle.alloc().init()
                para_c.setAlignment_(1)

                for i, item in enumerate(items):
                    y = i * self.ROW_H
                    row_rect = NSMakeRect(4, y + 2, w - 8, self.ROW_H - 4)
                    is_sel = i == sel
                    is_hov = i == self._hover_idx
                    if is_sel:
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.48, 0.96, 0.28).setFill()
                        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8)
                        path.fill()
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.40, 0.66, 1.0, 0.62).setStroke()
                        path.setLineWidth_(1.0)
                        path.stroke()
                    elif is_hov:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.075).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8).fill()
                    else:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.028).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(row_rect, 8, 8).fill()

                    is_pinned = bool(item.get("pinned"))
                    badge_txt = "★" if is_pinned else (str(i + 1) if i < 9 else "·")
                    badge_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            font_badge,
                            NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.78, 0.28, 1.0)
                            if is_pinned
                            else NSColor.colorWithCalibratedWhite_alpha_(0.52, 1.0),
                            para_c,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(badge_txt).drawInRect_withAttributes_(
                        NSMakeRect(10, y + 20, 20, 18), badge_attrs
                    )

                    text_left = 36.0
                    if item.get("kind") == "image":
                        thumb_rc = NSMakeRect(36, y + 9, 54, 40)
                        NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.9).setFill()
                        tpath = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(thumb_rc, 6, 6)
                        tpath.fill()
                        nsimg = self._get_nsimage(item)
                        if nsimg is not None:
                            from AppKit import NSGraphicsContext
                            NSGraphicsContext.saveGraphicsState()
                            tpath.addClip()
                            isz = nsimg.size()
                            if isz.width > 0 and isz.height > 0:
                                scale = min(54.0 / isz.width, 40.0 / isz.height)
                                dw, dh = isz.width * scale, isz.height * scale
                                dx = 36.0 + (54.0 - dw) * 0.5
                                dy = y + 9.0 + (40.0 - dh) * 0.5
                                nsimg.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                                    NSMakeRect(dx, dy, dw, dh),
                                    NSMakeRect(0, 0, isz.width, isz.height),
                                    2,
                                    1.0,
                                    True,
                                    None,
                                )
                            NSGraphicsContext.restoreGraphicsState()
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.14).setStroke()
                        tpath.setLineWidth_(0.8)
                        tpath.stroke()
                        text_left = 100.0

                    right_pad = 68.0 if (is_sel or is_hov) else 14.0
                    main_txt, sub_txt = _format_item_lines(item)

                    main_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [font_main, NSColor.colorWithCalibratedWhite_alpha_(0.95, 1.0), para_clip],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(main_txt).drawInRect_withAttributes_(
                        NSMakeRect(text_left, y + 11, max(40.0, w - text_left - right_pad), 18), main_attrs
                    )

                    meta_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [font_meta, NSColor.colorWithCalibratedWhite_alpha_(0.52, 1.0), para_clip],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(sub_txt).drawInRect_withAttributes_(
                        NSMakeRect(text_left, y + 32, max(40.0, w - text_left - right_pad), 15), meta_attrs
                    )

                    if is_sel or is_hov:
                        for bx, symbol, col in (
                            (w - 60, "★" if is_pinned else "☆", (1.0, 0.78, 0.28, 0.95) if is_pinned else (0.82, 0.85, 0.90, 0.85)),
                            (w - 34, "×", (0.92, 0.55, 0.55, 0.90)),
                        ):
                            brc = NSMakeRect(bx, y + 18, 22, 22)
                            NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.10).setFill()
                            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(brc, 5, 5).fill()
                            b_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                                [
                                    NSFont.systemFontOfSize_(12.5),
                                    NSColor.colorWithCalibratedRed_green_blue_alpha_(*col),
                                    para_c,
                                ],
                                [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                            )
                            NSString.stringWithString_(symbol).drawInRect_withAttributes_(
                                NSMakeRect(bx, y + 20, 22, 18), b_attrs
                            )

        class MToolsClipboardControllerV3(NSObject):
            def initWithData_(self, data):
                self = objc.super(MToolsClipboardControllerV3, self).init()
                if self is None:
                    return None
                self._title = str(data.get("title") or "剪贴板")
                self._all_items = [dict(x) for x in (data.get("items") or [])]
                self._auto_paste = bool(data.get("auto_paste", True))
                self._can_auto_paste = bool(data.get("can_auto_paste", True))
                self._request_permission = False
                self._pin_window = False
                self._active_tab = "all"
                self._filtered = filter_popup_items(self._all_items, "", self._active_tab)
                self._selected_idx = 0 if self._filtered else -1
                self._toggled_pins: list[str] = []
                self._deleted_ids: list[str] = []
                self._finished = False
                self._done_event = data.get("done_event")
                self._result_box = data.get("result_box")
                self._standalone = bool(data.get("standalone", False))
                self._prev_app = data.get("prev_app")
                self._panel = None
                self._top_bar = None
                self._search = None
                self._tab_bar = None
                self._list_view = None
                self._scroll = None
                self._footer = None
                return self

            @objc.python_method
            def _refresh_footer_text(self):
                if self._footer is None:
                    return
                if not self._can_auto_paste:
                    msg = "未授辅助功能权限：点击条目将先复制（手动 ⌘V），点「授权粘贴 ↗」开启自动粘贴"
                else:
                    act_verb = "自动粘贴" if self._auto_paste else "复制到剪贴板"
                    msg = f"拖动顶部横条移动  ·  回车/点击{act_verb}  ·  Tab 筛选  ·  Esc 关闭"
                self._footer.setStringValue_(msg)

            def toggleAutoPasteClicked(self):
                if not self._can_auto_paste:
                    # macOS 未授权时：一键启用自动粘贴并直达系统辅助功能授权引导
                    self._auto_paste = True
                    self._request_permission = True
                    self.finishWithResult_({"action": "cancel"})
                    return
                self._auto_paste = not self._auto_paste
                if self._top_bar is not None:
                    self._top_bar.setNeedsDisplay_(True)
                self._refresh_footer_text()

            def togglePinWindowClicked(self):
                self._pin_window = not self._pin_window
                if self._top_bar is not None:
                    self._top_bar.setNeedsDisplay_(True)

            @objc.python_method
            def _apply_filter(self):
                q = str(self._search.stringValue() or "") if self._search else ""
                self._filtered = filter_popup_items(self._all_items, q, self._active_tab)
                if not self._filtered:
                    self._selected_idx = -1
                else:
                    self._selected_idx = max(0, min(self._selected_idx, len(self._filtered) - 1))
                if self._tab_bar is not None:
                    self._tab_bar.setNeedsDisplay_(True)
                self._resize_list_view()

            def controlTextDidChange_(self, notification):
                self._selected_idx = 0
                self._apply_filter()

            def setFilterTab_(self, key):
                self._active_tab = str(key)
                self._selected_idx = 0
                self._apply_filter()

            def cycleFilterTab(self):
                keys = [k for k, _ in _FILTER_TABS]
                idx = (keys.index(self._active_tab) + 1) % len(keys) if self._active_tab in keys else 0
                self.setFilterTab_(keys[idx])

            def togglePinAtIndex_(self, idx):
                idx = int(idx)
                if not (0 <= idx < len(self._filtered)):
                    return
                target_id = str(self._filtered[idx].get("id") or "")
                for it in self._all_items:
                    if str(it.get("id")) == target_id:
                        it["pinned"] = not bool(it.get("pinned"))
                        break
                if target_id in self._toggled_pins:
                    self._toggled_pins.remove(target_id)
                else:
                    self._toggled_pins.append(target_id)
                self._apply_filter()

            def deleteAtIndex_(self, idx):
                idx = int(idx)
                if not (0 <= idx < len(self._filtered)):
                    return
                target_id = str(self._filtered[idx].get("id") or "")
                self._all_items = [it for it in self._all_items if str(it.get("id")) != target_id]
                if target_id and target_id not in self._deleted_ids:
                    self._deleted_ids.append(target_id)
                self._apply_filter()

            @objc.python_method
            def _resize_list_view(self):
                if self._list_view is None or self._scroll is None:
                    return
                vis_h = self._scroll.contentSize().height
                vis_w = self._scroll.contentSize().width
                total_h = max(vis_h, len(self._filtered) * self._list_view.ROW_H + 6)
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

            def cancelPopup(self):
                self.finishWithResult_({"action": "cancel"})

            def windowDidResignKey_(self, notification):
                if not self._finished and not self._pin_window:
                    self.cancelPopup()

            @objc.python_method
            def finishWithResult_(self, res):
                if self._finished:
                    return
                self._finished = True
                payload = dict(res) if isinstance(res, dict) else {"action": "cancel"}
                payload["auto_paste"] = bool(self._auto_paste)
                if self._request_permission:
                    payload["request_permission"] = True
                if self._prev_app is not None:
                    try:
                        payload["target_pid"] = int(self._prev_app.processIdentifier())
                    except Exception:
                        pass
                if self._toggled_pins:
                    payload["toggled_pins"] = list(self._toggled_pins)
                if self._deleted_ids:
                    payload["deleted_ids"] = list(self._deleted_ids)

                try:
                    if self._panel is not None:
                        self._panel.orderOut_(None)
                        self._panel.close()
                except Exception:
                    pass

                if payload.get("action") in ("select", "cancel") and not self._request_permission and self._prev_app is not None:
                    try:
                        self._prev_app.activateWithOptions_(1 << 1)
                    except Exception:
                        pass

                if self._result_box is not None:
                    self._result_box[0] = payload
                if self._done_event is not None:
                    self._done_event.set()
                if self._standalone:
                    from AppKit import NSApp, NSEvent
                    NSApp.stop_(None)
                    dummy = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                        15, NSMakeRect(0, 0, 0, 0).origin, 0, 0, 0, None, 0, 0, 0
                    )
                    NSApp.postEvent_atStart_(dummy, True)

        _MAC_POPUP_CLASSES = (
            MToolsClipboardPanelV3,
            MToolsClipboardRootV3,
            MToolsClipboardTopBarV3,
            MToolsClipboardTabBarV3,
            MToolsClipboardListViewV3,
            MToolsClipboardControllerV3,
        )
        return _MAC_POPUP_CLASSES


def _build_and_show_macos_panel(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
    can_auto_paste: bool,
    done_event: Optional[threading.Event] = None,
    result_box: Optional[list] = None,
    standalone: bool = False,
):
    from AppKit import (
        NSAppearance,
        NSApplication,
        NSColor,
        NSEvent,
        NSFloatingWindowLevel,
        NSFont,
        NSScreen,
        NSScrollView,
        NSTextField,
        NSWorkspace,
    )
    from Foundation import NSMakeRect

    PanelCls, RootCls, TopBarCls, TabBarCls, ListViewCls, CtrlCls = _ensure_macos_classes()
    prev_app = None
    try:
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None and front.processIdentifier() != os.getpid():
            prev_app = front
    except Exception:
        pass

    panel_w, panel_h = 416.0, 514.0
    mouse = NSEvent.mouseLocation()
    target_screen = NSScreen.mainScreen()
    for s in NSScreen.screens() or []:
        f = s.frame()
        if f.origin.x <= mouse.x <= f.origin.x + f.size.width and f.origin.y <= mouse.y <= f.origin.y + f.size.height:
            target_screen = s
            break
    vf = target_screen.visibleFrame() if target_screen is not None else NSMakeRect(100, 100, 1280, 800)
    px = max(vf.origin.x + 12, min(mouse.x - panel_w * 0.5, vf.origin.x + vf.size.width - panel_w - 12))
    py = max(vf.origin.y + 12, min(mouse.y - panel_h + 28, vf.origin.y + vf.size.height - panel_h - 12))

    ctrl = CtrlCls.alloc().initWithData_(
        {
            "title": title,
            "items": items[:80],
            "auto_paste": auto_paste,
            "can_auto_paste": can_auto_paste,
            "done_event": done_event,
            "result_box": result_box,
            "standalone": standalone,
            "prev_app": prev_app,
        }
    )

    panel = PanelCls.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(px, py, panel_w, panel_h), 0, 2, False
    )
    panel._controller = ctrl
    panel.setDelegate_(ctrl)
    panel.setLevel_(NSFloatingWindowLevel + 5)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setMovableByWindowBackground_(True)
    panel.setCollectionBehavior_((1 << 0) | (1 << 4))
    try:
        dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
        if dark is not None:
            panel.setAppearance_(dark)
    except Exception:
        pass

    root = RootCls.alloc().initWithFrame_(NSMakeRect(0, 0, panel_w, panel_h))
    root.setMaterial_(13)
    root.setBlendingMode_(0)
    root.setState_(1)
    root.setWantsLayer_(True)
    root.layer().setCornerRadius_(14.0)
    root.layer().setMasksToBounds_(True)
    root.layer().setBorderWidth_(1.0)
    try:
        from Quartz import CGColorCreateGenericRGB
        root.layer().setBorderColor_(CGColorCreateGenericRGB(1.0, 1.0, 1.0, 0.14))
    except Exception:
        pass
    panel.setContentView_(root)

    # 1. 顶部独立抓手带 + 标题与快捷开关行（高度 42px，彻底避免抓手条与按钮重叠）
    top_bar = TopBarCls.alloc().initWithFrame_controller_(NSMakeRect(12, panel_h - 44, panel_w - 24, 42), ctrl)
    root.addSubview_(top_bar)

    # 2. 搜索框
    placeholder = f"搜索剪贴板（{hotkey_hint}）..." if hotkey_hint else "搜索剪贴板..."
    search = NSTextField.alloc().initWithFrame_(NSMakeRect(12, panel_h - 79, panel_w - 24, 29))
    search.setPlaceholderString_(placeholder)
    search.setFont_(NSFont.systemFontOfSize_(13.0))
    search.setFocusRingType_(1)
    search.setBezeled_(True)
    search.setDrawsBackground_(True)
    search.setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.10, 0.92))
    search.setTextColor_(NSColor.whiteColor())
    search.setDelegate_(ctrl)
    root.addSubview_(search)

    # 3. 筛选胶囊条
    tab_bar = TabBarCls.alloc().initWithFrame_controller_(NSMakeRect(12, panel_h - 110, panel_w - 24, 25), ctrl)
    root.addSubview_(tab_bar)

    # 4. 滚动列表
    scroll_h = panel_h - 140
    scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(8, 26, panel_w - 16, scroll_h))
    scroll.setHasVerticalScroller_(True)
    scroll.setDrawsBackground_(False)
    scroll.setBorderType_(0)
    list_view = ListViewCls.alloc().initWithFrame_controller_(
        NSMakeRect(0, 0, panel_w - 16, max(scroll_h, len(items[:80]) * 58.0 + 6)), ctrl
    )
    scroll.setDocumentView_(list_view)
    root.addSubview_(scroll)

    # 5. 底栏状态（按住底栏也可拖动）
    footer = NSTextField.labelWithString_("")
    footer.setFrame_(NSMakeRect(12, 6, panel_w - 24, 15))
    footer.setFont_(NSFont.systemFontOfSize_(10.5))
    footer.setTextColor_(NSColor.colorWithCalibratedWhite_alpha_(0.50, 1.0))
    root.addSubview_(footer)

    ctrl._panel = panel
    ctrl._top_bar = top_bar
    ctrl._search = search
    ctrl._tab_bar = tab_bar
    ctrl._list_view = list_view
    ctrl._scroll = scroll
    ctrl._footer = footer
    ctrl._refresh_footer_text()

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
    can_auto_paste: bool,
) -> Optional[dict[str, Any]]:
    global _ACTIVE_MAC_CTRL
    from Foundation import NSOperationQueue

    done = threading.Event()
    result_box: list[Optional[dict[str, Any]]] = [None]

    def _show():
        global _ACTIVE_MAC_CTRL
        try:
            ctrl = _build_and_show_macos_panel(
                items,
                title=title,
                hotkey_hint=hotkey_hint,
                auto_paste=auto_paste,
                can_auto_paste=can_auto_paste,
                done_event=done,
                result_box=result_box,
                standalone=False,
            )
            with _ACTIVE_LOCK:
                _ACTIVE_MAC_CTRL = ctrl
        except Exception as ex:
            logger.error(f"macOS 嵌入式剪贴板浮窗创建失败: {ex}")
            done.set()

    NSOperationQueue.mainQueue().addOperationWithBlock_(_show)
    done.wait(timeout=600)
    with _ACTIVE_LOCK:
        _ACTIVE_MAC_CTRL = None
    return result_box[0]


def _run_macos_panel_standalone_cli() -> None:
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    from AppKit import NSApplication

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)
    result_box: list[Optional[dict[str, Any]]] = [None]
    _build_and_show_macos_panel(
        data.get("items") or [],
        title=data.get("title") or "剪贴板",
        hotkey_hint=data.get("hotkey_hint") or "",
        auto_paste=bool(data.get("auto_paste", True)),
        can_auto_paste=bool(data.get("can_auto_paste", True)),
        result_box=result_box,
        standalone=True,
    )
    app.run()
    if result_box[0] is not None:
        sys.stdout.write(json.dumps(result_box[0], ensure_ascii=False) + "\n")
        sys.stdout.flush()


# ═══════════════════════════════════════════════════════════════════
#  Windows 64 位安全原生可拖动极简浮窗实现（ctypes + StretchDIBits）
# ═══════════════════════════════════════════════════════════════════

def _show_win32_popup(
    items: list[dict[str, Any]],
    *,
    title: str,
    hotkey_hint: str,
    auto_paste: bool,
    can_auto_paste: bool = True,
) -> Optional[dict[str, Any]]:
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
            load_bgra_thumbnail_dib,
            restore_foreground_window,
            rgb,
        )
    except Exception as ex:
        logger.warning(f"加载 Win32 浮窗模块失败: {ex}")
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    bind_win32_popup_apis(user32, gdi32, kernel32)

    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    WS_CHILD = 0x40000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    ES_AUTOHSCROLL = 0x0080
    SW_SHOW = 5
    WM_DESTROY = 0x0002
    WM_ACTIVATE = 0x0006
    WM_PAINT = 0x000F
    WM_CLOSE = 0x0010
    WM_ERASEBKGND = 0x0014
    WM_SETFONT = 0x0030
    WM_NCLBUTTONDOWN = 0x00A1
    WM_KEYDOWN = 0x0100
    WM_SYSKEYDOWN = 0x0104
    WM_COMMAND = 0x0111
    WM_CTLCOLOREDIT = 0x0133
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_MOUSEWHEEL = 0x020A
    EM_SETCUEBANNER = 0x1501
    EN_CHANGE = 0x0300
    WA_INACTIVE = 0
    HTCAPTION = 2
    VK_TAB = 0x09
    VK_RETURN = 0x0D
    VK_CONTROL = 0x11
    VK_MENU = 0x12
    VK_ESCAPE = 0x1B
    VK_PRIOR = 0x21
    VK_NEXT = 0x22
    VK_UP = 0x26
    VK_DOWN = 0x28
    DT_LEFT = 0x0000
    DT_CENTER = 0x0001
    DT_RIGHT = 0x0002
    DT_VCENTER = 0x0004
    DT_SINGLELINE = 0x0020
    DT_END_ELLIPSIS = 0x8000
    DT_NOPREFIX = 0x0800
    TRANSPARENT = 1
    IDC_ARROW = 32512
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
    wx, wy, win_w, win_h, sc = compute_win32_popup_rect(user32, 416, 514)

    def S(px: int) -> int:
        return int(round(px * sc))

    pad_x = S(12)
    top_h = S(44)
    search_y = S(47)
    search_h = S(30)
    tabs_y = S(84)
    tabs_h = S(25)
    list_top = S(116)
    footer_h = S(26)
    list_h = win_h - list_top - footer_h
    row_h = S(58)
    thumb_max_w, thumb_max_h = S(52), S(38)

    _top_layout = compute_clipboard_topbar_layout(float(win_w), scale=sc, pad_x=float(pad_x))

    def _ibox(rc: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        return (int(round(rc[0])), int(round(rc[1])), int(round(rc[2])), int(round(rc[3])))

    grip_box = _ibox(_top_layout["grip"])
    title_box = _ibox(_top_layout["title"])
    ap_btn_box = _ibox(_top_layout["ap_btn"])
    pin_btn_box = _ibox(_top_layout["pin_btn"])
    open_btn_box = _ibox(_top_layout["open_btn"])

    all_items_copy = [dict(x) for x in items[:80]]
    state: dict[str, Any] = {
        "all_items": all_items_copy,
        "auto_paste": bool(auto_paste),
        "pin_window": False,
        "tab": "all",
        "filtered": filter_popup_items(all_items_copy, "", "all"),
        "selected": 0 if all_items_copy else -1,
        "hover": -1,
        "hover_ctrl": "",
        "scroll": 0,
        "toggled_pins": [],
        "deleted_ids": [],
        "result_action": "cancel",
        "selected_item": None,
        "edit_hwnd": None,
        "ready": False,
        "shown_at": 0.0,
        "closed": False,
        "thumb_cache": {},
    }

    BG_RGB = (22, 25, 32)
    EDIT_BG_RGB = (31, 36, 46)
    bg_brush = gdi32.CreateSolidBrush(rgb(*BG_RGB))
    grip_brush = gdi32.CreateSolidBrush(rgb(86, 94, 112))
    border_brush = gdi32.CreateSolidBrush(rgb(54, 60, 74))
    edit_bg_brush = gdi32.CreateSolidBrush(rgb(*EDIT_BG_RGB))
    card_brush = gdi32.CreateSolidBrush(rgb(30, 35, 45))
    hov_brush = gdi32.CreateSolidBrush(rgb(38, 44, 56))
    sel_brush = gdi32.CreateSolidBrush(rgb(33, 56, 96))
    sel_border_brush = gdi32.CreateSolidBrush(rgb(78, 140, 238))
    tab_act_brush = gdi32.CreateSolidBrush(rgb(44, 82, 146))
    tab_idle_brush = gdi32.CreateSolidBrush(rgb(31, 36, 46))
    act_btn_brush = gdi32.CreateSolidBrush(rgb(46, 54, 68))

    font_main = gdi32.CreateFontW(-S(13), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI Variable Text")
    if not font_main:
        font_main = gdi32.CreateFontW(-S(13), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_meta = gdi32.CreateFontW(-S(11), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
    font_tab = gdi32.CreateFontW(-S(11), 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")

    def _in_box(mx: int, my: int, box: tuple[int, int, int, int]) -> bool:
        return box[0] <= mx <= box[2] and box[1] <= my <= box[3]

    def get_query() -> str:
        eh = state["edit_hwnd"]
        if not eh:
            return ""
        ln = user32.GetWindowTextLengthW(eh)
        if ln <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(ln + 2)
        user32.GetWindowTextW(eh, buf, ln + 1)
        return buf.value or ""

    def apply_filter(hwnd, reset_sel: bool = True) -> None:
        state["filtered"] = filter_popup_items(state["all_items"], get_query(), state["tab"])
        if not state["filtered"]:
            state["selected"] = -1
            state["scroll"] = 0
        elif reset_sel:
            state["selected"] = 0
            state["scroll"] = 0
        else:
            state["selected"] = max(0, min(state["selected"], len(state["filtered"]) - 1))
        user32.InvalidateRect(hwnd, None, False)

    def ensure_visible() -> None:
        idx = state["selected"]
        if idx < 0:
            return
        top_y = idx * row_h
        if top_y < state["scroll"]:
            state["scroll"] = top_y
        elif top_y + row_h > state["scroll"] + list_h:
            state["scroll"] = max(0, top_y + row_h - list_h)

    def close_with(hwnd, action: str, item: Optional[dict[str, Any]] = None) -> None:
        if state["closed"]:
            return
        state["closed"] = True
        state["result_action"] = action
        state["selected_item"] = item
        user32.DestroyWindow(hwnd)

    def get_thumb(item: dict[str, Any]):
        p = item.get("thumb_path") or item.get("image_path")
        if not p:
            return None
        cache = state["thumb_cache"]
        if p not in cache:
            cache[p] = load_bgra_thumbnail_dib(p, thumb_max_w, thumb_max_h)
        return cache[p]

    def wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_CLOSE:
            close_with(hwnd, "cancel")
            return 0
        if msg == WM_ACTIVATE:
            if (wparam & 0xFFFF) == WA_INACTIVE and state["ready"] and not state["pin_window"]:
                if (time.monotonic() - state["shown_at"]) >= 0.30:
                    other_is_child = bool(
                        lparam
                        and (
                            (state["edit_hwnd"] and int(lparam) == int(state["edit_hwnd"]))
                            or user32.IsChild(hwnd, lparam)
                        )
                    )
                    if not other_is_child:
                        close_with(hwnd, "cancel")
            return 0
        if msg == WM_CTLCOLOREDIT:
            gdi32.SetTextColor(wparam, rgb(242, 245, 250))
            gdi32.SetBkColor(wparam, rgb(*EDIT_BG_RGB))
            return edit_bg_brush
        if msg == WM_COMMAND:
            code = (wparam >> 16) & 0xFFFF
            if code == EN_CHANGE:
                apply_filter(hwnd, reset_sel=True)
            return 0
        if msg == WM_MOUSEWHEEL:
            delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
            max_sc = max(0, len(state["filtered"]) * row_h - list_h)
            state["scroll"] = max(0, min(max_sc, state["scroll"] - int((delta / 120.0) * row_h)))
            user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_MOUSEMOVE:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            nh_ctrl = ""
            if _in_box(mx, my, ap_btn_box):
                nh_ctrl = "ap"
            elif _in_box(mx, my, pin_btn_box):
                nh_ctrl = "pin"
            elif _in_box(mx, my, open_btn_box):
                nh_ctrl = "open"
            elif tabs_y <= my <= tabs_y + tabs_h:
                tx = pad_x + S(3)
                tab_w = S(48)
                tab_step = S(50)
                for k, _lbl in _FILTER_TABS:
                    if tx <= mx <= tx + tab_w:
                        nh_ctrl = f"tab:{k}"
                        break
                    tx += tab_step

            if list_top <= my < win_h - footer_h:
                idx = (my - list_top + state["scroll"]) // row_h
                nh = idx if 0 <= idx < len(state["filtered"]) else -1
            else:
                nh = -1
            if nh != state["hover"] or nh_ctrl != state["hover_ctrl"]:
                state["hover"] = nh
                state["hover_ctrl"] = nh_ctrl
                user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_LBUTTONDOWN:
            mx = ctypes.c_short(lparam & 0xFFFF).value
            my = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            # 顶栏快捷胶囊点击
            if _in_box(mx, my, ap_btn_box):
                state["auto_paste"] = not state["auto_paste"]
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if _in_box(mx, my, pin_btn_box):
                state["pin_window"] = not state["pin_window"]
                user32.InvalidateRect(hwnd, None, False)
                return 0
            if _in_box(mx, my, open_btn_box):
                close_with(hwnd, "open_full")
                return 0
            # 点击搜索框左侧图标区也聚焦输入框
            if search_y <= my <= search_y + search_h and pad_x <= mx <= win_w - pad_x:
                if state["edit_hwnd"]:
                    user32.SetFocus(state["edit_hwnd"])
                return 0
            # 按住顶栏或底栏空白处自由拖动整个浮窗
            if my <= top_h or my >= win_h - footer_h:
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
                return 0
            # 筛选分段胶囊条
            if tabs_y <= my <= tabs_y + tabs_h:
                tx = pad_x + S(3)
                tab_w = S(48)
                tab_step = S(50)
                for k, _lbl in _FILTER_TABS:
                    if tx <= mx <= tx + tab_w:
                        state["tab"] = k
                        apply_filter(hwnd, reset_sel=True)
                        return 0
                    tx += tab_step
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
                return 0
            # 列表项点击
            if list_top <= my < win_h - footer_h:
                idx = (my - list_top + state["scroll"]) // row_h
                if 0 <= idx < len(state["filtered"]):
                    ry = (my - list_top + state["scroll"]) - idx * row_h
                    if S(14) <= ry <= S(44):
                        if win_w - S(66) <= mx <= win_w - S(40):
                            tid = str(state["filtered"][idx].get("id") or "")
                            for it in state["all_items"]:
                                if str(it.get("id")) == tid:
                                    it["pinned"] = not bool(it.get("pinned"))
                                    break
                            if tid in state["toggled_pins"]:
                                state["toggled_pins"].remove(tid)
                            else:
                                state["toggled_pins"].append(tid)
                            apply_filter(hwnd, reset_sel=False)
                            return 0
                        if win_w - S(38) <= mx <= win_w - S(12):
                            tid = str(state["filtered"][idx].get("id") or "")
                            state["all_items"] = [x for x in state["all_items"] if str(x.get("id")) != tid]
                            if tid and tid not in state["deleted_ids"]:
                                state["deleted_ids"].append(tid)
                            apply_filter(hwnd, reset_sel=False)
                            return 0
                    close_with(hwnd, "select", state["filtered"][idx])
                return 0
            return 0
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc_screen = user32.BeginPaint(hwnd, ctypes.byref(ps))
            hdc = gdi32.CreateCompatibleDC(hdc_screen)
            hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, win_w, win_h)
            old_bmp = gdi32.SelectObject(hdc, hbmp)

            # 1. 使用 2x 超采样抗锯齿画布一次性绘制圆角卡片、搜索栏、分段标签、圆角胶囊与纤细滚动条
            cv_bg = Win32ModernCanvas(win_w, win_h, BG_RGB, ss=2)

            # (a) 先绘制列表区可见圆角卡片，随后用顶栏/底栏遮罩做精确视口裁切
            if state["filtered"]:
                for idx, it in enumerate(state["filtered"]):
                    y = list_top + idx * row_h - state["scroll"]
                    if y + row_h <= list_top or y >= win_h - footer_h:
                        continue
                    is_sel = idx == state["selected"]
                    is_hov = idx == state["hover"]
                    c_box = (S(10), y + S(2), win_w - S(10), y + row_h - S(3))
                    if is_sel:
                        cv_bg.round_rect(c_box, radius=S(9), fill=(31, 52, 88), outline=(74, 136, 232), width=1.0)
                        cv_bg.round_rect(
                            (S(13), y + S(15), S(16), y + row_h - S(16)),
                            radius=S(1.5),
                            fill=(96, 165, 250),
                        )
                    elif is_hov:
                        cv_bg.round_rect(c_box, radius=S(9), fill=(35, 41, 53), outline=(56, 65, 82), width=1.0)
                    else:
                        cv_bg.round_rect(c_box, radius=S(9), fill=(28, 33, 43), outline=(41, 47, 60), width=1.0)

                    if it.get("kind") == "image":
                        cv_bg.round_rect(
                            (S(38), y + S(9), S(38) + thumb_max_w, y + S(9) + thumb_max_h),
                            radius=S(6),
                            fill=(20, 23, 30),
                            outline=(48, 56, 70),
                            width=1.0,
                        )
                    if is_sel or is_hov:
                        act_fill = (44, 66, 104) if is_sel else (45, 52, 66)
                        act_bdr = (68, 108, 174) if is_sel else (60, 69, 86)
                        cv_bg.round_rect((win_w - S(64), y + S(17), win_w - S(42), y + S(39)), radius=S(6), fill=act_fill, outline=act_bdr)
                        cv_bg.round_rect((win_w - S(37), y + S(17), win_w - S(15), y + S(39)), radius=S(6), fill=act_fill, outline=act_bdr)

            # (b) 顶栏与底栏视口遮罩（确保半滚出列表顶/底边界的卡片被干净裁切）
            cv_bg.round_rect((0, 0, win_w, list_top), radius=0, fill=BG_RGB)
            cv_bg.round_rect((0, win_h - footer_h, win_w, win_h), radius=0, fill=BG_RGB)
            cv_bg.hline(pad_x, win_w - pad_x, win_h - footer_h, (38, 44, 56), width=1.0)

            if state["filtered"]:
                cv_bg.scrollbar(
                    win_w - S(3),
                    list_top + S(3),
                    win_h - footer_h - S(3),
                    state["scroll"],
                    list_h,
                    len(state["filtered"]) * row_h,
                    bar_width=max(3.0, 3.5 * sc),
                    thumb_color=(82, 94, 118),
                )

            # (c) 顶栏抓手、圆角操作胶囊、一体化单层搜索框与分段筛选标签栏
            cv_bg.round_rect(grip_box, radius=S(2), fill=(76, 86, 106))

            for key_id, box, is_on in (
                ("ap", ap_btn_box, state["auto_paste"]),
                ("pin", pin_btn_box, state["pin_window"]),
                ("open", open_btn_box, False),
            ):
                is_h = state["hover_ctrl"] == key_id
                if is_on:
                    fill_c = (38, 70, 122) if is_h else (33, 60, 106)
                    bdr_c = (82, 146, 242)
                else:
                    fill_c = (40, 46, 58) if is_h else (31, 36, 46)
                    bdr_c = (64, 73, 92) if is_h else (48, 55, 70)
                cv_bg.round_rect(box, radius=S(7), fill=fill_c, outline=bdr_c, width=1.0)

            edit_focused = bool(state["edit_hwnd"] and user32.GetFocus() == state["edit_hwnd"])
            cv_bg.round_rect(
                (pad_x, search_y, win_w - pad_x, search_y + search_h),
                radius=S(8),
                fill=EDIT_BG_RGB,
                outline=(74, 134, 228) if edit_focused else (52, 60, 76),
                width=1.0,
            )
            cv_bg.search_icon(
                pad_x + S(13),
                search_y + search_h * 0.5,
                S(5.2),
                color=(138, 168, 220) if edit_focused else (126, 138, 160),
                width=max(1.2, 1.35 * sc),
            )

            tab_w = S(48)
            tab_step = S(50)
            seg_total_w = S(3) * 2 + tab_step * (len(_FILTER_TABS) - 1) + tab_w
            cv_bg.round_rect(
                (pad_x, tabs_y, pad_x + seg_total_w, tabs_y + tabs_h),
                radius=S(8),
                fill=(28, 32, 41),
                outline=(45, 52, 66),
                width=1.0,
            )
            tx = pad_x + S(3)
            for k, _lbl in _FILTER_TABS:
                is_act = k == state["tab"]
                is_th = state["hover_ctrl"] == f"tab:{k}"
                if is_act:
                    cv_bg.round_rect(
                        (tx, tabs_y + S(2), tx + tab_w, tabs_y + tabs_h - S(2)),
                        radius=S(6),
                        fill=(44, 82, 146),
                        outline=(78, 138, 234),
                        width=1.0,
                    )
                elif is_th:
                    cv_bg.round_rect(
                        (tx, tabs_y + S(2), tx + tab_w, tabs_y + tabs_h - S(2)),
                        radius=S(6),
                        fill=(36, 42, 54),
                    )
                tx += tab_step

            draw_bgra_dib(gdi32, hdc, 0, 0, win_w, win_h, win_w, win_h, cv_bg.to_bgra_bytes())
            gdi32.SetBkMode(hdc, TRANSPARENT)

            # 2. 原生 ClearType 文字与缩略图绘制
            gdi32.SelectObject(hdc, font_tab)
            gdi32.SetTextColor(hdc, rgb(232, 238, 248))
            hdr_rc = wintypes.RECT(*title_box)
            user32.DrawTextW(hdc, title, -1, ctypes.byref(hdr_rc), DT_LEFT | DT_VCENTER | DT_SINGLELINE)

            for box, lbl, is_on in (
                (ap_btn_box, "● 自动粘贴" if state["auto_paste"] else "仅复制", state["auto_paste"]),
                (pin_btn_box, "已置顶" if state["pin_window"] else "置顶", state["pin_window"]),
                (open_btn_box, "主窗 ↗", False),
            ):
                brc = wintypes.RECT(*box)
                gdi32.SetTextColor(
                    hdc,
                    rgb(228, 240, 255) if is_on else (rgb(148, 196, 255) if box == open_btn_box else rgb(176, 186, 204)),
                )
                user32.DrawTextW(hdc, lbl, -1, ctypes.byref(brc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

            # 分段筛选标签文字
            tx = pad_x + S(3)
            for k, lbl in _FILTER_TABS:
                is_act = k == state["tab"]
                trc = wintypes.RECT(tx, tabs_y, tx + tab_w, tabs_y + tabs_h)
                gdi32.SetTextColor(hdc, rgb(236, 244, 255) if is_act else rgb(156, 166, 184))
                user32.DrawTextW(hdc, lbl, -1, ctypes.byref(trc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
                tx += tab_step

            gdi32.SelectObject(hdc, font_meta)
            gdi32.SetTextColor(hdc, rgb(124, 134, 152))
            cnt_rc = wintypes.RECT(win_w - pad_x - S(88), tabs_y, win_w - pad_x, tabs_y + tabs_h)
            user32.DrawTextW(hdc, f"共 {len(state['filtered'])} 项", -1, ctypes.byref(cnt_rc), DT_RIGHT | DT_VCENTER | DT_SINGLELINE)

            # 列表区文字与缩略图（严格裁剪在列表视口内）
            saved_dc = gdi32.SaveDC(hdc)
            gdi32.IntersectClipRect(hdc, 0, list_top, win_w, win_h - footer_h)
            if not state["filtered"]:
                gdi32.SelectObject(hdc, font_main)
                gdi32.SetTextColor(hdc, rgb(136, 145, 162))
                empty_rc = wintypes.RECT(pad_x, list_top + S(60), win_w - pad_x, list_top + S(96))
                user32.DrawTextW(
                    hdc,
                    "暂无记录，复制文字或图片即可自动收录",
                    -1,
                    ctypes.byref(empty_rc),
                    DT_CENTER | DT_VCENTER | DT_SINGLELINE,
                )
            else:
                for idx, it in enumerate(state["filtered"]):
                    y = list_top + idx * row_h - state["scroll"]
                    if y + row_h <= list_top or y >= win_h - footer_h:
                        continue
                    is_sel = idx == state["selected"]
                    is_hov = idx == state["hover"]

                    is_pin = bool(it.get("pinned"))
                    badge = "★" if is_pin else (str(idx + 1) if idx < 9 else "·")
                    gdi32.SelectObject(hdc, font_meta)
                    gdi32.SetTextColor(hdc, rgb(255, 204, 78) if is_pin else (rgb(168, 198, 245) if is_sel else rgb(132, 143, 163)))
                    b_rc = wintypes.RECT(S(16), y + S(17), S(35), y + S(39))
                    user32.DrawTextW(hdc, badge, -1, ctypes.byref(b_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

                    text_left = S(40)
                    if it.get("kind") == "image":
                        dib_info = get_thumb(it)
                        if dib_info is not None:
                            tw, th, bgra_bytes = dib_info
                            dx = S(38) + (thumb_max_w - tw) // 2
                            dy = y + S(9) + (thumb_max_h - th) // 2
                            draw_bgra_dib(gdi32, hdc, dx, dy, tw, th, tw, th, bgra_bytes)
                        text_left = S(100)

                    right_limit = win_w - (S(70) if (is_sel or is_hov) else S(18))
                    main_txt, sub_txt = _format_item_lines(it)

                    gdi32.SelectObject(hdc, font_main)
                    gdi32.SetTextColor(hdc, rgb(244, 247, 252))
                    m_rc = wintypes.RECT(text_left, y + S(9), max(text_left + 20, right_limit), y + S(29))
                    user32.DrawTextW(
                        hdc, main_txt, -1, ctypes.byref(m_rc),
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX,
                    )

                    gdi32.SelectObject(hdc, font_meta)
                    gdi32.SetTextColor(hdc, rgb(164, 182, 212) if is_sel else rgb(138, 148, 166))
                    s_rc = wintypes.RECT(text_left, y + S(30), max(text_left + 20, right_limit), y + S(47))
                    user32.DrawTextW(
                        hdc, sub_txt, -1, ctypes.byref(s_rc),
                        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX,
                    )

                    if is_sel or is_hov:
                        pin_rc = wintypes.RECT(win_w - S(64), y + S(17), win_w - S(42), y + S(39))
                        del_rc = wintypes.RECT(win_w - S(37), y + S(17), win_w - S(15), y + S(39))
                        gdi32.SetTextColor(hdc, rgb(255, 204, 78) if is_pin else rgb(214, 222, 236))
                        user32.DrawTextW(hdc, "★" if is_pin else "☆", -1, ctypes.byref(pin_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
                        gdi32.SetTextColor(hdc, rgb(242, 142, 142))
                        user32.DrawTextW(hdc, "×", -1, ctypes.byref(del_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            gdi32.RestoreDC(hdc, saved_dc)

            gdi32.SelectObject(hdc, font_meta)
            gdi32.SetTextColor(hdc, rgb(126, 136, 154))
            act_verb = "自动粘贴" if state["auto_paste"] else "复制到剪贴板"
            hint_txt = f"按住顶栏拖动  ·  回车/点击{act_verb}  ·  Tab 筛选  ·  Esc 关闭"
            h_rc = wintypes.RECT(pad_x, win_h - footer_h, win_w - pad_x, win_h)
            user32.DrawTextW(hdc, hint_txt, -1, ctypes.byref(h_rc), DT_LEFT | DT_VCENTER | DT_SINGLELINE)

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
    cls_name = f"MToolsClipPopupV3_{os.getpid()}_{threading.get_ident()}"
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
        for obj in (
            bg_brush, grip_brush, border_brush, edit_bg_brush, card_brush, hov_brush,
            sel_brush, sel_border_brush, tab_act_brush, tab_idle_brush, act_btn_brush,
            font_main, font_meta, font_tab,
        ):
            try:
                gdi32.DeleteObject(obj)
            except Exception:
                pass
        try:
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass
        return None

    msg = wintypes.MSG()
    try:
        with _ACTIVE_LOCK:
            _ACTIVE_WIN32_HWND = int(hwnd)

        apply_win11_dark_rounded_window(hwnd)

        edit_hwnd = user32.CreateWindowExW(
            0,
            "EDIT",
            "",
            WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL,
            pad_x + S(26),
            search_y + S(6),
            win_w - pad_x * 2 - S(34),
            search_h - S(11),
            hwnd,
            None,
            hinst,
            None,
        )
        state["edit_hwnd"] = edit_hwnd
        if edit_hwnd:
            apply_dark_control_theme(edit_hwnd)
            user32.SendMessageW(edit_hwnd, WM_SETFONT, font_main, 1)
            cue = f"搜索剪贴板 ({hotkey_hint})..." if hotkey_hint else "搜索剪贴板..."
            cue_buf = ctypes.create_unicode_buffer(cue)
            user32.SendMessageW(edit_hwnd, EM_SETCUEBANNER, 1, ctypes.addressof(cue_buf))

        user32.ShowWindow(hwnd, SW_SHOW)
        user32.UpdateWindow(hwnd)
        force_foreground_and_focus(user32, kernel32, hwnd, focus_hwnd=edit_hwnd)
        state["shown_at"] = time.monotonic()
        state["ready"] = True

        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message in (WM_KEYDOWN, WM_SYSKEYDOWN):
                vk = int(msg.wParam)
                ctrl_down = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
                alt_down = bool(user32.GetKeyState(VK_MENU) & 0x8000) or (msg.message == WM_SYSKEYDOWN)
                if vk == VK_ESCAPE:
                    close_with(hwnd, "cancel")
                    continue
                if vk == VK_TAB:
                    keys = [k for k, _ in _FILTER_TABS]
                    cur_i = keys.index(state["tab"]) if state["tab"] in keys else 0
                    state["tab"] = keys[(cur_i + 1) % len(keys)]
                    apply_filter(hwnd, reset_sel=True)
                    continue
                if vk == VK_UP and state["filtered"]:
                    state["selected"] = max(0, state["selected"] - 1)
                    ensure_visible()
                    user32.InvalidateRect(hwnd, None, False)
                    continue
                if vk == VK_DOWN and state["filtered"]:
                    state["selected"] = min(len(state["filtered"]) - 1, state["selected"] + 1)
                    ensure_visible()
                    user32.InvalidateRect(hwnd, None, False)
                    continue
                if vk == VK_PRIOR and state["filtered"]:
                    state["selected"] = max(0, state["selected"] - 5)
                    ensure_visible()
                    user32.InvalidateRect(hwnd, None, False)
                    continue
                if vk == VK_NEXT and state["filtered"]:
                    state["selected"] = min(len(state["filtered"]) - 1, state["selected"] + 5)
                    ensure_visible()
                    user32.InvalidateRect(hwnd, None, False)
                    continue
                if vk == VK_RETURN:
                    if 0 <= state["selected"] < len(state["filtered"]):
                        close_with(hwnd, "select", state["filtered"][state["selected"]])
                    continue
                if (alt_down or ctrl_down) and 0x31 <= vk <= 0x39:
                    quick_idx = vk - 0x31
                    if quick_idx < len(state["filtered"]):
                        close_with(hwnd, "select", state["filtered"][quick_idx])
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
        for obj in (
            bg_brush, grip_brush, border_brush, edit_bg_brush, card_brush, hov_brush,
            sel_brush, sel_border_brush, tab_act_brush, tab_idle_brush, act_btn_brush,
            font_main, font_meta, font_tab,
        ):
            try:
                gdi32.DeleteObject(obj)
            except Exception:
                pass
        try:
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            pass

    if state["result_action"] in ("select", "cancel") and prev_hwnd:
        restore_foreground_window(user32, kernel32, prev_hwnd)

    out_payload: dict[str, Any] = {
        "action": state["result_action"],
        "auto_paste": bool(state["auto_paste"]),
    }
    if state["result_action"] == "select" and state["selected_item"] is not None:
        out_payload["item"] = state["selected_item"]
    if state["toggled_pins"]:
        out_payload["toggled_pins"] = list(state["toggled_pins"])
    if state["deleted_ids"]:
        out_payload["deleted_ids"] = list(state["deleted_ids"])
    return out_payload


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_macos_panel_standalone_cli()
