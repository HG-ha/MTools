# -*- coding: utf-8 -*-
"""远程工作台协议配色与通用格式化辅助函数。"""

from __future__ import annotations

import flet as ft
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_menu_item,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)


_PROTO_COLORS = {
    "ssh": ft.Colors.BLUE,
    "ftp": ft.Colors.TEAL,
    "rdp": ft.Colors.INDIGO,
    "vnc": ft.Colors.PURPLE,
    "ipmi": ft.Colors.ORANGE,
    "serial": ft.Colors.CYAN,
}


def _human_size(n: int) -> str:
    val = float(max(0, n))
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{int(val)} B" if u == "B" else f"{val:.1f} {u}"
        val /= 1024.0
    return f"{val:.1f} GB"


def _menu_item(content: str, *, icon=None, shortcut: str = "", danger: bool = False, on_click=None) -> ft.PopupMenuItem:
    return workspace_menu_item(content, icon=icon, shortcut=shortcut, danger=danger, on_click=on_click)
