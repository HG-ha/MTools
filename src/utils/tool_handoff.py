# -*- coding: utf-8 -*-
"""跨工具一键流转（Tool Handoff）辅助模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft


def send_to_tool(
    page: Optional[ft.Page],
    tool_id: str,
    *,
    text: Optional[str] = None,
    files: Optional[list[Path]] = None,
) -> bool:
    """打开目标工具并尝试将文本或文件直接注入其输入区。"""
    if page is None:
        return False
    main_view = getattr(page, "_main_view", None)
    if main_view is not None and hasattr(main_view, "open_tool_with_payload"):
        main_view.open_tool_with_payload(tool_id, text=text, files=files)
        return True
    if main_view is not None and hasattr(main_view, "_open_tool_by_id"):
        main_view._open_tool_by_id(tool_id)
        return True
    return False


def apply_text_to_view(view: object, text: str) -> bool:
    """将跨工具流转的文本内容尽力填入目标视图的主输入框。"""
    if not text:
        return False
    if hasattr(view, "apply_handoff_text") and callable(getattr(view, "apply_handoff_text")):
        try:
            view.apply_handoff_text(text)
            return True
        except Exception:
            pass

    for attr in (
        "input_field",
        "left_input",
        "input_text",
        "url_input",
        "jwt_input",
        "base64_input",
        "secret_input",
        "log_input",
        "raw_input",
        "sql_input",
        "source_input",
        "prompt_input",
        "spec_input",
        "tabular_input",
        "clip_tf",
    ):
        ctrl = getattr(view, attr, None)
        if ctrl is None:
            continue
        if isinstance(ctrl, ft.Ref):
            ctrl = ctrl.current
        if isinstance(ctrl, ft.TextField):
            ctrl.value = text
            for runner in ("_run", "_convert", "_process", "_analyze", "_inspect", "_redact", "_parse_url", "_refresh"):
                fn = getattr(view, runner, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
                    break
            return True
    return False


def build_handoff_menu(
    page: Optional[ft.Page],
    get_text: Callable[[], str],
    targets: list[tuple[str, str]],
    *,
    tooltip: str = "发送到其他工具",
) -> ft.PopupMenuButton:
    """构建轻量级「发送到…」下拉菜单按钮。"""
    items = []
    for tool_id, label in targets:
        items.append(
            ft.PopupMenuItem(
                content=label,
                height=40,
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                on_click=lambda e, tid=tool_id: send_to_tool(page, tid, text=get_text()),
            )
        )
    return ft.PopupMenuButton(
        content=ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.SEND_AND_ARCHIVE_OUTLINED, size=16),
                    ft.Text("发送到", size=13),
                    ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=16),
                ],
                spacing=4,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=7),
            border=ft.Border.all(1, ft.Colors.OUTLINE),
            border_radius=20,
        ),
        tooltip=tooltip,
        items=items,
    )
