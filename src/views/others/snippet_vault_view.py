# -*- coding: utf-8 -*-
"""代码片段与命令收藏夹视图（支持 {{变量}} 占位符动态填空渲染、标签胶囊筛选与当前选中高亮）。"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, SnippetVault


_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


class SnippetVaultView(ft.Container):
    """本地代码片段与常用运维命令收藏夹（支持 {{var}} 模板变量即时替换复制）。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self.vault = SnippetVault(Path(config_service.get_data_dir()) / "snippets.json")
        self._editing_id: str = ""
        self._active_tag: str = ""
        self._var_values: dict[str, str] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("代码片段收藏", "", self._on_back_click)
        self.search_input = workspace_text_field(
            label="搜索标题 / 内容 / 标签",
            prefix_icon=ft.Icons.SEARCH,
            expand=True,
            dense=True,
            on_change=lambda _: self._refresh_list(),
        )
        self.tags_filter_row = ft.Row(spacing=6, run_spacing=4, wrap=True)

        self.title_input = workspace_text_field(label="片段标题", expand=True, dense=True)
        self.tags_input = workspace_text_field(label="标签 (逗号分隔)", width=200, dense=True)
        self.content_input = workspace_text_field(
            label="命令或代码内容（支持 {{host}} / {{port}} 等模板变量）",
            hint_text="如: ssh -p {{port}} root@{{host}}",
            multiline=True,
            min_lines=8,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
            on_change=lambda _: self._sync_template_vars(),
        )
        self.vars_box = ft.Container(visible=False)
        self.list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)

        editor_col = ft.Column(
            controls=[
                ft.Row([self.title_input, self.tags_input], spacing=8),
                self.vars_box,
                self.content_input,
                ft.Row(
                    [
                        ft.FilledButton("保存片段", icon=ft.Icons.SAVE, on_click=self._on_save),
                        ft.OutlinedButton("复制渲染后命令", icon=ft.Icons.COPY, on_click=self._on_copy),
                        ft.OutlinedButton("新建空白", icon=ft.Icons.ADD, on_click=self._on_new),
                    ],
                    spacing=8,
                    wrap=True,
                ),
            ],
            expand=True,
            spacing=8,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([self.search_input], spacing=PADDING_SMALL),
                self.tags_filter_row,
                ResizableSplitRow(
                    workspace_panel(self.list_col, expand=1),
                    workspace_panel(editor_col, expand=2),
                    page=self._page,
                    initial_ratio=0.35,
                ),
            ],
            expand=True,
            spacing=8,
        )
        self._refresh_list()

    def _extract_vars(self, text: str) -> list[str]:
        seen: list[str] = []
        for m in _PLACEHOLDER_RE.finditer(text or ""):
            v = m.group(1)
            if v not in seen:
                seen.append(v)
        return seen

    def _render_with_vars(self, raw_text: str) -> str:
        def _repl(match: re.Match) -> str:
            key = match.group(1)
            val = self._var_values.get(key, "").strip()
            return val if val else match.group(0)

        return _PLACEHOLDER_RE.sub(_repl, raw_text or "")

    def _sync_template_vars(self, *, update_ui: bool = True) -> None:
        var_names = self._extract_vars(self.content_input.value or "")
        if not var_names:
            self.vars_box.visible = False
            if update_ui:
                self._safe_update()
            return

        fields: list[ft.Control] = []
        for vn in var_names[:8]:
            tf = workspace_text_field(
                label=f"{{{{{vn}}}}}",
                value=self._var_values.get(vn, ""),
                width=145,
                dense=True,
                on_change=lambda e, k=vn: self._var_values.__setitem__(k, e.control.value or ""),
            )
            fields.append(tf)

        self.vars_box.visible = True
        self.vars_box.content = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.TUNE, size=14, color=ft.Colors.PRIMARY),
                            ft.Text("检测到模板变量（填写后点击「复制渲染后命令」自动替换）", size=11, color=ft.Colors.PRIMARY),
                        ],
                        spacing=4,
                    ),
                    ft.Row(fields, spacing=8, run_spacing=6, wrap=True),
                ],
                spacing=6,
                tight=True,
            ),
            padding=8,
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.PRIMARY),
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        )
        if update_ui:
            self._safe_update()

    def _refresh_list(self) -> None:
        all_items = self.vault.list_snippets(query=self.search_input.value or "")
        all_tags = sorted({t for it in all_items for t in (it.get("tags") or []) if t})
        if all_tags:
            pills: list[ft.Control] = [
                ft.Container(
                    content=ft.Text("全部", size=11, color=ft.Colors.ON_PRIMARY_CONTAINER if not self._active_tag else ft.Colors.ON_SURFACE_VARIANT),
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if not self._active_tag else ft.Colors.SURFACE_CONTAINER_HIGH,
                    border_radius=12,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                    ink=True,
                    on_click=lambda _: self._set_tag_filter(""),
                )
            ]
            for tg in all_tags[:12]:
                act = (self._active_tag == tg)
                pills.append(
                    ft.Container(
                        content=ft.Text(f"#{tg}", size=11, color=ft.Colors.ON_PRIMARY_CONTAINER if act else ft.Colors.ON_SURFACE_VARIANT),
                        bgcolor=ft.Colors.PRIMARY_CONTAINER if act else ft.Colors.SURFACE_CONTAINER_HIGH,
                        border_radius=12,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                        ink=True,
                        on_click=lambda _, tag=tg: self._set_tag_filter(tag),
                    )
                )
            self.tags_filter_row.controls = pills
            self.tags_filter_row.visible = True
        else:
            self.tags_filter_row.visible = False

        items = [it for it in all_items if not self._active_tag or self._active_tag in (it.get("tags") or [])]
        if not items:
            self.list_col.scroll = None
            self.list_col.controls = [
                empty_state_box(ft.Icons.BOOKMARK_BORDER, "暂无匹配片段", "在右侧输入标题与命令后点击「保存片段」", expand=True)
            ]
            self._safe_update()
            return

        self.list_col.scroll = ft.ScrollMode.AUTO
        self.list_col.controls.clear()
        for item in items:
            sid = item["id"]
            is_sel = (sid == self._editing_id)
            tags_str = ", ".join(item.get("tags", []))
            var_cnt = len(self._extract_vars(item.get("content", "")))
            card = ft.Container(
                padding=8,
                border_radius=8,
                bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else None,
                border=ft.Border.all(1, ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                ink=True,
                on_click=lambda e, it=item: self._load_item(it),
                content=ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text(item["title"], weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                                        *([status_pill(f"{var_cnt}变量", tone="info")] if var_cnt else []),
                                    ],
                                    spacing=4,
                                ),
                                ft.Text(tags_str or "无标签", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                            ],
                            expand=True,
                            spacing=2,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            icon_size=16,
                            tooltip="直接复制",
                            on_click=lambda e, c=item["content"]: self._page.run_task(self._copy_direct, c),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_OUTLINE,
                            icon_size=16,
                            tooltip="删除",
                            on_click=lambda e, s=sid: self._delete(s),
                        ),
                    ],
                    spacing=4,
                ),
            )
            self.list_col.controls.append(card)
        self._safe_update()

    def _set_tag_filter(self, tag: str) -> None:
        self._active_tag = "" if self._active_tag == tag else tag
        self._refresh_list()

    def _load_item(self, item: dict) -> None:
        self._editing_id = item.get("id", "")
        self.title_input.value = item.get("title", "")
        self.tags_input.value = ", ".join(item.get("tags", []))
        self.content_input.value = item.get("content", "")
        self._sync_template_vars(update_ui=False)
        self._refresh_list()

    def _on_new(self, e=None) -> None:
        self._editing_id = ""
        self.title_input.value = ""
        self.tags_input.value = ""
        self.content_input.value = ""
        self._var_values.clear()
        self._sync_template_vars(update_ui=False)
        self._refresh_list()

    def _on_save(self, e=None) -> None:
        try:
            tags = [t.strip() for t in (self.tags_input.value or "").split(",") if t.strip()]
            saved = self.vault.upsert_snippet(
                title=self.title_input.value or "",
                content=self.content_input.value or "",
                tags=tags,
                snippet_id=self._editing_id,
            )
            self._editing_id = saved["id"]
            self._refresh_list()
            self._page.show_dialog(ft.SnackBar(ft.Text("片段已保存"), duration=2000))
        except Exception as exc:
            self._page.show_dialog(ft.SnackBar(ft.Text(f"保存失败: {exc}"), duration=2500))

    def _delete(self, sid: str) -> None:
        self.vault.delete_snippet(sid)
        if self._editing_id == sid:
            self._on_new()
        else:
            self._refresh_list()

    async def _copy_direct(self, content: str) -> None:
        await ft.Clipboard().set(content)
        self._page.show_dialog(ft.SnackBar(ft.Text("片段已复制"), duration=2000))

    async def _on_copy(self, e=None) -> None:
        if self.content_input.value:
            rendered = self._render_with_vars(self.content_input.value)
            await self._copy_direct(rendered)

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page and type(self._page).__name__ != "MagicMock":
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
