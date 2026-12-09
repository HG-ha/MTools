# -*- coding: utf-8 -*-
"""零泄漏本地大模型、生图生视频与语音音乐运行时引擎服务 (LocalAiEngineService)。"""

from __future__ import annotations

from collections import deque
import subprocess
import threading
import time
from typing import Any, Optional

import httpx

from services.extension_store import get_extension_store
from utils.lifecycle import AppLifecycleRegistry
from services._local_ai_engine.media_preprocess import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    split_think_and_answer,
    extract_svg_block,
    _load_normalized_rgb_image,
    compute_adaptive_vlm_image_max_side,
    encode_image_for_vlm,
    encode_image_for_unlimited_svg,
    prepare_unlimited_svg_messages,
    extract_video_frames_for_vlm,
    probe_media_dimensions,
    probe_video_duration_seconds,
    _resolve_diffusion_spatial_grid,
    _fit_with_edge_letterbox,
    resolve_adaptive_media_dimensions,
    prepare_reference_image_for_sd,
    prepare_reference_video_for_sd,
    extract_reference_video_audio_wav,
    probe_audio_duration_seconds,
    prepare_reference_audio,
    encode_audio_for_omni,
)
from services._local_ai_engine.web_and_runtime_utils import (
    extract_document_text,
    _strip_html_to_text,
    search_web_context,
    format_web_search_prompt,
    _pick_free_port,
    _build_lib_env,
    _terminate_proc_tree,
    _enrich_record_gguf_meta,
    resolve_video_timing,
    format_ctx_label,
    parse_ctx_size_input,
    format_max_tokens_label,
    parse_max_tokens_input,
    _extract_llama_root_error,
    _extract_sd_root_error,
)
from services._local_ai_engine.llama_runtime_mixin import LlamaRuntimeMixin
from services._local_ai_engine.diffusion_mixin import DiffusionRuntimeMixin
from services._local_ai_engine.audio_mixin import AudioRuntimeMixin


class LocalAiEngineService(LlamaRuntimeMixin, DiffusionRuntimeMixin, AudioRuntimeMixin):
    """全局单例本地 AI 推理与创作会话管理服务。"""

    _instance: Optional["LocalAiEngineService"] = None

    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls, config_service) -> "LocalAiEngineService":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(config_service)
            else:
                cls._instance.config_service = config_service
            return cls._instance

    def __init__(self, config_service) -> None:
        self.config_service = config_service
        self._lock = threading.RLock()

        self._llama_proc: Optional[subprocess.Popen] = None
        self._llama_port: int = 0
        self._loaded_model: Optional[dict[str, Any]] = None
        self._loaded_signature: tuple = ()
        self._stderr_tail: deque[str] = deque(maxlen=80)
        self._active_generations: int = 0
        self._last_active_ts: float = time.monotonic()

        self._sd_proc: Optional[subprocess.Popen] = None
        self._tts_proc: Optional[subprocess.Popen] = None

        ext_store = get_extension_store(config_service)
        ext_store.register_pre_modify_hook("llama_cpp", self._release_idle_llama_for_upgrade)
        ext_store.register_pre_modify_hook("sd_cpp", self._release_idle_sd_for_upgrade)
        AppLifecycleRegistry.register("local_ai_engine_singleton", self.shutdown_all)
        try:
            from services.gguf_model_service import detect_hardware_budget

            detect_hardware_budget()
        except Exception:
            pass
        threading.Thread(target=self._idle_keepalive_watchdog, daemon=True, name="local-ai-keepalive").start()
