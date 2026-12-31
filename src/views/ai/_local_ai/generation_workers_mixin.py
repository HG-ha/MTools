# -*- coding: utf-8 -*-
"""本地 AI 视图：流式对话/Agent 思考循环、文生图、视频生成与语音/音乐后台推理线程。"""

from __future__ import annotations

from pathlib import Path
import math
import re
import threading
import time
import uuid
from typing import Any, Optional
import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.extension_manager import show_extension_manager
from components.surface import SurfaceContainer
from services._local_ai_engine.web_query import release_answer, resolve_web_query
from services._local_ai_engine.context_window import history_for_chat
from services._local_ai_engine.desktop_context import DesktopContext, checkpoint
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
from services.local_ai_agent_harness import (
    ConfirmationTicket,
    LocalAgentHarness,
    build_cua_driver_mcp_preset,
    detect_cua_driver_binary,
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
from .helpers import ROLE_PRESETS, _friendly_model_name, list_saved_voice_presets


class LocalAiGenerationWorkersMixin:
    """本地 AI 视图：流式对话/Agent 思考循环、文生图、视频生成与语音/音乐后台推理线程。"""

    def _on_stop_click(self, e=None) -> None:
        if self._gen_cancel_event is not None:
            self._gen_cancel_event.set()
        self.agent_harness.broker.cancel_session(self._current_session_id)

    def _set_generating_ui(self, active: bool) -> None:
        self._is_generating = active
        self.send_btn.visible = not active
        self.stop_btn.visible = active
        self.model_dropdown.disabled = active
        self.load_btn.disabled = active or self._is_loading_model

    def _on_send_click(self, e=None, *, retry_msg: Optional[dict[str, Any]] = None) -> None:
        if self._is_generating or self._is_loading_model:
            return
        rec = self._active_model_record()
        if not rec:
            self._toast("请先在「模型广场」下载一款模型")
            self._switch_to_mode("market")
            return

        text = (self.prompt_input.value or "").strip()
        cap = str(rec.get("capability") or "chat")
        if retry_msg is None and cap in ("chat", "vision") and self._handle_context_command(text, rec):
            return
        if retry_msg is not None:
            history = self._current_session()["messages"]
            if (len(history) < 2 or history[-1] is not retry_msg
                    or history[-2].get("role") != "user"):
                return
            if cap not in ("chat", "vision") and not is_image_to_svg_model(rec):
                return
            if any(not Path(p).is_file() for k in ("images", "audios", "docs") for p in history[-2].get(k) or []):
                self._toast("原问题中的附件已失效，请重新上传", error=True)
                return
        ref_pol = self._active_reference_policy(rec)
        is_img2svg = is_image_to_svg_model(rec)
        if is_img2svg and retry_msg is None and not self._pending_images:
            self._toast("该模型为「图转矢量 SVG」专用视觉模型，请先上传或拖入一张图片", error=True)
            if self._saved_page:
                self._saved_page.run_task(self._on_pick_images)
            return
        if cap == "video_gen" and ref_pol.get("supports_end_image") and self._pending_end_image and not self._pending_ref_images:
            self._toast("已选择尾帧图，请同时补充「首帧图」以完成首尾双帧过渡视频生成", error=True)
            return
        if retry_msg is None and not text and not self._pending_images and not self._pending_audios and not self._pending_docs:
            return
        if cap not in ("image_gen", "video_gen"):
            from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
            if self.gen_queue.has_active_tasks() or LocalAiGenQueueService.has_any_active_task():
                self._toast("后台生图/生视频队列尚有排队或运行中的任务，请先在右上角「任务队列」暂停或中止后再发起对话或语音", error=True)
                return

        ref_imgs_for_run = list(self._pending_ref_images) if cap in ("image_gen", "video_gen") else []
        end_img_for_run = self._pending_end_image if (cap == "video_gen" and ref_pol.get("supports_end_image")) else ""
        ref_vids_for_run = list(self._pending_ref_videos) if cap == "video_gen" else []
        ref_auds_for_run = list(self._pending_ref_audios) if cap == "video_gen" else []
        img_res_sel_for_run = str(self.aspect_dropdown.value or "768x768").strip()
        vid_res_sel_for_run = str(self.video_aspect_dropdown.value or "480x272").strip()
        vid_dur_sel_for_run = str(self.video_frames_dropdown.value or "1.0").strip()

        user_msg: dict[str, Any] = {
            "role": "user",
            "content": (text or "转为 SVG 矢量图") if is_img2svg else text,
            "images": list(self._pending_images),
            "audios": [] if is_img2svg else list(self._pending_audios),
            "docs": [] if is_img2svg else list(self._pending_docs),
            "init_image": ref_imgs_for_run[0] if ref_imgs_for_run else "",
            "ref_images": ref_imgs_for_run,
            "end_image": end_img_for_run,
            "ref_videos": ref_vids_for_run,
            "ref_audios": ref_auds_for_run,
        }
        if cap == "tts" and self._pending_speaker_audio:
            user_msg["speaker_audio"] = Path(self._pending_speaker_audio).name
            user_msg["speaker_audio_path"] = str(self._pending_speaker_audio)

        if retry_msg is None:
            self.prompt_input.value = ""
            self._pending_images.clear()
            self._pending_audios.clear()
            self._pending_docs.clear()
        speaker_for_run = self._pending_speaker_audio
        speaker_txt_for_run = (self.tts_ref_text_tf.value or "").strip()
        if cap == "tts" and not speaker_for_run:
            sel_v_pre = str(self.tts_voice_dropdown.value or "").strip()
            if sel_v_pre.startswith("preset:"):
                pid = sel_v_pre.split(":", 1)[1]
                presets = list_saved_voice_presets(Path(self.config_service.get_data_dir()))
                hit_p = next((p for p in presets if p["id"] == pid), None)
                if hit_p and Path(hit_p["audio_path"]).is_file():
                    speaker_for_run = hit_p["audio_path"]
                    user_msg["speaker_audio"] = f"音色库 · {hit_p['name']}"
                    user_msg["speaker_audio_path"] = str(hit_p["audio_path"])
                    if not speaker_txt_for_run:
                        speaker_txt_for_run = hit_p.get("ref_text", "")
        self._pending_ref_images.clear()
        self._pending_end_image = ""
        self._pending_ref_videos.clear()
        self._pending_ref_audios.clear()
        self._render_attachments_bar()

        session = self._current_session()
        session["model_id"] = str(rec["id"])
        if not session["messages"]:
            raw_title = text or (Path(user_msg["images"][0]).name if user_msg["images"] else "新对话")
            session["title"] = raw_title[:18]
        session["updated_at"] = time.strftime("%H:%M")
        retry_user_msg: Optional[dict[str, Any]] = None
        if retry_msg is not None and session["messages"] and session["messages"][-1] is retry_msg:
            if len(session["messages"]) >= 2:
                retry_user_msg = session["messages"][-2]
            session["messages"].pop()
        if retry_msg is None:
            session["messages"].append(user_msg)
        clean_name = _friendly_model_name(str(rec.get("title") or ""))

        def _parse_aligned_dim(raw_s: str, fallback: int, max_dim: int) -> int:
            try:
                vf = float((raw_s or "").strip())
                if not math.isfinite(vf):
                    raise ValueError("non-finite")
                v = int(vf)
            except (ValueError, OverflowError):
                v = fallback
            return max(128, min(max_dim, int(round(v / 16.0)) * 16))

        # 生图 / 生视频走本地串行任务队列：支持连续提交不同提示词与参数，不锁死输入框与模型切换
        if cap in ("image_gen", "video_gen"):
            task_id = uuid.uuid4().hex[:12]
            if cap == "image_gen":
                res_sel = img_res_sel_for_run
                if res_sel == "auto":
                    img_w, img_h = 0, 0
                elif res_sel == "custom":
                    img_w = _parse_aligned_dim(self.img_custom_w_tf.value, 1024, 2560)
                    img_h = _parse_aligned_dim(self.img_custom_h_tf.value, 1024, 2560)
                    self._on_img_custom_dim_commit()
                else:
                    w_str, h_str = res_sel.split("x", 1)
                    img_w, img_h = int(w_str), int(h_str)
                st_sel = str(self.steps_dropdown.value or "8").strip()
                if st_sel == "custom":
                    try:
                        steps_val = max(1, min(150, int((self.img_custom_steps_tf.value or "25").strip())))
                    except ValueError:
                        steps_val = 25
                    self._on_img_custom_steps_commit()
                else:
                    steps_val = int(st_sel)
                try:
                    sf = float(self.img_strength_dropdown.value or "0.72")
                    strength_val = max(0.05, min(1.0, sf)) if math.isfinite(sf) else 0.72
                except (ValueError, OverflowError):
                    strength_val = 0.72
                img_fmt_val = str(self.img_format_dropdown.value or "png").strip().lower()
                task_params: dict[str, Any] = {
                    "width": img_w,
                    "height": img_h,
                    "steps": steps_val,
                    "strength": strength_val,
                    "output_format": img_fmt_val,
                    "ref_images": list(ref_imgs_for_run),
                }
            else:
                vres_sel = vid_res_sel_for_run
                strict_vid_src = False
                if vres_sel == "auto":
                    vid_w, vid_h = 0, 0
                elif vres_sel == "match_source":
                    vid_w, vid_h = 0, 0
                    strict_vid_src = True
                elif vres_sel == "custom":
                    vid_w = _parse_aligned_dim(self.vid_custom_w_tf.value, 832, 1920)
                    vid_h = _parse_aligned_dim(self.vid_custom_h_tf.value, 480, 1920)
                    self._on_vid_custom_dim_commit()
                else:
                    vw_str, vh_str = vres_sel.split("x", 1)
                    vid_w, vid_h = int(vw_str), int(vh_str)
                dur_sel = vid_dur_sel_for_run
                if dur_sel == "auto":
                    v_sec, v_frames = 0.0, 0
                elif dur_sel == "custom":
                    try:
                        vs = float((self.video_custom_sec_tf.value or "2.0").strip())
                        v_sec = min(max(vs, 0.3), 12.0) if math.isfinite(vs) else 2.0
                    except (ValueError, OverflowError):
                        v_sec = 2.0
                    v_frames = 0
                    self._on_vid_custom_sec_commit()
                else:
                    try:
                        num_v = float(dur_sel)
                        if not math.isfinite(num_v):
                            raise ValueError("non-finite")
                    except (ValueError, OverflowError):
                        num_v = 1.0
                    if "." in dur_sel or num_v <= 8.0:
                        v_sec, v_frames = max(0.3, num_v), 0
                    else:
                        v_sec, v_frames = 0.0, int(num_v)
                v_steps = int(self.video_steps_dropdown.value or "15")
                vid_fmt_val = str(self.video_format_dropdown.value or "mp4").strip().lower()
                task_params = {
                    "width": vid_w,
                    "height": vid_h,
                    "duration_seconds": v_sec,
                    "video_frames": v_frames,
                    "steps": v_steps,
                    "strict_source_size": strict_vid_src,
                    "output_format": vid_fmt_val,
                    "ref_images": list(ref_imgs_for_run),
                    "end_image": end_img_for_run,
                    "ref_videos": list(ref_vids_for_run),
                    "ref_audios": list(ref_auds_for_run),
                    "v_mode": str(ref_pol.get("mode") or ""),
                }

            was_busy = self.gen_queue.has_active_tasks()
            placeholder_msg: dict[str, Any] = {
                "role": "assistant",
                "model": clean_name,
                "content": "",
                "queue_task_id": task_id,
                "queue_kind": cap,
                "queue_state": "queued",
                "queue_prompt": text,
            }
            session["messages"].append(placeholder_msg)
            self.engine_service.save_sessions(self._sessions)
            self.gen_queue.enqueue(
                task_id=task_id,
                kind=cap,
                session_id=str(session["id"]),
                model_id=str(rec["id"]),
                model_title=str(rec.get("title") or ""),
                prompt=text,
                params=task_params,
            )
            self._refresh_session_list()
            self._render_current_conversation(latest=True)
            self._safe_update()
            self._scroll_messages_to_bottom(animate=True, settle=True, force=True)
            if was_busy:
                q_pos = self.gen_queue.get_queue_position(task_id)
                label = "生图" if cap == "image_gen" else "生视频"
                pos_tip = f"（当前排队第 {q_pos} 位）" if q_pos > 0 else ""
                self._toast(f"已加入{label}任务队列{pos_tip}")
            return

        self._refresh_session_list()

        cancel_ev = threading.Event()
        self._gen_cancel_event = cancel_ev
        self._set_generating_ui(True)

        loaded_now = self.engine_service.loaded_model
        is_warm_chat = (
            cap not in ("image_gen", "video_gen", "tts", "music_gen")
            and self.engine_service.is_llama_running
            and loaded_now is not None
            and loaded_now.get("id") == rec.get("id")
        )
        if is_warm_chat:
            init_status = (
                "正在编码图片并绘制矢量路径…"
                if is_img2svg
                else ("正在思考…" if self._enable_thinking and retry_msg is None else "正在回复…")
            )
        elif cap in ("image_gen", "video_gen", "tts", "music_gen"):
            init_status = "正在准备生成环境…"
        else:
            init_status = "首次加载模型至内存…"

        live_status_txt = ft.Text(init_status, size=11, color=ft.Colors.PRIMARY)
        live_think_txt = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
        live_think_box = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.PSYCHOLOGY_OUTLINED, size=13, color=ft.Colors.PRIMARY),
                            ft.Text("思考过程（实时）", size=11, color=ft.Colors.PRIMARY),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    live_think_txt,
                ],
                spacing=4,
                tight=True,
            ),
            border=ft.Border.only(left=ft.BorderSide(2, ft.Colors.PRIMARY)),
            padding=ft.Padding.only(left=10, top=2, bottom=2),
            visible=False,
        )
        # 流式阶段只更新文本，完成后由正式消息气泡一次性排版完整 Markdown。
        live_answer = ft.Text("", visible=False, selectable=True, font_family=MONO_FONT_FAMILY if is_img2svg else None)
        live_prog = ft.ProgressBar(value=None, width=240, height=4, border_radius=2, visible=not is_warm_chat)
        live_steps_col = ft.Column(spacing=3, tight=True, visible=False)
        live_confirm_box = ft.Container(visible=False)
        live_perf_txt = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT, visible=False)
        live_perf_box = ft.Container(content=live_perf_txt, padding=ft.Padding.only(left=4), visible=False)

        live_card = SurfaceContainer(
            surface_role="card",
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.AUTO_AWESOME, size=14, color=ft.Colors.PRIMARY),
                            ft.Text(clean_name, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                            live_status_txt,
                        ],
                        spacing=8,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    live_prog,
                    live_steps_col,
                    live_confirm_box,
                    live_think_box,
                    live_answer,
                ],
                spacing=6,
                tight=True,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=ft.BorderRadius.only(top_left=4, top_right=12, bottom_left=12, bottom_right=12),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        )
        live_bubble = ft.Container(
            content=ft.Column(
                [
                    live_card,
                    live_perf_box,
                ],
                spacing=3,
                tight=True,
            ),
            alignment=ft.Alignment.CENTER_LEFT,
            padding=ft.Padding.only(right=48),
        )
        self._active_live_state = {
            "session_id": session["id"],
            "card": live_bubble,
        }
        self._render_current_conversation(latest=True)
        self._safe_update()
        self._scroll_messages_to_bottom(animate=True, settle=True, force=True)

        if cap in ("tts", "music_gen"):
            sel_voice_key = str(self.tts_voice_dropdown.value or "").strip() if cap == "tts" else ""
            raw_tf_voice = (self.tts_voice_tf.value or "").strip()
            if cap == "tts":
                if sel_voice_key == "__custom__":
                    voice_val = raw_tf_voice
                elif sel_voice_key.startswith("preset:") or sel_voice_key in ("__upload__", "__manage__"):
                    voice_val = ""
                else:
                    voice_val = sel_voice_key
            else:
                voice_val = ""
            lang_val = str(self.tts_lang_dropdown.value or "") if cap == "tts" else ""
            mtags_val = (self.music_tags_tf.value or "").strip()
            if cap == "music_gen":
                sr_sel = str(self.music_sr_dropdown.value or "0").strip()
                custom_sr_raw = (self.music_custom_sr_tf.value or "48000").strip()
                aud_fmt = str(self.music_format_dropdown.value or "wav").strip()
                try:
                    aud_ch = int(self.music_channels_dropdown.value or "0")
                except ValueError:
                    aud_ch = 0
                aud_spd = 1.0
                mdur_sel = str(self.music_dur_dropdown.value or "15").strip()
                if mdur_sel == "custom":
                    try:
                        dv = float((self.music_custom_dur_tf.value or "20").strip())
                        aud_dur_sec = max(3.0, min(180.0, dv)) if math.isfinite(dv) else 20.0
                    except (ValueError, OverflowError):
                        aud_dur_sec = 20.0
                else:
                    try:
                        dv = float(mdur_sel)
                        aud_dur_sec = max(3.0, min(180.0, dv)) if math.isfinite(dv) else 15.0
                    except (ValueError, OverflowError):
                        aud_dur_sec = 15.0
            else:
                sr_sel = str(self.tts_sr_dropdown.value or "0").strip()
                custom_sr_raw = (self.tts_custom_sr_tf.value or "32000").strip()
                aud_fmt = str(self.tts_format_dropdown.value or "wav").strip()
                aud_ch = 0
                aud_dur_sec = 0.0
                spd_sel = str(self.tts_speed_dropdown.value or "1.0").strip()
                if spd_sel == "custom":
                    try:
                        sv = float((self.tts_custom_speed_tf.value or "1.1").strip())
                        aud_spd = max(0.5, min(2.0, sv)) if math.isfinite(sv) else 1.0
                    except (ValueError, OverflowError):
                        aud_spd = 1.0
                else:
                    try:
                        sv = float(spd_sel)
                        aud_spd = max(0.5, min(2.0, sv)) if math.isfinite(sv) else 1.0
                    except (ValueError, OverflowError):
                        aud_spd = 1.0

            if sr_sel == "custom":
                try:
                    srf = float(custom_sr_raw)
                    if not math.isfinite(srf):
                        raise ValueError("non-finite")
                    aud_sr = max(8000, min(192000, int(srf)))
                except (ValueError, OverflowError):
                    aud_sr = 44100
            else:
                try:
                    aud_sr = int(sr_sel)
                except ValueError:
                    aud_sr = 0

            threading.Thread(
                target=self._run_audio_gen_worker,
                args=(
                    rec,
                    session,
                    text,
                    voice_val,
                    lang_val,
                    speaker_for_run,
                    speaker_txt_for_run,
                    mtags_val,
                    aud_dur_sec,
                    aud_sr,
                    aud_fmt,
                    aud_ch,
                    aud_spd,
                    cancel_ev,
                    live_status_txt,
                    live_prog,
                ),
                daemon=True,
                name="local-ai-audiogen",
            ).start()
        else:
            if is_img2svg:
                # Unlimited-SVG 为纯图转矢量视觉模型，chat_template 无 role 分隔符，严格单轮仅发当前带图消息
                history_wire = [retry_user_msg if retry_user_msg is not None else user_msg]
            else:
                sys_prompt = ROLE_PRESETS.get(self._role_key, ROLE_PRESETS["general"])[1]
                if session.get("context_instructions"):
                    sys_prompt += "\n\n本会话固定要求：\n" + session["context_instructions"]
                if cap == "svg":
                    sys_prompt = (
                        "You are an expert vector graphics designer. Output clean, self-contained, valid <svg>...</svg> "
                        "markup with explicit viewBox and harmonious colors."
                    )
                configured = int(self.engine_service.get_launch_params(rec["id"])["ctx_size"])
                native = int((rec.get("gguf_meta") or {}).get("context_length") or 0)
                capacity = configured if configured > 0 else native or 8192
                history_wire = [{"role": "system", "content": sys_prompt}]
                start = checkpoint(session).get("through", 0) if cap != "svg" else 0
                history_wire.extend(history_for_chat(session["messages"], capacity, start=start))

            threading.Thread(
                target=self._run_chat_stream_worker,
                kwargs={"direct_retry": retry_msg is not None},
                args=(
                    rec,
                    session,
                    history_wire,
                    cancel_ev,
                    live_status_txt,
                    live_think_box,
                    live_think_txt,
                    live_answer,
                    live_prog,
                    live_steps_col,
                    live_confirm_box,
                    live_perf_txt,
                    live_perf_box,
                ),
                daemon=True,
                name="local-ai-chat",
            ).start()

    def _run_chat_stream_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        wire_messages: list[dict[str, Any]],
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_think_box: ft.Container,
        live_think_txt: ft.Text,
        live_answer: ft.Text,
        live_prog: ft.ProgressBar,
        live_steps_col: Optional[ft.Column] = None,
        live_confirm_box: Optional[ft.Container] = None,
        live_perf_txt: Optional[ft.Text] = None,
        live_perf_box: Optional[ft.Container] = None,
        *,
        direct_retry: bool = False,
    ) -> None:
        t_start = time.perf_counter()
        last_ui_push = 0.0
        saw_first_ans = False
        web_sources: list[dict[str, str]] = []
        web_query = ""
        is_img2svg = is_image_to_svg_model(rec)
        live_state = self._active_live_state
        update_pending = threading.Event()

        def _is_live_active() -> bool:
            return bool(live_state and self._active_live_state is live_state)

        def _patch_live_card() -> None:
            update_pending.clear()
            if _is_live_active() and self._chat_window_end is None:
                self._safe_update_many([live_state["card"]])

        def _refresh_live() -> None:
            # UI 忙时只排队一次，回调执行时显示最新内容，避免累积过期的重绘。
            if not update_pending.is_set():
                update_pending.set()
                self._run_on_ui(_patch_live_card)

        def _apply_live_ui(mutate_fn, *, scroll_throttle: float = 0.0, scroll_animate: bool = False, settle: bool = False) -> None:
            def _run() -> None:
                if not _is_live_active():
                    return
                mutate_fn()
                if self._chat_window_end is None:
                    self._safe_update_many([live_state["card"]])
                if scroll_throttle > 0:
                    self._scroll_messages_to_bottom(animate=scroll_animate, throttle_s=scroll_throttle)
                elif settle:
                    self._scroll_messages_to_bottom(animate=scroll_animate, settle=True)

            self._run_on_ui(_run)

        try:
            def _on_env_prog(ratio: float, msg_txt: str) -> None:
                def _m() -> None:
                    live_prog.visible = True
                    live_prog.value = ratio
                    live_status_txt.value = msg_txt

                _apply_live_ui(_m)

            if not direct_retry and not is_img2svg and self._enable_web_search and not cancel_ev.is_set():
                web_query = resolve_web_query(wire_messages)
                # 联网开关开启时，本地文件操作仍交给 Agent，避免将指令和附件路径发给搜索服务。
                if web_query and self.agent_harness._has_explicit_tool_or_action_intent(web_query):
                    raw_query = str(wire_messages[-1].get("content") or "")
                    if not re.search(r"搜索|上网|查找|联网|搜一下|查一下|最新|官网", raw_query):
                        web_query = ""
                if web_query:
                    _wq_preview = web_query[:32]
                    _apply_live_ui(lambda q=_wq_preview: setattr(live_status_txt, "value", f"正在检索「{q}」…"))
                    web_sources = search_web_context(web_query, max_results=5)
                    if cancel_ev.is_set():
                        raise InterruptedError
                    verified = release_answer(web_query, web_sources)
                    if verified or not web_sources:
                        session["messages"].append({
                            "role": "assistant", "model": "联网检索", "web_query": web_query,
                            "sources": web_sources,
                            "content": verified or f"本次没有检索到与「{web_query}」相关的资料，暂时无法核实。",
                        })
                        self.engine_service.save_sessions(self._sessions)
                        return
                    augmented_last = dict(wire_messages[-1])
                    augmented_last["content"] = format_web_search_prompt(web_query, web_sources)
                    wire_messages = [*wire_messages[:-1], augmented_last]

            if cancel_ev.is_set():
                raise InterruptedError
            if not self.engine_service.is_llama_running:
                self._ensure_engine_installed_blocking("llama_cpp", on_status=_on_env_prog, cancel_event=cancel_ev)

            def _on_loading() -> None:
                def _m() -> None:
                    live_prog.visible = True
                    live_prog.value = None
                    live_status_txt.value = "正在加载模型，请稍候…"

                _apply_live_ui(_m)

            # 同一模型的设备、上下文或并发数也可能已变更。由引擎按完整启动参数判断能否复用。
            self.engine_service.load_model(rec, desktop_chat=True, cancel_event=cancel_ev, on_loading=_on_loading)
            if cancel_ev.is_set():
                raise InterruptedError
            device_summary = str((self.engine_service.loaded_model or {}).get("llama_device_summary") or "")
            init_live_status = (
                "正在编码 2048×2048 图片并绘制矢量路径…"
                if is_img2svg
                else ("正在思考…" if self._enable_thinking and not direct_retry else "正在回复…")
            )

            def _after_load_ui() -> None:
                self._refresh_max_tokens_chip_label()
                self._safe_update_many([*self._refresh_top_status(), self.max_tokens_menu, self.context_chip])
                if not _is_live_active():
                    return
                if device_summary and live_perf_txt is not None and live_perf_box is not None:
                    live_perf_txt.value = device_summary
                    live_perf_txt.visible = live_perf_box.visible = True
                live_prog.visible = False
                live_status_txt.value = init_live_status
                if self._chat_window_end is None:
                    self._safe_update_many([live_state["card"]])

            self._run_on_ui(_after_load_ui)

            def _clean_live_preview_text(raw_ans: str) -> str:
                if not raw_ans:
                    return ""
                s = re.sub(r"<tool_call>.*?</tool_call>", "", raw_ans, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<tool_call>.*$", "", s, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<\s*[\uff5c|][^<>\n]{1,60}[\uff5c|].*$", "", s, flags=re.DOTALL)
                return s.strip()

            first_prog_cleared = False

            def _on_chunk(pkt: dict[str, Any]) -> None:
                nonlocal last_ui_push, saw_first_ans, device_summary, first_prog_cleared
                if pkt.get("context_expanding"):
                    exp_lbl = format_ctx_label(pkt["context_expanding"])

                    def _m_exp() -> None:
                        live_status_txt.value = f"正在扩展上下文，本轮需要约 {exp_lbl}…"
                        live_prog.visible = True
                        if live_perf_box is not None:
                            live_perf_box.visible = False

                    _apply_live_ui(_m_exp)
                    return
                need_clear_prog = not first_prog_cleared
                if need_clear_prog:
                    first_prog_cleared = True
                    device_summary = str((self.engine_service.loaded_model or {}).get("llama_device_summary") or "")
                if pkt.get("retry_without_thinking"):
                    last_ui_push = 0.0

                    def _m_retry() -> None:
                        if need_clear_prog and live_prog.visible:
                            live_prog.visible = False
                            self._refresh_max_tokens_chip_label()
                            self._safe_update_many([self.context_chip, self.max_tokens_menu])
                        live_status_txt.value = "未收到正文，正在关闭思考重试…"
                        live_think_box.visible = False

                    _apply_live_ui(_m_retry)
                    return
                raw_ans = pkt.get("answer") or ""
                now = time.monotonic()
                is_milestone = (last_ui_push == 0.0) or (bool(raw_ans) and not saw_first_ans) or need_clear_prog
                if not is_milestone and (now - last_ui_push) < 0.12:
                    return
                last_ui_push = now
                th = pkt.get("thinking") or ""
                ans = _clean_live_preview_text(raw_ans)
                tps = float(pkt.get("tps") or 0.0)
                tok_cnt = int(pkt.get("tokens") or 0)
                if ans:
                    saw_first_ans = True
                dev_sum_snap = device_summary
                checking_res = bool(pkt.get("checking_results"))

                def _m_chunk() -> None:
                    if need_clear_prog and live_prog.visible:
                        live_prog.visible = False
                        self._refresh_max_tokens_chip_label()
                        self._safe_update_many([self.context_chip, self.max_tokens_menu])
                    if th and not is_img2svg:
                        live_think_box.visible = True
                        live_think_txt.value = f"…{th[-600:]}" if len(th) > 600 else th
                    if ans:
                        live_answer.visible = True
                        limit = 900 if is_img2svg else 4096
                        live_answer.value = f"…{ans[-limit:]}" if len(ans) > limit else ans
                    if live_perf_txt is not None and tps > 0:
                        perf_s = (
                            f"{tps:.1f} tokens/s · 已生成 {tok_cnt} tokens"
                            if tok_cnt > 0
                            else f"{tps:.1f} tokens/s"
                        )
                        if dev_sum_snap:
                            perf_s += f" · {dev_sum_snap}"
                        live_perf_txt.value = perf_s
                        live_perf_txt.visible = True
                        if live_perf_box is not None:
                            live_perf_box.visible = True
                    if checking_res:
                        live_status_txt.value = "正在核对执行结果…"
                    elif is_img2svg:
                        live_status_txt.value = (
                            f"正在绘制矢量路径 · 已输出 {len(ans):,} 字符"
                            if ans
                            else "正在编码图片并准备矢量输出…"
                        )
                    else:
                        live_status_txt.value = "正在输出…" if ans else "正在思考…"

                _apply_live_ui(_m_chunk, scroll_throttle=0.24, scroll_animate=False)

            plan_items = []

            def _on_step_event(evt: dict[str, Any]) -> None:
                nonlocal saw_first_ans, plan_items
                if live_steps_col is None:
                    return
                steps_list = list(evt.get("steps") or [])
                cur_step = dict(evt.get("step") or {})
                if evt.get("plan"):
                    plan_items = list(evt["plan"])
                plan_snap = list(plan_items)
                ev_type = str(evt.get("type") or "")
                if ev_type in ("step_start", "step_running", "repair"):
                    saw_first_ans = False

                def _m_step() -> None:
                    rows = [self._build_agent_step_row(st) for st in steps_list[-6:]]
                    if plan_snap:
                        rows.insert(0, self._build_agent_plan(plan_snap))
                    live_steps_col.controls = rows
                    live_steps_col.visible = bool(rows)
                    if ev_type in ("step_start", "step_running"):
                        live_answer.value = ""
                        live_answer.visible = False
                        live_status_txt.value = f"执行步骤 {cur_step.get('step', 1)} · {cur_step.get('label', '')}…"
                    elif ev_type == "step_waiting":
                        live_status_txt.value = "等待安全确认…"
                    elif ev_type == "repair":
                        live_status_txt.value = "缺少执行结果，正在重新核对步骤…"
                        live_answer.visible = False
                    elif ev_type == "step_done":
                        live_status_txt.value = "正在汇总工具结果…"

                _apply_live_ui(_m_step, scroll_throttle=0.14, scroll_animate=False)

            def _on_confirm_request(ticket: ConfirmationTicket) -> None:
                if live_confirm_box is None:
                    self.agent_harness.broker.resolve(ticket.ticket_id, "deny")
                    return

                def _resolve_ticket(verdict: str) -> None:
                    live_confirm_box.visible = False
                    live_confirm_box.content = None
                    self.agent_harness.broker.resolve(ticket.ticket_id, verdict)
                    _refresh_live()

                def _m_confirm() -> None:
                    action_btns: list[ft.Control] = [
                        ft.FilledButton(
                            "允许执行",
                            icon=ft.Icons.CHECK_ROUNDED,
                            on_click=lambda _: _resolve_ticket("allow_once"),
                        ),
                    ]
                    if ticket.category_key:
                        action_btns.append(
                            ft.OutlinedButton(
                                "本会话自动允许此类",
                                icon=ft.Icons.DONE_ALL_ROUNDED,
                                on_click=lambda _: _resolve_ticket("allow_session"),
                            )
                        )
                    action_btns.append(
                        ft.TextButton(
                            "拒绝",
                            icon=ft.Icons.CLOSE_ROUNDED,
                            on_click=lambda _: _resolve_ticket("deny"),
                        )
                    )

                    live_confirm_box.content = ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.TERTIARY),
                        border_radius=8,
                        padding=10,
                        content=ft.Column(
                            controls=[
                                ft.Row(
                                    [
                                        ft.Icon(ft.Icons.SHIELD_OUTLINED, size=16, color=ft.Colors.TERTIARY),
                                        ft.Text(f"安全确认 · {ticket.risk_label}", size=12, weight=ft.FontWeight.W_600),
                                    ],
                                    spacing=6,
                                ),
                                ft.Text(ticket.summary, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ft.Container(
                                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                                    border_radius=6,
                                    padding=8,
                                    content=ft.Text(
                                        ticket.preview or "(无附加参数)",
                                        size=11,
                                        font_family=MONO_FONT_FAMILY,
                                        selectable=True,
                                    ),
                                ),
                                ft.Row(
                                    controls=action_btns,
                                    spacing=8,
                                    run_spacing=6,
                                    wrap=True,
                                ),
                            ],
                            spacing=6,
                            tight=True,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                    )
                    live_confirm_box.visible = True

                _apply_live_ui(_m_confirm, scroll_animate=True, settle=True)

            lp_cur = self.engine_service.get_launch_params(rec["id"])
            eff_max_tok = self._effective_max_tokens_for_model(rec)
            def _context_status(label: str) -> None:
                _apply_live_ui(lambda lbl=label: setattr(live_status_txt, "value", lbl))

            context = DesktopContext(session, cancel_ev, _context_status)
            prior_revision = checkpoint(session).get("revision", 0)
            if direct_retry or web_sources:
                # 网页摘要不参与 Agent 工具路由；重新回答也不会再次联网或执行工具。
                res = self.engine_service.stream_chat_completion(
                    wire_messages, temperature=float(lp_cur.get("temperature", 0.7)),
                    max_tokens=eff_max_tok, enable_thinking=self._enable_thinking and not direct_retry,
                    cancel_event=cancel_ev, on_chunk=_on_chunk, desktop_context=context,
                )
            elif not is_img2svg and str(rec.get("capability") or "chat") != "svg":
                res = self.agent_harness.run_turn(
                    wire_messages,
                    session_id=str(session.get("id") or "default"),
                    temperature=float(lp_cur.get("temperature", 0.7)),
                    max_tokens=eff_max_tok,
                    enable_thinking=self._enable_thinking,
                    cancel_event=cancel_ev,
                    on_chunk=_on_chunk,
                    on_step_event=_on_step_event,
                    on_confirm_request=_on_confirm_request,
                    desktop_context=context,
                )
            else:
                if is_img2svg:
                    try:
                        stf = float(self.svg_temp_dropdown.value or "0.0")
                        svg_temp = stf if math.isfinite(stf) else 0.0
                    except (TypeError, ValueError, OverflowError):
                        svg_temp = 0.0
                else:
                    svg_temp = float(lp_cur.get("temperature", 0.7))
                res = self.engine_service.stream_chat_completion(
                    wire_messages,
                    temperature=svg_temp,
                    max_tokens=eff_max_tok,
                    enable_thinking=False if is_img2svg else self._enable_thinking,
                    cancel_event=cancel_ev,
                    on_chunk=_on_chunk,
                )

            elapsed_s = round(time.perf_counter() - t_start, 1)
            ans_final = res["answer"] or ("*(已停止生成)*" if cancel_ev.is_set() else "")
            svg_final = str(res.get("svg_code") or "")
            svg_saved_path = ""
            if svg_final:
                try:
                    svg_saved_path = self.engine_service.save_svg_artifact(svg_final)
                except Exception:
                    svg_saved_path = ""
            tokens_val = int(res.get("tokens") or 0)
            tps_val = round(float(res.get("tps") or 0.0), 1)
            if tps_val <= 0 and tokens_val > 0 and elapsed_s > 0:
                tps_val = round(tokens_val / max(elapsed_s, 0.05), 1)
            ttft_val = round(float(res.get("ttft_ms") or 0.0), 1)
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "thinking": res["thinking"],
                "content": ans_final,
                "finish_reason": res.get("finish_reason") or "",
                "retried_without_thinking": bool(res.get("retried_without_thinking")),
                "svg_code": svg_final,
                "svg_path": svg_saved_path,
                "svg_truncated": bool(is_img2svg and not svg_final and "<svg" in ans_final.lower()),
                "sources": web_sources,
                "web_query": web_query,
                "tps": tps_val,
                "tokens": tokens_val,
                "ttft_ms": ttft_val,
                "elapsed_s": elapsed_s,
                "llama_device_summary": device_summary,
                "metrics": f"用时 {elapsed_s} 秒",
            }
            if res.get("agent_steps"):
                assistant_msg["agent_steps"] = list(res["agent_steps"])
                assistant_msg["agent_report"] = res.get("agent_report") or {}
            if checkpoint(session).get("revision", 0) > prior_revision:
                assistant_msg["compacted_messages"] = checkpoint(session)["through"]
            harvested = res.get("artifacts") or {}
            extra_files: list[str] = []
            imgs = list(harvested.get("images") or [])
            vids = list(harvested.get("videos") or [])
            auds = list(harvested.get("audios") or [])
            if imgs:
                assistant_msg["image_path"] = imgs[-1]
                extra_files.extend(imgs[:-1])
            if vids:
                assistant_msg["video_path"] = vids[-1]
                extra_files.extend(vids[:-1])
            if auds:
                assistant_msg["audio_path"] = auds[-1]
                assistant_msg["audio_kind"] = "工具产出音频"
                extra_files.extend(auds[:-1])
            extra_files.extend(list(harvested.get("files") or []))
            if extra_files:
                assistant_msg["agent_files"] = extra_files
            session["messages"].append(assistant_msg)
            self.engine_service.save_sessions(self._sessions)
        except EngineUpgradeRequiredError:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "当前模型版本较新，正在为你打开组件更新页面，点击「更新」后即可正常使用。",
            })
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
            if self._saved_page:
                run_ui = getattr(self, "_run_on_ui", None)
                if callable(run_ui):
                    run_ui(lambda: show_extension_manager(self._saved_page, self.config_service, focus="llama_cpp"))
                else:
                    show_extension_manager(self._saved_page, self.config_service, focus="llama_cpp")
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已停止)*"})
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"生成未能完成：{exc}"})
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
        finally:
            self._run_on_ui(self._finish_live_reply)

    def _finish_live_reply(self) -> None:
        self._active_live_state = None
        self._set_generating_ui(False)
        self._refresh_top_status()
        self._refresh_max_tokens_chip_label()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()
        self._scroll_messages_to_bottom(animate=False, settle=True)

    def _run_audio_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        voice: str,
        lang: str,
        speaker_path: str,
        speaker_text: str,
        music_tags: str,
        duration_sec: float,
        target_sr: int,
        audio_fmt: str,
        channels: int,
        speed: float,
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
    ) -> None:
        cap = str(rec.get("capability") or "tts")
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                def _m() -> None:
                    live_prog.value = ratio
                    live_status_txt.value = msg_txt
                    self._safe_update(self.messages_col)

                self._run_on_ui(_m)

            self._ensure_engine_installed_blocking("llama_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            if str(audio_fmt or "wav").lower() != "wav" or abs(float(speed or 1.0) - 1.0) >= 0.02:
                self._ensure_engine_installed_blocking("ffmpeg", on_status=_on_prog, cancel_event=cancel_ev)

            res = self.engine_service.generate_audio(
                rec,
                prompt,
                voice=voice,
                lang=lang,
                speaker_file=Path(speaker_path) if speaker_path else None,
                speaker_text=speaker_text,
                music_tags=music_tags,
                duration_seconds=duration_sec,
                target_sample_rate=target_sr,
                audio_format=audio_fmt,
                channels=channels,
                speed=speed,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            kind_label = "AI 音乐" if cap == "music_gen" else ("声音克隆" if res["cloned"] else "语音合成")
            out_sr = int(res.get("sample_rate") or 24000)
            out_fmt = str(res.get("format") or audio_fmt or "wav").upper()
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "audio_path": res["audio_path"],
                "audio_kind": kind_label,
                "duration_s": res["duration_s"],
                "sample_rate": out_sr,
                "channels": int(res.get("channels") or 0),
                "audio_format": out_fmt.lower(),
                "metrics": f"用时 {res['elapsed_s']} 秒 · {out_sr / 1000.0:g}kHz · {out_fmt}",
            })
            self.engine_service.save_sessions(self._sessions)
        except EngineUpgradeRequiredError as exc:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "当前语音/音乐模型需要更新本地加速组件，正在为你打开更新窗口。",
            })
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
            if self._saved_page:
                focus_key = getattr(exc, "ext_key", "llama_cpp")
                run_ui = getattr(self, "_run_on_ui", None)
                if callable(run_ui):
                    run_ui(lambda fk=focus_key: show_extension_manager(self._saved_page, self.config_service, focus=fk))
                else:
                    show_extension_manager(self._saved_page, self.config_service, focus=focus_key)
        except EngineNotInstalledError as exc:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": str(exc),
            })
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
            if self._saved_page:
                focus_key = getattr(exc, "ext_key", "ffmpeg")
                run_ui = getattr(self, "_run_on_ui", None)
                if callable(run_ui):
                    run_ui(lambda fk=focus_key: show_extension_manager(self._saved_page, self.config_service, focus=fk))
                else:
                    show_extension_manager(self._saved_page, self.config_service, focus=focus_key)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消音频生成)*"})
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"音频生成未完成：{exc}"})
            try:
                self.engine_service.save_sessions(self._sessions)
            except Exception:
                pass
        finally:
            self._run_on_ui(self._finish_live_reply)
