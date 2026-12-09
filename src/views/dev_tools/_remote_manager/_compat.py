# -*- coding: utf-8 -*-
"""视图外观代理层（保障外部对 views.dev_tools.remote_manager_view 的文件对话框与系统字体打桩透传）。"""

from __future__ import annotations


import sys
from typing import Any

async def pick_files(*args: Any, **kwargs: Any) -> Any:
    return await getattr(sys.modules['views.dev_tools.remote_manager_view'], 'pick_files')(*args, **kwargs)

async def save_file(*args: Any, **kwargs: Any) -> Any:
    return await getattr(sys.modules['views.dev_tools.remote_manager_view'], 'save_file')(*args, **kwargs)

def reveal_in_file_manager(*args: Any, **kwargs: Any) -> Any:
    return getattr(sys.modules['views.dev_tools.remote_manager_view'], 'reveal_in_file_manager')(*args, **kwargs)
