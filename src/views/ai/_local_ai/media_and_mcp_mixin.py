# -*- coding: utf-8 -*-
"""本地 AI 视图：独立「媒体库」与「MCP 工具」标签页面板构建与交互。"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
from typing import Any, Optional
from urllib.parse import urlparse

import flet as ft

from components.inline_media_player import (
    build_inline_audio_player,
    build_inline_video_player,
    cleanup_inline_audio_cache_for_media,
    stop_all_inline_media_players,
)
from components.media_previewer import (
    close_media_preview,
    open_image_preview,
    open_svg_preview,
    wrap_preview_trigger,
)
from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    WorkspaceActionPill,
    empty_state_box,
    kv_row,
    result_list_tile,
    segmented_tabs,
    status_pill,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants.fonts import MONO_FONT_FAMILY
from services.local_ai_agent_harness import (
    build_cua_driver_mcp_preset,
    detect_cua_driver_binary,
)
from services.local_ai_engine_service import LocalAiEngineService
from utils.lifecycle import close_dialog
from utils.tool_handoff import send_to_tool
from ._compat import pick_files, reveal_in_file_manager
from .helpers import (
    _fmt_size,
    _friendly_model_name,
    delete_voice_preset,
    list_saved_voice_presets,
    update_voice_preset,
)

_MEDIA_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_MEDIA_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
_MEDIA_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
_MEDIA_SVG_EXTS = {".svg"}
_MEDIA_KIND_META: dict[str, tuple[str, str, Any]] = {
    "image": ("图片", "info", ft.Icons.IMAGE_OUTLINED),
    "video": ("视频", "warn", ft.Icons.MOVIE_CREATION_OUTLINED),
    "audio": ("音频", "ok", ft.Icons.GRAPHIC_EQ_ROUNDED),
    "svg": ("SVG 矢量", "ok", ft.Icons.POLYLINE_OUTLINED),
    "voice_preset": ("常用音色", "ok", ft.Icons.RECORD_VOICE_OVER_ROUNDED),
}


def _classify_media_ext(path: Path) -> str:
    name_low = path.name.lower()
    if name_low.endswith(".preview.png"):
        return ""
    ext = path.suffix.lower()
    if ext in _MEDIA_SVG_EXTS:
        return "svg"
    if ext in (".gif", ".webp") and name_low.startswith("vid_"):
        return "video"
    if ext in _MEDIA_IMAGE_EXTS:
        return "image"
    if ext in _MEDIA_VIDEO_EXTS:
        return "video"
    if ext in _MEDIA_AUDIO_EXTS:
        return "audio"
    return ""


def _safe_mcp_server_id(raw: str) -> str:
    """将任意服务名（含中文/特殊字符）转换为非空 ASCII ID，避免 upsert_server 丢弃并抛出 StopIteration。"""
    raw_s = str(raw or "").strip()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_s).strip("-")
    if slug:
        return slug
    digest = hashlib.sha1((raw_s or "mcp").encode("utf-8")).hexdigest()[:8]
    return f"mcp-{digest}"


def _format_mcp_args(args: list[Any]) -> str:
    items = [str(a) for a in (args or [])]
    if not items:
        return ""
    if os.name == "nt":
        return subprocess.list2cmdline(items)
    return " ".join(shlex.quote(a) for a in items)


class LocalAiMediaAndMcpMixin:
    """本地 AI 视图：独立「媒体库」与「MCP 工具」标签页。"""

    # ══════════════════════════════════════════════════════════════════════
    # 1. 媒体库 (Generated Media Library)
    # ══════════════════════════════════════════════════════════════════════

    def _build_media_pane(self) -> ft.Container:
        self._media_category: str = "all"
        self._media_items: list[dict[str, Any]] = []
        self._selected_media_path: str = ""
        self._last_inspected_media_path: str = ""

        self.media_cat_tabs, self._set_media_cat_tab = segmented_tabs(
            [
                ("all", "全部", ft.Icons.APPS_ROUNDED),
                ("image", "图片", ft.Icons.IMAGE_OUTLINED),
                ("video", "视频", ft.Icons.MOVIE_CREATION_OUTLINED),
                ("audio", "音频", ft.Icons.GRAPHIC_EQ_ROUNDED),
                ("svg", "矢量 SVG", ft.Icons.POLYLINE_OUTLINED),
                ("voice_preset", "音色库", ft.Icons.RECORD_VOICE_OVER_ROUNDED),
            ],
            "all",
            self._on_media_cat_change,
        )
        self.media_count_pill = status_pill("0 项作品", tone="neutral")
        self.media_search_tf = workspace_text_field(
            hint_text="搜索提示词、文件名或音色名…",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            width=216,
            on_change=self._on_media_search_change,
        )
        self.media_import_voice_btn = WorkspaceActionPill(
            "导入音色",
            ft.Icons.MIC_NONE_ROUNDED,
            lambda _: self._saved_page and self._saved_page.run_task(self._import_external_voice_to_library),
            tooltip="从本地导入一段 3~15 秒 WAV/MP3 人声样本存入音色库",
        )
        self.media_open_dir_btn = WorkspaceActionPill(
            "输出目录",
            ft.Icons.FOLDER_OPEN_OUTLINED,
            lambda _: self._open_ai_studio_output_dir(),
            tooltip="打开生成媒体文件目录",
        )
        self.media_refresh_btn = WorkspaceActionPill(
            "刷新",
            ft.Icons.REFRESH_ROUNDED,
            lambda _: self._refresh_media_library(do_update=True),
            tooltip="重新扫描生成的图片、视频、音频、SVG 与常用音色库",
        )

        media_toolbar = ft.Container(
            on_size_change=self._on_media_toolbar_resize,
            content=ft.Row(
                controls=[
                    self.media_cat_tabs,
                    self.media_count_pill,
                    ft.Container(expand=True),
                    self.media_search_tf,
                    self.media_import_voice_btn,
                    self.media_open_dir_btn,
                    self.media_refresh_btn,
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.media_empty_box = empty_state_box(
            ft.Icons.PERM_MEDIA_OUTLINED,
            "暂无生成的媒体作品",
            "通过对话创作或开放接口生成的图片、视频、音频与 SVG 会自动汇总于此",
            button_label="前往对话创作",
            button_icon=ft.Icons.AUTO_AWESOME_OUTLINED,
            on_click=lambda _: self._switch_to_mode("studio"),
            expand=True,
        )
        self.media_list_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_panel = workspace_panel(
            ft.Column(
                controls=[self.media_empty_box, self.media_list_col],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        self.media_detail_empty_box = empty_state_box(
            ft.Icons.VISIBILITY_OUTLINED,
            "选择左侧作品预览详情",
            "",
            expand=True,
        )
        self.media_detail_col = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_panel = workspace_panel(
            ft.Column(
                controls=[self.media_detail_empty_box, self.media_detail_col],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        return ft.Container(
            content=ft.Column(
                controls=[
                    media_toolbar,
                    ResizableSplitRow(
                        left_panel,
                        right_panel,
                        initial_ratio=0.54,
                        min_ratio=0.34,
                        max_ratio=0.72,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    def _on_media_toolbar_resize(self, e) -> None:
        try:
            w = float(getattr(e, "width", 0) or 0)
        except (TypeError, ValueError):
            return
        if w <= 0:
            return
        narrow = w < 940.0
        self.media_import_voice_btn.set_compact(narrow, do_update=True)
        self.media_open_dir_btn.set_compact(narrow, do_update=True)
        self.media_refresh_btn.set_compact(narrow, do_update=True)
        target_sw = 160 if narrow else 216
        if self.media_search_tf.width != target_sw:
            self.media_search_tf.width = target_sw
            self._safe_update(self.media_search_tf)
        right_reserve = float(target_sw) + (120.0 if narrow else 245.0) + 92.0
        self.media_cat_tabs.set_available_width(max(140.0, w - right_reserve), do_update=True)

    def _ai_studio_output_dir(self) -> Path:
        out = Path(self.config_service.get_output_dir()) / "ai_studio"
        out.mkdir(parents=True, exist_ok=True)
        return out

    def _resolve_media_image_src(self, path_str: str, *, kind: str = "", svg_code: str = "") -> Any:
        if kind == "svg" and svg_code:
            return svg_code.encode("utf-8")
        if getattr(self._saved_page, "web", False) and path_str:
            try:
                p = Path(path_str)
                if p.is_file() and p.stat().st_size <= 12 * 1024 * 1024:
                    return p.read_bytes()
            except OSError:
                pass
        return path_str

    def _open_ai_studio_output_dir(self) -> None:
        reveal_in_file_manager(self._ai_studio_output_dir())

    def _collect_all_generated_media(self) -> list[dict[str, Any]]:
        session_meta: dict[str, dict[str, Any]] = {}
        candidate_paths: dict[str, Path] = {}

        for sess in self._sessions or []:
            s_id = str(sess.get("id") or "")
            s_title = str(sess.get("title") or "新对话")
            last_prompt = ""
            for msg in sess.get("messages") or []:
                role = str(msg.get("role") or "")
                if role == "user":
                    txt = str(msg.get("content") or "").strip()
                    if txt:
                        last_prompt = txt
                    continue
                if role != "assistant":
                    continue

                svg_code = str(msg.get("svg_code") or "")
                svg_p = str(msg.get("svg_path") or "")
                raw_paths: list[str] = []
                for key in ("image_path", "video_path", "audio_path", "svg_path"):
                    if key == "svg_path" and msg.get("svg_deleted"):
                        continue
                    val = str(msg.get(key) or "").strip()
                    if val:
                        raw_paths.append(val)
                for af in msg.get("agent_files") or []:
                    if af:
                        raw_paths.append(str(af))

                aud_kind = str(msg.get("audio_kind") or "")
                dur_s = msg.get("duration_s")
                sr = int(msg.get("sample_rate") or 0)
                metrics_str = str(msg.get("metrics") or "").strip()
                if not metrics_str and (dur_s or sr):
                    parts = []
                    if aud_kind:
                        parts.append(aud_kind)
                    if dur_s:
                        parts.append(f"{dur_s}s")
                    if sr:
                        parts.append(f"{sr / 1000.0:g} kHz")
                    metrics_str = " · ".join(parts)

                video_path_str = str(msg.get("video_path") or "").strip()
                video_resolved = ""
                if video_path_str:
                    try:
                        video_resolved = str(Path(video_path_str).resolve())
                    except OSError:
                        video_resolved = ""
                for rp in raw_paths:
                    p_obj = Path(rp)
                    if not p_obj.is_file() or not _classify_media_ext(p_obj):
                        continue
                    try:
                        resolved = str(p_obj.resolve())
                    except OSError:
                        continue
                    candidate_paths[resolved] = p_obj
                    session_meta[resolved] = {
                        "prompt": last_prompt,
                        "model": _friendly_model_name(str(msg.get("model") or "")),
                        "metrics": metrics_str,
                        "audio_kind": aud_kind,
                        "duration_s": float(dur_s or 0.0) if dur_s is not None else 0.0,
                        "is_video": bool(video_resolved and resolved == video_resolved),
                        "svg_code": svg_code if p_obj.suffix.lower() == ".svg" else "",
                        "session_id": s_id,
                        "session_title": s_title,
                    }

        out_root = Path(self.config_service.get_output_dir()) / "ai_studio"
        if out_root.is_dir():
            try:
                for p_obj in out_root.iterdir():
                    if not p_obj.is_file() or p_obj.name.startswith("."):
                        continue
                    if not _classify_media_ext(p_obj):
                        continue
                    try:
                        resolved = str(p_obj.resolve())
                    except OSError:
                        continue
                    candidate_paths.setdefault(resolved, p_obj)
            except OSError:
                pass

        items: list[dict[str, Any]] = []
        for resolved, p_obj in candidate_paths.items():
            kind = _classify_media_ext(p_obj)
            if not kind:
                continue
            try:
                st = p_obj.stat()
            except OSError:
                continue
            meta = session_meta.get(resolved, {})
            if meta.get("is_video"):
                kind = "video"
            thumb_src = ""
            if kind in ("image", "svg"):
                thumb_src = str(p_obj)
            elif kind == "video":
                if p_obj.suffix.lower() in (".gif", ".webp"):
                    thumb_src = str(p_obj)
                else:
                    new_sidecar = p_obj.with_name(f"{p_obj.name}.preview.png")
                    legacy_sidecar = p_obj.with_suffix(".preview.png")
                    if new_sidecar.is_file():
                        thumb_src = str(new_sidecar)
                    elif legacy_sidecar.is_file():
                        thumb_src = str(legacy_sidecar)
                    else:
                        self._schedule_media_video_thumb(p_obj, new_sidecar)

            svg_code_val = str(meta.get("svg_code") or "")
            if kind == "svg" and not svg_code_val:
                try:
                    svg_code_val = p_obj.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    svg_code_val = ""

            items.append(
                {
                    "path": str(p_obj),
                    "resolved": resolved,
                    "name": p_obj.name,
                    "file_name": p_obj.name,
                    "kind": kind,
                    "size_bytes": int(st.st_size),
                    "mtime": float(st.st_mtime),
                    "time_str": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    "prompt": str(meta.get("prompt") or ""),
                    "model": str(meta.get("model") or ""),
                    "metrics": str(meta.get("metrics") or ""),
                    "audio_kind": str(meta.get("audio_kind") or ""),
                    "duration_s": float(meta.get("duration_s") or 0.0),
                    "svg_code": svg_code_val,
                    "session_id": str(meta.get("session_id") or ""),
                    "session_title": str(meta.get("session_title") or ""),
                    "thumb_src": thumb_src,
                }
            )

        # 合并本地常用音色库（用于 Qwen3-TTS-Base / VoxCPM2 等零样本克隆模型）
        presets = list_saved_voice_presets(Path(self.config_service.get_data_dir()))
        for vp in presets:
            vp_obj = Path(vp["audio_path"])
            if not vp_obj.is_file():
                continue
            try:
                st_v = vp_obj.stat()
                resolved_v = str(vp_obj.resolve())
            except OSError:
                continue
            items.append(
                {
                    "path": str(vp_obj),
                    "resolved": resolved_v,
                    "name": vp["name"],
                    "file_name": vp_obj.name,
                    "preset_id": vp["id"],
                    "kind": "voice_preset",
                    "size_bytes": int(st_v.st_size),
                    "mtime": float(st_v.st_mtime),
                    "time_str": datetime.fromtimestamp(st_v.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    "prompt": vp.get("ref_text") or "",
                    "model": "支持全部克隆模型共享",
                    "metrics": "常用克隆音色样本",
                    "audio_kind": "常用音色",
                    "svg_code": "",
                    "session_id": "",
                    "session_title": "",
                    "thumb_src": "",
                }
            )

        items.sort(key=lambda x: (x["mtime"], x["name"]), reverse=True)
        return items

    def _schedule_media_video_thumb(self, vid_p: Path, thumb_p: Path) -> None:
        in_flight = getattr(self, "_media_thumb_inflight", None)
        if not isinstance(in_flight, set):
            in_flight = set()
            self._media_thumb_inflight = in_flight
        key = str(thumb_p)
        if key in in_flight:
            return
        in_flight.add(key)

        def _worker() -> None:
            try:
                import cv2

                cap = cv2.VideoCapture(str(vid_p))
                try:
                    if not cap.isOpened():
                        return
                    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    if total_f > 2:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, total_f // 2)
                    ok_f, bgr = cap.read()
                finally:
                    cap.release()
                if not ok_f or bgr is None:
                    return
                ok_e, buf = cv2.imencode(".png", bgr)
                if not ok_e:
                    return
                tmp_p = thumb_p.with_name(f"{thumb_p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                try:
                    tmp_p.write_bytes(buf.tobytes())
                    os.replace(tmp_p, thumb_p)
                except Exception:
                    tmp_p.unlink(missing_ok=True)
                    return

                def _refresh_ui() -> None:
                    if getattr(self, "_active_mode", "") == "media":
                        self._refresh_media_library(do_update=True)

                run_ui = getattr(self, "_run_on_ui", None)
                if callable(run_ui):
                    run_ui(_refresh_ui)
            except Exception:
                pass
            finally:
                in_flight.discard(key)

        threading.Thread(target=_worker, daemon=True, name="media-lib-thumb").start()

    def _filtered_media_items(self) -> list[dict[str, Any]]:
        cat = str(getattr(self, "_media_category", "all") or "all")
        kw = str(getattr(self.media_search_tf, "value", "") or "").strip().lower() if hasattr(self, "media_search_tf") else ""
        out: list[dict[str, Any]] = []
        for it in self._media_items:
            if cat != "all" and it["kind"] != cat:
                continue
            if kw:
                hay = (
                    f"{it['name']} {it.get('file_name', '')} {it['prompt']} "
                    f"{it['model']} {it['metrics']} {it.get('audio_kind', '')} {it.get('session_title', '')}"
                ).lower()
                if kw not in hay:
                    continue
            out.append(it)
        return out

    def _on_media_cat_change(self, cat_key: str) -> None:
        self._media_category = cat_key
        self._render_media_list_and_inspector()
        self._safe_update(self.media_pane)

    def _on_media_search_change(self, _e=None) -> None:
        self._render_media_list_and_inspector()
        self._safe_update(self.media_pane)

    def _refresh_media_library(self, *, do_update: bool = False) -> None:
        self._media_items = self._collect_all_generated_media()
        self._render_media_list_and_inspector()
        if do_update:
            self._safe_update(self.media_pane)

    def _select_media_item(self, path_str: str) -> None:
        if self._selected_media_path == path_str:
            return
        self._selected_media_path = path_str
        self._render_media_list_and_inspector()
        self._safe_update(self.media_pane)

    def _render_media_list_and_inspector(self) -> None:
        filtered = self._filtered_media_items()
        total_cnt = len(self._media_items)
        pill_txt = f"{len(filtered)} / {total_cnt} 项作品" if len(filtered) != total_cnt else f"{total_cnt} 项作品"
        new_pill = status_pill(pill_txt, tone="info" if filtered else "neutral")
        self.media_count_pill.bgcolor = new_pill.bgcolor
        self.media_count_pill.content = new_pill.content

        if not filtered:
            is_voice_tab = (str(getattr(self, "_media_category", "all") or "all") == "voice_preset")
            self.media_empty_box = empty_state_box(
                ft.Icons.RECORD_VOICE_OVER_ROUNDED if is_voice_tab else ft.Icons.PERM_MEDIA_OUTLINED,
                "音色库暂无常用人声样本" if is_voice_tab else "暂无生成的媒体作品",
                (
                    "点击下方或右上角「导入音色」上传 3~15 秒清晰人声，或在对话创作的语音卡片上点击「存入音色库」"
                    if is_voice_tab
                    else "通过对话创作或开放接口生成的图片、视频、音频与 SVG 会自动汇总于此"
                ),
                button_label="导入本地人声样本" if is_voice_tab else "前往对话创作",
                button_icon=ft.Icons.MIC_NONE_ROUNDED if is_voice_tab else ft.Icons.AUTO_AWESOME_OUTLINED,
                on_click=(
                    (lambda _: self._saved_page and self._saved_page.run_task(self._import_external_voice_to_library))
                    if is_voice_tab
                    else (lambda _: self._switch_to_mode("studio"))
                ),
                expand=True,
            )
            if self.media_list_col.parent is not None and isinstance(self.media_list_col.parent, ft.Column):
                self.media_list_col.parent.controls[0] = self.media_empty_box
            if getattr(self, "_active_mode", "") == "media" and getattr(self, "_last_inspected_media_path", ""):
                stop_all_inline_media_players()
                self._last_inspected_media_path = ""
            self.media_empty_box.visible = True
            self.media_list_col.visible = False
            self.media_list_col.controls = []
            self.media_detail_empty_box.visible = True
            self.media_detail_col.visible = False
            self.media_detail_col.controls = []
            return

        if not any(it["path"] == self._selected_media_path for it in filtered):
            self._selected_media_path = filtered[0]["path"]

        self.media_empty_box.visible = False
        self.media_list_col.visible = True

        cards: list[ft.Control] = []
        for it in filtered:
            is_sel = it["path"] == self._selected_media_path
            kind = it["kind"]
            k_lbl, k_tone, k_ico = _MEDIA_KIND_META.get(kind, ("媒体", "neutral", ft.Icons.PERM_MEDIA_OUTLINED))
            if kind == "audio" and it.get("audio_kind"):
                k_lbl = it["audio_kind"]

            if it["thumb_src"]:
                thumb_ctrl: ft.Control = ft.Container(
                    width=72,
                    height=54,
                    border_radius=7,
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                    bgcolor="#FFFFFF" if kind == "svg" else ft.Colors.SURFACE_CONTAINER_LOWEST,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.OUTLINE_VARIANT)),
                    padding=4 if kind == "svg" else 0,
                    content=ft.Image(
                        src=self._resolve_media_image_src(it["thumb_src"], kind=kind, svg_code=it.get("svg_code", "")),
                        width=72,
                        height=54,
                        fit=ft.BoxFit.CONTAIN if kind == "svg" else ft.BoxFit.COVER,
                    ),
                )
            else:
                aud_music = kind == "audio" and "音乐" in str(it.get("audio_kind") or "")
                thumb_ctrl = ft.Container(
                    width=72,
                    height=54,
                    border_radius=7,
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.24, ft.Colors.PRIMARY)),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(
                        ft.Icons.MUSIC_NOTE_ROUNDED if aud_music else k_ico,
                        size=22,
                        color=ft.Colors.PRIMARY,
                    ),
                )

            title_txt = (
                it["name"]
                if kind == "voice_preset"
                else (it["prompt"].replace("\n", " ").strip() or it["name"])
            )
            meta_segs = [_fmt_size(it["size_bytes"]), it["time_str"]]
            if it["model"]:
                meta_segs.insert(0, it["model"])

            quick_icon = ft.Icons.ZOOM_IN_ROUNDED if kind in ("image", "svg") else ft.Icons.PLAY_ARROW_ROUNDED
            quick_tip = "全屏预览" if kind in ("image", "svg") else "立即播放"

            cards.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=(
                        ft.Colors.with_opacity(0.15, ft.Colors.PRIMARY)
                        if is_sel
                        else ft.Colors.SURFACE_CONTAINER_HIGH
                    ),
                    border=ft.Border.all(
                        1,
                        ft.Colors.with_opacity(0.45, ft.Colors.PRIMARY)
                        if is_sel
                        else ft.Colors.OUTLINE_VARIANT,
                    ),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=9, vertical=7),
                    ink=True,
                    on_click=lambda _, p=it["path"]: self._select_media_item(p),
                    content=ft.Row(
                        controls=[
                            thumb_ctrl,
                            ft.Column(
                                controls=[
                                    ft.Text(
                                        title_txt,
                                        size=12.5,
                                        weight=ft.FontWeight.W_600 if is_sel else ft.FontWeight.W_500,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Row(
                                        controls=[
                                            status_pill(k_lbl, tone=k_tone),
                                            ft.Text(
                                                " · ".join(meta_segs),
                                                size=11,
                                                color=ft.Colors.ON_SURFACE_VARIANT,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                                expand=True,
                                            ),
                                        ],
                                        spacing=6,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                ],
                                spacing=4,
                                tight=True,
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=quick_icon,
                                icon_size=16,
                                width=28,
                                height=28,
                                padding=0,
                                tooltip=quick_tip,
                                on_click=lambda _, item_obj=it: self._open_media_item_preview_or_play(item_obj),
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        self.media_list_col.controls = cards

        selected = next((it for it in filtered if it["path"] == self._selected_media_path), filtered[0])
        self._render_media_inspector(selected, filtered)

    def _render_media_inspector(self, item: dict[str, Any], current_list: list[dict[str, Any]]) -> None:
        kind = item["kind"]
        p_str = item["path"]
        prev_p = getattr(self, "_last_inspected_media_path", "")
        if getattr(self, "_active_mode", "") == "media" and (
            prev_p != p_str or (prev_p and not Path(prev_p).is_file())
        ):
            stop_all_inline_media_players()
        if getattr(self, "_active_mode", "") == "media":
            self._last_inspected_media_path = p_str
        self.media_detail_empty_box.visible = False
        self.media_detail_col.visible = True
        k_lbl, k_tone, k_ico = _MEDIA_KIND_META.get(kind, ("媒体", "neutral", ft.Icons.PERM_MEDIA_OUTLINED))
        if kind == "audio" and item.get("audio_kind"):
            k_lbl = item["audio_kind"]

        # 1. 顶部预览舞台
        if kind in ("image", "svg"):
            preview_stage: ft.Control = SurfaceContainer(
                surface_role="input",
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=10,
                padding=10,
                alignment=ft.Alignment.CENTER,
                content=wrap_preview_trigger(
                    ft.Image(
                        src=self._resolve_media_image_src(p_str, kind=kind, svg_code=item.get("svg_code", "")),
                        height=220,
                        fit=ft.BoxFit.CONTAIN,
                        border_radius=6,
                    ),
                    on_click=lambda _, it_obj=item, lst=current_list: self._open_media_library_lightbox(it_obj, lst),
                    badge_text="全屏预览",
                    tooltip="点击全屏预览并支持滚轮无损缩放与上下张翻页",
                    bgcolor="#FFFFFF" if kind == "svg" else None,
                    padding=8 if kind == "svg" else 0,
                    alignment=ft.Alignment.CENTER,
                ),
            )
        elif kind == "video":
            thumb_resolved = self._resolve_media_image_src(item["thumb_src"]) if item["thumb_src"] else ""
            preview_stage = SurfaceContainer(
                surface_role="input",
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=10,
                padding=10,
                alignment=ft.Alignment.CENTER,
                content=build_inline_video_player(
                    self._saved_page,
                    p_str,
                    preview_img_src=thumb_resolved,
                    height=195,
                    on_open_fullscreen=lambda vp=p_str: self._open_video_preview(vp),
                ),
            )
        else:
            aud_music = "音乐" in str(item.get("audio_kind") or "")
            preview_stage = SurfaceContainer(
                surface_role="input",
                height=186,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=10,
                padding=12,
                alignment=ft.Alignment.CENTER,
                content=ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                ft.Container(
                                    width=36,
                                    height=36,
                                    border_radius=10,
                                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                                    border=ft.Border.all(1, ft.Colors.with_opacity(0.24, ft.Colors.PRIMARY)),
                                    alignment=ft.Alignment.CENTER,
                                    content=ft.Icon(
                                        ft.Icons.MUSIC_NOTE_ROUNDED if aud_music else ft.Icons.GRAPHIC_EQ_ROUNDED,
                                        size=20,
                                        color=ft.Colors.PRIMARY,
                                    ),
                                ),
                                ft.Text(
                                    item["name"],
                                    size=12.5,
                                    weight=ft.FontWeight.W_600,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True,
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        build_inline_audio_player(
                            self._saved_page,
                            p_str,
                            duration_s=float(item.get("duration_s") or 0.0),
                        ),
                        ft.Row(
                            controls=[
                                ft.OutlinedButton(
                                    "另存音频",
                                    icon=ft.Icons.SAVE_ALT_ROUNDED,
                                    height=30,
                                    on_click=lambda _, ap=p_str: self._saved_page.run_task(self._save_generated_audio_as, ap),
                                ),
                                ft.OutlinedButton(
                                    "系统播放",
                                    icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                    height=30,
                                    on_click=lambda _, ap=p_str: LocalAiEngineService.play_local_media(ap),
                                ),
                            ],
                            spacing=8,
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        # 2. 操作栏
        actions: list[ft.Control] = []
        if kind == "voice_preset":
            actions.append(
                ft.FilledButton(
                    "去克隆配音",
                    icon=ft.Icons.RECORD_VOICE_OVER_ROUNDED,
                    height=32,
                    on_click=lambda _, it_obj=item: self._use_voice_preset_in_studio(it_obj),
                )
            )
            actions.append(
                ft.FilledTonalButton(
                    "编辑名称/台词",
                    icon=ft.Icons.EDIT_OUTLINED,
                    height=32,
                    on_click=lambda _, it_obj=item: self._open_edit_voice_preset_dialog(it_obj),
                )
            )
        elif kind in ("image", "video", "audio"):
            actions.append(
                ft.FilledButton(
                    "设为参考继续创作",
                    icon=ft.Icons.AUTO_FIX_HIGH_ROUNDED,
                    height=32,
                    on_click=lambda _, it_obj=item: self._reuse_media_in_studio(it_obj, attach_ref=True),
                )
            )
            if kind == "audio" and "音乐" not in str(item.get("audio_kind") or ""):
                actions.append(
                    ft.FilledTonalButton(
                        "存入音色库",
                        icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
                        height=32,
                        on_click=lambda _, fp=p_str, pr=item.get("prompt", ""): self._open_save_voice_preset_dialog(
                            audio_path=fp, default_ref_text=pr
                        ),
                    )
                )
        if item["prompt"] and kind != "voice_preset":
            actions.append(
                ft.FilledTonalButton(
                    "复用提示词",
                    icon=ft.Icons.EDIT_NOTE_ROUNDED,
                    height=32,
                    on_click=lambda _, it_obj=item: self._reuse_media_in_studio(it_obj, attach_ref=False),
                )
            )
        if kind in ("image", "svg"):
            actions.append(
                ft.OutlinedButton(
                    "大图预览",
                    icon=ft.Icons.ZOOM_IN_ROUNDED,
                    height=32,
                    on_click=lambda _, it_obj=item, lst=current_list: self._open_media_library_lightbox(it_obj, lst),
                )
            )
            if kind == "image":
                actions.append(
                    ft.OutlinedButton(
                        "高清放大",
                        icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED,
                        height=32,
                        on_click=lambda _, fp=p_str: send_to_tool(self._saved_page, "image.enhance", files=[Path(fp)]),
                    )
                )
            else:
                actions.append(
                    ft.OutlinedButton(
                        "编辑 SVG",
                        icon=ft.Icons.POLYLINE_OUTLINED,
                        height=32,
                        on_click=lambda _, sc=item["svg_code"]: send_to_tool(self._saved_page, "others.svg_tool", text=sc),
                    )
                )
        elif kind == "video":
            actions.append(
                ft.FilledTonalButton(
                    "软件内播放",
                    icon=ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                    height=32,
                    on_click=lambda _, vp=p_str: self._open_video_preview(vp),
                )
            )
            actions.append(
                ft.OutlinedButton(
                    "系统播放",
                    icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                    height=32,
                    on_click=lambda _, vp=p_str: LocalAiEngineService.play_local_media(vp),
                )
            )

        actions.append(
            ft.OutlinedButton(
                "定位文件",
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                height=32,
                on_click=lambda _, fp=p_str: reveal_in_file_manager(fp),
            )
        )
        actions.append(
            ft.IconButton(
                icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                icon_size=16,
                icon_color=ft.Colors.ERROR,
                width=32,
                height=32,
                padding=0,
                tooltip="删除该媒体文件",
                on_click=lambda _, it_obj=item: self._on_confirm_delete_media_item(it_obj),
            )
        )

        sections: list[ft.Control] = [
            preview_stage,
            ft.Row(
                controls=actions,
                spacing=6,
                run_spacing=6,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ]

        # 3. 提示词 / 样本原台词卡片
        if item["prompt"]:
            prompt_card_lbl = "样本原台词" if kind == "voice_preset" else "提示词"
            sections.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=10,
                    content=ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    ft.Text(prompt_card_lbl, size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ft.Container(expand=True),
                                    ft.IconButton(
                                        icon=ft.Icons.CONTENT_COPY_ROUNDED,
                                        icon_size=13.5,
                                        width=24,
                                        height=24,
                                        padding=0,
                                        tooltip="复制提示词",
                                        on_click=lambda _, txt=item["prompt"]: self._saved_page.run_task(self._copy_text, txt),
                                    ),
                                ],
                                spacing=4,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(item["prompt"], size=12, selectable=True, max_lines=6, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                )
            )

        # 4. 结构化元数据
        kv_items: list[ft.Control] = [
            kv_row("音色名称" if kind == "voice_preset" else "文件名称", item["name"]),
            kv_row("媒体类型", k_lbl),
        ]
        if kind == "voice_preset" and item.get("file_name"):
            kv_items.append(kv_row("底层音频", str(item["file_name"])))
        if item["model"]:
            kv_items.append(kv_row("生成模型", item["model"]))
        if item["metrics"]:
            kv_items.append(kv_row("规格指标", item["metrics"]))
        kv_items.extend(
            [
                kv_row("文件大小", _fmt_size(item["size_bytes"])),
                kv_row("生成时间", item["time_str"]),
            ]
        )
        if item["session_title"] and item["session_id"]:
            kv_items.append(kv_row("所属对话", item["session_title"]))

        sections.append(
            SurfaceContainer(
                surface_role="card",
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=4, vertical=4),
                content=ft.Column(kv_items, spacing=0, tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            )
        )
        self.media_detail_col.controls = sections

    def _open_media_item_preview_or_play(self, item: dict[str, Any]) -> None:
        kind = item["kind"]
        if kind in ("image", "svg"):
            self._open_media_library_lightbox(item, self._filtered_media_items())
        elif kind == "video":
            self._open_video_preview(item["path"])
        else:
            LocalAiEngineService.play_local_media(item["path"])

    def _open_media_library_lightbox(self, target_item: dict[str, Any], candidates: list[dict[str, Any]]) -> None:
        if not self._saved_page:
            return
        gallery: list[dict[str, Any]] = []
        init_idx = 0
        for it in candidates:
            if it["kind"] not in ("image", "svg"):
                continue
            if it["path"] == target_item["path"]:
                init_idx = len(gallery)
            is_svg = it["kind"] == "svg"
            gallery.append(
                {
                    "src": it["path"],
                    "path": it["path"],
                    "title": it["name"],
                    "subtitle": " · ".join(x for x in (it["model"], it["metrics"], it["time_str"]) if x),
                    "is_svg": is_svg,
                    "svg_code": it.get("svg_code") or "",
                    "kind": "generated_svg" if is_svg else "generated_image",
                }
            )
        if not gallery:
            return
        cur = gallery[init_idx]
        open_image_preview(
            self._saved_page,
            cur["src"],
            title=cur["title"],
            subtitle=cur["subtitle"],
            is_svg=bool(cur["is_svg"]),
            svg_code=str(cur["svg_code"] or ""),
            bg_mode="light" if cur["is_svg"] else "dark",
            gallery=gallery,
            initial_index=init_idx,
            actions_builder=self._build_lightbox_actions_for_item,
            on_save_edited=self._apply_annotated_image_as_reference,
            apply_button_label="作为参考图",
            edited_output_dir=self._annotated_refs_dir(),
        )

    def _reuse_media_in_studio(self, item: dict[str, Any], *, attach_ref: bool = False) -> None:
        prompt_txt = str(item.get("prompt") or "").strip()
        if prompt_txt and not (self.prompt_input.value or "").strip():
            self.prompt_input.value = prompt_txt
        elif prompt_txt and not attach_ref:
            self.prompt_input.value = prompt_txt

        if attach_ref and Path(item["path"]).is_file():
            self.add_files([item["path"]])
            return

        self._switch_to_mode("studio")
        if prompt_txt:
            self._toast("已将提示词填入输入框")
        self._safe_update()

    def _open_voice_library_tab(self) -> None:
        """一键跳转至「媒体库 → 音色库」管理界面。"""
        self._switch_to_mode("media")
        self._media_category = "voice_preset"
        if hasattr(self, "_set_media_cat_tab"):
            self._set_media_cat_tab("voice_preset")
        self._refresh_media_library(do_update=True)
        self._safe_update()

    async def _import_external_voice_to_library(self) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择要存入音色库的参考人声样本 (建议 3~15 秒清晰人声)",
            allowed_extensions=["wav", "mp3", "flac", "m4a", "ogg"],
            allow_multiple=False,
        )
        if files and getattr(files[0], "path", None):
            self._open_save_voice_preset_dialog(audio_path=files[0].path)

    def _use_voice_preset_in_studio(self, item: dict[str, Any]) -> None:
        pid = str(item.get("preset_id") or "").strip()
        if not pid:
            return
        # 若当前选中的模型不是支持声音克隆的 TTS 模型，自动切换到已安装的克隆型 TTS 模型
        cur_rec = self._active_model_record()
        cur_pol = self._active_reference_policy(cur_rec)
        if not (cur_rec and str(cur_rec.get("capability")) == "tts" and int(cur_pol.get("max_audios") or 0) > 0):
            for cand in self.gguf_service.list_installed_models():
                if str(cand.get("capability")) == "tts":
                    c_pol = self._active_reference_policy(cand)
                    if int(c_pol.get("max_audios") or 0) > 0:
                        self._selected_model_id = str(cand["id"])
                        self.model_dropdown.value = self._selected_model_id
                        self.config_service.set_config_value("local_ai_selected_model_id", self._selected_model_id)
                        self._current_session()["model_id"] = self._selected_model_id
                        self.engine_service.save_sessions(self._sessions)
                        break
        self._pending_speaker_audio = ""
        self._switch_to_mode("studio")
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._render_current_conversation()
        opt_key = f"preset:{pid}"
        valid_keys = {o.key for o in (self.tts_voice_dropdown.options or [])}
        if opt_key in valid_keys:
            self.tts_voice_dropdown.value = opt_key
            self._on_tts_voice_select()
            self._toast(f"已选用音色：{item['name']}，输入文字即可克隆配音")
        else:
            # 若本机当前选中的是固定音色模型（未安装克隆基座），提示切换克隆模型
            self._toast("请先在右上角选择支持声音克隆的语音模型（如 Qwen3-TTS-Base / VoxCPM2）")
        self._safe_update()

    def _open_edit_voice_preset_dialog(self, item: dict[str, Any]) -> None:
        pid = str(item.get("preset_id") or "").strip()
        if not pid or not self._saved_page:
            return
        name_tf = workspace_text_field(label="音色名称", value=item["name"], autofocus=True)
        ref_tf = workspace_text_field(
            label="样本原台词（选填，提升克隆还原度）",
            value=item.get("prompt") or "",
            multiline=True,
            min_lines=2,
            max_lines=3,
        )

        def _save_edit(_e=None) -> None:
            nm = (name_tf.value or "").strip()
            if not nm:
                self._toast("音色名称不能为空", error=True)
                return
            if update_voice_preset(Path(self.config_service.get_data_dir()), pid, nm, (ref_tf.value or "").strip()):
                close_dialog(self._saved_page, dlg)
                self._refresh_media_library(do_update=True)
                rec = self._active_model_record()
                if rec and str(rec.get("capability")) == "tts":
                    self._populate_tts_voice_dropdown(rec, self._active_reference_policy(rec))
                self._toast(f"已更新音色：{nm}")
                self._safe_update()

        dlg = workspace_dialog(
            self._saved_page,
            title="编辑常用音色信息",
            icon=ft.Icons.EDIT_OUTLINED,
            width=440,
            content=ft.Column([name_tf, ref_tf], spacing=12, tight=True),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("保存修改", on_click=_save_edit),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _on_confirm_delete_media_item(self, item: dict[str, Any]) -> None:
        p_obj = Path(item["path"])
        is_voice_preset = (item.get("kind") == "voice_preset")
        preset_id = str(item.get("preset_id") or "").strip()
        if not is_voice_preset and not p_obj.is_file():
            self._refresh_media_library(do_update=True)
            return

        def _is_referenced_by_active_queue(target_p: Path) -> bool:
            gen_q = getattr(self, "gen_queue", None)
            if gen_q is None:
                return False
            try:
                resolved_t = target_p.resolve()
                for tk in gen_q.list_tasks():
                    if tk.state not in ("queued", "running"):
                        continue
                    params = tk.params or {}
                    for list_k in ("ref_images", "ref_videos", "ref_audios"):
                        for rp in params.get(list_k) or []:
                            if rp and Path(str(rp)).resolve() == resolved_t:
                                return True
                    end_p = params.get("end_image")
                    if end_p and Path(str(end_p)).resolve() == resolved_t:
                        return True
                    if tk.output_path and Path(str(tk.output_path)).resolve() == resolved_t:
                        return True
            except Exception:
                pass
            return False

        def _do_remove() -> None:
            if not is_voice_preset and _is_referenced_by_active_queue(p_obj):
                self._toast("该文件正被排队或运行中的生成任务使用，请先取消相关任务后再删除", error=True)
                return
            if is_voice_preset and preset_id:
                delete_voice_preset(Path(self.config_service.get_data_dir()), preset_id)
                was_selected = str(self.tts_voice_dropdown.value or "") == f"preset:{preset_id}"
                if was_selected:
                    self.tts_voice_dropdown.value = ""
                    self.delete_voice_preset_btn.visible = False
                    if not self._pending_speaker_audio:
                        self.tts_ref_text_tf.value = ""
                rec = self._active_model_record()
                ref_pol = self._active_reference_policy(rec)
                if rec and str(rec.get("capability")) == "tts":
                    self._populate_tts_voice_dropdown(rec, ref_pol)
                    if was_selected:
                        supports_clone = int(ref_pol.get("max_audios") or 0) > 0
                        self.tts_ref_text_tf.visible = supports_clone and bool(self._pending_speaker_audio)
                        self.send_btn.content = "克隆并合成" if (bool(self._pending_speaker_audio) and supports_clone) else "生成语音"
            else:
                try:
                    resolved_target = p_obj.resolve()
                    cleanup_inline_audio_cache_for_media(p_obj)
                    p_obj.unlink(missing_ok=True)
                    if item.get("kind") == "video":
                        new_sidecar = p_obj.with_name(f"{p_obj.name}.preview.png")
                        if new_sidecar.is_file():
                            new_sidecar.unlink(missing_ok=True)
                        legacy_sidecar = p_obj.with_suffix(".preview.png")
                        if legacy_sidecar.is_file():
                            other_same_stem = any(
                                sib != p_obj and sib.stem == p_obj.stem and sib != legacy_sidecar and sib != new_sidecar
                                for sib in p_obj.parent.iterdir()
                                if sib.is_file()
                            )
                            if not other_same_stem:
                                legacy_sidecar.unlink(missing_ok=True)
                    sessions_changed = False
                    for sess in self._sessions or []:
                        for msg in sess.get("messages") or []:
                            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                                continue
                            svg_ref = str(msg.get("svg_path") or "").strip()
                            if svg_ref:
                                try:
                                    if Path(svg_ref).resolve() == resolved_target:
                                        msg["svg_path"] = ""
                                        msg["svg_deleted"] = True
                                        sessions_changed = True
                                except OSError:
                                    pass
                    if sessions_changed:
                        try:
                            self.engine_service.save_sessions(self._sessions)
                        except Exception:
                            pass
                        self._conv_render_sig = None
                except OSError as exc:
                    self._toast(f"删除失败：{exc}", error=True)
                    return
            self._refresh_media_library(do_update=True)
            self._toast(f"已移除音色：{item['name']}" if is_voice_preset else f"已删除 {p_obj.name}")

        if not self._saved_page:
            _do_remove()
            return

        def _confirm(_e=None) -> None:
            close_dialog(self._saved_page, dlg)
            _do_remove()

        dlg = workspace_dialog(
            self._saved_page,
            title="从音色库移除音色" if is_voice_preset else "删除媒体文件",
            icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
            width=420,
            content=ft.Text(
                (
                    f"确定从常用音色库移除「{item['name']}」及其样本文件吗？此操作不可撤销。"
                    if is_voice_preset
                    else f"确定从本地磁盘删除「{p_obj.name}」（{_fmt_size(item['size_bytes'])}）吗？此操作不可撤销。"
                ),
                size=12.5,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("确定移除" if is_voice_preset else "确定删除", on_click=_confirm),
            ],
        )
        self._saved_page.show_dialog(dlg)

    # ══════════════════════════════════════════════════════════════════════
    # 2. MCP 工具 (Dedicated External MCP & Agent Orchestration Tab)
    # ══════════════════════════════════════════════════════════════════════

    def _build_mcp_pane(self) -> ft.Container:
        from mcp_server.tool_ids import TOOL_ID_MAP

        self._selected_mcp_id: str = ""
        self._mcp_probed_tools: dict[str, list[dict[str, Any]]] = {}
        self._mcp_probe_errors: dict[str, str] = {}
        self._mcp_probing_ids: set[str] = set()

        self.agent_mode_dropdown = workspace_dropdown(
            label="内置对话工具",
            width=160,
            value=self.agent_harness.get_mode(),
            options=[
                ft.dropdown.Option("auto", "智能选择"),
                ft.dropdown.Option("chat", "仅对话"),
                ft.dropdown.Option("agent", "始终提供工具"),
            ],
            on_select=lambda e: self.config_service.set_config_value("local_ai_agent_mode", e.control.value),
        )
        cur_rounds = str(self.agent_harness.get_max_rounds())
        if cur_rounds not in ("6", "10", "15", "25"):
            cur_rounds = "10"
        self.agent_max_rounds_dropdown = workspace_dropdown(
            label="单轮最大工具步数",
            width=168,
            value=cur_rounds,
            options=[
                ft.dropdown.Option("6", "6 步 (轻量快速)"),
                ft.dropdown.Option("10", "10 步 (推荐日常)"),
                ft.dropdown.Option("15", "15 步 (复杂多步)"),
                ft.dropdown.Option("25", "25 步 (深度编排)"),
            ],
            on_select=self._on_change_agent_max_rounds,
        )

        top_bar = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
            content=ft.Row(
                controls=[
                    ft.FilledTonalButton(
                        f"内置工具 · {len(TOOL_ID_MAP)}", icon=ft.Icons.BUILD_CIRCLE_OUTLINED,
                        height=34, on_click=self._open_agent_catalog,
                    ),
                    self.agent_mode_dropdown,
                    self.agent_max_rounds_dropdown,
                    ft.FilledButton(
                        "添加 MCP 服务",
                        icon=ft.Icons.ADD_ROUNDED,
                        height=34,
                        on_click=lambda _: self._on_open_add_ext_mcp_dialog(),
                    ),
                    ft.FilledTonalButton(
                        "导入 JSON",
                        icon=ft.Icons.DATA_OBJECT_ROUNDED,
                        height=34,
                        on_click=self._on_open_import_mcp_json_dialog,
                    ),
                    ft.OutlinedButton(
                        "接入 Cua Driver",
                        icon=ft.Icons.DESKTOP_MAC_OUTLINED,
                        height=34,
                        on_click=self._on_add_cua_driver_mcp,
                    ),
                ],
                spacing=8,
                run_spacing=6,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        self.mcp_search_tf = workspace_text_field(
            hint_text="筛选 MCP 服务名称、命令或 URL…",
            prefix_icon=ft.Icons.SEARCH_ROUNDED,
            expand=True,
            on_change=lambda _: self._render_external_mcp_list(do_update=True),
        )
        self.mcp_count_pill = status_pill("0 项服务", tone="neutral")

        self.mcp_list_empty_box = empty_state_box(
            ft.Icons.EXTENSION_OUTLINED,
            "暂未添加外部 MCP 服务",
            "点击上方「添加 MCP 服务」或粘贴 mcpServers JSON 配置",
            button_label="添加 MCP 服务",
            button_icon=ft.Icons.ADD_ROUNDED,
            on_click=lambda _: self._on_open_add_ext_mcp_dialog(),
            expand=True,
        )
        self.ext_mcp_list_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[self.mcp_search_tf, self.mcp_count_pill],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.mcp_list_empty_box,
                    self.ext_mcp_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        self.mcp_detail_empty_box = empty_state_box(
            ft.Icons.BUILD_CIRCLE_OUTLINED,
            "选择左侧 MCP 服务查看配置与工具列表",
            "",
            expand=True,
        )
        self.mcp_detail_header_col = ft.Column(
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.mcp_detail_tools_col = ft.Column(
            spacing=5,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.mcp_detail_wrap = ft.Column(
            controls=[self.mcp_detail_header_col, self.mcp_detail_tools_col],
            spacing=8,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_panel = workspace_panel(
            ft.Column(
                controls=[self.mcp_detail_empty_box, self.mcp_detail_wrap],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

        self._render_external_mcp_list()
        self._render_mcp_detail_pane()

        return ft.Container(
            content=ft.Column(
                controls=[
                    top_bar,
                    ResizableSplitRow(
                        left_panel,
                        right_panel,
                        initial_ratio=0.43,
                        min_ratio=0.30,
                        max_ratio=0.64,
                    ),
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
        )

    def _open_agent_catalog(self, e=None) -> None:
        """桌面用户和本地模型共用检索逻辑，选中工具仅将指令带入草稿。"""
        from mcp_server.tool_ids import TOOL_ID_MAP
        from services._local_ai_engine.agent_catalog import rank_tools, search_tools

        groups = {"": "全部分类", "image": "图片", "video": "视频", "audio": "音频", "dev": "开发", "others": "其他"}
        results = ft.Column(expand=True, scroll=ft.ScrollMode.AUTO, spacing=8)
        count = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        chat_only = self.agent_harness.get_mode() == "chat"

        def use_tool(tid: str, name: str) -> None:
            draft = str(self.prompt_input.value or "")
            prefix = f"调用内置工具 {tid}（{name}）"
            close_dialog(self._saved_page, dialog)
            self.apply_handoff_text(f"{draft}\n{prefix}" if draft else prefix + "，")

        def render(_=None) -> None:
            query = str(search.value or "").strip()
            ids = rank_tools(query, limit=len(TOOL_ID_MAP)) if query else list(TOOL_ID_MAP)
            if category.value:
                ids = [tid for tid in ids if tid.startswith(category.value + ".")]
            count.value = f"{len(ids)} 项" + (" · 仅对话模式下不调用工具" if chat_only else " · 选中后可在对话里补充要求和附件")
            results.controls.clear()

            def more(_e=None) -> None:
                start = len(results.controls)
                for tid in ids[start:start + 12]:
                    guide = search_tools(tid)["guide"]
                    name = guide["summary"]
                    req = "、".join(guide["required_params"]) or "无"
                    opts = "、".join(guide["optional_params"])
                    fields = f"必填  {req}" + (f"    可选  {opts}" if opts else "")
                    info = [ft.Text(name, weight=ft.FontWeight.W_600, size=13),
                            ft.Text(tid, size=11, selectable=True, color=ft.Colors.PRIMARY),
                            ft.Text(fields, size=11, selectable=True, color=ft.Colors.ON_SURFACE_VARIANT)]
                    if guide.get("notes"):
                        info.append(ft.Text(guide["notes"], size=11, color=ft.Colors.ON_SURFACE_VARIANT))
                    results.controls.append(ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER, border_radius=8, padding=12,
                        content=ft.Row([
                            ft.Column(info, spacing=4, expand=True, tight=True),
                            ft.TextButton("带入对话", disabled=chat_only or tid == "video.screen_record",
                                          on_click=lambda _, k=tid, n=name: use_tool(k, n)),
                        ]),
                    ))
                if len(results.controls) < len(ids):
                    def next_page(ev):
                        results.controls.pop()
                        more(ev)
                    results.controls.append(ft.TextButton("加载更多", on_click=next_page))
                if _e is not None:
                    self._safe_update(results)

            more()
            if not ids:
                results.controls.append(ft.Text("没有匹配的工具，试试简短的操作名或切换分类。", size=13))
            if _ is not None:
                self._safe_update_many([count, results])

        search = workspace_text_field(hint_text="搜索用途或工具名，如图片压缩、合并 PDF",
                                      prefix_icon=ft.Icons.SEARCH_ROUNDED, expand=True, on_change=render)
        category = workspace_dropdown(width=140, value="", options=[
            ft.dropdown.Option(k, title) for k, title in groups.items()
        ], on_select=render)
        render()
        dialog = workspace_dialog(
            self._saved_page, title="内置工具目录", icon=ft.Icons.BUILD_CIRCLE_OUTLINED,
            width=680, height=480,
            content=ft.Column([ft.Row([search, category]), count, results],
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            actions=[ft.TextButton("关闭", on_click=lambda _: close_dialog(self._saved_page, dialog))],
        )
        self._saved_page.show_dialog(dialog)

    def _on_change_agent_max_rounds(self, e=None) -> None:
        try:
            val = int(self.agent_max_rounds_dropdown.value or "10")
            saved = self.agent_harness.set_max_rounds(val)
            self._toast(f"已更新 Agent 单轮最大工具步数为 {saved} 步")
        except Exception:
            pass

    def _select_mcp_server(self, server_id: str) -> None:
        if self._selected_mcp_id == server_id:
            return
        self._selected_mcp_id = server_id
        self._render_external_mcp_list()
        self._render_mcp_detail_pane()
        self._safe_update(self.mcp_pane)

    def _render_external_mcp_list(self, *, do_update: bool = False) -> None:
        if not hasattr(self, "ext_mcp_list_col"):
            return
        all_servers = self.agent_harness.external_mcp.list_servers()
        kw = str(getattr(self.mcp_search_tf, "value", "") or "").strip().lower() if hasattr(self, "mcp_search_tf") else ""

        filtered: list[dict[str, Any]] = []
        for srv in all_servers:
            if kw:
                hay = f"{srv.get('id', '')} {srv.get('name', '')} {srv.get('command', '')} {' '.join(srv.get('args') or [])} {srv.get('url', '')}".lower()
                if kw not in hay:
                    continue
            filtered.append(srv)

        enabled_cnt = sum(1 for s in all_servers if s.get("enabled", True))
        if hasattr(self, "mcp_count_pill"):
            pill = status_pill(
                f"已启用 {enabled_cnt} / {len(all_servers)}" if all_servers else "0 项服务",
                tone="ok" if enabled_cnt > 0 else "neutral",
            )
            self.mcp_count_pill.bgcolor = pill.bgcolor
            self.mcp_count_pill.content = pill.content

        if not filtered:
            if hasattr(self, "mcp_list_empty_box"):
                self.mcp_list_empty_box.visible = True
            self.ext_mcp_list_col.visible = False
            self.ext_mcp_list_col.controls = []
            if not all_servers:
                self._selected_mcp_id = ""
            if hasattr(self, "mcp_detail_wrap"):
                self._render_mcp_detail_pane()
            if do_update and hasattr(self, "mcp_pane"):
                self._safe_update(self.mcp_pane)
            return

        if not any(s["id"] == self._selected_mcp_id for s in filtered):
            self._selected_mcp_id = filtered[0]["id"]

        if hasattr(self, "mcp_list_empty_box"):
            self.mcp_list_empty_box.visible = False
        self.ext_mcp_list_col.visible = True

        rows: list[ft.Control] = []
        for srv in filtered:
            sid = srv["id"]
            is_sel = sid == self._selected_mcp_id
            trans = str(srv.get("transport") or "stdio")
            trans_lbl = "HTTP" if trans == "streamable_http" else trans.upper()
            endpoint_desc = (
                f"{srv.get('command', '')} {' '.join(srv.get('args') or [])}".strip()
                if trans == "stdio"
                else str(srv.get("url") or "")
            )

            badges: list[ft.Control] = [status_pill(trans_lbl, tone="info")]
            if sid in self._mcp_probing_ids:
                badges.append(status_pill("连接中…", tone="neutral"))
            elif sid in self._mcp_probe_errors:
                badges.append(status_pill("连接异常", tone="error"))
            elif sid in self._mcp_probed_tools:
                badges.append(status_pill(f"{len(self._mcp_probed_tools[sid])} 工具", tone="ok"))

            rows.append(
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=(
                        ft.Colors.with_opacity(0.15, ft.Colors.PRIMARY)
                        if is_sel
                        else ft.Colors.SURFACE_CONTAINER_HIGH
                    ),
                    border=ft.Border.all(
                        1,
                        ft.Colors.with_opacity(0.45, ft.Colors.PRIMARY)
                        if is_sel
                        else ft.Colors.OUTLINE_VARIANT,
                    ),
                    border_radius=9,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    ink=True,
                    on_click=lambda _, s_id=sid: self._select_mcp_server(s_id),
                    content=ft.Row(
                        controls=[
                            workspace_switch(
                                value=bool(srv.get("enabled", True)),
                                on_change=lambda ev, s_id=sid: self._on_toggle_ext_mcp_enabled(s_id, bool(ev.control.value)),
                            ),
                            ft.Column(
                                controls=[
                                    ft.Row(
                                        controls=[
                                            ft.Text(
                                                str(srv.get("name") or sid),
                                                size=12.5,
                                                weight=ft.FontWeight.W_600,
                                                max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS,
                                                expand=True,
                                            ),
                                            *badges,
                                        ],
                                        spacing=5,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(
                                        endpoint_desc or sid,
                                        size=11,
                                        font_family=MONO_FONT_FAMILY,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                                spacing=3,
                                tight=True,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        self.ext_mcp_list_col.controls = rows
        if hasattr(self, "mcp_detail_wrap"):
            self._render_mcp_detail_pane()
        if do_update and hasattr(self, "mcp_pane"):
            self._safe_update(self.mcp_pane)

    def _render_mcp_detail_pane(self) -> None:
        if not hasattr(self, "mcp_detail_wrap"):
            return
        servers = self.agent_harness.external_mcp.list_servers()
        srv = next((s for s in servers if s["id"] == self._selected_mcp_id), None)
        if srv is None and servers:
            srv = servers[0]
            self._selected_mcp_id = srv["id"]

        if srv is None:
            self.mcp_detail_empty_box.visible = True
            self.mcp_detail_wrap.visible = False
            self.mcp_detail_header_col.controls = []
            self.mcp_detail_tools_col.controls = []
            return

        self.mcp_detail_empty_box.visible = False
        self.mcp_detail_wrap.visible = True

        sid = srv["id"]
        trans = str(srv.get("transport") or "stdio")
        trans_lbl = "HTTP Streamable" if trans == "streamable_http" else ("HTTP SSE" if trans == "sse" else "STDIO 本地进程")
        endpoint_desc = (
            f"{srv.get('command', '')} {' '.join(srv.get('args') or [])}".strip()
            if trans == "stdio"
            else str(srv.get("url") or "")
        )
        is_probing = sid in self._mcp_probing_ids

        header_row = ft.Row(
            controls=[
                ft.Icon(ft.Icons.EXTENSION_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                ft.Text(
                    str(srv.get("name") or sid),
                    size=14,
                    weight=ft.FontWeight.W_600,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
                status_pill("已启用" if srv.get("enabled", True) else "已停用", tone="ok" if srv.get("enabled", True) else "neutral"),
                ft.FilledTonalButton(
                    "连接中…" if is_probing else "刷新工具",
                    icon=ft.Icons.SYNC_ROUNDED,
                    height=32,
                    disabled=is_probing,
                    on_click=lambda _, s_obj=dict(srv): self._on_test_ext_mcp(s_obj),
                ),
                ft.OutlinedButton(
                    "编辑",
                    icon=ft.Icons.EDIT_OUTLINED,
                    height=32,
                    on_click=lambda _, s_obj=dict(srv): self._on_open_add_ext_mcp_dialog(edit_server=s_obj),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    icon_color=ft.Colors.ERROR,
                    width=32,
                    height=32,
                    padding=0,
                    tooltip="移除此 MCP 服务",
                    on_click=lambda _, s_id=sid: self._on_remove_ext_mcp(s_id),
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        kv_rows: list[ft.Control] = [
            kv_row("服务标识", sid),
            kv_row("传输协议", trans_lbl),
            kv_row("命令 / 地址", endpoint_desc or "-"),
        ]
        env_d = srv.get("env") or {}
        hdr_d = srv.get("headers") or {}
        if env_d:
            kv_rows.append(kv_row("环境变量", ", ".join(env_d.keys())))
        if hdr_d:
            kv_rows.append(kv_row("请求头", ", ".join(hdr_d.keys())))

        info_card = SurfaceContainer(
            surface_role="card",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=8, vertical=6),
            content=ft.Column(
                controls=[
                    *kv_rows,
                    ft.Container(
                        padding=ft.Padding.only(left=6, right=6, top=6, bottom=2),
                        content=workspace_switch(
                            label="自动允许此服务的工具调用",
                            value=bool(srv.get("auto_approve_actions", False)),
                            on_change=lambda ev, s_id=sid: self._on_toggle_ext_mcp_auto_approve(s_id, bool(ev.control.value)),
                        ),
                    ),
                ],
                spacing=0,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

        tools = self._mcp_probed_tools.get(sid)
        err_msg = self._mcp_probe_errors.get(sid, "")
        tools_title_row = ft.Row(
            controls=[
                ft.Text("工具清单", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                *(
                    [status_pill(f"{len(tools)} 项", tone="ok")]
                    if tools is not None
                    else []
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.mcp_detail_header_col.controls = [header_row, info_card, tools_title_row]

        if err_msg:
            self.mcp_detail_tools_col.controls = [
                SurfaceContainer(
                    surface_role="card",
                    bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.ERROR)),
                    border_radius=8,
                    padding=10,
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=17, color=ft.Colors.ERROR),
                            ft.Text(err_msg, size=12, selectable=True, expand=True),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            ]
        elif tools is None:
            self.mcp_detail_tools_col.controls = [
                empty_state_box(
                    ft.Icons.PLAY_CIRCLE_OUTLINE_ROUNDED,
                    "尚未获取工具清单",
                    "点击右上角「刷新工具」连接该 MCP 服务并列出全部可用工具",
                    button_label="测试并获取工具",
                    button_icon=ft.Icons.SYNC_ROUNDED,
                    on_click=lambda _, s_obj=dict(srv): self._on_test_ext_mcp(s_obj),
                    expand=False,
                )
            ]
        elif not tools:
            self.mcp_detail_tools_col.controls = [
                empty_state_box(
                    ft.Icons.INBOX_OUTLINED,
                    "连接成功，该服务当前未返回任何工具",
                    "",
                    expand=False,
                )
            ]
        else:
            tiles: list[ft.Control] = []
            for idx, t in enumerate(tools, 1):
                t_name = str(t.get("name") or "")
                t_desc = str(t.get("description") or "").replace("\n", " ").strip()
                schema = t.get("input_schema") if isinstance(t.get("input_schema"), dict) else {}
                props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
                tiles.append(
                    result_list_tile(
                        t_name,
                        index=idx,
                        subtitle=t_desc or "无工具描述",
                        badge=f"{len(props)} 参数" if props else "无参",
                        badge_tone="neutral",
                        copy_value=t_name,
                    )
                )
            self.mcp_detail_tools_col.controls = tiles

    def _on_toggle_ext_mcp_enabled(self, server_id: str, enabled: bool) -> None:
        servers = self.agent_harness.external_mcp.list_servers()
        for s in servers:
            if s["id"] == server_id:
                s["enabled"] = enabled
        self.agent_harness.external_mcp.save_servers(servers)
        self._render_external_mcp_list()
        self._safe_update()

    def _on_toggle_ext_mcp_auto_approve(self, server_id: str, auto_ok: bool) -> None:
        servers = self.agent_harness.external_mcp.list_servers()
        for s in servers:
            if s["id"] == server_id:
                s["auto_approve_actions"] = auto_ok
        self.agent_harness.external_mcp.save_servers(servers)

    def _on_remove_ext_mcp(self, server_id: str) -> None:
        self.agent_harness.external_mcp.remove_server(server_id)
        self._mcp_probed_tools.pop(server_id, None)
        self._mcp_probe_errors.pop(server_id, None)
        self._render_external_mcp_list()
        self._toast(f"已移除外部 MCP 服务：{server_id}")
        self._safe_update()

    def _on_add_cua_driver_mcp(self, e=None) -> None:
        bin_p = detect_cua_driver_binary()
        preset = build_cua_driver_mcp_preset()
        preset["enabled"] = True
        saved = self.agent_harness.external_mcp.upsert_server(preset)
        self._selected_mcp_id = saved["id"]
        self._render_external_mcp_list()
        if bin_p:
            self._toast(f"已接入 Cua Driver 后台桌面自动化 ({bin_p})")
        else:
            self._toast("已添加 Cua Driver 配置模板（未检测到 ~/.local/bin/cua-driver，请确认已安装）")
        self._safe_update()

    def _on_test_ext_mcp(self, srv: dict[str, Any]) -> None:
        sid = srv["id"]
        owner_dir = getattr(self, "_last_data_dir", None)
        self._mcp_probing_ids.add(sid)
        self._mcp_probe_errors.pop(sid, None)
        self._selected_mcp_id = sid
        self._render_external_mcp_list()
        self._safe_update()

        def _probe() -> None:
            tools_res: Optional[list[dict[str, Any]]] = None
            err_res = ""
            try:
                tools_res = list(self.agent_harness.external_mcp.list_tools(srv, force_refresh=True))
            except Exception as exc:
                err_res = str(exc)

            def _apply() -> None:
                if owner_dir is not None and getattr(self, "_last_data_dir", None) != owner_dir:
                    return
                if tools_res is not None:
                    self._mcp_probed_tools[sid] = tools_res
                    self._mcp_probe_errors.pop(sid, None)
                    self._toast(f"连接成功：{srv.get('name') or sid} 共提供 {len(tools_res)} 个 MCP 工具")
                else:
                    self._mcp_probe_errors[sid] = err_res
                    self._toast(f"MCP 连接失败：{err_res}", error=True)
                self._mcp_probing_ids.discard(sid)
                self._render_external_mcp_list()
                self._safe_update()

            self._run_on_ui(_apply)

        threading.Thread(target=_probe, daemon=True, name="ext-mcp-probe").start()

    def _import_mcp_servers_json_text(self, raw_j: str, fallback_name: str = "custom-mcp") -> int:
        parsed = json.loads(raw_j)
        mp = (
            parsed.get("mcpServers")
            if isinstance(parsed, dict) and isinstance(parsed.get("mcpServers"), dict)
            else parsed
        )
        if not isinstance(mp, dict):
            raise ValueError("JSON 顶层需为对象")
        if "command" in mp or "url" in mp:
            mp = {fallback_name.strip() or "custom-mcp": mp}
        added = 0
        last_id = ""
        for k, cfg in mp.items():
            if not isinstance(cfg, dict):
                continue
            raw_args = cfg.get("args")
            if raw_args is None:
                arg_list: list[str] = []
            elif isinstance(raw_args, list):
                arg_list = [str(a) for a in raw_args]
            else:
                raise ValueError(f"MCP 服务「{k}」的 args 字段必须为数组 (list)")
            url_s = str(cfg.get("url") or "").strip()
            url_is_sse = bool(url_s and urlparse(url_s).path.rstrip("/").endswith("/sse"))
            t_mode = str(
                cfg.get("transport")
                or ("sse" if url_is_sse else ("streamable_http" if url_s else "stdio"))
            )
            srv_payload: dict[str, Any] = {
                "id": _safe_mcp_server_id(str(k)),
                "name": str(cfg.get("name") or k),
                "enabled": bool(cfg.get("enabled", True)),
                "transport": t_mode,
                "command": str(cfg.get("command") or ""),
                "args": arg_list,
                "env": dict(cfg.get("env") or {}),
                "url": url_s,
                "headers": dict(cfg.get("headers") or {}),
                "auto_approve_actions": bool(cfg.get("auto_approve_actions", False)),
            }
            if cfg.get("timeout_sec") is not None:
                try:
                    srv_payload["timeout_sec"] = int(cfg["timeout_sec"])
                except (TypeError, ValueError):
                    pass
            saved = self.agent_harness.external_mcp.upsert_server(srv_payload)
            last_id = saved["id"]
            added += 1
        if last_id:
            self._selected_mcp_id = last_id
        return added

    def _on_open_import_mcp_json_dialog(self, e=None) -> None:
        if not self._saved_page:
            return
        raw_json_tf = workspace_text_field(
            label="粘贴 mcpServers JSON 配置（兼容 Claude Desktop / Cursor / Windsurf 格式）",
            hint_text='{\n  "mcpServers": {\n    "filesystem": {\n      "command": "npx",\n      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/Documents"]\n    }\n  }\n}',
            multiline=True,
            min_lines=7,
            max_lines=12,
            text_size=12,
        )

        def _do_import(_ev=None) -> None:
            raw_j = (raw_json_tf.value or "").strip()
            if not raw_j:
                self._toast("请先粘贴 JSON 配置内容", error=True)
                return
            try:
                added = self._import_mcp_servers_json_text(raw_j)
                close_dialog(self._saved_page, dlg)
                self._render_external_mcp_list()
                self._toast(f"已成功导入 {added} 个外部 MCP 服务")
                self._safe_update()
            except Exception as exc:
                self._toast(f"JSON 解析失败：{exc}", error=True)

        dlg = workspace_dialog(
            self._saved_page,
            title="批量导入 MCP JSON 配置",
            icon=ft.Icons.DATA_OBJECT_ROUNDED,
            width=540,
            content=raw_json_tf,
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("导入服务", on_click=_do_import),
            ],
        )
        self._saved_page.show_dialog(dlg)

    def _on_open_add_ext_mcp_dialog(self, e=None, *, edit_server: Optional[dict[str, Any]] = None) -> None:
        if not self._saved_page:
            return
        is_edit = isinstance(edit_server, dict)
        init_srv = edit_server or {}
        init_trans = str(init_srv.get("transport") or "stdio")

        name_tf = workspace_text_field(
            label="服务名称",
            hint_text="例如：filesystem 或 github",
            value=str(init_srv.get("name") or init_srv.get("id") or ""),
        )
        trans_dd = workspace_dropdown(
            label="传输协议",
            width=210,
            value=init_trans if init_trans in ("stdio", "streamable_http", "sse") else "stdio",
            options=[
                ft.dropdown.Option("stdio", "本地命令行 (stdio)"),
                ft.dropdown.Option("streamable_http", "HTTP Streamable (/mcp)"),
                ft.dropdown.Option("sse", "HTTP SSE (/sse)"),
            ],
        )
        cmd_or_url_tf = workspace_text_field(
            label="启动命令 (stdio) 或服务 URL (HTTP)",
            hint_text="例如：npx  或  http://127.0.0.1:8080/mcp",
            value=str(init_srv.get("command") or "") if init_trans == "stdio" else str(init_srv.get("url") or ""),
        )
        args_tf = workspace_text_field(
            label="命令参数（空格分隔，仅 stdio 使用）",
            hint_text="例如：-y @modelcontextprotocol/server-filesystem /Users/me/Docs",
            value=_format_mcp_args(init_srv.get("args") or []),
            visible=init_trans == "stdio",
        )
        init_env_map = (init_srv.get("env") if init_trans == "stdio" else init_srv.get("headers")) or {}
        env_or_hdr_tf = workspace_text_field(
            label="环境变量或请求头（选填，每行 KEY=VALUE）",
            hint_text="例如：GITHUB_PERSONAL_ACCESS_TOKEN=ghp_xxx",
            multiline=True,
            min_lines=2,
            max_lines=4,
            text_size=12,
            value="\n".join(f"{k}={v}" for k, v in init_env_map.items()),
        )

        def _on_trans_change(_ev=None) -> None:
            args_tf.visible = str(trans_dd.value or "stdio") == "stdio"
            self._safe_update(args_tf)

        trans_dd.on_select = _on_trans_change

        def _parse_kv_lines(raw_txt: str) -> dict[str, str]:
            out_d: dict[str, str] = {}
            for line in (raw_txt or "").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                if k.strip():
                    out_d[k.strip()] = v.strip()
            return out_d

        def _do_save(_ev=None) -> None:
            nm = (name_tf.value or "").strip()
            target = (cmd_or_url_tf.value or "").strip()
            t_mode = str(trans_dd.value or "stdio")
            if not nm or not target:
                self._toast("请填写服务名称及启动命令/URL", error=True)
                return
            if t_mode == "stdio" and (args_tf.value or "").strip():
                try:
                    arg_list = shlex.split(args_tf.value or "", posix=(os.name != "nt"))
                except ValueError as exc:
                    self._toast(f"命令参数格式有误（请检查引号配对）：{exc}", error=True)
                    return
                if os.name == "nt":
                    arg_list = [
                        a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in ('"', "'") else a
                        for a in arg_list
                    ]
            else:
                arg_list = []
            kv_dict = _parse_kv_lines(env_or_hdr_tf.value or "")
            old_id = str(init_srv.get("id") or "")
            safe_id = old_id if is_edit and old_id else _safe_mcp_server_id(nm)
            saved = self.agent_harness.external_mcp.upsert_server(
                {
                    "id": safe_id,
                    "name": nm,
                    "enabled": bool(init_srv.get("enabled", True)),
                    "transport": t_mode,
                    "command": target if t_mode == "stdio" else "",
                    "args": arg_list,
                    "env": kv_dict if t_mode == "stdio" else {},
                    "url": "" if t_mode == "stdio" else target,
                    "headers": {} if t_mode == "stdio" else kv_dict,
                    "auto_approve_actions": bool(init_srv.get("auto_approve_actions", False)),
                    "timeout_sec": init_srv.get("timeout_sec", 25),
                }
            )
            self._selected_mcp_id = saved["id"]
            self._mcp_probed_tools.pop(saved["id"], None)
            self._mcp_probe_errors.pop(saved["id"], None)
            close_dialog(self._saved_page, dlg)
            self._render_external_mcp_list()
            self._toast(f"已{'更新' if is_edit else '添加'}外部 MCP 服务：{nm}")
            self._safe_update()

        dlg = workspace_dialog(
            self._saved_page,
            title="编辑外部 MCP 服务" if is_edit else "添加外部 MCP 服务",
            icon=ft.Icons.EXTENSION_OUTLINED,
            width=500,
            content=ft.Column(
                controls=[
                    ft.Row([ft.Container(content=name_tf, expand=True), trans_dd], spacing=10),
                    cmd_or_url_tf,
                    args_tf,
                    env_or_hdr_tf,
                ],
                spacing=10,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._saved_page, dlg)),
                ft.FilledButton("保存", on_click=_do_save),
            ],
        )
        self._saved_page.show_dialog(dlg)
