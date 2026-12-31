# -*- coding: utf-8 -*-
"""GGUF 服务外观代理层（保障外部对 services.gguf_model_service 的动态属性打桩透传）。"""

from __future__ import annotations


import importlib
import sys
from typing import Any


class _FacadeModuleProxy:
    """转发属性访问至顶层外观模块，确保 unittest.mock.patch 打桩无缝生效。"""

    def __init__(self, facade_mod: str, attr_name: str, fallback_import: str = "") -> None:
        object.__setattr__(self, "_facade_mod", facade_mod)
        object.__setattr__(self, "_attr_name", attr_name)
        object.__setattr__(self, "_fallback_import", fallback_import)

    def __getattr__(self, item: str) -> Any:
        mod = sys.modules.get(self._facade_mod)
        target = getattr(mod, self._attr_name, None) if mod is not None else None
        if target is None and self._fallback_import:
            target = importlib.import_module(self._fallback_import)
        if target is None:
            raise AttributeError(f"{self._facade_mod}.{self._attr_name} is not available")
        return getattr(target, item)


httpx = _FacadeModuleProxy("services.gguf_model_service", "httpx", "httpx")


def resolve_external_diffusion_companions(*args: Any, **kwargs: Any) -> dict[str, Any]:
    mod = sys.modules.get("services.gguf_model_service")
    fn = getattr(mod, "resolve_external_diffusion_companions", None) if mod is not None else None
    if fn is None:
        from .catalog import resolve_external_diffusion_companions as fn
    return fn(*args, **kwargs)


def detect_hardware_budget(*args: Any, **kwargs: Any) -> dict[str, Any]:
    mod = sys.modules.get("services.gguf_model_service")
    fn = getattr(mod, "detect_hardware_budget", None) if mod is not None else None
    if fn is None:
        from .hardware import detect_hardware_budget as fn
    return fn(*args, **kwargs)
