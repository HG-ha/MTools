# -*- coding: utf-8 -*-
"""GGUF 权重断点续传下载与扩散配套组件自动拉取 Mixin。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import threading
import time
import uuid
from typing import Any, Callable, Optional
from urllib.parse import quote
from ._compat import httpx, resolve_external_diffusion_companions
from .catalog import _is_audio_vae_name, _is_ple_or_ngram_gguf, _is_visual_vae_name
from .inspector import inspect_gguf_file, resolve_dynamic_capability
from .installed_mixin import GgufDownloadTask
from .remote_feed_mixin import _is_valid_repo_id


_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _get_path_lock(path: Path) -> threading.Lock:
    key = str(path.resolve(strict=False))
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PATH_LOCKS[key] = lk
        return lk


def _acquire_path_lock(lk: threading.Lock, cancel_event: Optional[threading.Event] = None) -> None:
    while not lk.acquire(timeout=0.2):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("已取消下载")


def _validated_alias_file(f_dir: Path, raw_fname: str, save_as_name: str) -> Optional[Path]:
    sa = str(save_as_name or "").strip()
    if not sa or sa == raw_fname:
        return None
    if (
        sa != Path(sa).name
        or "/" in sa
        or "\\" in sa
        or sa in (".", "..")
        or ".." in Path(sa).parts
    ):
        raise ValueError(f"非法的别名文件名: {sa}")
    base_res = f_dir.resolve()
    cand = f_dir / sa
    if cand.parent.resolve() != base_res:
        raise ValueError(f"别名文件路径越界: {sa}")
    if not cand.resolve(strict=False).is_relative_to(base_res):
        if cand.is_symlink():
            return cand
        raise ValueError(f"别名文件路径越界: {sa}")
    return cand


class GgufDownloadMixin:
    """HTTP Range 断点续传下载、上游修订检测与跨仓配套组件自动补齐。"""

    @staticmethod
    def _extract_http_total_size(resp: Any, req_offset: int = 0) -> int:
        """从 HTTP 200 / 206 / 416 响应头提取服务端真实文件总字节数（优先信任 Content-Range /TOTAL）。"""
        headers = getattr(resp, "headers", None) or {}
        cr = str(headers.get("content-range") or headers.get("Content-Range") or "").strip()
        if "/" in cr:
            tail = cr.rsplit("/", 1)[-1].strip()
            if tail.isdigit():
                tot = int(tail)
                if tot > 0:
                    return tot
        status = int(getattr(resp, "status_code", 0) or 0)
        enc = str(headers.get("content-encoding") or headers.get("Content-Encoding") or "").strip().lower()
        if not enc or enc == "identity":
            cl = str(headers.get("content-length") or headers.get("Content-Length") or "").strip()
            if cl.isdigit():
                cl_val = int(cl)
                if status == 200 and cl_val > 0:
                    return cl_val
                if status == 206 and cl_val > 0:
                    return req_offset + cl_val
        return 0

    @staticmethod
    def _is_ready_weight_file(path: Path, expected_sz: int, *, is_shared_aux: bool = False) -> bool:
        """校验本地权重文件是否已完整就绪；共享外部配套组件允许上游修订后的合法 GGUF/Safetensors 体积漂移。"""
        if not path.is_file():
            return False
        st_sz = path.stat().st_size
        if st_sz <= 0:
            return False
        if expected_sz <= 0 or st_sz == expected_sz:
            return True
        if is_shared_aux and st_sz >= 1024 * 1024:
            try:
                with path.open("rb") as fh:
                    head = fh.read(8)
                if head[:4] == b"GGUF":
                    return True
                if path.suffix.lower() == ".safetensors" and len(head) == 8:
                    hdr_len = int.from_bytes(head, "little", signed=False)
                    if 8 <= hdr_len <= min(st_sz - 8, 64 * 1024 * 1024):
                        return True
            except Exception:
                pass
        return False

    def _build_download_urls(self, repo_id: str, rel_path: str, source: str) -> list[str]:
        encoded_path = "/".join(quote(seg, safe="") for seg in rel_path.split("/"))
        ms_url = f"https://www.modelscope.cn/models/{repo_id}/resolve/master/{encoded_path}"
        hf_urls = [f"{host}/{repo_id}/resolve/main/{encoded_path}" for host in self._get_hf_hosts()]
        if source == "modelscope":
            return [ms_url, *hf_urls]
        return [hf_urls[0], ms_url, *hf_urls[1:]]

    def start_variant_download(
        self,
        repo_id: str,
        variant: dict[str, Any],
        *,
        source: str = "modelscope",
        capability: str = "chat",
        on_update: Optional[Callable[[GgufDownloadTask], None]] = None,
    ) -> GgufDownloadTask:
        if not _is_valid_repo_id(repo_id):
            raise ValueError(f"非法的仓库标识: {repo_id}")
        slug = re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id)
        dest_dir = self.models_root / slug
        if not dest_dir.resolve(strict=False).is_relative_to(self.models_root.resolve()):
            raise ValueError(f"非法的模型目录路径: {repo_id}")

        quant = str(variant["quant"])
        model_id = f"{repo_id}:{quant}"
        with self._lock:
            existing = self.tasks.get(model_id)
            if existing and existing.state in ("queued", "downloading"):
                return existing
            task = GgufDownloadTask(
                task_id=uuid.uuid4().hex[:8],
                model_id=model_id,
                title=f"{repo_id.split('/')[-1]} ({quant})",
                total_bytes=int(variant.get("total_bytes") or 0),
                repo_id=repo_id,
                quant=quant,
                source=source,
                capability=capability,
                variant=dict(variant),
            )
            self.tasks[model_id] = task
            self._save_unfinished_tasks_unlocked()

        def _worker() -> None:
            dest_dir.mkdir(parents=True, exist_ok=True)
            if not dest_dir.resolve().is_relative_to(self.models_root.resolve()):
                raise ValueError(f"非法的模型目录路径: {repo_id}")
            shared_dir = self.models_root / "_shared_aux"

            def _dir_for(fm: dict[str, Any]) -> Path:
                if fm.get("shared"):
                    shared_dir.mkdir(parents=True, exist_ok=True)
                    return shared_dir
                return dest_dir

            all_files = list(variant["files"])
            te_kind = str(variant.get("te_kind") or "")
            aux_slots: list[tuple[str, dict[str, Any]]] = []
            for slot_key in ("mmproj", "ple", "vae", "audio_vae", "te", "llm_vision", "embeddings_connectors", "clip_l", "clip_g", "clip_vision"):
                slot_obj = variant.get(slot_key)
                if slot_obj:
                    aux_slots.append((slot_key, slot_obj))
            for _, info_obj in aux_slots:
                all_files.append(info_obj)

            task.part_files = [str(_dir_for(fm) / f"{Path(str(fm['path'])).name}.part") for fm in all_files]
            task.state = "downloading"
            last_notify = 0.0
            last_persist = 0.0

            def _emit(force: bool = False) -> None:
                nonlocal last_notify, last_persist
                now = time.monotonic()
                if force or (now - last_persist) >= 3.0:
                    last_persist = now
                    with self._lock:
                        self._save_unfinished_tasks_unlocked()
                if force or (now - last_notify) >= 0.18:
                    last_notify = now
                    if on_update:
                        try:
                            on_update(task)
                        except Exception:
                            pass
                    self._notify_task_listeners(task)

            try:
                existing_at: list[int] = []
                for fm in all_files:
                    f_dir = _dir_for(fm)
                    rf_name = Path(str(fm["path"])).name
                    exp_b = int(fm.get("size") or 0)
                    sa_name = str(fm.get("save_as") or "").strip()
                    ff = f_dir / rf_name
                    af = _validated_alias_file(f_dir, rf_name, sa_name)
                    pf = f_dir / f"{rf_name}.part"
                    is_shared_fm = bool(fm.get("shared"))
                    if self._is_ready_weight_file(ff, exp_b, is_shared_aux=is_shared_fm):
                        existing_at.append(ff.stat().st_size)
                    elif af is not None and af.resolve(strict=False).is_relative_to(f_dir.resolve()) and self._is_ready_weight_file(af, exp_b, is_shared_aux=is_shared_fm):
                        existing_at.append(af.stat().st_size)
                    elif pf.is_file():
                        existing_at.append(pf.stat().st_size)
                    else:
                        existing_at.append(0)
                suffix_ready = [sum(existing_at[i + 1:]) for i in range(len(all_files))]

                completed_prior = 0
                final_paths: list[Path] = []
                alias_backing_paths: list[str] = []
                for idx, f_meta in enumerate(all_files):
                    later_ready = suffix_ready[idx]
                    if task.cancel_event.is_set():
                        raise InterruptedError()
                    f_dir = _dir_for(f_meta)
                    rel_path = str(f_meta["path"])
                    expected_sz = int(f_meta.get("size") or 0)
                    is_shared_aux = bool(f_meta.get("shared"))
                    raw_fname = Path(rel_path).name
                    save_as_name = str(f_meta.get("save_as") or "").strip()
                    fname = raw_fname
                    final_file = f_dir / raw_fname
                    alias_file = _validated_alias_file(f_dir, raw_fname, save_as_name)
                    part_file = f_dir / f"{raw_fname}.part"

                    def _ensure_alias_link(src_p: Path, dst_p: Optional[Path]) -> Path:
                        if dst_p is None or dst_p == src_p:
                            return src_p
                        base_res = f_dir.resolve()
                        if dst_p.resolve(strict=False).is_relative_to(base_res) and self._is_ready_weight_file(dst_p, expected_sz, is_shared_aux=is_shared_aux):
                            return dst_p
                        if dst_p.is_symlink() or dst_p.is_file():
                            dst_p.unlink(missing_ok=True)
                        try:
                            dst_p.symlink_to(src_p.name)
                            if not dst_p.resolve().is_relative_to(base_res):
                                dst_p.unlink(missing_ok=True)
                                raise ValueError(f"别名符号链接越界: {dst_p.name}")
                            return dst_p
                        except OSError:
                            try:
                                os.link(src_p, dst_p)
                                return dst_p
                            except OSError:
                                tmp_copy = dst_p.with_name(f"{dst_p.name}.copytmp")
                                try:
                                    shutil.copy2(src_p, tmp_copy)
                                    tmp_copy.replace(dst_p)
                                except Exception:
                                    tmp_copy.unlink(missing_ok=True)
                                    raise
                                return dst_p

                    path_lk = _get_path_lock(part_file)
                    _acquire_path_lock(path_lk, task.cancel_event)
                    try:
                        if self._is_ready_weight_file(final_file, expected_sz, is_shared_aux=is_shared_aux):
                            linked_target = _ensure_alias_link(final_file, alias_file)
                            if alias_file is not None and linked_target != final_file:
                                alias_backing_paths.append(str(final_file))
                            completed_prior += linked_target.stat().st_size
                            final_paths.append(linked_target)
                            task.downloaded_bytes = completed_prior + later_ready
                            if task.total_bytes > 0:
                                task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                            _emit()
                            continue
                        if (
                            alias_file is not None
                            and alias_file.resolve(strict=False).is_relative_to(f_dir.resolve())
                            and self._is_ready_weight_file(alias_file, expected_sz, is_shared_aux=is_shared_aux)
                        ):
                            if alias_file.is_symlink():
                                tgt_res = alias_file.resolve()
                                if tgt_res.is_file() and tgt_res.is_relative_to(f_dir.resolve()):
                                    alias_backing_paths.append(str(tgt_res))
                            elif final_file.is_file() and final_file != alias_file:
                                alias_backing_paths.append(str(final_file))
                            completed_prior += alias_file.stat().st_size
                            final_paths.append(alias_file)
                            task.downloaded_bytes = completed_prior + later_ready
                            if task.total_bytes > 0:
                                task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                            _emit()
                            continue

                        f_repo_id = str(f_meta.get("repo_id") or repo_id)
                        f_source = str(f_meta.get("source") or source)
                        urls = self._build_download_urls(f_repo_id, rel_path, f_source)
                        file_ok = False
                        last_err: Exception | None = None
                        size_adjusted = False
                        for cand_url in urls:
                            if file_ok:
                                break
                            for _attempt_on_url in range(3):
                                if task.cancel_event.is_set():
                                    raise InterruptedError()
                                offset = part_file.stat().st_size if part_file.is_file() else 0
                                headers = {"User-Agent": "MTools-Desktop"}
                                if offset > 0:
                                    headers["Range"] = f"bytes={offset}-"
                                made_progress = False
                                hard_skip_url = False
                                try:
                                    with httpx.Client(follow_redirects=True, timeout=45.0, headers=headers) as client:
                                        with client.stream("GET", cand_url) as resp:
                                            srv_total = self._extract_http_total_size(resp, offset)
                                            if resp.status_code == 416:
                                                auth_sz = srv_total if srv_total > 1024 else expected_sz
                                                if auth_sz > 0 and offset == auth_sz:
                                                    part_file.replace(final_file)
                                                    file_ok = True
                                                    break
                                                if offset > 0:
                                                    # 本地残留 .part 超出或与上游新版大小不一致，清理后从 0 重新拉取
                                                    part_file.unlink(missing_ok=True)
                                                    made_progress = True
                                                    continue
                                                hard_skip_url = True
                                                break
                                            if resp.status_code not in (200, 206):
                                                hard_skip_url = True
                                                break
                                            if srv_total > 1024 and expected_sz > 0 and srv_total != expected_sz and not size_adjusted:
                                                task.total_bytes = max(1, task.total_bytes + (srv_total - expected_sz))
                                                expected_sz = srv_total
                                                size_adjusted = True
                                            elif srv_total > 1024 and expected_sz <= 0:
                                                expected_sz = srv_total
                                            mode = "ab" if resp.status_code == 206 and offset > 0 else "wb"
                                            if mode == "wb":
                                                offset = 0
                                            t_window = time.monotonic()
                                            bytes_window = 0
                                            cur_file_bytes = offset
                                            with part_file.open(mode) as fh:
                                                for chunk in resp.iter_bytes(131072):
                                                    if task.cancel_event.is_set():
                                                        raise InterruptedError()
                                                    fh.write(chunk)
                                                    n = len(chunk)
                                                    if n > 0:
                                                        made_progress = True
                                                    cur_file_bytes += n
                                                    bytes_window += n
                                                    task.downloaded_bytes = completed_prior + cur_file_bytes + later_ready
                                                    if task.total_bytes > 0:
                                                        task.progress = min(0.99, task.downloaded_bytes / task.total_bytes)
                                                    dt = time.monotonic() - t_window
                                                    if dt >= 0.4:
                                                        task.speed_mbps = round((bytes_window / 1048576.0) / dt, 1)
                                                        t_window = time.monotonic()
                                                        bytes_window = 0
                                                    task.message = (
                                                        f"[{idx + 1}/{len(all_files)}] {fname} · "
                                                        f"{task.downloaded_bytes / (1024 ** 3):.2f} / {max(task.total_bytes, 1) / (1024 ** 3):.2f} GB"
                                                        + (f" ({task.speed_mbps} MB/s)" if task.speed_mbps > 0 else "")
                                                    )
                                                    _emit()
                                    actual_sz = part_file.stat().st_size if part_file.is_file() else 0
                                    auth_expected = srv_total if srv_total > 1024 else expected_sz
                                    if actual_sz == 0 or (auth_expected > 0 and actual_sz != auth_expected):
                                        raise RuntimeError("连接中断，支持点击继续断点续传")
                                    part_file.replace(final_file)
                                    file_ok = True
                                    break
                                except InterruptedError:
                                    raise
                                except Exception as exc:
                                    last_err = exc
                                    if hard_skip_url or not made_progress:
                                        break
                                    continue

                        if not file_ok:
                            raise RuntimeError(
                                f"魔搭社区与 HuggingFace 国内镜像 ({self.get_hf_mirror_url()}) 均无法下载该文件，请检查网络/代理或在「服务设置」更换 HF 镜像站后点击「继续下载」（断点进度已保留）。"
                                + (f" 详情：{last_err}" if last_err else "")
                            )
                        linked_final = _ensure_alias_link(final_file, alias_file)
                        if alias_file is not None and linked_final != final_file:
                            alias_backing_paths.append(str(final_file))
                        completed_prior += linked_final.stat().st_size
                        final_paths.append(linked_final)
                    finally:
                        path_lk.release()

                shard_count = len(variant["files"])
                main_shards = [str(p) for p in final_paths[:shard_count]]
                aux_saved: dict[str, Path] = {}
                for slot_idx, (slot_name, _) in enumerate(aux_slots):
                    if shard_count + slot_idx < len(final_paths):
                        aux_saved[slot_name] = final_paths[shard_count + slot_idx]

                mmproj_saved = str(aux_saved["mmproj"]) if "mmproj" in aux_saved else ""
                ple_saved = str(aux_saved["ple"]) if "ple" in aux_saved else ""
                if not ple_saved:
                    for bp in alias_backing_paths:
                        if _is_ple_or_ngram_gguf(Path(bp).name):
                            ple_saved = bp
                            break
                alias_backing_unique = sorted(set(alias_backing_paths))
                vae_saved = str(aux_saved["vae"]) if "vae" in aux_saved else ""
                audio_vae_saved = str(aux_saved["audio_vae"]) if "audio_vae" in aux_saved else ""
                te_saved = str(aux_saved["te"]) if "te" in aux_saved else ""
                llm_vis_saved = str(aux_saved["llm_vision"]) if "llm_vision" in aux_saved else ""
                connectors_saved = str(aux_saved["embeddings_connectors"]) if "embeddings_connectors" in aux_saved else ""
                clip_l_saved = str(aux_saved["clip_l"]) if "clip_l" in aux_saved else ""
                clip_g_saved = str(aux_saved["clip_g"]) if "clip_g" in aux_saved else ""
                clip_vis_saved = str(aux_saved["clip_vision"]) if "clip_vision" in aux_saved else ""

                main_meta = inspect_gguf_file(Path(main_shards[0]))
                mm_meta = inspect_gguf_file(Path(mmproj_saved)) if mmproj_saved else {}
                final_cap = resolve_dynamic_capability(
                    f"{repo_id} {Path(main_shards[0]).stem}",
                    main_meta=main_meta,
                    mmproj_meta=mm_meta,
                    has_mmproj_file=bool(mmproj_saved),
                ) if capability in ("", "auto", "chat") else capability

                def _rel_or_empty(p_str: str) -> str:
                    if not p_str:
                        return ""
                    try:
                        return Path(p_str).relative_to(self.models_root).as_posix()
                    except ValueError:
                        return ""

                record = {
                    "id": model_id,
                    "title": f"{repo_id.split('/')[-1]} ({quant})",
                    "repo_id": repo_id,
                    "source": source,
                    "capability": final_cap,
                    "quant": quant,
                    "model_path": main_shards[0],
                    "rel_model_path": _rel_or_empty(main_shards[0]),
                    "shard_paths": main_shards,
                    "alias_backing_paths": alias_backing_unique,
                    "mmproj_path": mmproj_saved,
                    "rel_mmproj_path": _rel_or_empty(mmproj_saved),
                    "ple_path": ple_saved,
                    "rel_ple_path": _rel_or_empty(ple_saved),
                    "vae_path": vae_saved,
                    "rel_vae_path": _rel_or_empty(vae_saved),
                    "audio_vae_path": audio_vae_saved,
                    "rel_audio_vae_path": _rel_or_empty(audio_vae_saved),
                    "te_path": te_saved,
                    "rel_te_path": _rel_or_empty(te_saved),
                    "te_kind": te_kind,
                    "llm_vision_path": llm_vis_saved,
                    "rel_llm_vision_path": _rel_or_empty(llm_vis_saved),
                    "embeddings_connectors_path": connectors_saved,
                    "rel_embeddings_connectors_path": _rel_or_empty(connectors_saved),
                    "clip_l_path": clip_l_saved,
                    "rel_clip_l_path": _rel_or_empty(clip_l_saved),
                    "clip_g_path": clip_g_saved,
                    "rel_clip_g_path": _rel_or_empty(clip_g_saved),
                    "clip_vision_path": clip_vis_saved,
                    "rel_clip_vision_path": _rel_or_empty(clip_vis_saved),
                    "gguf_meta": {
                        "architecture": main_meta.get("architecture", ""),
                        "context_length": main_meta.get("context_length", 0),
                        "has_chat_template": main_meta.get("has_chat_template", False),
                        "supports_thinking_kwarg": main_meta.get("supports_thinking_kwarg", False),
                        "diffusion_layout": main_meta.get("diffusion_layout", ""),
                        "has_guidance_embed": main_meta.get("has_guidance_embed", False),
                        "languages": mm_meta.get("languages") or main_meta.get("languages") or [],
                        "embedded_voices": mm_meta.get("embedded_voices") or main_meta.get("embedded_voices") or [],
                        "default_voice": mm_meta.get("default_voice") or main_meta.get("default_voice") or "",
                    },
                    "size_bytes": completed_prior,
                    "remote_sha256": str(variant["files"][0].get("sha256") or ""),
                    "remote_rel_path": str(variant["files"][0].get("path") or ""),
                    "update_available": False,
                    "managed": True,
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                with self._lock:
                    items = [
                        x for x in self._load_installed_raw()
                        if x.get("id") != model_id
                        and not (
                            x.get("repo_id") == repo_id
                            and _is_ple_or_ngram_gguf(Path(str(x.get("model_path") or "")).name)
                        )
                    ]
                    items.insert(0, record)
                    self._save_installed_raw(items)

                if (
                    str(main_meta.get("architecture") or "").lower() == "kokoro"
                    or "kokoro" in repo_id.lower()
                ):
                    try:
                        from services._local_ai_engine.kokoro_g2p import resolve_kokoro_zh_lexicon_path

                        resolve_kokoro_zh_lexicon_path(self.data_dir, allow_download=True)
                    except Exception:
                        pass

                task.state = "complete"
                task.progress = 1.0
                task.message = "下载完成，可立即加载使用"
                _emit(force=True)
            except InterruptedError:
                task.state = "paused"
                task.message = "已暂停（已下载进度已保存，随时可续传）"
                _emit(force=True)
            except Exception as exc:
                task.state = "error"
                task.message = f"下载中断: {exc}"
                _emit(force=True)

        threading.Thread(target=_worker, daemon=True, name=f"gguf-dl-{task.task_id}").start()
        return task

    def pause_download(self, model_id: str) -> None:
        with self._lock:
            t = self.tasks.get(model_id)
            if t and t.state in ("queued", "downloading"):
                t.cancel_event.set()

    def resume_download(
        self,
        model_id: str,
        *,
        on_update: Optional[Callable[[GgufDownloadTask], None]] = None,
    ) -> Optional[GgufDownloadTask]:
        """从「我的模型」一键恢复任意已暂停或未完成的断点下载任务（若缺少远程分片清单则自动联网补齐）。"""
        with self._lock:
            old = self.tasks.get(model_id)
            if old is None:
                return None
            if old.state in ("queued", "downloading"):
                return old
            if old.variant and old.variant.get("files") and old.repo_id:
                return self.start_variant_download(
                    old.repo_id,
                    old.variant,
                    source=old.source or "modelscope",
                    capability=old.capability or "chat",
                    on_update=on_update,
                )
            old.cancel_event = threading.Event()
            old.state = "queued"
            old.message = "正在校验远程分片信息准备续传…"

        self._notify_task_listeners(old)

        def _resolve_and_start() -> None:
            try:
                detail = self.inspect_repo_variants(old.repo_id, source=old.source or "modelscope")
                variants = list(detail.get("variants") or [])
                q_up = (old.quant or "").upper()
                chosen = next((v for v in variants if str(v.get("quant") or "").upper() == q_up), None)
                if chosen is None and old.part_files:
                    part_stem = Path(old.part_files[0]).name[:-5].lower()
                    chosen = next(
                        (v for v in variants if any(Path(str(f.get("path") or "")).name.lower() == part_stem for f in (v.get("files") or []))),
                        None,
                    )
                if chosen is None and variants:
                    chosen = variants[0]
                if chosen is None:
                    raise RuntimeError(f"未能在仓库 {old.repo_id} 中定位对应量化版本")
                with self._lock:
                    if old.cancel_event.is_set() or self.tasks.get(model_id) is not old:
                        return
                    old.state = "paused"
                    self.start_variant_download(
                        old.repo_id,
                        chosen,
                        source=str(detail.get("source") or old.source or "modelscope"),
                        capability=str(detail.get("capability") or old.capability or "chat"),
                        on_update=on_update,
                    )
            except Exception as exc:
                with self._lock:
                    if self.tasks.get(model_id) is not old:
                        return
                    old.state = "error"
                    old.message = f"获取续传信息失败: {exc}"
                    self._save_unfinished_tasks_unlocked()
                if on_update:
                    try:
                        on_update(old)
                    except Exception:
                        pass
                self._notify_task_listeners(old)

        threading.Thread(target=_resolve_and_start, daemon=True, name="gguf-dl-resume").start()
        return old

    def discard_download(self, model_id: str) -> bool:
        """取消下载任务并彻底清理磁盘上的 .part 临时分片缓存。"""
        with self._lock:
            t = self.tasks.get(model_id)
            if t is None:
                return False
            t.cancel_event.set()

        # 等待下载线程退出文件写入句柄
        deadline = time.monotonic() + 1.2
        while t.state in ("queued", "downloading") and time.monotonic() < deadline:
            time.sleep(0.05)

        with self._lock:
            installed = self._load_installed_raw()
            used_files: set[Path] = set()
            for it in installed:
                for k in (
                    "model_path", "mmproj_path", "ple_path", "vae_path", "audio_vae_path",
                    "te_path", "llm_vision_path", "embeddings_connectors_path",
                    "clip_l_path", "clip_g_path", "clip_vision_path",
                ):
                    if it.get(k):
                        used_files.add(Path(str(it[k])).resolve())
                for sp in [*(it.get("shard_paths") or []), *(it.get("alias_backing_paths") or [])]:
                    if sp:
                        used_files.add(Path(str(sp)).resolve())

            candidate_Write_paths: list[Path] = [Path(p) for p in (t.part_files or []) if p]
            if t.repo_id:
                slug = re.sub(r"[^A-Za-z0-9._-]+", "__", t.repo_id)
                dest_dir = self.models_root / slug
                if dest_dir.is_dir() and dest_dir.resolve().is_relative_to(self.models_root.resolve()):
                    for fm in list((t.variant or {}).get("files") or []):
                        fn = Path(str(fm.get("path") or "")).name
                        if fn:
                            candidate_Write_paths.append(dest_dir / f"{fn}.part")
                            shard_fp = dest_dir / fn
                            if shard_fp.is_file() and shard_fp.resolve() not in used_files:
                                candidate_Write_paths.append(shard_fp)

            touched_dirs: set[Path] = set()
            for cp in candidate_Write_paths:
                try:
                    if cp.is_file() and cp.resolve().is_relative_to(self.models_root.resolve()):
                        touched_dirs.add(cp.parent)
                        cp.unlink(missing_ok=True)
                except Exception:
                    pass

            for d in touched_dirs:
                try:
                    if d.is_dir() and d != self.models_root and not any(d.iterdir()):
                        d.rmdir()
                except Exception:
                    pass

            self.tasks.pop(model_id, None)
            self._save_unfinished_tasks_unlocked()
        self._notify_task_listeners(t)
        return True

    def cancel_all_downloads(self) -> None:
        with self._lock:
            for t in self.tasks.values():
                if t.state in ("queued", "downloading"):
                    t.cancel_event.set()

    def check_installed_updates(self) -> int:
        """检查本地托管安装的 GGUF 模型在上游官方仓库是否有哈希修复更新。"""
        items = self.list_installed_models()
        updated_flags = 0
        by_repo: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for it in items:
            if it.get("managed") and it.get("repo_id") and it.get("source") in ("modelscope", "huggingface"):
                by_repo.setdefault((it["repo_id"], it["source"]), []).append(it)

        for (repo_id, src), repo_items in by_repo.items():
            try:
                _, remote_files = self._list_remote_repo_files(repo_id, src)
                sha_map = {f["path"]: f["sha256"] for f in remote_files if f.get("sha256")}
                for it in repo_items:
                    rel = it.get("remote_rel_path") or Path(it["model_path"]).name
                    new_sha = sha_map.get(rel, "")
                    old_sha = it.get("remote_sha256") or ""
                    has_upd = bool(new_sha and old_sha and new_sha != old_sha)
                    it["update_available"] = has_upd
                    if has_upd:
                        updated_flags += 1
            except Exception:
                continue

        with self._lock:
            self._save_installed_raw(items)
        return updated_flags

    def ensure_diffusion_companions(
        self,
        model_record: dict[str, Any],
        *,
        need_vision: bool = False,
        on_progress: Optional[Callable[[float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """为已安装的独立扩散模型（如 unsloth/flux-3-image-klein-GGUF 等）按需自动补齐并绑定跨仓共享的 VAE 与文本编码器。"""
        rec = dict(model_record or {})
        model_path_str = str(rec.get("model_path") or "")
        if not model_path_str or not Path(model_path_str).is_file():
            return rec

        meta = dict(rec.get("gguf_meta") or {})
        if (
            not meta.get("diffusion_layout")
            or meta.get("diffusion_layout") == "vae"
            or "tensor_family" not in meta
            or "qwen_image_v21" not in meta
        ):
            inspected = inspect_gguf_file(Path(model_path_str))
            meta.update(inspected)
            rec["gguf_meta"] = meta
        if str(meta.get("diffusion_layout") or "") == "bundled":
            return rec

        changed_local = False
        cur_vae_p = str(rec.get("vae_path") or "").strip()
        if cur_vae_p and (_is_audio_vae_name(cur_vae_p) or "minimax_h3_sol_vae" in cur_vae_p.lower()):
            if _is_audio_vae_name(cur_vae_p) and not str(rec.get("audio_vae_path") or "").strip():
                rec["audio_vae_path"] = cur_vae_p
                try:
                    rec["rel_audio_vae_path"] = Path(cur_vae_p).relative_to(self.models_root).as_posix()
                except ValueError:
                    rec["rel_audio_vae_path"] = str(rec.get("rel_vae_path") or "")
            rec["vae_path"] = ""
            rec["rel_vae_path"] = ""
            changed_local = True

        # 先检查同目录是否已存在合法的独立视觉 VAE（如 minimax_h3_video_vae_fp16-f16.gguf）
        sib_dir = Path(model_path_str).parent
        if not str(rec.get("vae_path") or "").strip() and sib_dir.is_dir():
            for sib in sorted(sib_dir.iterdir()):
                if (
                    sib.is_file()
                    and sib != Path(model_path_str)
                    and sib.suffix.lower() in (".gguf", ".safetensors")
                    and _is_visual_vae_name(sib.name)
                    and "minimax_h3_sol_vae" not in sib.name.lower()
                    and sib.stat().st_size > 1024 * 1024
                ):
                    sib_m = inspect_gguf_file(sib) if sib.suffix.lower() == ".gguf" else {}
                    if not sib_m.get("tensor_family"):
                        rec["vae_path"] = str(sib)
                        try:
                            rec["rel_vae_path"] = sib.relative_to(self.models_root).as_posix()
                        except ValueError:
                            rec["rel_vae_path"] = ""
                        changed_local = True
                        break

        def _persist_companion_fields() -> None:
            if not (changed_local and rec.get("id")):
                return
            with self._lock:
                items = self._load_installed_raw()
                for it in items:
                    if it.get("id") == rec["id"]:
                        for k in (
                            "vae_path", "rel_vae_path",
                            "audio_vae_path", "rel_audio_vae_path",
                            "te_path", "rel_te_path", "te_kind",
                            "llm_vision_path", "rel_llm_vision_path",
                            "clip_vision_path", "rel_clip_vision_path",
                            "embeddings_connectors_path", "rel_embeddings_connectors_path",
                            "clip_l_path", "rel_clip_l_path",
                            "gguf_meta",
                        ):
                            if k in rec:
                                it[k] = rec[k]
                        break
                self._save_installed_raw(items)

        repo_id = str(rec.get("repo_id") or "")
        ext_comp = resolve_external_diffusion_companions(
            repo_id,
            Path(model_path_str).name,
            architecture=str(meta.get("architecture") or ""),
            tensor_family=str(meta.get("tensor_family") or ""),
            qwen_image_v21=bool(meta.get("qwen_image_v21")),
        )
        if not ext_comp:
            _persist_companion_fields()
            return rec

        existing_te_name = Path(str(rec.get("te_path") or "")).name.lower()
        is_32b_te = "32b" in existing_te_name and Path(str(rec.get("te_path") or "")).is_file()

        slot_defs: list[tuple[str, str, str, dict[str, Any]]] = []
        for slot_key, path_field, rel_field in (
            ("vae", "vae_path", "rel_vae_path"),
            ("audio_vae", "audio_vae_path", "rel_audio_vae_path"),
            ("te", "te_path", "rel_te_path"),
            ("embeddings_connectors", "embeddings_connectors_path", "rel_embeddings_connectors_path"),
            ("clip_l", "clip_l_path", "rel_clip_l_path"),
            ("llm_vision", "llm_vision_path", "rel_llm_vision_path"),
            ("clip_vision", "clip_vision_path", "rel_clip_vision_path"),
        ):
            if slot_key == "embeddings_connectors" and is_32b_te:
                continue
            if slot_key in ("llm_vision", "clip_vision") and (not need_vision or (slot_key == "llm_vision" and is_32b_te)):
                # 仅在上传了参考图进行图像/视频条件编辑时才按需拉取视觉编码器，纯文生免额外下载
                cur_vis = str(rec.get(path_field) or "")
                if cur_vis and Path(cur_vis).is_file():
                    continue
                c_vis_info = ext_comp.get(slot_key)
                if c_vis_info:
                    cand_shared = self.models_root / "_shared_aux" / Path(str(c_vis_info.get("path") or "x")).name
                    if self._is_ready_weight_file(cand_shared, int(c_vis_info.get("size") or 0), is_shared_aux=True):
                        rec[path_field] = str(cand_shared)
                        rec[rel_field] = cand_shared.relative_to(self.models_root).as_posix()
                        changed_local = True
                continue
            comp_info = ext_comp.get(slot_key)
            if not comp_info:
                continue
            cur_p = str(rec.get(path_field) or "").strip()
            if cur_p and Path(cur_p).is_file() and Path(cur_p).stat().st_size > 1024:
                continue
            slot_defs.append((slot_key, path_field, rel_field, dict(comp_info)))

        if ext_comp.get("te_kind"):
            desired_te_kind = str(ext_comp["te_kind"])
            if (
                not rec.get("te_kind")
                or (not existing_te_name and rec.get("te_kind") != desired_te_kind)
                or (
                    desired_te_kind == "t5xxl"
                    and any(k in existing_te_name for k in ("umt5", "t5xxl", "t5-v1_1", "t5_v1_1"))
                    and rec.get("te_kind") != "t5xxl"
                )
            ):
                rec["te_kind"] = desired_te_kind
                changed_local = True

        if not slot_defs:
            _persist_companion_fields()
            return rec

        shared_dir = self.models_root / "_shared_aux"
        shared_dir.mkdir(parents=True, exist_ok=True)

        # 先检查本地 _shared_aux/ 或同目录是否已有现成文件可零流量秒绑
        to_download: list[tuple[str, str, str, dict[str, Any], Path]] = []
        for slot_key, path_field, rel_field, comp_info in slot_defs:
            fname = Path(str(comp_info["path"])).name
            exp_sz = int(comp_info.get("size") or 0)
            found_p: Optional[Path] = None
            for cand_dir in (sib_dir, shared_dir):
                cp = cand_dir / fname
                if self._is_ready_weight_file(cp, exp_sz, is_shared_aux=True):
                    found_p = cp
                    break
            if found_p is not None:
                rec[path_field] = str(found_p)
                try:
                    rec[rel_field] = found_p.relative_to(self.models_root).as_posix()
                except ValueError:
                    rec[rel_field] = ""
                changed_local = True
            else:
                to_download.append((slot_key, path_field, rel_field, comp_info, shared_dir / fname))

        if to_download:
            total_b = sum(max(1, int(it[3].get("size") or 0)) for it in to_download)
            done_prior = 0
            for idx, (slot_key, path_field, rel_field, comp_info, dst_file) in enumerate(to_download):
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("已取消配套编码器下载")
                fname = dst_file.name
                exp_sz = int(comp_info.get("size") or 0)
                part_file = shared_dir / f"{fname}.part"
                aux_lk = _get_path_lock(part_file)
                _acquire_path_lock(aux_lk, cancel_event)
                try:
                    if self._is_ready_weight_file(dst_file, exp_sz, is_shared_aux=True):
                        done_prior += dst_file.stat().st_size
                        rec[path_field] = str(dst_file)
                        rec[rel_field] = dst_file.relative_to(self.models_root).as_posix()
                        changed_local = True
                        continue
                    urls = self._build_download_urls(
                        str(comp_info["repo_id"]),
                        str(comp_info["path"]),
                        str(comp_info.get("source") or "modelscope"),
                    )
                    ok = False
                    last_err: Optional[Exception] = None
                    for cand_url in urls:
                        if ok:
                            break
                        for _attempt_aux in range(3):
                            if cancel_event and cancel_event.is_set():
                                raise InterruptedError("已取消配套编码器下载")
                            offset = part_file.stat().st_size if part_file.is_file() else 0
                            headers = {"User-Agent": "MTools-Desktop"}
                            if offset > 0:
                                headers["Range"] = f"bytes={offset}-"
                            made_progress = False
                            hard_skip = False
                            try:
                                with httpx.Client(follow_redirects=True, timeout=45.0, headers=headers) as client:
                                    with client.stream("GET", cand_url) as resp:
                                        srv_total = self._extract_http_total_size(resp, offset)
                                        if resp.status_code == 416:
                                            auth_sz = srv_total if srv_total > 1024 else exp_sz
                                            if auth_sz > 0 and offset == auth_sz:
                                                part_file.replace(dst_file)
                                                ok = True
                                                break
                                            if offset > 0:
                                                part_file.unlink(missing_ok=True)
                                                made_progress = True
                                                continue
                                            hard_skip = True
                                            break
                                        if resp.status_code not in (200, 206):
                                            hard_skip = True
                                            break
                                        if srv_total > 1024:
                                            if exp_sz > 0 and srv_total != exp_sz:
                                                total_b = max(1, total_b + (srv_total - exp_sz))
                                            exp_sz = srv_total
                                        mode = "ab" if resp.status_code == 206 and offset > 0 else "wb"
                                        if mode == "wb":
                                            offset = 0
                                        cur_b = offset
                                        t_win = time.monotonic()
                                        win_b = 0
                                        spd = 0.0
                                        last_ui = 0.0
                                        with part_file.open(mode) as fh:
                                            for chunk in resp.iter_bytes(131072):
                                                if cancel_event and cancel_event.is_set():
                                                    raise InterruptedError("已取消配套编码器下载")
                                                fh.write(chunk)
                                                n = len(chunk)
                                                if n > 0:
                                                    made_progress = True
                                                cur_b += n
                                                win_b += n
                                                now = time.monotonic()
                                                if now - t_win >= 0.4:
                                                    spd = round((win_b / 1048576.0) / (now - t_win), 1)
                                                    t_win = now
                                                    win_b = 0
                                                if on_progress and (now - last_ui >= 0.15):
                                                    last_ui = now
                                                    overall = done_prior + cur_b
                                                    ratio = min(0.95, max(0.02, overall / float(total_b)))
                                                    pct = int(ratio * 100)
                                                    spd_txt = f" · {spd} MB/s" if spd > 0 else ""
                                                    on_progress(
                                                        ratio * 0.45,
                                                        f"首次使用自动配齐配套编码器/VAE [{idx + 1}/{len(to_download)}] {fname} ({pct}%{spd_txt})…",
                                                    )
                                got_sz = part_file.stat().st_size if part_file.is_file() else 0
                                auth_expected = srv_total if srv_total > 1024 else exp_sz
                                if got_sz == 0 or (auth_expected > 0 and got_sz != auth_expected):
                                    raise RuntimeError("连接中断，再次点击生成即可接着上次进度续传")
                                part_file.replace(dst_file)
                                ok = True
                                break
                            except InterruptedError:
                                raise
                            except Exception as exc:
                                last_err = exc
                                if hard_skip or not made_progress:
                                    break
                                continue
                    if not ok:
                        raise RuntimeError(
                            f"自动下载该扩散模型所需的配套组件 {fname} 失败（断点进度已保留，再次点击生成即可续传）。"
                            + (f" 详情：{last_err}" if last_err else "")
                        )
                    done_prior += dst_file.stat().st_size
                    rec[path_field] = str(dst_file)
                    rec[rel_field] = dst_file.relative_to(self.models_root).as_posix()
                    changed_local = True
                finally:
                    aux_lk.release()

        _persist_companion_fields()
        return rec
