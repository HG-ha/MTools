# -*- coding: utf-8 -*-
"""GGUF 服务外观代理层（保障外部对 services.gguf_model_service 的动态属性打桩透传）。"""

from __future__ import annotations


import sys
from typing import Any


class _FacadeModuleProxy:
    """转发属性访问至顶层外观模块，确保 unittest.mock.patch 打桩无缝生效。"""

    def __init__(self, facade_mod: str, attr_name: str) -> None:
        object.__setattr__(self, "_facade_mod", facade_mod)
        object.__setattr__(self, "_attr_name", attr_name)

    def __getattr__(self, item: str) -> Any:
        return getattr(getattr(sys.modules[self._facade_mod], self._attr_name), item)


httpx = _FacadeModuleProxy("services.gguf_model_service", "httpx")


def resolve_external_diffusion_companions(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return sys.modules["services.gguf_model_service"].resolve_external_diffusion_companions(*args, **kwargs)


def detect_hardware_budget(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return sys.modules["services.gguf_model_service"].detect_hardware_budget(*args, **kwargs)
