# -*- coding: utf-8 -*-
"""视图外观代理层（保障外部对 views.media.video_subtitle_view 的文件对话框与系统字体打桩透传）。"""

from __future__ import annotations


import sys
from typing import Any

async def pick_files(*args: Any, **kwargs: Any) -> Any:
    return await getattr(sys.modules['views.media.video_subtitle_view'], 'pick_files')(*args, **kwargs)

async def get_directory_path(*args: Any, **kwargs: Any) -> Any:
    return await getattr(sys.modules['views.media.video_subtitle_view'], 'get_directory_path')(*args, **kwargs)

def get_system_fonts(*args: Any, **kwargs: Any) -> Any:
    return getattr(sys.modules['views.media.video_subtitle_view'], 'get_system_fonts')(*args, **kwargs)
