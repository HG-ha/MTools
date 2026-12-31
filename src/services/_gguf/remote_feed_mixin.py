# -*- coding: utf-8 -*-
"""官方实时 GGUF 模型市场同步与仓库量化变体树解析 Mixin。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlparse
from ._compat import httpx, resolve_external_diffusion_companions
from .catalog import (
    TRUSTED_GGUF_ORGS,
    OFFICIAL_SEED_REPOS,
    _SHARD_RE,
    _SPECIFIC_MODAL_CAPABILITIES,
    _normalize_tags,
    infer_repo_capability,
    extract_quant_label,
    _extract_video_subvariant,
    _is_audio_vae_name,
    _is_ple_or_ngram_gguf,
    _is_auxiliary_gguf,
    _is_auxiliary_repo,
    _is_visual_vae_name,
)
from .modality_policy import resolve_model_io_modalities, resolve_model_reference_policy
from .hardware import evaluate_model_fit_detail


_CATEGORY_LIVE_QUERIES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "all": (("GGUF", "VL GGUF", "Z-Image GGUF"), ("GGUF",)),
    "chat": (("GGUF", "Qwen GGUF", "DeepSeek GGUF"), ("GGUF", "Instruct")),
    "vision": (("VL GGUF", "Vision GGUF", "OCR GGUF"), ("VL", "OCR")),
    "image_gen": (("FLUX GGUF", "Z-Image GGUF", "Qwen-Image GGUF", "Stable-Diffusion GGUF"), ("FLUX", "Z-Image", "SDXL")),
    "video_gen": (("Wan2.1 GGUF", "Wan2.2 GGUF", "LTX-Video GGUF", "HunyuanVideo GGUF"), ("Wan", "LTX-Video", "HunyuanVideo")),
    "tts": (("TTS GGUF", "Qwen3-TTS GGUF", "Kokoro GGUF", "Orpheus GGUF"), ("TTS", "Kokoro", "Orpheus")),
    "music_gen": (("Music GGUF", "ACE-Music GGUF", "YuE GGUF"), ("Music", "ACE-Step", "YuE")),
    "svg": (("SVG GGUF", "Unlimited-SVG GGUF"), ("SVG",)),
}

_DIRECT_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?', re.IGNORECASE)
_ALLOWED_HF_HOSTS = frozenset({
    "huggingface.co",
    "www.huggingface.co",
    "hf-mirror.com",
    "www.hf-mirror.com",
})


def _is_valid_repo_id(repo_id: str) -> bool:
    rid = str(repo_id or "").strip()
    if not _DIRECT_REPO_ID_RE.match(rid):
        return False
    org, name = rid.split("/", 1)
    return not any(seg in (".", "..") or ".." in seg for seg in (org, name))


def _parse_remote_timestamp(raw: Any) -> int:
    """将 ModelScope 秒/毫秒时间戳或 HuggingFace ISO-8601 时间统一解析为 Unix 秒级时间戳。"""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val > 1e12:
            val /= 1000.0
        return int(val) if val > 946684800 else 0
    s = str(raw).strip()
    if not s:
        return 0
    if s.isdigit():
        val = float(s)
        if val > 1e12:
            val /= 1000.0
        return int(val) if val > 946684800 else 0
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        ts = dt.timestamp()
        return int(ts) if ts > 946684800 else 0
    except Exception:
        return 0


def _extract_direct_repo_spec(raw_query: str, *, extra_hf_hosts: Optional[set[str]] = None) -> Optional[tuple[str, str]]:
    """识别用户直接粘贴的 org/repo 或 ModelScope / HuggingFace / 镜像站仓库链接。"""
    q = (raw_query or "").strip()
    if not q or " " in q:
        return None
    if q.startswith(("http://", "https://")):
        try:
            parsed = urlparse(q)
            host = (parsed.hostname or "").lower().rstrip(".")
            parts = [p for p in (parsed.path or "").split("/") if p]
            if host == "modelscope.cn" or host.endswith(".modelscope.cn"):
                if len(parts) >= 3 and parts[0].lower() == "models":
                    cand = f"{parts[1]}/{parts[2]}"
                    if _is_valid_repo_id(cand):
                        return cand, "modelscope"
                return None
            allowed_hf = _ALLOWED_HF_HOSTS | ({h.lower().rstrip(".") for h in extra_hf_hosts} if extra_hf_hosts else set())
            if (
                host in allowed_hf
                or host.endswith(".huggingface.co")
                or host.endswith(".hf-mirror.com")
            ):
                if len(parts) >= 2 and parts[0].lower() not in ("models", "datasets", "spaces", "docs", "api"):
                    cand = f"{parts[0]}/{parts[1]}"
                    if _is_valid_repo_id(cand):
                        return cand, "huggingface"
        except Exception:
            return None
        return None
    clean = q.strip("/")
    if _is_valid_repo_id(clean):
        return clean, "modelscope"
    return None


class GgufRemoteFeedMixin:
    """ModelScope 与 HuggingFace 官方实时 GGUF 模型流与文件树探测。"""

    def _query_modelscope_gguf(
        self,
        keyword: str,
        *,
        page_size: int = 24,
        sort_by: str = "Default",
        page_number: int = 1,
    ) -> list[dict[str, Any]]:
        r = httpx.put(
            "https://www.modelscope.cn/api/v1/dolphin/models",
            json={
                "PageSize": page_size,
                "PageNumber": max(1, int(page_number)),
                "SortBy": sort_by,
                "SingleCriterion": [],
                "Name": keyword,
            },
            timeout=7.0,
            headers={"User-Agent": "MTools-Desktop"},
        )
        r.raise_for_status()
        payload = r.json()
        if not isinstance(payload, dict) or payload.get("Success") is False:
            msg = str(payload.get("Message") or "ModelScope 返回失败") if isinstance(payload, dict) else "ModelScope 响应格式异常"
            raise RuntimeError(msg)
        data = payload.get("Data")
        if not isinstance(data, dict) or not data:
            return []
        models = (data.get("Model") or {}).get("Models", []) or []
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(models):
            org = str(m.get("Path") or "").strip()
            name = str(m.get("Name") or "").strip()
            if not org or not name:
                continue
            repo_id = f"{org}/{name}"
            if _is_auxiliary_repo(repo_id):
                continue
            if "gguf" not in repo_id.lower() and "gguf" not in keyword.lower():
                continue
            dl = int(m.get("Downloads") or 0)
            if (
                sort_by != "GmtModified"
                and dl < 5
                and org.lower() not in TRUSTED_GGUF_ORGS
                and keyword.upper() == "GGUF"
            ):
                continue
            if sort_by == "GmtModified" and "gguf" not in repo_id.lower() and dl < 10 and org.lower() not in TRUSTED_GGUF_ORGS:
                continue
            updated_ts = _parse_remote_timestamp(
                m.get("LastUpdatedTime") or m.get("GmtModified") or m.get("CreatedTime")
            )
            desc = str(m.get("ChineseName") or m.get("Description") or "").strip()
            ms_tags = _normalize_tags([*(m.get("Tags") or []), *(m.get("Tasks") or []), m.get("Task")])
            out.append({
                "repo_id": repo_id,
                "source": "modelscope",
                "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                "org": org,
                "capability": infer_repo_capability(repo_id, ms_tags),
                "tags": ms_tags,
                "downloads": dl,
                "likes": int(m.get("Stars") or 0),
                "updated_ts": updated_ts,
                "_best_rank": idx + (max(1, int(page_number)) - 1) * page_size,
                "_live_hit": True,
                "summary": desc[:90] if desc else "支持离线本地运行的社区模型",
            })
        return out

    def get_hf_mirror_url(self) -> str:
        """读取用户配置的国内 HuggingFace 镜像站地址（支持软件配置与系统 HF_ENDPOINT 环境变量）。"""
        cfg_val = ""
        if self.config_service is not None:
            try:
                cfg_val = str(self.config_service.get_config_value("local_ai_hf_mirror", "") or "").strip()
            except Exception:
                cfg_val = ""
        env_val = str(os.environ.get("HF_ENDPOINT") or "").strip()
        chosen = (cfg_val or env_val or "https://hf-mirror.com").strip().rstrip("/")
        if not chosen:
            return "https://hf-mirror.com"
        if "://" in chosen:
            parsed = urlparse(chosen)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                return "https://hf-mirror.com"
            return chosen
        chosen = f"https://{chosen}"
        parsed = urlparse(chosen)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return "https://hf-mirror.com"
        return chosen

    def _get_hf_hosts(self) -> list[str]:
        mirror = self.get_hf_mirror_url()
        hosts: list[str] = []
        for h in (mirror, "https://hf-mirror.com", "https://huggingface.co"):
            clean = h.rstrip("/")
            if clean and clean not in hosts:
                hosts.append(clean)
        return hosts

    def _query_huggingface_gguf(
        self,
        keyword: str,
        *,
        limit: int = 20,
        sort: str = "trendingScore",
        page: int = 1,
    ) -> list[dict[str, Any]]:
        per_page = max(1, min(80, int(limit)))
        target_page = max(1, int(page))
        base_params: dict[str, Any] = {
            "filter": "gguf",
            "sort": sort,
            "direction": "-1",
            "limit": str(per_page),
        }
        if keyword and keyword.upper() != "GGUF":
            base_params["search"] = keyword

        def _parse_hf_rows(raw_list: Any, rank_offset: int) -> list[dict[str, Any]]:
            if not isinstance(raw_list, list):
                return []
            rows: list[dict[str, Any]] = []
            for idx, m in enumerate(raw_list):
                if not isinstance(m, dict):
                    continue
                repo_id = str(m.get("id") or "").strip()
                if "/" not in repo_id or _is_auxiliary_repo(repo_id):
                    continue
                org, name = repo_id.split("/", 1)
                dl = int(m.get("downloads") or 0)
                if sort == "lastModified" and "gguf" not in repo_id.lower() and dl < 10 and org.lower() not in TRUSTED_GGUF_ORGS:
                    continue
                tags = _normalize_tags([*(m.get("tags") or []), m.get("pipeline_tag")])
                updated_ts = _parse_remote_timestamp(m.get("lastModified") or m.get("createdAt"))
                t_score = float(m.get("trendingScore") or 0.0)
                rows.append({
                    "repo_id": repo_id,
                    "source": "huggingface",
                    "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                    "org": org,
                    "capability": infer_repo_capability(repo_id, tags),
                    "tags": tags,
                    "downloads": dl,
                    "likes": int(m.get("likes") or 0),
                    "trending_score": t_score,
                    "updated_ts": updated_ts,
                    "_best_rank": rank_offset + idx,
                    "_live_hit": True,
                    "summary": "支持离线本地运行的社区热门模型",
                })
            return rows

        for host in self._get_hf_hosts():
            try:
                host_name = (urlparse(host).hostname or "").lower()
                next_url: Optional[str] = f"{host}/api/models"
                req_params: Optional[dict[str, Any]] = dict(base_params)
                cur_rows: list[dict[str, Any]] = []
                used_cursor = False
                for p_idx in range(1, target_page + 1):
                    if not next_url:
                        cur_rows = []
                        break
                    r = httpx.get(
                        next_url,
                        params=req_params,
                        timeout=5.5,
                        follow_redirects=True,
                        headers={"User-Agent": "MTools-Desktop"},
                    )
                    if r.status_code != 200:
                        cur_rows = []
                        break
                    payload = r.json()
                    if not isinstance(payload, list):
                        cur_rows = []
                        break
                    if p_idx == target_page:
                        cur_rows = _parse_hf_rows(payload, (target_page - 1) * per_page)
                        break
                    headers = getattr(r, "headers", None) or {}
                    link_hdr = str(headers.get("link") or headers.get("Link") or "")
                    m_next = _NEXT_LINK_RE.search(link_hdr)
                    if m_next:
                        cand_next = m_next.group(1).strip()
                        p_next = urlparse(cand_next)
                        if p_next.scheme.lower() in ("http", "https") and (p_next.hostname or "").lower() == host_name:
                            next_url = cand_next
                            req_params = None
                            used_cursor = True
                            continue
                    # 镜像未返回 Link: rel="next" 游标时，改用上限 80 的扩大抓取并按页切片，避免第 2 页重复第 1 页
                    if not used_cursor:
                        start = (target_page - 1) * per_page
                        if start >= 80:
                            cur_rows = []
                            break
                        slice_params = dict(base_params)
                        slice_params["limit"] = str(min(80, target_page * per_page))
                        r_slice = httpx.get(
                            f"{host}/api/models",
                            params=slice_params,
                            timeout=5.5,
                            follow_redirects=True,
                            headers={"User-Agent": "MTools-Desktop"},
                        )
                        if r_slice.status_code == 200:
                            all_slice = r_slice.json()
                            if isinstance(all_slice, list):
                                cur_rows = _parse_hf_rows(all_slice[start : start + per_page], start)
                        break
                if cur_rows:
                    return cur_rows
            except Exception:
                continue
        return []

    def _probe_direct_repo_entry(self, repo_id: str, preferred_source: str) -> Optional[dict[str, Any]]:
        """当用户直接输入 org/repo 或仓库 URL 时，精准探测双源仓库元信息并生成置顶模型条目。"""
        if not _is_valid_repo_id(repo_id):
            return None
        org, name = repo_id.split("/", 1)
        seed_by_key = {s["repo_id"].lower(): s for s in OFFICIAL_SEED_REPOS}
        seed_match = seed_by_key.get(repo_id.lower())
        sources = ["modelscope", "huggingface"] if preferred_source == "modelscope" else ["huggingface", "modelscope"]

        for src in sources:
            if src == "modelscope":
                try:
                    r = httpx.get(
                        f"https://www.modelscope.cn/api/v1/models/{repo_id}",
                        timeout=5.5,
                        follow_redirects=True,
                        headers={"User-Agent": "MTools-Desktop"},
                    )
                    if r.status_code == 200:
                        payload = r.json()
                        if (
                            isinstance(payload, dict)
                            and payload.get("Success") is not False
                            and isinstance(payload.get("Data"), dict)
                            and payload.get("Data")
                        ):
                            d = payload["Data"]
                            real_org = str(d.get("Path") or org).strip()
                            real_name = str(d.get("Name") or name).strip()
                            real_id = f"{real_org}/{real_name}"
                            tags = _normalize_tags([*(d.get("Tags") or []), *(d.get("Tasks") or []), d.get("Task")])
                            desc = str(d.get("ChineseName") or d.get("Description") or "").strip()
                            return {
                                "repo_id": real_id,
                                "source": "modelscope",
                                "title": (seed_match or {}).get("title") or re.sub(r"[-_]?gguf$", "", real_name, flags=re.IGNORECASE) or real_name,
                                "org": real_org,
                                "capability": (seed_match or {}).get("capability") or infer_repo_capability(real_id, tags),
                                "tags": tags,
                                "downloads": int(d.get("Downloads") or (seed_match or {}).get("downloads") or 0),
                                "updated_ts": _parse_remote_timestamp(d.get("LastUpdatedTime") or d.get("GmtModified")),
                                "_best_rank": 0,
                                "_live_hit": True,
                                "_direct_hit": True,
                                "summary": (seed_match or {}).get("summary") or (desc[:90] if desc else "精准匹配的远程模型仓库"),
                            }
                except Exception:
                    pass
            else:
                for host in self._get_hf_hosts():
                    try:
                        r = httpx.get(
                            f"{host}/api/models/{repo_id}",
                            timeout=5.5,
                            follow_redirects=True,
                            headers={"User-Agent": "MTools-Desktop"},
                        )
                        if r.status_code == 200:
                            m = r.json()
                            real_id = str(m.get("id") or repo_id).strip()
                            real_org, real_name = real_id.split("/", 1) if "/" in real_id else (org, name)
                            tags = _normalize_tags([*(m.get("tags") or []), m.get("pipeline_tag")])
                            return {
                                "repo_id": real_id,
                                "source": "huggingface",
                                "title": (seed_match or {}).get("title") or re.sub(r"[-_]?gguf$", "", real_name, flags=re.IGNORECASE) or real_name,
                                "org": real_org,
                                "capability": (seed_match or {}).get("capability") or infer_repo_capability(real_id, tags),
                                "tags": tags,
                                "downloads": int(m.get("downloads") or (seed_match or {}).get("downloads") or 0),
                                "likes": int(m.get("likes") or 0),
                                "trending_score": float(m.get("trendingScore") or 0.0),
                                "updated_ts": _parse_remote_timestamp(m.get("lastModified") or m.get("createdAt")),
                                "_best_rank": 0,
                                "_live_hit": True,
                                "_direct_hit": True,
                                "summary": (seed_match or {}).get("summary") or "精准匹配的 HuggingFace 模型仓库",
                            }
                    except Exception:
                        continue
        if seed_match is not None:
            return {**seed_match, "_best_rank": 0, "_live_hit": True, "_direct_hit": True}
        return None

    def fetch_official_feed(
        self,
        *,
        category: str = "all",
        query: str = "",
        force_refresh: bool = False,
        sort_by: str = "trending",
        page: int = 1,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        q = (query or "").strip()
        norm_cat = (category or "all").strip() or "all"
        norm_sort = sort_by if sort_by in ("trending", "latest", "downloads", "curated") else "trending"
        cur_page = max(1, int(page))
        max_items = max(12, int(limit))
        seed_map = {s["repo_id"].lower(): s for s in OFFICIAL_SEED_REPOS}
        seed_keys = set(seed_map.keys())

        def _attach_fit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            hw = self.hardware_info()
            for it in rows:
                rid_low = it["repo_id"].lower()
                seed_ref = seed_map.get(rid_low)
                if seed_ref is not None:
                    if not it.get("rec_bytes") and seed_ref.get("rec_bytes"):
                        it["rec_bytes"] = int(seed_ref["rec_bytes"])
                    if seed_ref.get("summary") and (
                        not it.get("summary")
                        or str(it.get("summary", "")).startswith("支持离线本地运行的")
                    ):
                        it["summary"] = seed_ref["summary"]
                    if seed_ref.get("title"):
                        it["title"] = seed_ref["title"]
                    it["is_curated_seed"] = True
                c_meta = self.get_cached_repo_meta(it["repo_id"])
                no_vars = bool(c_meta.get("no_variants")) if c_meta else False
                if no_vars:
                    sz = 0
                    res_sz = 0
                elif c_meta is not None or rid_low in seed_keys:
                    sz = int(it.get("rec_bytes") or 0) or self.get_cached_repo_size(it["repo_id"])
                    res_sz = int(c_meta.get("resident_bytes") or 0) if c_meta else 0
                else:
                    sz = int(it.get("rec_bytes") or 0)
                    res_sz = 0
                it["rec_bytes"] = sz
                it["resident_bytes"] = res_sz if res_sz > 0 else sz
                it["no_variants"] = no_vars
                item_tags = _normalize_tags(it.get("tags"))
                inferred_fresh = infer_repo_capability(it["repo_id"], item_tags)
                if it.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and inferred_fresh in _SPECIFIC_MODAL_CAPABILITIES:
                    it["capability"] = inferred_fresh
                if c_meta:
                    cached_cap = str(c_meta.get("capability") or "")
                    cur_cap = str(it.get("capability") or "chat")
                    if cur_cap in _SPECIFIC_MODAL_CAPABILITIES:
                        if cached_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            it["capability"] = cached_cap
                    elif cached_cap:
                        it["capability"] = cached_cap
                fit = evaluate_model_fit_detail(
                    it["resident_bytes"],
                    hw,
                    capability=str(it.get("capability") or "chat"),
                )
                it["fit_tone"] = "neutral" if no_vars else fit["tone"]
                it["fit_label"] = "不可独立运行" if no_vars else fit["label"]
                if c_meta:
                    cached_cap = str(c_meta.get("capability") or "")
                    it["has_mmproj"] = bool(c_meta.get("has_mmproj"))
                    if it["capability"] != cached_cap:
                        it["io_modalities"] = resolve_model_io_modalities({**it, "_size_probed": True})
                    else:
                        it["io_modalities"] = c_meta.get("io_modalities") or resolve_model_io_modalities(it)
                    it["_size_probed"] = (sz > 0) or no_vars
                else:
                    if rid_low not in seed_keys and it.get("capability") == "vision":
                        it["capability"] = infer_repo_capability(it["repo_id"], item_tags)
                    it["io_modalities"] = resolve_model_io_modalities(it)
            return rows

        cache_bucket_key = f"{norm_cat}:{norm_sort}"
        # 无搜索词且在首页时，使用 30 分钟内的按分类+排序维度独立缓存，兼顾实时性与切页流畅度
        if not q and cur_page == 1 and not force_refresh and self.feed_cache_file.is_file():
            try:
                cached = json.loads(self.feed_cache_file.read_text(encoding="utf-8"))
                if int(cached.get("schema_v") or 0) >= 4:
                    bucket = (cached.get("feeds") or {}).get(cache_bucket_key) or {}
                    if time.time() - float(bucket.get("ts") or 0) < 1800 and bucket.get("items"):
                        items = _attach_fit(list(bucket["items"]))
                        if norm_cat != "all":
                            items = [x for x in items if x.get("capability") == norm_cat]
                        return items[:max_items]
            except Exception:
                pass

        def _invoke_ms(kw: str, *, page_size: int = 24, ms_sort: str = "Default", ms_page: int = 1) -> list[dict[str, Any]]:
            try:
                if ms_sort == "Default" and ms_page == 1:
                    return self._query_modelscope_gguf(kw, page_size=page_size)
                try:
                    return self._query_modelscope_gguf(
                        kw,
                        page_size=page_size,
                        sort_by=ms_sort,
                        page_number=ms_page,
                    )
                except TypeError:
                    return self._query_modelscope_gguf(kw, page_size=page_size)
            except Exception:
                return []

        def _invoke_hf(kw: str, *, hf_limit: int = 24, hf_sort: str = "trendingScore", hf_page: int = 1) -> list[dict[str, Any]]:
            try:
                if hf_sort == "trendingScore" and hf_page == 1:
                    return self._query_huggingface_gguf(kw, limit=hf_limit)
                try:
                    return self._query_huggingface_gguf(kw, limit=hf_limit, sort=hf_sort, page=hf_page)
                except TypeError:
                    try:
                        return self._query_huggingface_gguf(kw, limit=hf_limit, sort=hf_sort)
                    except TypeError:
                        return self._query_huggingface_gguf(kw, limit=hf_limit)
            except Exception:
                return []

        merged_by_key: dict[str, dict[str, Any]] = {}

        def _add_many(rows: list[dict[str, Any]], *, prefer: bool = False) -> None:
            for it in rows:
                norm_key = it["repo_id"].lower()
                existing = merged_by_key.get(norm_key)
                if existing is None:
                    merged_by_key[norm_key] = dict(it)
                    continue

                merged_tags = _normalize_tags([*(existing.get("tags") or []), *(it.get("tags") or [])])
                best_dl = max(int(existing.get("downloads") or 0), int(it.get("downloads") or 0))
                best_ts = max(int(existing.get("updated_ts") or 0), int(it.get("updated_ts") or 0))
                best_trend = max(float(existing.get("trending_score") or 0.0), float(it.get("trending_score") or 0.0))
                best_likes = max(int(existing.get("likes") or 0), int(it.get("likes") or 0))
                best_rank = min(
                    int(existing.get("_best_rank") if existing.get("_best_rank") is not None else 999),
                    int(it.get("_best_rank") if it.get("_best_rank") is not None else 999),
                )
                is_live = bool(existing.get("_live_hit") or it.get("_live_hit"))
                is_direct = bool(existing.get("_direct_hit") or it.get("_direct_hit"))

                if prefer:
                    merged = dict(it)
                    if existing.get("rec_bytes") and not merged.get("rec_bytes"):
                        merged["rec_bytes"] = existing["rec_bytes"]
                    if norm_key in seed_keys:
                        seed_ref = seed_map[norm_key]
                        merged["title"] = seed_ref["title"]
                        merged["summary"] = seed_ref["summary"]
                        merged["capability"] = seed_ref["capability"]
                    elif (
                        existing.get("capability") in _SPECIFIC_MODAL_CAPABILITIES
                        and merged.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES
                    ):
                        merged["capability"] = existing["capability"]
                    merged["tags"] = merged_tags
                    if merged.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and norm_key not in seed_keys:
                        re_cap = infer_repo_capability(merged["repo_id"], merged_tags)
                        if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            merged["capability"] = re_cap
                    merged["downloads"] = best_dl
                    merged["updated_ts"] = best_ts
                    merged["trending_score"] = best_trend
                    merged["likes"] = best_likes
                    merged["_best_rank"] = best_rank
                    merged["_live_hit"] = is_live
                    merged["_direct_hit"] = is_direct
                    merged_by_key[norm_key] = merged
                else:
                    existing["tags"] = merged_tags
                    existing["downloads"] = best_dl
                    existing["updated_ts"] = best_ts
                    existing["trending_score"] = best_trend
                    existing["likes"] = best_likes
                    existing["_best_rank"] = best_rank
                    existing["_live_hit"] = is_live
                    existing["_direct_hit"] = is_direct
                    if existing.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and norm_key not in seed_keys:
                        if it.get("capability") in _SPECIFIC_MODAL_CAPABILITIES:
                            existing["capability"] = it["capability"]
                        else:
                            re_cap = infer_repo_capability(existing["repo_id"], merged_tags)
                            if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                                existing["capability"] = re_cap

        ms_sort_param = {
            "trending": "Default",
            "latest": "GmtModified",
            "downloads": "DownloadsCount",
            "curated": "Default",
        }[norm_sort]
        hf_sort_param = {
            "trending": "trendingScore",
            "latest": "lastModified",
            "downloads": "downloads",
            "curated": "trendingScore",
        }[norm_sort]
        hf_fetch_limit = min(80, max(26, max_items if cur_page == 1 else 26))
        mirror_host = (urlparse(self.get_hf_mirror_url()).hostname or "").lower()
        extra_hf_hosts = {mirror_host} if mirror_host else None
        direct_spec = _extract_direct_repo_spec(q, extra_hf_hosts=extra_hf_hosts) if q else None
        if q:
            ql = q.lower()
            intent_aliases = {
                "千问": "Qwen",
                "通义": "Qwen",
                "深度求索": "DeepSeek",
                "识图": "VL OCR",
                "看图": "VL Vision",
                "表格": "OCR VL",
                "公式": "OCR VL",
                "绘画": "FLUX SD-Turbo Z-Image",
                "生图": "FLUX SD-Turbo Z-Image",
                "画图": "FLUX SD-Turbo Z-Image",
                "视频": "Wan2.1 LTX-Video",
                "生视频": "Wan2.1 LTX-Video",
                "语音": "Qwen3-TTS chatterbox Kokoro",
                "配音": "Qwen3-TTS chatterbox Kokoro",
                "克隆": "Qwen3-TTS chatterbox VoxCPM2",
                "声音": "Qwen3-TTS chatterbox VoxCPM2",
                "音乐": "ACE-Music MiniMax-Music YuE2",
                "写歌": "ACE-Music MiniMax-Music YuE2",
                "编曲": "ACE-Music MiniMax-Music YuE2",
                "翻译": "Translate Qwen",
                "编程": "Coder",
                "代码": "Coder",
                "图标": "SVG",
                "矢量": "SVG",
            }
            search_term = direct_spec[0].split("/")[-1] if direct_spec else q
            expanded_kw = next((eng for zh, eng in intent_aliases.items() if zh in ql), search_term)
            seed_hits = [
                {**s, "_live_hit": False, "_best_rank": 50}
                for s in OFFICIAL_SEED_REPOS
                if ql in s["repo_id"].lower()
                or ql in s.get("title", "").lower()
                or ql in s.get("summary", "").lower()
                or (direct_spec and s["repo_id"].lower() == direct_spec[0].lower())
            ]
            _add_many(seed_hits)

            tasks: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = []
            if direct_spec is not None:
                d_repo, d_src = direct_spec
                tasks.append((
                    "direct",
                    lambda dr=d_repo, ds=d_src: [x for x in [self._probe_direct_repo_entry(dr, ds)] if x is not None],
                ))
            kw_cands: list[str] = [search_term]
            if expanded_kw != search_term:
                for tok in expanded_kw.split():
                    if tok and tok not in kw_cands:
                        kw_cands.append(tok)
            kw_cands = kw_cands[:4]
            for kw_cand in kw_cands:
                ms_q = kw_cand if "gguf" in kw_cand.lower() else f"{kw_cand} GGUF"
                tasks.append(("ms", lambda mq=ms_q: _invoke_ms(mq, page_size=28, ms_sort=ms_sort_param, ms_page=cur_page)))
                tasks.append(("hf", lambda hq=kw_cand: _invoke_hf(hq, hf_limit=hf_fetch_limit, hf_sort=hf_sort_param, hf_page=cur_page)))

            with ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks)))) as pool:
                futs = [(kind, pool.submit(fn)) for kind, fn in tasks]
                for kind, fut in futs:
                    rows = fut.result()
                    if rows:
                        _add_many(rows, prefer=(kind in ("ms", "direct")))
        else:
            ms_kws, hf_kws = _CATEGORY_LIVE_QUERIES.get(norm_cat, _CATEGORY_LIVE_QUERIES["all"])
            tasks = []
            for ms_kw in ms_kws:
                tasks.append(("ms", lambda mq=ms_kw: _invoke_ms(mq, page_size=24, ms_sort=ms_sort_param, ms_page=cur_page)))
                if norm_sort == "trending" and ms_kw == ms_kws[0]:
                    # 实时热榜同时混入魔搭社区最新活跃更新流，确保近期新发热门模型第一时间浮出首屏
                    tasks.append(("ms", lambda mq=ms_kw: _invoke_ms(mq, page_size=18, ms_sort="GmtModified", ms_page=cur_page)))
            for hf_kw in hf_kws:
                tasks.append(("hf", lambda hq=hf_kw: _invoke_hf(hq, hf_limit=hf_fetch_limit, hf_sort=hf_sort_param, hf_page=cur_page)))

            live_total = 0
            with ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks)))) as pool:
                futs = [(kind, pool.submit(fn)) for kind, fn in tasks]
                for kind, fut in futs:
                    rows = fut.result()
                    if rows:
                        live_total += len(rows)
                        _add_many(rows, prefer=(kind == "ms"))

            # 官方精选模式或完全离线兜底时注入校准种子；动态模式下仅作为低优先级尾部补充，绝不霸占首屏
            if norm_sort == "curated" or live_total == 0 or cur_page == 1:
                matching_seeds = [
                    {**s, "_live_hit": False, "_best_rank": 90 + idx}
                    for idx, s in enumerate(OFFICIAL_SEED_REPOS)
                    if norm_cat == "all" or s.get("capability") == norm_cat
                ]
                _add_many(matching_seeds, prefer=False)

        all_items = _attach_fit(list(merged_by_key.values()))
        if norm_cat != "all":
            all_items = [
                x for x in all_items
                if x.get("capability") == norm_cat or x.get("_direct_hit")
            ]

        now_ts = time.time()
        ql_low = (direct_spec[0].lower() if direct_spec else q.lower())

        def _trending_heat(x: dict[str, Any]) -> float:
            t_score = max(0.0, float(x.get("trending_score") or 0.0))
            hf_heat = min(180.0, math.sqrt(t_score) * 5.2)
            rank_val = float(x.get("_best_rank") if x.get("_best_rank") is not None else 80)
            rank_heat = max(0.0, 115.0 - rank_val * 3.0)
            upd = int(x.get("updated_ts") or 0)
            age_days = (now_ts - upd) / 86400.0 if upd > 0 else 9999.0
            if age_days <= 3:
                recency_heat = 58.0
            elif age_days <= 14:
                recency_heat = 38.0
            elif age_days <= 45:
                recency_heat = 20.0
            elif age_days <= 120:
                recency_heat = 8.0
            else:
                recency_heat = 0.0
            dl_heat = math.log10(max(1, int(x.get("downloads") or 0)) + 1) * 16.0
            org_bonus = 14.0 if str(x.get("org", "")).lower() in TRUSTED_GGUF_ORGS else 0.0
            seed_bonus = 8.0 if x["repo_id"].lower() in seed_keys else 0.0
            return hf_heat + rank_heat + recency_heat + dl_heat + org_bonus + seed_bonus

        def _exact_match_rank(x: dict[str, Any]) -> int:
            if not q:
                return 0
            if x.get("_direct_hit") or x["repo_id"].lower() == ql_low:
                return 3
            if ql_low in x["repo_id"].lower() or ql_low in x.get("title", "").lower():
                return 2
            if ql_low in x.get("summary", "").lower():
                return 1
            return 0

        if norm_sort == "latest":
            all_items.sort(
                key=lambda x: (
                    0 if x.get("no_variants") else 1,
                    _exact_match_rank(x),
                    1 if x.get("_live_hit") else 0,
                    0 if x.get("fit_tone") == "error" else 1,
                    int(x.get("updated_ts") or 0),
                    int(x.get("downloads") or 0),
                ),
                reverse=True,
            )
        elif norm_sort == "downloads":
            all_items.sort(
                key=lambda x: (
                    0 if x.get("no_variants") else 1,
                    _exact_match_rank(x),
                    0 if x.get("fit_tone") == "error" else 1,
                    int(x.get("downloads") or 0),
                    int(x.get("updated_ts") or 0),
                ),
                reverse=True,
            )
        elif norm_sort == "curated":
            all_items.sort(
                key=lambda x: (
                    0 if x.get("no_variants") else 1,
                    _exact_match_rank(x),
                    1 if (not q and x["repo_id"].lower() in seed_keys and x.get("fit_tone") == "ok") else 0,
                    1 if (not q and x["repo_id"].lower() in seed_keys) else 0,
                    0 if x.get("fit_tone") == "error" else 1,
                    1 if str(x.get("org", "")).lower() in TRUSTED_GGUF_ORGS else 0,
                    int(x.get("downloads") or 0),
                ),
                reverse=True,
            )
        else:
            # 默认「实时热榜」：以双源真实热度、近期更新活跃度与下载增速动态混排，不再将内置种子焊死在顶部
            all_items.sort(
                key=lambda x: (
                    0 if x.get("no_variants") else 1,
                    _exact_match_rank(x),
                    1 if (q or x.get("_live_hit")) else 0,
                    0 if x.get("fit_tone") == "error" else 1,
                    round(_trending_heat(x), 3),
                    int(x.get("downloads") or 0),
                ),
                reverse=True,
            )

        if not q and cur_page == 1 and all_items:
            try:
                clean_rows = [
                    {k: v for k, v in row.items() if not k.startswith("_") or k == "_live_hit"}
                    for row in all_items[:80]
                ]
                with self._lock:
                    cache_doc: dict[str, Any] = {"schema_v": 4, "feeds": {}}
                    if self.feed_cache_file.is_file():
                        try:
                            prev_doc = json.loads(self.feed_cache_file.read_text(encoding="utf-8"))
                            if int(prev_doc.get("schema_v") or 0) >= 4 and isinstance(prev_doc.get("feeds"), dict):
                                cache_doc["feeds"] = prev_doc["feeds"]
                        except Exception:
                            pass
                    cache_doc["feeds"][cache_bucket_key] = {
                        "ts": time.time(),
                        "items": clean_rows,
                    }
                    self.models_root.mkdir(parents=True, exist_ok=True)
                    tmp_feed = self.feed_cache_file.with_name(
                        f".{self.feed_cache_file.name}.{os.getpid()}.{threading.get_ident()}.tmp"
                    )
                    tmp_feed.write_text(
                        json.dumps(cache_doc, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    tmp_feed.replace(self.feed_cache_file)
            except Exception:
                pass

        return all_items[:max_items]

    def _probe_head_size(self, repo_id: str, rel_path: str, source: str) -> int:
        """当列表接口未返回 LFS 大小时，通过轻量 HEAD 请求补全真实字节数。"""
        for url in self._build_download_urls(repo_id, rel_path, source):
            try:
                r = httpx.head(url, timeout=4.0, follow_redirects=True, headers={"User-Agent": "MTools-Desktop"})
                cl = int(r.headers.get("x-linked-size") or r.headers.get("content-length") or 0)
                if cl > 4096:
                    return cl
            except Exception:
                continue
        return 0

    def _list_remote_repo_files(self, repo_id: str, source: str) -> tuple[str, list[dict[str, Any]]]:
        """返回 (实际可用 source, [{'path': ..., 'size': ..., 'sha256': ...}, ...])。"""
        if not _is_valid_repo_id(repo_id):
            raise ValueError(f"非法的仓库标识: {repo_id}")
        sources_order = ["modelscope", "huggingface"] if source == "modelscope" else ["huggingface", "modelscope"]
        last_err: Exception | None = None
        empty_src: Optional[str] = None
        saw_confirmed_empty = False
        all_sources_responded = True

        for src in sources_order:
            if src == "modelscope":
                try:
                    r = httpx.get(
                        f"https://www.modelscope.cn/api/v1/models/{repo_id}/repo/files?Recursive=true",
                        timeout=8.0,
                        follow_redirects=True,
                        headers={"User-Agent": "MTools-Desktop"},
                    )
                    if r.status_code == 200:
                        payload = r.json()
                        if (
                            isinstance(payload, dict)
                            and payload.get("Success") is not False
                            and isinstance(payload.get("Data"), dict)
                        ):
                            raw_files = payload["Data"].get("Files", []) or []
                            parsed = [
                                {
                                    "path": str(f["Path"]),
                                    "size": int(f.get("Size") or f.get("size") or 0),
                                    "sha256": str(f.get("Sha256") or ""),
                                }
                                for f in raw_files
                                if f.get("Type") != "tree" and str(f.get("Path", "")).lower().endswith(".gguf")
                            ]
                            if parsed:
                                return "modelscope", parsed
                            empty_src = empty_src or "modelscope"
                            if raw_files:
                                saw_confirmed_empty = True
                            continue
                    if r.status_code != 404:
                        all_sources_responded = False
                except Exception as exc:
                    all_sources_responded = False
                    last_err = exc
            else:
                hf_responded = False
                for host in self._get_hf_hosts():
                    try:
                        r = httpx.get(
                            f"{host}/api/models/{repo_id}/tree/main?recursive=true",
                            timeout=6.5,
                            follow_redirects=True,
                            headers={"User-Agent": "MTools-Desktop"},
                        )
                        if r.status_code == 200:
                            raw_tree = r.json()
                            if isinstance(raw_tree, list):
                                hf_responded = True
                                parsed = [
                                    {
                                        "path": str(f["path"]),
                                        "size": int((f.get("lfs") or {}).get("size") or f.get("size") or 0),
                                        "sha256": str((f.get("lfs") or {}).get("oid") or f.get("oid") or ""),
                                    }
                                    for f in raw_tree
                                    if isinstance(f, dict) and f.get("type") == "file" and str(f.get("path", "")).lower().endswith(".gguf")
                                ]
                                if parsed:
                                    return "huggingface", parsed
                                empty_src = empty_src or "huggingface"
                                if raw_tree:
                                    saw_confirmed_empty = True
                                break
                        elif r.status_code == 404:
                            hf_responded = True
                    except Exception as exc:
                        last_err = exc
                        continue
                if not hf_responded:
                    all_sources_responded = False

        if empty_src is not None and (saw_confirmed_empty or all_sources_responded):
            return empty_src, []

        mirror_used = self.get_hf_mirror_url()
        if source == "huggingface":
            raise RuntimeError(
                f"该模型仅托管于 HuggingFace（魔搭社区暂无同名同步），且当前无法连通国内镜像站 ({mirror_used}) 与 HuggingFace 官网。"
                "请检查网络连接/系统代理，或在「服务设置」中更换可用的 HuggingFace 镜像地址。"
            )
        raise RuntimeError(
            f"无法连接魔搭社区 (ModelScope) 与国内镜像站 ({mirror_used})，请检查本机网络连接或防火墙/代理设置后重试。（详情：{last_err or '未找到可用文件'}）"
        )

    def inspect_repo_variants(
        self,
        repo_id: str,
        *,
        source: str = "modelscope",
        tags: Optional[list[Any]] = None,
        hint_capability: str = "",
    ) -> dict[str, Any]:
        if not _is_valid_repo_id(repo_id):
            raise ValueError(f"非法的仓库标识: {repo_id}")
        resolved_source, gguf_files = self._list_remote_repo_files(repo_id, source)
        hw = self.hardware_info()
        inferred_cap = infer_repo_capability(repo_id, tags=tags)
        if inferred_cap not in _SPECIFIC_MODAL_CAPABILITIES and hint_capability in _SPECIFIC_MODAL_CAPABILITIES:
            inferred_cap = hint_capability

        def _prefer_non_old(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            fresh = [
                f for f in cands
                if not f["path"].replace("\\", "/").lower().startswith("old/")
                and "/old/" not in f["path"].replace("\\", "/").lower()
            ]
            return fresh if fresh else cands

        repo_low = repo_id.lower()
        repo_tokens = [tok for tok in re.split(r"[-_./\s]+", repo_low.split("/")[-1]) if len(tok) >= 3 and tok != "gguf"]

        def _aux_rank(f_item: dict[str, Any], *, prefer_fp32: bool = False) -> tuple[int, int]:
            pl = f_item["path"].lower()
            arch_hits = sum(1 for tok in repo_tokens if tok in pl)
            if prefer_fp32:
                prec = 3 if "fp32" in pl or "f32" in pl else (2 if ("fp16" in pl or "f16" in pl or "bf16" in pl) else (1 if "q8" in pl else 0))
            else:
                prec = 3 if ("fp16" in pl or "f16" in pl or "bf16" in pl) else (2 if "fp32" in pl or "f32" in pl else (1 if "q8" in pl else 0))
            return (arch_hits, prec)

        mmprojs = _prefer_non_old([f for f in gguf_files if "mmproj" in Path(f["path"]).name.lower()])
        best_mmproj: Optional[dict[str, Any]] = None
        if mmprojs:
            mmprojs.sort(
                key=lambda f: (
                    2 if ("f16" in f["path"].lower() or "fp16" in f["path"].lower() or "bf16" in f["path"].lower()) else
                    1 if "q8" in f["path"].lower() else 0
                ),
                reverse=True,
            )
            # 若存在更紧凑的 Q8_0 mmproj（如 Qwen3-TTS），优先选用体积更友好的版本
            q8_mms = [f for f in mmprojs if "q8" in f["path"].lower()]
            best_mmproj = q8_mms[0] if q8_mms else mmprojs[0]
            if int(best_mmproj.get("size") or 0) <= 2048:
                best_mmproj["size"] = self._probe_head_size(repo_id, best_mmproj["path"], resolved_source)

        best_vae: Optional[dict[str, Any]] = None
        best_audio_vae: Optional[dict[str, Any]] = None
        best_te: Optional[dict[str, Any]] = None
        best_llm_vis: Optional[dict[str, Any]] = None
        best_connectors: Optional[dict[str, Any]] = None
        best_clip_l: Optional[dict[str, Any]] = None
        best_clip_g: Optional[dict[str, Any]] = None
        best_clip_vis: Optional[dict[str, Any]] = None
        te_kind: str = ""

        def _ensure_size(f_obj: Optional[dict[str, Any]]) -> None:
            if f_obj is not None and int(f_obj.get("size") or 0) <= 2048:
                f_obj["size"] = self._probe_head_size(repo_id, f_obj["path"], resolved_source)

        # 动态识别仓库中是否包含扩散/视频组件（即使仓库名不在预设白名单中也能自动识别配套 VAE/编码器）
        has_diffusion_aux = any(
            "vae" in Path(f["path"]).name.lower()
            or Path(f["path"]).name.lower().startswith(("ae-", "ae_", "ae."))
            or any(seg in f"/{f['path'].lower()}" for seg in ("/vae/", "/unet/", "/text_encoders/", "/text_encoder/"))
            or any(k in Path(f["path"]).name.lower() for k in ("umt5", "t5xxl", "t5-v1_1", "clip_l", "clip-l"))
            for f in gguf_files
        )
        if inferred_cap == "chat":
            sample_file_hint = infer_repo_capability(" ".join(Path(f["path"]).name for f in gguf_files[:8]))
            if sample_file_hint in _SPECIFIC_MODAL_CAPABILITIES:
                inferred_cap = sample_file_hint
        if inferred_cap == "chat" and has_diffusion_aux:
            inferred_cap = "video_gen" if any(
                any(vk in Path(f["path"]).name.lower() for vk in ("umt5", "t2v", "i2v", "fl2v", "fl2va"))
                for f in gguf_files
            ) else "image_gen"

        if inferred_cap in ("image_gen", "video_gen"):
            sample_names = " ".join(Path(f["path"]).name for f in gguf_files[:10])
            ext_comp = resolve_external_diffusion_companions(repo_id, sample_names)

            audio_vaes = _prefer_non_old([
                f for f in gguf_files
                if _is_audio_vae_name(f["path"])
            ])
            if audio_vaes:
                audio_vaes.sort(key=lambda f: _aux_rank(f, prefer_fp32=True), reverse=True)
                best_audio_vae = audio_vaes[0]
                _ensure_size(best_audio_vae)

            vaes = _prefer_non_old([
                f for f in gguf_files
                if _is_visual_vae_name(f["path"])
            ])
            if vaes:
                vaes.sort(key=lambda f: _aux_rank(f, prefer_fp32=False), reverse=True)
                best_vae = vaes[0]
                _ensure_size(best_vae)

            tes = _prefer_non_old([
                f for f in gguf_files
                if any(seg in f"/{f['path'].lower()}" for seg in ("/text_encoders/", "/text_encoder/"))
                or any(
                    k in Path(f["path"]).name.lower()
                    for k in (
                        "umt5", "t5xxl", "t5-v1_1", "t5_v1_1", "qwen_3_4b",
                        "qwen2.5-vl", "qwen2_5_vl", "qwen3-vl", "qwen3_vl", "qwen3vl",
                        "mistral-small", "mistral_small", "text_encoder", "text-encoder",
                    )
                )
            ])
            if ext_comp.get("te") and ext_comp.get("embeddings_connectors"):
                tes = [
                    f for f in tes
                    if not ("32b" in Path(f["path"]).name.lower() and int(f.get("size") or 0) > 10 * (1024 ** 3))
                ]
            if tes:
                tes.sort(key=lambda f: (_aux_rank(f)[0], 2 if "q4" in f["path"].lower() else (1 if "q8" in f["path"].lower() else 0)), reverse=True)
                best_te = tes[0]
                _ensure_size(best_te)
                te_name_low = Path(best_te["path"]).name.lower()
                te_kind = "llm" if any(k in te_name_low for k in ("qwen", "mistral", "llama")) else "t5xxl"
            clip_ls = _prefer_non_old([f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_l", "clip-l"))])
            if clip_ls:
                clip_ls.sort(key=_aux_rank, reverse=True)
                best_clip_l = clip_ls[0]
                _ensure_size(best_clip_l)
            clip_gs = _prefer_non_old([f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_g", "clip-g"))])
            if clip_gs:
                clip_gs.sort(key=_aux_rank, reverse=True)
                best_clip_g = clip_gs[0]
                _ensure_size(best_clip_g)
            clip_viss = _prefer_non_old([f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_vision", "clip-vision"))])
            if clip_viss:
                clip_viss.sort(key=_aux_rank, reverse=True)
                best_clip_vis = clip_viss[0]
                _ensure_size(best_clip_vis)

            # 若仓库仅包含独立 DiT 扩散权重或未随仓打包 .gguf 格式 VAE/编码器（如 MiniMax-H3、MiniMax-H3-Image、Flux.3 Klein 等），自动配对跨仓共享组件
            is_repo_32b_te = best_te is not None and "32b" in Path(best_te["path"]).name.lower()
            if ext_comp:
                if best_vae is None and ext_comp.get("vae"):
                    best_vae = dict(ext_comp["vae"])
                if best_audio_vae is None and ext_comp.get("audio_vae"):
                    best_audio_vae = dict(ext_comp["audio_vae"])
                if best_te is None and ext_comp.get("te"):
                    best_te = dict(ext_comp["te"])
                    te_kind = str(ext_comp.get("te_kind") or te_kind)
                if not is_repo_32b_te:
                    if best_llm_vis is None and ext_comp.get("llm_vision"):
                        best_llm_vis = dict(ext_comp["llm_vision"])
                    if best_connectors is None and ext_comp.get("embeddings_connectors"):
                        best_connectors = dict(ext_comp["embeddings_connectors"])
                if best_clip_l is None and ext_comp.get("clip_l"):
                    best_clip_l = dict(ext_comp["clip_l"])
                if best_clip_vis is None and ext_comp.get("clip_vision"):
                    best_clip_vis = dict(ext_comp["clip_vision"])

        # 先计算最终仓库能力 cap，确保下方 variant 级 io_modalities / reference_policy 与 repo cap 严格一致
        mm_name_low = Path(best_mmproj["path"]).name.lower() if best_mmproj else ""
        is_music_mm = any(
            k in f"{repo_low} {mm_name_low}"
            for k in (
                "yue2", "yue-", "minimax-music", "acestep", "ace-step",
                "ace-music", "acemusic", "yingmusic", "songbloom", "diffrhythm", "musicgen",
            )
        )
        is_input_audio_mm = any(
            k in mm_name_low
            for k in (
                "whisper", "asr", "omni", "qwen2-audio", "qwen2_audio", "qwen3-audio", "qwen3_audio",
                "voxtral", "ultravox", "conformer", "parakeet", "minicpm-o", "gemma4a",
                "granite-speech", "granite_speech", "muse-spark-audio", "muse_spark_audio",
            )
        ) or any(
            k in repo_low
            for k in ("-omni", "_omni", "qwen2-audio", "qwen2_audio", "qwen3-audio", "qwen3_audio", "voxtral", "ultravox", "minicpm-o", "whisper")
        )
        is_gen_audio_mm = (not is_input_audio_mm) and any(
            k in mm_name_low
            for k in ("tts", "vocoder", "spk", "chatterbox", "outetts", "kokoro", "voxcpm", "cosyvoice", "zonos", "orpheus", "f5-tts", "f5_tts")
        )
        if inferred_cap in ("chat", "vision"):
            if best_mmproj is not None:
                if is_music_mm:
                    cap = "music_gen"
                elif is_input_audio_mm:
                    cap = "vision"
                elif is_gen_audio_mm:
                    cap = "tts"
                else:
                    cap = "vision"
            else:
                # 仓库中不存在任何 mmproj 视觉投影文件时，llama.cpp 无法接收图片输入，自动校准回纯文本能力
                cap = "chat"
        else:
            cap = inferred_cap

        # 识别独立拆分的 PLE / Engram / N-gram 词表分片（优先选用 11.5GB IQ4/Q4 或 21.7GB Q8 版本，避免误选 41GB BF16）
        ple_candidates = _prefer_non_old([f for f in gguf_files if _is_ple_or_ngram_gguf(f["path"])])
        best_ple: Optional[dict[str, Any]] = None
        has_explicit_ple_file = False
        if ple_candidates:
            def _ple_rank(f_item: dict[str, Any]) -> int:
                pl = f_item["path"].lower()
                if "iq4" in pl or "q4" in pl:
                    return 4
                if "q5" in pl:
                    return 3
                if "q8" in pl:
                    return 2
                if "q3" in pl or "q2" in pl:
                    return 1
                if "bf16" in pl or "f16" in pl or "fp16" in pl:
                    return -1
                return 0

            ple_candidates.sort(key=_ple_rank, reverse=True)
            best_ple = dict(ple_candidates[0])
            _ensure_size(best_ple)
            has_explicit_ple_file = any(
                Path(f["path"]).name.lower().startswith(("ple-", "ple_"))
                or "-ple-" in Path(f["path"]).name.lower()
                or "_ple_" in Path(f["path"]).name.lower()
                or "/ple/" in f"/{f['path'].lower()}"
                for f in ple_candidates
            )

        # 合并分卷文件 (-00001-of-0000N.gguf)，并剔除 mmproj / ple / ngram / VAE / 编码器 / MTP 等附属文件
        candidate_files = [f for f in gguf_files if not _is_auxiliary_gguf(f["path"], repo_capability=cap)]

        groups: dict[str, list[dict[str, Any]]] = {}
        for f in candidate_files:
            m = _SHARD_RE.match(f["path"])
            key = m.group(1) if m else f["path"]
            groups.setdefault(key, []).append(f)

        distinct_subvariants = {
            _extract_video_subvariant(Path(sl[0]["path"]).name, cap)[0]
            for sl in groups.values()
            if sl and _extract_video_subvariant(Path(sl[0]["path"]).name, cap)[0]
        }
        has_multi_subvariants = len(distinct_subvariants) >= 2

        def _extract_group_quals(fname_s: str) -> tuple[str, str, str]:
            fl = fname_s.lower()
            noise_q = "HighNoise" if ("highnoise" in fl or "high_noise" in fl or "high-noise" in fl) else (
                "LowNoise" if ("lownoise" in fl or "low_noise" in fl or "low-noise" in fl) else ""
            )
            mode_q = "Instruct" if re.search(r"(?:^|[-_.\s])instruct(?:$|[-_.\s])", fl) else (
                "Thinking" if re.search(r"(?:^|[-_.\s])thinking(?:$|[-_.\s])", fl) else ""
            )
            m_st = re.search(r"(?:^|[-_.\s])(\d+)[-_]?steps?(?:$|[-_.\s])", fl)
            step_q = f"{m_st.group(1)}step" if m_st else ""
            return noise_q, mode_q, step_q

        group_quals = {
            g_key: _extract_group_quals(Path(sorted(sl, key=lambda x: x["path"])[0]["path"]).name)
            for g_key, sl in groups.items()
            if sl
        }
        has_multi_noise = len({q[0] for q in group_quals.values() if q[0]}) >= 2
        has_multi_mode = len({q[1] for q in group_quals.values() if q[1]}) >= 2
        has_multi_step = len({q[2] for q in group_quals.values() if q[2]}) >= 2

        extra_aux_bytes = sum(
            int(aux_obj.get("size") or 0)
            for aux_obj in (
                best_mmproj, best_vae, best_audio_vae, best_te,
                best_llm_vis, best_connectors, best_clip_l, best_clip_g, best_clip_vis,
            )
            if aux_obj is not None
        )

        seen_quants: set[str] = set()
        variants: list[dict[str, Any]] = []
        for g_key, shard_list in groups.items():
            shard_list.sort(key=lambda x: x["path"])
            for s in shard_list:
                if int(s.get("size") or 0) <= 2048:
                    s["size"] = self._probe_head_size(repo_id, s["path"], resolved_source)
            first_file = shard_list[0]
            m_sh = _SHARD_RE.match(first_file["path"])
            variant_ple: Optional[dict[str, Any]] = None
            if m_sh:
                expected_shards = int(m_sh.group(3))
                if len(shard_list) < expected_shards:
                    if expected_shards == 2 and len(shard_list) == 1 and best_ple is not None:
                        prefix_name = Path(m_sh.group(1)).name
                        shard_list = [
                            *shard_list,
                            {
                                **best_ple,
                                "save_as": f"{prefix_name}-00002-of-00002.gguf",
                                "mmap_only": True,
                            },
                        ]
                    else:
                        # 上游仓库分卷文件上传不完整且无共享分片，过滤跳过以免用户下载残缺模型
                        continue
            elif best_ple is not None:
                # 同一仓库可能同时提供 onefile 和需要外置词表的版本，按每个文件独立判断。
                bundled = re.search(
                    r"(?:^|[-_.])(?:one[-_]?file|all[-_]?in[-_]?one)(?:[-_.]|$)",
                    Path(first_file["path"]).name,
                    re.I,
                )
                small_main = 2048 < int(first_file.get("size") or 0) < 19_500_000_000
                if not bundled and (has_explicit_ple_file or (small_main and int(best_ple.get("size") or 0) >= 4_000_000_000)):
                    variant_ple = best_ple

            fname = Path(first_file["path"]).name
            base_quant, score, badge = extract_quant_label(fname)
            sub_code, sub_title_zh, sub_pill = _extract_video_subvariant(fname, cap)
            noise_q, mode_q, step_q = group_quals.get(g_key, ("", "", ""))
            q_parts: list[str] = []
            if has_multi_subvariants and sub_code:
                q_parts.append(sub_code)
            if has_multi_noise and noise_q:
                q_parts.append(noise_q)
            if has_multi_mode and mode_q:
                q_parts.append(mode_q)
            if has_multi_step and step_q:
                q_parts.append(step_q)
            q_parts.append(base_quant)
            quant = "-".join(q_parts)
            if quant in seen_quants:
                continue
            seen_quants.add(quant)
            model_bytes = sum(int(s.get("size") or 0) for s in shard_list)
            ple_bytes = int(variant_ple.get("size") or 0) if variant_ple is not None else 0
            mmap_shard_bytes = sum(int(s.get("size") or 0) for s in shard_list if s.get("mmap_only")) + ple_bytes
            resident_bytes = sum(int(s.get("size") or 0) for s in shard_list if not s.get("mmap_only")) + extra_aux_bytes
            total_bytes = model_bytes + extra_aux_bytes + ple_bytes
            fit = evaluate_model_fit_detail(resident_bytes, hw, capability=cap)
            fit_reason = str(fit["reason"])
            var_probe = {
                "repo_id": repo_id,
                "title": fname,
                "capability": cap,
                "has_mmproj": best_mmproj is not None,
                "clip_vision": best_clip_vis,
                "audio_vae": best_audio_vae,
                "llm_vision_path": best_llm_vis["path"] if best_llm_vis else "",
                "_size_probed": True,
            }
            variants.append({
                "quant": quant,
                "base_quant": base_quant,
                "subvariant": sub_code if has_multi_subvariants else "",
                "subvariant_label": sub_title_zh if has_multi_subvariants else "",
                "subvariant_pill": sub_pill if has_multi_subvariants else "",
                "io_modalities": resolve_model_io_modalities(var_probe),
                "reference_policy": resolve_model_reference_policy(var_probe),
                "score": score,
                "badge": badge,
                "display_file": fname if len(shard_list) == 1 else f"{fname} (共 {len(shard_list)} 分卷)",
                "files": shard_list,
                "mmproj": best_mmproj,
                "ple": variant_ple,
                "vae": best_vae,
                "audio_vae": best_audio_vae,
                "te": best_te,
                "te_kind": te_kind,
                "llm_vision": best_llm_vis,
                "embeddings_connectors": best_connectors,
                "clip_l": best_clip_l,
                "clip_g": best_clip_g,
                "clip_vision": best_clip_vis,
                "total_bytes": total_bytes,
                "resident_bytes": resident_bytes,
                "mmap_bytes": mmap_shard_bytes,
                "runtime_gb": fit["runtime_gb"],
                "fit_tone": fit["tone"],
                "fit_label": fit["label"],
                "fit_reason": fit_reason,
                "recommended": False,
            })

        all_exceed = bool(variants) and all(v["fit_tone"] == "error" for v in variants)
        if all_exceed:
            variants.sort(key=lambda v: (v["resident_bytes"] if v["resident_bytes"] > 0 else 10**15, v["total_bytes"], -v["score"]))
        elif variants:
            ok_vars = [v for v in variants if v["fit_tone"] == "ok"]
            warn_vars = [v for v in variants if v["fit_tone"] == "warn"]
            err_vars = [v for v in variants if v["fit_tone"] not in ("ok", "warn")]
            # 1) 流畅档内挑选质量评分最高的一款作为首推；其余流畅档按体积从小到大排列
            # 2) 接近上限档 (warn) 与超出上限档 (error) 严格按内存压力从小到大递增排列，杜绝体积忽大忽小倒挂
            if ok_vars:
                best_ok = max(ok_vars, key=lambda v: (v["score"], -v["total_bytes"]))
                best_ok["recommended"] = True
                rest_ok = sorted([v for v in ok_vars if v is not best_ok], key=lambda v: (v["total_bytes"], -v["score"]))
                ordered_ok = [best_ok, *rest_ok]
            else:
                ordered_ok = []
            warn_vars.sort(key=lambda v: (v["resident_bytes"], v["total_bytes"], -v["score"]))
            err_vars.sort(key=lambda v: (v["resident_bytes"], v["total_bytes"], -v["score"]))
            variants = [*ordered_ok, *warn_vars, *err_vars]
            if variants and not ok_vars and variants[0]["fit_tone"] != "error":
                variants[0]["recommended"] = True

        if variants and variants[0]["total_bytes"] > 0:
            self._record_repo_size(repo_id, int(variants[0]["total_bytes"]))
        else:
            self._clear_repo_size(repo_id)

        sample_file_names = " ".join(Path(f["path"]).name for f in candidate_files)
        probe_rec = {
            "repo_id": repo_id,
            "title": sample_file_names,
            "capability": cap,
            "has_mmproj": best_mmproj is not None,
            "clip_vision": best_clip_vis,
            "audio_vae": best_audio_vae,
            "llm_vision_path": best_llm_vis["path"] if best_llm_vis else "",
            "_size_probed": True,
        }
        io_spec = resolve_model_io_modalities(probe_rec)
        ref_policy = resolve_model_reference_policy(probe_rec)
        rec_resident = int(variants[0].get("resident_bytes") or variants[0]["total_bytes"]) if variants else 0
        self._record_repo_meta(
            repo_id,
            cap,
            best_mmproj is not None,
            io_spec,
            resident_bytes=rec_resident,
            no_variants=(len(variants) == 0),
        )
        result = {
            "repo_id": repo_id,
            "source": resolved_source,
            "capability": cap,
            "io_modalities": io_spec,
            "reference_policy": ref_policy,
            "mmproj": best_mmproj,
            "vae": best_vae,
            "audio_vae": best_audio_vae,
            "te": best_te,
            "te_kind": te_kind,
            "llm_vision": best_llm_vis,
            "embeddings_connectors": best_connectors,
            "clip_l": best_clip_l,
            "clip_g": best_clip_g,
            "clip_vision": best_clip_vis,
            "all_exceed_hardware": all_exceed,
            "variants": variants,
        }
        with self._lock:
            cache_map = getattr(self, "_recent_inspected_variants", None)
            if cache_map is None:
                cache_map = {}
                self._recent_inspected_variants = cache_map
            elif len(cache_map) > 180:
                cache_map.clear()
            cache_map[repo_id.lower()] = result
        return result

    def get_recent_inspected_variants(self, repo_id: str) -> Optional[dict[str, Any]]:
        """获取本次会话后台体积探测或浏览期间已解析过的仓库版本树，供 UI 0ms 秒开详情。"""
        with self._lock:
            cache_map = getattr(self, "_recent_inspected_variants", None)
            if not cache_map:
                return None
            hit = cache_map.get((repo_id or "").lower())
            return dict(hit) if hit is not None else None

    def clear_recent_inspected_variants(self) -> None:
        with self._lock:
            cache_map = getattr(self, "_recent_inspected_variants", None)
            if cache_map:
                cache_map.clear()

    def enrich_repos_with_sizes(
        self,
        repos: list[dict[str, Any]],
        *,
        start_index: int = 0,
        max_probe: int = 0,
        batch_size: int = 6,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_updated: Optional[Callable[[], None]] = None,
    ) -> None:
        """按当前滚动视口优先顺序分批并发探测全列表模型体积，每完成一批实时回调刷新界面。"""
        if not repos:
            return
        hw = self.hardware_info()
        idx = max(0, min(int(start_index), len(repos) - 1))
        ordered = repos[idx:] + repos[:idx]
        seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        need_probe = [
            r for r in ordered
            if not r.get("_size_probed") and (
                int(r.get("rec_bytes") or 0) <= 0
                or (r["repo_id"].lower() not in seed_ids and self.get_cached_repo_meta(r["repo_id"]) is None)
            )
        ]
        if max_probe > 0:
            need_probe = need_probe[:max_probe]
        if not need_probe:
            return

        def _probe_one(item: dict[str, Any]) -> bool:
            if callable(cancel_check) and cancel_check():
                return False
            rid = item["repo_id"]
            cached_sz = self.get_cached_repo_size(rid)
            cached_meta = self.get_cached_repo_meta(rid)
            if cached_meta is not None and cached_meta.get("no_variants"):
                item["rec_bytes"] = 0
                item["resident_bytes"] = 0
                item["no_variants"] = True
                item["fit_tone"] = "neutral"
                item["fit_label"] = "不可独立运行"
                item["_size_probed"] = True
                return True
            if cached_sz > 0 and (cached_meta is not None or rid.lower() in seed_ids):
                item["rec_bytes"] = cached_sz
                eval_sz = int(cached_meta.get("resident_bytes") or 0) if cached_meta else 0
                item["resident_bytes"] = eval_sz if eval_sz > 0 else cached_sz
                item["no_variants"] = False
                fit = evaluate_model_fit_detail(
                    item["resident_bytes"],
                    hw,
                    capability=str((cached_meta or {}).get("capability") or item.get("capability") or "chat"),
                )
                item["fit_tone"] = fit["tone"]
                item["fit_label"] = fit["label"]
                if cached_meta:
                    cached_cap = str(cached_meta.get("capability") or "")
                    cur_cap = str(item.get("capability") or "chat")
                    if cur_cap in _SPECIFIC_MODAL_CAPABILITIES:
                        if cached_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            item["capability"] = cached_cap
                    elif cached_cap:
                        item["capability"] = cached_cap
                    item["has_mmproj"] = bool(cached_meta.get("has_mmproj"))
                    if item["capability"] != cached_cap:
                        item["io_modalities"] = resolve_model_io_modalities({**item, "_size_probed": True})
                    else:
                        item["io_modalities"] = cached_meta.get("io_modalities") or resolve_model_io_modalities(item)
                item["_size_probed"] = True
                return True
            try:
                inspect_kw: dict[str, Any] = {"source": item.get("source", "modelscope")}
                if item.get("tags"):
                    inspect_kw["tags"] = item["tags"]
                if item.get("capability") in _SPECIFIC_MODAL_CAPABILITIES:
                    inspect_kw["hint_capability"] = item["capability"]
                info = self.inspect_repo_variants(rid, **inspect_kw)
                item["_size_probed"] = True
                info_cap = str(info.get("capability") or "")
                if info_cap and (
                    item.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES
                    or info_cap in _SPECIFIC_MODAL_CAPABILITIES
                ):
                    item["capability"] = info_cap
                item["has_mmproj"] = bool(info.get("mmproj"))
                item["io_modalities"] = (
                    info.get("io_modalities")
                    if item.get("capability") == info_cap and info.get("io_modalities")
                    else resolve_model_io_modalities(item)
                )
                vs = info.get("variants") or []
                if vs and vs[0]["total_bytes"] > 0:
                    sz = int(vs[0]["total_bytes"])
                    res_sz = int(vs[0].get("resident_bytes") or sz)
                    item["rec_bytes"] = sz
                    item["resident_bytes"] = res_sz
                    item["no_variants"] = False
                    fit = evaluate_model_fit_detail(
                        res_sz,
                        hw,
                        capability=str(item.get("capability") or "chat"),
                    )
                    item["fit_tone"] = fit["tone"]
                    item["fit_label"] = fit["label"]
                    return True
                item["rec_bytes"] = 0
                item["resident_bytes"] = 0
                item["no_variants"] = True
                item["fit_tone"] = "neutral"
                item["fit_label"] = "不可独立运行"
                return True
            except Exception:
                return False

        step = max(1, int(batch_size))
        for offset in range(0, len(need_probe), step):
            if callable(cancel_check) and cancel_check():
                break
            chunk = need_probe[offset : offset + step]
            try:
                with ThreadPoolExecutor(max_workers=min(4, len(chunk))) as pool:
                    results = list(pool.map(_probe_one, chunk))
            except RuntimeError:
                break
            if any(results) and callable(on_updated):
                if callable(cancel_check) and cancel_check():
                    break
                try:
                    on_updated()
                except Exception:
                    pass
