# -*- coding: utf-8 -*-
"""官方实时 GGUF 模型市场同步与仓库量化变体树解析 Mixin。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Optional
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


class GgufRemoteFeedMixin:
    """ModelScope 与 HuggingFace 官方实时 GGUF 模型流与文件树探测。"""

    def _query_modelscope_gguf(self, keyword: str, *, page_size: int = 24) -> list[dict[str, Any]]:
        r = httpx.put(
            "https://www.modelscope.cn/api/v1/dolphin/models",
            json={
                "PageSize": page_size,
                "PageNumber": 1,
                "SortBy": "Default",
                "SingleCriterion": [],
                "Name": keyword,
            },
            timeout=7.0,
            headers={"User-Agent": "MTools-Desktop"},
        )
        r.raise_for_status()
        models = r.json().get("Data", {}).get("Model", {}).get("Models", []) or []
        out: list[dict[str, Any]] = []
        for m in models:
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
            if dl < 5 and org.lower() not in TRUSTED_GGUF_ORGS and keyword.upper() == "GGUF":
                continue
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
                "summary": desc[:90] if desc else "支持离线本地运行的 AI 模型",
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
        chosen = (cfg_val or env_val or "https://hf-mirror.com").rstrip("/")
        if chosen and not chosen.startswith(("http://", "https://")):
            chosen = f"https://{chosen}"
        return chosen or "https://hf-mirror.com"

    def _get_hf_hosts(self) -> list[str]:
        mirror = self.get_hf_mirror_url()
        hosts: list[str] = []
        for h in (mirror, "https://hf-mirror.com", "https://huggingface.co"):
            clean = h.rstrip("/")
            if clean and clean not in hosts:
                hosts.append(clean)
        return hosts

    def _query_huggingface_gguf(self, keyword: str, *, limit: int = 20) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "filter": "gguf",
            "sort": "trendingScore",
            "direction": "-1",
            "limit": str(limit),
        }
        if keyword and keyword.upper() != "GGUF":
            params["search"] = keyword
        for host in self._get_hf_hosts():
            try:
                r = httpx.get(
                    f"{host}/api/models",
                    params=params,
                    timeout=5.0,
                    follow_redirects=True,
                    headers={"User-Agent": "MTools-Desktop"},
                )
                if r.status_code != 200:
                    continue
                out: list[dict[str, Any]] = []
                for m in r.json():
                    repo_id = str(m.get("id") or "").strip()
                    if "/" not in repo_id or _is_auxiliary_repo(repo_id):
                        continue
                    org, name = repo_id.split("/", 1)
                    dl = int(m.get("downloads") or 0)
                    tags = _normalize_tags([*(m.get("tags") or []), m.get("pipeline_tag")])
                    out.append({
                        "repo_id": repo_id,
                        "source": "huggingface",
                        "title": re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE) or name,
                        "org": org,
                        "capability": infer_repo_capability(repo_id, tags),
                        "tags": tags,
                        "downloads": dl,
                        "summary": "支持离线本地运行的社区热门模型",
                    })
                return out
            except Exception:
                continue
        return []

    def fetch_official_feed(
        self,
        *,
        category: str = "all",
        query: str = "",
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        q = (query or "").strip()
        def _attach_fit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            hw = self.hardware_info()
            seed_ids = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
            for it in rows:
                rid_low = it["repo_id"].lower()
                c_meta = self.get_cached_repo_meta(it["repo_id"])
                no_vars = bool(c_meta.get("no_variants")) if c_meta else False
                if no_vars:
                    sz = 0
                    res_sz = 0
                elif c_meta is not None or rid_low in seed_ids:
                    sz = int(it.get("rec_bytes") or 0) or self.get_cached_repo_size(it["repo_id"])
                    res_sz = int(c_meta.get("resident_bytes") or 0) if c_meta else 0
                else:
                    sz = 0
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
                    if rid_low not in seed_ids and it.get("capability") == "vision":
                        # 历史 feed_cache 中被旧规则误标为 vision 的非显式 VL 仓库立即纠正
                        it["capability"] = infer_repo_capability(it["repo_id"], item_tags)
                    it["io_modalities"] = resolve_model_io_modalities(it)
            return rows

        # 无搜索词时优先使用 4 小时内的新鲜缓存，避免每次切标签重复请求网络
        if not q and not force_refresh and self.feed_cache_file.is_file():
            try:
                cached = json.loads(self.feed_cache_file.read_text(encoding="utf-8"))
                if (
                    int(cached.get("schema_v") or 0) >= 3
                    and time.time() - float(cached.get("ts") or 0) < 14400
                    and cached.get("items")
                ):
                    items = _attach_fit(cached["items"])
                    return [x for x in items if category == "all" or x.get("capability") == category]
            except Exception:
                pass

        merged_by_key: dict[str, dict[str, Any]] = {}
        seed_keys = {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}

        def _add_many(rows: list[dict[str, Any]], *, prefer: bool = False) -> None:
            for it in rows:
                norm_key = it["repo_id"].lower()
                existing = merged_by_key.get(norm_key)
                if existing is None:
                    merged_by_key[norm_key] = dict(it)
                else:
                    merged_tags = _normalize_tags([*(existing.get("tags") or []), *(it.get("tags") or [])])
                    if prefer:
                        # 保留种子库中已经校准的友好中文标题、简介与体积
                        merged = dict(it)
                        if existing.get("rec_bytes") and not merged.get("rec_bytes"):
                            merged["rec_bytes"] = existing["rec_bytes"]
                        if existing in OFFICIAL_SEED_REPOS or norm_key in seed_keys:
                            merged["title"] = existing["title"]
                            merged["summary"] = existing["summary"]
                            merged["capability"] = existing["capability"]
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
                        merged_by_key[norm_key] = merged
                    else:
                        # 辅源（如 HuggingFace）合并标签，并在主源未识别出明确非文本模态时补齐精确能力
                        existing["tags"] = merged_tags
                        if existing.get("capability") not in _SPECIFIC_MODAL_CAPABILITIES and norm_key not in seed_keys:
                            if it.get("capability") in _SPECIFIC_MODAL_CAPABILITIES:
                                existing["capability"] = it["capability"]
                            else:
                                re_cap = infer_repo_capability(existing["repo_id"], merged_tags)
                                if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                                    existing["capability"] = re_cap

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
                "绘画": "dreamshaper SD-Turbo Z-Image",
                "生图": "dreamshaper SD-Turbo Z-Image",
                "画图": "dreamshaper SD-Turbo Z-Image",
                "视频": "Wan2.1 LTX-Video",
                "生视频": "Wan2.1 LTX-Video",
                "语音": "Qwen3-TTS chatterbox Kokoro",
                "配音": "Qwen3-TTS chatterbox Kokoro",
                "克隆": "Qwen3-TTS chatterbox VoxCPM2",
                "声音": "Qwen3-TTS chatterbox VoxCPM2",
                "音乐": "MiniMax-Music YuE2",
                "写歌": "MiniMax-Music YuE2",
                "编曲": "MiniMax-Music YuE2",
                "翻译": "Translate Qwen",
                "编程": "Coder",
                "代码": "Coder",
                "图标": "SVG",
                "矢量": "SVG",
            }
            expanded_kw = next((eng for zh, eng in intent_aliases.items() if zh in ql), q)
            # 先匹配内置校准种子，再并发检索 ModelScope 与 HuggingFace 官方源
            seed_hits = [
                s for s in OFFICIAL_SEED_REPOS
                if ql in s["repo_id"].lower() or ql in s.get("title", "").lower() or ql in s.get("summary", "").lower()
            ]
            _add_many(seed_hits)
            for kw_cand in dict.fromkeys([q, expanded_kw]):
                ms_q = kw_cand if "gguf" in kw_cand.lower() else f"{kw_cand} GGUF"
                try:
                    _add_many(self._query_modelscope_gguf(ms_q, page_size=28), prefer=True)
                except Exception:
                    pass
                _add_many(self._query_huggingface_gguf(kw_cand, limit=20))
        else:
            _add_many(OFFICIAL_SEED_REPOS)
            for ms_kw in ("GGUF", "Z-Image GGUF", "VL GGUF"):
                try:
                    _add_many(self._query_modelscope_gguf(ms_kw, page_size=22), prefer=True)
                except Exception:
                    pass
            _add_many(self._query_huggingface_gguf("GGUF", limit=20))

        all_items = _attach_fit(list(merged_by_key.values()))
        seed_keys = {s["repo_id"].lower() for s in OFFICIAL_SEED_REPOS}
        ql_low = q.lower()
        all_items.sort(
            key=lambda x: (
                0 if x.get("no_variants") else 1,
                # 搜索时精确命中标题或简介的排最前，同时优先推荐本机可流畅运行的模型
                1 if (q and (ql_low in x["repo_id"].lower() or ql_low in x.get("title", "").lower() or ql_low in x.get("summary", "").lower())) else 0,
                1 if (not q and x["repo_id"].lower() in seed_keys and x.get("fit_tone") == "ok") else 0,
                0 if x.get("fit_tone") == "error" else 1,
                1 if x.get("source") == "modelscope" else 0,
                1 if str(x.get("org", "")).lower() in TRUSTED_GGUF_ORGS else 0,
                int(x.get("downloads") or 0),
            ),
            reverse=True,
        )

        if not q and all_items:
            try:
                self.feed_cache_file.write_text(
                    json.dumps({"schema_v": 3, "ts": time.time(), "items": all_items[:60]}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

        if category != "all":
            all_items = [x for x in all_items if x.get("capability") == category]
        return all_items[:48]

    def _probe_head_size(self, repo_id: str, rel_path: str, source: str) -> int:
        """当列表接口未返回 LFS 大小时，通过轻量 HEAD 请求补全真实字节数。"""
        for url in self._build_download_urls(repo_id, rel_path, source)[:2]:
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
        sources_order = ["modelscope", "huggingface"] if source == "modelscope" else ["huggingface", "modelscope"]
        last_err: Exception | None = None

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
                        raw_files = r.json().get("Data", {}).get("Files", []) or []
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
                except Exception as exc:
                    last_err = exc
            else:
                for host in self._get_hf_hosts():
                    try:
                        r = httpx.get(
                            f"{host}/api/models/{repo_id}/tree/main?recursive=true",
                            timeout=6.5,
                            follow_redirects=True,
                            headers={"User-Agent": "MTools-Desktop"},
                        )
                        if r.status_code == 200:
                            parsed = [
                                {
                                    "path": str(f["path"]),
                                    "size": int((f.get("lfs") or {}).get("size") or f.get("size") or 0),
                                    "sha256": str((f.get("lfs") or {}).get("oid") or f.get("oid") or ""),
                                }
                                for f in r.json()
                                if f.get("type") == "file" and str(f.get("path", "")).lower().endswith(".gguf")
                            ]
                            if parsed:
                                return "huggingface", parsed
                    except Exception as exc:
                        last_err = exc
                        continue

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
        resolved_source, gguf_files = self._list_remote_repo_files(repo_id, source)
        hw = self.hardware_info()
        inferred_cap = infer_repo_capability(repo_id, tags=tags)
        if inferred_cap not in _SPECIFIC_MODAL_CAPABILITIES and hint_capability in _SPECIFIC_MODAL_CAPABILITIES:
            inferred_cap = hint_capability

        mmprojs = [f for f in gguf_files if "mmproj" in Path(f["path"]).name.lower()]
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

            audio_vaes = [
                f for f in gguf_files
                if _is_audio_vae_name(f["path"])
            ]
            if audio_vaes:
                best_audio_vae = audio_vaes[0]
                _ensure_size(best_audio_vae)

            vaes = [
                f for f in gguf_files
                if _is_visual_vae_name(f["path"])
            ]
            if vaes:
                best_vae = vaes[0]
                _ensure_size(best_vae)

            tes = [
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
            ]
            if ext_comp.get("te") and ext_comp.get("embeddings_connectors"):
                tes = [
                    f for f in tes
                    if not ("32b" in Path(f["path"]).name.lower() and int(f.get("size") or 0) > 10 * (1024 ** 3))
                ]
            if tes:
                tes.sort(key=lambda f: (2 if "q4" in f["path"].lower() else (1 if "q8" in f["path"].lower() else 0)), reverse=True)
                best_te = tes[0]
                _ensure_size(best_te)
                te_name_low = Path(best_te["path"]).name.lower()
                te_kind = "llm" if any(k in te_name_low for k in ("qwen", "mistral", "llama")) else "t5xxl"
            clip_ls = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_l", "clip-l"))]
            if clip_ls:
                best_clip_l = clip_ls[0]
                _ensure_size(best_clip_l)
            clip_gs = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_g", "clip-g"))]
            if clip_gs:
                best_clip_g = clip_gs[0]
                _ensure_size(best_clip_g)
            clip_viss = [f for f in gguf_files if any(k in Path(f["path"]).name.lower() for k in ("clip_vision", "clip-vision"))]
            if clip_viss:
                best_clip_vis = clip_viss[0]
                _ensure_size(best_clip_vis)

            # 若仓库仅包含独立 DiT 扩散权重或未随仓打包 .gguf 格式 VAE/编码器（如 MiniMax-H3、MiniMax-H3-Image、Flux.3 Klein 等），自动配对跨仓共享组件
            if ext_comp:
                if best_vae is None and ext_comp.get("vae"):
                    best_vae = dict(ext_comp["vae"])
                if best_audio_vae is None and ext_comp.get("audio_vae"):
                    best_audio_vae = dict(ext_comp["audio_vae"])
                if best_te is None and ext_comp.get("te"):
                    best_te = dict(ext_comp["te"])
                    best_llm_vis = dict(ext_comp["llm_vision"]) if ext_comp.get("llm_vision") else None
                    best_connectors = dict(ext_comp["embeddings_connectors"]) if ext_comp.get("embeddings_connectors") else None
                    te_kind = str(ext_comp.get("te_kind") or te_kind)
                if best_clip_l is None and ext_comp.get("clip_l"):
                    best_clip_l = dict(ext_comp["clip_l"])

        # 识别独立拆分的 PLE / Engram / N-gram 词表分片（优先选用 11.5GB IQ4/Q4 或 21.7GB Q8 版本，避免误选 41GB BF16）
        ple_candidates = [f for f in gguf_files if _is_ple_or_ngram_gguf(f["path"])]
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
        candidate_files = [f for f in gguf_files if not _is_auxiliary_gguf(f["path"], repo_capability=inferred_cap)]

        groups: dict[str, list[dict[str, Any]]] = {}
        for f in candidate_files:
            m = _SHARD_RE.match(f["path"])
            key = m.group(1) if m else f["path"]
            groups.setdefault(key, []).append(f)

        distinct_subvariants = {
            _extract_video_subvariant(Path(sl[0]["path"]).name, inferred_cap)[0]
            for sl in groups.values()
            if sl and _extract_video_subvariant(Path(sl[0]["path"]).name, inferred_cap)[0]
        }
        has_multi_subvariants = len(distinct_subvariants) >= 2

        extra_aux_bytes = sum(
            int(aux_obj.get("size") or 0)
            for aux_obj in (
                best_mmproj, best_vae, best_audio_vae, best_te,
                best_llm_vis, best_connectors, best_clip_l, best_clip_g, best_clip_vis,
            )
            if aux_obj is not None
        )

        # 判断非 -00001-of-00002 命名的单文件主模型是否剥离了 PLE 词表、必须通过 --ple 挂载（如 montherland/Qwen4_35B_A3B_GGUF）
        non_split_sizes = [
            int(sl[0].get("size") or 0)
            for sl in groups.values()
            if len(sl) == 1 and not _SHARD_RE.match(sl[0]["path"]) and int(sl[0].get("size") or 0) > 2048
        ]
        needs_external_ple = bool(
            best_ple is not None
            and (
                has_explicit_ple_file
                or (
                    non_split_sizes
                    and min(non_split_sizes) < 19_500_000_000
                    and int(best_ple.get("size") or 0) >= 4_000_000_000
                )
            )
        )

        seen_quants: set[str] = set()
        variants: list[dict[str, Any]] = []
        for _, shard_list in groups.items():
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
            elif needs_external_ple and best_ple is not None:
                variant_ple = best_ple

            fname = Path(first_file["path"]).name
            base_quant, score, badge = extract_quant_label(fname)
            sub_code, sub_title_zh, sub_pill = _extract_video_subvariant(fname, inferred_cap)
            quant = f"{sub_code}-{base_quant}" if (has_multi_subvariants and sub_code) else base_quant
            if quant in seen_quants:
                continue
            seen_quants.add(quant)
            model_bytes = sum(int(s.get("size") or 0) for s in shard_list)
            ple_bytes = int(variant_ple.get("size") or 0) if variant_ple is not None else 0
            mmap_shard_bytes = sum(int(s.get("size") or 0) for s in shard_list if s.get("mmap_only")) + ple_bytes
            resident_bytes = sum(int(s.get("size") or 0) for s in shard_list if not s.get("mmap_only")) + extra_aux_bytes
            total_bytes = model_bytes + extra_aux_bytes + ple_bytes
            fit = evaluate_model_fit_detail(resident_bytes, hw, capability=inferred_cap)
            fit_reason = str(fit["reason"])
            var_probe = {
                "repo_id": repo_id,
                "title": fname,
                "capability": inferred_cap,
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

        mm_name_low = Path(best_mmproj["path"]).name.lower() if best_mmproj else ""
        is_audio_mm = any(k in mm_name_low for k in ("tts", "audio", "vocoder", "spk", "chatterbox", "outetts", "yue"))
        if inferred_cap in ("chat", "vision"):
            if best_mmproj is not None:
                cap = "tts" if is_audio_mm else "vision"
            else:
                # 仓库中不存在任何 mmproj 视觉投影文件时，llama.cpp 无法接收图片输入，自动校准回纯文本能力
                cap = "chat"
        else:
            cap = inferred_cap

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
        return {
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
                item["_size_probed"] = True
                return True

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
