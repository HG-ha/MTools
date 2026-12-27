# -*- coding: utf-8 -*-
"""llama.cpp 常驻推理服务管理、会话持久化与流式对话/Agent 工具调用 Mixin。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional, Sequence
from services.extension_store import get_extension_store
from ._compat import httpx, subprocess
from .media_preprocess import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    split_think_and_answer,
    extract_svg_block,
    compute_adaptive_vlm_image_max_side,
    encode_image_for_vlm,
    prepare_unlimited_svg_messages,
    extract_video_frames_for_vlm,
    encode_audio_for_omni,
)
from .web_and_runtime_utils import (
    extract_document_text,
    _pick_free_port,
    _build_lib_env,
    _terminate_proc_tree,
    _enrich_record_gguf_meta,
    _extract_llama_root_error,
)


class LlamaRuntimeMixin:
    """llama-server 常驻生命周期、计算设备策略、会话持久化与流式多模态对话。"""

    DEFAULT_LAUNCH_PARAMS: dict[str, Any] = {
        "ctx_size": 8192,
        "max_tokens": 4096,
        "device_mode": "auto",
        "n_gpu_layers": -1,
        "threads": 0,
        "parallel": 1,
        "flash_attn": True,
        "kv_cache_type": "f16",
        "temperature": 0.7,
        "extra_args": "",
        "keep_alive_minutes": 15,
    }

    def resolve_compute_policy(self, model_id: str = "") -> dict[str, Any]:
        """统一解析本地大模型的 CPU/GPU 计算策略：默认跟随全局「设置 -> GPU加速」与显卡编号，亦支持强制指定。"""
        lp = self.get_launch_params(model_id)
        ext_store = get_extension_store(self.config_service)
        llama_bk = ext_store.get_backend_preference("llama_cpp")
        sd_bk = ext_store.get_backend_preference("sd_cpp")

        default_gpu = sys.platform != "darwin" or "arm" in (os.uname().machine if hasattr(os, "uname") else "").lower()
        global_gpu_on = bool(self.config_service.get_config_value("gpu_acceleration", default_gpu))
        global_gpu_id = max(0, int(self.config_service.get_config_value("gpu_device_id", 0) or 0))
        global_cpu_threads = max(0, int(self.config_service.get_config_value("onnx_cpu_threads", 0) or 0))

        raw_mode = str(lp.get("device_mode") or "").strip().lower()
        raw_ngl = int(lp.get("n_gpu_layers", -1))
        if raw_mode not in ("auto", "gpu", "cpu", "custom"):
            if raw_ngl == 0:
                mode = "cpu"
            elif raw_ngl > 0:
                mode = "custom"
            else:
                mode = "auto"
        else:
            mode = raw_mode
            if mode == "auto" and raw_ngl == 0:
                mode = "cpu"
            elif mode == "auto" and raw_ngl > 0:
                mode = "custom"

        if mode == "cpu" or (mode == "auto" and not global_gpu_on):
            use_gpu = False
            eff_ngl = 0
        elif mode == "custom" and raw_ngl > 0:
            use_gpu = True
            eff_ngl = raw_ngl
        else:
            use_gpu = True
            eff_ngl = 999

        local_threads = max(0, int(lp.get("threads", 0) or 0))
        eff_threads = local_threads if local_threads > 0 else global_cpu_threads

        llama_use_gpu = use_gpu and llama_bk != "cpu"
        sd_use_gpu = use_gpu and sd_bk != "cpu"
        ngl_cli = ("auto" if mode == "auto" else str(eff_ngl)) if llama_use_gpu else "0"

        return {
            "device_mode": mode,
            "follows_global": mode == "auto",
            "global_gpu_acceleration": global_gpu_on,
            "gpu_device_id": global_gpu_id,
            "use_gpu": use_gpu,
            "llama_use_gpu": llama_use_gpu,
            "sd_use_gpu": sd_use_gpu,
            "effective_ngl": eff_ngl if llama_use_gpu else 0,
            "ngl_cli": ngl_cli,
            "effective_threads": eff_threads,
            "llama_backend": llama_bk,
            "sd_backend": sd_bk,
        }

    def get_launch_params(self, model_id: str = "") -> dict[str, Any]:
        saved = self.config_service.get_config_value("local_ai_launch_params", {}) or {}
        merged = dict(self.DEFAULT_LAUNCH_PARAMS)
        if isinstance(saved, dict):
            merged.update({k: v for k, v in saved.items() if v is not None})
        if model_id:
            overrides_all = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
            ov = overrides_all.get(model_id) if isinstance(overrides_all, dict) else None
            if isinstance(ov, dict):
                merged.update({k: v for k, v in ov.items() if v is not None and v != ""})
        return merged

    def save_global_launch_params(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_launch_params()
        cur.update(updates)
        self.config_service.set_config_value("local_ai_launch_params", cur)
        return cur

    def get_model_override(self, model_id: str) -> dict[str, Any]:
        all_ov = self.config_service.get_config_value("local_ai_model_overrides", {}) or {}
        return dict(all_ov.get(model_id) or {}) if isinstance(all_ov, dict) else {}

    def save_model_override(self, model_id: str, override: dict[str, Any]) -> None:
        all_ov = dict(self.config_service.get_config_value("local_ai_model_overrides", {}) or {})
        cleaned = {k: v for k, v in override.items() if v is not None and v != ""}
        if cleaned:
            all_ov[model_id] = cleaned
        else:
            all_ov.pop(model_id, None)
        self.config_service.set_config_value("local_ai_model_overrides", all_ov)

    def _get_sessions_lock(self) -> threading.RLock:
        lock = getattr(self, "_sessions_io_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._sessions_io_lock = lock
        return lock

    def _get_lifecycle_lock(self) -> threading.RLock:
        lock = getattr(self, "_lifecycle_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._lifecycle_lock = lock
        return lock

    def is_engine_installed(self, ext_key: str) -> bool:
        """检查扩展管理器中指定推理引擎是否已就绪。"""
        store = get_extension_store(self.config_service)
        info = store.inspect(ext_key)
        return bool(info.state in ("installed", "external") and info.path)

    def ensure_engine_installed(
        self,
        ext_key: str,
        *,
        on_progress: Optional[Callable[[float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Path:
        """若本地尚未安装指定推理引擎，自动下载安装并回报进度（供队列与工作台共用）。"""
        from services.model_store import ACTIVE_DOWNLOAD_STATES

        store = get_extension_store(self.config_service)
        info = store.inspect(ext_key)
        if info.state in ("installed", "external") and info.path:
            return Path(info.path)

        job = store.start(ext_key)
        while job.state in ACTIVE_DOWNLOAD_STATES:
            if cancel_event and cancel_event.is_set():
                store.cancel(ext_key)
                raise InterruptedError("已取消操作")
            if callable(on_progress):
                pct = int(max(1.0, min(99.0, float(job.progress or 0.0) * 100.0)))
                on_progress(float(job.progress or 0.0), f"首次使用，正在自动准备本地加速环境（{pct}%）…")
            time.sleep(0.2)

        if job.state != "complete":
            raise RuntimeError(job.message or "自动准备运行环境未完成，请检查网络连接后重试")
        info = store.inspect(ext_key)
        if info.state not in ("installed", "external") or not info.path:
            raise EngineNotInstalledError(ext_key, f"{ext_key} 安装完成后未找到可执行文件")
        return Path(info.path)

    def _idle_keepalive_watchdog(self) -> None:
        while True:
            time.sleep(20.0)
            try:
                params = self.get_launch_params()
                ka_min = int(params.get("keep_alive_minutes", 15))
                if ka_min <= 0:
                    continue
                proc_to_kill = None
                with self._lock:
                    if (
                        self._llama_proc is not None
                        and self._llama_proc.poll() is None
                        and self._active_generations <= 0
                        and (time.monotonic() - self._last_active_ts) >= ka_min * 60.0
                    ):
                        proc_to_kill = self._llama_proc
                        self._llama_proc = None
                        self._llama_port = 0
                        self._loaded_model = None
                        self._loaded_signature = ()
                if proc_to_kill is not None:
                    _terminate_proc_tree(proc_to_kill)
            except Exception:
                pass

    @property
    def _sessions_file(self) -> Path:
        d = Path(self.config_service.get_data_dir()) / "ai_studio"
        d.mkdir(parents=True, exist_ok=True)
        return d / "sessions.json"

    def load_sessions(self) -> list[dict[str, Any]]:
        with self._get_sessions_lock():
            p = self._sessions_file
            if not p.is_file():
                return []
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, list):
                    raise ValueError("sessions.json root must be a list")
                out_studio = Path(self.config_service.get_output_dir()) / "ai_studio"
                for sess in data:
                    if not isinstance(sess, dict):
                        continue
                    for msg in sess.get("messages") or []:
                        if not isinstance(msg, dict):
                            continue
                        for path_key in ("image_path", "video_path", "audio_path", "svg_path"):
                            ip = str(msg.get(path_key) or "")
                            if ip and not Path(ip).is_file():
                                rebased = out_studio / Path(ip.replace("\\", "/")).name
                                if rebased.is_file():
                                    msg[path_key] = str(rebased)
                return data
            except Exception:
                try:
                    backup_p = p.with_name(f"{p.name}.corrupt.{int(time.time())}")
                    shutil.copy2(p, backup_p)
                except Exception:
                    pass
                return []

    def save_sessions(self, sessions: list[dict[str, Any]]) -> None:
        with self._get_sessions_lock():
            snapshot = copy.deepcopy(list(sessions))
            trimmed = snapshot[:40]
            if len(snapshot) > 40:
                # 自动清理超出 40 条上限被淘汰旧会话的预览缩略图缓存
                self.cleanup_removed_sessions(snapshot[40:], trimmed, delete_artifacts=False)
            p = self._sessions_file
            tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                payload = json.dumps(trimmed, ensure_ascii=False, indent=2)
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, p)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

    def list_session_managed_artifacts(
        self,
        removed_sessions: list[dict[str, Any]],
        remaining_sessions: list[dict[str, Any]],
    ) -> tuple[list[Path], list[Path]]:
        """统计待删对话在 ai_studio 输出目录中产生的独立产物与预览缓存（绝不包含用户外部原文件）。"""
        out_root = (Path(self.config_service.get_output_dir()) / "ai_studio").resolve()
        still_used: set[Path] = set()
        still_used_stems: set[tuple[Path, str]] = set()
        for sess in remaining_sessions:
            for msg in sess.get("messages") or []:
                for k in ("image_path", "video_path", "audio_path", "svg_path"):
                    raw = str(msg.get(k) or "").strip()
                    if raw:
                        try:
                            rfp = Path(raw).resolve()
                            still_used.add(rfp)
                            still_used_stems.add((rfp.parent, rfp.stem))
                            still_used.add(rfp.with_name(f"{rfp.name}.preview.png").resolve())
                        except Exception:
                            pass

        media_files: list[Path] = []
        cache_files: list[Path] = []
        seen: set[Path] = set()
        for sess in removed_sessions:
            for msg in sess.get("messages") or []:
                for k in ("image_path", "video_path", "audio_path", "svg_path"):
                    raw = str(msg.get(k) or "").strip()
                    if not raw:
                        continue
                    try:
                        fp = Path(raw).resolve()
                    except Exception:
                        continue
                    if fp in still_used or fp in seen:
                        continue
                    # 严格限定仅管理 ai_studio 专属输出目录内的生成文件，绝不误删用户外部原图/原视频
                    if fp.is_relative_to(out_root):
                        seen.add(fp)
                        if fp.is_file():
                            media_files.append(fp)
                        # 新命名 f"{fp.name}.preview.png" 避免 clip.mp4 / clip.mov 冲突；同时兼容清理旧版 .with_suffix(".preview.png")
                        for prev, is_legacy in (
                            (fp.with_name(f"{fp.name}.preview.png"), False),
                            (fp.with_suffix(".preview.png"), True),
                        ):
                            if prev in still_used or prev in seen:
                                continue
                            if is_legacy and (fp.parent, fp.stem) in still_used_stems:
                                continue
                            if prev.is_file():
                                seen.add(prev)
                                cache_files.append(prev)
        return media_files, cache_files

    def cleanup_removed_sessions(
        self,
        removed_sessions: list[dict[str, Any]],
        remaining_sessions: list[dict[str, Any]],
        *,
        delete_artifacts: bool = True,
    ) -> dict[str, int]:
        """清理被删除对话的缩略图缓存，并按需一并删除该对话生成的本地图片/视频/音频产物。"""
        media_files, cache_files = self.list_session_managed_artifacts(removed_sessions, remaining_sessions)
        freed_bytes = 0
        deleted_count = 0
        targets = [*cache_files, *(media_files if delete_artifacts else [])]
        for p in targets:
            try:
                if p.is_file():
                    freed_bytes += p.stat().st_size
                    p.unlink(missing_ok=True)
                    deleted_count += 1
            except Exception:
                pass
        if delete_artifacts:
            remaining_sids = {
                re.sub(r"[^A-Za-z0-9._-]+", "_", str(s.get("id") or ""))[:32]
                for s in remaining_sessions
                if isinstance(s, dict)
            }
            ws_root = (Path(self.config_service.get_data_dir()) / "ai_studio" / "workspace").resolve()
            for sess in removed_sessions:
                sid = re.sub(r"[^A-Za-z0-9._-]+", "_", str(sess.get("id") or ""))[:32]
                if not sid or sid in (".", "..") or sid in remaining_sids:
                    continue
                ws_dir = (ws_root / sid).resolve()
                if ws_dir != ws_root and ws_dir.is_relative_to(ws_root) and ws_dir.is_dir():
                    try:
                        for fp in ws_dir.rglob("*"):
                            if fp.is_file() and not fp.is_symlink():
                                freed_bytes += fp.stat().st_size
                                deleted_count += 1
                        shutil.rmtree(ws_dir, ignore_errors=True)
                    except Exception:
                        pass
        return {"deleted_files": deleted_count, "freed_bytes": freed_bytes}

    @property
    def is_llama_running(self) -> bool:
        with self._lock:
            return self._llama_proc is not None and self._llama_proc.poll() is None

    @property
    def loaded_model(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self.is_llama_running:
                if self._loaded_model and self._loaded_model.get("capability") in ("image_gen", "video_gen", "tts", "music_gen"):
                    return self._loaded_model
                return None
            return self._loaded_model

    @property
    def api_base_url(self) -> str:
        with self._lock:
            if self.is_llama_running and self._llama_port > 0:
                return f"http://127.0.0.1:{self._llama_port}/v1"
            return ""

    def _resolve_engine_binary(self, ext_key: str) -> Path:
        store = get_extension_store(self.config_service)
        info = store.inspect(ext_key)
        if info.state not in ("installed", "external") or not info.path:
            title = "llama.cpp" if ext_key == "llama_cpp" else "stable-diffusion.cpp"
            raise EngineNotInstalledError(ext_key, f"尚未安装 {title} 推理引擎，请点击安装后再加载模型")
        return Path(info.path)

    def _release_idle_llama_for_upgrade(self) -> None:
        with self._lock:
            if self._active_generations > 0 or (self._tts_proc is not None and self._tts_proc.poll() is None):
                raise RuntimeError("大模型正在生成内容，请先停止当前生成后再更新扩展")
            proc = self._llama_proc
            loading_proc = getattr(self, "_loading_proc", None)
            self._load_generation = int(getattr(self, "_load_generation", 0)) + 1
            self._llama_proc = None
            self._loading_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(proc)
        if loading_proc is not None and loading_proc is not proc:
            _terminate_proc_tree(loading_proc)

    def _release_idle_sd_for_upgrade(self) -> None:
        with self._lock:
            if self._sd_proc is not None and self._sd_proc.poll() is None:
                raise RuntimeError("正在执行生图或视频任务，请等待或取消后再更新扩展")

    def unload_model(self, *, force: bool = True) -> bool:
        with self._lock:
            if not force and self._active_generations > 0:
                return False
            self._load_generation = int(getattr(self, "_load_generation", 0)) + 1
            proc = self._llama_proc
            loading_proc = getattr(self, "_loading_proc", None)
            self._llama_proc = None
            self._loading_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(proc)
        if loading_proc is not None and loading_proc is not proc:
            _terminate_proc_tree(loading_proc)
        return True

    def shutdown_all(self) -> None:
        with self._lock:
            self._load_generation = int(getattr(self, "_load_generation", 0)) + 1
            lp = self._llama_proc
            loading_p = getattr(self, "_loading_proc", None)
            sp = self._sd_proc
            tp = self._tts_proc
            self._llama_proc = None
            self._loading_proc = None
            self._sd_proc = None
            self._tts_proc = None
            self._llama_port = 0
            self._loaded_model = None
            self._loaded_signature = ()
        _terminate_proc_tree(lp)
        if loading_p is not None and loading_p is not lp:
            _terminate_proc_tree(loading_p)
        _terminate_proc_tree(sp)
        _terminate_proc_tree(tp)

    def save_svg_artifact(self, svg_code: str) -> str:
        """将生成的 SVG 源码落盘至 ai_studio 输出目录，便于气泡原生预览与会话持久化。"""
        code = (svg_code or "").strip()
        if not code:
            return ""
        out_dir = Path(self.config_service.get_output_dir()) / "ai_studio"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"svg_{int(time.time())}_{uuid.uuid4().hex[:6]}.svg"
        out_path.write_text(code, encoding="utf-8")
        return str(out_path)

    def get_inference_timeout_s(self) -> float:
        """读取用户配置的本地 AI 推理超时时间（秒）；默认 0 表示不限时，可随时手动取消。"""
        try:
            mins = float(self.config_service.get_config_value("local_ai_inference_timeout_minutes", 0) or 0)
        except (TypeError, ValueError):
            mins = 0.0
        return mins * 60.0 if mins > 0 else 0.0

    def load_model(self, model_record: dict[str, Any], *, ctx_size: Optional[int] = None) -> dict[str, Any]:
        """挂载指定模型：生图/视频/语音/生曲按需单次调用；语言/多模态模型按配置参数拉起常驻 llama-server。"""
        cap = str(model_record.get("capability") or "chat")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")

        from services.gguf_model_service import (
            _SHARD_RE,
            _is_ple_or_ngram_gguf,
            check_missing_gguf_shards,
            is_image_to_svg_model,
        )

        missing_shards = check_missing_gguf_shards(str(model_path), model_record)
        if missing_shards:
            if any("主模型权重" in s for s in missing_shards):
                raise RuntimeError(
                    f"当前仅下载了该模型的附属词表分片 ({model_path.name})，缺少主模型权重文件。"
                    "请前往「我的模型」点击该模型右侧的「补全分卷」（已下载的词表与视觉组件会自动保留复用，仅补充下载主模型权重）。"
                )
            raise RuntimeError(
                f"该模型为多分卷模型，本地尚缺少分卷文件：{', '.join(missing_shards)}（例如仓库独立存放的共享词表分卷）。"
                "请前往「我的模型」点击该模型右侧的「补全分卷」继续下载剩余分片（已下载的文件会自动保留复用，无需重下）。"
            )

        if cap in ("image_gen", "video_gen"):
            self._resolve_engine_binary("sd_cpp")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（生成完成后自动释放内存）"}

        if cap in ("tts", "music_gen"):
            llama_bin = self._resolve_engine_binary("llama_cpp")
            tts_bin = llama_bin.parent / ("llama-tts.exe" if sys.platform == "win32" else "llama-tts")
            if not tts_bin.is_file():
                raise EngineUpgradeRequiredError("llama_cpp", "当前 llama.cpp 版本缺少语音组件 llama-tts，请在扩展管理中点击更新")
            self.unload_model()
            with self._lock:
                self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（合成完成后自动释放内存）"}

        mid = str(model_record.get("id") or "")
        meta = _enrich_record_gguf_meta(model_record)
        is_img2svg = is_image_to_svg_model(model_record)
        if is_img2svg:
            mmproj_req = str(model_record.get("mmproj_path") or "").strip()
            if not mmproj_req or not Path(mmproj_req).is_file():
                raise RuntimeError(
                    "该「图转矢量 SVG」模型缺少配套视觉投影文件 (mmproj-*.gguf)，"
                    "请前往「我的模型」点击「补全分卷」补充下载后再试。"
                )
        lp = self.get_launch_params(mid)
        comp = self.resolve_compute_policy(mid)
        has_user_ctx_override = (ctx_size is not None) or ("ctx_size" in self.get_model_override(mid))
        eff_ctx = int(ctx_size) if ctx_size is not None else int(lp.get("ctx_size", 8192))
        native_ctx = int(meta.get("context_length") or 0)
        if is_img2svg and not has_user_ctx_override and native_ctx >= 16384 and 0 < eff_ctx < min(native_ctx, 32768):
            # Unlimited-SVG 视觉前缀约 1200 tokens，复杂矢量图常输出 10K~30K tokens，未设专属覆盖时自动抬升至原生 32K 上下文
            eff_ctx = min(native_ctx, 32768)
        if eff_ctx > 0 and native_ctx > 0 and not has_user_ctx_override and eff_ctx > native_ctx:
            eff_ctx = native_ctx
        ctx_arg = "0" if eff_ctx <= 0 else str(max(256, eff_ctx))
        eff_ngl = int(comp["effective_ngl"])
        llama_use_gpu = bool(comp["llama_use_gpu"])
        gpu_dev_id = int(comp["gpu_device_id"])
        threads = int(comp["effective_threads"])
        parallel = int(lp.get("parallel", 1))
        flash_attn = bool(lp.get("flash_attn", True)) and llama_use_gpu
        kv_type = str(lp.get("kv_cache_type") or "f16").lower()
        extra_args_str = str(lp.get("extra_args") or "").strip()
        use_jinja = bool(meta.get("has_chat_template", True))
        arch_low = str(meta.get("architecture") or "").lower()

        ple_path = str(model_record.get("ple_path") or "").strip()
        if ple_path and not Path(ple_path).is_file():
            sib_cand = model_path.parent / Path(ple_path).name
            ple_path = str(sib_cand) if sib_cand.is_file() else ""
        if not ple_path and arch_low == "qwen4exp" and not _SHARD_RE.match(model_path.name) and model_path.parent.is_dir():
            for sib in sorted(model_path.parent.glob("*.gguf")):
                if sib != model_path and sib.is_file() and _is_ple_or_ngram_gguf(sib.name):
                    ple_path = str(sib)
                    break

        mmproj = str(model_record.get("mmproj_path") or "").strip()
        target_sig = (
            mid,
            str(model_path),
            mmproj,
            eff_ctx,
            llama_use_gpu,
            eff_ngl,
            gpu_dev_id,
            threads,
            parallel,
            flash_attn,
            kv_type,
            extra_args_str,
            use_jinja,
            ple_path,
        )

        with self._get_lifecycle_lock():
            # 若当前已加载同一模型且启动参数与计算设备完全一致，直接复用并刷新保活时间
            with self._lock:
                if (
                    self.is_llama_running
                    and self._loaded_model
                    and self._loaded_signature == target_sig
                ):
                    self._last_active_ts = time.monotonic()
                    return {"mode": cap, "api_base": self.api_base_url, "status": "运行中"}
                if self._active_generations > 0 and self.is_llama_running:
                    raise RuntimeError("当前大模型正在生成回复，请先停止生成后再切换模型或调整参数")

            llama_bin = self._resolve_engine_binary("llama_cpp")
            self.unload_model(force=True)
            with self._lock:
                load_gen = int(getattr(self, "_load_generation", 0))

            ngl_cli = str(comp.get("ngl_cli") or eff_ngl)
            port = _pick_free_port()
            cmd = [
                str(llama_bin),
                "-m", str(model_path),
                "--host", "127.0.0.1",
                "--port", str(port),
                "-ngl", ngl_cli,
                "-c", ctx_arg,
                "-fa", "on" if flash_attn else "off",
            ]
            if ngl_cli == "auto" and not any(f in extra_args_str for f in ("--fit", "-fit ")):
                cmd.extend(["--fit", "on"])
            if not llama_use_gpu:
                cmd.extend(["--device", "none"])
            elif gpu_dev_id > 0 and sys.platform != "darwin":
                cmd.extend(["-sm", "none", "-mg", str(gpu_dev_id)])
            if use_jinja:
                cmd.append("--jinja")
            if threads > 0:
                cmd.extend(["-t", str(threads)])
            if parallel > 1:
                cmd.extend(["-np", str(parallel)])
            if kv_type in ("q8_0", "q4_0"):
                cmd.extend(["-ctk", kv_type, "-ctv", kv_type])
            if mmproj and Path(mmproj).is_file():
                cmd.extend(["--mmproj", mmproj])
            if ple_path and Path(ple_path).is_file():
                cmd.extend(["--ple", ple_path])
            if (ple_path and Path(ple_path).is_file()) or arch_low == "qwen4exp":
                if not any(flag in extra_args_str for flag in ("--load-mode", "-lm ", "--lazy-mode", "-lzm", "--override-tensor", "-ot ")):
                    cmd.extend(["--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU"])
            if extra_args_str:
                try:
                    cmd.extend(shlex.split(extra_args_str))
                except Exception:
                    pass

            self._stderr_tail.clear()
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.PIPE,
                "env": _build_lib_env(llama_bin),
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(cmd, **popen_kwargs)
            with self._lock:
                self._loading_proc = proc

            def _drain_stderr(p: subprocess.Popen) -> None:
                try:
                    if p.stderr is not None:
                        for raw_line in iter(p.stderr.readline, b""):
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if line:
                                self._stderr_tail.append(line)
                except Exception:
                    pass
                finally:
                    if p.stderr is not None:
                        try:
                            p.stderr.close()
                        except Exception:
                            pass

            threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name="llama-stderr-drain").start()

            # 轮询 /health 等待模型加载进显存/内存（默认不限时支持超大模型/CPU offload 冷启动；若用户设置超时则按配置上限执行）
            health_url = f"http://127.0.0.1:{port}/health"
            inf_timeout_s = self.get_inference_timeout_s()
            load_timeout_s = max(90.0, inf_timeout_s) if inf_timeout_s > 0 else 0.0
            deadline = (time.monotonic() + load_timeout_s) if load_timeout_s > 0 else None
            try:
                with httpx.Client(timeout=1.5) as client:
                    while deadline is None or time.monotonic() < deadline:
                        with self._lock:
                            aborted = int(getattr(self, "_load_generation", 0)) != load_gen
                        if aborted:
                            _terminate_proc_tree(proc)
                            raise InterruptedError("模型加载已取消")
                        if proc.poll() is not None:
                            time.sleep(0.03)
                            tail_lines = list(self._stderr_tail)
                            full_err = "\n".join(tail_lines)
                            root_err = _extract_llama_root_error(tail_lines)
                            _terminate_proc_tree(proc)
                            low_err = full_err.lower()
                            # 兼容极旧版未支持 -ngl auto / --fit 的 llama-server 二进制：自动降级为数值 -ngl 999 重拉一次
                            if ngl_cli == "auto" and any(
                                tok in low_err
                                for tok in ("invalid argument: auto", "invalid value 'auto'", "unknown option: --fit", "invalid argument: --fit")
                            ):
                                ngl_cli = "999"
                                fb_cmd = [x for x in cmd if x not in ("--fit",)]
                                for i_c in range(len(fb_cmd) - 1):
                                    if fb_cmd[i_c] == "-ngl" and fb_cmd[i_c + 1] == "auto":
                                        fb_cmd[i_c + 1] = "999"
                                if "on" in fb_cmd and "--fit" in cmd:
                                    fit_idx = cmd.index("--fit")
                                    if fit_idx + 1 < len(cmd) and cmd[fit_idx + 1] == "on":
                                        fb_cmd = cmd[:fit_idx] + cmd[fit_idx + 2:]
                                        for i_c in range(len(fb_cmd) - 1):
                                            if fb_cmd[i_c] == "-ngl" and fb_cmd[i_c + 1] == "auto":
                                                fb_cmd[i_c + 1] = "999"
                                self._stderr_tail.clear()
                                proc = subprocess.Popen(fb_cmd, **popen_kwargs)
                                with self._lock:
                                    self._loading_proc = proc
                                threading.Thread(target=_drain_stderr, args=(proc,), daemon=True, name="llama-stderr-drain-fb").start()
                                continue
                            if "failed to load gguf split" in low_err or ("no such file or directory" in low_err and "-of-" in low_err):
                                raise RuntimeError(
                                    f"加载分卷模型失败（缺少关联分卷文件），请前往「我的模型」点击「补全分卷」补齐缺失分片。\n详情：{root_err}"
                                )
                            if "error loading model hyperparameters" in low_err and ".context_length" in low_err:
                                raise RuntimeError(
                                    "该 GGUF 文件缺少主模型超参数（通常是独立拆分的 PLE/Engram 词表分片或附属组件，而非主模型权重文件）。"
                                    f"请前往「我的模型」点击「补全分卷」补充下载主模型权重。\n详情：{root_err}"
                                )
                            if any(k in low_err for k in ("unknown model architecture", "arch not supported", "unsupported model")):
                                store = get_extension_store(self.config_service)
                                try:
                                    info = store.check_updates(force=False).get("llama_cpp") or store.inspect("llama_cpp")
                                except Exception:
                                    info = store.inspect("llama_cpp")
                                if getattr(info, "update_available", False) or not getattr(info, "installed_tag", ""):
                                    raise EngineUpgradeRequiredError(
                                        "llama_cpp",
                                        f"当前模型架构较新，现有 llama.cpp 引擎尚不支持，请点击「更新」升级引擎后再试。\n详情：{root_err}",
                                    )
                                raise RuntimeError(
                                    f"本机 llama.cpp 引擎已是最新官方版 ({info.installed_tag})，但该模型使用的实验架构尚未被官方引擎支持。\n详情：{root_err}"
                                )
                            raise RuntimeError(f"启动模型引擎失败:\n{root_err or '进程异常退出（请检查可用内存或启动参数）'}")
                        try:
                            r = client.get(health_url)
                            if r.status_code == 200:
                                with self._lock:
                                    if int(getattr(self, "_load_generation", 0)) != load_gen:
                                        _terminate_proc_tree(proc)
                                        raise InterruptedError("模型加载已取消")
                                    self._llama_proc = proc
                                    self._loading_proc = None
                                    self._llama_port = port
                                    self._loaded_model = dict(model_record)
                                    self._loaded_signature = target_sig
                                    self._last_active_ts = time.monotonic()
                                return {"mode": cap, "api_base": f"http://127.0.0.1:{port}/v1", "status": "运行中"}
                        except InterruptedError:
                            raise
                        except Exception:
                            pass
                        time.sleep(0.25)

                _terminate_proc_tree(proc)
                raise TimeoutError(f"加载大模型超时（超过 {int(load_timeout_s)} 秒未就绪），请检查模型完整性或可用内存")
            finally:
                with self._lock:
                    if getattr(self, "_loading_proc", None) is proc:
                        self._loading_proc = None

    def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        enable_thinking: bool = True,
        tools: Optional[list[dict[str, Any]]] = None,
        cancel_event: Optional[threading.Event] = None,
        on_chunk: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        from services.gguf_model_service import is_image_to_svg_model, resolve_model_reference_policy
        from services.local_ai_agent_harness import detect_tail_repetition, repair_llm_json

        with self._lock:
            self._active_generations += 1
            self._last_active_ts = time.monotonic()
            base = self.api_base_url
            loaded_rec = dict(self._loaded_model or {})

        try:
            if not base:
                raise RuntimeError("尚未加载对话模型，请先在上方选择或下载一款模型")

            loaded_meta = _enrich_record_gguf_meta(loaded_rec) if loaded_rec else {}
            loaded_arch = str(loaded_meta.get("architecture") or "").lower()
            loaded_low = f"{loaded_rec.get('id', '')} {loaded_rec.get('title', '')}".lower()
            is_qwen_think_family = ("qwen3" in loaded_arch or "qwen3" in loaded_low or "qwen4" in loaded_low)
            is_img2svg = is_image_to_svg_model(loaded_rec)
            is_svg_cap = is_img2svg or (str(loaded_rec.get("capability") or "") == "svg")
            eff_ctx_now = int(self.get_launch_params(str(loaded_rec.get("id") or "")).get("ctx_size") or 0)
            ref_policy = resolve_model_reference_policy(loaded_rec, ctx_size=eff_ctx_now)
            ff_bin, fp_bin = self._resolve_ffmpeg_tools()

            # 组装标准 OpenAI 多模态与 Tool-Call 消息结构
            wire_messages: list[dict[str, Any]] = []
            if is_img2svg:
                wire_messages = prepare_unlimited_svg_messages(messages)
            else:
                _video_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
                _audio_exts = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac"}
                for idx, m in enumerate(messages):
                    is_latest_turn = idx == len(messages) - 1
                    role = m.get("role", "user")
                    if role == "tool":
                        wire_messages.append({
                            "role": "tool",
                            "tool_call_id": str(m.get("tool_call_id") or ""),
                            "name": str(m.get("name") or ""),
                            "content": str(m.get("content") or ""),
                        })
                        continue
                    if role == "assistant" and m.get("tool_calls"):
                        wire_messages.append({
                            "role": "assistant",
                            "content": str(m.get("content") or ""),
                            "tool_calls": list(m["tool_calls"]),
                        })
                        continue

                    raw_content = m.get("content")
                    if isinstance(raw_content, list):
                        wire_messages.append({"role": role, "content": raw_content})
                        continue
                    text = str(raw_content or "")
                    if is_latest_turn and role == "user" and not enable_thinking and is_qwen_think_family:
                        # 仅对支持 /no_think 软指令的 Qwen3+ 架构附加，避免污染其他非预设模型提示词
                        if "/no_think" not in text:
                            text = f"{text}\n/no_think"

                    all_media = [Path(p) for p in (m.get("images") or []) if Path(p).is_file()]
                    vid_paths = [Path(p) for p in (m.get("videos") or []) if Path(p).is_file()] + [
                        p for p in all_media if p.suffix.lower() in _video_exts
                    ]
                    aud_paths = [Path(p) for p in (m.get("audios") or []) if Path(p).is_file()] + [
                        p for p in all_media if p.suffix.lower() in _audio_exts
                    ]
                    img_paths = [
                        p for p in all_media
                        if p.suffix.lower() not in _video_exts and p.suffix.lower() not in _audio_exts
                    ]
                    vid_paths = list(dict.fromkeys(vid_paths))
                    aud_paths = list(dict.fromkeys(aud_paths))
                    img_paths = list(dict.fromkeys(img_paths))

                    max_docs = int(ref_policy.get("max_docs") or 0)
                    doc_paths = [Path(p) for p in (m.get("docs") or []) if Path(p).is_file()]
                    doc_paths = doc_paths[:max_docs] if max_docs > 0 else []
                    if doc_paths:
                        per_doc_chars = max(4000, 24000 // max(1, len(doc_paths)))
                        doc_blocks = []
                        for dp in doc_paths:
                            try:
                                doc_blocks.append(f"【参考文档：{dp.name}】\n{extract_document_text(dp, max_chars=per_doc_chars)}")
                            except Exception as exc:
                                doc_blocks.append(f"【文档 {dp.name} 解析失败: {exc}】")
                        text = "\n\n".join(doc_blocks) + ("\n\n" + text if text else "")

                    max_imgs = int(ref_policy.get("max_images") or 0)
                    max_vids = int(ref_policy.get("max_videos") or 0)
                    max_auds = int(ref_policy.get("max_audios") or 0)

                    if img_paths and max_imgs <= 0:
                        if is_latest_turn and role == "user":
                            raise ValueError("当前模型不支持图片输入，请切换支持「图片输入」的视觉模型后再试。")
                        img_paths = []
                    elif len(img_paths) > max_imgs:
                        img_paths = img_paths[:max_imgs]

                    if vid_paths and max_vids <= 0:
                        if is_latest_turn and role == "user":
                            raise ValueError("当前模型不支持视频参考输入，请切换支持视频理解的视觉模型（如 Qwen2.5/3-VL、Qwen3.5、MiniCPM-V/o）或改传静态图片。")
                        vid_paths = []
                    elif len(vid_paths) > max_vids:
                        vid_paths = vid_paths[:max_vids]

                    if aud_paths and max_auds <= 0:
                        if is_latest_turn and role == "user":
                            raise ValueError("当前模型不含原生音频理解投影器，不支持语音附件输入，请切换 Omni 全模态模型。")
                        aud_paths = []
                    elif len(aud_paths) > max_auds:
                        aud_paths = aud_paths[:max_auds]

                    if img_paths or vid_paths or aud_paths:
                        vframe_budget = max(2, int(ref_policy.get("vlm_max_video_frames") or 4))
                        per_vid_frames = max(2, vframe_budget // max(1, len(vid_paths))) if vid_paths else 0
                        est_visual_total = len(img_paths) + len(vid_paths) * per_vid_frames
                        eff_img_side = compute_adaptive_vlm_image_max_side(
                            int(ref_policy.get("max_image_side") or 1536),
                            est_visual_total,
                        )
                        eff_vid_side = min(896, eff_img_side)

                        parts: list[dict[str, Any]] = [
                            {"type": "image_url", "image_url": {"url": encode_image_for_vlm(ip, max_side=eff_img_side)}}
                            for ip in img_paths
                        ]
                        for vp in vid_paths:
                            for frame_uri in extract_video_frames_for_vlm(vp, max_frames=per_vid_frames, max_side=eff_vid_side):
                                parts.append({"type": "image_url", "image_url": {"url": frame_uri}})
                        max_aud_dur = float(ref_policy.get("max_audio_duration_s") or 60.0)
                        for ap in aud_paths:
                            parts.append(
                                encode_audio_for_omni(
                                    ap,
                                    max_duration_s=max_aud_dur,
                                    ffmpeg_bin=ff_bin,
                                    ffprobe_bin=fp_bin,
                                )
                            )
                        if vid_paths and not img_paths:
                            default_q = "请详细分析这段视频画面。"
                        elif aud_paths and not img_paths and not vid_paths:
                            default_q = "请听取并理解这段音频内容。"
                        else:
                            default_q = "请详细分析这些图片。" if len(img_paths) > 1 else "请详细分析这张图片。"
                        parts.append({"type": "text", "text": text or default_q})
                        wire_messages.append({"role": role, "content": parts})
                    else:
                        wire_messages.append({"role": role, "content": text})

            eff_max_tokens = -1 if int(max_tokens or 0) <= 0 else max(64, int(max_tokens))
            if is_img2svg:
                # 严格遵循 baidu/Unlimited-SVG 推荐采样：零重复惩罚、禁用 top_k/min_p 截断、不传 thinking kwargs
                payload: dict[str, Any] = {
                    "model": loaded_rec.get("title", "local-gguf"),
                    "messages": wire_messages,
                    "temperature": max(0.0, float(temperature)),
                    "max_tokens": eff_max_tokens,
                    "top_p": 1.0,
                    "top_k": 0,
                    "min_p": 0.0,
                    "repeat_penalty": 1.0,
                    "stream": True,
                }
            else:
                quant_up = str(loaded_rec.get("quant") or "").upper()
                is_low_bit_quant = any(tag in quant_up for tag in ("IQ1", "IQ2", "Q2"))
                eff_top_k = int(loaded_meta.get("sampling_top_k") or 0) or (20 if is_low_bit_quant else 40)
                eff_top_p = float(loaded_meta.get("sampling_top_p") or 0.0) or 0.95
                eff_min_p = float(loaded_meta.get("sampling_min_p") or 0.0) or (0.02 if is_low_bit_quant else 0.01)

                payload = {
                    "model": loaded_rec.get("title", "local-gguf"),
                    "messages": wire_messages,
                    "temperature": float(temperature),
                    "max_tokens": eff_max_tokens,
                    "top_k": eff_top_k,
                    "top_p": eff_top_p,
                    "min_p": eff_min_p,
                    "stream": True,
                    "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
                }
                if tools:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto"

            t0 = time.perf_counter()
            ttft_ms = 0.0
            t_first_tok = 0.0
            token_chunks = 0
            server_tps = 0.0
            server_tokens = 0
            reasoning_buf: list[str] = []
            content_buf: list[str] = []
            tool_calls_acc: dict[int, dict[str, Any]] = {}

            inf_timeout_s = self.get_inference_timeout_s()
            read_timeout: Optional[float] = inf_timeout_s if inf_timeout_s > 0 else None
            with httpx.Client(timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=5.0)) as client:
                def _stream_once(req_payload: dict[str, Any]) -> tuple[int, str]:
                    nonlocal ttft_ms, t_first_tok, token_chunks, server_tps, server_tokens
                    reasoning_buf.clear()
                    content_buf.clear()
                    tool_calls_acc.clear()
                    token_chunks = 0
                    ttft_ms = 0.0
                    t_first_tok = 0.0
                    server_tps = 0.0
                    server_tokens = 0
                    with client.stream("POST", f"{base}/chat/completions", json=req_payload) as resp:
                        if resp.status_code >= 400:
                            return resp.status_code, resp.read().decode("utf-8", errors="replace")[:400]
                        for raw_line in resp.iter_lines():
                            if cancel_event and cancel_event.is_set():
                                break
                            line = raw_line.strip()
                            if not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                pkt = json.loads(data_str)
                            except Exception:
                                continue
                            timings_obj = pkt.get("timings")
                            if isinstance(timings_obj, dict):
                                if timings_obj.get("predicted_per_second"):
                                    server_tps = round(float(timings_obj["predicted_per_second"]), 1)
                                if timings_obj.get("predicted_n"):
                                    server_tokens = int(timings_obj["predicted_n"])
                            usage_obj = pkt.get("usage")
                            if isinstance(usage_obj, dict) and usage_obj.get("completion_tokens") and not server_tokens:
                                server_tokens = int(usage_obj["completion_tokens"])
                            choices = pkt.get("choices") or []
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or {}
                            r_tok = delta.get("reasoning_content") or ""
                            c_tok = delta.get("content") or ""
                            tc_deltas = delta.get("tool_calls") or []
                            if not r_tok and not c_tok and not tc_deltas:
                                continue
                            now_perf = time.perf_counter()
                            if ttft_ms == 0.0:
                                t_first_tok = now_perf
                                ttft_ms = round((now_perf - t0) * 1000.0, 1)
                            token_chunks += 1
                            if r_tok:
                                reasoning_buf.append(r_tok)
                            if c_tok:
                                content_buf.append(c_tok)
                            for tc_d in tc_deltas:
                                if not isinstance(tc_d, dict):
                                    continue
                                tc_idx = int(tc_d.get("index") or 0)
                                slot = tool_calls_acc.setdefault(
                                    tc_idx,
                                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                                )
                                if tc_d.get("id"):
                                    slot["id"] = str(tc_d["id"])
                                fn_d = tc_d.get("function") or {}
                                if fn_d.get("name"):
                                    slot["function"]["name"] += str(fn_d["name"])
                                if fn_d.get("arguments"):
                                    slot["function"]["arguments"] += str(fn_d["arguments"])

                            joined_content = "".join(content_buf)
                            # 小模型流式末尾死循环复读实时截断保护（SVG 含大量相似坐标 <path>，禁用数字掩码复读截断避免误杀）
                            if (not is_svg_cap) and c_tok and (token_chunks % 36 == 0) and len(joined_content) >= 480:
                                trimmed = detect_tail_repetition(joined_content)
                                if trimmed is not None:
                                    content_buf.clear()
                                    content_buf.append(trimmed)
                                    break

                            inline_think, clean_ans = split_think_and_answer(joined_content)
                            full_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
                            if server_tps > 0:
                                tps = server_tps
                            elif token_chunks >= 2 and t_first_tok > 0:
                                tps = round((token_chunks - 1) / max(0.02, time.perf_counter() - t_first_tok), 1)
                            else:
                                elapsed = max(0.05, time.perf_counter() - t0)
                                tps = round(token_chunks / elapsed, 1)
                            if on_chunk and (r_tok or c_tok):
                                on_chunk({
                                    "thinking": full_think,
                                    "answer": clean_ans if ("<think>" in joined_content) else joined_content,
                                    "ttft_ms": ttft_ms,
                                    "tps": tps,
                                    "tokens": server_tokens or token_chunks,
                                })
                        return 200, ""

                st_code, err_body = _stream_once(payload)
                if st_code >= 400 and "chat_template_kwargs" in payload:
                    fallback_payload = dict(payload)
                    fallback_payload.pop("chat_template_kwargs", None)
                    st_code, err_body = _stream_once(fallback_payload)
                if st_code >= 400 and "tools" in payload:
                    # 兼容社区无原生 tools Jinja 宏的 GGUF 模板：自动降级为 <tool_call> 文本协议
                    xml_payload = dict(payload)
                    xml_payload.pop("chat_template_kwargs", None)
                    xml_tools = xml_payload.pop("tools", [])
                    xml_payload.pop("tool_choice", None)
                    compact_defs = json.dumps(
                        [
                            {
                                "name": (fn := (t.get("function") or {})).get("name", ""),
                                "description": fn.get("description", ""),
                                "parameters": fn.get("parameters", {}),
                            }
                            for t in xml_tools
                            if isinstance(t, dict)
                        ],
                        ensure_ascii=False,
                    )
                    xml_instruction = (
                        f"\n\n【工具调用格式】需要调用工具时，请严格输出：\n"
                        f'<tool_call>{{"name": "工具名", "arguments": {{...}}}}</tool_call>\n'
                        f"可用工具列表：{compact_defs}"
                    )
                    flat_msgs: list[dict[str, Any]] = []
                    for wm in wire_messages:
                        if wm["role"] == "system" and not flat_msgs:
                            flat_msgs.append({"role": "system", "content": str(wm.get("content") or "") + xml_instruction})
                        elif wm["role"] == "assistant" and wm.get("tool_calls"):
                            tc_lines = [
                                f"<tool_call>{json.dumps({'name': c['function']['name'], 'arguments': repair_llm_json(c['function'].get('arguments'))}, ensure_ascii=False)}</tool_call>"
                                for c in wm["tool_calls"]
                            ]
                            flat_msgs.append({"role": "assistant", "content": ((wm.get("content") or "") + "\n" + "\n".join(tc_lines)).strip()})
                        elif wm["role"] == "tool":
                            flat_msgs.append({"role": "user", "content": f"【工具 {wm.get('name')} 返回结果】\n{wm.get('content')}"})
                        else:
                            flat_msgs.append(wm)
                    if not flat_msgs or flat_msgs[0]["role"] != "system":
                        flat_msgs.insert(0, {"role": "system", "content": xml_instruction.strip()})
                    xml_payload["messages"] = flat_msgs
                    st_code, err_body = _stream_once(xml_payload)
                if st_code >= 400:
                    raise RuntimeError(f"本地推理请求异常 ({st_code}): {err_body}")
        finally:
            with self._lock:
                self._active_generations = max(0, self._active_generations - 1)
                self._last_active_ts = time.monotonic()

        joined_final = "".join(content_buf)
        if not is_svg_cap:
            trimmed_final = detect_tail_repetition(joined_final)
            if trimmed_final is not None:
                joined_final = trimmed_final
        inline_think, clean_ans = split_think_and_answer(joined_final)
        final_think = ("\n".join(filter(None, ["".join(reasoning_buf).strip(), inline_think]))).strip()
        final_ans = clean_ans if ("<think>" in joined_final) else joined_final
        final_tool_calls = [
            {
                "id": slot["id"] or f"call_{idx}_{uuid.uuid4().hex[:6]}",
                "type": "function",
                "function": slot["function"],
            }
            for idx, slot in sorted(tool_calls_acc.items())
            if slot["function"]["name"]
        ]
        now_end = time.perf_counter()
        final_tokens = server_tokens or token_chunks
        if server_tps > 0:
            final_tps = server_tps
        elif token_chunks >= 2 and t_first_tok > 0:
            final_tps = round((token_chunks - 1) / max(0.02, now_end - t_first_tok), 1)
        else:
            elapsed = max(0.05, now_end - t0)
            final_tps = round(final_tokens / elapsed, 1) if final_tokens > 0 else 0.0
        return {
            "thinking": final_think,
            "answer": final_ans,
            "tool_calls": final_tool_calls,
            "svg_code": extract_svg_block(final_ans),
            "ttft_ms": ttft_ms,
            "tps": final_tps,
            "tokens": final_tokens,
        }

    def bind_as_default_mtools_ai(self, *, model_id: str = "") -> str:
        from services.local_ai_api_server import LocalAiApiServer

        api_srv = LocalAiApiServer.instance(self.config_service)
        if api_srv.is_running:
            base = api_srv.base_url
            api_key = str(api_srv.get_config().get("api_key") or "").strip() or "local-gguf"
        else:
            base = self.api_base_url
            api_key = "local-gguf"
        if not base:
            raise RuntimeError("请先加载一款对话大模型或开启本地 API 服务，再绑定为全局本地 AI")
        model_name = model_id or (self._loaded_model or {}).get("id") or (self._loaded_model or {}).get("title", "local-gguf")
        cs = self.config_service
        cs.set_config_value("ai_translate_base_url", base)
        cs.set_config_value("ai_translate_api_key", api_key)
        cs.set_config_value("ai_translate_model", model_name)

        cs.set_config_value("video_subtitle_use_ai_fix", True)
        cs.set_config_value("video_subtitle_ai_fix_base_url", base)
        cs.set_config_value("video_subtitle_ai_fix_api_key", api_key)
        cs.set_config_value("video_subtitle_ai_fix_model", model_name)
        return base
