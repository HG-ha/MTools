# -*- coding: utf-8 -*-
"""本地 AI 视图：会话持久化管理、欢迎引导页、多媒体气泡渲染与画廊灯箱预览。"""

from __future__ import annotations

from pathlib import Path
import asyncio
import shutil
import time
import webbrowser
from typing import Any, NamedTuple, Optional
import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.inline_media_player import (
    build_inline_audio_player,
    build_inline_video_player,
    stop_all_inline_media_players,
)
from components.media_previewer import (
    close_media_preview,
    open_image_preview,
    open_media_preview,
    open_svg_preview,
    open_video_preview,
    wrap_preview_trigger,
)
from components.surface import SurfaceContainer
from components.workspace_ui import (
    workspace_dialog,
    workspace_switch,
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from services.gguf_model_service import (
    GgufDownloadTask,
    GgufModelService,
    OFFICIAL_SEED_REPOS,
    _is_ple_or_ngram_gguf,
    evaluate_model_fit_detail,
    inspect_gguf_file,
    is_image_to_svg_model,
    resolve_model_io_modalities,
    resolve_model_reference_policy,
)
from services.local_ai_engine_service import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    LocalAiEngineService,
    _enrich_record_gguf_meta,
    format_ctx_label,
    format_max_tokens_label,
    parse_ctx_size_input,
    parse_max_tokens_input,
    format_web_search_prompt,
    probe_audio_duration_seconds,
    probe_media_dimensions,
    resolve_adaptive_media_dimensions,
    search_web_context,
)
from utils.lifecycle import close_dialog, is_control_mounted
from utils.tool_handoff import send_to_tool
from ._compat import save_file, reveal_in_file_manager
from .helpers import (
    CAPABILITY_META,
    _build_io_pills,
    STARTER_PROMPTS,
    _inspect_svg_preview_meta,
    _strip_svg_block_from_markdown,
    _friendly_model_name,
    _fmt_size,
)


class _BubbleKey(NamedTuple):
    message_id: int
    content: str
    queue: tuple
    image: str
    player: tuple
    dark: bool
    can_retry: bool
    files: tuple = ()


class LocalAiConversationBubblesMixin:
    """本地 AI 视图：会话持久化管理、欢迎引导页、多媒体气泡渲染与画廊灯箱预览。"""

    def _on_new_session(self, e=None) -> None:
        if self._is_generating:
            self._toast("请先等待当前回复完成")
            return
        cur = self._current_session()
        if not cur.get("messages"):
            return
        new_s = self._make_new_session_dict(model_id=self._selected_model_id)
        self._sessions.insert(0, new_s)
        self._current_session_id = new_s["id"]
        self.engine_service.save_sessions(self._sessions)
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _clear_all_sessions(self, *, delete_artifacts: bool = True) -> None:
        if self._is_generating:
            return
        old_sessions = list(self._sessions)
        gen_q = getattr(self, "gen_queue", None)
        if gen_q is not None:
            for s in old_sessions:
                sid_old = str(s.get("id") or "")
                if sid_old:
                    try:
                        gen_q.cancel_session_tasks(sid_old)
                    except Exception:
                        pass
        self._sessions = [self._make_new_session_dict(model_id=self._selected_model_id)]
        self._current_session_id = self._sessions[0]["id"]
        self.engine_service.cleanup_removed_sessions(old_sessions, self._sessions, delete_artifacts=delete_artifacts)
        self.engine_service.save_sessions(self._sessions)
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _on_clear_all_sessions(self, e=None) -> None:
        if self._is_generating:
            return
        if not any(s.get("messages") for s in self._sessions):
            return
        if not self._saved_page:
            self._clear_all_sessions(delete_artifacts=True)
            return
        media_files, _ = self.engine_service.list_session_managed_artifacts(self._sessions, [])
        total_bytes = sum(p.stat().st_size for p in media_files if p.is_file())
        del_chk = ft.Checkbox(
            label=f"同时删除对话生成的图片/视频/音频文件（共 {len(media_files)} 个，{_fmt_size(total_bytes)}）",
            value=True,
            visible=bool(media_files),
        )

        def _do_clear(_ev) -> None:
            close_dialog(self._saved_page, dlg)
            self._clear_all_sessions(delete_artifacts=bool(del_chk.value))
            self._toast("已清空历史对话与缓存")

        dlg = workspace_dialog(
            self._saved_page,
            title="清空全部对话",
            icon=ft.Icons.DELETE_SWEEP_OUTLINED,
            width=440,
            content=ft.Column(
                [
                    ft.Text("确定清空左侧全部历史对话记录与预览缓存吗？（上传的外部原图与原文档不受影响）", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    del_chk,
                ],
                spacing=8,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("确定清空", on_click=_do_clear),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _select_session(self, sid: str) -> None:
        if self._is_generating or sid == self._current_session_id:
            return
        self._current_session_id = sid
        self._sync_model_from_current_session()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()
        self._scroll_messages_to_bottom(animate=False, settle=True, force=True)

    # 每次保留半个窗口作为滚动锚点。窗口只影响视图，不修改 session 或模型上下文。
    _CHAT_WINDOW = 24
    _CHAT_SHIFT = 12

    async def _handle_chat_scroll(self, e) -> None:
        # Flet 事件默认会触发父控件更新。普通滚动只需要修改跟随状态。
        ft.context.disable_auto_update()
        self._on_messages_scroll(e)

    @staticmethod
    async def _remember_bubble_height(e) -> None:
        ft.context.disable_auto_update()
        e.control._chat_height = float(e.height)

    def _on_messages_scroll(self, e) -> None:
        if self._chat_moving:
            return
        try:
            pixels = float(getattr(e, "pixels", 0.0) or 0.0)
            max_ext = float(getattr(e, "max_scroll_extent", 0.0) or 0.0)
            delta = float(getattr(e, "scroll_delta", 0.0) or getattr(e, "overscroll", 0.0) or 0.0)
        except (TypeError, ValueError):
            return
        dist = max_ext - pixels
        prev_px = self._last_scroll_pixels
        # 节流后最后一个 UPDATE 可能仍离边界几像素，END 才到达边界且没有 scroll_delta。
        if not delta and getattr(e, "event_type", None) == ft.ScrollType.END:
            delta = pixels - prev_px
        self._last_scroll_pixels = pixels
        if dist <= 96.0 and self._chat_window_end is None:
            self._follow_chat_bottom = True
        elif (pixels < prev_px - 8.0 or delta < 0) and dist > 140.0:
            self._follow_chat_bottom = False
        if max_ext <= 0:
            return
        if self._chat_visible_start > 0 and pixels <= 1 and delta < 0:
            self._move_chat_window(-1, edge=True)
        elif self._chat_window_end is not None and dist <= 1 and delta > 0:
            self._move_chat_window(1, edge=True)

    def _move_chat_window(self, direction: int, *, edge: bool = False) -> None:
        """上翻、下翻或回到最新。滚到边缘时保持重叠部分在视口中的位置。"""
        session = self._current_session()
        if self._chat_moving or session["id"] != self._chat_window_sid:
            return
        total = len(session["messages"])
        start, end = self._chat_visible_start, self._chat_visible_end
        target = total if direction == 0 else min(total, max(self._CHAT_WINDOW, end + direction * self._CHAT_SHIFT))
        if target == end and direction:
            return
        anchor = None
        offset = 0 if direction < 0 else -1
        if edge and direction < 0:
            # 向前插入的旧消息还没布局，直接定位到原来的第一条。
            anchor = self._chat_rows[start][1].key
        elif edge and direction > 0:
            # 向后移动时按实际移出高度修正偏移，不能假定每条气泡等高。
            removed = range(start, target - self._CHAT_WINDOW)
            heights = [getattr(self._chat_rows[i][1], "_chat_height", None) for i in removed]
            if all(h is not None for h in heights):
                offset = max(0.0, self._last_scroll_pixels - sum(h + self.messages_col.spacing for h in heights))
            else:
                anchor = self._chat_rows[end - 1][1].key

        self._chat_window_end = target if target < total else None
        self._follow_chat_bottom = target == total and not edge
        self._chat_scroll_epoch += 1
        self._chat_moving = True
        self._render_current_conversation()
        self._safe_update_many([self._chat_nav, self.messages_col])
        try:
            self._saved_page.run_task(self._restore_chat_position, self._chat_scroll_epoch, anchor, offset)
        except Exception:
            self._chat_moving = False

    async def _restore_chat_position(self, epoch: int, anchor, offset: float) -> None:
        try:
            # 等窗口补丁完成布局，再按新布局定位。切会话或发送消息后旧回调失效。
            await asyncio.sleep(0.025)
            if epoch != self._chat_scroll_epoch or not self.messages_col.visible:
                return
            if anchor is not None:
                await self.messages_col.scroll_to(scroll_key=anchor, duration=0)
            else:
                await self.messages_col.scroll_to(offset=offset, duration=0)
            await asyncio.sleep(0.06)
        except Exception:
            pass
        finally:
            if epoch == self._chat_scroll_epoch:
                self._chat_moving = False

    async def _async_scroll_messages_to_bottom(self, duration: int = 120, settle: bool = False, epoch: int = -1) -> None:
        def allowed() -> bool:
            return (
                (epoch < 0 or epoch == self._chat_scroll_epoch)
                and self._follow_chat_bottom and self._chat_window_end is None
                and self.messages_col.visible
            )
        try:
            if not allowed():
                return
            await self.messages_col.scroll_to(offset=-1, duration=duration)
            if settle:
                await asyncio.sleep(0.05)
                if allowed():
                    await self.messages_col.scroll_to(offset=-1, duration=0)
        except Exception:
            pass

    def _scroll_messages_to_bottom(
        self,
        *,
        animate: bool = True,
        settle: bool = False,
        force: bool = False,
        throttle_s: float = 0.0,
    ) -> None:
        if force:
            self._follow_chat_bottom = True
        if not self._follow_chat_bottom or self._chat_window_end is not None or self._chat_moving:
            return
        if not getattr(self.messages_col, "visible", False):
            return
        now = time.monotonic()
        if throttle_s > 0 and not force:
            if (now - float(getattr(self, "_last_auto_scroll_ts", 0.0) or 0.0)) < throttle_s:
                return
        self._last_auto_scroll_ts = now
        page = getattr(self, "_saved_page", None)
        run_task = getattr(page, "run_task", None) if page is not None else None
        if callable(run_task):
            try:
                run_task(self._async_scroll_messages_to_bottom, 120 if animate else 0, settle, self._chat_scroll_epoch)
            except Exception:
                pass

    def _delete_session(self, sid: str, *, delete_artifacts: bool = True) -> None:
        if self._is_generating:
            return
        gen_q = getattr(self, "gen_queue", None)
        if gen_q is not None and sid:
            try:
                gen_q.cancel_session_tasks(sid)
            except Exception:
                pass
        removed = [s for s in self._sessions if s["id"] == sid]
        self._sessions = [s for s in self._sessions if s["id"] != sid]
        if not self._sessions:
            self._sessions = [self._make_new_session_dict(model_id=self._selected_model_id)]
        if self._current_session_id == sid:
            self._current_session_id = self._sessions[0]["id"]
            self._sync_model_from_current_session()
        if removed:
            self.engine_service.cleanup_removed_sessions(removed, self._sessions, delete_artifacts=delete_artifacts)
        self.engine_service.save_sessions(self._sessions)
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _on_click_delete_session(self, sid: str) -> None:
        if self._is_generating:
            return
        removed = [s for s in self._sessions if s["id"] == sid]
        remaining = [s for s in self._sessions if s["id"] != sid]
        media_files, _ = self.engine_service.list_session_managed_artifacts(removed, remaining)
        # 纯文字对话无本地生成媒体文件时，直接秒删无弹窗打扰
        if not media_files or not self._saved_page:
            self._delete_session(sid, delete_artifacts=True)
            return
        total_bytes = sum(p.stat().st_size for p in media_files if p.is_file())
        del_chk = ft.Checkbox(
            label=f"同时删除该对话生成的图片/视频/音频文件（共 {len(media_files)} 个，{_fmt_size(total_bytes)}）",
            value=True,
        )

        def _do_del(_ev) -> None:
            close_dialog(self._saved_page, dlg)
            self._delete_session(sid, delete_artifacts=bool(del_chk.value))

        dlg = workspace_dialog(
            self._saved_page,
            title="删除对话与生成文件",
            icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
            width=440,
            content=ft.Column(
                [
                    ft.Text("该对话包含本地生成的媒体作品，预览缩略图缓存将自动清理。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    del_chk,
                ],
                spacing=8,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("确定删除", on_click=_do_del),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _refresh_session_list(self) -> None:
        rows: list[ft.Control] = []
        for s in self._sessions:
            sid = s["id"]
            is_cur = sid == self._current_session_id
            msg_cnt = len(s.get("messages") or [])
            rows.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Row(
                        controls=[
                            ft.Icon(
                                ft.Icons.CHAT_BUBBLE_ROUNDED if is_cur else ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                                size=13.5,
                                color=ft.Colors.PRIMARY if is_cur else ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Text(
                                s.get("title") or "新对话",
                                size=12,
                                weight=ft.FontWeight.W_600 if is_cur else ft.FontWeight.W_400,
                                color=ft.Colors.ON_SURFACE,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                            ),
                            *(
                                [
                                    ft.Text(
                                        str(msg_cnt),
                                        size=10,
                                        color=ft.Colors.PRIMARY if is_cur else ft.Colors.ON_SURFACE_VARIANT,
                                    )
                                ]
                                if msg_cnt > 0
                                else []
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE_ROUNDED,
                                icon_size=13,
                                width=22,
                                height=22,
                                padding=0,
                                tooltip="删除对话",
                                on_click=lambda _, target_id=sid: self._on_click_delete_session(target_id),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=(
                        ft.Colors.with_opacity(0.16, ft.Colors.PRIMARY)
                        if is_cur
                        else ft.Colors.SURFACE_CONTAINER_LOW
                    ),
                    border=ft.Border.all(
                        1,
                        ft.Colors.with_opacity(0.42, ft.Colors.PRIMARY)
                        if is_cur
                        else ft.Colors.with_opacity(0.55, ft.Colors.OUTLINE_VARIANT),
                    ),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                    ink=True,
                    on_click=lambda _, target_id=sid: self._select_session(target_id),
                )
            )
        self.session_list_col.controls = rows

    def _render_current_conversation(self, *, latest: bool = False) -> None:
        session = self._current_session()
        msgs = session.get("messages") or []
        total = len(msgs)
        changed = self._chat_window_sid != session["id"]
        if changed or latest:
            self._chat_window_sid = session["id"]
            self._chat_window_end = None
            self._chat_scroll_epoch += 1
            self._chat_moving = False
            self._follow_chat_bottom = True
            self._last_scroll_pixels = 0.0
        elif (not self._chat_moving and not self._follow_chat_bottom and self._chat_window_end is None
              and total > self._chat_visible_end >= self._CHAT_WINDOW):
            # 用户在阅读上方内容时完成回复，暂时不从视口顶部移除旧消息。
            self._chat_window_end = self._chat_visible_end
        if self._chat_window_end is not None and self._chat_window_end >= total:
            self._chat_window_end = None
        end = self._chat_window_end if self._chat_window_end is not None else total
        start = max(0, end - self._CHAT_WINDOW)
        self._chat_visible_start, self._chat_visible_end = start, end

        live = self._active_live_state
        live_here = self._is_generating and live and live.get("session_id") == session["id"] and end == total
        live_card = live.get("card") if live_here else None
        dark = self._is_dark_mode()
        # 常规消息写入后保持不变，队列占位及空答重试按钮会原地变更。
        visible = msgs[start:end]
        def _bubble_file_flags(m: dict[str, Any]) -> tuple:
            ip = str(m.get("image_path") or "")
            vp = str(m.get("video_path") or "")
            ap = str(m.get("audio_path") or "")
            sp = str(m.get("svg_path") or "")
            v_thumb = False
            if vp and Path(vp).is_file():
                vp_obj = Path(vp)
                v_thumb = (
                    vp_obj.with_name(f"{vp_obj.name}.preview.png").is_file()
                    or vp_obj.with_suffix(".preview.png").is_file()
                )
            return (
                bool(ip and Path(ip).is_file()),
                bool(vp and Path(vp).is_file()),
                bool(ap and Path(ap).is_file()),
                bool(sp and Path(sp).is_file()),
                bool(m.get("svg_deleted")),
                v_thumb,
            )

        keys = [
            _BubbleKey(
                id(m), m.get("content", ""), (m.get("queue_state"), m.get("queue_error"), m.get("metrics")),
                m.get("image_path", ""), (m.get("video_path"), m.get("audio_path")), dark,
                bool(m.get("thinking") and not m.get("content") and m is msgs[-1] and not self._is_generating
                     and self._active_capability() in ("chat", "vision")),
                _bubble_file_flags(m),
            )
            for m in visible
        ]
        sig = (session["id"], start, end, total, id(live_card), self._selected_model_id, dark, keys)
        if not changed and sig == self._conv_render_sig:
            return

        self._chat_nav.visible = total > self._CHAT_WINDOW
        self._chat_previous.disabled = start == 0
        self._chat_next.disabled = end == total
        self._chat_range.value = f"{start + 1}–{end} / {total}"

        keep = {}
        if not changed and self._conv_render_sig is not None:
            for i, key in enumerate(keys, start):
                old = self._chat_rows.get(i)
                if old and old[0] == key:
                    keep[i] = old
        # 播放器由全局媒体管理器持有。仅在有播放器移出窗口时释放，并重建仍可见的播放器。
        if changed or any(i not in keep and any(key.player) for i, (key, _) in self._chat_rows.items()):
            stop_all_inline_media_players()
            keep = {i: row for i, row in keep.items() if not any(row[0].player)}

        queue_ids = {msgs[i].get("queue_task_id") for i in keep}
        for tid in list(self._gen_queue_bubble_refs):
            if tid not in queue_ids:
                self._gen_queue_bubble_refs.pop(tid, None)
                self._gen_queue_last_bubble_sig.pop(tid, None)

        self._chat_rows = keep
        self.messages_col.visible = bool(visible or live_card)
        self.welcome_box.visible = not self.messages_col.visible
        if self.welcome_box.visible:
            self.messages_col.controls = []
            self.welcome_box.content = self._build_welcome_content()
        else:
            bubbles = []
            for i, key in enumerate(keys, start):
                if i not in keep:
                    bubble = self._build_message_bubble(msgs[i])
                    bubble.key = ft.ScrollKey(f"chat-{session['id']}-{i}")
                    bubble.on_size_change = self._remember_bubble_height
                    keep[i] = (key, bubble)
                bubbles.append(keep[i][1])
            if live_card is not None:
                bubbles.append(live_card)
            self.messages_col.controls = bubbles
        self._conv_render_sig = sig

    def _build_welcome_content(self) -> ft.Control:
        rec = self._active_model_record()
        if rec is None:
            return ft.Column(
                controls=[
                    ft.Container(
                        content=ft.Icon(ft.Icons.AUTO_AWESOME_ROUNDED, size=28, color=ft.Colors.PRIMARY),
                        width=56,
                        height=56,
                        border_radius=16,
                        bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.24, ft.Colors.PRIMARY)),
                        alignment=ft.Alignment.CENTER,
                    ),
                    ft.Text("本地 AI 助手", size=16.5, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER),
                    ft.Text(
                        "离线私密运行 · 支持文字对话、看图识字、绘画与音视频创作",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            ft.FilledButton(
                                "去模型广场挑选模型",
                                icon=ft.Icons.STOREFRONT_OUTLINED,
                                height=36,
                                on_click=lambda e: self._switch_to_mode("market"),
                            ),
                            ft.OutlinedButton(
                                "导入本地模型文件",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                height=36,
                                on_click=self._on_import_local_gguf,
                            ),
                        ],
                        spacing=10,
                        run_spacing=6,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                spacing=12,
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )

        io_spec = resolve_model_io_modalities(rec)
        cap = str(io_spec.get("capability") or rec.get("capability") or "chat")
        is_img2svg = is_image_to_svg_model(rec)
        _, _, cap_icon = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        starters = STARTER_PROMPTS.get(cap, STARTER_PROMPTS["chat"])
        clean_name = _friendly_model_name(str(rec.get("title") or ""))

        if is_img2svg:
            scene_hints = [
                ("图标与 Logo 矢量化", "上传 PNG/JPG 图标或标志，精准还原清晰可无限缩放的矢量路径（建议 T=0）"),
                ("图表 / 架构图 / 线稿", "将截图中的流程图、几何草图与文字标签重绘为可编辑的 SVG 图层"),
                ("插画与照片转矢量", "将彩色扁平插画或风景照片转为多层矢量色块，复杂场景可调高重绘温度"),
            ]
            hint_cards = [
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        [
                            ft.Text(title, size=12, weight=ft.FontWeight.W_600),
                            ft.Text(desc, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    width=215,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    ink=True,
                    on_click=self._on_pick_images,
                )
                for title, desc in scene_hints
            ]
            return ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Icon(cap_icon, size=21, color=ft.Colors.PRIMARY),
                            ft.Text(clean_name, size=16, weight=ft.FontWeight.W_600),
                            *_build_io_pills(rec),
                        ],
                        spacing=8,
                        tight=True,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "上传或直接拖入一张图片，离线重绘为可编辑的 SVG 矢量图（该模型仅接收图片输入）",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.FilledButton(
                        "上传图片开始矢量化",
                        icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                        on_click=self._on_pick_images,
                    ),
                    ft.Row(
                        controls=hint_cards,
                        spacing=8,
                        run_spacing=8,
                        wrap=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                spacing=12,
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )

        starter_cards: list[ft.Control] = []
        for title, prompt_txt in starters:
            starter_cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(
                        [
                            ft.Text(title, size=12, weight=ft.FontWeight.W_600),
                            ft.Text(prompt_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    width=210,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    ink=True,
                    on_click=lambda _, p=prompt_txt: self._fill_and_focus_prompt(p),
                )
            )

        return ft.Column(
            controls=[
                ft.Row(
                    [
                        ft.Icon(cap_icon, size=21, color=ft.Colors.PRIMARY),
                        ft.Text(clean_name, size=16, weight=ft.FontWeight.W_600),
                        *_build_io_pills(rec),
                    ],
                    spacing=8,
                    tight=True,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    "点击下方常用示例快速开始，或直接在底部输入框提问",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Row(
                    controls=starter_cards,
                    spacing=8,
                    run_spacing=8,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            ],
            spacing=12,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _fill_and_focus_prompt(self, prompt_txt: str) -> None:
        self.prompt_input.value = prompt_txt
        self._safe_update()

    def _collect_session_media_gallery(self) -> list[dict[str, Any]]:
        """收集当前会话中所有可预览的图片与 SVG 矢量图，供软件内灯箱多图翻页。"""
        gallery: list[dict[str, Any]] = []
        session = self._current_session()
        for m in session.get("messages") or []:
            if m.get("role") == "user":
                _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
                for ip in m.get("images") or []:
                    if ip and Path(str(ip)).is_file() and Path(str(ip)).suffix.lower() not in _v_exts:
                        gallery.append({
                            "src": str(ip),
                            "path": str(ip),
                            "title": Path(str(ip)).name,
                            "is_svg": str(ip).lower().endswith(".svg"),
                            "svg_code": "",
                            "kind": "upload",
                        })
                ref_list = list(m.get("ref_images") or [])
                init_p = str(m.get("init_image") or "")
                if init_p and init_p not in ref_list:
                    ref_list.insert(0, init_p)
                for r_ip in ref_list:
                    if r_ip and Path(str(r_ip)).is_file():
                        gallery.append({
                            "src": str(r_ip),
                            "path": str(r_ip),
                            "title": f"参考图 · {Path(str(r_ip)).name}",
                            "is_svg": str(r_ip).lower().endswith(".svg"),
                            "svg_code": "",
                            "kind": "init",
                        })
                end_p = str(m.get("end_image") or "")
                if end_p and Path(end_p).is_file():
                    gallery.append({
                        "src": end_p,
                        "path": end_p,
                        "title": f"尾帧图 · {Path(end_p).name}",
                        "is_svg": end_p.lower().endswith(".svg"),
                        "svg_code": "",
                        "kind": "end",
                    })
            else:
                gen_img = str(m.get("image_path") or "")
                if gen_img and Path(gen_img).is_file():
                    gallery.append({
                        "src": gen_img,
                        "path": gen_img,
                        "title": Path(gen_img).name,
                        "subtitle": str(m.get("meta") or ""),
                        "is_svg": False,
                        "svg_code": "",
                        "kind": "generated_image",
                    })
                svg_code = str(m.get("svg_code") or "")
                if svg_code and not m.get("svg_deleted"):
                    svg_p = str(m.get("svg_path") or "")
                    preview_src: Any = svg_p if (svg_p and Path(svg_p).is_file()) else svg_code.encode("utf-8")
                    gallery.append({
                        "src": preview_src,
                        "path": svg_p if (svg_p and Path(svg_p).is_file()) else "",
                        "title": Path(svg_p).name if (svg_p and Path(svg_p).is_file()) else "SVG 矢量图",
                        "subtitle": _inspect_svg_preview_meta(svg_code),
                        "is_svg": True,
                        "svg_code": svg_code,
                        "kind": "generated_svg",
                    })
        return gallery

    def _build_lightbox_actions_for_item(self, item: dict[str, Any]) -> list[ft.Control]:
        """根据灯箱当前展示的媒体项动态构建底部操作按钮。"""
        if item.get("is_svg") and item.get("svg_code"):
            svg_code = str(item["svg_code"])
            svg_p = str(item.get("path") or "")
            btns: list[ft.Control] = [
                ft.FilledTonalButton(
                    "保存 SVG",
                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._save_svg_as, s),
                ),
                ft.OutlinedButton(
                    "复制源码",
                    icon=ft.Icons.CONTENT_COPY_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._copy_text, s),
                ),
            ]
            if svg_p and Path(svg_p).is_file():
                btns.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, p=svg_p: reveal_in_file_manager(p),
                    )
                )
            btns.append(
                ft.OutlinedButton(
                    "编辑与压缩",
                    icon=ft.Icons.POLYLINE_OUTLINED,
                    on_click=lambda _, s=svg_code: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "others.svg_tool", text=s)),
                )
            )
            return btns

        p_str = str(item.get("path") or "")
        if not (p_str and Path(p_str).is_file()):
            return []
        btns = [
            ft.FilledTonalButton(
                "作为参考图",
                icon=ft.Icons.BRUSH_OUTLINED,
                on_click=lambda _, p=p_str: self._apply_annotated_image_as_reference(Path(p)),
            ),
            ft.FilledTonalButton(
                "保存图片",
                icon=ft.Icons.SAVE_ALT_ROUNDED,
                on_click=lambda _, p=p_str: self._saved_page.run_task(self._save_generated_image_as, p),
            ),
            ft.OutlinedButton(
                "打开位置",
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                on_click=lambda _, p=p_str: reveal_in_file_manager(p),
            ),
            ft.OutlinedButton(
                "高清放大",
                icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                on_click=lambda _, p=p_str: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "image.enhance", files=[Path(p)])),
            ),
            ft.OutlinedButton(
                "一键抠图",
                icon=ft.Icons.CONTENT_CUT_ROUNDED,
                on_click=lambda _, p=p_str: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "image.background", files=[Path(p)])),
            ),
        ]
        return btns

    def _open_session_image_preview(
        self,
        *,
        path: str = "",
        svg_code: str = "",
        title: str = "",
        start_in_edit_mode: bool = False,
    ) -> None:
        gallery = self._collect_session_media_gallery()
        idx = 0
        matched = False
        for i, item in enumerate(gallery):
            if svg_code and item.get("is_svg") and item.get("svg_code") == svg_code:
                idx = i
                matched = True
                break
            if path and item.get("path") == path:
                idx = i
                matched = True
                break
        annot_dir = self._annotated_refs_dir()
        if matched and gallery:
            cur = gallery[idx]
            open_image_preview(
                self._saved_page,
                cur["src"],
                title=cur["title"],
                subtitle=cur.get("subtitle", ""),
                is_svg=bool(cur.get("is_svg")),
                svg_code=str(cur.get("svg_code") or ""),
                bg_mode="light" if cur.get("is_svg") else "dark",
                gallery=gallery,
                initial_index=idx,
                actions_builder=self._build_lightbox_actions_for_item,
                start_in_edit_mode=start_in_edit_mode,
                on_save_edited=self._apply_annotated_image_as_reference,
                apply_button_label="作为参考图",
                edited_output_dir=annot_dir,
            )
            return
        if svg_code:
            open_svg_preview(
                self._saved_page,
                svg_code,
                svg_path=path,
                title=title or "SVG 矢量预览",
                actions_builder=self._build_lightbox_actions_for_item,
            )
        elif path:
            open_image_preview(
                self._saved_page,
                path,
                title=title or Path(path).name,
                actions_builder=self._build_lightbox_actions_for_item,
                start_in_edit_mode=start_in_edit_mode,
                on_save_edited=self._apply_annotated_image_as_reference,
                apply_button_label="作为参考图",
                edited_output_dir=annot_dir,
            )

    def _open_video_preview(self, video_path: str) -> None:
        open_video_preview(
            self._saved_page,
            video_path,
            title=Path(video_path).name,
            on_open_external=lambda p=video_path: LocalAiEngineService.play_local_media(p),
            actions=[
                ft.OutlinedButton(
                    "打开位置",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda _, p=video_path: reveal_in_file_manager(p),
                ),
                ft.OutlinedButton(
                    "视频插帧",
                    icon=ft.Icons.VIDEO_SETTINGS_OUTLINED,
                    on_click=lambda _, p=video_path: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "video.interpolation", files=[Path(p)])),
                ),
                ft.OutlinedButton(
                    "视频增强",
                    icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                    on_click=lambda _, p=video_path: (close_media_preview(self._saved_page), send_to_tool(self._saved_page, "video.enhance", files=[Path(p)])),
                ),
            ],
        )

    def _build_message_bubble(self, msg: dict[str, Any]) -> ft.Control:
        role = msg.get("role", "user")
        if role == "user":
            items: list[ft.Control] = []
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            all_u_media = [p for p in (msg.get("images") or []) if Path(p).is_file()]
            u_vids = [p for p in all_u_media if Path(p).suffix.lower() in _v_exts]
            imgs = [p for p in all_u_media if Path(p).suffix.lower() not in _v_exts]
            if imgs:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=ft.Image(src=ip, width=88, height=88, fit=ft.BoxFit.COVER, border_radius=6),
                                border_radius=6,
                                ink=True,
                                tooltip="点击查看大图",
                                on_click=lambda _, p=ip: self._open_session_image_preview(path=p),
                            )
                            for ip in imgs
                        ],
                        spacing=6,
                        wrap=True,
                    )
                )
            if u_vids:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=status_pill(f"视频: {Path(vp).name}", tone="info"),
                                ink=True,
                                border_radius=12,
                                tooltip="点击在软件内预览视频",
                                on_click=lambda _, p=vp: self._open_video_preview(p),
                            )
                            for vp in u_vids
                        ],
                        spacing=4,
                        wrap=True,
                    )
                )
            u_auds = msg.get("audios") or []
            if u_auds:
                items.append(
                    ft.Row(
                        [status_pill(f"语音: {Path(ap).name}", tone="info") for ap in u_auds],
                        spacing=4,
                        wrap=True,
                    )
                )
            docs = msg.get("docs") or []
            if docs:
                items.append(
                    ft.Row(
                        [status_pill(Path(dp).name, tone="neutral") for dp in docs],
                        spacing=4,
                        wrap=True,
                    )
                )
            ref_list = [p for p in (msg.get("ref_images") or []) if p and Path(p).is_file()]
            if not ref_list and msg.get("init_image") and Path(msg["init_image"]).is_file():
                ref_list = [str(msg["init_image"])]
            end_img_p = str(msg.get("end_image") or "")
            has_end_f = bool(end_img_p and Path(end_img_p).is_file())
            if ref_list or has_end_f:
                ref_ctrls: list[ft.Control] = []
                for r_i, rp in enumerate(ref_list):
                    ref_ctrls.append(
                        ft.Container(
                            content=ft.Image(src=rp, width=68, height=68, fit=ft.BoxFit.COVER, border_radius=6),
                            border_radius=6,
                            ink=True,
                            tooltip="点击查看参考图大图",
                            on_click=lambda _, p=rp: self._open_session_image_preview(path=p),
                        )
                    )
                if has_end_f:
                    ref_ctrls.append(status_pill("首帧 → 尾帧" if ref_list else "尾帧图", tone="warn"))
                    ref_ctrls.append(
                        ft.Container(
                            content=ft.Image(src=end_img_p, width=68, height=68, fit=ft.BoxFit.COVER, border_radius=6),
                            border_radius=6,
                            ink=True,
                            tooltip="点击查看尾帧图大图",
                            on_click=lambda _, p=end_img_p: self._open_session_image_preview(path=p),
                        )
                    )
                else:
                    ref_ctrls.append(status_pill(f"参考图 ×{len(ref_list)}" if len(ref_list) > 1 else "参考图", tone="warn"))
                items.append(ft.Row(ref_ctrls, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER))
            ref_vids = [p for p in (msg.get("ref_videos") or []) if p]
            if ref_vids:
                items.append(
                    ft.Row(
                        [
                            ft.Container(
                                content=status_pill(f"参考视频: {Path(vp).name}", tone="warn"),
                                ink=Path(vp).is_file(),
                                border_radius=12,
                                tooltip="点击在软件内预览参考视频" if Path(vp).is_file() else None,
                                on_click=(lambda _, p=vp: self._open_video_preview(p)) if Path(vp).is_file() else None,
                            )
                            for vp in ref_vids
                        ],
                        spacing=4,
                        wrap=True,
                    )
                )
            ref_auds = list(msg.get("ref_audios") or [])
            if msg.get("speaker_audio"):
                ref_auds.append(str(msg["speaker_audio"]))
            if ref_auds:
                items.append(
                    ft.Row(
                        [status_pill(f"参考音频: {Path(ap).name}", tone="ok") for ap in ref_auds],
                        spacing=4,
                        wrap=True,
                    )
                )
            if msg.get("content"):
                items.append(ft.Text(str(msg["content"]), size=13, selectable=True, color=ft.Colors.ON_PRIMARY_CONTAINER))

            return ft.Container(
                content=ft.Container(
                    content=ft.Column(items, spacing=6, tight=True),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER,
                    border_radius=ft.BorderRadius.only(top_left=12, top_right=4, bottom_left=12, bottom_right=12),
                    padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                ),
                alignment=ft.Alignment.CENTER_RIGHT,
                padding=ft.Padding.only(left=48),
            )

        # AI 回复气泡（按实际消息内容自适应宽度，底部单行持久展示吐字速度与耗时）
        body_items: list[ft.Control] = []
        clean_model = _friendly_model_name(str(msg.get("model") or "AI 助手"))
        header_row = ft.Row(
            controls=[
                ft.Icon(ft.Icons.AUTO_AWESOME, size=14, color=ft.Colors.PRIMARY),
                ft.Text(clean_model, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        body_items.append(header_row)

        web_sources = list(msg.get("sources") or [])
        if web_sources:
            query = str(msg.get("web_query") or "").strip()
            caption = f"{len(web_sources)} 个来源" + (f" · {query[:32]}{'…' if len(query) > 32 else ''}" if query else "")
            src_links = [
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(
                                f"[{i}] {s.get('title', '网页来源')}",
                                size=11,
                                color=ft.Colors.PRIMARY,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                expand=True,
                                expand_loose=True,
                            ),
                            ft.Icon(ft.Icons.OPEN_IN_NEW_ROUNDED, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=6, vertical=3),
                    border_radius=5,
                    ink=True,
                    on_click=lambda _, u=s.get("url", ""): webbrowser.open(u) if str(u or "").startswith(("http://", "https://")) else None,
                )
                for i, s in enumerate(web_sources, start=1)
            ]
            sources_body = ft.Column(src_links, spacing=2, tight=True, visible=bool(msg.get("_sources_open", False)))

            def _toggle_sources(_e, box=sources_body, m=msg) -> None:
                box.visible = not box.visible
                m["_sources_open"] = box.visible
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        SurfaceContainer(
                            surface_role="card",
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.LANGUAGE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text(caption, size=11, color=ft.Colors.PRIMARY, tooltip=query or None,
                                            expand=True, expand_loose=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_sources,
                        ),
                        sources_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        thinking_txt = msg.get("thinking") or ""
        if thinking_txt:
            def _thought_text() -> ft.Text:
                return ft.Text(str(thinking_txt).strip(), size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)

            think_body = ft.Container(
                content=_thought_text() if msg.get("_think_open") else None,
                border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
                padding=ft.Padding.only(left=10, top=4, bottom=4),
                visible=bool(msg.get("_think_open", False)),
            )

            def _toggle_think(_e, box=think_body, m=msg) -> None:
                box.visible = not box.visible
                m["_think_open"] = box.visible
                box.content = _thought_text() if box.visible else None
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        SurfaceContainer(
                            surface_role="card",
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.PSYCHOLOGY_OUTLINED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text("思考过程", size=11, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_think,
                        ),
                        think_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        agent_steps = list(msg.get("agent_steps") or [])
        if agent_steps:
            step_rows: list[ft.Control] = [self._build_agent_step_row(st) for st in agent_steps]
            report = msg.get("agent_report") or {}
            if report.get("plan"):
                step_rows.insert(0, self._build_agent_plan(report["plan"]))
            summary = [f"工具记录 {len(agent_steps)} 步"]
            for key, title in (("verified_files", "个文件已核验"), ("failed", "步失败"), ("denied", "步未授权"), ("skipped", "步跳过")):
                if report.get(key):
                    summary.append(f"{report[key]} {title}")
            steps_body = ft.Container(
                content=ft.Column(step_rows, spacing=3, tight=True),
                border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
                padding=ft.Padding.only(left=10, top=4, bottom=4),
                visible=bool(msg.get("_steps_open", False)),
            )

            def _toggle_steps(_e, box=steps_body, m=msg) -> None:
                box.visible = not box.visible
                m["_steps_open"] = box.visible
                self._safe_update(box)

            body_items.append(
                ft.Column(
                    [
                        SurfaceContainer(
                            surface_role="card",
                            content=ft.Row(
                                [
                                    ft.Icon(ft.Icons.CONSTRUCTION_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                    ft.Text(" · ".join(summary), size=11, color=ft.Colors.PRIMARY),
                                    ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                ],
                                spacing=5,
                                tight=True,
                            ),
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
                            border_radius=6,
                            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                            ink=True,
                            on_click=_toggle_steps,
                        ),
                        steps_body,
                    ],
                    spacing=4,
                    tight=True,
                )
            )

        svg_code = str(msg.get("svg_code") or "")
        ans_txt = str(msg.get("content") or "")
        display_ans_txt = _strip_svg_block_from_markdown(ans_txt, svg_code) if svg_code else ans_txt
        hit_limit = msg.get("finish_reason") == "length"
        if thinking_txt and not ans_txt.strip() and not svg_code:
            note = "思考用完了可用长度，未生成正文。" if hit_limit else "模型只返回了思考过程，没有生成正文。"
            body_items.append(ft.Text(note, size=13))
            history = self._current_session().get("messages") or []
            if (not self._is_generating and len(history) >= 2 and history[-1] is msg
                    and history[-2].get("role") == "user" and self._active_capability() in ("chat", "vision")):
                body_items.append(ft.OutlinedButton(
                    "跳过思考重新回答", icon=ft.Icons.REFRESH_ROUNDED,
                    on_click=lambda _: self._on_send_click(retry_msg=msg),
                ))
        elif hit_limit and display_ans_txt and not msg.get("svg_truncated"):
            body_items.append(ft.Text("已达输出或上下文上限，以下回复可能不完整。", size=12, color=ft.Colors.TERTIARY))
        if display_ans_txt:
            def _on_tap_md_link(ev) -> None:
                url = str(getattr(ev, "data", "") or "").strip()
                if url.startswith(("http://", "https://")):
                    webbrowser.open(url)

            body_items.append(
                ft.Markdown(
                    display_ans_txt,
                    selectable=True,
                    auto_follow_links=False,
                    on_tap_link=_on_tap_md_link,
                    extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
                    code_theme=ft.MarkdownCodeTheme.ATOM_ONE_DARK if self._is_dark_mode() else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT,
                )
            )
        if msg.get("svg_truncated") and not svg_code:
            body_items.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.TERTIARY),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=ft.Colors.TERTIARY),
                            ft.Text(
                                "本次生成的 SVG 未完整闭合 </svg>（可能达到输出长度上限或提前停止），请确认左下角输出长度为「不限」后重试。",
                                size=11,
                                color=ft.Colors.ON_SURFACE,
                                expand=True,
                                expand_loose=True,
                            ),
                        ],
                        spacing=6,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

        gen_img = str(msg.get("image_path") or "")
        gen_vid_check = str(msg.get("video_path") or "")
        if (
            msg.get("queue_task_id")
            and not (gen_img and Path(gen_img).is_file())
            and not (gen_vid_check and Path(gen_vid_check).is_file())
        ):
            body_items.append(self._build_queue_status_bubble(msg))
        elif (
            not msg.get("queue_task_id")
            and ((gen_img and not Path(gen_img).is_file()) or (gen_vid_check and not Path(gen_vid_check).is_file()))
        ):
            missing_name = Path(gen_img or gen_vid_check).name
            body_items.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(f"媒体文件已不存在或被移动：{missing_name}", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                )
            )
        if gen_img and Path(gen_img).is_file():
            body_items.append(
                ft.Column(
                    controls=[
                        wrap_preview_trigger(
                            ft.Image(src=gen_img, height=290, fit=ft.BoxFit.CONTAIN, border_radius=8),
                            on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p),
                            badge_text="查看大图",
                            tooltip="点击在软件内全屏查看大图（支持滚轮缩放、旋转与画布切换）",
                        ),
                        ft.Row(
                            controls=[
                                ft.FilledTonalButton(
                                    "大图预览",
                                    icon=ft.Icons.ZOOM_IN_ROUNDED,
                                    on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p),
                                ),
                                ft.FilledTonalButton(
                                    "圈选标注",
                                    icon=ft.Icons.DRAW_OUTLINED,
                                    on_click=lambda _, p=gen_img: self._open_session_image_preview(path=p, start_in_edit_mode=True),
                                ),
                                ft.FilledTonalButton(
                                    "保存图片",
                                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                                    on_click=lambda _, p=gen_img: self._saved_page.run_task(self._save_generated_image_as, p),
                                ),
                                ft.OutlinedButton(
                                    "打开位置",
                                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                    on_click=lambda _, p=gen_img: reveal_in_file_manager(p),
                                ),
                                ft.OutlinedButton(
                                    "高清放大",
                                    icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                                    on_click=lambda _, p=gen_img: send_to_tool(self._saved_page, "image.enhance", files=[Path(p)]),
                                ),
                                ft.OutlinedButton(
                                    "一键抠图",
                                    icon=ft.Icons.CONTENT_CUT_ROUNDED,
                                    on_click=lambda _, p=gen_img: send_to_tool(self._saved_page, "image.background", files=[Path(p)]),
                                ),
                            ],
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                )
            )

        gen_vid = str(msg.get("video_path") or "")
        if gen_vid and Path(gen_vid).is_file():
            vid_p = Path(gen_vid)
            preview_img_src = ""
            if vid_p.suffix.lower() in (".webp", ".gif", ".png", ".jpg"):
                preview_img_src = str(vid_p)
            else:
                new_thumb = vid_p.with_name(f"{vid_p.name}.preview.png")
                legacy_thumb = vid_p.with_suffix(".preview.png")
                if new_thumb.is_file():
                    preview_img_src = str(new_thumb)
                elif legacy_thumb.is_file():
                    preview_img_src = str(legacy_thumb)
                else:
                    import threading

                    in_flight = getattr(self, "_bubble_thumb_inflight", None)
                    if not isinstance(in_flight, set):
                        in_flight = set()
                        self._bubble_thumb_inflight = in_flight
                    thumb_key = str(new_thumb)
                    if thumb_key not in in_flight:
                        in_flight.add(thumb_key)

                        def _bg_extract_bubble_thumb(vp: Path = vid_p, tp: Path = new_thumb, tk: str = thumb_key) -> None:
                            try:
                                import os
                                import cv2

                                cap_v = cv2.VideoCapture(str(vp))
                                try:
                                    if not cap_v.isOpened():
                                        return
                                    total_f = int(cap_v.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                                    if total_f > 2:
                                        cap_v.set(cv2.CAP_PROP_POS_FRAMES, total_f // 2)
                                    ok_f, frame_bgr = cap_v.read()
                                finally:
                                    cap_v.release()
                                if ok_f and frame_bgr is not None:
                                    ok_e, buf = cv2.imencode(".png", frame_bgr)
                                    if ok_e:
                                        tmp_p = tp.with_name(f"{tp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                                        try:
                                            tmp_p.write_bytes(buf.tobytes())
                                            os.replace(tmp_p, tp)
                                        except Exception:
                                            tmp_p.unlink(missing_ok=True)
                                            return

                                        def _refresh_thumb_ui() -> None:
                                            if getattr(self, "_active_mode", "") == "studio":
                                                self._conv_render_sig = None
                                                self._render_current_conversation()
                                                self._safe_update(self.messages_col)

                                        run_ui = getattr(self, "_run_on_ui", None)
                                        if callable(run_ui):
                                            run_ui(_refresh_thumb_ui)
                            except Exception:
                                pass
                            finally:
                                in_flight.discard(tk)

                        threading.Thread(target=_bg_extract_bubble_thumb, daemon=True, name="bubble-vid-thumb").start()

            vid_controls: list[ft.Control] = [
                build_inline_video_player(
                    self._saved_page,
                    gen_vid,
                    preview_img_src=preview_img_src,
                    height=205,
                    on_open_fullscreen=lambda p=gen_vid: self._open_video_preview(p),
                ),
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Icon(ft.Icons.MOVIE_CREATION_OUTLINED, size=22, color=ft.Colors.PRIMARY),
                                    ft.Column(
                                        [
                                            ft.Row([ft.Text(vid_p.name, size=13, weight=ft.FontWeight.W_600), status_pill("AI 视频", tone="warn")], spacing=6, tight=True),
                                            ft.Text("支持上方进度条直接播放与拖动预览，或大屏逐帧查看及流转至插帧与超分增强", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ],
                                        spacing=2,
                                        tight=True,
                                        expand=True,
                                        expand_loose=True,
                                    ),
                                ],
                                spacing=8,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(
                                controls=[
                                    ft.FilledTonalButton(
                                        "大屏预览",
                                        icon=ft.Icons.FULLSCREEN_ROUNDED,
                                        on_click=lambda _, p=gen_vid: self._open_video_preview(p),
                                    ),
                                    ft.OutlinedButton(
                                        "系统播放",
                                        icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                        on_click=lambda _, p=gen_vid: LocalAiEngineService.play_local_media(p),
                                    ),
                                    ft.OutlinedButton(
                                        "打开位置",
                                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                        on_click=lambda _, p=gen_vid: reveal_in_file_manager(p),
                                    ),
                                    ft.OutlinedButton(
                                        "视频插帧",
                                        icon=ft.Icons.VIDEO_SETTINGS_OUTLINED,
                                        on_click=lambda _, p=gen_vid: send_to_tool(self._saved_page, "video.interpolation", files=[Path(p)]),
                                    ),
                                    ft.OutlinedButton(
                                        "视频增强",
                                        icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                                        on_click=lambda _, p=gen_vid: send_to_tool(self._saved_page, "video.enhance", files=[Path(p)]),
                                    ),
                                ],
                                spacing=8,
                                run_spacing=6,
                                wrap=True,
                            ),
                        ],
                        spacing=8,
                        tight=True,
                    ),
                ),
            ]
            body_items.append(ft.Column(controls=vid_controls, spacing=6, tight=True))

        gen_aud = str(msg.get("audio_path") or "")
        if gen_aud and Path(gen_aud).is_file():
            aud_p = Path(gen_aud)
            aud_kind = str(msg.get("audio_kind") or "语音合成")
            dur_s = msg.get("duration_s") or 0
            sr = int(msg.get("sample_rate") or 24000)
            ch_num = int(msg.get("channels") or 0)
            ext_up = aud_p.suffix.lstrip(".").upper() or "WAV"
            sr_khz = f"{sr / 1000.0:g} kHz"
            meta_parts: list[str] = []
            if dur_s:
                meta_parts.append(f"时长 {dur_s} 秒")
            meta_parts.append(sr_khz)
            if ch_num == 2:
                meta_parts.append("立体声")
            elif ch_num == 1:
                meta_parts.append("单声道")
            meta_parts.append(f"无损 {ext_up}" if ext_up in ("WAV", "FLAC") else ext_up)
            aud_meta = " · ".join(meta_parts) if meta_parts else aud_p.name
            aud_action_btns: list[ft.Control] = [
                ft.FilledTonalButton(
                    "保存音频",
                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                    on_click=lambda _, p=gen_aud: self._saved_page.run_task(self._save_generated_audio_as, p),
                ),
                ft.OutlinedButton(
                    "打开位置",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda _, p=gen_aud: reveal_in_file_manager(p),
                ),
                ft.OutlinedButton(
                    "系统播放",
                    icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                    on_click=lambda _, p=gen_aud: LocalAiEngineService.play_local_media(p),
                ),
            ]
            if aud_kind != "AI 音乐":
                aud_action_btns.insert(
                    1,
                    ft.OutlinedButton(
                        "存入音色库",
                        icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
                        tooltip="将该段人声存入本地常用音色库，供声音克隆模型随时选用",
                        on_click=lambda _, p=gen_aud: self._open_save_voice_preset_dialog(audio_path=p),
                    ),
                )
            body_items.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Icon(
                                        ft.Icons.MUSIC_NOTE_ROUNDED if aud_kind == "AI 音乐" else ft.Icons.GRAPHIC_EQ_ROUNDED,
                                        size=22,
                                        color=ft.Colors.PRIMARY,
                                    ),
                                    ft.Column(
                                        [
                                            ft.Row(
                                                [
                                                    ft.Text(aud_p.name, size=13, weight=ft.FontWeight.W_600),
                                                    status_pill(aud_kind, tone="ok" if "克隆" in aud_kind else "info"),
                                                ],
                                                spacing=6,
                                                tight=True,
                                            ),
                                            ft.Text(aud_meta, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ],
                                        spacing=2,
                                        tight=True,
                                        expand=True,
                                        expand_loose=True,
                                    ),
                                ],
                                spacing=8,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            build_inline_audio_player(
                                self._saved_page,
                                gen_aud,
                                duration_s=float(dur_s or 0.0),
                            ),
                            ft.Row(
                                controls=aud_action_btns,
                                spacing=8,
                                run_spacing=6,
                                wrap=True,
                            ),
                        ],
                        spacing=8,
                        tight=True,
                    ),
                )
            )

        agent_files = [str(fp) for fp in (msg.get("agent_files") or []) if fp and Path(str(fp)).is_file()]
        if agent_files:
            file_cards: list[ft.Control] = []
            for fp in agent_files[:8]:
                p_obj = Path(fp)
                try:
                    sz_str = _fmt_size(p_obj.stat().st_size)
                except OSError:
                    sz_str = ""
                file_row_btns: list[ft.Control] = []
                if p_obj.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".mp4", ".mov", ".mkv", ".webm", ".avi"}:
                    file_row_btns.append(
                        ft.FilledTonalButton(
                            "预览",
                            icon=ft.Icons.VISIBILITY_OUTLINED,
                            on_click=lambda _, path_s=fp: open_media_preview(
                                self._saved_page,
                                path_s,
                                on_open_external=(lambda p=path_s: LocalAiEngineService.play_local_media(p))
                                if Path(path_s).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"}
                                else None,
                            ),
                        )
                    )
                file_row_btns.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, path_s=fp: reveal_in_file_manager(path_s),
                    )
                )
                file_cards.append(
                    SurfaceContainer(
                        surface_role="card",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        content=ft.Row(
                            controls=[
                                ft.Icon(ft.Icons.INSERT_DRIVE_FILE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                                ft.Column(
                                    [
                                        ft.Text(p_obj.name, size=12, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                        ft.Text(f"{sz_str} · {p_obj.parent}" if sz_str else str(p_obj.parent), size=10, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ],
                                    spacing=1,
                                    tight=True,
                                    expand=True,
                                    expand_loose=True,
                                ),
                                *file_row_btns,
                            ],
                            spacing=8,
                            tight=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            body_items.append(ft.Column(file_cards, spacing=5, tight=True))

        if svg_code and msg.get("svg_deleted"):
            body_items.append(
                ft.Container(
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, size=16, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text("SVG 矢量文件已从媒体库删除", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                )
            )
        elif svg_code:
            svg_path = str(msg.get("svg_path") or "")
            preview_src: Any = svg_path if (svg_path and Path(svg_path).is_file()) else svg_code.encode("utf-8")
            svg_meta_txt = _inspect_svg_preview_meta(svg_code)

            svg_src_body = SurfaceContainer(
                surface_role="input",
                content=ft.Text(
                    svg_code if len(svg_code) <= 12000 else (svg_code[:12000] + "\n…（源码较长，已截断预览，请点击「复制源码」或「保存 SVG」获取完整内容）"),
                    size=11,
                    font_family=MONO_FONT_FAMILY,
                    selectable=True,
                    color=ft.Colors.ON_SURFACE,
                ),
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=6,
                padding=8,
                visible=bool(msg.get("_svg_src_open", False)),
            )

            def _toggle_svg_src(_e, box=svg_src_body, m=msg) -> None:
                box.visible = not box.visible
                m["_svg_src_open"] = box.visible
                self._safe_update(box)

            svg_actions: list[ft.Control] = [
                ft.FilledTonalButton(
                    "大图预览",
                    icon=ft.Icons.ZOOM_IN_ROUNDED,
                    on_click=lambda _, s=svg_code, p=svg_path: self._open_session_image_preview(path=p, svg_code=s),
                ),
                ft.FilledTonalButton(
                    "保存 SVG",
                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._save_svg_as, s),
                ),
                ft.OutlinedButton(
                    "复制源码",
                    icon=ft.Icons.CONTENT_COPY_ROUNDED,
                    on_click=lambda _, s=svg_code: self._saved_page.run_task(self._copy_text, s),
                ),
            ]
            if svg_path and Path(svg_path).is_file():
                svg_actions.append(
                    ft.OutlinedButton(
                        "打开位置",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=lambda _, p=svg_path: reveal_in_file_manager(p),
                    )
                )
            svg_actions.append(
                ft.OutlinedButton(
                    "编辑与压缩",
                    icon=ft.Icons.POLYLINE_OUTLINED,
                    on_click=lambda _, s=svg_code: send_to_tool(self._saved_page, "others.svg_tool", text=s),
                )
            )

            body_items.append(
                ft.Column(
                    controls=[
                        wrap_preview_trigger(
                            ft.Image(
                                src=preview_src,
                                width=300,
                                height=300,
                                fit=ft.BoxFit.CONTAIN,
                                error_content=ft.Column(
                                    [
                                        ft.Icon(ft.Icons.POLYLINE_OUTLINED, size=30, color=ft.Colors.ON_SURFACE_VARIANT),
                                        ft.Text(
                                            "当前 SVG 含扩展滤镜或复杂语法，请点击下方「保存 SVG」在浏览器查看",
                                            size=11,
                                            color=ft.Colors.ON_SURFACE_VARIANT,
                                            text_align=ft.TextAlign.CENTER,
                                        ),
                                    ],
                                    spacing=6,
                                    tight=True,
                                    alignment=ft.MainAxisAlignment.CENTER,
                                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                            ),
                            on_click=lambda _, s=svg_code, p=svg_path: self._open_session_image_preview(path=p, svg_code=s),
                            badge_text="矢量放大",
                            tooltip="点击在软件内全屏预览 SVG（支持 12 倍无损缩放、切换画布背景与查看源码）",
                            bgcolor="#FFFFFF",
                            padding=10,
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Row(
                            controls=[
                                status_pill("SVG 矢量图", tone="ok"),
                                ft.Text(svg_meta_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                SurfaceContainer(
                                    surface_role="card",
                                    content=ft.Row(
                                        [
                                            ft.Icon(ft.Icons.CODE_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                            ft.Text(f"查看源码 ({len(svg_code):,} 字符)", size=11, color=ft.Colors.PRIMARY),
                                        ],
                                        spacing=4,
                                        tight=True,
                                    ),
                                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                                    border=ft.Border.all(1, ft.Colors.with_opacity(0.4, ft.Colors.OUTLINE_VARIANT)),
                                    border_radius=6,
                                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                                    ink=True,
                                    on_click=_toggle_svg_src,
                                ),
                            ],
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        svg_src_body,
                        ft.Row(
                            controls=svg_actions,
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                )
            )

        card = SurfaceContainer(
            surface_role="card",
            content=ft.Column(body_items, spacing=6, tight=True),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=ft.BorderRadius.only(top_left=4, top_right=12, bottom_left=12, bottom_right=12),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        )

        footer_controls: list[ft.Control] = []
        if display_ans_txt:
            footer_controls.extend(
                [
                    ft.IconButton(
                        icon=ft.Icons.CONTENT_COPY_ROUNDED,
                        icon_size=13,
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="复制内容",
                        on_click=lambda _, t=ans_txt: self._saved_page.run_task(self._copy_text, t),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.TRANSLATE_ROUNDED,
                        icon_size=13,
                        width=24,
                        height=24,
                        padding=0,
                        tooltip="去翻译工具打开",
                        on_click=lambda _, t=ans_txt: send_to_tool(self._saved_page, "others.translate", text=t),
                    ),
                ]
            )
        footer_metrics_txt = self._format_ai_footer_metrics(msg)
        if footer_metrics_txt:
            footer_controls.append(
                ft.Text(
                    footer_metrics_txt,
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )

        bubble_stack: list[ft.Control] = [card]
        if footer_controls:
            bubble_stack.append(
                ft.Container(
                    content=ft.Row(
                        controls=footer_controls,
                        wrap=True,
                        spacing=4,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.only(left=2 if display_ans_txt else 4),
                )
            )

        return ft.Container(
            content=ft.Column(bubble_stack, spacing=3, tight=True),
            alignment=ft.Alignment.CENTER_LEFT,
            padding=ft.Padding.only(right=48),
        )

    @staticmethod
    def _format_ai_footer_metrics(msg: dict[str, Any]) -> str:
        try:
            tps = float(msg.get("tps") or 0.0)
        except (TypeError, ValueError):
            tps = 0.0
        try:
            tokens = int(msg.get("tokens") or 0)
        except (TypeError, ValueError):
            tokens = 0
        try:
            ttft_ms = float(msg.get("ttft_ms") or 0.0)
        except (TypeError, ValueError):
            ttft_ms = 0.0
        elapsed_raw = msg.get("elapsed_s")

        if tps > 0:
            parts: list[str] = [f"{tps:.1f} tokens/s"]
            if tokens > 0:
                parts.append(f"{tokens} tokens")
            if ttft_ms > 0:
                parts.append(f"首字 {ttft_ms / 1000.0:.2f}s")
            if elapsed_raw is not None:
                try:
                    el = float(elapsed_raw)
                    if el > 0:
                        parts.append(f"用时 {el:.1f}s")
                except (TypeError, ValueError):
                    pass
            elif msg.get("metrics"):
                parts.append(str(msg["metrics"]))
            if msg.get("llama_device_summary"):
                parts.append(str(msg["llama_device_summary"]))
            if msg.get("retried_without_thinking"):
                parts.append("已关闭思考重试一次")
            if msg.get("compacted_messages"):
                parts.append(f"已摘要前 {msg['compacted_messages']} 条消息")
            return " · ".join(parts)
        return str(msg.get("metrics") or "").strip()

    @staticmethod
    def _build_agent_plan(stages: list[dict[str, Any]]) -> ft.Control:
        labels = {"ok": "完成", "error": "失败", "denied": "未授权"}
        sequence = " → ".join(
            f"{s['label']}（{labels[s['status']]}）" if s.get("status") in labels else s["label"]
            for s in stages
        )
        return ft.Text(f"计划  {sequence}", size=12, color=ft.Colors.PRIMARY, selectable=True)

    @staticmethod
    def _build_agent_step_row(st: dict[str, Any]) -> ft.Control:
        status = str(st.get("status") or "ok")
        icon_map = {
            "ok": (ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, ft.Colors.PRIMARY),
            "running": (ft.Icons.SYNC_ROUNDED, ft.Colors.PRIMARY),
            "waiting_confirm": (ft.Icons.SHIELD_OUTLINED, ft.Colors.TERTIARY),
            "skipped": (ft.Icons.SKIP_NEXT_ROUNDED, ft.Colors.ON_SURFACE_VARIANT),
            "denied": (ft.Icons.BLOCK_ROUNDED, ft.Colors.ERROR),
            "error": (ft.Icons.ERROR_OUTLINE_ROUNDED, ft.Colors.ERROR),
        }
        ic, ic_color = icon_map.get(status, (ft.Icons.CIRCLE_OUTLINED, ft.Colors.ON_SURFACE_VARIANT))
        step_no = st.get("step") or 1
        label = str(st.get("label") or st.get("tool") or "")
        detail = str(st.get("detail") or "").strip()
        elapsed = st.get("elapsed_s")
        tail = f" · {detail}" if detail else ""
        if elapsed:
            tail += f" ({elapsed}s)"
        return ft.Row(
            controls=[
                ft.Icon(ic, size=13, color=ic_color),
                ft.Text(
                    f"[{step_no}] {label}{tail}",
                    tooltip=f"{label}{tail}",
                    size=11,
                    color=ft.Colors.ON_SURFACE if status in ("running", "waiting_confirm") else ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                    expand_loose=True,
                ),
            ],
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    async def _copy_text(self, text: str) -> None:
        try:
            await ft.Clipboard().set(text)
            self._toast("已复制到剪贴板")
        except Exception:
            pass

    async def _save_generated_image_as(self, src_path: str) -> None:
        src = Path(src_path)
        if not src.is_file():
            return
        ext = src.suffix.lstrip(".").lower() or "png"
        dst = await save_file(
            self._saved_page,
            dialog_title="保存生成的图片",
            file_name=src.name,
            allowed_extensions=[ext],
        )
        if dst:
            out = Path(dst)
            if not out.suffix:
                out = Path(f"{dst}.{ext}")
            try:
                if src.resolve() != out.resolve():
                    shutil.copy2(src, out)
            except shutil.SameFileError:
                pass
            self._toast(f"已保存至 {out}")

    async def _save_generated_audio_as(self, src_path: str) -> None:
        src = Path(src_path)
        if not src.is_file():
            return
        ext = src.suffix.lstrip(".").lower() or "wav"
        dst = await save_file(
            self._saved_page,
            dialog_title="保存生成的音频",
            file_name=src.name,
            allowed_extensions=[ext],
        )
        if dst:
            out = Path(dst)
            if out.suffix.lower() not in {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}:
                out = Path(f"{dst}.{ext}")
            try:
                if src.resolve() != out.resolve():
                    shutil.copy2(src, out)
            except shutil.SameFileError:
                pass
            self._toast(f"已保存至 {out}")

    async def _save_svg_as(self, svg_code: str) -> None:
        dst = await save_file(
            self._saved_page,
            dialog_title="保存矢量图标",
            file_name=f"icon_{int(time.time())}.svg",
            allowed_extensions=["svg"],
        )
        if dst:
            out = Path(dst if dst.lower().endswith(".svg") else f"{dst}.svg")
            out.write_text(svg_code, encoding="utf-8")
            self._toast(f"已保存至 {out}")
