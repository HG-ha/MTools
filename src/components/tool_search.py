# -*- coding: utf-8 -*-
"""全局智能工具搜索与剪贴板意图直达命令面板（⌘K / Ctrl+K）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional, TYPE_CHECKING

import flet as ft

from components.workspace_ui import input_borders, status_pill, workspace_text_field
from constants import BORDER_RADIUS_MEDIUM, PADDING_MEDIUM, PADDING_SMALL
from utils.tool_handoff import send_to_tool

if TYPE_CHECKING:
    from services import ConfigService


@dataclass
class ToolInfo:
    """工具信息类。"""

    name: str
    description: str
    category: str
    keywords: List[str]
    icon: str
    on_click: Callable


class ToolSearchDialog(ft.AlertDialog):
    """支持 ↑/↓ 方向键选择、Enter 一键直达与剪贴板/粘贴内容智能路由的全局命令面板。"""

    def __init__(
        self,
        page: ft.Page,
        tools: List[ToolInfo],
        config_service: Optional["ConfigService"] = None,
    ) -> None:
        self._page = page
        self.tools = tools
        self.config_service = config_service
        self.filtered_tools = tools.copy()
        self._selectable_actions: list[Callable[[], None]] = []
        self._selectable_containers: list[ft.Container] = []
        self._selected_index: int = 0
        self._clipboard_preview: str = self._read_initial_clipboard()

        self._load_search_data()

        self.search_field = workspace_text_field(
            key="tool_search_field",
            hint_text="搜索工具，或直接粘贴 JWT / 时间戳 / JSON / URL 按回车直达...",
            prefix_icon=ft.Icons.SEARCH,
            autofocus=True,
            on_change=self._on_search_change,
            on_submit=self._on_submit,
            border=input_borders(),
            filled=True,
            fill_color=ft.Colors.SURFACE_CONTAINER_HIGH,
        )

        self.results_list = ft.ListView(
            spacing=6,
            height=410,
            expand=True,
        )

        super().__init__(
            modal=True,
            title=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.BOLT_OUTLINED, size=22, color=ft.Colors.PRIMARY),
                    ft.Text("快速打开与智能直达", size=18, weight=ft.FontWeight.W_600, expand=True),
                    ft.Text("↑↓ 选择 · Enter 打开 · Esc 关闭", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            content=ft.Container(
                content=ft.Column(
                    controls=[
                        self.search_field,
                        ft.Divider(height=1),
                        self.results_list,
                    ],
                    spacing=10,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                width=620,
                height=490,
            ),
            actions=[
                ft.TextButton("关闭", key="tool_search_close", on_click=self._on_close),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
            on_dismiss=lambda e: self._clear_dialog_ref(),
        )

        self._populate_initial_results()

    def _clear_dialog_ref(self) -> None:
        mv = getattr(self._page, "_main_view", None)
        if mv is not None and getattr(mv, "_active_search_dialog", None) is self:
            mv._active_search_dialog = None

    def _read_initial_clipboard(self) -> str:
        if type(self._page).__name__ == "MagicMock":
            return ""
        try:
            from services.platform_productivity_service import ClipboardHistoryService

            svc = getattr(self._page, "_clipboard_history_service", None)
            seen = getattr(svc, "_last_seen_text", None) if svc is not None else None
            if isinstance(seen, str) and seen:
                return seen[:20000]
            txt = ClipboardHistoryService.read_system_clipboard()
            return str(txt or "")[:20000]
        except Exception:
            return ""

    def _load_search_data(self) -> None:
        if self.config_service:
            self.search_history: List[str] = self.config_service.get_config_value("search_history", [])
            self.tool_usage_count: dict = self.config_service.get_config_value("tool_usage_count", {})
        else:
            self.search_history = []
            self.tool_usage_count = {}

    def _save_search_data(self) -> None:
        if self.config_service:
            self.config_service.set_config_value("search_history", self.search_history)
            self.config_service.set_config_value("tool_usage_count", self.tool_usage_count)

    def _add_to_search_history(self, query: str) -> None:
        q = (query or "").strip()
        # 仅记录真实搜索词，不记录长粘贴载荷或单字符残片
        if len(q) < 2 or len(q) > 36 or "\n" in q:
            return
        if q in self.search_history:
            self.search_history.remove(q)
        self.search_history.insert(0, q)
        self.search_history = self.search_history[:8]
        self._save_search_data()

    def _record_tool_usage(self, tool_name: str) -> None:
        self.tool_usage_count[tool_name] = int(self.tool_usage_count.get(tool_name, 0)) + 1
        self._save_search_data()

    def _get_frequent_tools(self, limit: int = 5) -> List[ToolInfo]:
        if not self.tool_usage_count:
            return []
        sorted_tools = sorted(self.tool_usage_count.items(), key=lambda x: x[1], reverse=True)
        out: List[ToolInfo] = []
        for tool_name, _ in sorted_tools[:limit]:
            for tool in self.tools:
                if tool.name == tool_name:
                    out.append(tool)
                    break
        return out

    def handle_key_event(self, e: ft.KeyboardEvent) -> bool:
        """响应全局 ↑ / ↓ / Escape 导航事件。"""
        k = (e.key or "").lower()
        if k == "escape":
            self._close_dialog()
            return True
        if k in ("arrow down", "down") and self._selectable_containers:
            self._set_selected((self._selected_index + 1) % len(self._selectable_containers))
            return True
        if k in ("arrow up", "up") and self._selectable_containers:
            self._set_selected((self._selected_index - 1) % len(self._selectable_containers))
            return True
        return False

    def _set_selected(self, new_idx: int) -> None:
        self._selected_index = new_idx
        for idx, card in enumerate(self._selectable_containers):
            is_sel = (idx == self._selected_index)
            card.bgcolor = ft.Colors.SECONDARY_CONTAINER if is_sel else None
            card.border = ft.Border.all(
                1.5 if is_sel else 1,
                ft.Colors.PRIMARY if is_sel else ft.Colors.OUTLINE_VARIANT,
            )
        try:
            self.results_list.update()
        except Exception:
            pass

    def _on_submit(self, e: ft.ControlEvent = None) -> None:
        if self._selectable_actions:
            idx = max(0, min(self._selected_index, len(self._selectable_actions) - 1))
            self._selectable_actions[idx]()

    def _on_search_change(self, e: ft.ControlEvent) -> None:
        raw_val = self.search_field.value or ""
        query = raw_val.lower().strip()
        if not query:
            self.filtered_tools = self.tools.copy()
        else:
            self.filtered_tools = [
                tool
                for tool in self.tools
                if query in tool.name.lower()
                or query in tool.description.lower()
                or any(query in kw.lower() for kw in tool.keywords)
            ]
        self._selected_index = 0
        self._update_results()

    def _populate_initial_results(self) -> None:
        self._build_results()

    def _update_results(self) -> None:
        self.results_list.controls.clear()
        self._build_results()
        try:
            self.results_list.update()
        except Exception:
            pass

    def _register_selectable(self, card: ft.Container, action: Callable[[], None]) -> ft.Container:
        idx = len(self._selectable_containers)
        is_sel = (idx == self._selected_index)
        card.bgcolor = ft.Colors.SECONDARY_CONTAINER if is_sel else None
        card.border = ft.Border.all(
            1.5 if is_sel else 1,
            ft.Colors.PRIMARY if is_sel else ft.Colors.OUTLINE_VARIANT,
        )
        self._selectable_containers.append(card)
        self._selectable_actions.append(action)
        return card

    def _build_smart_payload_section(self, payload: str, *, from_clipboard: bool) -> None:
        if not payload or not payload.strip():
            return
        try:
            from services.platform_productivity_service import ClipboardHistoryService

            raw_smart = ClipboardHistoryService.detect_smart_actions(payload)
            # 过滤通用兜底项（仅当确实识别出明确结构化载荷或超长 Prompt 时才置顶直达）
            smart = [
                a for a in raw_smart
                if a.get("tool_id") != "dev.llm_token" or len(payload.strip()) >= 160
            ]
        except Exception:
            smart = []
        if not smart:
            return

        snippet = payload.strip().replace("\n", " ")
        if len(snippet) > 48:
            snippet = snippet[:48] + "..."

        self.results_list.controls.append(
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.AUTO_AWESOME, size=15, color=ft.Colors.PRIMARY),
                        ft.Text(
                            "剪贴板智能识别直达" if from_clipboard else "输入内容智能识别直达",
                            size=13,
                            weight=ft.FontWeight.W_600,
                            color=ft.Colors.PRIMARY,
                        ),
                        ft.Text(f"({snippet})", size=11, color=ft.Colors.ON_SURFACE_VARIANT, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                    ],
                    spacing=6,
                ),
                padding=ft.Padding.only(top=4, bottom=2),
            )
        )

        for act in smart[:3]:
            tid = act["tool_id"]
            label = act["label"]
            reason = act["reason"]

            def _launch(tool_id: str = tid, raw_txt: str = payload) -> None:
                self._close_dialog()
                send_to_tool(self._page, tool_id, text=raw_txt)

            card = ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.FLASH_ON, size=20, color=ft.Colors.AMBER),
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text(label, size=14, weight=ft.FontWeight.W_600),
                                        status_pill(reason, tone="info"),
                                    ],
                                    spacing=8,
                                ),
                                ft.Text("按 Enter 或点击直接打开对应工具并自动填入内容", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Icon(ft.Icons.KEYBOARD_RETURN, size=16, color=ft.Colors.PRIMARY),
                    ],
                    spacing=10,
                ),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                border_radius=BORDER_RADIUS_MEDIUM,
                ink=True,
                on_click=lambda e, fn=_launch: fn(),
            )
            self.results_list.controls.append(self._register_selectable(card, _launch))

    def _build_results(self) -> None:
        self._selectable_actions.clear()
        self._selectable_containers.clear()

        raw_query = (self.search_field.value or "").strip() if hasattr(self, "search_field") else ""
        is_empty_search = not raw_query

        if is_empty_search:
            # 1. 若剪贴板里有可识别的 JWT / JSON / 时间戳 / URL / SQL 等，置顶一键直达
            self._build_smart_payload_section(self._clipboard_preview, from_clipboard=True)

            # 2. 常用工具
            frequent_tools = self._get_frequent_tools(limit=5)
            if frequent_tools:
                self.results_list.controls.append(
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.STAR_ROUNDED, size=16, color=ft.Colors.AMBER),
                                ft.Text("常用工具", size=13, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY),
                            ],
                            spacing=4,
                        ),
                        padding=ft.Padding.only(top=6, bottom=2),
                    )
                )
                for tool in frequent_tools:
                    self.results_list.controls.append(self._create_tool_item(tool, show_usage_count=True))

            # 3. 最近搜索词
            if self.search_history:
                self.results_list.controls.append(
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Icon(ft.Icons.HISTORY_ROUNDED, size=16, color=ft.Colors.BLUE),
                                ft.Text("最近搜索", size=13, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY),
                            ],
                            spacing=4,
                        ),
                        padding=ft.Padding.only(top=8, bottom=2),
                    )
                )
                for q in self.search_history[:5]:
                    self.results_list.controls.append(self._create_history_item(q))

            if not frequent_tools and not self.search_history and not self._selectable_containers:
                self._build_categorized_tools(self.tools)
            elif len(self._selectable_containers) < len(self.tools):
                # 仍在下方展示全部工具目录，方便直接 ↓ 浏览
                self._build_categorized_tools(self.tools)
        else:
            # 若用户在搜索框直接粘贴了原始数据（JWT / 时间戳 / JSON / URL / SQL 等），置顶智能解析入口
            self._build_smart_payload_section(raw_query, from_clipboard=False)

            if self.filtered_tools:
                self._build_categorized_tools(self.filtered_tools)
            elif not self._selectable_containers:
                self.results_list.controls.append(
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Icon(ft.Icons.SEARCH_OFF, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
                                ft.Text("未找到匹配的工具", size=15, color=ft.Colors.ON_SURFACE_VARIANT),
                                ft.Text("支持搜索工具名、功能关键词，或直接粘贴待解析内容", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                            ],
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            spacing=6,
                        ),
                        alignment=ft.Alignment.CENTER,
                        padding=ft.Padding.symmetric(vertical=40),
                    )
                )

    def _build_categorized_tools(self, tools: List[ToolInfo]) -> None:
        categories: dict[str, List[ToolInfo]] = {}
        for tool in tools:
            categories.setdefault(tool.category, []).append(tool)

        for category, category_tools in categories.items():
            self.results_list.controls.append(
                ft.Container(
                    content=ft.Text(category, size=13, weight=ft.FontWeight.W_600, color=ft.Colors.PRIMARY),
                    padding=ft.Padding.only(top=6, bottom=2),
                )
            )
            for tool in category_tools:
                self.results_list.controls.append(self._create_tool_item(tool))

    def _create_tool_item(self, tool: ToolInfo, show_usage_count: bool = False) -> ft.Container:
        desc_controls: list[ft.Control] = [
            ft.Text(tool.description, size=12, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
        ]
        if show_usage_count and tool.name in self.tool_usage_count:
            count = self.tool_usage_count[tool.name]
            desc_controls.append(
                ft.Text(f" · {count}次", size=11, color=ft.Colors.AMBER, weight=ft.FontWeight.W_500)
            )

        card = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(tool.icon, size=22),
                    ft.Column(
                        controls=[
                            ft.Text(tool.name, size=14, weight=ft.FontWeight.W_500),
                            ft.Row(controls=desc_controls, spacing=0),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.ARROW_FORWARD_IOS, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=12,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
            border_radius=BORDER_RADIUS_MEDIUM,
            ink=True,
            on_click=lambda e, t=tool: self._on_tool_click(t),
        )
        return self._register_selectable(card, lambda t=tool: self._on_tool_click(t))

    def _create_history_item(self, query: str) -> ft.Container:
        card = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.HISTORY, size=18, color=ft.Colors.ON_SURFACE_VARIANT),
                    ft.Text(query, size=13, expand=True),
                    ft.IconButton(
                        icon=ft.Icons.CLOSE,
                        icon_size=15,
                        tooltip="删除此条搜索记录",
                        on_click=lambda e, q=query: self._remove_from_history(q),
                    ),
                ],
                spacing=10,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=6),
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=BORDER_RADIUS_MEDIUM,
            ink=True,
            on_click=lambda e, q=query: self._on_history_click(q),
        )
        return self._register_selectable(card, lambda q=query: self._on_history_click(q))

    def _on_tool_click(self, tool: ToolInfo) -> None:
        raw_q = (self.search_field.value or "").strip()
        if raw_q:
            self._add_to_search_history(raw_q)
        self._record_tool_usage(tool.name)
        self._close_dialog()
        if tool.on_click:
            tool.on_click()

    def _on_history_click(self, query: str) -> None:
        self.search_field.value = query
        q_lower = query.lower().strip()
        self.filtered_tools = [
            tool
            for tool in self.tools
            if q_lower in tool.name.lower()
            or q_lower in tool.description.lower()
            or any(q_lower in kw.lower() for kw in tool.keywords)
        ]
        self._selected_index = 0
        self._update_results()
        try:
            self.search_field.update()
        except Exception:
            pass

    def _remove_from_history(self, query: str) -> None:
        if query in self.search_history:
            self.search_history.remove(query)
            self._save_search_data()
            self._update_results()

    def _close_dialog(self) -> None:
        dlg = getattr(self, "dialog", None)
        self._clear_dialog_ref()
        from utils.lifecycle import close_dialog
        close_dialog(self._page, dlg)

    def _on_close(self, e: ft.ControlEvent) -> None:
        self._close_dialog()


class ToolRegistry:
    """工具注册表类。"""

    def __init__(self) -> None:
        self.tools: List[ToolInfo] = []

    def register(
        self,
        name: str,
        description: str,
        category: str,
        keywords: List[str],
        icon: str,
        on_click: Callable,
    ) -> None:
        self.tools.append(
            ToolInfo(
                name=name,
                description=description,
                category=category,
                keywords=keywords,
                icon=icon,
                on_click=on_click,
            )
        )

    def get_tools(self) -> List[ToolInfo]:
        return self.tools.copy()

    def clear(self) -> None:
        self.tools.clear()
