# -*- coding: utf-8 -*-
"""跨平台等宽字体常量（Flutter fontFamily 只接受单个字体族名，不支持 CSS 逗号列表）。"""

import sys

if sys.platform == "darwin":
    MONO_FONT_FAMILY = "Menlo"
elif sys.platform == "win32":
    MONO_FONT_FAMILY = "Consolas"
else:
    MONO_FONT_FAMILY = "DejaVu Sans Mono"

MONO_FONT_FALLBACK = [
    "Menlo",
    "Monaco",
    "Consolas",
    "Courier New",
    "DejaVu Sans Mono",
    "Liberation Mono",
    "PingFang SC",
    "Microsoft YaHei",
]
