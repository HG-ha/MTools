# -*- coding: utf-8 -*-
"""本地 AI 视图：多模态输入栏自适应切换、参考槽位配额校验、圈选标注回填与拖拽附件管理。"""

from __future__ import annotations

from pathlib import Path
import hashlib
import io
import re
import sys
import threading
import time
import uuid
from typing import Any, Optional
import flet as ft
from components.media_previewer import (
    close_media_preview,
    open_image_preview,
    open_media_preview,
    open_svg_preview,
    open_video_preview,
    wrap_preview_trigger,
)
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
from services.model_store import ACTIVE_DOWNLOAD_STATES
from services._local_ai_engine.desktop_context import DesktopContext, checkpoint
from utils.lifecycle import close_dialog
from ._compat import pick_files
from .helpers import (
    _friendly_model_name,
    delete_voice_preset,
    format_embedded_voice_option,
    list_saved_voice_presets,
    save_voice_preset,
)


class LocalAiComposerAttachmentsMixin:
    """本地 AI 视图：多模态输入栏自适应切换、参考槽位配额校验、圈选标注回填与拖拽附件管理。"""

    def _refresh_top_status(self) -> list[ft.Control]:
        dirty: list[ft.Control] = []
        loaded = self.engine_service.loaded_model
        is_running = bool(loaded and self.engine_service.is_llama_running)
        if self._active_mode == "server" and hasattr(self, "compute_policy_txt"):
            summary = self._format_compute_policy_summary()
            if self.compute_policy_txt.value != summary:
                self.compute_policy_txt.value = summary
                dirty.append(self.compute_policy_txt)
        new_load_dis = self._is_loading_model or self._is_generating
        if self.load_btn.visible != is_running or self.load_btn.disabled != new_load_dis:
            self.load_btn.visible = is_running
            self.load_btn.disabled = new_load_dis
            dirty.append(self.load_btn)

        unfinished = self.gguf_service.list_unfinished_tasks()
        active = [t for t in unfinished if t.state in ("queued", "downloading")]
        if active:
            lead = active[0]
            pct = int(lead.progress * 100)
            spd = f" · {lead.speed_mbps} MB/s" if lead.speed_mbps > 0 and lead.state == "downloading" else ""
            cnt_prefix = f"下载中 ({len(active)})" if len(active) > 1 else f"下载中 {_friendly_model_name(lead.title)[:12]}"
            new_icon_name = ft.Icons.DOWNLOADING_ROUNDED
            new_fg = ft.Colors.ON_PRIMARY_CONTAINER
            new_bg = ft.Colors.PRIMARY_CONTAINER
            new_txt = f"{cnt_prefix} · {pct}%{spd}"
            if not self.top_dl_pill_btn.visible or self.top_dl_pill_btn.bgcolor != new_bg:
                self._top_dl_icon.icon = new_icon_name
                self._top_dl_icon.color = new_fg
                self._top_dl_txt.value = new_txt
                self._top_dl_txt.color = new_fg
                self.top_dl_pill_btn.bgcolor = new_bg
                self.top_dl_pill_btn.visible = True
                dirty.append(self.top_dl_pill_btn)
            else:
                if self._top_dl_icon.icon != new_icon_name or self._top_dl_icon.color != new_fg:
                    self._top_dl_icon.icon = new_icon_name
                    self._top_dl_icon.color = new_fg
                    dirty.append(self._top_dl_icon)
                if self._top_dl_txt.value != new_txt or self._top_dl_txt.color != new_fg:
                    self._top_dl_txt.value = new_txt
                    self._top_dl_txt.color = new_fg
                    dirty.append(self._top_dl_txt)
        elif unfinished and self._active_mode != "installed":
            new_icon_name = ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED
            new_fg = ft.Colors.ON_SURFACE_VARIANT
            new_bg = ft.Colors.SURFACE_CONTAINER_HIGH
            new_txt = f"{len(unfinished)} 项下载待续传"
            if (
                not self.top_dl_pill_btn.visible
                or self.top_dl_pill_btn.bgcolor != new_bg
                or self._top_dl_txt.value != new_txt
            ):
                self._top_dl_icon.icon = new_icon_name
                self._top_dl_icon.color = new_fg
                self._top_dl_txt.value = new_txt
                self._top_dl_txt.color = new_fg
                self.top_dl_pill_btn.bgcolor = new_bg
                self.top_dl_pill_btn.visible = True
                dirty.append(self.top_dl_pill_btn)
        else:
            if self.top_dl_pill_btn.visible:
                self.top_dl_pill_btn.visible = False
                dirty.append(self.top_dl_pill_btn)
        if hasattr(self, "_refresh_gen_queue_pill"):
            dirty.extend(self._refresh_gen_queue_pill())
        if dirty and hasattr(self, "_apply_top_bar_responsive_layout"):
            if self._apply_top_bar_responsive_layout(do_update=False):
                dirty.append(self.mode_tabs)
        return dirty

    def _refresh_installed_dropdown(self, *, initial: bool = False) -> None:
        models = self.gguf_service.list_installed_models()
        opts: list[ft.dropdown.Option] = []
        ids: list[str] = []
        for m in models:
            mid = str(m["id"])
            ids.append(mid)
            clean_name = _friendly_model_name(str(m.get("title") or mid))
            opts.append(ft.dropdown.Option(mid, clean_name))

        self.model_dropdown.options = opts
        self.model_dropdown.visible = bool(opts) and (self._active_mode == "studio")
        cur_sess = self._current_session()
        sess_mid = str(cur_sess.get("model_id") or "").strip()
        if initial and sess_mid in ids:
            self._selected_model_id = sess_mid
            self.model_dropdown.value = sess_mid
        elif self._selected_model_id in ids:
            self.model_dropdown.value = self._selected_model_id
            if not sess_mid:
                cur_sess["model_id"] = self._selected_model_id
        elif ids:
            self._selected_model_id = ids[0]
            self.model_dropdown.value = ids[0]
            cur_sess["model_id"] = ids[0]
            if not initial:
                self.config_service.set_config_value("local_ai_selected_model_id", self._selected_model_id)
        else:
            self._selected_model_id = ""
            self.model_dropdown.value = None

    def _on_model_select(self, e) -> None:
        new_id = str(self.model_dropdown.value or "")
        if not new_id or new_id == self._selected_model_id:
            return
        self._selected_model_id = new_id
        cur_sess = self._current_session()
        cur_sess["model_id"] = new_id
        self.engine_service.save_sessions(self._sessions)
        self.config_service.set_config_value("local_ai_selected_model_id", new_id)
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._render_current_conversation()
        self._safe_update()

    def _on_toggle_load_click(self, e=None) -> None:
        if self._is_generating or self._is_loading_model:
            return
        if self.engine_service.loaded_model:
            if not self.engine_service.unload_model(force=False):
                self._toast("当前模型仍在推理，请等任务完成后再释放内存")
                return
            self._refresh_top_status()
            self._toast("已关闭后台模型并释放内存")
            self._safe_update()

    def _on_bind_global_ai_for_model(self, model_id: str) -> None:
        if self._is_generating or self._is_loading_model:
            self._toast("请先停止当前任务，再切换默认模型")
            return
        rec = self.gguf_service.get_installed_model(model_id)
        if not rec:
            return

        def _worker() -> None:
            try:
                self._ensure_engine_installed_blocking("llama_cpp")
                self.engine_service.load_model(rec)
                self.engine_service.bind_as_default_mtools_ai()

                def _done_ui() -> None:
                    self._refresh_top_status()
                    self._render_installed_list()
                    self._toast(f"已将「{_friendly_model_name(rec['title'])}」设为软件内翻译与字幕默认 AI")
                    self._safe_update()

                self._run_on_ui(_done_ui)
            except Exception as exc:
                self._toast(f"设置失败：{exc}", error=True)

        threading.Thread(target=_worker, daemon=True, name="bind-default-ai").start()

    def _ensure_engine_installed_blocking(
        self,
        ext_key: str,
        *,
        on_status=None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """若本地尚未准备对应推理组件，自动在后台下载配置并实时回报简洁进度。"""
        info = self.ext_store.inspect(ext_key)
        if info.state in ("installed", "external") and info.path:
            return

        job = self.ext_store.start(ext_key)
        while job.state in ACTIVE_DOWNLOAD_STATES:
            if cancel_event and cancel_event.is_set():
                self.ext_store.cancel(ext_key)
                raise InterruptedError("已取消操作")
            if callable(on_status):
                pct = int(max(1.0, min(99.0, job.progress * 100.0)))
                on_status(job.progress, f"首次使用，正在自动准备本地加速环境（{pct}%）…")
            time.sleep(0.2)

        if job.state != "complete":
            raise RuntimeError(job.message or "自动准备运行环境未完成，请检查网络连接后重试")

    def _enforce_pending_limits_for_policy(self, policy: dict[str, Any]) -> None:
        """切换模型后自动收敛待发送附件队列至新模型的参考上限，防止跨模型残留超额/不兼容素材。"""
        cap = str(policy.get("capability") or "chat")
        max_imgs = int(policy.get("max_images") or 0)
        max_vids = int(policy.get("max_videos") or 0)
        max_auds = int(policy.get("max_audios") or 0)
        max_docs = int(policy.get("max_docs") or 0)

        if cap in ("image_gen", "video_gen"):
            ref_cap = 1 if policy.get("supports_end_image") else max_imgs
            if ref_cap <= 0:
                self._pending_ref_images.clear()
            elif len(self._pending_ref_images) > ref_cap:
                self._pending_ref_images = self._pending_ref_images[:ref_cap]
            if not policy.get("supports_end_image"):
                self._pending_end_image = ""
            if max_vids <= 0:
                self._pending_ref_videos.clear()
            elif len(self._pending_ref_videos) > max_vids:
                self._pending_ref_videos = self._pending_ref_videos[:max_vids]
            if max_auds <= 0:
                self._pending_ref_audios.clear()
            elif len(self._pending_ref_audios) > max_auds:
                self._pending_ref_audios = self._pending_ref_audios[:max_auds]
        else:
            self._pending_ref_images.clear()
            self._pending_end_image = ""
            self._pending_ref_videos.clear()
            self._pending_ref_audios.clear()
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            cur_vids = [p for p in self._pending_images if Path(p).suffix.lower() in _v_exts]
            cur_imgs = [p for p in self._pending_images if Path(p).suffix.lower() not in _v_exts]
            if max_imgs > 0:
                cur_imgs = cur_imgs[:max_imgs]
            else:
                cur_imgs = []
            if max_vids > 0:
                cur_vids = cur_vids[:max_vids]
            else:
                cur_vids = []
            self._pending_images = cur_imgs + cur_vids
            if max_auds <= 0:
                self._pending_audios.clear()
            elif len(self._pending_audios) > max_auds:
                self._pending_audios = self._pending_audios[:max_auds]
            if max_docs <= 0:
                self._pending_docs.clear()
            elif len(self._pending_docs) > max_docs:
                self._pending_docs = self._pending_docs[:max_docs]

        if cap != "tts" or max_auds <= 0:
            self._pending_speaker_audio = ""

    def _sync_dynamic_media_resolution_options(self) -> None:
        """仅在挂载了参考图/参考视频/参考音频时动态开放「跟随原图 / 跟随参考」选项，并保留用户当前已选的固定或自定义参数。"""
        # 1. AI 绘画分辨率
        has_img_ref = bool(self._pending_ref_images)
        if has_img_ref:
            src_wh = probe_media_dimensions(self._pending_ref_images[0])
            auto_lbl = f"跟随原图 ({src_wh[0]} × {src_wh[1]})" if src_wh else "跟随原图尺寸"
            self.aspect_dropdown.options = [
                ft.dropdown.Option("auto", auto_lbl),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts],
            ]
            cur_img_v = str(self.aspect_dropdown.value or "").strip()
            if not cur_img_v:
                self.aspect_dropdown.value = self._saved_t2i_res
                cur_img_v = self._saved_t2i_res
            is_ci = cur_img_v == "custom"
            self.img_custom_w_tf.visible = is_ci
            self.img_custom_h_tf.visible = is_ci
        else:
            self.aspect_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_img_size_opts]
            if str(self.aspect_dropdown.value or "") in ("", "auto"):
                self.aspect_dropdown.value = self._saved_t2i_res
            is_ci = str(self.aspect_dropdown.value or "") == "custom"
            self.img_custom_w_tf.visible = is_ci
            self.img_custom_h_tf.visible = is_ci

        # 2. AI 视频分辨率
        has_vid_vis = bool(self._pending_ref_videos or self._pending_ref_images or self._pending_end_image)
        if has_vid_vis:
            rec_cur = self._active_model_record()
            aw, ah, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=rec_cur,
                ref_images=self._pending_ref_images,
                end_image=self._pending_end_image or None,
                ref_videos=self._pending_ref_videos,
                strict_source_size=False,
            )
            sw, sh, _ = resolve_adaptive_media_dimensions(
                capability="video_gen",
                model_record=rec_cur,
                ref_images=self._pending_ref_images,
                end_image=self._pending_end_image or None,
                ref_videos=self._pending_ref_videos,
                strict_source_size=True,
            )
            self.video_aspect_dropdown.options = [
                ft.dropdown.Option("auto", f"跟随参考比例 ({aw} × {ah})"),
                ft.dropdown.Option("match_source", f"严格原尺寸 ({sw} × {sh})"),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts],
            ]
            cur_vid_v = str(self.video_aspect_dropdown.value or "").strip()
            if not cur_vid_v:
                self.video_aspect_dropdown.value = self._saved_t2v_res
                cur_vid_v = self._saved_t2v_res
            is_cv = cur_vid_v == "custom"
            self.vid_custom_w_tf.visible = is_cv
            self.vid_custom_h_tf.visible = is_cv
        else:
            self.video_aspect_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_vid_size_opts]
            if str(self.video_aspect_dropdown.value or "") in ("", "auto", "match_source"):
                self.video_aspect_dropdown.value = self._saved_t2v_res
            is_cv = str(self.video_aspect_dropdown.value or "") == "custom"
            self.vid_custom_w_tf.visible = is_cv
            self.vid_custom_h_tf.visible = is_cv

        # 3. AI 视频时长（仅在挂载了参考视频/控制视频/参考或驱动音频时开放「跟随参考时长」）
        has_vid_time = bool(self._pending_ref_videos or self._pending_ref_audios)
        if has_vid_time:
            self.video_frames_dropdown.options = [
                ft.dropdown.Option("auto", "跟随参考音视频时长"),
                *[ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts],
            ]
            cur_dur_v = str(self.video_frames_dropdown.value or "").strip()
            if not cur_dur_v:
                self.video_frames_dropdown.value = self._saved_t2v_dur
                cur_dur_v = self._saved_t2v_dur
            self.video_custom_sec_tf.visible = cur_dur_v == "custom"
        else:
            self.video_frames_dropdown.options = [ft.dropdown.Option(k, v) for k, v in self._fixed_vid_dur_opts]
            if str(self.video_frames_dropdown.value or "") in ("", "auto"):
                self.video_frames_dropdown.value = self._saved_t2v_dur
            self.video_custom_sec_tf.visible = str(self.video_frames_dropdown.value or "") == "custom"

    def _update_reference_button_badges(self, policy: Optional[dict[str, Any]] = None) -> None:
        self._sync_dynamic_media_resolution_options()
        pol = policy if policy is not None else self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        mode = str(pol.get("mode") or "")
        max_imgs = int(pol.get("max_images") or 0)
        max_vids = int(pol.get("max_videos") or 0)
        max_auds = int(pol.get("max_audios") or 0)
        max_docs = int(pol.get("max_docs") or 0)

        if cap == "image_gen":
            self.init_img_btn.visible = max_imgs > 0
            n_ref = len(self._pending_ref_images)
            if pol.get("image_role") == "ref_images":
                self.init_img_btn.content = f"参考图 ({n_ref}/{max_imgs})" if n_ref > 0 else f"参考图 (最多{max_imgs}张)"
                self.init_img_btn.tooltip = str(pol.get("summary") or "")
                base_hint = "多图参考：可同时传角色/风格/构图"
            elif max_imgs == 1:
                self.init_img_btn.content = "参考底图 (已选1/1)" if n_ref > 0 else "参考底图 (限1张)"
                self.init_img_btn.tooltip = str(pol.get("summary") or "")
                base_hint = "单底图重绘" if mode != "z_image_init" else "Z-Image 限 1 张底图重绘"
            else:
                base_hint = "纯文生图模型（不支持参考图）"
            if n_ref > 0:
                cur_img_res = str(self.aspect_dropdown.value or self._saved_t2i_res)
                if cur_img_res == "auto":
                    src_wh = probe_media_dimensions(self._pending_ref_images[0])
                    if src_wh is not None:
                        base_hint = f"{base_hint} · 输出保持原图尺寸 {src_wh[0]}×{src_wh[1]}"
                else:
                    res_lbl = "自定义尺寸" if cur_img_res == "custom" else cur_img_res.replace("x", "×")
                    base_hint = f"{base_hint} · 保留 {res_lbl}（可选「跟随原图」）"
            self.img_ref_hint_txt.value = base_hint
            supports_strength = bool(pol.get("supports_strength"))
            self.img_strength_dropdown.visible = supports_strength
            self.img_strength_dropdown.disabled = n_ref <= 0
            self.img_strength_dropdown.tooltip = (
                "挂载参考底图后可调整重绘幅度" if n_ref <= 0 else "数值越大改动越多，越小越保留原图构图"
            )

        elif cap == "video_gen":
            n_ref_i = len(self._pending_ref_images)
            n_ref_v = len(self._pending_ref_videos)
            n_ref_a = len(self._pending_ref_audios)
            has_end = bool(self._pending_end_image)
            self.video_init_btn.visible = max_imgs > 0
            self.video_end_btn.visible = bool(pol.get("supports_end_image"))
            self.video_ref_vid_btn.visible = max_vids > 0
            self.video_ref_aud_btn.visible = max_auds > 0

            if mode == "ref2va":
                self.video_init_btn.content = f"参考图 ({n_ref_i}/{max_imgs})"
                self.video_ref_vid_btn.content = f"参考视频 ({n_ref_v}/{max_vids})"
                self.video_ref_aud_btn.content = f"参考音频 ({n_ref_a}/{max_auds})"
                self.vid_ref_hint_txt.value = "Ref2VA 全模态参考（提示词可用 <Picture 1> <Video 1> 指代）"
            elif mode == "first_last_frame":
                self.video_init_btn.content = "首帧图 (已选)" if n_ref_i > 0 else "首帧图"
                self.video_end_btn.content = "尾帧图 (已选)" if has_end else "尾帧图"
                self.vid_ref_hint_txt.value = "首尾双帧过渡（限首帧+尾帧各1张，不支持参考视频）"
            elif mode == "speech_to_video":
                self.video_init_btn.content = "人物首帧 (已选)" if n_ref_i > 0 else "人物首帧"
                self.video_ref_aud_btn.content = "驱动音频 (已选)" if n_ref_a > 0 else "驱动音频 (≤30s)"
                self.vid_ref_hint_txt.value = "S2V 语音驱动（1张人物图 + 1段音频）"
            elif mode == "control_video":
                self.video_init_btn.content = "首帧图 (已选)" if n_ref_i > 0 else "首帧图"
                self.video_ref_vid_btn.content = "控制视频 (已选)" if n_ref_v > 0 else "控制视频 (≤12s)"
                self.vid_ref_hint_txt.value = "动作控制（视频自动转兼容帧序列）"
            elif mode == "t2v_only":
                self.vid_ref_hint_txt.value = "纯文生视频（不支持参考素材）"
            else:
                self.video_init_btn.content = "首帧图 (已选1/1)" if n_ref_i > 0 else "首帧图 (限1张)"
                self.vid_ref_hint_txt.value = ""

            vres_mode = str(self.video_aspect_dropdown.value or self._saved_t2v_res)
            if n_ref_v > 0 or n_ref_i > 0 or has_end:
                if vres_mode in ("auto", "match_source"):
                    vw, vh, _ = resolve_adaptive_media_dimensions(
                        capability="video_gen",
                        model_record=self._active_model_record(),
                        ref_images=self._pending_ref_images,
                        end_image=self._pending_end_image or None,
                        ref_videos=self._pending_ref_videos,
                        strict_source_size=(vres_mode == "match_source"),
                    )
                    sz_note = f"跟随目标输出 {vw}×{vh}"
                else:
                    res_lbl = "自定义尺寸" if vres_mode == "custom" else vres_mode.replace("x", "×")
                    sz_note = f"保留 {res_lbl}（可选「跟随参考」）"
                self.vid_ref_hint_txt.value = f"{self.vid_ref_hint_txt.value} · {sz_note}" if self.vid_ref_hint_txt.value else sz_note

            for b in (self.video_init_btn, self.video_end_btn, self.video_ref_vid_btn, self.video_ref_aud_btn):
                b.tooltip = str(pol.get("summary") or "")

        else:
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            n_v = sum(1 for p in self._pending_images if Path(p).suffix.lower() in _v_exts)
            n_i = len(self._pending_images) - n_v
            if mode == "img2svg":
                self.attach_img_btn.content = "已选图片 (1/1)" if n_i > 0 else "上传图片 (限1张)"
            elif max_imgs > 0:
                base_lbl = "图片/视频" if max_vids > 0 else "图片"
                if n_i > 0 or n_v > 0:
                    cnt_s = f"{n_i}/{max_imgs}" + (f" · 视频{n_v}/{max_vids}" if max_vids > 0 and n_v > 0 else "")
                    self.attach_img_btn.content = f"{base_lbl} ({cnt_s})"
                else:
                    self.attach_img_btn.content = f"{base_lbl} (≤{max_imgs})"
            else:
                self.attach_img_btn.content = "图片"
            self.attach_img_btn.tooltip = str(pol.get("summary") or "")

            self.attach_audio_btn.visible = (cap not in ("image_gen", "video_gen", "tts", "music_gen")) and (max_auds > 0)
            if self.attach_audio_btn.visible:
                n_a = len(self._pending_audios)
                self.attach_audio_btn.content = f"语音 ({n_a}/{max_auds})" if n_a > 0 else f"语音 (≤{max_auds})"
                self.attach_audio_btn.tooltip = f"添加语音输入（最多 {max_auds} 段，单段 ≤60 秒，自动转 16kHz WAV）"

            if max_docs > 0:
                n_d = len(self._pending_docs)
                self.attach_doc_btn.content = f"文档 ({n_d}/{max_docs})" if n_d > 0 else "文档"
                self.attach_doc_btn.tooltip = f"添加 PDF / Word / 代码文本（单轮最多 {max_docs} 份）"

    def _sync_composer_for_capability(self) -> None:
        rec = self._active_model_record()
        io_spec = resolve_model_io_modalities(rec) if rec else {"capability": self._active_capability(), "inputs": ["文字"], "outputs": ["文字"]}
        ref_policy = self._active_reference_policy(rec)
        self._enforce_pending_limits_for_policy(ref_policy)
        cap = str(io_spec.get("capability") or self._active_capability())
        in_mods = io_spec.get("inputs") or ["文字"]

        is_img_gen = cap == "image_gen"
        is_vid_gen = cap == "video_gen"
        is_tts = cap == "tts"
        is_music = cap == "music_gen"
        is_img2svg = bool(rec and is_image_to_svg_model(rec))
        is_vision = "图片" in in_mods and cap in ("vision", "chat")
        supports_vid_in = "视频" in in_mods and is_vision
        is_media_gen = cap in ("image_gen", "video_gen", "tts", "music_gen")

        self.image_gen_bar.visible = is_img_gen
        self.video_gen_bar.visible = is_vid_gen
        self.tts_bar.visible = is_tts
        supports_spk_clone = is_tts and (int(ref_policy.get("max_audios") or 0) > 0)
        self.pick_speaker_btn.visible = supports_spk_clone
        self.pick_speaker_btn.content = "更换参考人声 (1/1)" if self._pending_speaker_audio else "上传参考人声 (3~15秒)"
        self.pick_speaker_btn.tooltip = str(ref_policy.get("summary") or "")
        self.save_voice_preset_btn.visible = supports_spk_clone and bool(self._pending_speaker_audio)
        self.music_bar.visible = is_music
        self.svg_img2svg_bar.visible = is_img2svg
        self.think_chip.visible = cap in ("chat", "vision")
        self.web_search_chip.visible = cap in ("chat", "vision")
        self.max_tokens_menu.visible = cap in ("chat", "vision", "svg")
        self._refresh_max_tokens_chip_label()
        self.attach_img_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_images") or 0) > 0)
        self.attach_audio_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_audios") or 0) > 0)
        self.attach_doc_btn.visible = (not is_media_gen) and (int(ref_policy.get("max_docs") or 0) > 0)
        self.ocr_quick_btn.visible = is_vision
        has_preset_sel = str(self.tts_voice_dropdown.value or "").startswith("preset:")
        self.tts_ref_text_tf.visible = supports_spk_clone and (bool(self._pending_speaker_audio) or has_preset_sel)
        self._update_reference_button_badges(ref_policy)

        if is_img_gen:
            if int(ref_policy.get("max_images") or 0) > 0:
                self.prompt_input.hint_text = "描述你想生成的画面内容（支持直接粘贴或拖入参考图）…"
            else:
                self.prompt_input.hint_text = "描述你想生成的画面内容，例如：夕阳下的海边灯塔，温暖水彩画风…"
            self.send_btn.content = "生成图片"
            self.send_btn.icon = ft.Icons.BRUSH_ROUNDED
        elif is_vid_gen:
            if int(ref_policy.get("max_images") or 0) > 0 or int(ref_policy.get("max_videos") or 0) > 0:
                self.prompt_input.hint_text = "描述你想生成的动态视频镜头（支持直接粘贴或拖入参考素材）…"
            else:
                self.prompt_input.hint_text = "描述你想生成的动态视频镜头，例如：金色夕阳下海浪轻拍礁石，镜头缓缓推进…"
            self.send_btn.content = "生成视频"
            self.send_btn.icon = ft.Icons.MOVIE_CREATION_OUTLINED
        elif is_tts:
            self._populate_tts_voice_dropdown(rec, ref_policy)
            has_clone_src = bool(self._pending_speaker_audio) or str(self.tts_voice_dropdown.value or "").startswith("preset:")
            self.prompt_input.hint_text = (
                "输入需要合成配音的文字内容（可直接在上方音色库选择常用音色，或上传参考人声离线克隆）…"
                if "语音" in in_mods
                else "输入需要合成配音的文字内容…"
            )
            self.send_btn.content = "克隆并合成" if (has_clone_src and "语音" in in_mods) else "生成语音"
            self.send_btn.icon = ft.Icons.GRAPHIC_EQ_ROUNDED
        elif is_music:
            self.prompt_input.hint_text = "输入歌词结构（如 [verse] ... [chorus] ...）或纯音乐氛围描述…"
            self.send_btn.content = "生成音乐"
            self.send_btn.icon = ft.Icons.MUSIC_NOTE_ROUNDED
        elif is_vision:
            self.prompt_input.hint_text = (
                "上传、粘贴或拖入图片、短视频、文档，直接提问或分析内容…"
                if supports_vid_in
                else "上传、粘贴或拖入图片、截图、文档，直接提问或分析内容…"
            )
            self.send_btn.content = "发送"
            self.send_btn.icon = ft.Icons.ARROW_UPWARD_ROUNDED
        elif cap == "svg":
            if is_img2svg:
                self.prompt_input.hint_text = "请点击上方按钮、粘贴或拖入图片（该模型为图转矢量专用，选好图片直接点「转为 SVG」即可）…"
                self.send_btn.content = "转为 SVG"
            else:
                self.prompt_input.hint_text = "描述你想生成的图标内容与风格，例如：简约蓝色云朵同步图标…"
                self.send_btn.content = "生成图标"
            self.send_btn.icon = ft.Icons.POLYLINE_ROUNDED
        else:
            self.prompt_input.hint_text = "输入问题，或粘贴、拖入文档进行总结分析…"
            self.send_btn.content = "发送"
            self.send_btn.icon = ft.Icons.ARROW_UPWARD_ROUNDED

        self._render_attachments_bar()
        if hasattr(self, "_refresh_send_queue_ui"):
            self._refresh_send_queue_ui(do_update=False)

    def _on_toggle_thinking(self, e=None) -> None:
        self._enable_thinking = not self._enable_thinking
        self.config_service.set_config_value("local_ai_enable_thinking", self._enable_thinking)
        self.think_chip.bgcolor = ft.Colors.PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.SURFACE_CONTAINER_HIGH
        self._think_icon.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT
        self._think_label.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_thinking else ft.Colors.ON_SURFACE_VARIANT
        self._think_label.weight = ft.FontWeight.W_600 if self._enable_thinking else ft.FontWeight.W_400
        self._safe_update(self.think_chip)

    def _on_toggle_web_search(self, e=None) -> None:
        self._enable_web_search = not self._enable_web_search
        self.config_service.set_config_value("local_ai_enable_web_search", self._enable_web_search)
        self._web_label.value = "按需联网" if self._enable_web_search else "联网搜索"
        self.web_search_chip.bgcolor = ft.Colors.PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.SURFACE_CONTAINER_HIGH
        self._web_icon.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT
        self._web_label.color = ft.Colors.ON_PRIMARY_CONTAINER if self._enable_web_search else ft.Colors.ON_SURFACE_VARIANT
        self._web_label.weight = ft.FontWeight.W_600 if self._enable_web_search else ft.FontWeight.W_400
        self._safe_update(self.web_search_chip)

    def _effective_max_tokens_for_model(self, rec: Optional[dict[str, Any]] = None) -> int:
        target = rec if rec is not None else self._active_model_record()
        mid = str((target or {}).get("id") or self._selected_model_id or "")
        if target and is_image_to_svg_model(target):
            ov = self.engine_service.get_model_override(mid)
            if "max_tokens" in ov:
                return int(ov["max_tokens"])
            # 复杂矢量图常输出 10K~30K tokens，未设专属覆盖时默认自动不限（用满 32K 上下文余量）
            return 0
        return int(self.engine_service.get_launch_params(mid).get("max_tokens", 4096))

    def _handle_context_command(self, text: str, rec: dict[str, Any]) -> bool:
        parts = text.split(maxsplit=1)
        if not parts or parts[0] not in ("/compact", "/context"):
            return False
        if self._pending_images or self._pending_docs or self._pending_audios:
            self._toast("请先移除附件，再使用上下文命令")
            return True
        session = self._current_session()
        if parts[0] == "/context":
            self.prompt_input.value = ""
            self._safe_update(self.prompt_input)
            self._show_context_details(session)
            return True
        focus = parts[1] if len(parts) == 2 else ""
        after_msgs = session["messages"][checkpoint(session).get("through", 0):]
        user_cnt = sum(1 for m in after_msgs if isinstance(m, dict) and m.get("role") == "user")
        if user_cnt < 2:
            self._toast("暂无可压缩的旧对话，将保留最近一轮原文")
            return True
        from services._local_ai_engine.gen_queue_service import LocalAiGenQueueService
        if self.gen_queue.has_active_tasks() or LocalAiGenQueueService.has_any_active_task():
            self._toast("请等待当前生成任务结束后再压缩")
            return True
        self.prompt_input.value = ""
        cancel = self._gen_cancel_event = threading.Event()
        self._set_generating_ui(True)
        self._toast("正在用本地模型压缩上下文，可点击停止")
        self._safe_update()

        def worker() -> None:
            try:
                self._ensure_engine_installed_blocking("llama_cpp", cancel_event=cancel)
                self.engine_service.load_model(rec, desktop_chat=True, cancel_event=cancel)
                data = DesktopContext(session, cancel).compact_now(self.engine_service, rec["id"], focus)
                self.engine_service.save_sessions(self._sessions)
                self._toast(f"已摘要前 {data['through']} 条消息，输入 /context 可查看")
            except InterruptedError:
                self._toast("已取消上下文压缩")
            except Exception as exc:
                self._toast(f"上下文压缩未完成：{exc}", error=True)
            finally:
                self._run_on_ui(self._finish_live_reply)

        threading.Thread(target=worker, daemon=True, name="local-ai-compact").start()
        return True

    def _show_context_details(self, session: dict[str, Any]) -> None:
        usage = session.get("context_usage") or {}
        data = checkpoint(session)
        lines = [f"已保存 {len(session['messages'])} 条原始消息，前 {data.get('through', 0)} 条已整理为摘要。"]
        if usage:
            lines.append(f"上次输入约 {usage['input']:,} / {usage['capacity']:,} tokens，"
                         f"预留输出 {usage['reserved']:,} tokens。")
            if usage.get("trimmed"):
                lines.append(f"本次窗口额外略过了 {usage['trimmed']} 条早期消息。")
            if usage.get("summary_omitted"):
                lines.append("上次输入较长，未附带历史摘要。")
            if usage.get("warning"):
                lines.append("上次自动压缩未成功，仍保留之前的记录。")
        rules = workspace_text_field(label="本会话固定要求（保留原文，不参与摘要）",
                                     value=session.get("context_instructions", ""), multiline=True,
                                     min_lines=2, max_lines=5)
        body = [ft.Text("\n".join(lines), size=13), rules,
                ft.Text("输入 /compact 可手动压缩。也可指定重点，例如 /compact 保留接口约定和待办事项。",
                        size=12, color=ft.Colors.ON_SURFACE_VARIANT)]
        if data:
            body.extend([ft.Text("历史摘要", weight=ft.FontWeight.W_600),
                         ft.Text(data["summary"], selectable=True, size=13)])

        def save(_e=None, *, restore=False) -> None:
            if self._is_generating:
                return
            session["context_instructions"] = (rules.value or "").strip()
            if restore:
                session.pop("context_checkpoint", None)
                session.pop("context_usage", None)
            self.engine_service.save_sessions(self._sessions)
            close_dialog(self._saved_page, dialog)
            self._refresh_max_tokens_chip_label()
            self._safe_update()

        actions = [ft.TextButton("恢复原始上下文", on_click=lambda e: save(e, restore=True))] if data else []
        dialog = workspace_dialog(
            self._saved_page, title="当前会话上下文", icon=ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
            width=600, height=410, content=ft.Column(body, scroll=ft.ScrollMode.AUTO, spacing=12),
            actions=[*actions, ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dialog)),
                     ft.FilledButton("保存", on_click=save)],
        )
        self._saved_page.show_dialog(dialog)

    def _on_context_settings(self, e=None) -> None:
        rec = self._active_model_record()
        if rec:
            self._open_model_params_dialog(rec)
        else:
            self._switch_to_mode("server")

    def _refresh_max_tokens_chip_label(self) -> None:
        if not hasattr(self, "_max_tokens_label"):
            return
        rec = self._active_model_record()
        cur_mtok = self._effective_max_tokens_for_model(rec)
        requested = format_max_tokens_label(cur_mtok)
        context = int(self.engine_service.get_launch_params(self._selected_model_id)["ctx_size"])
        loaded = self.engine_service.loaded_model or {}
        if loaded.get("id") != self._selected_model_id:
            loaded = {}
        native_ctx = int(loaded.get("llama_native_context") or ((rec or {}).get("gguf_meta") or {}).get("context_length") or 0)
        actual = int(loaded.get("llama_context_size") or 0)
        ctx = context if context > 0 else native_ctx or 8192
        if context < 0:
            label = f"按需至 {format_ctx_label(native_ctx)}" if native_ctx else "按需"
            if actual:
                label = f"{format_ctx_label(actual)} / {format_ctx_label(native_ctx)}" if native_ctx else format_ctx_label(actual)
        else:
            label = format_ctx_label(context)
        self._context_label.value = f"上下文 {label}"
        self.context_chip.visible = self.max_tokens_menu.visible
        info = [f"设置：{format_ctx_label(context)}"]
        if native_ctx:
            info.append(f"模型原生上限：{format_ctx_label(native_ctx)}")
        if actual:
            info.append(f"当前每路：{format_ctx_label(actual)}")
        usage = self._current_session().get("context_usage") or {}
        if usage.get("capacity"):
            fraction = usage["input"] / usage["capacity"]
            info.append(f"上次输入 {usage['input']:,} tokens（{fraction:.0%}）")
            if actual == usage["capacity"]:
                self._context_label.value += f" · {fraction:.0%}"
        if loaded.get("llama_memory_limit") and context < 0:
            ctx = min(ctx, int(loaded["llama_memory_limit"]))
            info.append(f"本次可用内存限制：{format_ctx_label(ctx)}")
        self.context_chip.tooltip = " · ".join(info) + "。点击设置长度，输入 /context 查看用量，/compact 压缩历史。"
        capped = ctx > 0 and cur_mtok > ctx and not (rec and is_image_to_svg_model(rec))
        self._max_tokens_label.value = f"输出 ≤{format_ctx_label(ctx)}" if capped else f"输出 {requested}"
        self.max_tokens_menu.tooltip = (
            f"设置的输出上限为 {requested}，上下文上限为 {format_ctx_label(ctx)}。"
            "历史消息、附件和思考会占用上下文，正文只能使用剩余空间。"
        )

    def _apply_max_tokens_from_studio(self, tokens_val: int) -> None:
        """从对话输入框快捷胶囊修改最大输出长度：图转矢量模型写入专属覆盖，避免影响日常对话默认 4K。"""
        rec = self._active_model_record()
        if rec and is_image_to_svg_model(rec) and self._selected_model_id:
            ov = self.engine_service.get_model_override(self._selected_model_id)
            ov["max_tokens"] = int(tokens_val)
            self.engine_service.save_model_override(self._selected_model_id, ov)
        else:
            self.engine_service.save_global_launch_params({"max_tokens": int(tokens_val)})
            if self._selected_model_id:
                ov = self.engine_service.get_model_override(self._selected_model_id)
                if "max_tokens" in ov:
                    ov["max_tokens"] = int(tokens_val)
                    self.engine_service.save_model_override(self._selected_model_id, ov)
            if hasattr(self, "param_max_tokens_dropdown"):
                presets = {"0", "1024", "2048", "4096", "8192", "16384", "32768"}
                s_val = "0" if tokens_val <= 0 else str(tokens_val)
                if s_val in presets:
                    self.param_max_tokens_dropdown.value = s_val
                    self.param_max_tokens_custom_tf.visible = False
                else:
                    self.param_max_tokens_dropdown.value = "custom"
                    self.param_max_tokens_custom_tf.value = s_val
                    self.param_max_tokens_custom_tf.visible = True
        self._refresh_max_tokens_chip_label()
        lbl = "自动不限（填满上下文余量）" if tokens_val <= 0 else f"{format_max_tokens_label(tokens_val)} ({tokens_val} tokens)"
        self._toast(f"单次最大输出长度已设为：{lbl}")
        self._safe_update()

    def _on_quick_select_max_tokens(self, tokens_val: int) -> None:
        self._apply_max_tokens_from_studio(tokens_val)

    def _open_custom_max_tokens_dialog(self) -> None:
        if not self._saved_page:
            return
        cur_mtok = self._effective_max_tokens_for_model()
        tf = workspace_text_field(
            label="单次最大输出 Token 数（填 0 表示自动不限，支持 6k / 12000 等格式）",
            hint_text="例如：6144、12k 或 0",
            value="0" if cur_mtok <= 0 else str(cur_mtok),
            autofocus=True,
        )

        def _confirm(_e=None) -> None:
            try:
                parsed = parse_max_tokens_input(tf.value, default=4096)
                close_dialog(self._saved_page, dlg)
                self._apply_max_tokens_from_studio(parsed)
            except Exception as exc:
                self._toast(str(exc), error=True)

        tf.on_submit = _confirm
        dlg = workspace_dialog(
            self._saved_page,
            title="自定义最大输出长度",
            icon=ft.Icons.SHORT_TEXT_ROUNDED,
            width=420,
            content=tf,
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("确定", on_click=_confirm),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _persist_media_param(self, key: str, value: str) -> None:
        val = str(value or "").strip()
        if not val:
            return
        self.config_service.set_config_value(key, val)

    def _on_img_resolution_change(self, e=None) -> None:
        val = str(self.aspect_dropdown.value or "768x768")
        if val != "auto":
            self._saved_t2i_res = val
            self._persist_media_param("local_ai_img_res", val)
        is_custom = val == "custom"
        self.img_custom_w_tf.visible = is_custom
        self.img_custom_h_tf.visible = is_custom
        self._update_reference_button_badges()
        self._safe_update(self.image_gen_bar)

    def _on_img_custom_dim_commit(self, e=None) -> None:
        self._persist_media_param("local_ai_img_custom_w", self.img_custom_w_tf.value)
        self._persist_media_param("local_ai_img_custom_h", self.img_custom_h_tf.value)

    def _on_img_steps_change(self, e=None) -> None:
        val = str(self.steps_dropdown.value or "8")
        self._persist_media_param("local_ai_img_steps", val)
        is_custom = val == "custom"
        self.img_custom_steps_tf.visible = is_custom
        self._safe_update(self.image_gen_bar)

    def _on_img_custom_steps_commit(self, e=None) -> None:
        self._persist_media_param("local_ai_img_custom_steps", self.img_custom_steps_tf.value)

    def _on_img_strength_change(self, e=None) -> None:
        self._persist_media_param("local_ai_img_strength", self.img_strength_dropdown.value or "0.72")

    def _on_img_format_change(self, e=None) -> None:
        self._persist_media_param("local_ai_img_format", self.img_format_dropdown.value or "png")

    def _on_vid_resolution_change(self, e=None) -> None:
        val = str(self.video_aspect_dropdown.value or "480x272")
        if val not in ("auto", "match_source"):
            self._saved_t2v_res = val
            self._persist_media_param("local_ai_vid_res", val)
        is_custom = val == "custom"
        self.vid_custom_w_tf.visible = is_custom
        self.vid_custom_h_tf.visible = is_custom
        self._update_reference_button_badges()
        self._safe_update(self.video_gen_bar)

    def _on_vid_custom_dim_commit(self, e=None) -> None:
        self._persist_media_param("local_ai_vid_custom_w", self.vid_custom_w_tf.value)
        self._persist_media_param("local_ai_vid_custom_h", self.vid_custom_h_tf.value)

    def _on_video_duration_change(self, e=None) -> None:
        val = str(self.video_frames_dropdown.value or "1.0")
        if val != "auto":
            self._saved_t2v_dur = val
            self._persist_media_param("local_ai_vid_dur", val)
        is_custom = val == "custom"
        self.video_custom_sec_tf.visible = is_custom
        self._safe_update(self.video_gen_bar)

    def _on_vid_custom_sec_commit(self, e=None) -> None:
        self._persist_media_param("local_ai_vid_custom_sec", self.video_custom_sec_tf.value)

    def _on_video_steps_change(self, e=None) -> None:
        self._persist_media_param("local_ai_vid_steps", self.video_steps_dropdown.value or "15")

    def _on_video_format_change(self, e=None) -> None:
        self._persist_media_param("local_ai_vid_format", self.video_format_dropdown.value or "mp4")

    def _on_tts_sr_change(self, e=None) -> None:
        is_custom = str(self.tts_sr_dropdown.value or "") == "custom"
        self.tts_custom_sr_tf.visible = is_custom
        self._safe_update(self.tts_bar)

    def _on_tts_speed_change(self, e=None) -> None:
        is_custom = str(self.tts_speed_dropdown.value or "") == "custom"
        self.tts_custom_speed_tf.visible = is_custom
        self._safe_update(self.tts_bar)

    def _on_music_dur_change(self, e=None) -> None:
        is_custom = str(self.music_dur_dropdown.value or "") == "custom"
        self.music_custom_dur_tf.visible = is_custom
        self._safe_update(self.music_bar)

    def _on_music_sr_change(self, e=None) -> None:
        is_custom = str(self.music_sr_dropdown.value or "") == "custom"
        self.music_custom_sr_tf.visible = is_custom
        self._safe_update(self.music_bar)

    def _on_role_change(self, e=None) -> None:
        self._role_key = str(self.role_dropdown.value or "general")

    def _on_quick_vl_ocr(self, e=None) -> None:
        self._role_key = "vl_ocr"
        self.role_dropdown.value = "vl_ocr"
        if not (self.prompt_input.value or "").strip():
            self.prompt_input.value = "请完整提取图中的文字与表格内容，并按清晰易读的格式整理。"
        self._safe_update()

    def _format_audio_chip_label(self, prefix: str, path_str: str, max_dur_s: float) -> str:
        name = Path(path_str).name
        dur = self._pending_audio_durs.get(path_str) or 0.0
        if dur <= 0:
            return f"{prefix}: {name}"
        if max_dur_s > 0 and dur > max_dur_s + 0.1:
            return f"{prefix}: {name} ({dur:.1f}s→截取{int(max_dur_s)}s)"
        return f"{prefix}: {name} ({dur:.1f}s)"

    def _validate_and_cache_audio_candidate(self, path_str: str, policy: dict[str, Any]) -> bool:
        min_d = float(policy.get("min_audio_duration_s") or 0.0)
        max_d = float(policy.get("max_audio_duration_s") or 0.0)
        _, fp_bin = self.engine_service._resolve_ffmpeg_tools()
        dur = probe_audio_duration_seconds(Path(path_str), ffprobe_bin=fp_bin)
        if dur > 0:
            self._pending_audio_durs[path_str] = dur
            if min_d > 0 and dur < min_d:
                self._toast(f"音频「{Path(path_str).name}」仅 {dur:.1f} 秒（至少需 {min_d:g} 秒），请更换清晰音频样本", error=True)
                return False
            if max_d > 0 and dur > max_d + 0.1:
                self._toast(f"音频时长 {dur:.1f} 秒超出上限，推理时将自动截取前 {int(max_d)} 秒并转码为标准 WAV")
        return True

    def _render_attachments_bar(self) -> None:
        pol = self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        v_mode = str(pol.get("mode") or "")
        max_aud_d = float(pol.get("max_audio_duration_s") or 0.0)
        chips: list[ft.Control] = []

        if self._pending_speaker_audio:
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label("参考人声", self._pending_speaker_audio, max_aud_d or 25.0),
                    lambda: self._remove_attachment("speaker", ""),
                    icon=ft.Icons.MIC_NONE_ROUNDED,
                )
            )
        annot_dir = self._annotated_refs_dir()
        for idx_r, r_img in enumerate(list(self._pending_ref_images)):
            p = Path(r_img)
            if cap == "video_gen" and v_mode != "ref2va":
                lbl = f"人物首帧: {p.name}" if v_mode == "speech_to_video" else f"首帧图: {p.name}"
            elif pol.get("image_role") == "ref_images" and len(self._pending_ref_images) > 1:
                lbl = f"参考图#{idx_r + 1}: {p.name}"
            elif pol.get("image_role") == "init_img":
                lbl = f"参考底图: {p.name}"
            else:
                lbl = f"参考图: {p.name}"
            chips.append(
                self._make_attachment_chip(
                    lbl,
                    lambda path=r_img: self._remove_attachment("ref_img", path),
                    icon=ft.Icons.BRUSH_OUTLINED,
                    on_preview=lambda path=r_img, t=lbl: open_image_preview(
                        self._saved_page,
                        path,
                        title=t,
                        on_save_edited=lambda new_p, old_p=path: self._replace_pending_ref_image(old_p, new_p),
                        apply_button_label="应用到参考图",
                        edited_output_dir=annot_dir,
                    ),
                    on_edit=lambda path=r_img, t=lbl: open_image_preview(
                        self._saved_page,
                        path,
                        title=t,
                        start_in_edit_mode=True,
                        on_save_edited=lambda new_p, old_p=path: self._replace_pending_ref_image(old_p, new_p),
                        apply_button_label="应用到参考图",
                        edited_output_dir=annot_dir,
                    ),
                )
            )
        if self._pending_end_image:
            ep = Path(self._pending_end_image)
            chips.append(
                self._make_attachment_chip(
                    f"尾帧图: {ep.name}",
                    lambda: self._remove_attachment("end_img", ""),
                    icon=ft.Icons.FILTER_FRAMES_OUTLINED,
                    on_preview=lambda path=self._pending_end_image: open_image_preview(
                        self._saved_page,
                        path,
                        title=f"尾帧图 · {Path(path).name}",
                        on_save_edited=self._replace_pending_end_image,
                        apply_button_label="应用到尾帧图",
                        edited_output_dir=annot_dir,
                    ),
                    on_edit=lambda path=self._pending_end_image: open_image_preview(
                        self._saved_page,
                        path,
                        title=f"尾帧图 · {Path(path).name}",
                        start_in_edit_mode=True,
                        on_save_edited=self._replace_pending_end_image,
                        apply_button_label="应用到尾帧图",
                        edited_output_dir=annot_dir,
                    ),
                )
            )
        for rv in list(self._pending_ref_videos):
            vp = Path(rv)
            v_lbl = f"控制视频: {vp.name}" if v_mode == "control_video" else f"参考视频: {vp.name}"
            chips.append(
                self._make_attachment_chip(
                    v_lbl,
                    lambda path=rv: self._remove_attachment("ref_vid", path),
                    icon=ft.Icons.MOVIE_OUTLINED,
                    on_preview=lambda path=rv: self._open_video_preview(path),
                )
            )
        for ra in list(self._pending_ref_audios):
            a_pref = "驱动音频" if v_mode == "speech_to_video" else "参考音频"
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label(a_pref, ra, max_aud_d or 30.0),
                    lambda path=ra: self._remove_attachment("ref_aud", path),
                    icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
                )
            )
        _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        for media_p in list(self._pending_images):
            p = Path(media_p)
            is_v = p.suffix.lower() in _v_exts
            is_svg_f = p.suffix.lower() == ".svg"
            chips.append(
                self._make_attachment_chip(
                    p.name,
                    lambda path=media_p: self._remove_attachment("img", path),
                    icon=ft.Icons.MOVIE_OUTLINED if is_v else ft.Icons.IMAGE_OUTLINED,
                    on_preview=(
                        (lambda path=media_p: self._open_video_preview(path))
                        if is_v
                        else (
                            lambda path=media_p: open_image_preview(
                                self._saved_page,
                                path,
                                title=Path(path).name,
                                on_save_edited=lambda new_p, old_p=path: self._replace_pending_chat_image(old_p, new_p),
                                apply_button_label="应用标注",
                                edited_output_dir=annot_dir,
                            )
                        )
                    ),
                    on_edit=(
                        None
                        if (is_v or is_svg_f)
                        else (
                            lambda path=media_p: open_image_preview(
                                self._saved_page,
                                path,
                                title=Path(path).name,
                                start_in_edit_mode=True,
                                on_save_edited=lambda new_p, old_p=path: self._replace_pending_chat_image(old_p, new_p),
                                apply_button_label="应用标注",
                                edited_output_dir=annot_dir,
                            )
                        )
                    ),
                )
            )
        for oa in list(self._pending_audios):
            chips.append(
                self._make_attachment_chip(
                    self._format_audio_chip_label("语音", oa, max_aud_d or 60.0),
                    lambda path=oa: self._remove_attachment("omni_aud", path),
                    icon=ft.Icons.GRAPHIC_EQ_ROUNDED,
                )
            )
        for doc in list(self._pending_docs):
            p = Path(doc)
            chips.append(
                self._make_attachment_chip(
                    p.name,
                    lambda path=doc: self._remove_attachment("doc", path),
                    icon=ft.Icons.DESCRIPTION_OUTLINED,
                )
            )

        self.attachments_row.controls = chips
        self.attachments_row.visible = bool(chips)
        self._update_reference_button_badges(pol)

    def _make_attachment_chip(self, label: str, on_remove, *, icon=None, on_preview=None, on_edit=None) -> ft.Container:
        row_items: list[ft.Control] = []
        if icon is not None:
            row_items.append(ft.Icon(icon, size=13, color=ft.Colors.ON_SURFACE_VARIANT))
        row_items.append(ft.Text(label, size=11, no_wrap=True))
        if on_edit is not None:
            row_items.append(
                ft.IconButton(
                    icon=ft.Icons.DRAW_OUTLINED,
                    icon_size=13,
                    width=20,
                    height=20,
                    padding=0,
                    tooltip="在图片上画圈 / 涂鸦标注",
                    on_click=lambda _: on_edit(),
                )
            )
        row_items.append(
            ft.IconButton(
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=13,
                width=20,
                height=20,
                padding=0,
                on_click=lambda _: on_remove(),
            )
        )
        return ft.Container(
            content=ft.Row(
                row_items,
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=6,
            padding=ft.Padding.only(left=8, right=3, top=2, bottom=2),
            ink=on_preview is not None,
            tooltip=("点击预览与圈选标注" if on_edit is not None else "点击预览") if on_preview is not None else None,
            on_click=(lambda _: on_preview()) if on_preview is not None else None,
        )

    def _collect_protected_cache_paths(self) -> set[Path]:
        """收集被当前待发附件、历史对话或生图/视频队列引用的缓存文件路径，防止修剪时误删。"""
        protected: set[Path] = set()

        def _add(raw: Any) -> None:
            if not raw:
                return
            try:
                protected.add(Path(str(raw)).resolve())
            except Exception:
                pass

        for attr in (
            "_pending_images",
            "_pending_audios",
            "_pending_docs",
            "_pending_ref_images",
            "_pending_ref_videos",
            "_pending_ref_audios",
        ):
            for p_item in getattr(self, attr, None) or []:
                _add(p_item)
        for attr in ("_pending_end_image", "_pending_speaker_audio"):
            _add(getattr(self, attr, ""))

        for sess in getattr(self, "_sessions", None) or []:
            if not isinstance(sess, dict):
                continue
            for msg in sess.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                for list_k in ("images", "videos", "audios", "docs", "ref_images", "ref_videos", "ref_audios"):
                    for p_item in msg.get(list_k) or []:
                        _add(p_item)
                for str_k in ("init_image", "end_image", "speaker_audio", "speaker_audio_path"):
                    _add(msg.get(str_k))

        gen_q = getattr(self, "gen_queue", None)
        if gen_q is not None:
            try:
                for task in gen_q.list_tasks():
                    params = task.params or {}
                    for list_k in ("ref_images", "ref_videos", "ref_audios"):
                        for p_item in params.get(list_k) or []:
                            _add(p_item)
                    _add(params.get("end_image"))
            except Exception:
                pass
        return protected

    def _prune_cache_dir(self, base: Path, *, keep_count: int = 80) -> None:
        try:
            protected = self._collect_protected_cache_paths()
            existing = sorted(
                (p for p in base.iterdir() if p.is_file() and not p.is_symlink()),
                key=lambda x: x.stat().st_mtime,
            )
            for stale in existing[:-keep_count]:
                try:
                    if stale.resolve() in protected:
                        continue
                except Exception:
                    continue
                stale.unlink(missing_ok=True)
        except Exception:
            pass

    def _annotated_refs_dir(self) -> Path:
        cfg = getattr(self, "config_service", None)
        base: Optional[Path] = None
        if cfg is not None and hasattr(cfg, "get_data_dir"):
            try:
                base = Path(cfg.get_data_dir()) / "cache" / "annotated_refs"
            except Exception:
                base = None
        if base is None:
            import tempfile

            base = Path(tempfile.gettempdir()) / "mtools_annotated_refs"
        base.mkdir(parents=True, exist_ok=True)
        self._prune_cache_dir(base, keep_count=80)
        return base

    def _replace_pending_ref_image(self, old_ref: Any, new_path: Path) -> None:
        p_str = str(new_path)
        if isinstance(old_ref, str):
            if old_ref in self._pending_ref_images:
                self._pending_ref_images[self._pending_ref_images.index(old_ref)] = p_str
            elif p_str not in self._pending_ref_images:
                self._pending_ref_images.append(p_str)
        elif isinstance(old_ref, int) and 0 <= old_ref < len(self._pending_ref_images):
            self._pending_ref_images[old_ref] = p_str
        elif p_str not in self._pending_ref_images:
            self._pending_ref_images.append(p_str)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的参考图片")
        self._safe_update()

    def _replace_pending_end_image(self, new_path: Path) -> None:
        self._pending_end_image = str(new_path)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的尾帧图片")
        self._safe_update()

    def _replace_pending_chat_image(self, old_path: str, new_path: Path) -> None:
        p_str = str(new_path)
        if old_path in self._pending_images:
            idx = self._pending_images.index(old_path)
            self._pending_images[idx] = p_str
        elif p_str not in self._pending_images:
            self._pending_images.append(p_str)
        close_media_preview(self._saved_page)
        self._render_attachments_bar()
        self._toast("已应用标注后的图片")
        self._safe_update()

    def _apply_annotated_image_as_reference(self, new_path: Path) -> None:
        close_media_preview(self._saved_page)
        try:
            pol = self._active_reference_policy()
        except Exception:
            pol = {"max_images": 1}
        if int(pol.get("max_images") or 0) <= 0:
            self._toast(
                f"当前模型不支持图片输入；标注图已保存为 {new_path.name}，切换视觉或图生图模型即可引用"
            )
            return
        self.add_files([new_path])
        self._toast("已将图片加入参考槽位，可直接输入指令进行局部修改或视觉提问")

    def _remove_attachment(self, kind: str, path: str) -> None:
        if kind in ("init", "ref_img"):
            if path and path in self._pending_ref_images:
                self._pending_ref_images.remove(path)
            elif not path:
                self._pending_ref_images.clear()
        elif kind == "end_img":
            self._pending_end_image = ""
        elif kind == "ref_vid" and path in self._pending_ref_videos:
            self._pending_ref_videos.remove(path)
        elif kind == "ref_aud" and path in self._pending_ref_audios:
            self._pending_ref_audios.remove(path)
        elif kind == "omni_aud" and path in self._pending_audios:
            self._pending_audios.remove(path)
        elif kind == "speaker":
            self._pending_speaker_audio = ""
            self.save_voice_preset_btn.visible = False
            has_preset_sel = str(self.tts_voice_dropdown.value or "").startswith("preset:")
            if not has_preset_sel:
                self.tts_ref_text_tf.value = ""
            self.tts_ref_text_tf.visible = has_preset_sel
            if self._active_capability() == "tts":
                self.send_btn.content = "克隆并合成" if has_preset_sel else "生成语音"
                self.pick_speaker_btn.content = "上传参考人声 (3~15秒)"
        elif kind == "img" and path in self._pending_images:
            self._pending_images.remove(path)
        elif kind == "doc" and path in self._pending_docs:
            self._pending_docs.remove(path)
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_speaker_audio(self, e=None) -> None:
        pol = self._active_reference_policy()
        if int(pol.get("max_audios") or 0) <= 0:
            self._toast("当前语音模型为固定内嵌音色，不支持上传外部参考人声", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title="选择参考人声样本 (建议 3~15秒，超 25 秒自动截取)",
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            fp = files[0].path
            if not self._validate_and_cache_audio_candidate(fp, pol):
                return
            self._pending_speaker_audio = fp
            if str(self.tts_voice_dropdown.value or "").startswith("preset:"):
                self.tts_voice_dropdown.value = ""
                self.delete_voice_preset_btn.visible = False
            self.tts_ref_text_tf.value = ""
            self.tts_ref_text_tf.visible = True
            self.save_voice_preset_btn.visible = True
            self.send_btn.content = "克隆并合成"
            self.pick_speaker_btn.content = "更换参考人声 (1/1)"
            self._render_attachments_bar()
            self._safe_update()

    def _populate_tts_voice_dropdown(self, rec: Optional[dict[str, Any]], ref_policy: dict[str, Any]) -> None:
        meta = dict((rec or {}).get("gguf_meta") or {})
        if rec and not meta.get("embedded_voices") and rec.get("model_path"):
            try:
                meta = _enrich_record_gguf_meta(rec)
            except Exception:
                pass
        emb_voices = [str(v).strip() for v in (meta.get("embedded_voices") or []) if str(v).strip()]
        default_v = str(meta.get("default_voice") or "").strip()
        low_id = f"{(rec or {}).get('id', '')} {(rec or {}).get('title', '')} {meta.get('architecture', '')}".lower()
        is_kokoro = "kokoro" in low_id
        supports_clone = int(ref_policy.get("max_audios") or 0) > 0
        prev_val = str(self.tts_voice_dropdown.value or "")

        if emb_voices:
            self.tts_voice_tf.hint_text = f"内嵌音色: {', '.join(emb_voices[:3])}"
            scored = []
            seen: set[str] = set()
            for idx, vid in enumerate(emb_voices):
                if vid in seen:
                    continue
                seen.add(vid)
                rank, lbl = format_embedded_voice_option(vid)
                scored.append((rank, idx, vid, lbl))
            scored.sort(key=lambda t: (t[0], t[1]))
            auto_lbl = (
                "自动匹配音色 (中/英自适应)"
                if is_kokoro
                else (f"默认预置音色 ({default_v})" if default_v else "模型默认预置音色")
            )
            opts = [
                ft.dropdown.Option("", auto_lbl),
                *[ft.dropdown.Option(vid, lbl) for _, _, vid, lbl in scored],
                ft.dropdown.Option("__custom__", "自定义音色代号…"),
            ]
            self.tts_voice_dropdown.label = f"预置音色 ({len(scored)}种)"
            self.tts_voice_dropdown.options = opts
            valid_keys = {o.key for o in opts}
            self.tts_voice_dropdown.value = prev_val if prev_val in valid_keys else ""
            self.delete_voice_preset_btn.visible = False
        elif supports_clone:
            presets = list_saved_voice_presets(Path(self.config_service.get_data_dir()))
            self.tts_voice_tf.hint_text = "该模型为克隆基座，请上传参考人声或选常用音色"
            opts = [
                ft.dropdown.Option("", "模型原生默认原声"),
                *[ft.dropdown.Option(f"preset:{p['id']}", f"★ 常用音色 · {p['name']}") for p in presets],
                ft.dropdown.Option("__upload__", "+ 上传参考人声克隆…"),
                ft.dropdown.Option("__manage__", "⚙ 管理音色库 (媒体库)…"),
                ft.dropdown.Option("__custom__", "手动输入音色代号…"),
            ]
            self.tts_voice_dropdown.label = f"音色选择 (音色库 {len(presets)})" if presets else "音色选择 (支持克隆)"
            self.tts_voice_dropdown.options = opts
            valid_keys = {o.key for o in opts if o.key not in ("__upload__", "__manage__")}
            self.tts_voice_dropdown.value = prev_val if prev_val in valid_keys else ""
            self.delete_voice_preset_btn.visible = str(self.tts_voice_dropdown.value or "").startswith("preset:")
        else:
            self.tts_voice_tf.hint_text = "如 default"
            opts = [
                ft.dropdown.Option("", "模型内置默认音色"),
                ft.dropdown.Option("__custom__", "自定义音色代号…"),
            ]
            self.tts_voice_dropdown.label = "预置音色"
            self.tts_voice_dropdown.options = opts
            valid_keys = {o.key for o in opts}
            self.tts_voice_dropdown.value = prev_val if prev_val in valid_keys else ""
            self.delete_voice_preset_btn.visible = False

        self.tts_voice_tf.visible = (self.tts_voice_dropdown.value == "__custom__")
        has_preset_sel = str(self.tts_voice_dropdown.value or "").startswith("preset:")
        self.tts_ref_text_tf.visible = supports_clone and (bool(self._pending_speaker_audio) or has_preset_sel)
        self.save_voice_preset_btn.visible = supports_clone and bool(self._pending_speaker_audio)

    def _on_tts_voice_select(self, e=None) -> None:
        sel = str(self.tts_voice_dropdown.value or "")
        rec = self._active_model_record()
        ref_pol = self._active_reference_policy(rec)
        supports_clone = int(ref_pol.get("max_audios") or 0) > 0
        if sel == "__upload__":
            self.tts_voice_dropdown.value = ""
            self.tts_voice_tf.visible = False
            self.tts_voice_tf.value = ""
            self.delete_voice_preset_btn.visible = False
            if not self._pending_speaker_audio:
                self.tts_ref_text_tf.value = ""
            self.tts_ref_text_tf.visible = supports_clone and bool(self._pending_speaker_audio)
            if self._active_capability() == "tts":
                self.send_btn.content = "克隆并合成" if (bool(self._pending_speaker_audio) and supports_clone) else "生成语音"
            self._safe_update(self.tts_bar)
            self._safe_update(self.send_btn)
            if self._saved_page:
                self._saved_page.run_task(self._on_pick_speaker_audio)
            return
        if sel == "__manage__":
            self.tts_voice_dropdown.value = ""
            self.tts_voice_tf.visible = False
            self.tts_voice_tf.value = ""
            self.delete_voice_preset_btn.visible = False
            if not self._pending_speaker_audio:
                self.tts_ref_text_tf.value = ""
            self.tts_ref_text_tf.visible = supports_clone and bool(self._pending_speaker_audio)
            if self._active_capability() == "tts":
                self.send_btn.content = "克隆并合成" if (bool(self._pending_speaker_audio) and supports_clone) else "生成语音"
            if hasattr(self, "_open_voice_library_tab"):
                self._open_voice_library_tab()
            return
        self.tts_voice_tf.visible = (sel == "__custom__")
        if sel != "__custom__":
            self.tts_voice_tf.value = ""
        is_preset = sel.startswith("preset:")
        self.delete_voice_preset_btn.visible = is_preset
        if is_preset:
            pid = sel.split(":", 1)[1]
            presets = list_saved_voice_presets(Path(self.config_service.get_data_dir()))
            hit = next((p for p in presets if p["id"] == pid), None)
            self.tts_ref_text_tf.value = hit.get("ref_text", "") if hit else ""
        elif not self._pending_speaker_audio:
            self.tts_ref_text_tf.value = ""
        self.tts_ref_text_tf.visible = supports_clone and (bool(self._pending_speaker_audio) or is_preset)
        if self._active_capability() == "tts":
            has_clone_src = bool(self._pending_speaker_audio) or is_preset
            self.send_btn.content = "克隆并合成" if (has_clone_src and supports_clone) else "生成语音"
        self._safe_update()

    def _open_save_voice_preset_dialog(self, audio_path: str = "", default_ref_text: str = "") -> None:
        is_from_pending = (not audio_path) or (
            bool(self._pending_speaker_audio) and str(audio_path) == str(self._pending_speaker_audio)
        )
        src_p_str = str(audio_path or self._pending_speaker_audio or "").strip()
        if not src_p_str or not Path(src_p_str).is_file():
            self._toast("请先上传一段参考人声或选择音频后再存入音色库", error=True)
            return
        src_p = Path(src_p_str)
        name_tf = workspace_text_field(
            label="音色名称",
            value=src_p.stem[:20],
            hint_text="如：温柔女声旁白 / 我的声音",
            autofocus=True,
        )
        init_ref_text = default_ref_text or ((self.tts_ref_text_tf.value or "").strip() if is_from_pending else "")
        ref_tf = workspace_text_field(
            label="样本原台词（选填，克隆还原度更高）",
            value=init_ref_text,
            hint_text="这段参考音频里朗读的原文内容…",
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        def _do_save(_e=None) -> None:
            nm = (name_tf.value or "").strip()
            if not nm:
                self._toast("请输入音色名称", error=True)
                return
            saved_ref_text = (ref_tf.value or "").strip()
            try:
                saved = save_voice_preset(
                    Path(self.config_service.get_data_dir()),
                    nm,
                    src_p,
                    ref_text=saved_ref_text,
                )
            except Exception as exc:
                self._toast(f"保存音色失败: {exc}", error=True)
                return
            close_dialog(self._saved_page, dlg)
            if is_from_pending:
                self._pending_speaker_audio = ""
                self.save_voice_preset_btn.visible = False
                self.pick_speaker_btn.content = "上传参考人声 (3~15秒)"
            rec = self._active_model_record()
            ref_pol = self._active_reference_policy(rec)
            supports_clone = int(ref_pol.get("max_audios") or 0) > 0
            self._populate_tts_voice_dropdown(rec, ref_pol)
            if supports_clone and not ((rec or {}).get("gguf_meta") or {}).get("embedded_voices"):
                self.tts_voice_dropdown.value = f"preset:{saved['id']}"
                self.delete_voice_preset_btn.visible = True
                self.tts_ref_text_tf.value = saved_ref_text
                self.tts_ref_text_tf.visible = True
                if self._active_capability() == "tts":
                    self.send_btn.content = "克隆并合成"
            elif is_from_pending and not self._pending_speaker_audio:
                self.tts_ref_text_tf.value = ""
                self.tts_ref_text_tf.visible = False
                if self._active_capability() == "tts":
                    self.send_btn.content = "生成语音"
            self._render_attachments_bar()
            if hasattr(self, "_refresh_media_library"):
                self._refresh_media_library(do_update=(self._active_mode == "media"))
            self._toast(f"已存入音色库：{saved['name']}（可在「媒体库 → 音色库」查看与管理）")
            self._safe_update()

        dlg = workspace_dialog(
            self._saved_page,
            title="保存到常用音色库",
            icon=ft.Icons.RECORD_VOICE_OVER_ROUNDED,
            width=450,
            content=ft.Column(
                [
                    ft.Text(
                        "保存后可在上方「媒体库 → 音色库」集中试听、重命名与管理，并在 Qwen3-TTS-Base、VoxCPM2 等所有声音克隆模型的下拉框中直接选用。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    name_tf,
                    ref_tf,
                ],
                spacing=12,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("保存音色", icon=ft.Icons.BOOKMARK_ADDED_ROUNDED, on_click=_do_save),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _on_delete_selected_voice_preset(self, e=None) -> None:
        sel = str(self.tts_voice_dropdown.value or "")
        if not sel.startswith("preset:"):
            return
        pid = sel.split(":", 1)[1]
        if delete_voice_preset(Path(self.config_service.get_data_dir()), pid):
            self.tts_voice_dropdown.value = ""
            self.delete_voice_preset_btn.visible = False
            if not self._pending_speaker_audio:
                self.tts_ref_text_tf.value = ""
            rec = self._active_model_record()
            ref_pol = self._active_reference_policy(rec)
            supports_clone = int(ref_pol.get("max_audios") or 0) > 0
            self._populate_tts_voice_dropdown(rec, ref_pol)
            self.tts_ref_text_tf.visible = supports_clone and bool(self._pending_speaker_audio)
            if self._active_capability() == "tts":
                self.send_btn.content = "克隆并合成" if (bool(self._pending_speaker_audio) and supports_clone) else "生成语音"
            if hasattr(self, "_refresh_media_library"):
                self._refresh_media_library(do_update=(self._active_mode == "media"))
            self._toast("已从常用音色库移除该音色")
            self._safe_update()

    async def _on_pick_images(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_imgs = int(pol.get("max_images") or 0)
        max_vids = int(pol.get("max_videos") or 0)
        is_img2svg = pol.get("mode") == "img2svg"
        if max_imgs <= 0 and max_vids <= 0:
            self._toast("当前模型仅支持纯文字输入，如需识别图片或视频请切换支持视觉输入的模型", error=True)
            return
        allow_video = (not is_img2svg) and (max_vids > 0)
        exts = ["png", "jpg", "jpeg", "webp", "bmp"] + (["mp4", "mov", "mkv", "webm"] if allow_video else [])
        files = await pick_files(
            self._saved_page,
            dialog_title=(
                "选择待矢量化的图片（限 1 张）"
                if is_img2svg
                else (f"选择图片(≤{max_imgs}张)或视频(≤{max_vids}段)" if allow_video else f"选择图片（单轮最多 {max_imgs} 张）")
            ),
            allowed_extensions=exts,
            allow_multiple=(max_imgs > 1 or max_vids > 1),
        )
        if not files:
            return
        if is_img2svg or (max_imgs == 1 and max_vids == 0):
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_images = [fp]
                if len(files) > 1:
                    self._toast("当前模型单次仅支持 1 张图片，已保留第 1 张")
        else:
            _v_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
            cur_vids = [p for p in self._pending_images if Path(p).suffix.lower() in _v_exts]
            cur_imgs = [p for p in self._pending_images if Path(p).suffix.lower() not in _v_exts]
            skipped_img = False
            skipped_vid = False
            for f in files:
                fp = getattr(f, "path", None)
                if not fp:
                    continue
                if Path(fp).suffix.lower() in _v_exts:
                    if fp not in cur_vids:
                        if len(cur_vids) < max_vids:
                            cur_vids.append(fp)
                        else:
                            skipped_vid = True
                else:
                    if fp not in cur_imgs:
                        if len(cur_imgs) < max_imgs:
                            cur_imgs.append(fp)
                        else:
                            skipped_img = True
            self._pending_images = cur_imgs + cur_vids
            if skipped_img:
                self._toast(f"当前模型上下文单轮最多支持 {max_imgs} 张图片，超出部分已自动忽略")
            elif skipped_vid:
                self._toast(f"当前模型单轮最多支持 {max_vids} 段视频，超出部分已自动忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_omni_audios(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_auds = int(pol.get("max_audios") or 0)
        if max_auds <= 0:
            self._toast("当前模型不支持语音输入，请切换 Omni 全模态模型", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title=f"选择语音文件（最多 {max_auds} 段，单段 ≤60 秒）",
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=max_auds > 1,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or fp in self._pending_audios:
                continue
            if not self._validate_and_cache_audio_candidate(fp, pol):
                continue
            if max_auds == 1:
                self._pending_audios = [fp]
                break
            if len(self._pending_audios) < max_auds:
                self._pending_audios.append(fp)
            else:
                self._toast(f"当前模型单轮最多支持 {max_auds} 段语音")
                break
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_docs(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_docs = int(pol.get("max_docs") or 0)
        if max_docs <= 0:
            self._toast("当前模型模式不支持附加文档", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title=f"选择需要阅读分析的文档（最多 {max_docs} 份）",
            allowed_extensions=["pdf", "docx", "txt", "md", "json", "csv", "py", "js", "ts", "sql", "yaml", "log"],
            allow_multiple=max_docs > 1,
        )
        if not files:
            return
        skipped = False
        for f in files:
            fp = getattr(f, "path", None)
            if fp and fp not in self._pending_docs:
                if len(self._pending_docs) < max_docs:
                    self._pending_docs.append(fp)
                else:
                    skipped = True
        if skipped:
            self._toast(f"单轮最多附加 {max_docs} 份参考文档，超出部分已忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_init_image(self, e=None) -> None:
        pol = self._active_reference_policy()
        slot_cap = 1 if pol.get("supports_end_image") else int(pol.get("max_images") or 0)
        if slot_cap <= 0:
            self._toast("当前模型为纯文本生成架构，不支持传入参考图", error=True)
            return
        is_multi = slot_cap > 1
        title = (
            f"选择参考图片（支持 1~{slot_cap} 张多图联合参考）"
            if is_multi
            else ("选择首帧图片（限 1 张，自动对齐视频宽高比）" if pol.get("capability") == "video_gen" else "选择参考底图（限 1 张）")
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=is_multi,
        )
        if not files:
            return
        if not is_multi:
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_ref_images = [fp]
                if len(files) > 1:
                    self._toast("当前模型最多支持 1 张参考底图，已使用第 1 张")
        else:
            skipped = False
            for f in files:
                fp = getattr(f, "path", None)
                if fp and fp not in self._pending_ref_images:
                    if len(self._pending_ref_images) < slot_cap:
                        self._pending_ref_images.append(fp)
                    else:
                        skipped = True
            if skipped:
                self._toast(f"当前模型最多支持 {slot_cap} 张参考图片，超出部分已自动忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_end_image(self, e=None) -> None:
        pol = self._active_reference_policy()
        if not pol.get("supports_end_image"):
            self._toast("当前视频模型不支持尾帧图（仅 FLF2V / FL2VA 首尾帧模型支持）", error=True)
            return
        files = await pick_files(
            self._saved_page,
            dialog_title="选择视频结尾画面（尾帧图 · 限 1 张）",
            allowed_extensions=["png", "jpg", "jpeg", "webp", "bmp"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            self._pending_end_image = files[0].path
            self._render_attachments_bar()
            self._safe_update()

    async def _on_pick_ref_videos(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_vids = int(pol.get("max_videos") or 0)
        if max_vids <= 0:
            self._toast("当前视频模型不支持参考视频输入（例如 FL2VA 仅支持首尾帧图片，Ref2VA 才支持参考视频）", error=True)
            return
        max_dur = int(float(pol.get("max_video_duration_s") or 10.0))
        title = (
            f"选择动作控制视频（限 1 段 · 建议 ≤{max_dur}秒）"
            if pol.get("mode") == "control_video"
            else f"选择参考视频（最多 {max_vids} 段 · 超 {max_dur} 秒自动截取并对齐 24fps）"
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["mp4", "mov", "mkv", "webm", "avi", "webp"],
            allow_multiple=max_vids > 1,
        )
        if not files:
            return
        if max_vids == 1:
            fp = getattr(files[0], "path", None)
            if fp:
                self._pending_ref_videos = [fp]
        else:
            skipped = False
            for f in files:
                fp = getattr(f, "path", None)
                if fp and fp not in self._pending_ref_videos:
                    if len(self._pending_ref_videos) < max_vids:
                        self._pending_ref_videos.append(fp)
                    else:
                        skipped = True
            if skipped:
                self._toast(f"当前模型最多支持 {max_vids} 段参考视频，超出部分已忽略")
        self._render_attachments_bar()
        self._safe_update()

    async def _on_pick_ref_audios(self, e=None) -> None:
        pol = self._active_reference_policy()
        max_auds = int(pol.get("max_audios") or 0)
        if max_auds <= 0:
            self._toast("当前模型不支持音频参考输入", error=True)
            return
        title = (
            "选择人物驱动音频（限 1 段 · ≤30秒）"
            if pol.get("mode") == "speech_to_video"
            else f"选择参考音频（最多 {max_auds} 段 · ≤30秒）"
        )
        files = await pick_files(
            self._saved_page,
            dialog_title=title,
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=max_auds > 1,
        )
        if not files:
            return
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or fp in self._pending_ref_audios:
                continue
            if not self._validate_and_cache_audio_candidate(fp, pol):
                continue
            if max_auds == 1:
                self._pending_ref_audios = [fp]
                break
            if len(self._pending_ref_audios) < max_auds:
                self._pending_ref_audios.append(fp)
            else:
                self._toast(f"当前模型最多支持 {max_auds} 段参考音频")
                break
        self._render_attachments_bar()
        self._safe_update()

    def apply_handoff_text(self, text: str) -> None:
        self._switch_to_mode("studio")
        self.prompt_input.value = text
        self._safe_update()

    def _pasted_media_dir(self) -> Path:
        cfg = getattr(self, "config_service", None)
        base: Optional[Path] = None
        if cfg is not None and hasattr(cfg, "get_data_dir"):
            try:
                base = Path(cfg.get_data_dir()) / "cache" / "pasted_media"
            except Exception:
                base = None
        if base is None:
            import tempfile

            base = Path(tempfile.gettempdir()) / "mtools_pasted_media"
        base.mkdir(parents=True, exist_ok=True)
        self._prune_cache_dir(base, keep_count=80)
        return base

    def _save_pasted_file_bytes(self, name: str, mime_type: str, raw_bytes: bytes) -> Optional[Path]:
        if not raw_bytes:
            return None
        out_dir = self._pasted_media_dir()
        mime_low = (mime_type or "").split(";", 1)[0].strip().lower()
        orig_suffix = Path(name or "").suffix.lower()

        mime_ext_map = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/webp": ".webp",
            "image/bmp": ".bmp",
            "image/gif": ".gif",
            "image/tiff": ".tiff",
            "image/heic": ".heic",
            "image/heif": ".heif",
            "application/pdf": ".pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
            "text/plain": ".txt",
            "text/markdown": ".md",
            "text/csv": ".csv",
            "application/json": ".json",
            "video/mp4": ".mp4",
            "video/quicktime": ".mov",
            "video/webm": ".webm",
            "video/x-matroska": ".mkv",
            "audio/wav": ".wav",
            "audio/x-wav": ".wav",
            "audio/mpeg": ".mp3",
            "audio/flac": ".flac",
            "audio/mp4": ".m4a",
            "audio/ogg": ".ogg",
        }
        known_exts = set(mime_ext_map.values()) | {
            ".tif", ".avi", ".m4v", ".aac", ".py", ".js", ".ts", ".sql", ".yaml", ".yml", ".log", ".gguf",
        }

        ext = orig_suffix if orig_suffix in known_exts else mime_ext_map.get(mime_low, "")
        if not ext:
            if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                ext = ".png"
            elif raw_bytes.startswith(b"\xff\xd8\xff"):
                ext = ".jpg"
            elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
                ext = ".webp"
            elif raw_bytes.startswith((b"GIF87a", b"GIF89a")):
                ext = ".gif"
            elif raw_bytes.startswith(b"BM"):
                ext = ".bmp"
            elif raw_bytes.startswith((b"II*\x00", b"MM\x00*")):
                ext = ".tiff"
            elif raw_bytes.startswith(b"%PDF"):
                ext = ".pdf"
            elif mime_low.startswith("image/"):
                ext = ".png"
            else:
                ext = orig_suffix or ".bin"

        needs_png_transcode = ext in {".tiff", ".tif", ".gif", ".heic", ".heif"} or (
            mime_low.startswith("image/") and ext not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        )
        stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", Path(name or "").stem).strip("_")[:32] or "clipboard"
        stamp = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"

        if needs_png_transcode:
            try:
                from PIL import Image, ImageOps

                with Image.open(io.BytesIO(raw_bytes)) as im:
                    im = ImageOps.exif_transpose(im)
                    if im.mode not in ("RGB", "RGBA"):
                        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                    dst = out_dir / f"{stem}_{stamp}.png"
                    im.save(dst, format="PNG")
                    return dst
            except Exception:
                if ext in {".tiff", ".tif", ".heic", ".heif"}:
                    return None

        dst = out_dir / f"{stem}_{stamp}{ext}"
        dst.write_bytes(raw_bytes)
        return dst

    def _pending_attachment_snapshot(self) -> tuple[Any, ...]:
        return (
            tuple(self._pending_images),
            tuple(self._pending_audios),
            tuple(self._pending_docs),
            tuple(self._pending_ref_images),
            self._pending_end_image,
            tuple(self._pending_ref_videos),
            tuple(self._pending_ref_audios),
            self._pending_speaker_audio,
        )

    def _clean_finder_filename_residue(self, bare_names: list[str]) -> None:
        """macOS Finder 复制文件后粘贴时，系统剪贴板常同时附带纯文件名文本；若输入框恰好仅被填入该文件名则自动清理。"""
        if not bare_names:
            return
        cur_val = (self.prompt_input.value or "").strip()
        if not cur_val:
            return
        candidates = {n.strip() for n in bare_names if n and n.strip()}
        joined_nl = "\n".join(n.strip() for n in bare_names if n and n.strip())
        if cur_val in candidates or (joined_nl and cur_val == joined_nl):
            self.prompt_input.value = ""

    def _ingest_pasted_paths(self, paths: list[Path], bare_names: Optional[list[str]] = None) -> bool:
        valid = [p for p in paths if p is not None and p.is_file()]
        if not valid:
            return False
        before = self._pending_attachment_snapshot()
        self._clean_finder_filename_residue(bare_names or [p.name for p in valid])
        self.add_files([str(p) for p in valid])
        after = self._pending_attachment_snapshot()
        if after != before:
            img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
            if len(valid) == 1 and valid[0].suffix.lower() in img_exts:
                self._toast("已从剪贴板粘贴图片")
            elif len(valid) == 1:
                self._toast(f"已从剪贴板粘贴：{valid[0].name}")
            else:
                self._toast(f"已从剪贴板粘贴 {len(valid)} 个文件")
            return True
        return False

    def _has_open_dialog_or_overlay(self) -> bool:
        page = getattr(self, "_saved_page", None)
        if page is None:
            return False
        dialogs_ctrl = getattr(page, "_dialogs", None)
        for d in getattr(dialogs_ctrl, "controls", None) or []:
            if getattr(d, "open", False) is True and not isinstance(d, ft.SnackBar):
                return True
        for c in getattr(page, "overlay", None) or []:
            if getattr(c, "open", False) is True and not isinstance(c, ft.SnackBar):
                return True
        legacy_dlg = getattr(page, "dialog", None)
        if legacy_dlg is not None and getattr(legacy_dlg, "open", False) is True:
            return True
        return False

    def _on_prompt_paste_files(self, e) -> None:
        """响应输入框原生的 Ctrl+V / Cmd+V 粘贴截图、复制图片或本地文件事件。"""
        if getattr(self, "_is_generating", False) or self._has_open_dialog_or_overlay():
            return
        pasted_list = list(getattr(e, "files", None) or [])
        if not pasted_list:
            return

        h = hashlib.sha1()
        for pf in pasted_list:
            b = getattr(pf, "bytes", b"") or b""
            h.update(str(len(b)).encode("ascii") + b":")
            h.update(b[:4096])
        sig = f"pf:{len(pasted_list)}:{h.hexdigest()[:16]}"
        now = time.monotonic()
        if (now - getattr(self, "_last_clipboard_paste_ts", 0.0)) < 0.45 and sig == getattr(self, "_last_clipboard_paste_sig", ""):
            return

        pol = self._active_reference_policy()
        saved: list[Path] = []
        bare_names: list[str] = []
        for pf in pasted_list:
            raw_b = getattr(pf, "bytes", None)
            if not raw_b:
                continue
            pf_name = str(getattr(pf, "name", "") or "")
            pf_mime = str(getattr(pf, "mime_type", "") or "")
            if pf_mime.lower().startswith("image/") and self._active_model_record() is not None and int(pol.get("max_images") or 0) <= 0:
                continue
            if pf_name:
                bare_names.append(pf_name)
                bare_names.append(Path(pf_name).name)
            dst = self._save_pasted_file_bytes(pf_name, pf_mime, raw_b)
            if dst is not None:
                saved.append(dst)

        if saved:
            self._last_clipboard_paste_ts = time.monotonic()
            self._last_clipboard_paste_sig = sig
            self._ingest_pasted_paths(saved, bare_names)

    def _extract_system_clipboard_files_or_image(self, *, allow_image: bool = True) -> tuple[list[Path], list[str], str]:
        """读取操作系统剪贴板中的复制文件路径或位图截图（纯文本不拦截，保持原生文本粘贴）。"""
        if sys.platform == "darwin":
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                from Foundation import NSURL

                pb = NSPasteboard.generalPasteboard()
                file_paths: list[Path] = []
                try:
                    url_objs = pb.readObjectsForClasses_options_([NSURL], None)
                    for u in url_objs or []:
                        if u is not None and u.isFileURL():
                            resolved_u = u.filePathURL() or u
                            if resolved_u is not None and resolved_u.path():
                                cand = Path(str(resolved_u.path()))
                                if cand.is_file():
                                    file_paths.append(cand)
                except Exception:
                    pass
                if file_paths:
                    raw_txt = pb.stringForType_(NSPasteboardTypeString)
                    bare = [str(raw_txt)] if raw_txt else []
                    bare.extend(p.name for p in file_paths)
                    sig = "mac_files:" + "|".join(str(p) for p in file_paths)
                    return file_paths, bare, sig
            except Exception:
                pass
        elif sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                shell32 = ctypes.windll.shell32
                CF_HDROP = 15
                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
                user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
                user32.GetClipboardData.argtypes = [wintypes.UINT]
                user32.GetClipboardData.restype = wintypes.HANDLE
                shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
                shell32.DragQueryFileW.restype = wintypes.UINT

                win_files: list[Path] = []
                if user32.IsClipboardFormatAvailable(CF_HDROP) and user32.OpenClipboard(None):
                    try:
                        h_drop = user32.GetClipboardData(CF_HDROP)
                        if h_drop:
                            cnt = int(shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0))
                            for idx_f in range(min(cnt, 32)):
                                need = int(shell32.DragQueryFileW(h_drop, idx_f, None, 0))
                                if need > 0:
                                    fbuf = ctypes.create_unicode_buffer(need + 2)
                                    shell32.DragQueryFileW(h_drop, idx_f, fbuf, need + 1)
                                    if fbuf.value:
                                        cand = Path(fbuf.value)
                                        if cand.is_file():
                                            win_files.append(cand)
                    finally:
                        user32.CloseClipboard()
                if win_files:
                    sig = "win_files:" + "|".join(str(p) for p in win_files)
                    return win_files, [p.name for p in win_files], sig
            except Exception:
                pass

        if not allow_image:
            return [], [], ""

        try:
            from services.platform_productivity_service import ClipboardHistoryService

            payload = ClipboardHistoryService.read_system_clipboard_payload()
            if payload and payload.get("kind") == "image" and payload.get("image") is not None:
                im = payload["image"]
                buf = io.BytesIO()
                im.save(buf, format="PNG")
                png_bytes = buf.getvalue()
                sig = f"clip_img:{hashlib.sha1(png_bytes[:8192]).hexdigest()[:16]}:{len(png_bytes)}"
                now = time.monotonic()
                if (now - getattr(self, "_last_clipboard_paste_ts", 0.0)) < 0.45 and sig == getattr(self, "_last_clipboard_paste_sig", ""):
                    return [], [], sig
                dst = self._save_pasted_file_bytes("clipboard.png", "image/png", png_bytes)
                if dst is not None:
                    return [dst], [], sig
        except Exception:
            pass
        return [], [], ""

    def handle_key_event(self, e: ft.KeyboardEvent) -> bool:
        """在对话创作页支持全局 Cmd+V / Ctrl+V 直接粘贴截图、网页复制图片或本地文件。"""
        if self._active_mode != "studio" or getattr(self, "_is_generating", False):
            return False
        if self._has_open_dialog_or_overlay():
            return False
        key_up = str(getattr(e, "key", "") or "").upper()
        if key_up != "V" or not (getattr(e, "meta", False) or getattr(e, "ctrl", False)):
            return False
        if getattr(e, "shift", False) or getattr(e, "alt", False):
            return False

        # 若 0.45s 内刚由输入框原生 on_paste_files 处理完同一次 Cmd+V（TIFF 与重编码 PNG 签名不同），直接去重避免双贴
        now = time.monotonic()
        last_sig = str(getattr(self, "_last_clipboard_paste_sig", "") or "")
        if (now - getattr(self, "_last_clipboard_paste_ts", 0.0)) < 0.45 and last_sig.startswith("pf:"):
            return False

        pol = self._active_reference_policy()
        allow_image = (self._active_model_record() is None) or int(pol.get("max_images") or 0) > 0
        paths, bare_names, sig = self._extract_system_clipboard_files_or_image(allow_image=allow_image)
        if not paths:
            return False

        now = time.monotonic()
        if (now - getattr(self, "_last_clipboard_paste_ts", 0.0)) < 0.45 and sig and sig == last_sig:
            return False

        self._last_clipboard_paste_ts = time.monotonic()
        self._last_clipboard_paste_sig = sig
        self._ingest_pasted_paths(paths, bare_names)
        return True

    def add_files(self, files: list) -> None:
        imported = 0
        pol = self._active_reference_policy()
        cap = str(pol.get("capability") or "chat")
        mode = str(pol.get("mode") or "")
        _img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
        _vid_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        _aud_exts = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
        _doc_exts = {
            ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml",
            ".log", ".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".htm", ".css", ".scss",
            ".pdf", ".docx", ".ini", ".cfg", ".conf", ".toml", ".sql", ".sh", ".bash", ".zsh",
            ".bat", ".ps1", ".c", ".h", ".cpp", ".hpp", ".cc", ".java", ".go", ".rs", ".rb",
            ".php", ".swift", ".kt", ".r", ".vue", ".svelte", ".env", ".gitignore", ".rst",
            ".tex", ".svg",
        }
        warn_msgs: list[str] = []

        for raw in files:
            p = Path(raw)
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            p_str = str(p)
            if ext == ".gguf":
                if self._is_generating or self._is_loading_model:
                    warn_msgs.append("正在生成或加载模型，请完成后再拖入导入 .gguf 模型")
                    continue
                try:
                    rec = self.gguf_service.import_local_gguf(p)
                    self._selected_model_id = rec["id"]
                    self.config_service.set_config_value("local_ai_selected_model_id", rec["id"])
                    self._current_session()["model_id"] = rec["id"]
                    self.engine_service.save_sessions(self._sessions)
                    pol = self._active_reference_policy(rec)
                    cap = str(pol.get("capability") or "chat")
                    mode = str(pol.get("mode") or "")
                    imported += 1
                except Exception as exc:
                    self._toast(f"导入失败: {exc}", error=True)
            elif ext in _img_exts:
                max_imgs = int(pol.get("max_images") or 0)
                if cap in ("image_gen", "video_gen"):
                    if max_imgs <= 0:
                        warn_msgs.append("当前模型为纯文字生成架构，不支持参考图片")
                    elif pol.get("supports_end_image"):
                        if not self._pending_ref_images:
                            self._pending_ref_images = [p_str]
                        elif p_str == self._pending_ref_images[0]:
                            warn_msgs.append("该图片已设为首帧，请拖入另一张图片作为尾帧")
                        elif not self._pending_end_image:
                            self._pending_end_image = p_str
                        else:
                            self._pending_end_image = p_str
                            warn_msgs.append("首尾帧模型最多支持首帧+尾帧 2 张图片，已更新尾帧图")
                    elif max_imgs == 1:
                        if self._pending_ref_images and self._pending_ref_images[0] != p_str:
                            warn_msgs.append("当前模型限 1 张参考底图，已替换为最新拖入的图片")
                        self._pending_ref_images = [p_str]
                    else:
                        if p_str not in self._pending_ref_images:
                            if len(self._pending_ref_images) < max_imgs:
                                self._pending_ref_images.append(p_str)
                            else:
                                warn_msgs.append(f"当前模型最多支持 {max_imgs} 张参考图")
                elif mode == "img2svg":
                    self._pending_images = [p_str]
                elif max_imgs > 0:
                    cur_i = [x for x in self._pending_images if Path(x).suffix.lower() not in _vid_exts]
                    if p_str not in self._pending_images:
                        if len(cur_i) < max_imgs:
                            self._pending_images.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型单轮最多支持 {max_imgs} 张图片")
                else:
                    warn_msgs.append("当前模型仅支持文字输入，无法接收图片")
            elif ext in _vid_exts:
                max_vids = int(pol.get("max_videos") or 0)
                if cap == "video_gen":
                    if max_vids <= 0:
                        warn_msgs.append("当前视频模型变体不支持参考视频输入（如 FL2VA 仅支持首尾帧图片）")
                    elif max_vids == 1:
                        self._pending_ref_videos = [p_str]
                    elif p_str not in self._pending_ref_videos and len(self._pending_ref_videos) < max_vids:
                        self._pending_ref_videos.append(p_str)
                    else:
                        warn_msgs.append(f"当前模型最多支持 {max_vids} 段参考视频")
                elif max_vids > 0:
                    cur_v = [x for x in self._pending_images if Path(x).suffix.lower() in _vid_exts]
                    if p_str not in self._pending_images:
                        if len(cur_v) < max_vids:
                            self._pending_images.append(p_str)
                        else:
                            warn_msgs.append(f"当前视觉模型单轮最多支持 {max_vids} 段视频")
                else:
                    warn_msgs.append("当前模型不支持视频输入")
            elif ext in _aud_exts:
                max_auds = int(pol.get("max_audios") or 0)
                if max_auds <= 0:
                    warn_msgs.append("当前模型不支持外部参考音频输入")
                elif self._validate_and_cache_audio_candidate(p_str, pol):
                    if cap == "tts":
                        self._pending_speaker_audio = p_str
                        if str(self.tts_voice_dropdown.value or "").startswith("preset:"):
                            self.tts_voice_dropdown.value = ""
                        self.delete_voice_preset_btn.visible = False
                        self.save_voice_preset_btn.visible = True
                        self.tts_ref_text_tf.value = ""
                        self.tts_ref_text_tf.visible = True
                        self.send_btn.content = "克隆并合成"
                        self.pick_speaker_btn.content = "更换参考人声 (1/1)"
                    elif cap == "video_gen":
                        if max_auds == 1:
                            self._pending_ref_audios = [p_str]
                        elif p_str not in self._pending_ref_audios and len(self._pending_ref_audios) < max_auds:
                            self._pending_ref_audios.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型最多支持 {max_auds} 段参考音频")
                    else:
                        if max_auds == 1:
                            self._pending_audios = [p_str]
                        elif p_str not in self._pending_audios and len(self._pending_audios) < max_auds:
                            self._pending_audios.append(p_str)
                        else:
                            warn_msgs.append(f"当前模型最多支持 {max_auds} 段语音")
            else:
                if ext not in _doc_exts:
                    warn_msgs.append(f"暂不支持该文件格式（{ext or p.name}），请上传文本/代码、PDF 或 DOCX 文档")
                    continue
                max_docs = int(pol.get("max_docs") or 0)
                if max_docs <= 0:
                    warn_msgs.append("当前生成模式不支持附加文档")
                elif p_str not in self._pending_docs:
                    if len(self._pending_docs) < max_docs:
                        self._pending_docs.append(p_str)
                    else:
                        warn_msgs.append(f"单轮最多附加 {max_docs} 份文档")

        if imported > 0:
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._refresh_top_status()
            self._render_current_conversation()
            self._toast(f"已成功添加 {imported} 款本地模型")
        else:
            self._switch_to_mode("studio")
            self._render_attachments_bar()
            if warn_msgs:
                self._toast(warn_msgs[0])
        self._safe_update()
