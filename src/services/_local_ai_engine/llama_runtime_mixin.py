# -*- coding: utf-8 -*-
"""llama.cpp 常驻推理服务管理、会话持久化与流式对话/Agent 工具调用 Mixin。"""

from __future__ import annotations

import copy
from contextlib import contextmanager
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
from .desktop_context import DesktopContext
from .context_window import (
    AUTO_CONTEXT, UNKNOWN_CONTEXT, ContextExpansion, estimate_memory, fit_chat_history, initial_context, memory_context_limit,
)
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


def _llama_device_summary(lines: Sequence[str]) -> str:
    """仅报告引擎实际确认加载的层数，避免把已发现显卡误报为已启用 GPU。"""
    devices: list[str] = []
    layers = ""
    for line in lines:
        device = re.search(r"using device (\S+) \(([^)]+)\)", line)
        if device:
            label = f"{device[1]} · {device[2]}"
            if label not in devices:
                devices.append(label)
        offload = re.search(r"offloaded (\d+)/(\d+) layers to GPU", line)
        if offload:
            layers = f"GPU {offload[1]}/{offload[2]} 层" if int(offload[1]) else "CPU 推理"
    if not layers or layers == "CPU 推理":
        return layers
    return " · ".join([*devices, layers])


def _llama_auto_args(
    model: Path, projector: str, gpu_id: int, flags: set[str], *, device_mib: int = 0,
) -> list[str]:
    """Windows 桌面显卡余量不足时，给桌面合成、临时缓冲区留出空间。"""
    from services.gguf_model_service import _SHARD_RE, detect_hardware_budget

    if flags.intersection({"-ngl", "--gpu-layers", "--n-gpu-layers", "--tensor-split", "-ts", "--device", "-dev"}):
        return []
    # 刚卸载上一个模型，市场页缓存的空闲显存可能已失效。
    hw = detect_hardware_budget(gpu_id, refresh=True)
    free_gb = float(hw.get("free_vram_gb") or 0)
    total_gb = float(hw.get("vram_gb") or 0)
    if total_gb <= 0 or hw.get("is_unified_memory"):
        return []
    mm = Path(projector) if projector and Path(projector).is_file() else None
    # 本地导入的分卷模型可能只登记了首卷。完整性检查已确认各卷存在。
    split = _SHARD_RE.match(model.name)
    if split:
        weights = sum(
            model.with_name(f"{split[1]}-{i:05d}-of-{split[3]}.gguf").stat().st_size
            for i in range(1, int(split[3]) + 1)
        )
    else:
        weights = model.stat().st_size
    # 小模型的长上下文也可能填满显存。估算工具缺失时保留按文件大小判断的兼容路径。
    required_mb = max(weights / (1024 ** 2), device_mib) + (mm.stat().st_size / (1024 ** 2) if mm else 0)
    reserve_mb = max(1024, min(2560, int(total_gb * 1024 * 0.25)))
    if required_mb + reserve_mb <= free_gb * 1024:
        return []

    # 需要跨设备分层时，长提示词预填充还有传输和临时分配的峰值。
    if device_mib > free_gb * 1024 and total_gb >= 8:
        reserve_mb += 1024
    args = []
    if not flags.intersection({"--fit-target", "-fitt", "--fit", "-fit"}):
        args.extend(["--fit-target", str(reserve_mb)])
    if not flags.intersection({"-ub", "--ubatch-size"}):
        args.extend(["-ub", "128"])
    # llama.cpp 的模型预算不含随后加载的视觉投影器。保留看图能力，仅把编码移至 CPU。
    if mm and not flags.intersection({"--mmproj-offload", "--no-mmproj-offload", "--mmproj-device", "-mmdev"}):
        args.append("--no-mmproj-offload")
    return args


def _apply_chat_budget(
    client, base: str, payload: dict[str, Any], ctx: int, *, limit_thinking: bool, ceiling: int = 0,
    desktop_context: Optional[DesktopContext] = None, original: Optional[list[dict]] = None,
) -> None:
    """用 llama.cpp 自己的模板和图片计数，给正式回复留出空间。旧引擎可能没有计数接口。"""
    if ctx > 0:
        available = fit_chat_history(client, base, payload, ctx, ceiling=ceiling,
                                     desktop_context=desktop_context, original=original)
        requested = payload["max_tokens"]
        payload["max_tokens"] = min(available, requested) if requested > 0 else available

    if limit_thinking:
        output = payload["max_tokens"]
        # 长历史时最多用剩余输出的一半思考；短历史时也给正文保留大部分上下文。
        budget = min((ctx or 8192) // 4, output // 2 if output > 0 else 2048)
        # 简短识图提问不必消耗长上下文的全部思考预算。
        last = payload["messages"][-1] if payload["messages"] else {}
        parts = last.get("content")
        if last.get("role") == "user" and isinstance(parts, list) and not payload.get("tools"):
            images = [p for p in parts if isinstance(p, dict) and p.get("type") == "image_url"]
            question = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
            if len(images) == 1 and len(question.strip()) <= 24:
                budget = min(budget, 256)
        payload["reasoning_budget_tokens"] = budget


class LlamaRuntimeMixin:
    """llama-server 常驻生命周期、计算设备策略、会话持久化与流式多模态对话。"""

    DEFAULT_LAUNCH_PARAMS: dict[str, Any] = {
        "ctx_size": AUTO_CONTEXT,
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
                # 旧版模型设置只保存层数，不能让全局 device_mode 覆盖专属层数。
                if ov.get("n_gpu_layers") not in (None, "") and not ov.get("device_mode"):
                    layers = int(ov["n_gpu_layers"])
                    merged["device_mode"] = "cpu" if layers == 0 else ("custom" if layers > 0 else "gpu")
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
                valid_sessions: list[dict[str, Any]] = []
                for sess in data:
                    if not isinstance(sess, dict):
                        continue
                    sid = sess.get("id")
                    msgs = sess.get("messages")
                    if not isinstance(sid, str) or not sid.strip() or not isinstance(msgs, list):
                        continue
                    sess.setdefault("title", "")
                    for msg in msgs:
                        if not isinstance(msg, dict):
                            continue
                        for path_key in ("image_path", "video_path", "audio_path", "svg_path"):
                            ip = str(msg.get(path_key) or "")
                            if ip and not Path(ip).is_file():
                                rebased = out_studio / Path(ip.replace("\\", "/")).name
                                if rebased.is_file():
                                    msg[path_key] = str(rebased)
                    valid_sessions.append(sess)
                return valid_sessions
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
            if (
                self._active_generations > 0
                or int(getattr(self, "_active_llama_loads", 0)) > 0
                or int(getattr(self, "_active_tts_ops", 0)) > 0
                or (self._tts_proc is not None and self._tts_proc.poll() is None)
            ):
                raise RuntimeError("大模型正在加载、推理或合成语音，请先停止当前任务后再更新扩展")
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
            if (
                int(getattr(self, "_active_sd_ops", 0)) > 0
                or (self._sd_proc is not None and self._sd_proc.poll() is None)
            ):
                raise RuntimeError("正在执行生图或视频任务，请等待或取消后再更新扩展")

    def _unload_model_with_gen(self, *, force: bool = True, expected_id: Optional[str] = None) -> tuple[bool, int]:
        with self._lock:
            if expected_id is not None and (self._loaded_model or {}).get("id") != expected_id:
                return False, int(getattr(self, "_load_generation", 0))
            if not force and self._active_generations > 0:
                return False, int(getattr(self, "_load_generation", 0))
            new_gen = int(getattr(self, "_load_generation", 0)) + 1
            self._load_generation = new_gen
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
        return True, new_gen

    def unload_model(self, *, force: bool = True, expected_id: Optional[str] = None) -> bool:
        ok, _gen = self._unload_model_with_gen(force=force, expected_id=expected_id)
        return ok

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

    def load_model(
        self,
        model_record: dict[str, Any],
        *,
        ctx_size: Optional[int] = None,
        minimum_context: int = 0,
        desktop_chat: bool = False,
        cancel_event: Optional[threading.Event] = None,
        on_loading: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """挂载指定模型：生图/视频/语音/生曲按需单次调用；语言/多模态模型按配置参数拉起常驻 llama-server。"""
        with self._lock:
            self._active_llama_loads = int(getattr(self, "_active_llama_loads", 0)) + 1
        try:
            return self._load_model_impl(
                model_record,
                ctx_size=ctx_size,
                minimum_context=minimum_context,
                desktop_chat=desktop_chat,
                cancel_event=cancel_event,
                on_loading=on_loading,
            )
        finally:
            with self._lock:
                self._active_llama_loads = max(0, int(getattr(self, "_active_llama_loads", 0)) - 1)

    def _load_model_impl(
        self,
        model_record: dict[str, Any],
        *,
        ctx_size: Optional[int] = None,
        minimum_context: int = 0,
        desktop_chat: bool = False,
        cancel_event: Optional[threading.Event] = None,
        on_loading: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """load_model 实际执行体（外层维护 _active_llama_loads 计数）。"""
        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("模型加载已取消")

        check_cancelled()
        cap = str(model_record.get("capability") or "chat")
        model_path = Path(str(model_record["model_path"]))
        if not model_path.is_file():
            raise FileNotFoundError(f"模型文件不存在: {model_path}")

        from services.gguf_model_service import (
            _SHARD_RE,
            _is_ple_or_ngram_gguf,
            check_missing_gguf_shards,
            inspect_gguf_file,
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
            with self._get_lifecycle_lock():
                check_cancelled()
                self._resolve_engine_binary("sd_cpp")
                self.unload_model()
                with self._lock:
                    self._loaded_model = dict(model_record)
            return {"mode": cap, "status": "已就绪（生成完成后自动释放内存）"}

        if cap in ("tts", "music_gen"):
            with self._get_lifecycle_lock():
                check_cancelled()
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
        configured_ctx = int(ctx_size) if ctx_size is not None else int(lp.get("ctx_size", AUTO_CONTEXT))
        native_ctx = int(meta.get("context_length") or 0)
        adaptive = configured_ctx == AUTO_CONTEXT
        turn_minimum = minimum_context
        eff_ctx = configured_ctx
        if adaptive:
            # 已扩容的常驻进程保持当前容量，避免每轮先缩容再重载。
            current = self.loaded_model or {}
            if current.get("id") == mid and current.get("llama_adaptive_context"):
                minimum_context = max(minimum_context, int(current.get("llama_requested_context") or 0))
            eff_ctx = initial_context(native_ctx, int(lp.get("max_tokens", 4096)), minimum=minimum_context)
        elif configured_ctx == 0:
            eff_ctx = native_ctx
        if is_img2svg and not has_user_ctx_override and native_ctx >= 16384 and 0 < eff_ctx < min(native_ctx, 32768):
            # Unlimited-SVG 视觉前缀约 1200 tokens，复杂矢量图常输出 10K~30K tokens，未设专属覆盖时自动抬升至原生 32K 上下文
            eff_ctx = min(native_ctx, 32768)
        if eff_ctx > 0 and native_ctx > 0 and not has_user_ctx_override and eff_ctx > native_ctx:
            eff_ctx = native_ctx
        eff_ngl = int(comp["effective_ngl"])
        llama_use_gpu = bool(comp["llama_use_gpu"])
        gpu_dev_id = int(comp["gpu_device_id"])
        threads = int(comp["effective_threads"])
        parallel = int(lp.get("parallel", 1))
        flash_attn = bool(lp.get("flash_attn", True)) and llama_use_gpu
        kv_type = str(lp.get("kv_cache_type") or "f16").lower()
        extra_args_str = str(lp.get("extra_args") or "").strip()
        try:
            extra_args = shlex.split(extra_args_str)
        except ValueError:
            extra_args = []
        flags = {arg.split("=", 1)[0] for arg in extra_args if arg.startswith("-")}
        explicit_ctx = bool(flags.intersection({"-c", "--ctx-size"}))
        adaptive = adaptive and not explicit_ctx
        may_compact = desktop_chat and adaptive and int(lp.get("max_tokens", 4096)) <= 0
        use_jinja = bool(meta.get("has_chat_template", True))
        arch_low = str(meta.get("architecture") or "").lower()

        # 旧版安装记录也可能给一体包配了外置词表，不能让 --ple 覆盖内置张量。
        auto_ple = not inspect_gguf_file(model_path).get("has_embedded_ple") and not flags.intersection(
            {"--ple", "--shard"}
        )
        ple_path = str(model_record.get("ple_path") or "").strip() if auto_ple else ""
        if ple_path and not Path(ple_path).is_file():
            sib_cand = model_path.parent / Path(ple_path).name
            ple_path = str(sib_cand) if sib_cand.is_file() else ""
        if auto_ple and not ple_path and arch_low == "qwen4exp" and not _SHARD_RE.match(model_path.name):
            for sib in sorted(model_path.parent.glob("*.gguf")):
                if sib != model_path and sib.is_file() and _is_ple_or_ngram_gguf(sib.name):
                    ple_path = str(sib)
                    break

        mmproj = str(model_record.get("mmproj_path") or "").strip()
        target_sig = (
            mid,
            cap,
            str(model_path),
            mmproj,
            eff_ctx,
            adaptive,
            native_ctx,
            llama_use_gpu,
            eff_ngl,
            comp["ngl_cli"],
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
            check_cancelled()
            # 若当前已加载同一模型且启动参数与计算设备完全一致，直接复用并刷新保活时间
            with self._lock:
                if (
                    self.is_llama_running
                    and self._loaded_model
                    and self._loaded_signature == target_sig
                    and (not self._loaded_model.get("llama_compact_context") or (
                        may_compact and turn_minimum <= self._loaded_model["llama_allocated_context"]
                    ))
                ):
                    self._last_active_ts = time.monotonic()
                    return {"mode": cap, "api_base": self.api_base_url, "status": "运行中"}
                if self._active_generations > 0 and self.is_llama_running:
                    raise RuntimeError("当前大模型正在生成回复，请先停止生成后再切换模型或调整参数")

            if on_loading:
                on_loading()
            llama_bin = self._resolve_engine_binary("llama_cpp")
            check_cancelled()
            unloaded_ok, load_gen = self._unload_model_with_gen(force=False)
            if not unloaded_ok:
                raise RuntimeError("模型仍在处理请求，请等待完成后再切换")

            ngl_cli = str(comp.get("ngl_cli") or eff_ngl)
            requested_context = eff_ctx
            memory_limit = 0
            estimate = None
            if not explicit_ctx and (eff_ctx > 65536 or (eff_ctx >= 16384 and ngl_cli == "auto" and sys.platform == "win32")):
                estimate = estimate_memory(
                    llama_bin, model_path, eff_ctx, use_gpu=llama_use_gpu, kv=kv_type,
                    parallel=parallel, flash=flash_attn, ple=ple_path,
                )
            compacted = False
            if (may_compact and not turn_minimum and estimate and ngl_cli == "auto" and parallel == 1
                    and eff_ctx <= 65536 and not is_img2svg
                    and not flags.intersection({"-ngl", "--gpu-layers", "--n-gpu-layers", "-ts", "--tensor-split",
                                                "-dev", "--device", "--no-kv-offload", "-nkvo"})):
                from services.gguf_model_service import detect_hardware_budget

                hw = detect_hardware_budget(gpu_dev_id, refresh=True)
                if not hw.get("is_unified_memory"):
                    eff_ctx = estimate.startup_context(eff_ctx, int(float(hw.get("free_vram_gb") or 0) * 1024))
                    compacted = eff_ctx < requested_context
            if adaptive:
                memory_limit = memory_context_limit(
                    llama_bin, model_path, eff_ctx, gpu_id=gpu_dev_id, use_gpu=llama_use_gpu, kv=kv_type,
                    parallel=parallel, flash=flash_attn, ple=ple_path, projector=mmproj, estimate=estimate,
                )
                if memory_limit:
                    eff_ctx = min(eff_ctx, memory_limit)
                check_cancelled()
            ctx_arg = "0" if eff_ctx <= 0 else str(max(256, eff_ctx))
            port = _pick_free_port()
            cmd = [
                str(llama_bin),
                "-m", str(model_path),
                "--host", "127.0.0.1",
                "--port", str(port),
                "-ngl", ngl_cli,
                "-fa", "on" if flash_attn else "off",
            ]
            if not explicit_ctx:
                cmd.extend(["-c", ctx_arg])
            if ngl_cli == "auto":
                if not flags.intersection({"--fit", "-fit"}):
                    cmd.extend(["--fit", "on"])
                if sys.platform == "win32":
                    device_mib = estimate.device_mib if estimate else 0
                    if compacted:
                        device_mib -= estimate.device_cache_mib * (requested_context - eff_ctx) // requested_context
                    cmd.extend(_llama_auto_args(model_path, mmproj, gpu_dev_id, flags, device_mib=device_mib))
            if not llama_use_gpu:
                cmd.extend(["--device", "none"])
            elif gpu_dev_id > 0 and sys.platform != "darwin":
                cmd.extend(["-sm", "none", "-mg", str(gpu_dev_id)])
            if use_jinja:
                cmd.append("--jinja")
            if threads > 0:
                cmd.extend(["-t", str(threads)])
            # 新版 llama-server 未指定时会自动开 4 个槽位，即使界面选的是单路。
            if parallel > 0 and not flags.intersection({"-np", "--parallel"}):
                cmd.extend(["-np", str(parallel)])
            if eff_ctx >= 262144 and not explicit_ctx:
                if not flags.intersection({"--cache-ram", "-cram"}):
                    cmd.extend(["--cache-ram", "256"])
                if not flags.intersection({"--ctx-checkpoints", "--swa-checkpoints", "-ctxcp"}):
                    cmd.extend(["--ctx-checkpoints", "2"])
            if kv_type in ("q8_0", "q4_0"):
                cmd.extend(["-ctk", kv_type, "-ctv", kv_type])
            if mmproj and Path(mmproj).is_file():
                cmd.extend(["--mmproj", mmproj])
            if ple_path and Path(ple_path).is_file():
                cmd.extend(["--ple", ple_path])
            if ple_path or arch_low == "qwen4exp":
                if not flags.intersection({"--load-mode", "-lm", "--lazy-mode", "-lzm", "--override-tensor", "-ot"}):
                    cmd.extend(["--load-mode", "mmap", "--lazy-mode", "on"])
                    # 自动模式下 lazy 已按需读取 PLE，强制 -ot 会阻止 --fit 在显存不足时重新分层。
                    if ngl_cli != "auto":
                        cmd.extend(["-ot", "per_layer_token_embd=CPU"])
            cmd.extend(extra_args)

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
            # 新版 llama-server 默认日志级别省略设备与实际卸载层数。
            if llama_use_gpu and not flags.intersection({"-lv", "--verbosity", "--log-verbosity"}):
                popen_kwargs["env"].setdefault("LLAMA_ARG_LOG_VERBOSITY", "4")

            check_cancelled()
            proc = subprocess.Popen(cmd, **popen_kwargs)
            with self._lock:
                if int(getattr(self, "_load_generation", 0)) != load_gen:
                    stale_proc = proc
                else:
                    stale_proc = None
                    self._loading_proc = proc
            if stale_proc is not None:
                _terminate_proc_tree(stale_proc)
                raise InterruptedError("模型加载已取消")

            device_lines: list[str] = []

            def _drain_stderr(p: subprocess.Popen) -> None:
                try:
                    if p.stderr is not None:
                        for raw_line in iter(p.stderr.readline, b""):
                            line = raw_line.decode("utf-8", errors="replace").strip()
                            if line:
                                self._stderr_tail.append(line)
                                if self._loading_proc is p and ("using device " in line or "offloaded " in line):
                                    device_lines.append(line)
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
            retried_fit = False
            try:
                with httpx.Client(timeout=1.5, trust_env=False) as client:
                    while deadline is None or time.monotonic() < deadline:
                        check_cancelled()
                        with self._lock:
                            aborted = int(getattr(self, "_load_generation", 0)) != load_gen
                        if aborted:
                            raise InterruptedError("模型加载已取消")
                        if proc.poll() is not None:
                            time.sleep(0.03)
                            tail_lines = list(self._stderr_tail)
                            full_err = "\n".join(tail_lines)
                            root_err = _extract_llama_root_error(tail_lines)
                            low_err = full_err.lower()
                            # 旧版若仅缺少 --fit-target，保留自动分层，避免退化为强制全量加载。
                            if ngl_cli == "auto" and not retried_fit and any(
                                tok in low_err
                                for tok in ("invalid argument: auto", "invalid value 'auto'", "unknown option: --fit", "invalid argument: --fit")
                            ):
                                fb_cmd = list(cmd)
                                if "--fit-target" in fb_cmd:
                                    if "--fit-target" not in low_err:
                                        raise EngineUpgradeRequiredError("llama_cpp", "当前引擎不支持自动显存分配，请更新引擎或手动设置 GPU 层数")
                                    idx = fb_cmd.index("--fit-target")
                                    del fb_cmd[idx:idx + 2]
                                else:
                                    fb_cmd[fb_cmd.index("-ngl") + 1] = "999"
                                    if "--fit" in fb_cmd:
                                        idx = fb_cmd.index("--fit")
                                        del fb_cmd[idx:idx + 2]
                                retried_fit = True
                                self._stderr_tail.clear()
                                device_lines.clear()
                                check_cancelled()
                                proc = subprocess.Popen(fb_cmd, **popen_kwargs)
                                with self._lock:
                                    if int(getattr(self, "_load_generation", 0)) != load_gen:
                                        stale_fb_proc = proc
                                    else:
                                        stale_fb_proc = None
                                        self._loading_proc = proc
                                if stale_fb_proc is not None:
                                    _terminate_proc_tree(stale_fb_proc)
                                    raise InterruptedError("模型加载已取消")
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
                                check_cancelled()
                                slot_ctx = eff_ctx or native_ctx
                                try:
                                    slots = client.get(f"http://127.0.0.1:{port}/slots").json()
                                    slot_ctx = min(int(s["n_ctx"]) for s in slots if int(s["n_ctx"]) > 0)
                                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                                    pass
                                with self._lock:
                                    check_cancelled()
                                    if int(getattr(self, "_load_generation", 0)) != load_gen:
                                        raise InterruptedError("模型加载已取消")
                                    self._llama_proc = proc
                                    self._loading_proc = None
                                    self._llama_port = port
                                    self._loaded_model = dict(
                                        model_record,
                                        llama_context_size=slot_ctx,
                                        llama_requested_context=requested_context,
                                        llama_memory_limit=memory_limit,
                                        llama_allocated_context=eff_ctx,
                                        llama_adaptive_context=adaptive,
                                        llama_compact_context=compacted,
                                        llama_native_context=native_ctx,
                                        llama_custom_reasoning_budget="--reasoning-budget" in flags,
                                        llama_device_summary=_llama_device_summary(device_lines) if llama_use_gpu else "CPU 推理",
                                    )
                                    self._loaded_signature = target_sig
                                    self._last_active_ts = time.monotonic()
                                return {"mode": cap, "api_base": f"http://127.0.0.1:{port}/v1", "status": "运行中"}
                        except InterruptedError:
                            raise
                        except Exception:
                            pass
                        if cancel_event is None:
                            time.sleep(0.25)
                        else:
                            cancel_event.wait(0.25)

                raise TimeoutError(f"加载大模型超时（超过 {int(load_timeout_s)} 秒未就绪），请检查模型完整性或可用内存")
            finally:
                with self._lock:
                    if getattr(self, "_loading_proc", None) is proc:
                        self._loading_proc = None
                    failed = self._llama_proc is not proc
                if failed:
                    _terminate_proc_tree(proc)

    @contextmanager
    def model_request(self, model_id: str):
        """网关直通请求与桌面推理共用生命周期计数，不改变请求内容。"""
        with self._lock:
            base_url = self.api_base_url
            if (self._loaded_model or {}).get("id") != model_id or not base_url:
                raise RuntimeError("模型已切换，请重新请求")
            self._active_generations += 1
            self._last_active_ts = time.monotonic()
        try:
            yield base_url
        finally:
            with self._lock:
                self._active_generations -= 1
                self._last_active_ts = time.monotonic()

    def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        enable_thinking: Optional[bool] = True,
        direct: bool = False,
        require_tool: bool = False,
        desktop_context: Optional[DesktopContext] = None,
        tools: Optional[list[dict[str, Any]]] = None,
        cancel_event: Optional[threading.Event] = None,
        on_chunk: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> dict[str, Any]:
        params = dict(temperature=temperature, max_tokens=max_tokens, enable_thinking=enable_thinking,
                      direct=direct, require_tool=require_tool, tools=tools, cancel_event=cancel_event,
                      on_chunk=on_chunk, desktop_context=None if direct else desktop_context)
        current = self.loaded_model or {}
        try:
            return self._stream_chat_once(messages, **params)
        except ContextExpansion as need:
            # 计数发生在首个 token 生成前。退出本次请求计数，再按需重载一次。
            with self._get_lifecycle_lock():
                if not current or self.loaded_model is not current:
                    raise RuntimeError("对话模型已切换，请重新发送") from need
                old = int(current["llama_context_size"])
                allocated = int(current["llama_allocated_context"])
                minimum = (need.minimum * allocated + old - 1) // old
                if current.get("llama_compact_context") and minimum <= allocated:
                    minimum = allocated + 1
                if on_chunk:
                    on_chunk({"context_expanding": need.minimum, "thinking": "", "answer": ""})
                self.load_model(
                    current,
                    minimum_context=minimum,
                    desktop_chat=desktop_context is not None,
                    cancel_event=cancel_event,
                )
            return self._stream_chat_once(messages, allow_growth=False, **params)

    def _stream_chat_once(
        self, messages: list[dict[str, Any]], *, temperature: float, max_tokens: int,
        enable_thinking: Optional[bool], direct: bool, require_tool: bool, tools: Optional[list[dict[str, Any]]],
        cancel_event: Optional[threading.Event], on_chunk: Optional[Callable[[dict[str, Any]], None]],
        desktop_context: Optional[DesktopContext],
        allow_growth: bool = True,
    ) -> dict[str, Any]:
        from services.gguf_model_service import is_image_to_svg_model, resolve_model_reference_policy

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
            is_img2svg = not direct and is_image_to_svg_model(loaded_rec)
            is_svg_cap = is_img2svg or (str(loaded_rec.get("capability") or "") == "svg")
            eff_ctx_now = int(loaded_rec.get("llama_context_size") or
                              self.get_launch_params(str(loaded_rec.get("id") or "")).get("ctx_size") or 0)
            if eff_ctx_now <= 0:
                eff_ctx_now = int(loaded_meta.get("context_length") or UNKNOWN_CONTEXT)
            ceiling = 0
            if allow_growth and loaded_rec.get("llama_adaptive_context"):
                allocated = int(loaded_rec.get("llama_allocated_context") or eff_ctx_now)
                limit = int(loaded_rec.get("llama_memory_limit") or loaded_rec.get("llama_native_context") or 0)
                ceiling = limit * eff_ctx_now // allocated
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
                    if not direct and is_latest_turn and role == "user" and not enable_thinking and is_qwen_think_family:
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
                                doc_text = extract_document_text(dp, max_chars=per_doc_chars)
                                doc_blocks.append(doc_text if direct else f"【参考文档：{dp.name}】\n{doc_text}")
                            except Exception as exc:
                                if direct:
                                    raise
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
                        if text or not direct:
                            parts.append({"type": "text", "text": text or default_q})
                        if not direct and is_latest_turn and role == "user" and img_paths and not tools and not is_svg_cap:
                            # 不在索引 0 插入额外 system 消息（保持 len(wire_messages) == len(messages)），改为附加到当前用户文本块
                            note = "请直接依据本轮随消息提供的图片作答，描述可见特征，不能确认的细节请说明。不要编造文件路径或工具运行结果。"
                            text_part = next((p for p in reversed(parts) if isinstance(p, dict) and p.get("type") == "text"), None)
                            if text_part is not None:
                                text_part["text"] = (str(text_part.get("text") or "") + "\n" + note).strip()
                            else:
                                parts.append({"type": "text", "text": note})
                        wire_messages.append({"role": role, "content": parts})
                    else:
                        wire_messages.append({"role": role, "content": text})

            if direct:
                # MCP 只把调用方传入的附件转为模型可读格式。禁用桌面端采样预设、预算、改写及重试。
                request = {"messages": wire_messages}
                if temperature >= 0:
                    request["temperature"] = temperature
                if max_tokens >= 0:
                    request["max_tokens"] = max_tokens or -1
                if enable_thinking is not None:
                    request["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
                if tools is not None:
                    request["tools"] = tools
                timeout = httpx.Timeout(connect=5.0, read=self.get_inference_timeout_s() or None, write=30.0, pool=5.0)
                with httpx.Client(timeout=timeout, trust_env=False) as client:
                    response = client.post(f"{base}/chat/completions", json=request)
                    response.raise_for_status()
                    result = response.json()
                choice = result["choices"][0]
                msg = choice["message"]
                return {
                    "answer": msg.get("content") or "", "thinking": msg.get("reasoning_content") or "",
                    "tool_calls": msg.get("tool_calls") or [], "finish_reason": choice.get("finish_reason"),
                    "tokens": (result.get("usage") or {}).get("completion_tokens", 0),
                    "tps": (result.get("timings") or {}).get("predicted_per_second", 0),
                }

            from services.local_ai_agent_harness import detect_tail_repetition, repair_llm_json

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
                raw_top_k = loaded_meta.get("sampling_top_k")
                eff_top_k = int(raw_top_k) if raw_top_k is not None and int(raw_top_k) > 0 else (20 if is_low_bit_quant else 40)
                raw_top_p = loaded_meta.get("sampling_top_p")
                eff_top_p = float(raw_top_p) if raw_top_p is not None and float(raw_top_p) > 0.0 else 0.95
                raw_min_p = loaded_meta.get("sampling_min_p")
                eff_min_p = float(raw_min_p) if raw_min_p is not None else (0.02 if is_low_bit_quant else 0.01)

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
                    payload["tool_choice"] = "required" if require_tool else "auto"

            t0 = time.perf_counter()
            ttft_ms = 0.0
            t_first_tok = 0.0
            token_chunks = 0
            server_tps = 0.0
            server_tokens = 0
            reasoning_buf: list[str] = []
            content_buf: list[str] = []
            tool_calls_acc: dict[int, dict[str, Any]] = {}
            finish_reason = ""
            retried_without_thinking = False
            previous_tokens = 0
            previous_thinking = ""

            inf_timeout_s = self.get_inference_timeout_s()
            read_timeout: Optional[float] = inf_timeout_s if inf_timeout_s > 0 else None
            timeout = httpx.Timeout(connect=5.0, read=read_timeout, write=30.0, pool=5.0)
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("已停止生成")
                if not is_svg_cap:
                    _apply_chat_budget(
                        client, base, payload, eff_ctx_now,
                        limit_thinking=enable_thinking and not loaded_rec.get("llama_custom_reasoning_budget"),
                        ceiling=ceiling,
                        desktop_context=desktop_context, original=messages,
                    )

                def _stream_once(req_payload: dict[str, Any]) -> tuple[int, str]:
                    nonlocal ttft_ms, t_first_tok, token_chunks, server_tps, server_tokens, finish_reason
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("已停止生成")
                    finish_reason = ""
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
                            if choices[0].get("finish_reason"):
                                finish_reason = str(choices[0]["finish_reason"])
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

                active_payload = payload
                stripped_chat_template_kwargs = False
                stripped_reasoning_budget = False
                used_xml_tools = False
                xml_payload: Optional[dict[str, Any]] = None

                st_code, err_body = _stream_once(active_payload)
                if st_code == 400 and "reasoning_budget_tokens" in active_payload and "reasoning_budget" in err_body:
                    active_payload.pop("reasoning_budget_tokens")
                    stripped_reasoning_budget = True
                    st_code, err_body = _stream_once(active_payload)
                if st_code >= 400 and "chat_template_kwargs" in active_payload:
                    fallback_payload = dict(active_payload)
                    fallback_payload.pop("chat_template_kwargs", None)
                    fallback_payload.pop("reasoning_budget_tokens", None)
                    stripped_chat_template_kwargs = True
                    stripped_reasoning_budget = True
                    active_payload = fallback_payload
                    st_code, err_body = _stream_once(active_payload)
                if st_code >= 400 and "tools" in payload:
                    # 兼容社区无原生 tools Jinja 宏的 GGUF 模板：基于预算裁剪后的 payload["messages"] 降级为 <tool_call> 文本协议
                    xml_payload = dict(payload)
                    xml_payload.pop("chat_template_kwargs", None)
                    xml_payload.pop("reasoning_budget_tokens", None)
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
                    for wm in payload["messages"]:
                        if wm["role"] == "system" and not flat_msgs:
                            flat_msgs.append({"role": "system", "content": str(wm.get("content") or "") + xml_instruction})
                        elif wm["role"] == "assistant" and wm.get("tool_calls"):
                            tc_lines = [
                                f"<tool_call>{json.dumps({'name': c['function']['name'], 'arguments': repair_llm_json(c['function'].get('arguments'))}, ensure_ascii=False)}</tool_call>"
                                for c in wm["tool_calls"]
                            ]
                            flat_msgs.append({"role": "assistant", "content": ((wm.get("content") or "") + "\n" + "\n".join(tc_lines)).strip()})
                        elif wm["role"] == "tool":
                            tool_block = f"【工具 {wm.get('name')} 返回结果】\n{wm.get('content')}"
                            if flat_msgs and flat_msgs[-1]["role"] == "user":
                                prev_c = flat_msgs[-1].get("content")
                                if isinstance(prev_c, list):
                                    flat_msgs[-1] = {
                                        "role": "user",
                                        "content": [*prev_c, {"type": "text", "text": "\n\n" + tool_block}],
                                    }
                                else:
                                    flat_msgs[-1] = {
                                        "role": "user",
                                        "content": (str(prev_c or "") + "\n\n" + tool_block).strip(),
                                    }
                            else:
                                flat_msgs.append({"role": "user", "content": tool_block})
                        else:
                            flat_msgs.append(dict(wm))
                    if not flat_msgs or flat_msgs[0]["role"] != "system":
                        flat_msgs.insert(0, {"role": "system", "content": xml_instruction.strip()})
                    xml_payload["messages"] = flat_msgs
                    if not is_svg_cap:
                        _apply_chat_budget(
                            client, base, xml_payload, eff_ctx_now,
                            limit_thinking=False, ceiling=0,
                        )
                    stripped_chat_template_kwargs = True
                    stripped_reasoning_budget = True
                    used_xml_tools = True
                    active_payload = xml_payload
                    st_code, err_body = _stream_once(active_payload)
                if st_code >= 400:
                    raise RuntimeError(f"本地推理请求异常 ({st_code}): {err_body}")

                # 部分模板忽略思考预算，或只返回未闭合的 <think>。只重试空答，绝不重放工具调用。
                if (enable_thinking and not is_svg_cap and not tool_calls_acc
                        and not (cancel_event and cancel_event.is_set())):
                    thought, answer = split_think_and_answer("".join(content_buf))
                    if not answer and (thought or "".join(reasoning_buf).strip()):
                        retried_without_thinking = True
                        previous_tokens = server_tokens or token_chunks
                        previous_thinking = "\n".join(filter(None, ["".join(reasoning_buf).strip(), thought]))
                        if on_chunk:
                            on_chunk({"retry_without_thinking": True, "answer": "", "thinking": ""})
                        retry_payload = dict(active_payload)
                        if not stripped_chat_template_kwargs:
                            retry_payload["chat_template_kwargs"] = {"enable_thinking": False}
                        else:
                            retry_payload.pop("chat_template_kwargs", None)
                        if not stripped_reasoning_budget:
                            retry_payload["reasoning_budget_tokens"] = 0
                        else:
                            retry_payload.pop("reasoning_budget_tokens", None)
                        if used_xml_tools:
                            _apply_chat_budget(
                                client, base, retry_payload, eff_ctx_now,
                                limit_thinking=False, ceiling=0,
                            )
                        else:
                            _apply_chat_budget(
                                client, base, retry_payload, eff_ctx_now,
                                limit_thinking=False, ceiling=0,
                                desktop_context=desktop_context, original=messages,
                            )
                        st_code, err_body = _stream_once(retry_payload)
                        if st_code == 400 and "reasoning_budget_tokens" in retry_payload and "reasoning_budget" in err_body:
                            retry_payload.pop("reasoning_budget_tokens", None)
                            st_code, err_body = _stream_once(retry_payload)
                        if st_code >= 400 and "chat_template_kwargs" in retry_payload:
                            retry_payload.pop("chat_template_kwargs", None)
                            retry_payload.pop("reasoning_budget_tokens", None)
                            st_code, err_body = _stream_once(retry_payload)
                        if st_code >= 400:
                            raise RuntimeError(f"直接回答重试失败 ({st_code}): {err_body}")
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
        final_think = "\n".join(filter(None, [previous_thinking, "".join(reasoning_buf).strip(), inline_think])).strip()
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
            "tokens": previous_tokens + final_tokens,
            "finish_reason": finish_reason,
            "retried_without_thinking": retried_without_thinking,
        }

    def bind_as_default_mtools_ai(self, *, model_id: str = "") -> str:
        from services.gguf_model_service import GgufModelService
        from services.local_ai_api_server import LocalAiApiServer

        target_rec: Optional[dict[str, Any]] = None
        if model_id:
            target_rec = GgufModelService.instance(self.config_service).get_installed_model(model_id)
            if target_rec is not None and str(target_rec.get("capability") or "") not in ("chat", "vision", "svg"):
                raise ValueError(f"模型 {model_id} 不支持对话/视觉/SVG 能力，无法绑定为全局默认 AI")
        loaded = self._loaded_model
        if target_rec is None and isinstance(loaded, dict):
            if str(loaded.get("capability") or "") not in ("chat", "vision", "svg"):
                raise ValueError("当前加载的模型不支持对话/视觉/SVG 能力，无法绑定为全局默认 AI")
            target_rec = loaded

        api_srv = LocalAiApiServer.instance(self.config_service)
        if not api_srv.is_running:
            api_srv.start()
        base = api_srv.base_url
        api_key = str(api_srv.get_config().get("api_key") or "").strip() or "local-gguf"
        model_name = (
            model_id
            or (target_rec or {}).get("id")
            or (target_rec or {}).get("title")
            or "local-gguf"
        )
        cs = self.config_service
        cs.set_config_value("ai_translate_base_url", base)
        cs.set_config_value("ai_translate_api_key", api_key)
        cs.set_config_value("ai_translate_model", model_name)

        cs.set_config_value("video_subtitle_use_ai_fix", True)
        cs.set_config_value("video_subtitle_ai_fix_base_url", base)
        cs.set_config_value("video_subtitle_ai_fix_api_key", api_key)
        cs.set_config_value("video_subtitle_ai_fix_model", model_name)

        cs.set_config_value("asr_ai_fix_base_url", base)
        cs.set_config_value("asr_ai_fix_api_key", api_key)
        cs.set_config_value("asr_ai_fix_model", model_name)
        return base
