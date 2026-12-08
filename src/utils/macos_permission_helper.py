# -*- coding: utf-8 -*-
"""macOS 常驻置顶「拖入授权助手」悬浮窗（原生 AppKit NSDraggingSource，零新增依赖）。

核心体验（参考 Bob / Snipaste / Raycast 经典方案）：
- 置顶常驻于「系统设置」窗口之上（NSFloatingWindowLevel + 10，setHidesOnDeactivate(False)），
  点击系统设置解锁或切换面板时悬浮助手不会消失；
- 内置原生 macOS 文件拖拽源卡片（NSDraggingSource + NSURL.fileURLWithPath_ + 真实应用图标），
  用户按住卡片直接拖进左侧「隐私与安全性」列表即可完成添加；
- 每 0.7 秒自动轮询真实 TCC 授权状态，勾选生效后瞬间变绿提示；
- 自动识别旧版 / 同名 MTools 冲突与 App Translocation，内置「重置旧版 TCC 记录 (tccutil)」与「点 - 删除旧项」指引。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

from utils.logger import logger

_HELPER_TABS: list[tuple[str, str]] = [
    ("screen_recording", "屏幕录制"),
    ("accessibility", "辅助功能"),
    ("microphone", "麦克风"),
    ("full_disk_access", "完全磁盘"),
]

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_PROC: Optional[subprocess.Popen] = None
_ACTIVE_CTRL: Any = None


def compute_perm_helper_layout(
    width: float = 344.0,
    *,
    target_count: int = 1,
    has_conflict: bool = False,
) -> dict[str, Any]:
    """计算拖入授权助手悬浮窗全部区域的顶向下布局矩形 (x1, y1, x2, y2)，确保零重叠。

    垂直分区：
    - 0..14:   独立顶部拖动抓手带（grip 居中 y=5..9）
    - 16..38:  标题与右上角关闭按钮行
    - 44..70:  4 枚权限切换与状态指示胶囊
    - 78..:    1~2 张原生可拖入目标卡片（每张高度 64px，间距 8px）
    - 之后:    实时状态胶囊 -> 旧版/同名冲突警告卡（可选）-> 防错提示 -> 底部三枚操作按钮
    """
    w = float(width)
    pad = 14.0
    inner_w = w - pad * 2.0
    n_targets = max(1, min(2, int(target_count)))

    grip = ((w - 40.0) * 0.5, 5.0, (w + 40.0) * 0.5, 9.0)
    title = (pad, 16.0, w - pad - 34.0, 38.0)
    close_btn = (w - pad - 24.0, 15.0, w - pad, 39.0)
    tab_bar = (pad, 44.0, w - pad, 70.0)

    y = 78.0
    card_h = 66.0
    cards: list[tuple[float, float, float, float]] = []
    for _ in range(n_targets):
        cards.append((pad, y, w - pad, y + card_h))
        y += card_h + 8.0

    status_pill = (pad, y, w - pad, y + 30.0)
    y += 38.0

    conflict_box: Optional[tuple[float, float, float, float]] = None
    if has_conflict:
        conflict_box = (pad, y, w - pad, y + 48.0)
        y += 56.0

    tip_box = (pad, y, w - pad, y + 38.0)
    y += 44.0

    btn_h = 28.0
    gap = 6.0
    bw1 = round((inner_w - gap * 2.0) * 0.42, 1)
    bw2 = round((inner_w - gap * 2.0) * 0.32, 1)
    bw3 = inner_w - bw1 - bw2 - gap * 2.0
    btn_open = (pad, y, pad + bw1, y + btn_h)
    btn_reset = (pad + bw1 + gap, y, pad + bw1 + gap + bw2, y + btn_h)
    btn_finder = (w - pad - bw3, y, w - pad, y + btn_h)
    total_h = y + btn_h + 14.0

    return {
        "width": w,
        "height": total_h,
        "grip": grip,
        "title": title,
        "close_btn": close_btn,
        "tab_bar": tab_bar,
        "cards": cards,
        "status_pill": status_pill,
        "conflict_box": conflict_box,
        "tip_box": tip_box,
        "btn_open": btn_open,
        "btn_reset": btn_reset,
        "btn_finder": btn_finder,
    }


def dismiss_macos_permission_helper() -> bool:
    """若拖入授权助手悬浮窗已打开，将其关闭。"""
    with _ACTIVE_LOCK:
        proc = _ACTIVE_PROC
        ctrl = _ACTIVE_CTRL

    if sys.platform != "darwin":
        return False

    closed = False
    if ctrl is not None:
        try:
            from Foundation import NSOperationQueue

            NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.closeHelper())
            closed = True
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            closed = True
        except Exception:
            pass
    return closed


def show_macos_permission_helper(
    initial_pane: str = "accessibility",
    *,
    auto_open_settings: bool = True,
    on_close: Optional[Callable[[], None]] = None,
) -> bool:
    """在 macOS 屏幕右侧弹出常驻置顶「拖入授权助手」悬浮窗（非阻塞异步运行）。"""
    if sys.platform != "darwin":
        return False

    pane = initial_pane if any(k == initial_pane for k, _ in _HELPER_TABS) else "accessibility"

    # 若已有实例运行，先关闭旧实例以切换到最新目标权限页
    dismiss_macos_permission_helper()

    from utils.macos_permissions import (
        detect_macos_app_conflicts,
        get_drag_authorization_targets,
        open_system_privacy_pane,
    )

    targets = get_drag_authorization_targets()
    conflict_info = detect_macos_app_conflicts(use_spotlight=True)
    if auto_open_settings:
        open_system_privacy_pane(pane)

    def _runner() -> None:
        try:
            _run_macos_helper(
                pane,
                targets=targets,
                conflict_info=conflict_info,
            )
        except Exception as ex:
            logger.warning(f"macOS 拖入授权助手运行异常: {ex}")
        finally:
            if callable(on_close):
                try:
                    on_close()
                except Exception:
                    pass

    threading.Thread(target=_runner, name="MToolsMacPermHelper", daemon=True).start()
    return True


def _run_macos_helper(
    initial_pane: str,
    *,
    targets: list[dict[str, str]],
    conflict_info: dict[str, Any],
) -> None:
    global _ACTIVE_PROC
    try:
        from AppKit import NSApplication
    except ImportError:
        return

    app = NSApplication.sharedApplication()
    if app is not None and app.isRunning():
        _run_embedded(initial_pane, targets=targets, conflict_info=conflict_info)
        return

    payload = json.dumps(
        {
            "initial_pane": initial_pane,
            "targets": targets,
            "conflict_info": conflict_info,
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
            [sys.executable, "-m", "utils.macos_permission_helper"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        with _ACTIVE_LOCK:
            _ACTIVE_PROC = proc
        proc.communicate(payload.encode("utf-8"), timeout=3600)
    except Exception as ex:
        logger.debug(f"拖入授权助手子进程退出: {ex}")
    finally:
        with _ACTIVE_LOCK:
            if _ACTIVE_PROC is proc:
                _ACTIVE_PROC = None


# ═══════════════════════════════════════════════════════════════════
#  macOS 原生 AppKit 常驻置顶拖入授权悬浮窗实现
# ═══════════════════════════════════════════════════════════════════

_CLASSES_LOCK = threading.Lock()
_MAC_HELPER_CLASSES: Optional[tuple] = None


def _probe_pane_granted(pane: str) -> bool:
    from utils.macos_permissions import (
        can_auto_paste_macos,
        is_full_disk_access_granted,
        is_microphone_granted,
        is_screen_recording_granted,
    )

    if pane == "screen_recording":
        return is_screen_recording_granted()
    if pane == "accessibility":
        return can_auto_paste_macos()
    if pane == "microphone":
        return is_microphone_granted()
    if pane == "full_disk_access":
        return is_full_disk_access_granted()
    return False


def _ensure_macos_helper_classes():
    global _MAC_HELPER_CLASSES
    with _CLASSES_LOCK:
        if _MAC_HELPER_CLASSES is not None:
            return _MAC_HELPER_CLASSES

        import objc
        from AppKit import (
            NSBezierPath,
            NSColor,
            NSCursor,
            NSDragOperationCopy,
            NSDragOperationLink,
            NSDraggingItem,
            NSFont,
            NSFontAttributeName,
            NSForegroundColorAttributeName,
            NSMutableParagraphStyle,
            NSPanel,
            NSParagraphStyleAttributeName,
            NSTrackingActiveAlways,
            NSTrackingArea,
            NSTrackingInVisibleRect,
            NSTrackingMouseEnteredAndExited,
            NSView,
            NSVisualEffectView,
            NSWorkspace,
        )
        from Foundation import NSDictionary, NSMakeRect, NSObject, NSSize, NSString, NSURL

        try:
            PCls = objc.lookUpClass("MToolsPermHelperPanelV1")
            BgCls = objc.lookUpClass("MToolsPermHelperRootV1")
            CardCls = objc.lookUpClass("MToolsPermDragCardV1")
            CtrlCls = objc.lookUpClass("MToolsPermHelperCtrlV1")
            _MAC_HELPER_CLASSES = (PCls, BgCls, CardCls, CtrlCls)
            return _MAC_HELPER_CLASSES
        except Exception:
            pass

        drag_source_proto = objc.protocolNamed("NSDraggingSource")

        class MToolsPermHelperPanelV1(NSPanel):
            def canBecomeKeyWindow(self):
                return True

            def canBecomeMainWindow(self):
                return False

            def sendEvent_(self, event):
                try:
                    if event.type() == 10 and event.keyCode() == 53:  # Esc
                        ctrl = getattr(self, "_controller", None)
                        if ctrl is not None:
                            ctrl.closeHelper()
                            return
                except Exception:
                    pass
                objc.super(MToolsPermHelperPanelV1, self).sendEvent_(event)

        class MToolsPermDragCardV1(NSView, protocols=[drag_source_proto]):
            """原生文件拖拽源卡片：按住图标可直接拖进 macOS 系统设置隐私列表。"""

            def isFlipped(self):
                return True

            def mouseDownCanMoveWindow(self):
                return False

            def initWithFrame_target_controller_(self, frame, target, controller):
                self = objc.super(MToolsPermDragCardV1, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._target = dict(target)
                self._ctrl = controller
                self._hovered = False
                self._dragging = False
                self._down_pt = None
                self._tracking = None
                self._icon = None
                p = self._target.get("path") or ""
                if p and os.path.exists(p):
                    try:
                        ico = NSWorkspace.sharedWorkspace().iconForFile_(p)
                        if ico is not None:
                            ico.setSize_(NSSize(44.0, 44.0))
                            self._icon = ico
                    except Exception:
                        self._icon = None
                self._rebuild_tracking()
                return self

            @objc.python_method
            def _rebuild_tracking(self):
                if self._tracking is not None:
                    self.removeTrackingArea_(self._tracking)
                self._tracking = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                    self.bounds(),
                    NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways | NSTrackingInVisibleRect,
                    self,
                    None,
                )
                self.addTrackingArea_(self._tracking)

            def updateTrackingAreas(self):
                objc.super(MToolsPermDragCardV1, self).updateTrackingAreas()
                self._rebuild_tracking()

            def resetCursorRects(self):
                self.addCursorRect_cursor_(self.bounds(), NSCursor.openHandCursor())

            def mouseEntered_(self, event):
                self._hovered = True
                self.setNeedsDisplay_(True)

            def mouseExited_(self, event):
                self._hovered = False
                self.setNeedsDisplay_(True)

            def mouseDown_(self, event):
                self._down_pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                self._dragging = False
                if event.clickCount() >= 2:
                    p = self._target.get("path") or ""
                    if p:
                        from utils.macos_permissions import reveal_path_in_finder

                        reveal_path_in_finder(p)

            def mouseDragged_(self, event):
                if self._dragging:
                    return
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                if self._down_pt is not None:
                    dx = abs(pt.x - self._down_pt.x)
                    dy = abs(pt.y - self._down_pt.y)
                    if dx < 3.0 and dy < 3.0:
                        return
                target_path = str(self._target.get("path") or "")
                if not target_path or not os.path.exists(target_path):
                    return
                self._dragging = True
                self.setNeedsDisplay_(True)
                try:
                    file_url = NSURL.fileURLWithPath_(target_path)
                    drag_item = NSDraggingItem.alloc().initWithPasteboardWriter_(file_url)
                    icon = self._icon or NSWorkspace.sharedWorkspace().iconForFile_(target_path)
                    if icon is not None:
                        icon.setSize_(NSSize(48.0, 48.0))
                    drag_item.setDraggingFrame_contents_(
                        NSMakeRect(pt.x - 24.0, pt.y - 24.0, 48.0, 48.0), icon
                    )
                    self.beginDraggingSessionWithItems_event_source_([drag_item], event, self)
                except Exception as ex:
                    logger.debug(f"启动原生文件拖拽失败: {ex}")
                    self._dragging = False
                    self.setNeedsDisplay_(True)

            def mouseUp_(self, event):
                self._dragging = False
                self._down_pt = None
                self.setNeedsDisplay_(True)

            def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
                return NSDragOperationCopy | NSDragOperationLink

            def draggingSession_endedAtPoint_operation_(self, session, screenPoint, operation):
                self._dragging = False
                self.setNeedsDisplay_(True)
                if self._ctrl is not None:
                    self._ctrl.pollPermissionsNow()

            def drawRect_(self, dirty):
                b = self.bounds()
                w, h = b.size.width, b.size.height
                rc = NSMakeRect(1.0, 1.0, w - 2.0, h - 2.0)
                path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rc, 10.0, 10.0)

                if self._dragging:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.52, 0.96, 0.24).setFill()
                    stroke_col = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.74, 1.0, 0.90)
                elif self._hovered:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.52, 0.96, 0.14).setFill()
                    stroke_col = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.42, 0.70, 1.0, 0.75)
                else:
                    NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.055).setFill()
                    stroke_col = NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.26)
                path.fill()
                stroke_col.setStroke()
                path.setLineWidth_(1.2)
                path.setLineDash_count_phase_([5.0, 3.0], 2, 0.0)
                path.stroke()

                # 左侧真实 macOS 应用图标
                if self._icon is not None:
                    self._icon.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                        NSMakeRect(12.0, (h - 42.0) * 0.5, 42.0, 42.0),
                        NSMakeRect(0.0, 0.0, self._icon.size().width, self._icon.size().height),
                        2,
                        1.0,
                        True,
                        None,
                    )

                para_clip = NSMutableParagraphStyle.alloc().init()
                para_clip.setLineBreakMode_(4)

                # 文件/应用名
                title_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.boldSystemFontOfSize_(13.0),
                        NSColor.colorWithCalibratedWhite_alpha_(0.96, 1.0),
                        para_clip,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(self._target.get("label") or "").drawInRect_withAttributes_(
                    NSMakeRect(62.0, 9.0, w - 122.0, 18.0), title_attrs
                )

                # 角色提示
                role_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_(11.0),
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.62, 0.82, 1.0, 0.95),
                        para_clip,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(self._target.get("role") or "按住拖入系统设置").drawInRect_withAttributes_(
                    NSMakeRect(62.0, 28.0, w - 74.0, 15.0), role_attrs
                )

                # 真实路径摘要
                path_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_(10.0),
                        NSColor.colorWithCalibratedWhite_alpha_(0.48, 1.0),
                        para_clip,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(self._target.get("path") or "").drawInRect_withAttributes_(
                    NSMakeRect(62.0, 44.0, w - 74.0, 14.0), path_attrs
                )

                # 右上角拖拽标识徽章
                para_c = NSMutableParagraphStyle.alloc().init()
                para_c.setAlignment_(1)
                tag_rc = NSMakeRect(w - 58.0, 9.0, 48.0, 18.0)
                NSColor.colorWithCalibratedRed_green_blue_alpha_(0.24, 0.54, 0.96, 0.28).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(tag_rc, 5.0, 5.0).fill()
                tag_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_weight_(10.0, 0.25),
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.80, 0.91, 1.0, 1.0),
                        para_c,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_("拖入 ↗").drawInRect_withAttributes_(
                    NSMakeRect(w - 58.0, 11.5, 48.0, 14.0), tag_attrs
                )

        class MToolsPermHelperRootV1(NSVisualEffectView):
            """顶向下绘制整个拖入授权助手背景、抓手带、权限切换胶囊、实时状态与底部按钮。"""

            def isFlipped(self):
                return True

            def initWithFrame_controller_(self, frame, controller):
                self = objc.super(MToolsPermHelperRootV1, self).initWithFrame_(frame)
                if self is None:
                    return None
                self._ctrl = controller
                return self

            def mouseDown_(self, event):
                pt = self.convertPoint_fromView_(event.locationInWindow(), None)
                layout = self._ctrl._layout

                def _hit(rc: Optional[tuple[float, float, float, float]]) -> bool:
                    return bool(rc and rc[0] <= pt.x <= rc[2] and rc[1] <= pt.y <= rc[3])

                if _hit(layout["close_btn"]):
                    self._ctrl.closeHelper()
                    return

                # 权限切换胶囊条
                tb = layout["tab_bar"]
                if tb[0] <= pt.x <= tb[2] and tb[1] <= pt.y <= tb[3]:
                    n = len(_HELPER_TABS)
                    gap = 5.0
                    pill_w = (tb[2] - tb[0] - gap * (n - 1)) / n
                    for idx, (key, _lbl) in enumerate(_HELPER_TABS):
                        x1 = tb[0] + idx * (pill_w + gap)
                        if x1 <= pt.x <= x1 + pill_w:
                            self._ctrl.selectPane_(key)
                            return

                if _hit(layout["btn_open"]):
                    self._ctrl.openCurrentSettings()
                    return
                if _hit(layout["btn_reset"]):
                    self._ctrl.resetCurrentTcc()
                    return
                if _hit(layout["btn_finder"]):
                    self._ctrl.revealPrimaryTarget()
                    return

                # 顶部抓手带及空白处拖动整扇悬浮助手窗
                win = self.window()
                if win is not None and hasattr(win, "performWindowDragWithEvent_"):
                    win.performWindowDragWithEvent_(event)

            def drawRect_(self, dirty):
                ctrl = self._ctrl
                layout = ctrl._layout

                def _nsrc(rc: tuple[float, float, float, float]):
                    return NSMakeRect(rc[0], rc[1], rc[2] - rc[0], rc[3] - rc[1])

                # 1) 顶部独立抓手带（居中圆角横条，严格零重叠）
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.28).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(_nsrc(layout["grip"]), 2.0, 2.0).fill()

                # 2) 标题与关闭按钮
                title_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.boldSystemFontOfSize_(13.5),
                        NSColor.colorWithCalibratedWhite_alpha_(0.95, 1.0),
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName],
                )
                tr = layout["title"]
                NSString.stringWithString_("macOS 拖入授权助手").drawInRect_withAttributes_(
                    NSMakeRect(tr[0], tr[1] + 2.0, tr[2] - tr[0], tr[3] - tr[1]), title_attrs
                )

                para_c = NSMutableParagraphStyle.alloc().init()
                para_c.setAlignment_(1)
                cb = layout["close_btn"]
                NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.08).setFill()
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(_nsrc(cb), 6.0, 6.0).fill()
                cb_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_(13.0),
                        NSColor.colorWithCalibratedWhite_alpha_(0.78, 1.0),
                        para_c,
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_("×").drawInRect_withAttributes_(
                    NSMakeRect(cb[0], cb[1] + 3.0, cb[2] - cb[0], 18.0), cb_attrs
                )

                # 3) 4 枚权限切换胶囊（带实时绿/琥珀状态圆点）
                tb = layout["tab_bar"]
                n = len(_HELPER_TABS)
                gap = 5.0
                pill_w = (tb[2] - tb[0] - gap * (n - 1)) / n
                pill_h = tb[3] - tb[1]
                font_tab = NSFont.systemFontOfSize_weight_(11.0, 0.22)
                for idx, (key, lbl) in enumerate(_HELPER_TABS):
                    x1 = tb[0] + idx * (pill_w + gap)
                    prc = NSMakeRect(x1, tb[1], pill_w, pill_h)
                    is_act = key == ctrl._active_pane
                    is_ok = bool(ctrl._statuses.get(key))
                    if is_act:
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.24, 0.52, 0.96, 0.34).setFill()
                        pp = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(prc, 6.0, 6.0)
                        pp.fill()
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.44, 0.70, 1.0, 0.65).setStroke()
                        pp.setLineWidth_(1.0)
                        pp.stroke()
                    else:
                        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.06).setFill()
                        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(prc, 6.0, 6.0).fill()

                    # 状态圆点
                    dot_col = (
                        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.30, 0.85, 0.48, 1.0)
                        if is_ok
                        else NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.72, 0.24, 1.0)
                    )
                    dot_col.setFill()
                    NSBezierPath.bezierPathWithOvalInRect_(
                        NSMakeRect(x1 + 7.0, tb[1] + (pill_h - 6.0) * 0.5, 6.0, 6.0)
                    ).fill()

                    t_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            font_tab,
                            NSColor.colorWithCalibratedWhite_alpha_(0.96 if is_act else 0.72, 1.0),
                            para_c,
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(lbl).drawInRect_withAttributes_(
                        NSMakeRect(x1 + 12.0, tb[1] + 5.5, pill_w - 14.0, 16.0), t_attrs
                    )

                # 4) 实时状态反馈条
                sp = layout["status_pill"]
                sp_rc = _nsrc(sp)
                cur_ok = bool(ctrl._statuses.get(ctrl._active_pane))
                if cur_ok:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.18, 0.72, 0.38, 0.24).setFill()
                    sp_fg = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.52, 0.95, 0.66, 1.0)
                    sp_txt = ctrl._flash_msg or "● 当前项已授权生效，可切换下一项或关闭"
                else:
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.62, 0.14, 0.20).setFill()
                    sp_fg = NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.84, 0.46, 1.0)
                    sp_txt = ctrl._flash_msg or "● 等待授权：将上方图标拖入左侧列表并开启开关"
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(sp_rc, 7.0, 7.0).fill()
                sp_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [NSFont.systemFontOfSize_weight_(11.0, 0.20), sp_fg, para_c],
                    [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                )
                NSString.stringWithString_(sp_txt).drawInRect_withAttributes_(
                    NSMakeRect(sp[0] + 6.0, sp[1] + 7.0, sp[2] - sp[0] - 12.0, 16.0), sp_attrs
                )

                # 5) 同名/旧版应用冲突告警卡（存在冲突时显示）
                cbx = layout.get("conflict_box")
                if cbx is not None and ctrl._conflict_summary:
                    c_rc = _nsrc(cbx)
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.92, 0.38, 0.24, 0.18).setFill()
                    cp_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(c_rc, 7.0, 7.0)
                    cp_path.fill()
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(0.96, 0.50, 0.36, 0.48).setStroke()
                    cp_path.setLineWidth_(0.8)
                    cp_path.stroke()
                    c_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [
                            NSFont.systemFontOfSize_(10.5),
                            NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.78, 0.70, 1.0),
                        ],
                        [NSFontAttributeName, NSForegroundColorAttributeName],
                    )
                    NSString.stringWithString_(ctrl._conflict_summary).drawInRect_withAttributes_(
                        NSMakeRect(cbx[0] + 8.0, cbx[1] + 6.0, cbx[2] - cbx[0] - 16.0, cbx[3] - cbx[1] - 10.0),
                        c_attrs,
                    )

                # 6) 旧版 / 同名防错提示
                tbx = layout["tip_box"]
                tip_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                    [
                        NSFont.systemFontOfSize_(10.5),
                        NSColor.colorWithCalibratedWhite_alpha_(0.62, 1.0),
                    ],
                    [NSFontAttributeName, NSForegroundColorAttributeName],
                )
                tip_str = "防错提示：如列表已有旧版或同名 MTools 且勾选无效，请先选中点「-」移除旧项（或点下方重置），再把上方图标拖入。"
                NSString.stringWithString_(tip_str).drawInRect_withAttributes_(
                    NSMakeRect(tbx[0], tbx[1], tbx[2] - tbx[0], tbx[3] - tbx[1]), tip_attrs
                )

                # 7) 底部三枚操作按钮
                font_btn = NSFont.systemFontOfSize_weight_(11.0, 0.25)
                for key, lbl, bg_rgba, fg_rgba in (
                    ("btn_open", "打开系统设置 ↗", (0.22, 0.52, 0.96, 0.38), (0.86, 0.94, 1.0, 1.0)),
                    ("btn_reset", "重置旧记录", (0.95, 0.58, 0.16, 0.24), (1.0, 0.84, 0.52, 1.0)),
                    ("btn_finder", "Finder 定位", (1.0, 1.0, 1.0, 0.09), (0.82, 0.86, 0.92, 1.0)),
                ):
                    brc = layout[key]
                    NSColor.colorWithCalibratedRed_green_blue_alpha_(*bg_rgba).setFill()
                    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(_nsrc(brc), 7.0, 7.0).fill()
                    b_attrs = NSDictionary.dictionaryWithObjects_forKeys_(
                        [font_btn, NSColor.colorWithCalibratedRed_green_blue_alpha_(*fg_rgba), para_c],
                        [NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName],
                    )
                    NSString.stringWithString_(lbl).drawInRect_withAttributes_(
                        NSMakeRect(brc[0], brc[1] + 6.5, brc[2] - brc[0], 16.0), b_attrs
                    )

        class MToolsPermHelperCtrlV1(NSObject):
            def initWithData_(self, data):
                self = objc.super(MToolsPermHelperCtrlV1, self).init()
                if self is None:
                    return None
                self._active_pane = str(data.get("initial_pane") or "accessibility")
                self._targets = list(data.get("targets") or [])
                cinfo = dict(data.get("conflict_info") or {})
                self._conflict_info = cinfo
                self._conflict_summary = self._build_conflict_summary(cinfo)
                self._layout = compute_perm_helper_layout(
                    344.0,
                    target_count=len(self._targets) or 1,
                    has_conflict=bool(self._conflict_summary),
                )
                self._statuses: dict[str, bool] = {}
                self._flash_msg = ""
                self._done_event = data.get("done_event")
                self._standalone = bool(data.get("standalone", False))
                self._closed = False
                self._panel = None
                self._root = None
                self._timer = None
                self.pollPermissionsNow()
                return self

            @objc.python_method
            def _build_conflict_summary(self, cinfo: dict[str, Any]) -> str:
                if not cinfo.get("has_issues"):
                    return ""
                if cinfo.get("is_translocated"):
                    return "告警：正从临时路径运行，请先将 MTools.app 移至「应用程序」目录后再授权。"
                conflicts = cinfo.get("conflicts") or []
                if conflicts:
                    first = conflicts[0]
                    ver = f" v{first['version']}" if first.get("version") else ""
                    extra = f" 等 {len(conflicts)} 项" if len(conflicts) > 1 else ""
                    if first.get("kind") == "other_vendor_same_name":
                        return f"注意：发现其他同名应用 {first.get('name')}{ver} ({first.get('bundle_id')}){extra}，请勿选错！"
                    return f"注意：检测到旧版/其它副本 {first.get('name')}{ver} ({first.get('path')}){extra}，勿勾选旧项！"
                return str(cinfo.get("summary") or "")

            def pollPermissionsNow(self):
                changed = False
                for key, _lbl in _HELPER_TABS:
                    val = _probe_pane_granted(key)
                    if self._statuses.get(key) != val:
                        self._statuses[key] = val
                        changed = True
                if changed and self._root is not None:
                    if self._statuses.get(self._active_pane):
                        self._flash_msg = ""
                    self._root.setNeedsDisplay_(True)

            def onPollTimer_(self, _timer):
                if not self._closed:
                    self.pollPermissionsNow()

            def selectPane_(self, pane):
                self._active_pane = str(pane)
                self._flash_msg = ""
                self.pollPermissionsNow()
                from utils.macos_permissions import open_system_privacy_pane

                open_system_privacy_pane(self._active_pane)
                if self._root is not None:
                    self._root.setNeedsDisplay_(True)

            def openCurrentSettings(self):
                from utils.macos_permissions import request_macos_permission

                request_macos_permission(self._active_pane, open_settings=True)
                self._flash_msg = ""
                self.pollPermissionsNow()
                if self._root is not None:
                    self._root.setNeedsDisplay_(True)

            def resetCurrentTcc(self):
                from utils.macos_permissions import reset_macos_tcc_permission

                ok, _msg = reset_macos_tcc_permission(self._active_pane)
                self._flash_msg = "已清理 MTools 旧记录，现在可直接拖入授权" if ok else "重置失败，请在左侧选中旧项点「-」删除"
                self.pollPermissionsNow()
                if self._root is not None:
                    self._root.setNeedsDisplay_(True)

            def revealPrimaryTarget(self):
                from utils.macos_permissions import reveal_executable_in_finder, reveal_path_in_finder

                if self._targets:
                    reveal_path_in_finder(self._targets[0].get("path") or "")
                else:
                    reveal_executable_in_finder()

            def closeHelper(self):
                if self._closed:
                    return
                self._closed = True
                try:
                    if self._timer is not None:
                        self._timer.invalidate()
                        self._timer = None
                except Exception:
                    pass
                try:
                    if self._panel is not None:
                        self._panel.orderOut_(None)
                        self._panel.close()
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

        _MAC_HELPER_CLASSES = (
            MToolsPermHelperPanelV1,
            MToolsPermHelperRootV1,
            MToolsPermDragCardV1,
            MToolsPermHelperCtrlV1,
        )
        return _MAC_HELPER_CLASSES


def _build_and_show_helper(
    initial_pane: str,
    *,
    targets: list[dict[str, str]],
    conflict_info: dict[str, Any],
    done_event: Optional[threading.Event],
    standalone: bool,
):
    from AppKit import (
        NSAppearance,
        NSBackingStoreBuffered,
        NSColor,
        NSFloatingWindowLevel,
        NSScreen,
        NSWindowCollectionBehaviorCanJoinAllSpaces,
        NSWindowCollectionBehaviorFullScreenAuxiliary,
        NSWindowStyleMaskBorderless,
    )
    from Foundation import NSMakeRect, NSTimer

    PCls, BgCls, CardCls, CtrlCls = _ensure_macos_helper_classes()
    ctrl = CtrlCls.alloc().initWithData_(
        {
            "initial_pane": initial_pane,
            "targets": targets,
            "conflict_info": conflict_info,
            "done_event": done_event,
            "standalone": standalone,
        }
    )

    layout = ctrl._layout
    win_w = float(layout["width"])
    win_h = float(layout["height"])

    sc = NSScreen.mainScreen()
    vf = sc.visibleFrame() if sc is not None else NSMakeRect(0, 0, 1440, 900)
    # 停靠在屏幕右侧中部偏上，正好紧挨系统设置窗口且绝不遮挡其左侧隐私列表
    wx = vf.origin.x + vf.size.width - win_w - 22.0
    wy = vf.origin.y + vf.size.height - win_h - 68.0

    panel = PCls.alloc().initWithContentRect_styleMask_backing_defer_(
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
    panel.setFloatingPanel_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setLevel_(NSFloatingWindowLevel + 10)
    panel.setMovableByWindowBackground_(True)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
    )
    try:
        dark = NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua")
        if dark is not None:
            panel.setAppearance_(dark)
    except Exception:
        pass

    root = BgCls.alloc().initWithFrame_controller_(NSMakeRect(0, 0, win_w, win_h), ctrl)
    root.setMaterial_(13)
    root.setBlendingMode_(0)
    root.setState_(1)
    root.setWantsLayer_(True)
    root.layer().setCornerRadius_(14.0)
    root.layer().setMasksToBounds_(True)
    root.layer().setBorderWidth_(1.0)
    try:
        from Quartz import CGColorCreateGenericRGB

        root.layer().setBorderColor_(CGColorCreateGenericRGB(0.42, 0.70, 1.0, 0.35))
    except Exception:
        pass
    panel.setContentView_(root)
    ctrl._root = root

    for idx, card_rc in enumerate(layout["cards"]):
        if idx >= len(targets):
            break
        card_view = CardCls.alloc().initWithFrame_target_controller_(
            NSMakeRect(card_rc[0], card_rc[1], card_rc[2] - card_rc[0], card_rc[3] - card_rc[1]),
            targets[idx],
            ctrl,
        )
        root.addSubview_(card_view)

    # 每 0.7 秒实时检测 TCC 权限状态变化
    ctrl._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        0.7, ctrl, "onPollTimer:", None, True
    )

    panel.orderFrontRegardless()
    return ctrl


def _run_embedded(
    initial_pane: str,
    *,
    targets: list[dict[str, str]],
    conflict_info: dict[str, Any],
) -> None:
    global _ACTIVE_CTRL
    from Foundation import NSOperationQueue

    done = threading.Event()

    def _show():
        global _ACTIVE_CTRL
        try:
            ctrl = _build_and_show_helper(
                initial_pane,
                targets=targets,
                conflict_info=conflict_info,
                done_event=done,
                standalone=False,
            )
            with _ACTIVE_LOCK:
                _ACTIVE_CTRL = ctrl
        except Exception as ex:
            logger.error(f"创建嵌入式 macOS 拖入授权助手失败: {ex}")
            done.set()

    NSOperationQueue.mainQueue().addOperationWithBlock_(_show)
    done.wait(timeout=3600)
    with _ACTIVE_LOCK:
        _ACTIVE_CTRL = None


def _run_standalone_cli() -> None:
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    from AppKit import NSApplication
    from Foundation import NSOperationQueue

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)  # Accessory: 无 Dock 图标、常驻悬浮于系统设置之上
    ctrl = _build_and_show_helper(
        str(data.get("initial_pane") or "accessibility"),
        targets=list(data.get("targets") or []),
        conflict_info=dict(data.get("conflict_info") or {}),
        done_event=None,
        standalone=True,
    )

    def _on_sigterm(_signum, _frame):
        try:
            NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: ctrl.closeHelper())
        except Exception:
            os._exit(0)

    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except Exception:
        pass

    app.run()


if __name__ == "__main__":
    if sys.platform == "darwin":
        _run_standalone_cli()
