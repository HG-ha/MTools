# -*- coding: utf-8 -*-
"""本地 AI 视图：官方 GGUF 模型市场检索、量化档位探测、断点续传进度刷新与本地模型管理。"""

from __future__ import annotations

from pathlib import Path
import json
import threading
import time
from typing import Any, Optional
import flet as ft
from components.surface import SurfaceContainer
from components.workspace_ui import (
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
from ._compat import pick_files, reveal_in_file_manager
from .helpers import (
    CAPABILITY_META,
    _build_io_pills,
    _fmt_downloads,
    _fmt_relative_time,
    _friendly_model_name,
    _friendly_edition_info,
    _split_installed_resident_and_mmap_bytes,
    _fmt_size,
)


class LocalAiMarketInstalledMixin:
    """本地 AI 视图：官方 GGUF 模型市场检索、量化档位探测、断点续传进度刷新与本地模型管理。"""

    def _hydrate_market_mem_from_disk(self) -> None:
        """首次进入模型广场时一次性将本地新鲜缓存桶加载进内存，实现跨分类标签 0ms 秒切。"""
        if self._market_disk_loaded:
            return
        self._market_disk_loaded = True
        cf = self.gguf_service.feed_cache_file
        if not cf.is_file():
            return
        try:
            doc = json.loads(cf.read_text(encoding="utf-8"))
            if int(doc.get("schema_v") or 0) < 4:
                return
            now = time.time()
            for bkey, bucket in (doc.get("feeds") or {}).items():
                if not isinstance(bucket, dict) or ":" not in str(bkey):
                    continue
                if now - float(bucket.get("ts") or 0) >= 1800:
                    continue
                rows = bucket.get("items") or []
                if not rows:
                    continue
                b_cat, b_sort = str(bkey).split(":", 1)
                copied = [dict(r) for r in rows]
                self._market_mem_cache[(b_cat, b_sort)] = copied
                for r in copied:
                    self._market_known_pool[r["repo_id"].lower()] = r
        except Exception:
            pass

    def _record_known_repos(self, rows: list[dict[str, Any]]) -> None:
        for r in rows:
            self._market_known_pool[r["repo_id"].lower()] = r

    def _lookup_cached_inspected(self, repo_id: str) -> Optional[dict[str, Any]]:
        key = (repo_id or "").lower()
        hit = self._market_inspected_cache.get(key)
        if hit is not None:
            return hit
        svc_hit = self.gguf_service.get_recent_inspected_variants(repo_id)
        if svc_hit is not None:
            self._market_inspected_cache[key] = svc_hit
            return svc_hit
        return None

    def _cancel_market_search_timer(self) -> None:
        timer = getattr(self, "_search_debounce_timer", None)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
            self._search_debounce_timer = None

    def _apply_selected_repo_from_rows(self, rows: list[dict[str, Any]], *, allow_async_inspect: bool = True) -> None:
        if not rows:
            return
        row_ids = {r["repo_id"] for r in rows}
        if self._selected_repo is not None and self._selected_repo["repo_id"] in row_ids:
            # 保持当前已选模型不变，避免切换分类时右侧版本面板反复闪烁重置
            return
        self._selected_repo = rows[0]
        cached_info = self._lookup_cached_inspected(rows[0]["repo_id"])
        if cached_info is not None:
            self._inspecting_repo_id = ""
            self._inspected_repo_data = cached_info
            self._render_variant_details()
        else:
            self._inspected_repo_data = None
            if allow_async_inspect:
                self._inspect_repo_async(self._selected_repo)

    def _probe_visible_slice_async(self, rows: list[dict[str, Any]], *, start_idx: int = 0, max_probe: int = 8) -> None:
        window = rows[start_idx : start_idx + max_probe]
        if not any(int(r.get("rec_bytes") or 0) <= 0 and not r.get("_size_probed") for r in window):
            return
        probe_gen = self._market_probe_gen
        owner_svc = self.gguf_service

        def _on_upd() -> None:
            def _ui() -> None:
                if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                    return
                self._render_market_repo_list()
                self._safe_update()

            self._run_on_ui(_ui)

        def _probe_worker() -> None:
            owner_svc.enrich_repos_with_sizes(
                rows,
                start_index=start_idx,
                max_probe=max_probe,
                batch_size=max_probe,
                cancel_check=lambda: self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen,
                on_updated=_on_upd,
            )

        threading.Thread(target=_probe_worker, daemon=True, name="gguf-slice-probe").start()

    def _warm_categories_in_background(self, sort_by: str) -> None:
        """后台静默预热其余模态分类缓存（不触碰任何 UI 控件），预热后点击任意分类均为 0ms 内存秒切。"""
        if sort_by in self._market_warmed_sorts:
            return
        self._market_warmed_sorts.add(sort_by)
        cats = ("chat", "vision", "image_gen", "video_gen", "tts", "music_gen", "svg")

        def _warm_worker() -> None:
            for c in cats:
                if (c, sort_by) in self._market_mem_cache:
                    continue
                try:
                    warmed = self.gguf_service.fetch_official_feed(
                        category=c,
                        query="",
                        force_refresh=False,
                        sort_by=sort_by,
                        page=1,
                        limit=48,
                    )
                    if warmed:
                        self._market_mem_cache.setdefault((c, sort_by), warmed)
                        self._record_known_repos(warmed)
                except Exception:
                    continue

        threading.Thread(target=_warm_worker, daemon=True, name="gguf-cat-prewarm").start()

    def _on_market_cat_change(self, cat: str) -> None:
        self._cancel_market_search_timer()
        if cat == self._market_category and self._market_repos:
            return
        self._market_category = cat
        self._market_page = 1
        self._market_visible_limit = 20
        self._market_loading_more = False
        query = (self.market_search_tf.value or "").strip()
        if query:
            self._market_has_more = True
            self._refresh_market_feed(force=False)
            return

        self._hydrate_market_mem_from_disk()
        cached = self._market_mem_cache.get((cat, self._market_sort))
        if cached:
            # 命中内存缓存：0 网络请求、0 磁盘读取、复用卡片控件秒切
            self._market_probe_gen += 1
            self._market_searching = False
            self._market_repos = cached
            self._market_has_more = len(cached) >= 16 and self._market_sort != "curated"
            self._last_scroll_probe_idx = -1
            self._apply_selected_repo_from_rows(cached, allow_async_inspect=True)
            self._render_market_repo_list()
            self._safe_update()
            self._probe_visible_slice_async(cached, start_idx=0, max_probe=8)
            return

        # 首次访问尚未预热完成的分类：先用已知模型池 0ms 乐观渲染，后台无感静默补齐社区新模型
        optimistic = [
            r for r in self._market_known_pool.values()
            if cat == "all" or r.get("capability") == cat
        ]
        if optimistic:
            self._market_searching = False
            self._market_repos = optimistic
            self._market_has_more = False
            self._apply_selected_repo_from_rows(optimistic, allow_async_inspect=True)
            self._render_market_repo_list()
            self._safe_update()
            self._refresh_market_feed(force=False, silent=True)
        else:
            self._market_has_more = True
            self._refresh_market_feed(force=False)

    def _on_market_sort_change(self, e=None) -> None:
        self._cancel_market_search_timer()
        new_sort = str(getattr(self.market_sort_dropdown, "value", "") or "trending").strip() or "trending"
        if new_sort == self._market_sort:
            return
        self._market_sort = new_sort
        self._market_page = 1
        self._market_visible_limit = 20
        self._market_loading_more = False
        query = (self.market_search_tf.value or "").strip()
        if not query:
            self._hydrate_market_mem_from_disk()
            cached = self._market_mem_cache.get((self._market_category, new_sort))
            if cached:
                self._market_probe_gen += 1
                self._market_searching = False
                self._market_repos = cached
                self._market_has_more = len(cached) >= 16 and new_sort != "curated"
                self._last_scroll_probe_idx = -1
                self._apply_selected_repo_from_rows(cached, allow_async_inspect=True)
                self._render_market_repo_list()
                self._safe_update()
                self._probe_visible_slice_async(cached, start_idx=0, max_probe=8)
                self._warm_categories_in_background(new_sort)
                return
        self._market_has_more = True
        self._refresh_market_feed(force=False)

    def _set_market_search_focus(self, focused: bool) -> None:
        if hasattr(self, "market_search_box"):
            self.market_search_box.border = ft.Border.all(
                1,
                ft.Colors.PRIMARY if focused else ft.Colors.OUTLINE_VARIANT,
            )
            self._safe_update(self.market_search_box)

    def _on_market_search_change(self, e=None) -> None:
        val = (self.market_search_tf.value or "").strip()
        self._clear_search_btn.visible = bool(val)
        self._safe_update(self.market_search_box)
        self._cancel_market_search_timer()
        self._market_page = 1
        self._market_visible_limit = 20
        self._market_has_more = True
        owner_dir = getattr(self, "_last_data_dir", None)
        self._search_debounce_timer = threading.Timer(
            0.45,
            lambda: self._run_on_ui(
                lambda: (
                    (owner_dir is None or getattr(self, "_last_data_dir", None) == owner_dir)
                    and self._refresh_market_feed(force=True)
                )
            ),
        )
        self._search_debounce_timer.daemon = True
        self._search_debounce_timer.start()

    def _on_clear_market_search(self, e=None) -> None:
        self._cancel_market_search_timer()
        self.market_search_tf.value = ""
        self._clear_search_btn.visible = False
        self._market_page = 1
        self._market_visible_limit = 20
        self._market_has_more = True
        self._safe_update(self.market_search_box)
        cached = self._market_mem_cache.get((self._market_category, self._market_sort))
        if cached:
            self._market_searching = False
            self._market_repos = cached
            self._apply_selected_repo_from_rows(cached, allow_async_inspect=True)
            self._render_market_repo_list()
            self._safe_update()
            return
        self._refresh_market_feed(force=False)

    def _refresh_market_feed(self, *, force: bool = False, silent: bool = False) -> None:
        self._cancel_market_search_timer()
        query = (self.market_search_tf.value or "").strip()
        cat = self._market_category
        sort_by = self._market_sort
        self._market_page = 1
        self._market_visible_limit = 20
        self._market_loading_more = False
        self._hydrate_market_mem_from_disk()
        if force and not query:
            self._market_mem_cache.pop((cat, sort_by), None)
            self._market_inspected_cache.clear()
            self.gguf_service.clear_recent_inspected_variants()
        if not force and not query and not silent:
            cached = self._market_mem_cache.get((cat, sort_by))
            if cached:
                self._market_repos = cached
                self._market_has_more = len(cached) >= 16 and sort_by != "curated"
                self._apply_selected_repo_from_rows(cached, allow_async_inspect=True)
                self._render_market_repo_list()
                self._safe_update()
                self._probe_visible_slice_async(cached, start_idx=0, max_probe=8)
                self._warm_categories_in_background(sort_by)
                return

        if (query or force) and not silent:
            self._market_searching = True
            loading_msg = (
                f"正在联网检索「{query}」相关模型…"
                if query
                else "正在同步魔搭社区与 HuggingFace 最新模型列表…"
            )
            self.repo_list_col.controls = [
                ft.Row(
                    [
                        ft.ProgressRing(width=18, height=18, stroke_width=2.5),
                        ft.Text(loading_msg, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=8,
                )
            ]
            self._safe_update()

        self._market_probe_gen += 1
        probe_gen = self._market_probe_gen
        owner_svc = self.gguf_service

        def _on_size_upd() -> None:
            def _ui() -> None:
                if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                    return
                self._render_market_repo_list()
                self._safe_update()

            self._run_on_ui(_ui)

        def _worker() -> None:
            rows = owner_svc.fetch_official_feed(
                category=cat,
                query=query,
                force_refresh=force,
                sort_by=sort_by,
                page=1,
                limit=60,
            )

            def _apply_feed() -> None:
                if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                    return
                if not query and rows:
                    self._market_mem_cache[(cat, sort_by)] = rows
                    self._record_known_repos(rows)
                self._market_searching = False
                self._market_repos = rows
                self._market_has_more = len(rows) >= 16 and sort_by != "curated"
                self._last_scroll_probe_idx = -1
                if rows:
                    if silent and self._selected_repo is not None and self._selected_repo["repo_id"] in {r["repo_id"] for r in rows}:
                        pass
                    elif self._selected_repo is None or self._selected_repo["repo_id"] not in {r["repo_id"] for r in rows}:
                        self._selected_repo = rows[0]
                        cached_info = self._lookup_cached_inspected(rows[0]["repo_id"])
                        self._inspected_repo_data = cached_info
                        if cached_info is not None:
                            self._inspecting_repo_id = ""
                            self._render_variant_details()
                self._render_market_repo_list()
                self._safe_update()
                if self._selected_repo and self._inspected_repo_data is None:
                    self._inspect_repo_async(self._selected_repo)

            self._run_on_ui(_apply_feed)
            if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                return
            # 仅探测首屏可见的前 8 款模型体积（1 次批量回调），后续模型随滚动视口按需探测，彻底消除 60 次全表刷新的卡顿
            owner_svc.enrich_repos_with_sizes(
                rows,
                start_index=0,
                max_probe=8,
                batch_size=8,
                cancel_check=lambda: self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen,
                on_updated=_on_size_upd,
            )
            if not query and self.gguf_service is owner_svc:
                self._warm_categories_in_background(sort_by)

        threading.Thread(target=_worker, daemon=True, name="gguf-feed-sync").start()

    def _on_reveal_or_load_more(self, e=None) -> None:
        """优先从内存列表中瞬时展开下一批，内存耗尽后再后台无感拉取下一页远端模型。"""
        if self._market_visible_limit < len(self._market_repos):
            prev_limit = self._market_visible_limit
            self._market_visible_limit = min(len(self._market_repos), self._market_visible_limit + 18)
            self._render_market_repo_list()
            self._safe_update()
            self._probe_visible_slice_async(self._market_repos, start_idx=prev_limit, max_probe=8)
            return
        if self._market_has_more:
            self._on_load_more_market_repos()

    def _on_load_more_market_repos(self, e=None) -> None:
        if self._market_loading_more or self._market_searching:
            return
        query = (self.market_search_tf.value or "").strip()
        cat = self._market_category
        sort_by = self._market_sort
        next_page = self._market_page + 1
        probe_gen = self._market_probe_gen
        self._market_loading_more = True
        self._market_render_sig = None
        self._render_market_repo_list()
        self._safe_update()
        owner_svc = self.gguf_service

        def _more_worker() -> None:
            try:
                more_rows = owner_svc.fetch_official_feed(
                    category=cat,
                    query=query,
                    force_refresh=True,
                    sort_by=sort_by,
                    page=next_page,
                    limit=60 + next_page * 30,
                )
            except Exception:
                more_rows = []

            def _apply_more() -> None:
                if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                    return
                existing_keys = {r["repo_id"].lower() for r in self._market_repos}
                appended = [r for r in more_rows if r["repo_id"].lower() not in existing_keys]
                prev_len = len(self._market_repos)
                if appended:
                    self._market_repos.extend(appended)
                    if not query:
                        self._record_known_repos(appended)
                    self._market_page = next_page
                    self._market_visible_limit = min(len(self._market_repos), self._market_visible_limit + 18)
                    self._market_has_more = len(appended) >= 4
                else:
                    self._market_has_more = False
                self._market_loading_more = False
                self._market_render_sig = None
                self._render_market_repo_list()
                self._safe_update()
                if appended:
                    self._probe_visible_slice_async(self._market_repos, start_idx=prev_len, max_probe=8)

            self._run_on_ui(_apply_more)

        threading.Thread(target=_more_worker, daemon=True, name="gguf-feed-more").start()

    def _on_repo_list_scroll(self, e) -> None:
        """滑动模型列表时：触底自动无感加载更多，并按当前视口按需探测模型体积。"""
        repos = self._market_repos
        if not repos:
            return
        max_ext = float(getattr(e, "max_scroll_extent", 0.0) or 0.0)
        pixels = float(getattr(e, "pixels", 0.0) or 0.0)
        if max_ext <= 0:
            return
        if (max_ext - pixels) <= 130.0 and not self._market_loading_more and not self._market_searching:
            if self._market_visible_limit < len(repos) or self._market_has_more:
                self._on_reveal_or_load_more()
                return
        if self._scroll_probe_busy:
            return
        visible_cnt = min(len(repos), self._market_visible_limit)
        ratio = min(max(pixels / max_ext, 0.0), 1.0)
        approx_idx = int(ratio * max(0, visible_cnt - 4))
        if abs(approx_idx - self._last_scroll_probe_idx) < 2:
            return
        window = repos[max(0, approx_idx - 1) : min(visible_cnt, approx_idx + 8)]
        if not any(int(r.get("rec_bytes") or 0) <= 0 and not r.get("_size_probed") for r in window):
            return

        self._last_scroll_probe_idx = approx_idx
        self._scroll_probe_busy = True
        probe_gen = self._market_probe_gen
        owner_svc = self.gguf_service

        def _on_scroll_upd() -> None:
            def _ui() -> None:
                if self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen:
                    return
                self._render_market_repo_list()
                self._safe_update()

            self._run_on_ui(_ui)

        def _scroll_worker() -> None:
            try:
                owner_svc.enrich_repos_with_sizes(
                    repos,
                    start_index=max(0, approx_idx - 1),
                    max_probe=6,
                    batch_size=6,
                    cancel_check=lambda: self.gguf_service is not owner_svc or self._market_probe_gen != probe_gen,
                    on_updated=_on_scroll_upd,
                )
            finally:
                self._scroll_probe_busy = False

        threading.Thread(target=_scroll_worker, daemon=True, name="gguf-scroll-probe").start()

    def _render_market_repo_list(self) -> None:
        sel_id = (self._selected_repo or {}).get("repo_id", "")
        visible_repos = self._market_repos[: self._market_visible_limit]
        has_unrevealed_or_more = (self._market_visible_limit < len(self._market_repos)) or self._market_has_more
        sig = (
            self._market_category,
            self._market_sort,
            has_unrevealed_or_more,
            self._market_loading_more,
            sel_id,
            len(visible_repos),
            tuple(
                (
                    r["repo_id"],
                    int(r.get("rec_bytes") or 0),
                    int(r.get("resident_bytes") or 0),
                    int(r.get("downloads") or 0),
                    int(r.get("updated_ts") or 0),
                    bool(r.get("no_variants")),
                    bool(r.get("_size_probed")),
                    str(r.get("capability") or ""),
                    bool(r.get("has_mmproj")),
                )
                for r in visible_repos
            ),
        )
        if not self._market_searching and sig == self._market_render_sig and self.repo_list_col.controls:
            return
        self._market_render_sig = sig

        if len(self._market_card_cache) > 260:
            self._market_card_cache.clear()

        cards: list[ft.Control] = []
        hw = self.gguf_service.hardware_info()
        seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        for repo in visible_repos:
            rid = repo["repo_id"]
            is_sel = rid == sel_id
            cap = str(repo.get("capability") or "chat")
            clean_title = _friendly_model_name(repo.get("title") or rid.split("/")[-1])

            c_meta = self.gguf_service.get_cached_repo_meta(rid)
            no_vars = bool(repo.get("no_variants") or (c_meta or {}).get("no_variants"))
            if no_vars:
                rec_sz = 0
                res_sz = 0
            elif c_meta is not None or rid.lower() in seed_ids or int(repo.get("rec_bytes") or 0) > 0:
                rec_sz = int(repo.get("rec_bytes") or 0) or self.gguf_service.get_cached_repo_size(rid)
                res_sz = int(repo.get("resident_bytes") or 0) or int((c_meta or {}).get("resident_bytes") or 0) or rec_sz
            else:
                rec_sz = 0
                res_sz = 0

            if no_vars or (repo.get("_size_probed") and rec_sz <= 0):
                sz_text = "缺少完整主模型文件"
                pill_label, pill_tone = "不可独立运行", "neutral"
            elif rec_sz > 0:
                fit_info = evaluate_model_fit_detail(
                    res_sz,
                    hw,
                    capability=cap,
                )
                mmap_diff = max(0, rec_sz - res_sz)
                if mmap_diff > 100_000_000:
                    prefix = "最小 " if fit_info["tone"] == "error" else ""
                    sz_text = f"{prefix}常驻 {_fmt_size(res_sz)} · 下载 {_fmt_size(rec_sz)}"
                else:
                    sz_text = f"最小 {_fmt_size(rec_sz)}" if fit_info["tone"] == "error" else _fmt_size(rec_sz)
                pill_label, pill_tone = fit_info["label"], fit_info["tone"]
            else:
                sz_text = "自动获取体积中…"
                pill_label, pill_tone = "获取中", "neutral"

            src_tag = "魔搭" if repo.get("source") == "modelscope" else "HF"
            org_name = str(repo.get("org") or (rid.split("/")[0] if "/" in rid else "")).strip()
            dl_txt = _fmt_downloads(int(repo.get("downloads") or 0))
            upd_txt = _fmt_relative_time(int(repo.get("updated_ts") or 0))
            meta_parts = [p for p in (org_name or src_tag, dl_txt, upd_txt) if p]
            meta_caption = " · ".join(meta_parts[:3])
            summary_txt = repo.get("summary") or "支持本地离线使用"

            card_state_key = (
                rid,
                is_sel,
                clean_title,
                cap,
                bool(repo.get("has_mmproj")),
                summary_txt,
                sz_text,
                pill_label,
                pill_tone,
                meta_caption,
            )
            cached_entry = self._market_card_cache.get(rid)
            if cached_entry is not None and cached_entry[0] == card_state_key:
                cards.append(cached_entry[1])
                continue

            title_children: list[ft.Control] = [
                ft.Text(
                    clean_title,
                    size=13,
                    weight=ft.FontWeight.W_600,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                ),
            ]
            if rid.lower() in seed_ids:
                title_children.append(status_pill("精选", tone="info"))

            bottom_children: list[ft.Control] = [
                ft.Text(sz_text, size=11, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT),
                status_pill(pill_label, tone=pill_tone),
            ]
            if meta_caption:
                bottom_children.append(
                    ft.Text(
                        meta_caption,
                        size=10.5,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                )

            card_ctrl = SurfaceContainer(
                surface_role="card",
                content=ft.Column(
                    controls=[
                        ft.Row(
                            title_children,
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            _build_io_pills(repo),
                            spacing=5,
                            run_spacing=4,
                            wrap=True,
                        ),
                        ft.Text(
                            summary_txt,
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Row(
                            bottom_children,
                            spacing=6,
                            run_spacing=4,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=5,
                    tight=True,
                ),
                bgcolor=ft.Colors.PRIMARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_HIGH,
                border=ft.Border.all(1.5 if is_sel else 1, ft.Colors.PRIMARY if is_sel else ft.Colors.OUTLINE_VARIANT),
                border_radius=8,
                padding=10,
                ink=True,
                on_click=lambda _, r=repo: self._on_select_market_repo(r),
            )
            self._market_card_cache[rid] = (card_state_key, card_ctrl)
            cards.append(card_ctrl)

        if not cards:
            cards.append(ft.Text("没有找到匹配的模型，试试换个关键词或直接粘贴 org/repo 仓库名", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        elif self._market_loading_more:
            cards.append(
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=6),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Row(
                        [
                            ft.ProgressRing(width=13, height=13, stroke_width=2.0),
                            ft.Text("正在加载更多模型…", size=11, color=ft.Colors.with_opacity(0.68, ft.Colors.ON_SURFACE_VARIANT)),
                        ],
                        spacing=6,
                        tight=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                )
            )
        elif has_unrevealed_or_more:
            cards.append(
                ft.Container(
                    padding=ft.Padding.symmetric(vertical=4),
                    alignment=ft.Alignment.CENTER,
                    on_click=self._on_reveal_or_load_more,
                    content=ft.Text(
                        "下滑自动加载更多",
                        size=11,
                        color=ft.Colors.with_opacity(0.50, ft.Colors.ON_SURFACE_VARIANT),
                    ),
                )
            )
        self.repo_list_col.controls = cards

    def _on_select_market_repo(self, repo: dict[str, Any]) -> None:
        self._selected_repo = repo
        cached_info = self._lookup_cached_inspected(repo["repo_id"])
        if cached_info is not None:
            self._inspecting_repo_id = ""
            self._inspected_repo_data = cached_info
            self._render_variant_details()
            self._render_market_repo_list()
            self._safe_update()
            return
        self._inspected_repo_data = None
        self._render_market_repo_list()
        self._inspect_repo_async(repo)

    def _inspect_repo_async(self, repo: dict[str, Any]) -> None:
        rid = repo["repo_id"]
        self._inspecting_repo_id = rid
        owner_svc = self.gguf_service
        self.variant_detail_col.visible = False
        self.variant_empty_box.visible = True
        self.variant_empty_box.content = ft.Column(
            [
                ft.ProgressRing(width=24, height=24, stroke_width=3),
                ft.Text("正在获取可下载版本…", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=10,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._safe_update()

        def _worker() -> None:
            try:
                specific_caps = ("svg", "music_gen", "tts", "image_gen", "video_gen")
                inspect_kw: dict[str, Any] = {"source": repo.get("source", "modelscope")}
                if repo.get("tags"):
                    inspect_kw["tags"] = repo["tags"]
                if repo.get("capability") in specific_caps:
                    inspect_kw["hint_capability"] = repo["capability"]
                info = owner_svc.inspect_repo_variants(rid, **inspect_kw)

                def _apply_ok() -> None:
                    if self.gguf_service is not owner_svc or self._inspecting_repo_id != rid:
                        return
                    if repo.get("capability") in specific_caps and info.get("capability") not in specific_caps:
                        info["capability"] = repo["capability"]
                        info["io_modalities"] = resolve_model_io_modalities({
                            **repo,
                            "capability": info["capability"],
                            "has_mmproj": bool(info.get("mmproj")),
                            "clip_vision": info.get("clip_vision"),
                            "_size_probed": True,
                        })
                    repo["capability"] = info["capability"]
                    repo["has_mmproj"] = bool(info.get("mmproj"))
                    repo["io_modalities"] = info.get("io_modalities") or resolve_model_io_modalities(repo)
                    repo["_size_probed"] = True
                    self._market_inspected_cache[rid.lower()] = info
                    self._inspected_repo_data = info
                    self._render_variant_details()
                    self._render_market_repo_list()
                    self._safe_update()

                self._run_on_ui(_apply_ok)
            except Exception as exc:
                err_msg = str(exc).strip() or "暂时无法连接模型源，请检查网络或代理设置后重试"

                def _apply_err() -> None:
                    if self.gguf_service is not owner_svc or self._inspecting_repo_id != rid:
                        return
                    self.variant_detail_col.visible = False
                    self.variant_empty_box.visible = True
                    self.variant_empty_box.content = ft.Column(
                        [
                            ft.Icon(ft.Icons.CLOUD_OFF_OUTLINED, size=30, color=ft.Colors.ERROR),
                            ft.Text("无法获取该模型的远程文件列表", size=13, weight=ft.FontWeight.W_600),
                            ft.Container(
                                width=380,
                                content=ft.Text(
                                    err_msg,
                                    size=12,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    text_align=ft.TextAlign.CENTER,
                                ),
                            ),
                            ft.Row(
                                [
                                    ft.FilledTonalButton("重新尝试", icon=ft.Icons.REFRESH, on_click=lambda _: self._inspect_repo_async(repo)),
                                    ft.OutlinedButton("配置 HF 镜像", icon=ft.Icons.TUNE_ROUNDED, on_click=lambda _: self._switch_to_mode("server")),
                                    ft.OutlinedButton("导入本地模型", icon=ft.Icons.FILE_OPEN_OUTLINED, on_click=self._on_import_local_gguf),
                                ],
                                spacing=8,
                                run_spacing=6,
                                wrap=True,
                                alignment=ft.MainAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=8,
                        tight=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                    self._safe_update()

                self._run_on_ui(_apply_err)

        threading.Thread(target=_worker, daemon=True, name="gguf-inspect").start()

    def _render_variant_details(self) -> None:
        data = self._inspected_repo_data
        if not data:
            return
        rid = data["repo_id"]
        src = data["source"]
        cap = data["capability"]
        installed_map = {m["id"]: m for m in self.gguf_service.list_installed_models()}
        # 若远端未识别出明确非文本模态但本地已安装模型通过 GGUF 元数据或手动标记确认了真实模态，优先以本地为准
        if cap == "chat":
            for inst_m in installed_map.values():
                if (
                    str(inst_m.get("repo_id") or "").lower() == rid.lower()
                    and str(inst_m.get("capability") or "chat") in ("svg", "music_gen", "tts", "image_gen", "video_gen")
                ):
                    cap = str(inst_m["capability"])
                    data["capability"] = cap
                    data["io_modalities"] = resolve_model_io_modalities({
                        **inst_m,
                        "capability": cap,
                        "has_mmproj": bool(data.get("mmproj") or inst_m.get("mmproj_path")),
                        "clip_vision": data.get("clip_vision") or inst_m.get("clip_vision_path"),
                        "_size_probed": True,
                    })
                    if self._selected_repo is not None and self._selected_repo.get("repo_id") == rid:
                        self._selected_repo["capability"] = cap
                        self._selected_repo["io_modalities"] = data["io_modalities"]
                    break
        cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
        installed_ids = {mid for mid, m in installed_map.items() if not m.get("missing_shards")}
        incomplete_ids = {mid for mid, m in installed_map.items() if m.get("missing_shards")}
        incomplete_repo_files = {
            Path(str(m.get("model_path") or "")).name
            for m in installed_map.values()
            if m.get("repo_id") == rid and m.get("missing_shards")
        }
        hw = self.gguf_service.hardware_info()

        raw_variants = list(data.get("variants") or [])
        has_sub_editions = any(v.get("subvariant") for v in raw_variants)
        if has_sub_editions:
            # 同一仓库包含多套功能子变体（如 MiniMax-H3 的 Ref2VA 与 FL2VA）时，优先保证每套子变体的优选档位并列展示
            by_sub: dict[str, list[dict[str, Any]]] = {}
            for rv in raw_variants:
                by_sub.setdefault(str(rv.get("subvariant") or ""), []).append(rv)
            interleaved: list[dict[str, Any]] = []
            ordered_sub_keys = sorted(by_sub.keys(), key=lambda sk: (0 if sk == "Ref2VA" else 1, sk))
            max_per_sub = max(3, 8 // max(1, len(ordered_sub_keys)))
            for round_i in range(max_per_sub):
                for sk in ordered_sub_keys:
                    if round_i < len(by_sub[sk]):
                        interleaved.append(by_sub[sk][round_i])
            all_variants = interleaved[:8]
        else:
            all_variants = raw_variants[:4]
        if self._selected_repo is not None:
            if all_variants and all_variants[0]["total_bytes"] > 0:
                v0_tot = int(all_variants[0]["total_bytes"])
                v0_res = int(all_variants[0].get("resident_bytes") or v0_tot)
                self._selected_repo["rec_bytes"] = v0_tot
                self._selected_repo["resident_bytes"] = v0_res
                self._selected_repo["no_variants"] = False
                self._selected_repo["fit_tone"] = all_variants[0].get("fit_tone")
                self._selected_repo["fit_label"] = all_variants[0].get("fit_label")
            else:
                self._selected_repo["rec_bytes"] = 0
                self._selected_repo["resident_bytes"] = 0
                self._selected_repo["no_variants"] = True
                self._selected_repo["fit_tone"] = "neutral"
                self._selected_repo["fit_label"] = "不可独立运行"
            self._selected_repo["_size_probed"] = True
            self._render_market_repo_list()

        repo_meta = self._selected_repo or {}
        display_title = _friendly_model_name(repo_meta.get("title") or rid.split("/")[-1])
        display_desc = repo_meta.get("summary") or "下载完成后即可在本地离线使用，无需联网或付费。"

        detail_io_pills = _build_io_pills({
            "repo_id": rid,
            "title": display_title,
            "capability": cap,
            "has_mmproj": bool(data.get("mmproj")),
            "clip_vision": data.get("clip_vision"),
            "io_modalities": data.get("io_modalities"),
            "_size_probed": True,
        })
        detail_src_label = "魔搭社区 (ModelScope)" if src == "modelscope" else "HuggingFace"
        detail_meta_parts = [rid, detail_src_label]
        dl_detail = _fmt_downloads(int(repo_meta.get("downloads") or 0))
        if dl_detail:
            detail_meta_parts.append(dl_detail)
        upd_detail = _fmt_relative_time(int(repo_meta.get("updated_ts") or 0))
        if upd_detail:
            detail_meta_parts.append(upd_detail)

        items: list[ft.Control] = [
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text(display_title, size=16, weight=ft.FontWeight.W_600),
                            *detail_io_pills,
                        ],
                        spacing=8,
                        run_spacing=4,
                        wrap=True,
                    ),
                    ft.Text(
                        " · ".join(detail_meta_parts),
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Text(display_desc, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=4,
            ),
            ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
        ]

        if not all_variants:
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=18, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                "该社区仓库仅包含附属词表/组件或分卷尚未上传完整，无法作为独立模型直接运行，请在左侧选择其他完整模型仓库。",
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        if data.get("all_exceed_hardware") and all_variants:
            v0_res_b = int(all_variants[0].get("resident_bytes") or all_variants[0]["total_bytes"] or 0)
            min_need_gb = all_variants[0].get("runtime_gb") or round((v0_res_b / (1024 ** 3)) * 1.18 + 0.35, 1)
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=18, color=ft.Colors.ERROR),
                            ft.Text(
                                f"本机内存不足提醒：该模型体积过大，最精简版本常驻运行也需约 {min_need_gb} GB 内存（超出本机安全可用上限约 {hw['hybrid_budget_gb']} GB / 总内存 {hw['ram_gb']:.0f} GB），强行运行极易卡顿或失败。建议在左侧选择标有「本机流畅」的模型。",
                                size=12,
                                color=ft.Colors.ERROR,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.ERROR),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.ERROR)),
                    border_radius=8,
                    padding=10,
                )
            )

        seen_titles: set[str] = set()
        self._market_dl_refs.clear()
        ref_v_bytes = int(all_variants[0].get("resident_bytes") or all_variants[0]["total_bytes"] or 0) if all_variants else 0

        for idx, v in enumerate(all_variants):
            quant = v["quant"]
            base_quant_for_ui = str(v.get("base_quant") or quant)
            model_id = f"{rid}:{quant}"
            v_first_fname = Path(str(((v.get("files") or [{}])[0]).get("path") or "")).name
            legacy_match_id = next(
                (
                    mid for mid, inst_rec in installed_map.items()
                    if mid in installed_ids
                    and str(inst_rec.get("repo_id") or "").lower() == rid.lower()
                    and v_first_fname
                    and Path(str(inst_rec.get("model_path") or "")).name == v_first_fname
                ),
                "",
            )
            if legacy_match_id and model_id not in installed_ids:
                model_id = legacy_match_id
            task = self.gguf_service.tasks.get(model_id)
            is_installed = model_id in installed_ids

            v_total_b = int(v.get("total_bytes") or 0)
            v_res_b = int(v.get("resident_bytes") or v_total_b)
            fit_detail = evaluate_model_fit_detail(v_res_b, hw, capability=cap)
            v_tone = str(v.get("fit_tone") or fit_detail["tone"])
            v_label = str(v.get("fit_label") or fit_detail["label"])
            v_reason = str(v.get("fit_reason") or fit_detail["reason"])

            ed_title, ed_desc = _friendly_edition_info(
                base_quant_for_ui,
                recommended=bool(v.get("recommended")),
                index=idx,
                variant_bytes=v_res_b,
                ref_bytes=ref_v_bytes if idx > 0 else 0,
            )
            if v.get("subvariant_label"):
                ed_title = f"{v['subvariant_label']} · {ed_title}"
            if ed_title in seen_titles:
                ed_title = f"{ed_title} ({quant})"
            seen_titles.add(ed_title)

            badges: list[ft.Control] = [status_pill(v_label, tone=v_tone)]
            if v.get("subvariant_pill"):
                badges.insert(
                    0,
                    status_pill(
                        str(v["subvariant_pill"]),
                        tone="ok" if v.get("subvariant") == "Ref2VA" else "neutral",
                    ),
                )
            if v.get("recommended"):
                badges.insert(0, status_pill("推荐下载", tone="ok"))

            ple_fname = Path(str((v.get("ple") or {}).get("path") or "")).name
            has_partial_files = (model_id in incomplete_ids) or bool(ple_fname and ple_fname in incomplete_repo_files)

            if is_installed:
                action_ctrl: ft.Control = ft.FilledButton(
                    "开始使用",
                    icon=ft.Icons.CHAT_OUTLINED,
                    on_click=lambda _, mid=model_id: self._use_installed_model(mid),
                )
            elif task and task.state in ("queued", "downloading"):
                action_ctrl = ft.FilledTonalButton(
                    "暂停",
                    icon=ft.Icons.PAUSE_ROUNDED,
                    on_click=lambda _, mid=model_id: self.gguf_service.pause_download(mid),
                )
            elif task and task.state in ("paused", "error"):
                action_ctrl = ft.FilledButton(
                    "继续下载",
                    icon=ft.Icons.PLAY_ARROW_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            elif has_partial_files:
                action_ctrl = ft.FilledButton(
                    "补全缺失分卷",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            elif v_tone == "error":
                action_ctrl = ft.OutlinedButton(
                    "仍要下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            elif v.get("recommended"):
                action_ctrl = ft.FilledButton(
                    "一键下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )
            else:
                action_ctrl = ft.FilledTonalButton(
                    "下载",
                    icon=ft.Icons.DOWNLOAD_ROUNDED,
                    on_click=lambda _, var=v: self._start_download_variant(rid, var, src, cap),
                )

            v_mmap_b = max(0, v_total_b - v_res_b)
            size_str = _fmt_size(v_total_b) or "大小获取中"
            if v_mmap_b > 100_000_000:
                sub_line = f"下载体积：{size_str}（常驻权重 {_fmt_size(v_res_b)} + 磁盘按需词表 {_fmt_size(v_mmap_b)}）  ·  {ed_desc}"
            else:
                sub_line = f"文件大小：{size_str}  ·  {ed_desc}"

            card_rows: list[ft.Control] = [
                ft.Row(
                    controls=[
                        ft.Column(
                            [
                                ft.Row([ft.Text(ed_title, size=14, weight=ft.FontWeight.W_600), *badges], spacing=6, wrap=True),
                                ft.Text(sub_line, size=12, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE),
                                ft.Text(
                                    f"硬件评估：{v_reason}",
                                    size=11,
                                    color=ft.Colors.ERROR if v_tone == "error" else ft.Colors.ON_SURFACE_VARIANT,
                                ),
                            ],
                            spacing=3,
                            expand=True,
                        ),
                        action_ctrl,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]

            if task and task.state in ("queued", "downloading", "paused", "error"):
                self._last_task_ui_states[model_id] = task.state
                v_prog_bar = ft.ProgressBar(
                    value=round(max(0.01, task.progress), 3),
                    height=5,
                    border_radius=3,
                    color=ft.Colors.ERROR if task.state == "error" else ft.Colors.PRIMARY,
                )
                pct = int(task.progress * 100)
                spd = f" · {task.speed_mbps} MB/s" if task.speed_mbps > 0 and task.state == "downloading" else ""
                friendly_msg = (
                    f"正在下载 {pct}%{spd}"
                    if task.state == "downloading"
                    else (
                        "等待排队下载"
                        if task.state == "queued"
                        else ("已暂停，点击「继续下载」可接着上次进度下载" if task.state == "paused" else "网络中断，点击「继续下载」即可断点续传")
                    )
                )
                v_prog_txt = ft.Text(
                    friendly_msg,
                    size=11,
                    color=ft.Colors.ERROR if task.state == "error" else ft.Colors.ON_SURFACE_VARIANT,
                )
                card_rows.extend([v_prog_bar, v_prog_txt])
                self._market_dl_refs[model_id] = {"bar": v_prog_bar, "desc": v_prog_txt}

            items.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Column(card_rows, spacing=6, tight=True),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1.5 if v.get("recommended") else 1, ft.Colors.PRIMARY if v.get("recommended") else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        self.variant_empty_box.visible = False
        self.variant_detail_col.controls = items
        self.variant_detail_col.visible = True

    def _patch_download_task_progress_in_place(self, task: GgufDownloadTask) -> list[ft.Control]:
        """仅原地更新下载任务的进度条与百分比文本引用，不重建任何按钮或卡片实例，彻底消除悬停闪烁。"""
        dirty: list[ft.Control] = []
        pct = int(task.progress * 100)
        spd_str = f" · {task.speed_mbps} MB/s" if task.speed_mbps > 0 and task.state == "downloading" else ""

        if self._active_mode == "installed":
            ref = self._installed_dl_refs.get(task.model_id)
            if ref:
                pill_txt = ref.get("pill_txt")
                desc_txt = ref.get("desc")
                prog_bar = ref.get("bar")
                ed_lbl = str(ref.get("ed_lbl") or "")
                new_pill = f"下载中 {pct}%" if task.state == "downloading" else "准备续传…"
                if isinstance(pill_txt, ft.Text) and pill_txt.value != new_pill:
                    pill_txt.value = new_pill
                    dirty.append(pill_txt)

                got_str = _fmt_size(task.downloaded_bytes) or "0 MB"
                tot_str = _fmt_size(task.total_bytes)
                if tot_str:
                    new_desc = f"进度：{got_str} / {tot_str} ({pct}%){spd_str}  ·  {ed_lbl}"
                else:
                    new_desc = f"已缓存分片：{got_str}  ·  {ed_lbl}  ·  {task.message}"
                if isinstance(desc_txt, ft.Text) and desc_txt.value != new_desc:
                    desc_txt.value = new_desc
                    dirty.append(desc_txt)

                new_val = round(max(0.015, task.progress), 3) if task.total_bytes > 0 else None
                if isinstance(prog_bar, ft.ProgressBar) and prog_bar.value != new_val:
                    prog_bar.value = new_val
                    dirty.append(prog_bar)
        elif self._active_mode == "market":
            ref = self._market_dl_refs.get(task.model_id)
            if ref:
                desc_txt = ref.get("desc")
                prog_bar = ref.get("bar")
                new_msg = f"正在下载 {pct}%{spd_str}" if task.state == "downloading" else "等待排队下载"
                if isinstance(desc_txt, ft.Text) and desc_txt.value != new_msg:
                    desc_txt.value = new_msg
                    dirty.append(desc_txt)
                new_val = round(max(0.01, task.progress), 3)
                if isinstance(prog_bar, ft.ProgressBar) and prog_bar.value != new_val:
                    prog_bar.value = new_val
                    dirty.append(prog_bar)
        return dirty

    def _on_global_download_task_update(self, task: GgufDownloadTask) -> None:
        bound_svc = getattr(self, "_bound_gguf_service", None)
        if bound_svc is not None and bound_svc is not self.gguf_service:
            return

        def _apply() -> None:
            cur_svc = self.gguf_service
            bound_now = getattr(self, "_bound_gguf_service", None)
            if bound_now is not None and bound_now is not cur_svc:
                return
            is_removed = task.model_id not in cur_svc.tasks
            prev_state = self._last_task_ui_states.get(task.model_id)

            # 纯进度跳动（任务状态未发生迁移）：仅局部刷新进度条与文字叶子节点，绝不重建按钮树或调用整页 update()
            if (
                not is_removed
                and task.state == prev_state
                and task.state in ("queued", "downloading")
                and (self._active_mode != "installed" or task.model_id in self._installed_dl_refs)
                and (
                    self._active_mode != "market"
                    or not self._inspected_repo_data
                    or self._inspected_repo_data.get("repo_id") != task.repo_id
                    or task.model_id in self._market_dl_refs
                )
            ):
                dirty_ctrls = self._refresh_top_status()
                dirty_ctrls.extend(self._patch_download_task_progress_in_place(task))
                if dirty_ctrls:
                    self._safe_update_many(dirty_ctrls)
                return

            if is_removed:
                self._last_task_ui_states.pop(task.model_id, None)
            else:
                self._last_task_ui_states[task.model_id] = task.state

            if task.state == "complete":
                cur_sess = self._current_session()
                sess_mid = str(cur_sess.get("model_id") or "").strip()
                if sess_mid and not cur_svc.get_installed_model(sess_mid):
                    cur_sess["model_id"] = task.model_id
                    self.engine_service.save_sessions(self._sessions)
                should_auto_select = (
                    not self._selected_model_id
                    and not self._is_generating
                    and not self._is_loading_model
                )
                if should_auto_select:
                    self._selected_model_id = task.model_id
                    self.config_service.set_config_value("local_ai_selected_model_id", task.model_id)
                self._refresh_installed_dropdown()
                if should_auto_select:
                    self.model_dropdown.value = task.model_id
                    self._sync_composer_for_capability()
                    self._render_current_conversation()
                self._toast(f"「{_friendly_model_name(task.title)}」下载完成，可以开始使用了")
            self._refresh_top_status()
            if self._active_mode == "market":
                self._render_variant_details()
            elif self._active_mode == "installed":
                self._render_installed_list()
            self._safe_update()

        self._run_on_ui(_apply)

    def _start_download_variant(self, repo_id: str, variant: dict[str, Any], source: str, capability: str) -> None:
        self.gguf_service.start_variant_download(
            repo_id,
            variant,
            source=source,
            capability=capability,
        )
        self._refresh_top_status()
        if self._active_mode == "market":
            self._render_variant_details()
        elif self._active_mode == "installed":
            self._render_installed_list()
        self._safe_update()

    def _use_installed_model(self, model_id: str) -> None:
        if self._is_generating or self._is_loading_model:
            self._toast("请先停止当前任务，再切换模型")
            return
        self._selected_model_id = model_id
        cur_sess = self._current_session()
        if not cur_sess.get("messages"):
            cur_sess["model_id"] = model_id
        else:
            # 若当前对话已有其他模型的历史消息，点击「开始使用」另一款模型时自动新建或切换至该模型的对话，避免串台
            new_s = self._make_new_session_dict(model_id=model_id)
            self._sessions.insert(0, new_s)
            self._current_session_id = new_s["id"]
        self.engine_service.save_sessions(self._sessions)
        self.config_service.set_config_value("local_ai_selected_model_id", model_id)
        self._switch_to_mode("studio")
        self._refresh_installed_dropdown()
        self._sync_composer_for_capability()
        self._refresh_top_status()
        self._refresh_session_list()
        self._render_current_conversation()
        self._safe_update()

    def _render_installed_list(self) -> None:
        unfinished = self.gguf_service.list_unfinished_tasks()
        models = self.gguf_service.list_installed_models()
        total_bytes = sum(int(m.get("size_bytes") or 0) for m in models)
        size_note = f" · 共 {_fmt_size(total_bytes)}" if total_bytes > 0 else ""
        dl_note = f" · {len(unfinished)} 项下载任务" if unfinished else ""
        upd_pill = status_pill(
            f"已安装 {len(models)} 款模型{size_note}{dl_note}",
            tone="info" if (models or unfinished) else "neutral",
        )
        self.disk_usage_pill.bgcolor = upd_pill.bgcolor
        self.disk_usage_pill.content = upd_pill.content

        if not models and not unfinished:
            self._installed_render_sig = ("empty",)
            self._installed_dl_refs.clear()
            self.installed_list_col.visible = False
            self.installed_empty_box.visible = True
            return

        loaded_id = (self.engine_service.loaded_model or {}).get("id", "")
        sig = (
            loaded_id,
            tuple(
                (m["id"], m.get("capability"), m.get("size_bytes"), bool(m.get("update_available")), tuple(m.get("missing_shards") or ()))
                for m in models
            ),
            tuple((t.model_id, t.state) for t in unfinished),
        )
        if sig == self._installed_render_sig and self.installed_list_col.visible and self.installed_list_col.controls:
            for t in unfinished:
                self._patch_download_task_progress_in_place(t)
            return
        self._installed_render_sig = sig
        self._installed_dl_refs.clear()

        hw = self.gguf_service.hardware_info()
        cards: list[ft.Control] = []

        # ── 分区 1：正在下载与未完成断点续传任务 ──
        if unfinished:
            cards.append(
                ft.Row(
                    [
                        ft.Icon(ft.Icons.DOWNLOADING_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                        ft.Text(f"下载任务 ({len(unfinished)})", size=13, weight=ft.FontWeight.W_600),
                        ft.Text("切换页面或关闭软件均会自动保存分片进度，随时可继续下载", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            )
            for t in unfinished:
                self._last_task_ui_states[t.model_id] = t.state
                clean_dl_name = _friendly_model_name(t.title)
                ed_lbl, _ = _friendly_edition_info(t.quant, recommended=False, index=0)
                is_active_dl = t.state in ("queued", "downloading")
                pct = int(t.progress * 100)
                if t.state == "downloading":
                    st_pill = status_pill(f"下载中 {pct}%", tone="info")
                elif t.state == "queued":
                    st_pill = status_pill("准备续传…", tone="info")
                elif t.state == "error":
                    st_pill = status_pill("网络中断 · 可续传", tone="error")
                else:
                    st_pill = status_pill("已暂停 · 可断点续传", tone="warn")

                got_str = _fmt_size(t.downloaded_bytes) or "0 MB"
                tot_str = _fmt_size(t.total_bytes)
                spd_str = f" · {t.speed_mbps} MB/s" if t.speed_mbps > 0 and t.state == "downloading" else ""
                if tot_str:
                    prog_desc = f"进度：{got_str} / {tot_str} ({pct}%){spd_str}  ·  {ed_lbl}"
                else:
                    prog_desc = f"已缓存分片：{got_str}  ·  {ed_lbl}  ·  {t.message}"

                dl_actions: list[ft.Control] = []
                if is_active_dl:
                    dl_actions.append(
                        ft.FilledTonalButton(
                            "暂停",
                            icon=ft.Icons.PAUSE_ROUNDED,
                            on_click=lambda _, mid=t.model_id: self._on_pause_download(mid),
                        )
                    )
                else:
                    dl_actions.append(
                        ft.FilledButton(
                            "继续下载",
                            icon=ft.Icons.PLAY_ARROW_ROUNDED,
                            on_click=lambda _, mid=t.model_id: self._on_resume_download(mid),
                        )
                    )
                dl_actions.append(
                    ft.OutlinedButton(
                        "取消并清理" if is_active_dl else "清理缓存",
                        icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                        tooltip="取消任务并删除已下载的 .part 临时分片文件",
                        on_click=lambda _, mid=t.model_id: self._on_discard_download(mid),
                    )
                )

                dl_desc_txt = ft.Text(
                    prog_desc if t.state != "error" else f"{prog_desc}  ·  {t.message}",
                    size=11,
                    color=ft.Colors.ERROR if t.state == "error" else ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
                dl_prog_bar = ft.ProgressBar(
                    value=(round(max(0.015, t.progress), 3) if t.total_bytes > 0 else (None if is_active_dl else 0.08)),
                    height=5,
                    border_radius=3,
                    color=ft.Colors.ERROR if t.state == "error" else ft.Colors.PRIMARY,
                )
                self._installed_dl_refs[t.model_id] = {
                    "pill_txt": st_pill.content,
                    "desc": dl_desc_txt,
                    "bar": dl_prog_bar,
                    "ed_lbl": ed_lbl,
                }

                cards.append(
                    SurfaceContainer(
                        surface_role="card",
                        content=ft.Column(
                            controls=[
                                ft.Row(
                                    controls=[
                                        ft.Column(
                                            controls=[
                                                ft.Row(
                                                    [
                                                        ft.Text(clean_dl_name, size=14, weight=ft.FontWeight.W_600),
                                                        st_pill,
                                                        *_build_io_pills({"repo_id": t.repo_id, "title": t.title, "capability": t.capability}),
                                                    ],
                                                    spacing=6,
                                                    wrap=True,
                                                ),
                                                dl_desc_txt,
                                            ],
                                            spacing=3,
                                            expand=True,
                                        ),
                                        *dl_actions,
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                dl_prog_bar,
                            ],
                            spacing=8,
                            tight=True,
                        ),
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.PRIMARY if is_active_dl else ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=12,
                    )
                )

            if models:
                cards.append(
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE_ROUNDED, size=16, color=ft.Colors.PRIMARY),
                            ft.Text(f"已安装模型 ({len(models)})", size=13, weight=ft.FontWeight.W_600),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )
        for idx, m in enumerate(models):
            mid = m["id"]
            cap = str(m.get("capability") or "chat")
            cap_label, cap_tone, _ = CAPABILITY_META.get(cap, CAPABILITY_META["chat"])
            is_running = mid == loaded_id
            clean_name = _friendly_model_name(str(m.get("title") or mid))
            ed_title, _ = _friendly_edition_info(str(m.get("quant") or ""), recommended=False, index=idx)
            sz_bytes = int(m.get("size_bytes") or 0)
            res_sz_bytes, mmap_sz_bytes = _split_installed_resident_and_mmap_bytes(m)
            fit_info = evaluate_model_fit_detail(res_sz_bytes, hw, capability=cap)

            badges: list[ft.Control] = [
                *_build_io_pills(m),
                status_pill(fit_info["label"], tone=fit_info["tone"]),
            ]
            if cap in ("chat", "vision", "svg"):
                m_meta = _enrich_record_gguf_meta(m)
                m_native_ctx = int(m_meta.get("context_length") or 0)
                if m_native_ctx > 0:
                    badges.append(status_pill(f"最大 {format_ctx_label(m_native_ctx)} 上下文", tone="neutral"))
            missing_shards = list(m.get("missing_shards") or [])
            missing_main_weights = any("主模型权重" in s for s in missing_shards)
            if is_running:
                badges.insert(0, status_pill("使用中", tone="ok"))
            if missing_shards:
                badges.insert(
                    0,
                    status_pill("缺少主权重 · 需补全" if missing_main_weights else "缺少分卷 · 需补全", tone="error"),
                )
            if m.get("update_available"):
                badges.append(status_pill("有新版本", tone="warn"))

            sz_txt = _fmt_size(sz_bytes)
            if missing_main_weights:
                sub_txt = f"已下载附属词表与组件 {sz_txt} · 缺少主模型权重文件（点击右侧「补全分卷」自动复用已下文件，仅补充下载主权重）"
            elif missing_shards:
                sub_txt = f"已下载主文件 {sz_txt} · 尚缺少分卷 {', '.join(missing_shards)}（点击右侧「补全分卷」自动复用已下文件续传）"
            elif mmap_sz_bytes > 100_000_000:
                sub_txt = f"总占用：{sz_txt}（常驻权重 {_fmt_size(res_sz_bytes)} + 磁盘按需词表 {_fmt_size(mmap_sz_bytes)}） · {ed_title} · {fit_info['reason']}"
            else:
                sub_txt = f"文件大小：{sz_txt} · {ed_title} · {fit_info['reason']}" if sz_txt else ed_title

            if missing_shards:
                repo_repair_task = next(
                    (t for t in unfinished if t.repo_id and t.repo_id == m.get("repo_id")),
                    None,
                )
                if repo_repair_task is not None:
                    is_rep_active = repo_repair_task.state in ("queued", "downloading")
                    row_actions: list[ft.Control] = [
                        ft.FilledTonalButton(
                            "上方补全中…" if is_rep_active else "上方待续传",
                            icon=ft.Icons.DOWNLOADING_ROUNDED if is_rep_active else ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED,
                            disabled=True,
                        ),
                    ]
                else:
                    row_actions = [
                        ft.FilledButton(
                            "补全分卷",
                            icon=ft.Icons.DOWNLOAD_ROUNDED,
                            tooltip="自动复用已下载的文件，仅下载缺失的分卷或主模型权重",
                            on_click=lambda _, item_rec=m: self._on_repair_incomplete_shards(item_rec),
                        ),
                    ]
            else:
                row_actions = [
                    ft.FilledTonalButton(
                        "开始使用",
                        icon=ft.Icons.CHAT_BUBBLE_OUTLINE_ROUNDED,
                        on_click=lambda _, target=mid: self._use_installed_model(target),
                    ),
                ]
            row_actions.append(
                ft.OutlinedButton(
                    "模型设置",
                    tooltip="修改模型用途分类、上下文长度、GPU 层数与专属启动参数",
                    on_click=lambda _, item_rec=m: self._open_model_params_dialog(item_rec),
                )
            )
            row_actions.append(
                ft.OutlinedButton(
                    "API 参数",
                    tooltip="查看该模型专属的开放 API 接口地址、支持的全部自定义参数与代码示例",
                    on_click=lambda _, target=mid: self._open_api_docs_dialog(model_id=target),
                )
            )
            if cap in ("chat", "vision"):
                row_actions.append(
                    ft.OutlinedButton(
                        "用于软件翻译",
                        tooltip="将该模型设为「文本翻译」与「视频配字幕」功能的默认本地 AI",
                        on_click=lambda _, target=mid: self._on_bind_global_ai_for_model(target),
                    )
                )
            row_actions.extend([
                ft.IconButton(
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    icon_size=16,
                    tooltip="打开文件所在位置",
                    on_click=lambda _, p=m["model_path"]: reveal_in_file_manager(p),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                    icon_size=16,
                    tooltip="移除模型",
                    on_click=lambda _, target=mid: self._on_delete_model(target),
                ),
            ])

            cards.append(
                SurfaceContainer(
                    surface_role="card",
                    content=ft.Row(
                        controls=[
                            ft.Column(
                                controls=[
                                    ft.Row([ft.Text(clean_name, size=14, weight=ft.FontWeight.W_600), *badges], spacing=6, wrap=True),
                                    ft.Text(sub_txt, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=3,
                                expand=True,
                            ),
                            *row_actions,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.PRIMARY if is_running else ft.Colors.OUTLINE_VARIANT),
                    border_radius=8,
                    padding=12,
                )
            )

        self.installed_empty_box.visible = False
        self.installed_list_col.controls = cards
        self.installed_list_col.visible = True

    def _on_repair_incomplete_shards(self, model_record: dict[str, Any]) -> None:
        rid = str(model_record.get("repo_id") or "").strip()
        quant = str(model_record.get("quant") or "").strip()
        src = str(model_record.get("source") or "modelscope")
        cap = str(model_record.get("capability") or "chat")
        if not rid or "/" not in rid:
            self._toast("本地手动导入的分卷模型请将全部 -0000X-of-0000N.gguf 分卷放入同一文件夹", error=True)
            return
        self._toast("正在查询仓库缺失分卷信息并准备续传…")
        owner_svc = self.gguf_service

        def _worker() -> None:
            try:
                detail = owner_svc.inspect_repo_variants(rid, source=src)
                variants = list(detail.get("variants") or [])
                chosen = next((v for v in variants if str(v.get("quant") or "").upper() == quant.upper()), None)
                if chosen is None and variants:
                    chosen = variants[0]
                if chosen is None:
                    raise RuntimeError("未找到对应的远程分卷信息")
                if self.gguf_service is not owner_svc:
                    return
                owner_svc.start_variant_download(
                    rid,
                    chosen,
                    source=str(detail.get("source") or src),
                    capability=str(detail.get("capability") or cap),
                )

                def _apply_ok() -> None:
                    if self.gguf_service is not owner_svc:
                        return
                    self._refresh_top_status()
                    self._render_installed_list()
                    self._toast("已开始下载缺失分卷（已有主文件已自动跳过，可在上方「下载任务」查看进度）")
                    self._safe_update()

                self._run_on_ui(_apply_ok)
            except Exception as exc:
                self._toast(f"补全分卷失败：{exc}", error=True)

        threading.Thread(target=_worker, daemon=True, name="gguf-repair-shards").start()

    def _on_pause_download(self, model_id: str) -> None:
        self.gguf_service.pause_download(model_id)
        self._refresh_top_status()
        self._render_installed_list()
        self._safe_update()

    def _on_resume_download(self, model_id: str) -> None:
        self.gguf_service.resume_download(model_id)
        self._refresh_top_status()
        self._render_installed_list()
        self._safe_update()

    def _on_discard_download(self, model_id: str) -> None:
        if self.gguf_service.discard_download(model_id):
            self._refresh_top_status()
            self._render_installed_list()
            self._toast("已取消下载任务并清理临时分片缓存")
            self._safe_update()

    def _on_delete_model(self, model_id: str) -> None:
        if (self._is_generating or self._is_loading_model) and self._selected_model_id == model_id:
            self._toast("当前模型正在使用，暂时无法移除")
            return
        gen_q = getattr(self, "gen_queue", None)
        if gen_q is not None and any(
            t.state in ("queued", "running") and t.model_id == model_id
            for t in gen_q.list_tasks()
        ):
            self._toast("后台任务队列中有正在排队或运行的任务使用该模型，请先取消相关任务后再移除", error=True)
            return
        active_id = (self.engine_service.loaded_model or {}).get("id", "")
        try:
            self.gguf_service.delete_installed_model(model_id, active_model_id=active_id)
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._render_installed_list()
            self._toast("已移除该模型")
            self._safe_update()
        except Exception as exc:
            self._toast(str(exc), error=True)

    async def _on_import_local_gguf(self, e=None) -> None:
        files = await pick_files(
            self._saved_page,
            dialog_title="选择本地模型文件",
            allowed_extensions=["gguf"],
            allow_multiple=True,
        )
        if not files:
            return
        added = 0
        last_id = ""
        for f in files:
            fp = getattr(f, "path", None)
            if not fp or "mmproj" in Path(fp).name.lower():
                continue
            try:
                rec = self.gguf_service.import_local_gguf(Path(fp))
                last_id = rec["id"]
                added += 1
            except Exception as exc:
                self._toast(f"添加失败: {exc}", error=True)
        if added > 0:
            self._selected_model_id = last_id
            self.config_service.set_config_value("local_ai_selected_model_id", last_id)
            self._refresh_installed_dropdown()
            self._sync_composer_for_capability()
            self._render_installed_list()
            self._render_current_conversation()
            self._toast(f"已添加 {added} 款本地模型")
            self._safe_update()

    def _on_check_model_updates(self, e=None) -> None:
        self._toast("正在检查模型更新…")
        owner_svc = self.gguf_service

        def _worker() -> None:
            cnt = owner_svc.check_installed_updates()

            def _apply() -> None:
                if self.gguf_service is not owner_svc:
                    return
                self._render_installed_list()
                if cnt > 0:
                    self._toast(f"发现 {cnt} 款模型有可用更新")
                else:
                    self._toast("当前所有模型均为最新版本")
                self._safe_update()

            self._run_on_ui(_apply)

        threading.Thread(target=_worker, daemon=True, name="gguf-upd-check").start()
