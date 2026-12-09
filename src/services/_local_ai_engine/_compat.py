# -*- coding: utf-8 -*-
"""本地 AI 引擎服务外观代理层（保障外部对 services.local_ai_engine_service 的打桩透传）。"""

from __future__ import annotations


import sys
from typing import Any


class _FacadeModuleProxy:
    """转发属性访问至 services.local_ai_engine_service，确保 unittest.mock.patch 打桩无缝透传。"""

    def __init__(self, facade_mod: str, attr_name: str) -> None:
        object.__setattr__(self, "_facade_mod", facade_mod)
        object.__setattr__(self, "_attr_name", attr_name)

    def __getattr__(self, item: str) -> Any:
        return getattr(getattr(sys.modules[self._facade_mod], self._attr_name), item)


httpx = _FacadeModuleProxy("services.local_ai_engine_service", "httpx")
subprocess = _FacadeModuleProxy("services.local_ai_engine_service", "subprocess")


def extract_reference_video_audio_wav(*args: Any, **kwargs: Any) -> Any:
    return sys.modules["services.local_ai_engine_service"].extract_reference_video_audio_wav(*args, **kwargs)
