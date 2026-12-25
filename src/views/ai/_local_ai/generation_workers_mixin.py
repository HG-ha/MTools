# -*- coding: utf-8 -*-
"""本地 AI 视图：流式对话/Agent 思考循环、文生图、视频生成与语音/音乐后台推理线程。"""

from __future__ import annotations

from pathlib import Path
import re
import threading
import time
from typing import Any, Optional
import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.extension_manager import show_extension_manager
from components.surface import SurfaceContainer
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

    def _on_send_click(self, e=None) -> None:
        if self._is_generating or self._is_loading_model:
            return
        rec = self._active_model_record()
        if not rec:
            self._toast("请先在「模型广场」下载一款模型")
            self._switch_to_mode("market")
            return

        text = (self.prompt_input.value or "").strip()
        cap = str(rec.get("capability") or "chat")
        ref_pol = self._active_reference_policy(rec)
        is_img2svg = is_image_to_svg_model(rec)
        if is_img2svg and not self._pending_images:
            self._toast("该模型为「图转矢量 SVG」专用视觉模型，请先上传或拖入一张图片", error=True)
            if self._saved_page:
                self._saved_page.run_task(self._on_pick_images)
            return
        if cap == "video_gen" and ref_pol.get("supports_end_image") and self._pending_end_image and not self._pending_ref_images:
            self._toast("已选择尾帧图，请同时补充「首帧图」以完成首尾双帧过渡视频生成", error=True)
            return
        if not text and not self._pending_images and not self._pending_audios and not self._pending_docs:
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
        session["messages"].append(user_msg)
        self._refresh_session_list()
        self._render_current_conversation()

        cancel_ev = threading.Event()
        self._gen_cancel_event = cancel_ev
        self._set_generating_ui(True)

        clean_name = _friendly_model_name(str(rec.get("title") or ""))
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
                else ("正在思考…" if self._enable_thinking else "正在回复…")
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
        live_ans_md = ft.Markdown(
            "",
            visible=False,
            selectable=True,
            extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
            code_theme=ft.MarkdownCodeTheme.ATOM_ONE_DARK if self._is_dark_mode() else ft.MarkdownCodeTheme.ATOM_ONE_LIGHT,
        )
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
                    live_ans_md,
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
        self._render_current_conversation()
        self._safe_update()
        self._scroll_messages_to_bottom(animate=True, settle=True, force=True)

        def _parse_aligned_dim(raw_s: str, fallback: int, max_dim: int) -> int:
            try:
                v = int(float((raw_s or "").strip()))
            except ValueError:
                v = fallback
            return max(128, min(max_dim, int(round(v / 16.0)) * 16))

        if cap == "image_gen":
            res_sel = img_res_sel_for_run
            if res_sel == "auto":
                img_w, img_h = 0, 0
            elif res_sel == "custom":
                img_w = _parse_aligned_dim(self.img_custom_w_tf.value, 1024, 2560)
                img_h = _parse_aligned_dim(self.img_custom_h_tf.value, 1024, 2560)
            else:
                w_str, h_str = res_sel.split("x", 1)
                img_w, img_h = int(w_str), int(h_str)
            st_sel = str(self.steps_dropdown.value or "8").strip()
            if st_sel == "custom":
                try:
                    steps_val = max(1, min(150, int((self.img_custom_steps_tf.value or "25").strip())))
                except ValueError:
                    steps_val = 25
            else:
                steps_val = int(st_sel)
            try:
                strength_val = max(0.05, min(1.0, float(self.img_strength_dropdown.value or "0.72")))
            except ValueError:
                strength_val = 0.72
            img_fmt_val = str(self.img_format_dropdown.value or "png").strip().lower()
            threading.Thread(
                target=self._run_image_gen_worker,
                args=(rec, session, text, img_w, img_h, steps_val, ref_imgs_for_run, strength_val, cancel_ev, live_status_txt, live_prog, img_fmt_val),
                daemon=True,
                name="local-ai-imggen",
            ).start()
        elif cap == "video_gen":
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
            else:
                vw_str, vh_str = vres_sel.split("x", 1)
                vid_w, vid_h = int(vw_str), int(vh_str)
            dur_sel = vid_dur_sel_for_run
            if dur_sel == "auto":
                v_sec = 0.0
                v_frames = 0
            elif dur_sel == "custom":
                try:
                    v_sec = min(max(float((self.video_custom_sec_tf.value or "2.0").strip()), 0.3), 12.0)
                except ValueError:
                    v_sec = 2.0
                v_frames = 0
            else:
                try:
                    num_v = float(dur_sel)
                except ValueError:
                    num_v = 1.0
                # 兼容按秒数 (<=8.0 或含小数点) 与旧版按帧数 (>=9 且无小数点) 两种格式
                if "." in dur_sel or num_v <= 8.0:
                    v_sec = max(0.3, num_v)
                    v_frames = 0
                else:
                    v_sec = 0.0
                    v_frames = int(num_v)
            v_steps = int(self.video_steps_dropdown.value or "15")
            vid_fmt_val = str(self.video_format_dropdown.value or "mp4").strip().lower()
            threading.Thread(
                target=self._run_video_gen_worker,
                args=(
                    rec, session, text, vid_w, vid_h, v_sec, v_frames, v_steps,
                    ref_imgs_for_run, end_img_for_run, ref_vids_for_run, ref_auds_for_run,
                    cancel_ev, live_status_txt, live_prog, strict_vid_src, vid_fmt_val,
                ),
                daemon=True,
                name="local-ai-vidgen",
            ).start()
        elif cap in ("tts", "music_gen"):
            sel_voice_key = str(self.tts_voice_dropdown.value or "").strip() if cap == "tts" else ""
            raw_tf_voice = (self.tts_voice_tf.value or "").strip()
            if sel_voice_key == "__custom__":
                voice_val = raw_tf_voice
            elif sel_voice_key.startswith("preset:") or sel_voice_key == "__upload__":
                voice_val = ""
            elif sel_voice_key:
                voice_val = sel_voice_key
            else:
                voice_val = raw_tf_voice
            lang_val = str(self.tts_lang_dropdown.value or "")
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
                        aud_dur_sec = max(3.0, min(180.0, float((self.music_custom_dur_tf.value or "20").strip())))
                    except ValueError:
                        aud_dur_sec = 20.0
                else:
                    try:
                        aud_dur_sec = max(3.0, min(180.0, float(mdur_sel)))
                    except ValueError:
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
                        aud_spd = max(0.5, min(2.0, float((self.tts_custom_speed_tf.value or "1.1").strip())))
                    except ValueError:
                        aud_spd = 1.0
                else:
                    try:
                        aud_spd = max(0.5, min(2.0, float(spd_sel)))
                    except ValueError:
                        aud_spd = 1.0

            if sr_sel == "custom":
                try:
                    aud_sr = max(8000, min(192000, int(float(custom_sr_raw))))
                except ValueError:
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
                history_wire = [user_msg]
            else:
                sys_prompt = ROLE_PRESETS.get(self._role_key, ROLE_PRESETS["general"])[1]
                if cap == "svg":
                    sys_prompt = (
                        "You are an expert vector graphics designer. Output clean, self-contained, valid <svg>...</svg> "
                        "markup with explicit viewBox and harmonious colors."
                    )
                history_wire = [{"role": "system", "content": sys_prompt}]
                for m in session["messages"][-12:]:
                    if m.get("role") in ("user", "assistant"):
                        history_wire.append(m)

            threading.Thread(
                target=self._run_chat_stream_worker,
                args=(
                    rec,
                    session,
                    history_wire,
                    cancel_ev,
                    live_status_txt,
                    live_think_box,
                    live_think_txt,
                    live_ans_md,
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
        live_ans_md: ft.Markdown,
        live_prog: ft.ProgressBar,
        live_steps_col: Optional[ft.Column] = None,
        live_confirm_box: Optional[ft.Container] = None,
        live_perf_txt: Optional[ft.Text] = None,
        live_perf_box: Optional[ft.Container] = None,
    ) -> None:
        t_start = time.perf_counter()
        last_ui_push = 0.0
        saw_first_ans = False
        web_sources: list[dict[str, str]] = []
        is_img2svg = is_image_to_svg_model(rec)
        try:
            def _on_env_prog(ratio: float, msg_txt: str) -> None:
                live_prog.visible = True
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            if (not is_img2svg) and self._enable_web_search and wire_messages and wire_messages[-1].get("role") == "user":
                user_query = str(wire_messages[-1].get("content") or "").strip()
                if user_query:
                    live_status_txt.value = "正在联网搜索实时网页…"
                    self._safe_update(self.messages_col)
                    web_sources = search_web_context(user_query, max_results=5)
                    if web_sources:
                        augmented_last = dict(wire_messages[-1])
                        augmented_last["content"] = format_web_search_prompt(user_query, web_sources)
                        wire_messages = [*wire_messages[:-1], augmented_last]

            self._ensure_engine_installed_blocking("llama_cpp", on_status=_on_env_prog, cancel_event=cancel_ev)

            loaded = self.engine_service.loaded_model
            if not (self.engine_service.is_llama_running and loaded and loaded.get("id") == rec.get("id")):
                live_prog.visible = True
                live_prog.value = None
                live_status_txt.value = "首次加载模型至内存，请稍候…"
                self._safe_update(self.messages_col)
                self.engine_service.load_model(rec)
                self._refresh_top_status()
                self._safe_update()

            live_prog.visible = False
            live_status_txt.value = (
                "正在编码 2048×2048 图片并绘制矢量路径…"
                if is_img2svg
                else ("正在思考…" if self._enable_thinking else "正在回复…")
            )
            self._safe_update(self.messages_col)

            def _clean_live_preview_text(raw_ans: str) -> str:
                if not raw_ans:
                    return ""
                s = re.sub(r"<tool_call>.*?</tool_call>", "", raw_ans, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<tool_call>.*$", "", s, flags=re.DOTALL | re.IGNORECASE)
                s = re.sub(r"<\s*[\uff5c|][^<>\n]{1,60}[\uff5c|].*$", "", s, flags=re.DOTALL)
                return s.strip()

            def _on_chunk(pkt: dict[str, Any]) -> None:
                nonlocal last_ui_push, saw_first_ans
                th = pkt.get("thinking") or ""
                ans = _clean_live_preview_text(pkt.get("answer") or "")
                tps = float(pkt.get("tps") or 0.0)
                tok_cnt = int(pkt.get("tokens") or 0)
                now = time.monotonic()
                is_milestone = (last_ui_push == 0.0) or (bool(ans) and not saw_first_ans)
                if not is_milestone and (now - last_ui_push) < (0.12 if is_img2svg else 0.045):
                    return
                last_ui_push = now
                if th and not is_img2svg:
                    live_think_box.visible = True
                    live_think_txt.value = f"…{th[-600:]}" if len(th) > 600 else th
                if ans:
                    saw_first_ans = True
                    live_ans_md.visible = True
                    if is_img2svg:
                        tail = ans[-900:] if len(ans) > 900 else ans
                        prefix = "<!-- 实时生成中，完成后自动渲染矢量预览 -->\n" if len(ans) > 900 else ""
                        live_ans_md.value = f"```xml\n{prefix}{tail}\n```"
                    else:
                        live_ans_md.value = ans
                if live_perf_txt is not None and tps > 0:
                    live_perf_txt.value = (
                        f"{tps:.1f} tokens/s · 已生成 {tok_cnt} tokens"
                        if tok_cnt > 0
                        else f"{tps:.1f} tokens/s"
                    )
                    live_perf_txt.visible = True
                    if live_perf_box is not None:
                        live_perf_box.visible = True
                if is_img2svg:
                    live_status_txt.value = (
                        f"正在绘制矢量路径 · 已输出 {len(ans):,} 字符"
                        if ans
                        else "正在编码图片并准备矢量输出…"
                    )
                else:
                    live_status_txt.value = "正在输出…" if ans else "正在思考…"
                self._safe_update(self.messages_col)
                self._scroll_messages_to_bottom(animate=False, throttle_s=0.14)

            def _on_step_event(evt: dict[str, Any]) -> None:
                nonlocal saw_first_ans
                if live_steps_col is None:
                    return
                steps_list = list(evt.get("steps") or [])
                cur_step = evt.get("step") or {}
                live_steps_col.controls = [self._build_agent_step_row(st) for st in steps_list]
                live_steps_col.visible = bool(steps_list)
                ev_type = str(evt.get("type") or "")
                if ev_type in ("step_start", "step_running"):
                    saw_first_ans = False
                    live_ans_md.value = ""
                    live_ans_md.visible = False
                    live_status_txt.value = f"执行步骤 {cur_step.get('step', 1)} · {cur_step.get('label', '')}…"
                elif ev_type == "step_waiting":
                    live_status_txt.value = "等待安全确认…"
                elif ev_type == "step_done":
                    live_status_txt.value = "正在汇总工具结果…"
                self._safe_update(self.messages_col)
                self._scroll_messages_to_bottom(animate=False, throttle_s=0.14)

            def _on_confirm_request(ticket: ConfirmationTicket) -> None:
                if live_confirm_box is None:
                    self.agent_harness.broker.resolve(ticket.ticket_id, "deny")
                    return

                def _resolve_ticket(verdict: str) -> None:
                    live_confirm_box.visible = False
                    live_confirm_box.content = None
                    self.agent_harness.broker.resolve(ticket.ticket_id, verdict)
                    self._safe_update(self.messages_col)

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
                self._safe_update(self.messages_col)
                self._scroll_messages_to_bottom(animate=True, settle=True)

            lp_cur = self.engine_service.get_launch_params(rec["id"])
            eff_max_tok = self._effective_max_tokens_for_model(rec)
            if str(rec.get("capability") or "chat") != "svg":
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
                )
            else:
                if is_img2svg:
                    try:
                        svg_temp = float(self.svg_temp_dropdown.value or "0.0")
                    except (TypeError, ValueError):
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
                "svg_code": svg_final,
                "svg_path": svg_saved_path,
                "svg_truncated": bool(is_img2svg and not svg_final and "<svg" in ans_final.lower()),
                "sources": web_sources,
                "tps": tps_val,
                "tokens": tokens_val,
                "ttft_ms": ttft_val,
                "elapsed_s": elapsed_s,
                "metrics": f"用时 {elapsed_s} 秒",
            }
            if res.get("agent_steps"):
                assistant_msg["agent_steps"] = list(res["agent_steps"])
            harvested = res.get("artifacts") or {}
            extra_files: list[str] = []
            imgs = list(harvested.get("images") or [])
            vids = list(harvested.get("videos") or [])
            auds = list(harvested.get("audios") or [])
            if imgs:
                assistant_msg["image_path"] = imgs[0]
                extra_files.extend(imgs[1:])
            if vids:
                assistant_msg["video_path"] = vids[0]
                extra_files.extend(vids[1:])
            if auds:
                assistant_msg["audio_path"] = auds[0]
                assistant_msg["audio_kind"] = "工具产出音频"
                extra_files.extend(auds[1:])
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
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus="llama_cpp")
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已停止)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"生成未能完成：{exc}"})
        finally:
            self._active_live_state = None
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()
            self._scroll_messages_to_bottom(animate=False, settle=True)

    def _run_image_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        width: int,
        height: int,
        steps: int,
        ref_imgs: list[str],
        strength: float,
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
        output_format: str = "png",
    ) -> None:
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("sd_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            live_prog.value = 0.08
            live_status_txt.value = "正在规整参考素材并绘制画面…" if ref_imgs else "正在绘制画面…"
            self._safe_update(self.messages_col)

            def _on_draw_prog(ratio: float, raw_msg: str) -> None:
                pct = int(max(2.0, min(98.0, ratio * 100.0)))
                live_prog.value = ratio
                live_status_txt.value = (raw_msg or "").strip() or f"正在绘制画面（{pct}%）…"
                self._safe_update(self.messages_col)

            res = self.engine_service.generate_image(
                rec,
                prompt,
                width=width,
                height=height,
                steps=steps,
                seed=-1,
                init_image=Path(ref_imgs[0]) if len(ref_imgs) == 1 else None,
                ref_images=[Path(p) for p in ref_imgs] if ref_imgs else None,
                strength=strength,
                output_format=output_format,
                cancel_event=cancel_ev,
                on_progress=_on_draw_prog,
            )
            out_img_fmt = str(res.get("format") or Path(res["image_path"]).suffix.lstrip(".") or "png").upper()
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "image_path": res["image_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒 · {res['width']}×{res['height']} · {res['steps']}步 · {out_img_fmt}",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消绘画)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"绘画未能完成：{exc}"})
        finally:
            self._active_live_state = None
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()
            self._scroll_messages_to_bottom(animate=False, settle=True)

    def _run_video_gen_worker(
        self,
        rec: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        width: int,
        height: int,
        duration_sec: float,
        frames: int,
        steps: int,
        ref_imgs: list[str],
        end_img: str,
        ref_vids: list[str],
        ref_auds: list[str],
        cancel_ev: threading.Event,
        live_status_txt: ft.Text,
        live_prog: ft.ProgressBar,
        strict_source_size: bool = False,
        output_format: str = "mp4",
    ) -> None:
        try:
            def _on_prog(ratio: float, msg_txt: str) -> None:
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

            self._ensure_engine_installed_blocking("sd_cpp", on_status=_on_prog, cancel_event=cancel_ev)
            live_prog.value = 0.08
            live_status_txt.value = "正在规整参考素材并合成动态视频画面（运算量较大，请稍候）…"
            self._safe_update(self.messages_col)

            pol = self._active_reference_policy(rec)
            v_mode = str(pol.get("mode") or "")
            res = self.engine_service.generate_video(
                rec,
                prompt,
                width=width,
                height=height,
                duration_seconds=duration_sec,
                video_frames=frames,
                steps=steps,
                init_image=(Path(ref_imgs[0]) if (ref_imgs and v_mode != "ref2va") else None),
                end_image=(Path(end_img) if end_img else None),
                ref_images=([Path(p) for p in ref_imgs] if (ref_imgs and v_mode == "ref2va") else None),
                ref_videos=([Path(p) for p in ref_vids] if (ref_vids and v_mode == "ref2va") else None),
                ref_audios=([Path(p) for p in ref_auds] if (ref_auds and v_mode == "ref2va") else None),
                driving_audio=(Path(ref_auds[0]) if (ref_auds and v_mode == "speech_to_video") else None),
                control_video=(Path(ref_vids[0]) if (ref_vids and v_mode == "control_video") else None),
                strict_source_size=strict_source_size,
                output_format=output_format,
                cancel_event=cancel_ev,
                on_progress=_on_prog,
            )
            out_dur = res.get("duration_s") or round(int(res.get("frames", 17)) / 16.0, 1)
            out_frames = res.get("frames", frames or 17)
            out_fps = res.get("fps", 16)
            out_w = res.get("width", width)
            out_h = res.get("height", height)
            out_vid_fmt = str(res.get("format") or Path(res["video_path"]).suffix.lstrip(".") or "mp4").upper()
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": "",
                "video_path": res["video_path"],
                "metrics": f"用时 {res['elapsed_s']} 秒 · {out_w}×{out_h} · {out_dur}秒 ({out_frames}帧·{out_fps}fps) · {out_vid_fmt}",
            })
            self.engine_service.save_sessions(self._sessions)
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消视频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"视频生成未完成：{exc}"})
        finally:
            self._active_live_state = None
            self._set_generating_ui(False)
            self._refresh_top_status()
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
                live_prog.value = ratio
                live_status_txt.value = msg_txt
                self._safe_update(self.messages_col)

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
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus=getattr(exc, "ext_key", "llama_cpp"))
        except EngineNotInstalledError as exc:
            session["messages"].append({
                "role": "assistant",
                "model": _friendly_model_name(rec["title"]),
                "content": str(exc),
            })
            if self._saved_page:
                show_extension_manager(self._saved_page, self.config_service, focus=getattr(exc, "ext_key", "ffmpeg"))
        except InterruptedError:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": "*(已取消音频生成)*"})
        except Exception as exc:
            session["messages"].append({"role": "assistant", "model": _friendly_model_name(rec["title"]), "content": f"音频生成未完成：{exc}"})
        finally:
            self._active_live_state = None
            self._set_generating_ui(False)
            self._refresh_top_status()
            self._render_current_conversation()
            self._safe_update()
            self._scroll_messages_to_bottom(animate=False, settle=True)
