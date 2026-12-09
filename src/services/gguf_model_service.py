# -*- coding: utf-8 -*-
"""官方实时同步 GGUF 模型市场、量化档位与多模态 mmproj 动态解析、硬件适配评估与断点续传管理服务。"""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Callable, Optional

import httpx
import psutil

from utils.lifecycle import AppLifecycleRegistry
from services._gguf.catalog import (
    TRUSTED_GGUF_ORGS,
    OFFICIAL_SEED_REPOS,
    _SHARD_RE,
    _QUANT_PATTERNS,
    _EXPLICIT_VISION_NAME_MARKERS,
    _SEED_CAP_BY_REPO,
    _MUSIC_GEN_TAGS,
    _TTS_TAGS,
    _VIDEO_GEN_TAGS,
    _IMAGE_GEN_TAGS,
    _SPECIFIC_MODAL_CAPABILITIES,
    _normalize_tags,
    infer_repo_capability,
    _GGUF_SCALAR_SIZES,
    _GGUF_VIDEO_ARCHS,
    _GGUF_IMAGE_ARCHS,
    _GGUF_TTS_ARCHS,
    _GEN_AUDIO_PROJECTORS,
    _INPUT_AUDIO_PROJECTORS,
    resolve_external_diffusion_companions,
    extract_quant_label,
    _extract_video_subvariant,
    _is_ple_or_ngram_gguf,
    _is_auxiliary_gguf,
    _is_auxiliary_repo,
)
from services._gguf.inspector import (
    _GGUF_HEADER_CACHE,
    _GGUF_CACHE_LOCK,
    inspect_gguf_file,
    resolve_dynamic_capability,
    is_image_to_svg_model,
    _collect_local_binary_traits,
)
from services._gguf.modality_policy import (
    resolve_model_io_modalities,
    resolve_model_reference_policy,
    check_missing_gguf_shards,
)
from services._gguf.hardware import (
    _GPU_PROBE_CACHE,
    _probe_discrete_gpus,
    detect_hardware_budget,
    evaluate_model_fit_detail,
    evaluate_model_fit,
)
from services._gguf.installed_mixin import GgufDownloadTask, GgufInstalledMixin
from services._gguf.remote_feed_mixin import GgufRemoteFeedMixin
from services._gguf.download_mixin import GgufDownloadMixin


class GgufModelService(GgufInstalledMixin, GgufRemoteFeedMixin, GgufDownloadMixin):
    """管理官方实时 GGUF 模型目录、断点续传任务与本地已安装模型清单。"""

    _instances: dict[Path, "GgufModelService"] = {}

    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls, config_service) -> "GgufModelService":
        root = Path(config_service.get_data_dir()).resolve()
        with cls._inst_lock:
            svc = cls._instances.get(root)
            if svc is None:
                svc = cls(Path(config_service.get_data_dir()), config_service=config_service)
                cls._instances[root] = svc
            else:
                svc.config_service = config_service
            return svc

    def __init__(self, data_dir: Path, config_service: Any = None) -> None:
        self.data_dir = Path(data_dir)
        self.config_service = config_service
        self.models_root = self.data_dir / "models" / "gguf"
        self.models_root.mkdir(parents=True, exist_ok=True)
        self.feed_cache_file = self.models_root / "feed_cache.json"
        self.size_cache_file = self.models_root / "repo_sizes.json"
        self.meta_cache_file = self.models_root / "repo_meta.json"
        self.installed_file = self.models_root / "installed.json"
        self.download_tasks_file = self.models_root / "download_tasks.json"

        self._lock = threading.RLock()
        self.tasks: dict[str, GgufDownloadTask] = {}
        self._task_listeners: list[Callable[[GgufDownloadTask], None]] = []
        self._installed_mtime_ns: int = -1
        self._installed_cache: list[dict[str, Any]] = []
        self._hw_cache: Optional[dict[str, Any]] = None
        self._meta_cache: dict[str, dict[str, Any]] = self._load_meta_cache()
        self._size_cache: dict[str, int] = self._load_size_cache()
        self._restore_unfinished_downloads()
        self._schedule_legacy_meta_backfill()
        AppLifecycleRegistry.register(f"gguf_dl:{id(self)}", self.cancel_all_downloads)
