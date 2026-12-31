# -*- coding: utf-8 -*-
"""GGUF 本地已安装清单、任务恢复与零拷贝导入 Mixin。"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Any, Callable, Optional
from ._compat import detect_hardware_budget, resolve_external_diffusion_companions
from .catalog import (
    OFFICIAL_SEED_REPOS,
    _SHARD_RE,
    _SPECIFIC_MODAL_CAPABILITIES,
    infer_repo_capability,
    extract_quant_label,
    _is_audio_vae_name,
    _is_ple_or_ngram_gguf,
    _is_auxiliary_gguf,
)
from .inspector import inspect_gguf_file, resolve_dynamic_capability, select_sibling_projector
from .modality_policy import resolve_model_io_modalities, resolve_model_reference_policy, check_missing_gguf_shards


@dataclass
class GgufDownloadTask:
    task_id: str
    model_id: str
    title: str
    state: str = "queued"  # queued | downloading | complete | paused | error
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_mbps: float = 0.0
    message: str = "准备下载…"
    repo_id: str = ""
    quant: str = ""
    source: str = "modelscope"
    capability: str = "chat"
    variant: dict[str, Any] = field(default_factory=dict)
    part_files: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)


class GgufInstalledMixin:
    """本地已安装 GGUF 模型清单、断点任务持久化与外部零拷贝挂载。"""

    def _schedule_legacy_meta_backfill(self) -> None:
        """后台异步为旧版 installed.json 中缺少 gguf_meta 的历史记录补齐并落盘，彻底消除首次切页读盘耗时。"""
        raw = self._load_installed_raw()
        if not any(isinstance(it, dict) and not isinstance(it.get("gguf_meta"), dict) for it in raw):
            return

        def _backfill() -> None:
            try:
                from services.local_ai_engine_service import _enrich_record_gguf_meta

                items = self.list_installed_models()
                dirty = False
                for it in items:
                    if not isinstance(it.get("gguf_meta"), dict) or not it["gguf_meta"].get("_probed"):
                        _enrich_record_gguf_meta(it)
                        dirty = True
                if dirty:
                    with self._lock:
                        self._save_installed_raw(items)
                        self._installed_cache = items
                        self._installed_mtime_ns = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            except Exception:
                pass

        threading.Thread(target=_backfill, daemon=True, name="gguf-meta-backfill").start()

    def add_task_listener(self, cb: Callable[[GgufDownloadTask], None]) -> None:
        with self._lock:
            if cb not in self._task_listeners:
                self._task_listeners.append(cb)

    def remove_task_listener(self, cb: Callable[[GgufDownloadTask], None]) -> None:
        with self._lock:
            if cb in self._task_listeners:
                self._task_listeners.remove(cb)

    def _notify_task_listeners(self, task: GgufDownloadTask) -> None:
        with self._lock:
            listeners = list(self._task_listeners)
        for fn in listeners:
            try:
                fn(task)
            except Exception:
                pass

    def _save_unfinished_tasks_unlocked(self) -> None:
        rows: list[dict[str, Any]] = []
        for t in self.tasks.values():
            if t.state == "complete":
                continue
            rows.append({
                "task_id": t.task_id,
                "model_id": t.model_id,
                "title": t.title,
                "state": "paused" if t.state in ("queued", "downloading") else t.state,
                "downloaded_bytes": int(t.downloaded_bytes),
                "total_bytes": int(t.total_bytes),
                "repo_id": t.repo_id,
                "quant": t.quant,
                "source": t.source,
                "capability": t.capability,
                "variant": t.variant,
                "part_files": list(t.part_files),
            })
        try:
            self.models_root.mkdir(parents=True, exist_ok=True)
            tmp = self.download_tasks_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.download_tasks_file)
        except Exception:
            pass

    def _calc_variant_disk_progress(self, repo_id: str, variant: dict[str, Any]) -> tuple[int, list[str]]:
        if not repo_id:
            return 0, []
        slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
        dest_dir = self.models_root / slug
        if not dest_dir.is_dir():
            return 0, []
        got = 0
        parts: list[str] = []
        files_meta = list(variant.get("files") or [])
        for sk in ("mmproj", "ple", "vae", "audio_vae", "te", "llm_vision", "embeddings_connectors", "clip_l", "clip_g", "clip_vision"):
            if isinstance(variant.get(sk), dict):
                files_meta.append(variant[sk])
        for fm in files_meta:
            fname = Path(str(fm.get("path") or "")).name
            if not fname:
                continue
            fp = dest_dir / fname
            pp = dest_dir / f"{fname}.part"
            if fp.is_file():
                got += fp.stat().st_size
            elif pp.is_file():
                got += pp.stat().st_size
                parts.append(str(pp))
        return got, parts

    def _restore_unfinished_downloads(self) -> None:
        installed_ids = {
            str(x.get("id") or "")
            for x in self._load_installed_raw()
            if not check_missing_gguf_shards(str(x.get("model_path") or ""), x)
        }
        restored_part_paths: set[Path] = set()
        if self.download_tasks_file.is_file():
            try:
                saved = json.loads(self.download_tasks_file.read_text(encoding="utf-8"))
                if isinstance(saved, list):
                    for item in saved:
                        if not isinstance(item, dict):
                            continue
                        mid = str(item.get("model_id") or "").strip()
                        if not mid or mid in installed_ids:
                            continue
                        rid = str(item.get("repo_id") or (mid.rsplit(":", 1)[0] if ":" in mid else "")).strip()
                        quant = str(item.get("quant") or (mid.rsplit(":", 1)[1] if ":" in mid else "")).strip()
                        var = item.get("variant") if isinstance(item.get("variant"), dict) else {}
                        tot = int(item.get("total_bytes") or var.get("total_bytes") or 0)
                        got, parts = self._calc_variant_disk_progress(rid, var) if var else (int(item.get("downloaded_bytes") or 0), [])
                        for p_str in (item.get("part_files") or []):
                            pp = Path(str(p_str))
                            if pp.is_file():
                                restored_part_paths.add(pp.resolve())
                                if str(pp) not in parts:
                                    parts.append(str(pp))
                                if not var:
                                    got = max(got, pp.stat().st_size)
                        for p_str in parts:
                            try:
                                restored_part_paths.add(Path(p_str).resolve())
                            except Exception:
                                pass
                        if got <= 0 and not parts:
                            continue
                        prog = min(0.99, got / tot) if tot > 0 else 0.0
                        self.tasks[mid] = GgufDownloadTask(
                            task_id=str(item.get("task_id") or uuid.uuid4().hex[:8]),
                            model_id=mid,
                            title=str(item.get("title") or f"{rid.split('/')[-1]} ({quant})"),
                            state="paused",
                            progress=prog,
                            downloaded_bytes=got,
                            total_bytes=tot,
                            message="已暂停（保留断点进度，点击「继续下载」即可续传）",
                            repo_id=rid,
                            quant=quant,
                            source=str(item.get("source") or "modelscope"),
                            capability=str(item.get("capability") or infer_repo_capability(rid)),
                            variant=var,
                            part_files=parts,
                        )
            except Exception:
                pass

        # 自动扫描磁盘上历史遗留的孤立 *.gguf.part 分片，纳入下载管理以便续传或一键清理
        if self.models_root.is_dir():
            for sub in sorted(self.models_root.iterdir()):
                if not sub.is_dir() or sub.name.startswith("."):
                    continue
                orphan_parts = [
                    p for p in sorted(sub.glob("*.gguf.part"))
                    if p.is_file() and p.resolve() not in restored_part_paths
                ]
                if not orphan_parts:
                    continue
                rid_guess = sub.name.replace("__", "/", 1) if "__" in sub.name else sub.name
                for pp in orphan_parts:
                    gguf_name = pp.name[:-5]  # 去除 .part
                    if _is_auxiliary_gguf(gguf_name):
                        continue
                    quant_lbl, _, _ = extract_quant_label(gguf_name)
                    quant_key = quant_lbl or Path(gguf_name).stem
                    mid = f"{rid_guess}:{quant_key}"
                    if mid in self.tasks or mid in installed_ids:
                        continue
                    p_bytes = pp.stat().st_size
                    cached_meta = self.get_cached_repo_meta(rid_guess) or {}
                    cap_guess = str(cached_meta.get("capability") or infer_repo_capability(rid_guess))
                    seed_hit = next((r for r in OFFICIAL_SEED_REPOS if r["repo_id"].lower() == rid_guess.lower()), None)
                    src_guess = str(seed_hit["source"]) if seed_hit else "modelscope"
                    tot_guess = self.get_cached_repo_size(rid_guess)
                    prog_guess = min(0.95, p_bytes / tot_guess) if tot_guess > p_bytes else 0.0
                    self.tasks[mid] = GgufDownloadTask(
                        task_id=uuid.uuid4().hex[:8],
                        model_id=mid,
                        title=f"{rid_guess.split('/')[-1]} ({quant_key})",
                        state="paused",
                        progress=prog_guess,
                        downloaded_bytes=p_bytes,
                        total_bytes=tot_guess if tot_guess >= p_bytes else 0,
                        message="检测到未完成的下载缓存，可继续断点下载或清理",
                        repo_id=rid_guess,
                        quant=quant_key,
                        source=src_guess,
                        capability=cap_guess,
                        variant={},
                        part_files=[str(pp)],
                    )

    def list_unfinished_tasks(self) -> list[GgufDownloadTask]:
        with self._lock:
            installed_ids = {
                str(x.get("id") or "")
                for x in self._load_installed_raw()
                if not check_missing_gguf_shards(str(x.get("model_path") or ""), x)
            }
            order = {"downloading": 0, "queued": 1, "paused": 2, "error": 3}
            items = [
                t for t in self.tasks.values()
                if t.state in ("queued", "downloading", "paused", "error") and t.model_id not in installed_ids
            ]
            items.sort(key=lambda x: (order.get(x.state, 9), x.title.lower()))
            return items

    def _load_meta_cache(self) -> dict[str, dict[str, Any]]:
        if not self.meta_cache_file.is_file():
            return {}
        try:
            raw = json.loads(self.meta_cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out: dict[str, dict[str, Any]] = {}
                for k, v in raw.items():
                    if not (isinstance(v, dict) and int(v.get("schema_v") or 0) >= 3):
                        continue
                    kl = str(k).lower()
                    # 自动修复旧版本缓存中被误标为 chat 的明确非文本模态仓库（如 MiniMax-H3 / MiniMax-H3-Image）
                    if str(v.get("capability") or "chat") == "chat":
                        re_cap = infer_repo_capability(kl)
                        if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            v = dict(v)
                            v["capability"] = re_cap
                            v["io_modalities"] = resolve_model_io_modalities({
                                "repo_id": kl,
                                "capability": re_cap,
                                "has_mmproj": bool(v.get("has_mmproj")),
                                "_size_probed": True,
                            })
                    elif str(v.get("capability") or "") == "svg":
                        re_io = resolve_model_io_modalities({
                            "repo_id": kl,
                            "capability": "svg",
                            "has_mmproj": bool(v.get("has_mmproj")),
                            "_size_probed": True,
                        })
                        if (v.get("io_modalities") or {}).get("inputs") != re_io.get("inputs"):
                            v = dict(v)
                            v["io_modalities"] = re_io
                    elif str(v.get("capability") or "") == "video_gen" and int(v.get("schema_v") or 0) < 4:
                        if any(k in kl for k in ("minimax-h3", "minimax_h3", "hyperflow-h3", "hyperflow_h3")):
                            # 让旧版仅采样了前 4 个 fl2va 文件的 H3 缓存自动失效重探，立即恢复 Ref2VA 视频输入标记
                            continue
                    out[kl] = v
                return out
        except Exception:
            pass
        return {}

    def _record_repo_meta(
        self,
        repo_id: str,
        capability: str,
        has_mmproj: bool,
        io_spec: dict[str, Any],
        *,
        resident_bytes: int = 0,
        no_variants: bool = False,
    ) -> None:
        with self._lock:
            self._meta_cache[repo_id.lower()] = {
                "capability": capability,
                "has_mmproj": bool(has_mmproj),
                "io_modalities": io_spec,
                "resident_bytes": int(resident_bytes or 0),
                "no_variants": bool(no_variants),
                "schema_v": 4,
            }
            try:
                self.meta_cache_file.write_text(
                    json.dumps(self._meta_cache, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def get_cached_repo_meta(self, repo_id: str) -> Optional[dict[str, Any]]:
        return self._meta_cache.get(repo_id.lower())

    def _load_size_cache(self) -> dict[str, int]:
        seed_keys = {r["repo_id"].lower() for r in OFFICIAL_SEED_REPOS}
        out: dict[str, int] = {
            r["repo_id"].lower(): int(r["rec_bytes"])
            for r in OFFICIAL_SEED_REPOS
            if int(r.get("rec_bytes") or 0) > 0
        }
        if self.size_cache_file.is_file():
            try:
                raw = json.loads(self.size_cache_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        kl = str(k).lower()
                        c_meta = self._meta_cache.get(kl)
                        if (
                            isinstance(v, int)
                            and v > 0
                            and (kl in seed_keys or (c_meta is not None and not c_meta.get("no_variants")))
                        ):
                            out[kl] = v
            except Exception:
                pass
        return out

    def _clear_repo_size(self, repo_id: str) -> None:
        with self._lock:
            if self._size_cache.pop(repo_id.lower(), None) is not None:
                try:
                    self.size_cache_file.write_text(
                        json.dumps(self._size_cache, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass

    def _record_repo_size(self, repo_id: str, size_bytes: int) -> None:
        if size_bytes <= 0:
            return
        with self._lock:
            self._size_cache[repo_id.lower()] = int(size_bytes)
            try:
                self.size_cache_file.write_text(
                    json.dumps(self._size_cache, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def get_cached_repo_size(self, repo_id: str) -> int:
        return int(self._size_cache.get(repo_id.lower(), 0))

    def hardware_info(self, refresh: bool = False) -> dict[str, Any]:
        if refresh or self._hw_cache is None:
            self._hw_cache = detect_hardware_budget(refresh=True) if refresh else detect_hardware_budget()
        return self._hw_cache

    def _load_installed_raw(self) -> list[dict[str, Any]]:
        if not self.installed_file.is_file():
            return []
        try:
            data = json.loads(self.installed_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_installed_raw(self, items: list[dict[str, Any]]) -> None:
        self.models_root.mkdir(parents=True, exist_ok=True)
        tmp = self.installed_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.installed_file)
        self._installed_mtime_ns = -1

    @staticmethod
    def _extract_gguf_rel_subpath(raw_path: str) -> str:
        """从旧绝对路径中提取相对于 models/gguf/ 的子路径，供目录迁移后自动重定位。"""
        norm = str(raw_path or "").replace("\\", "/")
        marker = "/models/gguf/"
        idx = norm.rfind(marker)
        if idx >= 0:
            return norm[idx + len(marker):].lstrip("/")
        return ""

    def _resolve_stored_file(self, raw_path: str, rel_hint: str = "") -> Optional[Path]:
        if raw_path:
            p = Path(raw_path)
            if p.is_file() and p.stat().st_size > 0:
                return p
        for cand_rel in (rel_hint, self._extract_gguf_rel_subpath(raw_path)):
            if cand_rel:
                rebased = self.models_root / cand_rel
                if rebased.is_file() and rebased.stat().st_size > 0:
                    return rebased
        return None

    def list_installed_models(self) -> list[dict[str, Any]]:
        with self._lock:
            cur_mtime = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            if (
                cur_mtime == self._installed_mtime_ns
                and (not self._installed_cache or all(Path(str(x.get("model_path") or "")).is_file() for x in self._installed_cache))
            ):
                for cached_it in self._installed_cache:
                    cached_it["missing_shards"] = check_missing_gguf_shards(
                        str(cached_it.get("model_path") or ""), cached_it
                    )
                return list(self._installed_cache)

            raw = self._load_installed_raw()
            valid: list[dict[str, Any]] = []
            changed = False
            for item in raw:
                mp = self._resolve_stored_file(
                    str(item.get("model_path") or ""),
                    str(item.get("rel_model_path") or ""),
                )
                if mp is not None:
                    if str(mp) != str(item.get("model_path") or ""):
                        item["model_path"] = str(mp)
                        changed = True
                    # 同步重定位分卷列表
                    old_shards = list(item.get("shard_paths") or [])
                    if old_shards:
                        new_shards: list[str] = []
                        for sp in old_shards:
                            rp = self._resolve_stored_file(str(sp))
                            new_shards.append(str(rp) if rp is not None else str(sp))
                        if new_shards != old_shards:
                            item["shard_paths"] = new_shards
                            changed = True
                    mm = str(item.get("mmproj_path") or "")
                    if mm or item.get("rel_mmproj_path"):
                        mm_resolved = self._resolve_stored_file(mm, str(item.get("rel_mmproj_path") or ""))
                        new_mm = str(mm_resolved) if mm_resolved is not None else ""
                        if new_mm != mm:
                            item["mmproj_path"] = new_mm
                            changed = True
                    for aux_key, rel_key in (
                        ("ple_path", "rel_ple_path"),
                        ("vae_path", "rel_vae_path"),
                        ("audio_vae_path", "rel_audio_vae_path"),
                        ("te_path", "rel_te_path"),
                        ("llm_vision_path", "rel_llm_vision_path"),
                        ("embeddings_connectors_path", "rel_embeddings_connectors_path"),
                        ("clip_l_path", "rel_clip_l_path"),
                        ("clip_g_path", "rel_clip_g_path"),
                        ("clip_vision_path", "rel_clip_vision_path"),
                    ):
                        raw_aux = str(item.get(aux_key) or "")
                        if raw_aux or item.get(rel_key):
                            aux_res = self._resolve_stored_file(raw_aux, str(item.get(rel_key) or ""))
                            new_aux = str(aux_res) if aux_res is not None else ""
                            if new_aux != raw_aux:
                                item[aux_key] = new_aux
                                changed = True
                    # 自动纠正历史版本误标为 chat 的已安装模型（如 MiniMax-H3 / MiniMax-H3-Image），尊重用户手动指定的能力类型
                    if str(item.get("capability") or "chat") == "chat" and not item.get("capability_manual"):
                        probe_name = f"{item.get('repo_id') or ''} {mp.stem}"
                        live_m = inspect_gguf_file(mp) if mp.is_file() else {}
                        eff_m = (
                            {**(item.get("gguf_meta") or {}), **live_m}
                            if live_m.get("valid_gguf")
                            else (item.get("gguf_meta") if isinstance(item.get("gguf_meta"), dict) else None)
                        )
                        mm_cur = str(item.get("mmproj_path") or "").strip()
                        has_mm_f = bool(mm_cur and Path(mm_cur).is_file())
                        live_mm = inspect_gguf_file(Path(mm_cur)) if has_mm_f else None
                        re_cap = resolve_dynamic_capability(
                            probe_name,
                            main_meta=eff_m,
                            mmproj_meta=live_mm,
                            has_mmproj_file=has_mm_f,
                        )
                        if re_cap in _SPECIFIC_MODAL_CAPABILITIES:
                            item["capability"] = re_cap
                            changed = True
                    # 自动纠偏历史版本将 audio_vae 误绑到视觉 vae_path 或主模型 diffusion_layout 误标为 vae 的记录，并零流量绑定本地已就绪的共享组件
                    if str(item.get("capability") or "") in ("image_gen", "video_gen"):
                        cur_vae_p = str(item.get("vae_path") or "").strip()
                        if cur_vae_p and (_is_audio_vae_name(cur_vae_p) or "minimax_h3_sol_vae" in cur_vae_p.lower()):
                            if _is_audio_vae_name(cur_vae_p) and not str(item.get("audio_vae_path") or "").strip():
                                item["audio_vae_path"] = cur_vae_p
                                try:
                                    item["rel_audio_vae_path"] = Path(cur_vae_p).relative_to(self.models_root).as_posix()
                                except ValueError:
                                    item["rel_audio_vae_path"] = str(item.get("rel_vae_path") or "")
                            item["vae_path"] = ""
                            item["rel_vae_path"] = ""
                            changed = True

                        cur_gmeta = item.get("gguf_meta") if isinstance(item.get("gguf_meta"), dict) else {}
                        if (
                            cur_gmeta.get("diffusion_layout") == "vae"
                            or "tensor_family" not in cur_gmeta
                            or "qwen_image_v21" not in cur_gmeta
                        ):
                            refreshed_m = inspect_gguf_file(mp) if mp.is_file() else {}
                            if refreshed_m.get("valid_gguf"):
                                item["gguf_meta"] = {**cur_gmeta, **refreshed_m}
                                cur_gmeta = item["gguf_meta"]
                                changed = True

                        ext_c = resolve_external_diffusion_companions(
                            str(item.get("repo_id") or ""),
                            mp.name,
                            architecture=str(cur_gmeta.get("architecture") or ""),
                            tensor_family=str(cur_gmeta.get("tensor_family") or ""),
                            qwen_image_v21=bool(cur_gmeta.get("qwen_image_v21")),
                        )
                        if ext_c:
                            shared_dir = self.models_root / "_shared_aux"
                            for s_key, p_field, r_field in (
                                ("vae", "vae_path", "rel_vae_path"),
                                ("audio_vae", "audio_vae_path", "rel_audio_vae_path"),
                                ("te", "te_path", "rel_te_path"),
                                ("llm_vision", "llm_vision_path", "rel_llm_vision_path"),
                                ("embeddings_connectors", "embeddings_connectors_path", "rel_embeddings_connectors_path"),
                                ("clip_l", "clip_l_path", "rel_clip_l_path"),
                                ("clip_vision", "clip_vision_path", "rel_clip_vision_path"),
                            ):
                                if str(item.get(p_field) or "").strip():
                                    continue
                                c_obj = ext_c.get(s_key)
                                if not isinstance(c_obj, dict) or not c_obj.get("path"):
                                    continue
                                fn = Path(str(c_obj["path"])).name
                                exp_b = int(c_obj.get("size") or 0)
                                for cand_d in (mp.parent, shared_dir):
                                    cand_f = cand_d / fn
                                    if self._is_ready_weight_file(cand_f, exp_b, is_shared_aux=True):
                                        item[p_field] = str(cand_f)
                                        try:
                                            item[r_field] = cand_f.relative_to(self.models_root).as_posix()
                                        except ValueError:
                                            item[r_field] = ""
                                        if s_key == "te" and ext_c.get("te_kind") and not item.get("te_kind"):
                                            item["te_kind"] = str(ext_c["te_kind"])
                                        changed = True
                                        break

                    item["missing_shards"] = check_missing_gguf_shards(str(item.get("model_path") or ""), item)
                    item["io_modalities"] = resolve_model_io_modalities(item)
                    item["reference_policy"] = resolve_model_reference_policy(item)
                    valid.append(item)
                else:
                    changed = True
            if changed:
                self._save_installed_raw(valid)
                cur_mtime = self.installed_file.stat().st_mtime_ns if self.installed_file.is_file() else 0
            self._installed_cache = valid
            self._installed_mtime_ns = cur_mtime
            return list(valid)

    def get_installed_model(self, model_id: str) -> Optional[dict[str, Any]]:
        for m in self.list_installed_models():
            if m.get("id") == model_id:
                return m
        return None

    def update_installed_model_capability(self, model_id: str, capability: str) -> bool:
        """允许为自定义/微调模型手动修正模态用途（如将通用 LLM 切换为 svg 矢量图标模式）。"""
        with self._lock:
            items = self._load_installed_raw()
            updated = False
            for item in items:
                if item.get("id") == model_id:
                    item["capability"] = capability
                    item["capability_manual"] = True
                    updated = True
                    break
            if updated:
                self._save_installed_raw(items)
            return updated

    def total_disk_usage_bytes(self) -> int:
        total = 0
        if self.models_root.is_dir():
            for f in self.models_root.rglob("*"):
                if f.is_file():
                    total += f.stat().st_size
        return total

    def delete_installed_model(self, model_id: str, *, active_model_id: str = "") -> bool:
        if active_model_id and model_id == active_model_id:
            raise RuntimeError("该模型正在运行中，请先点击「卸载显存」后再删除")
        with self._lock:
            t = self.tasks.get(model_id)
            if t and t.state in ("queued", "downloading"):
                raise RuntimeError("该模型正在下载中，请先暂停或取消下载")
            items = self._load_installed_raw()
            target = next((x for x in items if x.get("id") == model_id), None)
            if target is None:
                return False
            remaining = [x for x in items if x.get("id") != model_id]
            if target.get("managed", True):
                def _record_files(rec_obj: dict[str, Any]) -> tuple[str, ...]:
                    return (
                        *(rec_obj.get("shard_paths") or [rec_obj.get("model_path")]),
                        *(rec_obj.get("alias_backing_paths") or []),
                        rec_obj.get("mmproj_path") or "",
                        rec_obj.get("ple_path") or "",
                        rec_obj.get("vae_path") or "",
                        rec_obj.get("audio_vae_path") or "",
                        rec_obj.get("te_path") or "",
                        rec_obj.get("llm_vision_path") or "",
                        rec_obj.get("embeddings_connectors_path") or "",
                        rec_obj.get("clip_l_path") or "",
                        rec_obj.get("clip_g_path") or "",
                        rec_obj.get("clip_vision_path") or "",
                    )

                models_root_res = self.models_root.resolve()
                remaining_raw: set[Path] = set()
                remaining_resolved: set[Path] = set()
                for o in remaining:
                    for op_str in _record_files(o):
                        if not op_str:
                            continue
                        try:
                            remaining_raw.add(Path(os.path.abspath(str(op_str))))
                            remaining_resolved.add(Path(str(op_str)).resolve())
                        except Exception:
                            pass

                for p_str in _record_files(target):
                    if not p_str:
                        continue
                    p = Path(str(p_str))
                    p_abs = Path(os.path.abspath(str(p_str)))
                    # 保护被其他已安装量化版本共用的 mmproj / VAE / 编码器 / alias 底层目标文件
                    if p.is_symlink():
                        tgt_res = p.resolve()
                        if p.parent.resolve().is_relative_to(models_root_res) and p_abs not in remaining_raw:
                            p.unlink(missing_ok=True)
                        if (
                            tgt_res.is_file()
                            and tgt_res.is_relative_to(models_root_res)
                            and tgt_res not in remaining_resolved
                            and tgt_res not in remaining_raw
                        ):
                            tgt_res.unlink(missing_ok=True)
                    elif p.is_file():
                        p_res = p.resolve()
                        if (
                            p_res.is_relative_to(models_root_res)
                            and p_res not in remaining_resolved
                            and p_res not in remaining_raw
                        ):
                            p.unlink(missing_ok=True)
                parent_dir = Path(str(target.get("model_path", ""))).parent
                if (
                    parent_dir.is_dir()
                    and parent_dir != self.models_root
                    and parent_dir.resolve().is_relative_to(models_root_res)
                    and not any(parent_dir.iterdir())
                ):
                    parent_dir.rmdir()
            self._save_installed_raw(remaining)
            return True

    def import_local_gguf(
        self,
        model_path: Path,
        *,
        mmproj_path: Optional[Path] = None,
        capability: str = "auto",
    ) -> dict[str, Any]:
        """零拷贝挂载本机已有的 .gguf 文件（不重复复制占用磁盘）。"""
        mp = Path(model_path).expanduser().resolve()
        if not mp.is_file() or mp.suffix.lower() != ".gguf":
            raise ValueError("请选择有效的 .gguf 模型文件")

        main_meta = inspect_gguf_file(mp)
        if main_meta.get("aux_role") == "ple" or _is_ple_or_ngram_gguf(mp.name):
            raise ValueError(
                f"所选文件 ({mp.name}) 为附属 PLE/Engram 词表分片，不能单独运行；请选择主模型权重 .gguf 文件（同目录下的词表与 mmproj 会自动配对挂载）。"
            )

        mmp_str = ""
        ple_str = ""
        vae_str = ""
        te_str = ""
        te_kind = ""
        clip_l_str = ""
        clip_g_str = ""
        clip_vis_str = ""

        siblings = sorted(p for p in mp.parent.glob("*.gguf") if p.is_file() and p != mp)
        if mmproj_path:
            mmp = Path(mmproj_path).expanduser().resolve()
            if mmp.is_file():
                mmp_str = str(mmp)
        if not mmp_str:
            mmp_str = str(select_sibling_projector(mp, siblings) or "")

        for sib in siblings:
            s_low = sib.name.lower()
            s_meta = inspect_gguf_file(sib)
            role = s_meta.get("aux_role") or ""
            if role.startswith("mmproj") or "mmproj" in s_low:
                continue
            elif not main_meta.get("has_embedded_ple") and not ple_str and (role == "ple" or _is_ple_or_ngram_gguf(s_low)):
                ple_str = str(sib)
            elif not vae_str and (role == "vae" or "vae" in s_low or s_low.startswith(("ae-", "ae_", "ae."))):
                vae_str = str(sib)
            elif not clip_vis_str and (role == "clip_vision" or "clip_vision" in s_low or "clip-vision" in s_low):
                clip_vis_str = str(sib)
            elif not clip_l_str and (role == "clip_l" or "clip_l" in s_low or "clip-l" in s_low):
                clip_l_str = str(sib)
            elif not clip_g_str and (role == "clip_g" or "clip_g" in s_low or "clip-g" in s_low):
                clip_g_str = str(sib)
            elif not te_str and (
                role == "t5xxl"
                or any(k in s_low for k in ("umt5", "t5xxl", "t5-v1_1", "t5_v1_1", "qwen_3_4b", "qwen2.5-vl", "mistral-small"))
            ):
                te_str = str(sib)
                te_kind = "llm" if any(k in s_low for k in ("qwen", "mistral", "llama")) and role != "t5xxl" else "t5xxl"

        mm_meta = inspect_gguf_file(Path(mmp_str)) if mmp_str else {}
        if capability and capability != "auto":
            cap = capability
        else:
            cap = resolve_dynamic_capability(
                f"{mp.parent.name}/{mp.stem}",
                main_meta=main_meta,
                mmproj_meta=mm_meta,
                has_mmproj_file=bool(mmp_str),
            )

        quant, _, _ = extract_quant_label(mp.name)
        aux_paths = [p for p in (mmp_str, ple_str, vae_str, te_str, clip_l_str, clip_g_str, clip_vis_str) if p]
        sz = mp.stat().st_size + sum(Path(ap).stat().st_size for ap in aux_paths if Path(ap).is_file())
        entry_id = f"local:{mp.stem}"
        with self._lock:
            existing_items = self._load_installed_raw()
            clash = next(
                (
                    x for x in existing_items
                    if x.get("id") == entry_id
                    and str(Path(str(x.get("model_path") or "")).resolve()) != str(mp)
                ),
                None,
            )
            if clash is not None:
                short_h = hashlib.sha256(str(mp).encode("utf-8")).hexdigest()[:8]
                entry_id = f"local:{mp.stem}:{short_h}"

        record = {
            "id": entry_id,
            "title": mp.stem,
            "repo_id": mp.parent.name,
            "source": "local",
            "capability": cap,
            "capability_manual": bool(capability and capability != "auto"),
            "quant": quant,
            "model_path": str(mp),
            "shard_paths": [str(mp)],
            "mmproj_path": mmp_str,
            "ple_path": ple_str,
            "vae_path": vae_str,
            "te_path": te_str,
            "te_kind": te_kind,
            "clip_l_path": clip_l_str,
            "clip_g_path": clip_g_str,
            "clip_vision_path": clip_vis_str,
            "gguf_meta": {
                "_probed": True,
                "valid_gguf": bool(main_meta.get("valid_gguf")),
                "architecture": main_meta.get("architecture", ""),
                "context_length": main_meta.get("context_length", 0),
                "has_chat_template": main_meta.get("has_chat_template", False),
                "supports_thinking_kwarg": main_meta.get("supports_thinking_kwarg", False),
                "has_audio_encoder": bool(mm_meta.get("has_audio_encoder")),
                "has_gen_audio_encoder": bool(mm_meta.get("has_gen_audio_encoder")),
                "has_input_audio_encoder": bool(mm_meta.get("has_input_audio_encoder")),
                "has_speaker_encoder": bool(mm_meta.get("has_speaker_encoder") or main_meta.get("has_speaker_encoder")),
                "diffusion_layout": main_meta.get("diffusion_layout", ""),
                "tensor_family": main_meta.get("tensor_family", ""),
                "has_guidance_embed": main_meta.get("has_guidance_embed", False),
                "languages": mm_meta.get("languages") or main_meta.get("languages") or [],
                "embedded_voices": mm_meta.get("embedded_voices") or main_meta.get("embedded_voices") or [],
                "default_voice": mm_meta.get("default_voice") or main_meta.get("default_voice") or "",
            },
            "size_bytes": sz,
            "remote_sha256": "",
            "update_available": False,
            "managed": False,
            "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        record["io_modalities"] = resolve_model_io_modalities(record)
        record["reference_policy"] = resolve_model_reference_policy(record)
        with self._lock:
            items = [x for x in self._load_installed_raw() if x.get("id") != entry_id]
            items.insert(0, record)
            self._save_installed_raw(items)
        return record

    def scan_external_gguf_candidates(self) -> list[Path]:
        """扫描本机常见模型目录（如 ~/.lmstudio/models）供一键零拷贝导入。"""
        home = Path.home()
        roots = [
            home / ".lmstudio" / "models",
            home / ".cache" / "lm-studio" / "models",
        ]
        already = {str(Path(m["model_path"]).resolve()) for m in self.list_installed_models()}
        found: list[Path] = []
        for r in roots:
            if not r.is_dir():
                continue
            for p in r.rglob("*.gguf"):
                if _is_auxiliary_gguf(p.name):
                    continue
                m_sh = _SHARD_RE.match(p.name)
                if m_sh and int(m_sh.group(2)) != 1:
                    continue
                rp = str(p.resolve())
                if rp not in already:
                    found.append(p)
                if len(found) >= 30:
                    return found
        return found
