# -*- coding: utf-8 -*-
"""本地 AI 生图 / 生视频串行任务队列 UI 混入（顶栏进度胶囊、队列管理弹窗、对话内实时状态卡与一键回填）。"""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Any, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import empty_state_box, status_pill, workspace_dialog
from services._local_ai_engine.gen_queue_service import GenQueueTask, QUEUE_ACTIVE_STATES
from utils.file_utils import reveal_in_file_manager
from utils.lifecycle import close_dialog, is_control_mounted
from .helpers import _friendly_model_name


def _to_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


_FILTER_TABS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("active", "进行中"),
    ("done", "已完成"),
    ("ended", "失败·取消"),
)


def _kind_meta(kind: str) -> tuple[str, Any]:
    if kind == "video_gen":
        return "视频", ft.Icons.MOVIE_CREATION_OUTLINED
    return "图片", ft.Icons.IMAGE_OUTLINED


def _state_meta(state: str, *, paused: bool = False) -> tuple[str, str, Any]:
    if state == "running":
        return "运行中", "info", ft.Icons.AUTORENEW_ROUNDED
    if state == "queued":
        if paused:
            return "已暂停", "warn", ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED
        return "排队中", "neutral", ft.Icons.SCHEDULE_ROUNDED
    if state == "done":
        return "已完成", "ok", ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
    if state == "failed":
        return "失败", "error", ft.Icons.ERROR_OUTLINE_ROUNDED
    return "已取消", "neutral", ft.Icons.CANCEL_OUTLINED


def _bubble_badge_colors(state: str, *, paused: bool = False) -> tuple[Any, Any]:
    if state == "running":
        return ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER
    if state == "queued":
        if paused:
            return ft.Colors.with_opacity(0.16, ft.Colors.TERTIARY), ft.Colors.TERTIARY
        return ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT
    if state == "done":
        return ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY), ft.Colors.PRIMARY
    if state == "failed":
        return ft.Colors.ERROR_CONTAINER, ft.Colors.ERROR
    return ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT


def _extract_spec_chips(task: GenQueueTask) -> list[str]:
    p = task.params or {}
    chips: list[str] = []

    w = _to_int(p.get("width"), 0)
    h = _to_int(p.get("height"), 0)
    if w > 0 and h > 0:
        chips.append(f"{w}×{h}")
    elif bool(p.get("strict_source_size")):
        chips.append("原素材尺寸")
    elif p.get("ref_images") or p.get("ref_videos"):
        chips.append("自适应比例")

    if task.kind == "video_gen":
        dur = _to_float(p.get("duration_seconds"), 0.0)
        frames = _to_int(p.get("video_frames"), 0)
        if dur > 0:
            chips.append(f"{dur:.1f}s")
        elif frames > 0:
            chips.append(f"{frames}帧")

    steps = _to_int(p.get("steps"), 0)
    if steps > 0:
        chips.append(f"{steps}步")

    fmt = str(p.get("output_format") or "").strip().upper()
    if fmt:
        chips.append(fmt)

    ref_imgs = [x for x in (p.get("ref_images") or []) if x]
    end_img = str(p.get("end_image") or "").strip()
    ref_vids = [x for x in (p.get("ref_videos") or []) if x]
    ref_auds = [x for x in (p.get("ref_audios") or []) if x]

    if task.kind == "video_gen" and ref_imgs and end_img:
        chips.append("首尾帧")
    else:
        if ref_imgs:
            chips.append(f"参考图×{len(ref_imgs)}" if len(ref_imgs) > 1 else "参考图")
        if end_img:
            chips.append("尾帧图")
    if ref_vids:
        chips.append(f"参考视频×{len(ref_vids)}" if len(ref_vids) > 1 else "参考视频")
    if ref_auds:
        chips.append(f"参考音频×{len(ref_auds)}" if len(ref_auds) > 1 else "参考音频")

    if task.kind == "image_gen" and ref_imgs:
        try:
            st = float(p.get("strength") or 0.0)
            if st > 0:
                chips.append(f"重绘 {st:.2f}")
        except (TypeError, ValueError):
            pass

    return chips


def _fmt_task_time(task: GenQueueTask) -> str:
    if task.state == "running" and task.started_at > 0:
        elapsed = max(0, int(time.time() - task.started_at))
        if elapsed >= 60:
            return f"已用 {elapsed // 60}m{elapsed % 60:02d}s"
        return f"已用 {elapsed}s"
    if task.finished_at > 0 and task.started_at > 0:
        elapsed = max(0.1, task.finished_at - task.started_at)
        if elapsed >= 60:
            mins = int(elapsed // 60)
            secs = int(elapsed % 60)
            return f"耗时 {mins}m{secs:02d}s"
        return f"耗时 {elapsed:.1f}s"
    if task.created_at > 0:
        return time.strftime("%H:%M:%S", time.localtime(task.created_at))
    return ""


def _dropdown_option_keys(dd: Any) -> list[str]:
    return [str(opt.key) for opt in (getattr(dd, "options", None) or []) if getattr(opt, "key", None) is not None]


def _make_compact_action_btn(
    icon: Any,
    tooltip: str,
    on_click: Any,
    *,
    color: Any = None,
    disabled: bool = False,
) -> ft.IconButton:
    return ft.IconButton(
        icon=icon,
        icon_size=15,
        width=28,
        height=28,
        padding=0,
        tooltip=tooltip,
        disabled=disabled,
        on_click=on_click,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=7),
            color=color or ft.Colors.ON_SURFACE_VARIANT,
            padding=0,
        ),
    )


def _make_spec_chip(label: str) -> ft.Container:
    return ft.Container(
        content=ft.Text(label, size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        border_radius=6,
        padding=ft.Padding.symmetric(horizontal=7, vertical=2),
    )


class LocalAiGenQueueMixin:
    """本地 AI 工作台生图 / 生视频任务队列界面与交互逻辑。"""

    # ── 1. 初始化顶栏胶囊与内部状态 ───────────────────────────────

    def _init_gen_queue_ui_controls(self) -> None:
        self._gen_queue_filter: str = "all"
        self._gen_queue_dialog: Optional[ft.AlertDialog] = None
        self._gen_queue_dialog_refs: Optional[dict[str, Any]] = None
        self._gen_queue_last_pill_sig: Any = None
        self._gen_queue_last_bubble_sig: dict[str, Any] = {}
        self._gen_queue_bubble_refs: dict[str, dict[str, Any]] = {}
        self._gen_queue_last_dialog_struct_sig: Any = None

        self._top_queue_icon = ft.Icon(
            ft.Icons.QUEUE_PLAY_NEXT_ROUNDED,
            size=14,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
        )
        self._top_queue_txt = ft.Text(
            "",
            size=11,
            weight=ft.FontWeight.W_600,
            color=ft.Colors.ON_PRIMARY_CONTAINER,
            no_wrap=True,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.top_queue_pill_btn = SurfaceContainer(
            surface_role="card",
            height=30,
            visible=False,
            ink=True,
            border_radius=15,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            tooltip="点击查看或管理本地生图/生视频任务队列",
            on_click=self._open_gen_queue_dialog,
            content=ft.Row(
                [self._top_queue_icon, self._top_queue_txt],
                spacing=5,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _flush_queue_controls(self, controls: list[ft.Control]) -> None:
        if not controls:
            return
        if hasattr(self, "_safe_update_many"):
            self._safe_update_many(controls)
            return
        seen: set[int] = set()
        for c in controls:
            if c is not None and id(c) not in seen and is_control_mounted(c):
                seen.add(id(c))
                self._safe_update(c)

    # ── 2. 顶栏队列胶囊刷新 ───────────────────────────────────────

    def _refresh_gen_queue_pill(self, tasks: Optional[list[GenQueueTask]] = None) -> list[ft.Control]:
        pill = getattr(self, "top_queue_pill_btn", None)
        if pill is None:
            return []

        dirty: list[ft.Control] = []
        task_list = list(tasks) if tasks is not None else self.gen_queue.list_tasks()
        paused = self.gen_queue.is_paused()
        total = len(task_list)

        if total == 0:
            self._gen_queue_last_pill_sig = None
            if pill.visible:
                pill.visible = False
                dirty.append(pill)
                if hasattr(self, "_apply_top_bar_responsive_layout"):
                    if self._apply_top_bar_responsive_layout(do_update=False):
                        tabs = getattr(self, "mode_tabs", None)
                        if tabs is not None:
                            dirty.append(tabs)
            return dirty

        running = [t for t in task_list if t.state == "running"]
        queued = [t for t in task_list if t.state == "queued"]
        done_cnt = sum(1 for t in task_list if t.state == "done")
        failed_cnt = sum(1 for t in task_list if t.state == "failed")
        canceled_cnt = sum(1 for t in task_list if t.state == "canceled")

        if running:
            lead = running[0]
            pct = int(round(max(0.0, min(1.0, float(lead.progress or 0.0))) * 100))
            active_total = len(running) + len(queued)
            new_txt = f"队列 1/{active_total} · {pct}%" if active_total > 1 else f"生成中 · {pct}%"
            new_icon = ft.Icons.AUTORENEW_ROUNDED
            new_fg = ft.Colors.ON_PRIMARY_CONTAINER
            new_bg = ft.Colors.PRIMARY_CONTAINER
            new_border = ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY))
            new_tip = f"正在执行：{lead.status_text or '生成中'}（点击管理队列）"
        elif queued:
            if paused:
                new_txt = f"已暂停 · {len(queued)} 排队"
                new_icon = ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED
                new_fg = ft.Colors.TERTIARY
                new_bg = ft.Colors.SURFACE_CONTAINER_HIGH
                new_border = ft.Border.all(1, ft.Colors.with_opacity(0.45, ft.Colors.TERTIARY))
                new_tip = "任务队列已暂停，点击恢复执行或调整顺序"
            else:
                new_txt = f"队列 0/{len(queued)} · 准备中"
                new_icon = ft.Icons.SCHEDULE_ROUNDED
                new_fg = ft.Colors.ON_PRIMARY_CONTAINER
                new_bg = ft.Colors.PRIMARY_CONTAINER
                new_border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
                new_tip = "点击查看或管理本地生图/生视频任务队列"
        elif failed_cnt > 0:
            new_txt = f"{failed_cnt} 失败 · {done_cnt} 完成" if done_cnt > 0 else f"队列 {failed_cnt} 失败"
            new_icon = ft.Icons.ERROR_OUTLINE_ROUNDED
            new_fg = ft.Colors.ERROR
            new_bg = ft.Colors.ERROR_CONTAINER
            new_border = ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.ERROR))
            new_tip = "存在未成功的生成任务，点击查看详情或一键重试"
        elif done_cnt > 0:
            new_txt = f"队列完成 {done_cnt}"
            new_icon = ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED
            new_fg = ft.Colors.ON_SURFACE
            new_bg = ft.Colors.SURFACE_CONTAINER_HIGH
            new_border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
            new_tip = "点击查看已完成的生成任务记录"
        else:
            new_txt = f"队列 {canceled_cnt} 已取消"
            new_icon = ft.Icons.QUEUE_PLAY_NEXT_ROUNDED
            new_fg = ft.Colors.ON_SURFACE_VARIANT
            new_bg = ft.Colors.SURFACE_CONTAINER_HIGH
            new_border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
            new_tip = "点击查看或清理任务队列记录"

        sig = (True, new_icon, new_fg, new_bg, new_txt, new_tip)
        if sig == self._gen_queue_last_pill_sig and pill.visible:
            return dirty
        self._gen_queue_last_pill_sig = sig

        was_visible = bool(pill.visible)
        style_changed = (not was_visible) or (pill.bgcolor != new_bg)
        if style_changed:
            self._top_queue_icon.icon = new_icon
            self._top_queue_icon.color = new_fg
            self._top_queue_txt.value = new_txt
            self._top_queue_txt.color = new_fg
            pill.bgcolor = new_bg
            pill.border = new_border
            pill.tooltip = new_tip
            pill.visible = True
            dirty.append(pill)
        else:
            if self._top_queue_icon.icon != new_icon or self._top_queue_icon.color != new_fg:
                self._top_queue_icon.icon = new_icon
                self._top_queue_icon.color = new_fg
                dirty.append(self._top_queue_icon)
            if self._top_queue_txt.value != new_txt or self._top_queue_txt.color != new_fg:
                self._top_queue_txt.value = new_txt
                self._top_queue_txt.color = new_fg
                dirty.append(self._top_queue_txt)
            if pill.tooltip != new_tip:
                pill.tooltip = new_tip

        if (not was_visible) and hasattr(self, "_apply_top_bar_responsive_layout"):
            if self._apply_top_bar_responsive_layout(do_update=False):
                tabs = getattr(self, "mode_tabs", None)
                if tabs is not None:
                    dirty.append(tabs)

        return dirty

    # ── 3. 发送按钮排队状态提示 ───────────────────────────────────

    def _refresh_send_queue_ui(self, *, do_update: bool = True) -> None:
        send_btn = getattr(self, "send_btn", None)
        if send_btn is None:
            return
        cap = self._active_capability() if hasattr(self, "_active_capability") else ""
        changed = False
        if cap in ("image_gen", "video_gen"):
            has_active = bool(self.gen_queue.has_active_tasks())
            if has_active:
                target_label = "加入队列"
                target_icon = ft.Icons.ADD_TO_QUEUE_ROUNDED
                target_tip = "加入任务队列（可继续提交不同提示词与参数）"
            else:
                target_label = "生成图片" if cap == "image_gen" else "生成视频"
                target_icon = ft.Icons.BRUSH_ROUNDED if cap == "image_gen" else ft.Icons.MOVIE_CREATION_OUTLINED
                target_tip = "开始生成（生成期间可随时继续提交任务排队）"
            if hasattr(send_btn, "content") and send_btn.content != target_label:
                send_btn.content = target_label
                changed = True
            if hasattr(send_btn, "icon") and send_btn.icon != target_icon:
                send_btn.icon = target_icon
                changed = True
            if getattr(send_btn, "tooltip", None) != target_tip:
                send_btn.tooltip = target_tip
                changed = True
        else:
            cur_tip = str(getattr(send_btn, "tooltip", "") or "")
            if "队列" in cur_tip or "生成期间" in cur_tip:
                send_btn.tooltip = "发送"
                changed = True

        if do_update and changed and is_control_mounted(send_btn):
            self._safe_update(send_btn)

    # ── 4. 队列快照回调（零重建原位刷新） ─────────────────────────

    def _on_gen_queue_snapshot(self, tasks: list[GenQueueTask], *, _source_queue: Any = None) -> None:
        def _apply() -> None:
            if _source_queue is not None and getattr(self, "_bound_gen_queue", None) is not _source_queue:
                return
            dirty = self._refresh_gen_queue_pill(tasks)
            if dirty:
                self._flush_queue_controls(dirty)

            self._refresh_send_queue_ui()
            self._update_mounted_queue_bubbles(tasks)

            refs = getattr(self, "_gen_queue_dialog_refs", None)
            if refs is not None:
                root = refs.get("root")
                if is_control_mounted(root):
                    self._refresh_gen_queue_dialog_content(tasks)
                else:
                    opened_at = float(refs.get("opened_at") or 0.0)
                    if (time.monotonic() - opened_at) >= 2.0 or getattr(self, "_gen_queue_dialog", None) is None:
                        self._clear_gen_queue_dialog_refs()

        run_ui = getattr(self, "_run_on_ui", None)
        if callable(run_ui):
            run_ui(_apply)
        else:
            _apply()

    def _update_mounted_queue_bubbles(self, tasks: list[GenQueueTask]) -> None:
        bubble_map = getattr(self, "_gen_queue_bubble_refs", None)
        if not bubble_map:
            return

        task_by_id = {t.id: t for t in tasks}
        queued_pos: dict[str, int] = {}
        pos = 0
        for t in tasks:
            if t.state == "queued":
                pos += 1
                queued_pos[t.id] = pos
        paused = self.gen_queue.is_paused()

        dirty: list[ft.Control] = []
        stale_ids: list[str] = []
        for tid, refs in list(bubble_map.items()):
            root = refs.get("root")
            if not is_control_mounted(root):
                stale_ids.append(tid)
                continue
            task = task_by_id.get(tid)
            if task is None:
                continue

            q_pos = queued_pos.get(tid, 0)
            pct = int(round(max(0.0, min(1.0, float(task.progress or 0.0))) * 100))
            sig = (task.state, pct, task.status_text, q_pos, paused, task.error)
            if self._gen_queue_last_bubble_sig.get(tid) == sig:
                continue
            self._gen_queue_last_bubble_sig[tid] = sig

            badge_text = self._format_bubble_badge_text(task.state, pct=pct, q_pos=q_pos, paused=paused)
            badge_bg, badge_fg = _bubble_badge_colors(task.state, paused=paused)

            badge_box: ft.Container = refs["badge_box"]
            badge_txt: ft.Text = refs["badge_txt"]
            stage_txt: ft.Text = refs["stage_txt"]
            prog_bar: ft.ProgressBar = refs["prog_bar"]
            err_box: ft.Container = refs["err_box"]
            err_txt: ft.Text = refs["err_txt"]
            cancel_btn: ft.OutlinedButton = refs["cancel_btn"]
            retry_btn: ft.FilledTonalButton = refs["retry_btn"]

            if badge_txt.value != badge_text or badge_txt.color != badge_fg or badge_box.bgcolor != badge_bg:
                badge_txt.value = badge_text
                badge_txt.color = badge_fg
                badge_box.bgcolor = badge_bg
                dirty.append(badge_box)

            new_stage = self._format_bubble_stage_text(task.state, task.status_text, q_pos=q_pos, paused=paused)
            stage_vis = bool(new_stage) and task.state != "failed"
            if stage_txt.value != new_stage or stage_txt.visible != stage_vis:
                stage_txt.value = new_stage
                stage_txt.visible = stage_vis
                dirty.append(stage_txt)

            prog_vis = task.state == "running"
            prog_val = max(0.02, min(0.99, float(task.progress or 0.0))) if prog_vis else 0.0
            if prog_bar.visible != prog_vis or abs(float(prog_bar.value or 0.0) - prog_val) >= 0.005:
                prog_bar.visible = prog_vis
                prog_bar.value = prog_val
                dirty.append(prog_bar)

            err_vis = task.state == "failed" and bool(task.error)
            if err_box.visible != err_vis or err_txt.value != task.error:
                err_txt.value = task.error or ""
                err_box.visible = err_vis
                dirty.append(err_box)

            cancel_vis = task.state in QUEUE_ACTIVE_STATES
            cancel_lbl = "中止" if task.state == "running" else "取消排队"
            cancel_icon = ft.Icons.STOP_ROUNDED if task.state == "running" else ft.Icons.CLOSE_ROUNDED
            if (
                cancel_btn.visible != cancel_vis
                or cancel_btn.content != cancel_lbl
                or cancel_btn.icon != cancel_icon
            ):
                cancel_btn.visible = cancel_vis
                cancel_btn.content = cancel_lbl
                cancel_btn.icon = cancel_icon
                dirty.append(cancel_btn)

            retry_vis = task.state in ("failed", "canceled")
            if retry_btn.visible != retry_vis:
                retry_btn.visible = retry_vis
                dirty.append(retry_btn)

            border_c = (
                ft.Colors.with_opacity(0.42, ft.Colors.PRIMARY)
                if task.state == "running"
                else (
                    ft.Colors.with_opacity(0.40, ft.Colors.ERROR)
                    if task.state == "failed"
                    else ft.Colors.OUTLINE_VARIANT
                )
            )
            if isinstance(root, ft.Container):
                new_border = ft.Border.all(1, border_c)
                if root.border != new_border:
                    root.border = new_border
                    dirty.append(root)

        for sid in stale_ids:
            bubble_map.pop(sid, None)
            self._gen_queue_last_bubble_sig.pop(sid, None)

        if dirty:
            self._flush_queue_controls(dirty)

    # ── 5. 任务完成回调（回写会话、刷新视图与提示） ───────────────

    def _on_gen_queue_task_complete(self, task: GenQueueTask, *, _source_queue: Any = None) -> None:
        def _apply() -> None:
            if _source_queue is not None and getattr(self, "_bound_gen_queue", None) is not _source_queue:
                return
            label = "图片生成" if task.kind == "image_gen" else "视频生成"
            matched_msg: Optional[dict[str, Any]] = None

            sessions = getattr(self, "_sessions", None) or []
            ordered_sessions = sorted(
                sessions,
                key=lambda s: 0 if str(s.get("id") or "") == task.session_id else 1,
            )
            for sess in ordered_sessions:
                for msg in sess.get("messages") or []:
                    if isinstance(msg, dict) and msg.get("queue_task_id") == task.id:
                        matched_msg = msg
                        break
                if matched_msg is not None:
                    break

            if matched_msg is not None:
                matched_msg["queue_state"] = task.state
                if task.state == "done":
                    if task.kind == "image_gen":
                        matched_msg["image_path"] = task.output_path
                    else:
                        matched_msg["video_path"] = task.output_path
                    matched_msg["metrics"] = task.metrics
                    matched_msg["content"] = ""
                    matched_msg.pop("queue_error", None)
                elif task.state == "failed":
                    err_text = str(task.error or "未知错误").strip()
                    matched_msg["queue_error"] = err_text
                    matched_msg["content"] = f"{label}未完成：{err_text}"
                elif task.state == "canceled":
                    matched_msg.pop("queue_error", None)
                    matched_msg["content"] = f"*({label}已取消)*"
                try:
                    self.engine_service.save_sessions(self._sessions)
                except Exception:
                    pass

            if task.session_id == getattr(self, "_current_session_id", ""):
                try:
                    self._render_current_conversation()
                except Exception:
                    pass
                self._safe_update()

            if hasattr(self, "_refresh_session_list"):
                try:
                    self._refresh_session_list()
                    if hasattr(self, "session_list_col") and is_control_mounted(self.session_list_col):
                        self._safe_update(self.session_list_col)
                except Exception:
                    pass

            if task.state == "done" and hasattr(self, "_refresh_media_library"):
                try:
                    self._refresh_media_library(do_update=(getattr(self, "_active_mode", "") == "media"))
                except Exception:
                    pass

            dirty = self._refresh_gen_queue_pill()
            if dirty:
                self._flush_queue_controls(dirty)
            self._refresh_send_queue_ui()

            refs = getattr(self, "_gen_queue_dialog_refs", None)
            if refs is not None and is_control_mounted(refs.get("root")):
                self._refresh_gen_queue_dialog_content()

            if task.state == "done":
                self._toast(f"{label}已完成")
            elif task.state == "failed":
                brief_err = str(task.error or "请查看队列详情").strip().splitlines()[0][:64]
                self._toast(f"{label}失败：{brief_err}", error=True)
            elif task.state == "canceled":
                self._toast(f"已取消{label}任务")

        run_ui = getattr(self, "_run_on_ui", None)
        if callable(run_ui):
            run_ui(_apply)
        else:
            _apply()

    # ── 6. 队列管理弹窗 ───────────────────────────────────────────

    def _clear_gen_queue_dialog_refs(self) -> None:
        self._gen_queue_dialog_refs = None
        self._gen_queue_dialog = None
        self._gen_queue_last_dialog_struct_sig = None

    def _close_gen_queue_dialog(self, e=None) -> None:
        page = getattr(self, "_saved_page", None)
        dlg = self._gen_queue_dialog
        self._clear_gen_queue_dialog_refs()
        if dlg is not None and page is not None:
            close_dialog(page, dlg)

    def _open_gen_queue_dialog(self, e=None) -> None:
        page = getattr(self, "_saved_page", None)
        if page is None:
            return
        if self._gen_queue_dialog is not None:
            self._close_gen_queue_dialog()

        def _build_metric_card(
            title: str,
            icon: Any,
            accent_color: Any,
        ) -> tuple[SurfaceContainer, ft.Text, ft.Icon]:
            val_txt = ft.Text("0", size=18, weight=ft.FontWeight.W_700, color=ft.Colors.ON_SURFACE, no_wrap=True)
            ic = ft.Icon(icon, size=16, color=accent_color)
            card = SurfaceContainer(
                surface_role="card",
                width=164,
                border_radius=10,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                content=ft.Row(
                    controls=[
                        ft.Container(
                            width=30,
                            height=30,
                            border_radius=8,
                            bgcolor=ft.Colors.with_opacity(0.12, accent_color),
                            alignment=ft.Alignment.CENTER,
                            content=ic,
                        ),
                        ft.Column(
                            controls=[
                                ft.Text(title, size=11, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True),
                                val_txt,
                            ],
                            spacing=1,
                            tight=True,
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            return card, val_txt, ic

        m_run_card, m_run_val, _ = _build_metric_card("运行中", ft.Icons.AUTORENEW_ROUNDED, ft.Colors.PRIMARY)
        m_queue_card, m_queue_val, m_queue_ic = _build_metric_card("排队中", ft.Icons.SCHEDULE_ROUNDED, ft.Colors.SECONDARY)
        m_done_card, m_done_val, _ = _build_metric_card("已完成", ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, ft.Colors.PRIMARY)
        m_end_card, m_end_val, _ = _build_metric_card("失败·取消", ft.Icons.ERROR_OUTLINE_ROUNDED, ft.Colors.ERROR)

        metric_strip = ft.Row(
            controls=[m_run_card, m_queue_card, m_done_card, m_end_card],
            spacing=8,
            run_spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 筛选胶囊
        filter_chip_refs: dict[str, tuple[ft.Container, ft.Text]] = {}
        filter_controls: list[ft.Control] = []
        for fkey, flabel in _FILTER_TABS:
            ftxt = ft.Text(flabel, size=11.5, weight=ft.FontWeight.W_600, no_wrap=True)
            fchip = ft.Container(
                content=ftxt,
                border_radius=14,
                padding=ft.Padding.symmetric(horizontal=11, vertical=5),
                ink=True,
                on_click=lambda _ev, k=fkey: self._set_gen_queue_filter(k),
            )
            filter_chip_refs[fkey] = (fchip, ftxt)
            filter_controls.append(fchip)

        filter_row = ft.Row(
            controls=filter_controls,
            spacing=6,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        pause_btn = ft.FilledTonalButton(
            "暂停调度",
            icon=ft.Icons.PAUSE_ROUNDED,
            height=30,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=11, vertical=0),
            ),
            on_click=self._on_toggle_gen_queue_pause,
        )
        clear_btn = ft.OutlinedButton(
            "清空已结束",
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            height=30,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=11, vertical=0),
            ),
            on_click=self._on_clear_finished_gen_queue,
        )

        toolbar_row = ft.Row(
            controls=[
                ft.Container(content=filter_row, expand=True),
                ft.Row(
                    controls=[pause_btn, clear_btn],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 暂停提示条（仅暂停且仍有排队任务时显示）
        paused_banner = SurfaceContainer(
            surface_role="card",
            visible=False,
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.TERTIARY),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, ft.Colors.TERTIARY)),
            padding=ft.Padding.symmetric(horizontal=11, vertical=7),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED, size=15, color=ft.Colors.TERTIARY),
                    ft.Text(
                        "队列调度当前处于暂停状态，点击右侧「继续队列」后将按顺序依次执行。",
                        size=11.5,
                        color=ft.Colors.ON_SURFACE,
                        expand=True,
                    ),
                ],
                spacing=7,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        page_h = getattr(page, "height", None) or getattr(getattr(page, "window", None), "height", None) or 760
        list_height = int(min(400, max(240, float(page_h) - 340)))

        list_col = ft.Column(
            controls=[],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        list_host = ft.Container(
            height=list_height,
            content=list_col,
        )

        root_col = ft.Column(
            controls=[
                metric_strip,
                toolbar_row,
                paused_banner,
                ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                list_host,
            ],
            spacing=10,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        header_hint = ft.Text(
            "单任务串行执行 · 防止显存溢出",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )

        dlg = workspace_dialog(
            page,
            title="生成任务队列",
            icon=ft.Icons.QUEUE_PLAY_NEXT_ROUNDED,
            header_trailing=header_hint,
            width=780,
            content=root_col,
            on_close=self._close_gen_queue_dialog,
            actions=[
                ft.FilledTonalButton("关闭", on_click=self._close_gen_queue_dialog),
            ],
        )
        dlg.on_dismiss = lambda _ev: self._clear_gen_queue_dialog_refs()

        self._gen_queue_dialog = dlg
        self._gen_queue_last_dialog_struct_sig = None
        self._gen_queue_dialog_refs = {
            "root": root_col,
            "opened_at": time.monotonic(),
            "m_run_val": m_run_val,
            "m_queue_val": m_queue_val,
            "m_queue_ic": m_queue_ic,
            "m_done_val": m_done_val,
            "m_end_val": m_end_val,
            "filter_chips": filter_chip_refs,
            "pause_btn": pause_btn,
            "clear_btn": clear_btn,
            "paused_banner": paused_banner,
            "list_host": list_host,
            "list_col": list_col,
            "card_refs": {},
        }

        self._refresh_gen_queue_dialog_content(do_update=False)
        try:
            page.show_dialog(dlg)
        except Exception:
            self._clear_gen_queue_dialog_refs()

    def _set_gen_queue_filter(self, filter_key: str) -> None:
        if filter_key not in ("all", "active", "done", "ended"):
            filter_key = "all"
        if self._gen_queue_filter != filter_key:
            self._gen_queue_filter = filter_key
            self._gen_queue_last_dialog_struct_sig = None
            self._refresh_gen_queue_dialog_content()

    def _on_toggle_gen_queue_pause(self, e=None) -> None:
        paused_now = self.gen_queue.is_paused()
        self.gen_queue.set_paused(not paused_now)
        self._toast("已恢复任务队列调度" if paused_now else "已暂停任务队列调度（当前运行中任务将正常结束）")

    def _on_clear_finished_gen_queue(self, e=None) -> None:
        removed = self.gen_queue.clear_finished()
        if removed > 0:
            self._toast(f"已清理 {removed} 条已结束的任务记录")

    def _filter_tasks(self, tasks: list[GenQueueTask], filter_key: str) -> list[GenQueueTask]:
        if filter_key == "active":
            return [t for t in tasks if t.state in QUEUE_ACTIVE_STATES]
        if filter_key == "done":
            return [t for t in tasks if t.state == "done"]
        if filter_key == "ended":
            return [t for t in tasks if t.state in ("failed", "canceled")]
        return list(tasks)

    def _order_tasks_for_display(self, tasks: list[GenQueueTask]) -> list[GenQueueTask]:
        running = [t for t in tasks if t.state == "running"]
        queued = [t for t in tasks if t.state == "queued"]
        finished = [t for t in tasks if t.state not in QUEUE_ACTIVE_STATES]
        finished.sort(key=lambda t: float(t.finished_at or t.created_at or 0.0), reverse=True)
        return running + queued + finished

    def _refresh_gen_queue_dialog_content(
        self,
        tasks: Optional[list[GenQueueTask]] = None,
        *,
        do_update: bool = True,
    ) -> None:
        refs = getattr(self, "_gen_queue_dialog_refs", None)
        if refs is None:
            return
        if do_update and not is_control_mounted(refs.get("root")):
            opened_at = float(refs.get("opened_at") or 0.0)
            # 弹窗刚调用 show_dialog 尚未完成挂载时跳过本次刷新，避免误清 refs 导致弹窗冻结
            if (time.monotonic() - opened_at) < 2.0 and getattr(self, "_gen_queue_dialog", None) is not None:
                return
            self._clear_gen_queue_dialog_refs()
            return

        all_tasks = list(tasks) if tasks is not None else self.gen_queue.list_tasks()
        paused = self.gen_queue.is_paused()

        run_cnt = sum(1 for t in all_tasks if t.state == "running")
        queue_cnt = sum(1 for t in all_tasks if t.state == "queued")
        done_cnt = sum(1 for t in all_tasks if t.state == "done")
        ended_cnt = sum(1 for t in all_tasks if t.state in ("failed", "canceled"))
        finished_cnt = done_cnt + ended_cnt
        active_cnt = run_cnt + queue_cnt

        dirty: list[ft.Control] = []

        # 更新顶部 4 个统计指标
        for key, val_str in (
            ("m_run_val", str(run_cnt)),
            ("m_queue_val", str(queue_cnt)),
            ("m_done_val", str(done_cnt)),
            ("m_end_val", str(ended_cnt)),
        ):
            ctrl: ft.Text = refs[key]
            if ctrl.value != val_str:
                ctrl.value = val_str
                dirty.append(ctrl)

        m_queue_ic: ft.Icon = refs["m_queue_ic"]
        target_q_ic = ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED if paused else ft.Icons.SCHEDULE_ROUNDED
        target_q_col = ft.Colors.TERTIARY if paused else ft.Colors.SECONDARY
        if m_queue_ic.icon != target_q_ic or m_queue_ic.color != target_q_col:
            m_queue_ic.icon = target_q_ic
            m_queue_ic.color = target_q_col
            dirty.append(m_queue_ic)

        # 更新筛选胶囊计数与激活态
        counts_by_filter = {
            "all": len(all_tasks),
            "active": active_cnt,
            "done": done_cnt,
            "ended": ended_cnt,
        }
        for fkey, flabel in _FILTER_TABS:
            fchip, ftxt = refs["filter_chips"][fkey]
            selected = self._gen_queue_filter == fkey
            cnt = counts_by_filter[fkey]
            new_lbl = f"{flabel} {cnt}" if cnt > 0 else flabel
            new_bg = ft.Colors.PRIMARY_CONTAINER if selected else ft.Colors.SURFACE_CONTAINER_HIGH
            new_fg = ft.Colors.ON_PRIMARY_CONTAINER if selected else ft.Colors.ON_SURFACE_VARIANT
            new_border = ft.Border.all(
                1,
                ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if selected else ft.Colors.OUTLINE_VARIANT,
            )
            if ftxt.value != new_lbl or ftxt.color != new_fg or fchip.bgcolor != new_bg:
                ftxt.value = new_lbl
                ftxt.color = new_fg
                fchip.bgcolor = new_bg
                fchip.border = new_border
                dirty.append(fchip)

        # 更新暂停/继续 与 清空按钮
        pause_btn: ft.FilledTonalButton = refs["pause_btn"]
        p_lbl = "继续队列" if paused else "暂停调度"
        p_icon = ft.Icons.PLAY_ARROW_ROUNDED if paused else ft.Icons.PAUSE_ROUNDED
        if pause_btn.content != p_lbl or pause_btn.icon != p_icon:
            pause_btn.content = p_lbl
            pause_btn.icon = p_icon
            dirty.append(pause_btn)

        clear_btn: ft.OutlinedButton = refs["clear_btn"]
        clear_dis = finished_cnt == 0
        if clear_btn.disabled != clear_dis:
            clear_btn.disabled = clear_dis
            dirty.append(clear_btn)

        paused_banner: SurfaceContainer = refs["paused_banner"]
        banner_vis = paused and queue_cnt > 0
        if paused_banner.visible != banner_vis:
            paused_banner.visible = banner_vis
            dirty.append(paused_banner)

        # 计算排队序号与过滤结果
        queued_order = [t.id for t in all_tasks if t.state == "queued"]
        queued_pos_map = {tid: idx + 1 for idx, tid in enumerate(queued_order)}
        queued_total = len(queued_order)

        filtered = self._order_tasks_for_display(self._filter_tasks(all_tasks, self._gen_queue_filter))
        sess_ids = {str(s.get("id") or "") for s in (getattr(self, "_sessions", None) or [])}
        struct_sig = (
            self._gen_queue_filter,
            paused,
            tuple(
                (
                    t.id,
                    t.state,
                    queued_pos_map.get(t.id, 0),
                    t.output_path,
                    bool(t.output_path and Path(t.output_path).is_file()) if t.state == "done" else False,
                    (t.session_id in sess_ids) if t.state == "done" else False,
                    t.error,
                )
                for t in filtered
            ),
        )

        card_refs: dict[str, dict[str, Any]] = refs["card_refs"]
        if struct_sig == self._gen_queue_last_dialog_struct_sig:
            # 结构未变：仅原地刷新运行中任务的进度条、百分比、阶段文字与耗时（杜绝按钮闪烁）
            for t in filtered:
                if t.state != "running":
                    continue
                cref = card_refs.get(t.id)
                if not cref:
                    continue
                pct = int(round(max(0.0, min(1.0, float(t.progress or 0.0))) * 100))
                pbar: ft.ProgressBar = cref["prog_bar"]
                ptxt: ft.Text = cref["pct_txt"]
                stxt: ft.Text = cref["stage_txt"]
                ttxt: ft.Text = cref["time_txt"]

                new_val = max(0.02, min(0.99, float(t.progress or 0.0)))
                if abs(float(pbar.value or 0.0) - new_val) >= 0.004:
                    pbar.value = new_val
                    dirty.append(pbar)
                pct_str = f"{pct}%"
                if ptxt.value != pct_str:
                    ptxt.value = pct_str
                    dirty.append(ptxt)
                stage_str = t.status_text or "正在生成…"
                if stxt.value != stage_str:
                    stxt.value = stage_str
                    dirty.append(stxt)
                elapsed_str = _fmt_task_time(t)
                if ttxt.value != elapsed_str:
                    ttxt.value = elapsed_str
                    dirty.append(ttxt)
        else:
            if getattr(self, "_gen_queue_dialog_refs", None) is not refs:
                return
            self._gen_queue_last_dialog_struct_sig = struct_sig
            card_refs.clear()
            list_host: ft.Container = refs["list_host"]
            list_col: ft.Column = refs["list_col"]
            if not filtered:
                empty_titles = {
                    "all": "暂无生图或生视频任务",
                    "active": "当前没有进行中的任务",
                    "done": "暂无已完成的任务",
                    "ended": "暂无失败或已取消的任务",
                }
                empty_hints = {
                    "all": "在工作台提交图片或视频生成请求后，将自动进入此处按顺序执行",
                    "active": "你可以随时在工作台继续提交新的提示词与参数加入队列",
                    "done": "生成完成后可在此快速预览、定位文件或一键回填再跑一版",
                    "ended": "所有任务均运行顺畅，没有异常记录",
                }
                list_host.content = ft.Container(
                    alignment=ft.Alignment.CENTER,
                    content=empty_state_box(
                        ft.Icons.QUEUE_PLAY_NEXT_ROUNDED,
                        empty_titles.get(self._gen_queue_filter, "暂无任务"),
                        empty_hints.get(self._gen_queue_filter, ""),
                        expand=False,
                    ),
                )
            else:
                cards: list[ft.Control] = []
                for t in filtered:
                    q_pos = queued_pos_map.get(t.id, 0)
                    card, cref = self._build_queue_task_card(
                        t,
                        queue_pos=q_pos,
                        queued_total=queued_total,
                        paused=paused,
                    )
                    cards.append(card)
                    if cref is not None:
                        card_refs[t.id] = cref
                list_col.controls = cards
                list_host.content = list_col
            dirty.append(list_host)

        if do_update and dirty:
            self._flush_queue_controls(dirty)

    def _build_queue_task_card(
        self,
        task: GenQueueTask,
        *,
        queue_pos: int,
        queued_total: int,
        paused: bool,
    ) -> tuple[SurfaceContainer, Optional[dict[str, Any]]]:
        kind_label, kind_icon = _kind_meta(task.kind)
        state_label, state_tone, _ = _state_meta(task.state, paused=paused)
        model_display = _friendly_model_name(task.model_title or task.model_id or "本地模型")
        time_str = _fmt_task_time(task)

        # 类型微标
        type_badge = ft.Container(
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
            content=ft.Row(
                controls=[
                    ft.Icon(kind_icon, size=12, color=ft.Colors.PRIMARY),
                    ft.Text(kind_label, size=10.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE, no_wrap=True),
                ],
                spacing=3,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        left_meta: list[ft.Control] = []
        if task.state == "queued" and queue_pos > 0:
            left_meta.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                    content=ft.Text(f"#{queue_pos}", size=10.5, weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY, no_wrap=True),
                )
            )
        left_meta.append(type_badge)
        left_meta.append(status_pill(state_label, tone=state_tone))
        left_meta.append(
            ft.Text(
                model_display,
                size=12,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.ON_SURFACE,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )
        )

        # 右侧状态时间 + 操作按钮组
        time_txt = ft.Text(time_str, size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        action_btns: list[ft.Control] = []
        tid = task.id

        if task.state == "queued":
            is_first = queue_pos <= 1
            is_last = queue_pos <= 0 or queue_pos >= queued_total
            action_btns.extend([
                _make_compact_action_btn(
                    ft.Icons.VERTICAL_ALIGN_TOP_ROUNDED,
                    "置顶插队",
                    lambda _ev, x=tid: self.gen_queue.move_to_front(x),
                    color=ft.Colors.PRIMARY,
                    disabled=is_first,
                ),
                _make_compact_action_btn(
                    ft.Icons.ARROW_UPWARD_ROUNDED,
                    "上移一位",
                    lambda _ev, x=tid: self.gen_queue.move_task(x, -1),
                    disabled=is_first,
                ),
                _make_compact_action_btn(
                    ft.Icons.ARROW_DOWNWARD_ROUNDED,
                    "下移一位",
                    lambda _ev, x=tid: self.gen_queue.move_task(x, 1),
                    disabled=is_last,
                ),
                _make_compact_action_btn(
                    ft.Icons.CLOSE_ROUNDED,
                    "取消任务",
                    lambda _ev, x=tid: self._cancel_gen_queue_task(x),
                    color=ft.Colors.ERROR,
                ),
            ])
        elif task.state == "running":
            action_btns.append(
                _make_compact_action_btn(
                    ft.Icons.STOP_CIRCLE_OUTLINED,
                    "中止当前生成",
                    lambda _ev, x=tid: self._cancel_gen_queue_task(x),
                    color=ft.Colors.ERROR,
                )
            )
        elif task.state == "done":
            out_path = str(task.output_path or "")
            file_ok = bool(out_path and Path(out_path).is_file())
            sess_ok = any(str(s.get("id") or "") == task.session_id for s in (getattr(self, "_sessions", None) or []))
            action_btns.extend([
                _make_compact_action_btn(
                    ft.Icons.VISIBILITY_OUTLINED,
                    "预览成果" if file_ok else "文件已不存在",
                    lambda _ev, t_snap=task: self._preview_gen_queue_task(t_snap),
                    color=ft.Colors.PRIMARY,
                    disabled=not file_ok,
                ),
                _make_compact_action_btn(
                    ft.Icons.FOLDER_OPEN_OUTLINED,
                    "打开文件位置" if file_ok else "文件已不存在",
                    lambda _ev, p=out_path: self._reveal_gen_queue_file(p),
                    disabled=not file_ok,
                ),
                _make_compact_action_btn(
                    ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                    "跳回原对话" if sess_ok else "原对话已删除",
                    lambda _ev, sid=task.session_id: self._jump_to_queue_session(sid),
                    disabled=not sess_ok,
                ),
                _make_compact_action_btn(
                    ft.Icons.TUNE_ROUNDED,
                    "回填参数再跑一版",
                    lambda _ev, x=tid: self._refill_composer_from_task(x),
                    color=ft.Colors.PRIMARY,
                ),
            ])
        else:
            action_btns.extend([
                _make_compact_action_btn(
                    ft.Icons.REFRESH_ROUNDED,
                    "立即重试",
                    lambda _ev, x=tid: self._retry_gen_queue_task(x),
                    color=ft.Colors.PRIMARY,
                ),
                _make_compact_action_btn(
                    ft.Icons.EDIT_NOTE_ROUNDED,
                    "编辑参数再试",
                    lambda _ev, x=tid: self._refill_composer_from_task(x),
                ),
                _make_compact_action_btn(
                    ft.Icons.DELETE_OUTLINE_ROUNDED,
                    "删除记录",
                    lambda _ev, x=tid: self.gen_queue.remove_task(x),
                    color=ft.Colors.ERROR,
                ),
            ])

        header_row = ft.Row(
            controls=[
                ft.Row(
                    controls=left_meta,
                    spacing=6,
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[time_txt, *action_btns],
                    spacing=2,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        body_controls: list[ft.Control] = [header_row]

        prompt_clean = " ".join((task.prompt or "").split())
        body_controls.append(
            ft.Text(
                prompt_clean or "（无文字提示词）",
                size=12.5,
                color=ft.Colors.ON_SURFACE if prompt_clean else ft.Colors.ON_SURFACE_VARIANT,
                max_lines=2,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
        )

        # 参数规格微标行（严禁子控件带 expand=True）
        spec_chips = [_make_spec_chip(s) for s in _extract_spec_chips(task)]
        if task.state == "done" and task.metrics:
            spec_chips.append(_make_spec_chip(task.metrics))
        if spec_chips:
            body_controls.append(
                ft.Row(
                    controls=spec_chips,
                    spacing=5,
                    run_spacing=4,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )

        live_ref: Optional[dict[str, Any]] = None
        if task.state == "running":
            pct = int(round(max(0.0, min(1.0, float(task.progress or 0.0))) * 100))
            prog_bar = ft.ProgressBar(
                value=max(0.02, min(0.99, float(task.progress or 0.0))),
                height=4,
                border_radius=2,
                color=ft.Colors.PRIMARY,
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            )
            stage_txt = ft.Text(
                task.status_text or "正在生成…",
                size=11,
                color=ft.Colors.ON_SURFACE_VARIANT,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )
            pct_txt = ft.Text(
                f"{pct}%",
                size=11,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.PRIMARY,
                no_wrap=True,
            )
            body_controls.append(
                ft.Column(
                    controls=[
                        prog_bar,
                        ft.Row(
                            controls=[stage_txt, pct_txt],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=4,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                )
            )
            live_ref = {
                "prog_bar": prog_bar,
                "stage_txt": stage_txt,
                "pct_txt": pct_txt,
                "time_txt": time_txt,
            }
        elif task.state == "failed" and task.error:
            body_controls.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.28, ft.Colors.ERROR)),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=14, color=ft.Colors.ERROR),
                            ft.Text(
                                str(task.error).strip(),
                                size=11,
                                color=ft.Colors.ERROR,
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        is_running = task.state == "running"
        thumb_ctrl = self._build_queue_task_thumb(task)
        card = SurfaceContainer(
            surface_role="card",
            border_radius=11,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(
                1.5 if is_running else 1,
                ft.Colors.with_opacity(0.55, ft.Colors.PRIMARY)
                if is_running
                else (
                    ft.Colors.with_opacity(0.35, ft.Colors.ERROR)
                    if task.state == "failed"
                    else ft.Colors.OUTLINE_VARIANT
                ),
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            content=ft.Row(
                controls=[
                    thumb_ctrl,
                    ft.Column(
                        controls=body_controls,
                        spacing=6,
                        tight=True,
                        expand=True,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        return card, live_ref

    # ── 队列任务卡片操作动作 ──────────────────────────────────────

    def _cancel_gen_queue_task(self, task_id: str) -> None:
        task = self.gen_queue.get_task(task_id)
        ok = self.gen_queue.cancel_task(task_id)
        if ok and task is not None and task.state == "running":
            self._toast("已发送中止请求，正在安全停止当前任务…")

    def _retry_gen_queue_task(self, task_id: str) -> None:
        cur_task = self.gen_queue.get_task(task_id)
        if cur_task is None or cur_task.state not in ("failed", "canceled"):
            return
        # 先重置原对话中对应的占位消息（清理旧产物路径/指标）并落盘，避免唤醒 worker 后覆写瞬间完成/失败的新状态
        changed_session = False
        prev_backup: Optional[tuple[dict[str, Any], dict[str, Any]]] = None
        for sess in getattr(self, "_sessions", None) or []:
            for msg in sess.get("messages") or []:
                if isinstance(msg, dict) and msg.get("queue_task_id") == task_id:
                    prev_backup = (msg, dict(msg))
                    msg["queue_state"] = "queued"
                    msg["content"] = ""
                    for stale_k in ("queue_error", "image_path", "video_path", "metrics"):
                        msg.pop(stale_k, None)
                    changed_session = True
                    break
            if changed_session:
                break
        if changed_session:
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
        retried = self.gen_queue.retry_task(task_id)
        if retried is None:
            if prev_backup is not None:
                target_msg, old_copy = prev_backup
                target_msg.clear()
                target_msg.update(old_copy)
                try:
                    self.engine_service.save_sessions(self._sessions)
                except Exception:
                    pass
            return
        if changed_session:
            if retried.session_id == getattr(self, "_current_session_id", ""):
                try:
                    self._render_current_conversation()
                except Exception:
                    pass
                self._safe_update()
        self._toast("已重新加入生成队列")

    @staticmethod
    def _extract_video_preview_atomic(vid_p: Path, thumb_p: Path) -> bool:
        try:
            import cv2

            cap = cv2.VideoCapture(str(vid_p))
            try:
                if not cap.isOpened():
                    return False
                total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if total_f > 2:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, total_f // 2)
                ok_f, bgr = cap.read()
            finally:
                cap.release()
            if not ok_f or bgr is None:
                return False
            ok_e, buf = cv2.imencode(".png", bgr)
            if not ok_e:
                return False
            tmp_p = thumb_p.with_name(f"{thumb_p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp_p.write_bytes(buf.tobytes())
                os.replace(tmp_p, thumb_p)
                return True
            except Exception:
                tmp_p.unlink(missing_ok=True)
                return False
        except Exception:
            return False

    def _schedule_queue_thumb_extract(self, vid_p: Path, thumb_p: Path) -> None:
        in_flight = getattr(self, "_thumb_extract_inflight", None)
        if not isinstance(in_flight, set):
            in_flight = set()
            self._thumb_extract_inflight = in_flight
        key = str(thumb_p)
        if key in in_flight:
            return
        in_flight.add(key)

        def _worker() -> None:
            try:
                ok = self._extract_video_preview_atomic(vid_p, thumb_p)
                if ok:
                    def _ui_refresh() -> None:
                        refs = getattr(self, "_gen_queue_dialog_refs", None)
                        if refs is not None and is_control_mounted(refs.get("root")):
                            self._gen_queue_last_dialog_struct_sig = None
                            self._refresh_gen_queue_dialog_content()

                    run_ui = getattr(self, "_run_on_ui", None)
                    if callable(run_ui):
                        run_ui(_ui_refresh)
            finally:
                in_flight.discard(key)

        threading.Thread(target=_worker, daemon=True, name="queue-vid-thumb").start()

    def _resolve_queue_task_thumb(self, task: GenQueueTask) -> tuple[str, str]:
        """返回 (缩略图文件路径, 来源类型 'output_image'|'output_video'|'ref'|'none')。"""
        img_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        vid_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        out_path = str(task.output_path or "").strip()
        if task.state == "done" and out_path:
            out_p = Path(out_path)
            if out_p.is_file():
                suf = out_p.suffix.lower()
                if suf in img_exts:
                    return str(out_p), "output_image"
                if suf in vid_exts:
                    new_thumb = out_p.with_name(f"{out_p.name}.preview.png")
                    legacy_thumb = out_p.with_suffix(".preview.png")
                    if new_thumb.is_file():
                        return str(new_thumb), "output_video"
                    if legacy_thumb.is_file():
                        return str(legacy_thumb), "output_video"
                    self._schedule_queue_thumb_extract(out_p, new_thumb)
        for rp in (task.params or {}).get("ref_images") or []:
            rp_s = str(rp or "").strip()
            if rp_s and Path(rp_s).is_file():
                return rp_s, "ref"
        return "", "none"

    def _build_queue_task_thumb(self, task: GenQueueTask) -> ft.Control:
        """构建队列任务卡片左侧 84×58 圆角缩略图（成片/抽帧/参考图/占位图标）。"""
        thumb_path, thumb_kind = self._resolve_queue_task_thumb(task)
        is_video = task.kind == "video_gen"
        tw, th = 84, 58

        if thumb_path:
            img_ctrl = ft.Image(
                src=thumb_path,
                width=tw,
                height=th,
                fit=ft.BoxFit.COVER,
                border_radius=7,
            )
            layers: list[ft.Control] = [img_ctrl]
            if thumb_kind == "output_video":
                layers.append(
                    ft.Container(
                        width=tw,
                        height=th,
                        alignment=ft.Alignment.CENTER,
                        content=ft.Container(
                            width=24,
                            height=24,
                            border_radius=12,
                            bgcolor=ft.Colors.with_opacity(0.62, ft.Colors.BLACK),
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(ft.Icons.PLAY_ARROW_ROUNDED, size=15, color=ft.Colors.WHITE),
                        ),
                    )
                )
            elif thumb_kind == "ref":
                layers.append(
                    ft.Container(
                        left=4,
                        bottom=4,
                        padding=ft.Padding.symmetric(horizontal=4, vertical=1),
                        border_radius=4,
                        bgcolor=ft.Colors.with_opacity(0.66, ft.Colors.BLACK),
                        content=ft.Text("参考", size=8.5, weight=ft.FontWeight.W_600, color=ft.Colors.WHITE),
                    )
                )

            def _on_thumb_click(_ev, t_snap=task, tk=thumb_kind, tp=thumb_path) -> None:
                if tk in ("output_image", "output_video"):
                    self._preview_gen_queue_task(t_snap)
                elif tk == "ref" and hasattr(self, "_open_session_image_preview"):
                    self._open_session_image_preview(path=tp)

            return ft.Container(
                width=tw,
                height=th,
                border_radius=8,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                ink=True,
                tooltip="点击预览视频" if thumb_kind == "output_video" else ("点击预览大图" if thumb_kind == "output_image" else "点击查看参考图"),
                on_click=_on_thumb_click,
                content=ft.Stack(controls=layers, width=tw, height=th),
            )

        icon_col = ft.Colors.ERROR if task.state == "failed" else (ft.Colors.PRIMARY if task.state == "running" else ft.Colors.ON_SURFACE_VARIANT)
        bg_col = (
            ft.Colors.with_opacity(0.10, ft.Colors.ERROR)
            if task.state == "failed"
            else (
                ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY)
                if task.state == "running"
                else ft.Colors.SURFACE_CONTAINER_HIGH
            )
        )
        return ft.Container(
            width=tw,
            height=th,
            border_radius=8,
            bgcolor=bg_col,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, ft.Colors.OUTLINE_VARIANT)),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(
                ft.Icons.MOVIE_CREATION_OUTLINED if is_video else ft.Icons.IMAGE_OUTLINED,
                size=22,
                color=icon_col,
            ),
        )

    def _preview_gen_queue_task(self, task: GenQueueTask) -> None:
        out_path = str(task.output_path or "")
        if not out_path or not Path(out_path).is_file():
            self._toast("生成文件已不存在或被移动", error=True)
            return
        self._close_gen_queue_dialog()
        if task.kind == "video_gen":
            self._open_video_preview(out_path)
        else:
            self._open_session_image_preview(path=out_path)

    def _reveal_gen_queue_file(self, path: str) -> None:
        if not path or not Path(path).is_file():
            self._toast("生成文件已不存在或被移动", error=True)
            return
        try:
            reveal_in_file_manager(path)
        except Exception as exc:
            self._toast(f"无法打开文件位置：{exc}", error=True)

    def _jump_to_queue_session(self, session_id: str) -> None:
        if getattr(self, "_is_generating", False):
            self._toast("请先等待或停止当前生成后再切换对话", error=True)
            return
        sessions = getattr(self, "_sessions", None) or []
        if not any(str(s.get("id") or "") == session_id for s in sessions):
            self._toast("原对话已被删除", error=True)
            return
        self._close_gen_queue_dialog()
        if getattr(self, "_active_mode", "") != "studio":
            self._switch_to_mode("studio")
        if session_id != getattr(self, "_current_session_id", ""):
            self._select_session(session_id)

    # ── 7. 对话内联队列状态气泡（原地刷新进度） ──────────────────

    @staticmethod
    def _format_bubble_badge_text(state: str, *, pct: int, q_pos: int, paused: bool) -> str:
        if state == "running":
            return f"正在生成 {pct}%"
        if state == "queued":
            if paused:
                return f"已暂停 #{q_pos}" if q_pos > 0 else "已暂停"
            return f"排队中 #{q_pos}" if q_pos > 0 else "排队中"
        if state == "done":
            return "已完成"
        if state == "failed":
            return "生成失败"
        return "已取消"

    @staticmethod
    def _format_bubble_stage_text(state: str, status_text: str, *, q_pos: int, paused: bool) -> str:
        if state == "running":
            return status_text or "正在执行推理生成…"
        if state == "queued":
            if paused:
                return status_text or "队列当前已暂停，可在任务队列中继续执行"
            if q_pos > 1:
                return f"前方还有 {q_pos - 1} 个任务，完成后将自动开始"
            return status_text or "等待排队执行…"
        if state == "canceled":
            return "该生成任务已取消，可点击下方按钮重试或调整参数"
        return status_text or ""

    def _build_queue_status_bubble(self, msg: dict[str, Any]) -> ft.Control:
        if not isinstance(getattr(self, "_gen_queue_bubble_refs", None), dict):
            self._gen_queue_bubble_refs = {}
        if not isinstance(getattr(self, "_gen_queue_last_bubble_sig", None), dict):
            self._gen_queue_last_bubble_sig = {}

        tid = str(msg.get("queue_task_id") or "")
        task = self.gen_queue.get_task(tid) if tid else None
        paused = self.gen_queue.is_paused()
        q_pos = self.gen_queue.get_queue_position(tid) if (task is not None and task.state == "queued") else 0

        kind = task.kind if task is not None else str(msg.get("queue_kind") or "image_gen")
        raw_state = task.state if task is not None else str(msg.get("queue_state") or "queued")
        task_evicted = task is None and raw_state in QUEUE_ACTIVE_STATES
        output_missing = (
            (raw_state == "done")
            and bool(msg.get("image_path") or msg.get("video_path") or (task and task.output_path))
        )
        state = "canceled" if task_evicted else raw_state
        progress = float(task.progress or 0.0) if task is not None else 0.0
        pct = int(round(max(0.0, min(1.0, progress)) * 100))
        status_text = (
            "该任务记录已从队列中移除或过期"
            if task_evicted
            else ("生成文件已不存在或已被移动" if output_missing else (task.status_text if task is not None else ""))
        )
        error_text = (task.error if task is not None else "") or str(msg.get("queue_error") or "")
        prompt_hint = " ".join(((task.prompt if task is not None else "") or str(msg.get("queue_prompt") or "")).split())
        model_label = _friendly_model_name(
            (task.model_title if task is not None else "") or str(msg.get("model") or "本地模型")
        )

        kind_label, kind_icon = _kind_meta(kind)
        badge_bg, badge_fg = _bubble_badge_colors(state, paused=paused)
        badge_label = (
            "记录已移除"
            if task_evicted
            else ("文件已移除" if output_missing else self._format_bubble_badge_text(state, pct=pct, q_pos=q_pos, paused=paused))
        )
        badge_txt = ft.Text(
            badge_label,
            size=11,
            weight=ft.FontWeight.W_600,
            color=badge_fg,
            no_wrap=True,
        )
        badge_box = ft.Container(
            content=badge_txt,
            bgcolor=badge_bg,
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        )

        stage_str = status_text if (task_evicted or output_missing) else self._format_bubble_stage_text(state, status_text, q_pos=q_pos, paused=paused)
        stage_txt = ft.Text(
            stage_str,
            size=11.5,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
            visible=bool(stage_str) and state != "failed",
        )
        prog_bar = ft.ProgressBar(
            value=max(0.02, min(0.99, progress)) if state == "running" else 0.0,
            height=4,
            border_radius=2,
            color=ft.Colors.PRIMARY,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            visible=(state == "running"),
        )

        err_txt = ft.Text(
            error_text,
            size=11,
            color=ft.Colors.ERROR,
            max_lines=3,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
        err_box = ft.Container(
            visible=(state == "failed" and bool(error_text)),
            bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.ERROR),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.28, ft.Colors.ERROR)),
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=9, vertical=6),
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=14, color=ft.Colors.ERROR),
                    err_txt,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        cancel_btn = ft.OutlinedButton(
            "中止" if state == "running" else "取消排队",
            icon=ft.Icons.STOP_ROUNDED if state == "running" else ft.Icons.CLOSE_ROUNDED,
            height=28,
            visible=(state in QUEUE_ACTIVE_STATES and task is not None),
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            ),
            on_click=lambda _ev, x=tid: self._cancel_gen_queue_task(x),
        )
        retry_btn = ft.FilledTonalButton(
            "重试",
            icon=ft.Icons.REFRESH_ROUNDED,
            height=28,
            visible=(state in ("failed", "canceled") and task is not None),
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            ),
            on_click=lambda _ev, x=tid: self._retry_gen_queue_task(x),
        )
        queue_btn = ft.TextButton(
            "任务队列",
            icon=ft.Icons.QUEUE_PLAY_NEXT_ROUNDED,
            height=28,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=9, vertical=0),
            ),
            on_click=self._open_gen_queue_dialog,
        )

        body_items: list[ft.Control] = [
            ft.Row(
                controls=[
                    ft.Icon(kind_icon, size=16, color=ft.Colors.PRIMARY),
                    ft.Text(
                        f"{kind_label}生成 · {model_label}",
                        size=12.5,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.ON_SURFACE,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                    ),
                    badge_box,
                ],
                spacing=7,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]
        if prompt_hint:
            body_items.append(
                ft.Text(
                    prompt_hint,
                    size=11.5,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
            )
        body_items.extend([
            stage_txt,
            prog_bar,
            err_box,
            ft.Row(
                controls=[cancel_btn, retry_btn, queue_btn],
                spacing=6,
                run_spacing=4,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ])

        border_color = (
            ft.Colors.with_opacity(0.42, ft.Colors.PRIMARY)
            if state == "running"
            else (
                ft.Colors.with_opacity(0.40, ft.Colors.ERROR)
                if state == "failed"
                else ft.Colors.OUTLINE_VARIANT
            )
        )
        card = SurfaceContainer(
            surface_role="card",
            border_radius=10,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, border_color),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            content=ft.Column(
                controls=body_items,
                spacing=6,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        if tid:
            self._gen_queue_bubble_refs[tid] = {
                "root": card,
                "badge_box": badge_box,
                "badge_txt": badge_txt,
                "stage_txt": stage_txt,
                "prog_bar": prog_bar,
                "err_box": err_box,
                "err_txt": err_txt,
                "cancel_btn": cancel_btn,
                "retry_btn": retry_btn,
            }
            self._gen_queue_last_bubble_sig[tid] = (state, pct, status_text, q_pos, paused, error_text)

        return card

    # ── 8. 从队列任务一键回填工作台参数 ──────────────────────────

    def _refill_composer_from_task(self, task_id: str) -> None:
        if getattr(self, "_is_generating", False):
            self._toast("请先等待或停止当前生成后再回填参数", error=True)
            return
        snap = self.gen_queue.duplicate_task_params(task_id)
        if not snap:
            self._toast("未找到该任务的参数快照", error=True)
            return

        self._close_gen_queue_dialog()
        if getattr(self, "_active_mode", "") != "studio":
            self._switch_to_mode("studio")

        kind = str(snap.get("kind") or "image_gen")
        model_id = str(snap.get("model_id") or "")
        prompt = str(snap.get("prompt") or "")
        params = dict(snap.get("params") or {})

        # 恢复模型选择（若仍已安装）并持久化，避免覆盖已有不同模型的非空对话
        model_restored = False
        if model_id and self.gguf_service.get_installed_model(model_id) is not None:
            self._selected_model_id = model_id
            if hasattr(self, "model_dropdown") and self.model_dropdown is not None:
                self.model_dropdown.value = model_id
            if hasattr(self, "config_service") and self.config_service is not None:
                try:
                    self.config_service.set_config_value("local_ai_selected_model_id", model_id)
                except Exception:
                    pass
            if hasattr(self, "_current_session"):
                try:
                    cur_s = self._current_session()
                    if isinstance(cur_s, dict):
                        cur_mid = str(cur_s.get("model_id") or "").strip()
                        if cur_s.get("messages") and cur_mid and cur_mid != model_id and hasattr(self, "_make_new_session_dict"):
                            new_s = self._make_new_session_dict(model_id=model_id)
                            self._sessions.insert(0, new_s)
                            self._current_session_id = new_s["id"]
                        else:
                            cur_s["model_id"] = model_id
                        self.engine_service.save_sessions(self._sessions)
                except Exception:
                    pass
            model_restored = True

        # 恢复提示词
        if hasattr(self, "prompt_input") and self.prompt_input is not None:
            self.prompt_input.value = prompt

        cur_cap = self._active_capability() if hasattr(self, "_active_capability") else kind
        cap_matches = (cur_cap == kind)
        missing_refs = 0
        before_ref_cnt = 0
        if cap_matches:
            raw_ref_imgs = [str(p) for p in (params.get("ref_images") or []) if p]
            raw_end_img = str(params.get("end_image") or "").strip()
            raw_ref_vids = [str(p) for p in (params.get("ref_videos") or []) if p]
            raw_ref_auds = [str(p) for p in (params.get("ref_audios") or []) if p]

            valid_ref_imgs = [p for p in raw_ref_imgs if Path(p).is_file()]
            valid_end_img = raw_end_img if (raw_end_img and Path(raw_end_img).is_file()) else ""
            valid_ref_vids = [p for p in raw_ref_vids if Path(p).is_file()]
            valid_ref_auds = [p for p in raw_ref_auds if Path(p).is_file()]

            missing_refs = (
                (len(raw_ref_imgs) - len(valid_ref_imgs))
                + (1 if raw_end_img and not valid_end_img else 0)
                + (len(raw_ref_vids) - len(valid_ref_vids))
                + (len(raw_ref_auds) - len(valid_ref_auds))
            )

            self._pending_ref_images = list(valid_ref_imgs)
            self._pending_end_image = valid_end_img
            self._pending_ref_videos = list(valid_ref_vids)
            self._pending_ref_audios = list(valid_ref_auds)
            before_ref_cnt = (
                len(self._pending_ref_images)
                + (1 if self._pending_end_image else 0)
                + len(self._pending_ref_videos)
                + len(self._pending_ref_audios)
            )

        # 先同步能力工具栏，确保包含参考素材对应的动态下拉项（如 auto / match_source）
        self._sync_composer_for_capability()
        dropped_refs = 0
        if cap_matches:
            after_ref_cnt = (
                len(self._pending_ref_images)
                + (1 if self._pending_end_image else 0)
                + len(self._pending_ref_videos)
                + len(self._pending_ref_audios)
            )
            dropped_refs = max(0, before_ref_cnt - after_ref_cnt)

        if cap_matches:
            if kind == "image_gen":
                self._apply_image_params_to_composer(params)
            else:
                self._apply_video_params_to_composer(params)

        if hasattr(self, "_refresh_top_status"):
            self._refresh_top_status()
        if hasattr(self, "_refresh_session_list"):
            self._refresh_session_list()
        if hasattr(self, "_render_current_conversation"):
            self._render_current_conversation()
        self._render_attachments_bar()
        self._safe_update()

        notes: list[str] = []
        if model_id and not model_restored:
            notes.append("原模型未安装，请重新选择")
        if not cap_matches:
            notes.append("当前模型类型不匹配，仅已回填提示词")
        elif missing_refs > 0:
            notes.append(f"{missing_refs} 个参考文件已不存在")
        if dropped_refs > 0:
            notes.append(f"{dropped_refs} 个参考素材与当前模型限制不兼容已移除")
        suffix = f"（{'；'.join(notes)}）" if notes else ""
        self._toast(f"已回填提示词与生成参数{suffix}")

    def _apply_image_params_to_composer(self, params: dict[str, Any]) -> None:
        w = _to_int(params.get("width"), 0)
        h = _to_int(params.get("height"), 0)
        aspect_dd = getattr(self, "aspect_dropdown", None)
        w_tf = getattr(self, "img_custom_w_tf", None)
        h_tf = getattr(self, "img_custom_h_tf", None)
        if aspect_dd is not None:
            keys = _dropdown_option_keys(aspect_dd)
            if (w <= 0 or h <= 0) and "auto" in keys:
                aspect_dd.value = "auto"
                if w_tf is not None:
                    w_tf.visible = False
                if h_tf is not None:
                    h_tf.visible = False
            elif w > 0 and h > 0:
                res_key = f"{w}x{h}"
                if res_key in keys:
                    aspect_dd.value = res_key
                    if w_tf is not None:
                        w_tf.visible = False
                    if h_tf is not None:
                        h_tf.visible = False
                elif "custom" in keys:
                    aspect_dd.value = "custom"
                    if w_tf is not None:
                        w_tf.value = str(w)
                        w_tf.visible = True
                    if h_tf is not None:
                        h_tf.value = str(h)
                        h_tf.visible = True

        steps = _to_int(params.get("steps"), 0)
        steps_dd = getattr(self, "steps_dropdown", None)
        steps_tf = getattr(self, "img_custom_steps_tf", None)
        if steps > 0 and steps_dd is not None:
            s_keys = _dropdown_option_keys(steps_dd)
            s_val = str(steps)
            if s_val in s_keys:
                steps_dd.value = s_val
                if steps_tf is not None:
                    steps_tf.visible = False
            elif "custom" in s_keys:
                steps_dd.value = "custom"
                if steps_tf is not None:
                    steps_tf.value = s_val
                    steps_tf.visible = True

        fmt = str(params.get("output_format") or "").strip().lower()
        fmt_dd = getattr(self, "img_format_dropdown", None)
        if fmt and fmt_dd is not None and fmt in _dropdown_option_keys(fmt_dd):
            fmt_dd.value = fmt

        strength_dd = getattr(self, "img_strength_dropdown", None)
        if strength_dd is not None and params.get("strength") is not None:
            try:
                target_s = float(params["strength"])
                s_keys = _dropdown_option_keys(strength_dd)
                best_k = min(
                    (k for k in s_keys if k.replace(".", "", 1).isdigit()),
                    key=lambda k: abs(float(k) - target_s),
                    default="",
                )
                if best_k:
                    strength_dd.value = best_k
            except (TypeError, ValueError):
                pass

    def _apply_video_params_to_composer(self, params: dict[str, Any]) -> None:
        w = _to_int(params.get("width"), 0)
        h = _to_int(params.get("height"), 0)
        strict_src = bool(params.get("strict_source_size", False))

        vaspect_dd = getattr(self, "video_aspect_dropdown", None)
        vw_tf = getattr(self, "vid_custom_w_tf", None)
        vh_tf = getattr(self, "vid_custom_h_tf", None)
        if vaspect_dd is not None:
            keys = _dropdown_option_keys(vaspect_dd)
            if strict_src and "match_source" in keys:
                vaspect_dd.value = "match_source"
                if vw_tf is not None:
                    vw_tf.visible = False
                if vh_tf is not None:
                    vh_tf.visible = False
            elif (w <= 0 or h <= 0) and "auto" in keys:
                vaspect_dd.value = "auto"
                if vw_tf is not None:
                    vw_tf.visible = False
                if vh_tf is not None:
                    vh_tf.visible = False
            elif w > 0 and h > 0:
                res_key = f"{w}x{h}"
                if res_key in keys:
                    vaspect_dd.value = res_key
                    if vw_tf is not None:
                        vw_tf.visible = False
                    if vh_tf is not None:
                        vh_tf.visible = False
                elif "custom" in keys:
                    vaspect_dd.value = "custom"
                    if vw_tf is not None:
                        vw_tf.value = str(w)
                        vw_tf.visible = True
                    if vh_tf is not None:
                        vh_tf.value = str(h)
                        vh_tf.visible = True

        dur = _to_float(params.get("duration_seconds"), 0.0)
        v_frames = _to_int(params.get("video_frames"), 0)
        vframes_dd = getattr(self, "video_frames_dropdown", None)
        vsec_tf = getattr(self, "video_custom_sec_tf", None)
        if vframes_dd is not None:
            d_keys = _dropdown_option_keys(vframes_dd)
            if dur <= 0 and v_frames <= 0 and "auto" in d_keys:
                vframes_dd.value = "auto"
                if vsec_tf is not None:
                    vsec_tf.visible = False
            elif dur > 0 or v_frames > 0:
                eff_sec = dur if dur > 0 else round(max(0.3, v_frames / 16.0), 1)
                d_key = f"{eff_sec:.1f}"
                if d_key in d_keys:
                    vframes_dd.value = d_key
                    if vsec_tf is not None:
                        vsec_tf.visible = False
                elif "custom" in d_keys:
                    vframes_dd.value = "custom"
                    if vsec_tf is not None:
                        vsec_tf.value = f"{eff_sec:g}"
                        vsec_tf.visible = True

        v_steps = _to_int(params.get("steps"), 0)
        vsteps_dd = getattr(self, "video_steps_dropdown", None)
        if v_steps > 0 and vsteps_dd is not None:
            vs_keys = _dropdown_option_keys(vsteps_dd)
            s_val = str(v_steps)
            if s_val in vs_keys:
                vsteps_dd.value = s_val
            else:
                best_k = min(
                    (k for k in vs_keys if k.isdigit()),
                    key=lambda k: abs(int(k) - v_steps),
                    default="",
                )
                if best_k:
                    vsteps_dd.value = best_k

        v_fmt = str(params.get("output_format") or "").strip().lower()
        vfmt_dd = getattr(self, "video_format_dropdown", None)
        if v_fmt and vfmt_dd is not None and v_fmt in _dropdown_option_keys(vfmt_dd):
            vfmt_dd.value = v_fmt
