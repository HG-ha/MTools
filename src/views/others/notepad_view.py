# -*- coding: utf-8 -*-
"""随手记事本视图模块（支持系统级全局快捷键呼出悬浮便签、实时自动保存、多笔记置顶检索与 Markdown 预览）。"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Callable, List, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from constants.fonts import MONO_FONT_FAMILY
from services import ConfigService
from services.notepad_service import NOTE_COLOR_TAGS, NotepadService
from utils.file_utils import pick_files, save_file
from utils.lifecycle import is_control_mounted
from utils.tool_handoff import send_to_tool


_TAG_DOT_COLORS = {
    "default": ft.Colors.OUTLINE,
    "blue": ft.Colors.BLUE,
    "green": ft.Colors.GREEN,
    "amber": ft.Colors.AMBER,
    "red": ft.Colors.RED_400,
}


class NotepadView(ft.Container):
    """随手记事本工作台：与系统级全局悬浮便签实时共享数据，支持自动保存、颜色分类、置顶与 Markdown 预览。"""

    AVAILABLE_KEYS = [
        "N", "M", "J", "K", "L", "B", "G", "H", "P", "R", "S", "U", "W", "X", "Y", "Z",
        "A", "C", "D", "E", "F", "I", "O", "Q", "T", "V",
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    ]

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        shared = getattr(page, "_notepad_service", None)
        if isinstance(shared, NotepadService):
            self.service = shared
        else:
            self.service = NotepadService.instance(self.config_service)
            try:
                page._notepad_service = self.service
            except Exception:
                pass

        self._current_id: str = ""
        self._editor_mode: str = "edit"  # "edit" | "preview"
        self._tag_filter: str = "all"
        self._suppress_editor_events: bool = False

        pending_id = getattr(page, "_pending_notepad_id", None)
        if pending_id:
            try:
                page._pending_notepad_id = None
            except Exception:
                pass
            if self.service.get_note(str(pending_id)):
                self._current_id = str(pending_id)

        if not self._current_id:
            active = self.service.get_or_create_active_note()
            self._current_id = active["id"]

        self._build_ui()
        self.service.add_listener(self._on_external_service_change)
        self._refresh_note_list(update=False)
        self._load_current_note_to_ui(update=False)

    # ------------------------------------------------------------------
    # 快捷键格式与顶部栏
    # ------------------------------------------------------------------

    def _hotkey_display(self) -> str:
        cfg = self.config_service.get_config_value(
            "notepad_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "N"}
        )
        is_mac = sys.platform == "darwin"
        parts: List[str] = []
        if cfg.get("ctrl"):
            parts.append("⌃" if is_mac else "Ctrl")
        if cfg.get("alt"):
            parts.append("⌥" if is_mac else "Alt")
        if cfg.get("shift"):
            parts.append("⇧" if is_mac else "Shift")
        parts.append(str(cfg.get("key", "N")).upper())
        return "+".join(parts)

    def _build_ui(self) -> None:
        hotkey_enabled = bool(self.config_service.get_config_value("notepad_hotkey_enabled", True))
        self.hotkey_badge = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            border_radius=8,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            content=ft.Text(
                f"全局呼出: {self._hotkey_display()}" + ("" if hotkey_enabled else " (已关闭)"),
                size=12,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.ON_PRIMARY_CONTAINER,
            ),
        )

        header = tool_header(
            "随手记事本",
            "按系统级全局快捷键在任意软件上方随时呼出悬浮便签（支持贴屏置顶），实时自动落盘保存",
            self._on_back_click,
            actions=[
                self.hotkey_badge,
                ft.OutlinedButton("修改快捷键", icon=ft.Icons.KEYBOARD, on_click=self._open_hotkey_dialog),
                ft.FilledTonalButton("呼出悬浮便签", icon=ft.Icons.OPEN_IN_NEW, on_click=self._on_launch_popup),
            ],
        )

        # ── 左侧：搜索、分类筛选、新建与笔记列表 ──
        self.search_input = workspace_text_field(
            hint_text="搜索笔记标题或内容...",
            prefix_icon=ft.Icons.SEARCH,
            expand=True,
            on_change=lambda _: self._refresh_note_list(),
        )
        self.tag_filter_dd = workspace_dropdown(
            value="all",
            width=102,
            options=[ft.dropdown.Option("all", "全部标签")]
            + [ft.dropdown.Option(k, v) for k, v in NOTE_COLOR_TAGS.items()],
            on_select=self._on_filter_tag_change,
        )
        left_toolbar = ft.Row(
            controls=[
                self.search_input,
                self.tag_filter_dd,
                ft.FilledButton("新建", icon=ft.Icons.ADD, on_click=self._on_create_note),
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.notes_count_txt = ft.Text("共 0 篇", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT)
        left_subbar = ft.Row(
            controls=[
                self.notes_count_txt,
                ft.Container(expand=True),
                ft.TextButton("导入文本", icon=ft.Icons.FILE_OPEN_OUTLINED, on_click=self._on_import_click),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        left_panel = workspace_panel(
            ft.Column(
                controls=[left_toolbar, left_subbar, self.list_col],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=12,
        )

        # ── 右侧：标题、标签、模式切换、正文编辑/预览与状态栏 ──
        self.title_input = workspace_text_field(
            hint_text="输入笔记标题（留空则自动取正文首行）...",
            expand=True,
            on_change=self._on_title_change,
        )
        self.note_tag_dd = workspace_dropdown(
            value="default",
            width=102,
            options=[ft.dropdown.Option(k, f"标签: {v}") for k, v in NOTE_COLOR_TAGS.items()],
            on_select=self._on_note_tag_change,
        )
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("edit", "纯文本编辑", ft.Icons.EDIT_NOTE_ROUNDED),
                ("preview", "Markdown 预览", ft.Icons.VISIBILITY_OUTLINED),
            ],
            "edit",
            self._on_switch_mode,
        )

        editor_topbar = ft.Row(
            controls=[
                self.title_input,
                self.note_tag_dd,
                self.mode_tabs,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.editor_field = workspace_text_field(
            hint_text="在此随手记录灵感、待办、接口参数、日志片段或草稿（输入即自动保存）...",
            multiline=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=13, height=1.45),
            on_change=self._on_content_change,
        )

        self.markdown_preview = ft.Markdown(
            "",
            selectable=True,
            extension_set=ft.MarkdownExtensionSet.GITHUB_WEB,
        )
        self.preview_container = SurfaceContainer(
            surface_role="card",
            content=ft.Column(
                controls=[self.markdown_preview],
                scroll=ft.ScrollMode.AUTO,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=12,
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            expand=True,
            visible=False,
        )

        self.status_pill_ctrl = status_pill("已自动保存", tone="success")
        self.stats_txt = ft.Text("0 字符 · 0 词 · 0 行", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        editor_footer = ft.Row(
            controls=[
                self.status_pill_ctrl,
                self.stats_txt,
                ft.Container(expand=True),
                ft.TextButton("复制全文", icon=ft.Icons.COPY, on_click=self._on_copy_click),
                ft.TextButton("导出文件", icon=ft.Icons.DOWNLOAD_OUTLINED, on_click=self._on_export_click),
                ft.TextButton(
                    "设为定时提醒",
                    icon=ft.Icons.ALARM_ADD_OUTLINED,
                    on_click=lambda _: send_to_tool(
                        self._page, "others.reminder", text=self.editor_field.value or ""
                    ),
                ),
                ft.TextButton(
                    "转至 Markdown 工具",
                    icon=ft.Icons.ARROW_FORWARD,
                    on_click=lambda _: send_to_tool(
                        self._page, "dev.markdown_viewer", text=self.editor_field.value or ""
                    ),
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        right_panel = workspace_panel(
            ft.Column(
                controls=[
                    editor_topbar,
                    self.editor_field,
                    self.preview_container,
                    editor_footer,
                ],
                spacing=10,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=12,
        )

        split = ResizableSplitRow(
            left_panel,
            right_panel,
            page=self._page,
            initial_ratio=0.33,
        )

        self.content = ft.Column(
            controls=[header, split],
            spacing=10,
            expand=True,
        )

    # ------------------------------------------------------------------
    # 列表与编辑器联动
    # ------------------------------------------------------------------

    def _refresh_note_list(self, *, update: bool = True) -> None:
        query = self.search_input.value or ""
        notes = self.service.list_notes(query=query, color_tag=self._tag_filter)
        total_all = len(self.service.notes)
        self.notes_count_txt.value = (
            f"共 {len(notes)} / {total_all} 篇" if (query.strip() or self._tag_filter != "all") else f"共 {total_all} 篇"
        )

        if not notes:
            self.list_col.controls = [
                empty_state_box(
                    ft.Icons.EDIT_NOTE_ROUNDED,
                    "暂无匹配的便签",
                    "点击上方「新建」或按全局快捷键随时新建随手便签",
                    expand=False,
                )
            ]
        else:
            cards: List[ft.Control] = []
            for note in notes:
                nid = note["id"]
                is_sel = nid == self._current_id
                is_pin = bool(note.get("pinned"))
                tag_color = _TAG_DOT_COLORS.get(note.get("color_tag", "default"), ft.Colors.OUTLINE)
                preview_lines = [
                    ln.strip() for ln in (note.get("content") or "").splitlines() if ln.strip()
                ]
                snippet = " ".join(preview_lines)[:72] if preview_lines else "空白便签..."

                card_cls = ft.Container if is_sel else SurfaceContainer
                card_kw = {} if is_sel else {"surface_role": "card"}
                cards.append(
                    card_cls(
                        **card_kw,
                        on_click=lambda _, target_id=nid: self._select_note(target_id),
                        ink=True,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        border_radius=8,
                        bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(
                            1.2 if is_sel else 1,
                            ft.Colors.PRIMARY if is_sel else ft.Colors.OUTLINE_VARIANT,
                        ),
                        content=ft.Column(
                            controls=[
                                ft.Row(
                                    controls=[
                                        ft.Container(width=8, height=8, border_radius=4, bgcolor=tag_color),
                                        ft.Text(
                                            note.get("display_title") or "未命名便签",
                                            size=13,
                                            weight=ft.FontWeight.W_600,
                                            max_lines=1,
                                            overflow=ft.TextOverflow.ELLIPSIS,
                                            expand=True,
                                        ),
                                        ft.IconButton(
                                            icon=ft.Icons.PUSH_PIN if is_pin else ft.Icons.PUSH_PIN_OUTLINED,
                                            icon_size=15,
                                            icon_color=ft.Colors.AMBER if is_pin else ft.Colors.ON_SURFACE_VARIANT,
                                            tooltip="取消置顶" if is_pin else "置顶便签",
                                            on_click=lambda _, target_id=nid: self._on_toggle_pin(target_id),
                                            style=ft.ButtonStyle(padding=3),
                                        ),
                                        ft.IconButton(
                                            icon=ft.Icons.DELETE_OUTLINE,
                                            icon_size=15,
                                            icon_color=ft.Colors.ON_SURFACE_VARIANT,
                                            tooltip="删除便签",
                                            on_click=lambda _, target_id=nid: self._on_delete_note(target_id),
                                            style=ft.ButtonStyle(padding=3),
                                        ),
                                    ],
                                    spacing=4,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Text(
                                    snippet,
                                    size=11.5,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                    max_lines=2,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Text(
                                    f"{note.get('updated_at', '')[5:16]}  ·  {len(note.get('content') or '')} 字",
                                    size=10.5,
                                    color=ft.Colors.OUTLINE,
                                ),
                            ],
                            spacing=3,
                            tight=True,
                        ),
                    )
                )
            self.list_col.controls = cards

        if update:
            self._safe_update()

    def _load_current_note_to_ui(self, *, update: bool = True) -> None:
        note = self.service.get_note(self._current_id)
        if note is None:
            note = self.service.get_or_create_active_note()
            self._current_id = note["id"]

        self._suppress_editor_events = True
        try:
            self.title_input.value = note.get("title") or ""
            self.note_tag_dd.value = note.get("color_tag") or "default"
            content = note.get("content") or ""
            self.editor_field.value = content
            self.markdown_preview.value = content or "*（空白便签）*"
            self._update_stats_display(content)
        finally:
            self._suppress_editor_events = False

        if update:
            self._safe_update()

    def _update_stats_display(self, text: str) -> None:
        st = NotepadService.compute_stats(text)
        self.stats_txt.value = f"{st['chars']} 字符 · {st['words']} 词 · {st['lines']} 行"

    def _select_note(self, note_id: str) -> None:
        if note_id == self._current_id:
            return
        self._current_id = note_id
        self.service.set_active_note(note_id)
        self._load_current_note_to_ui(update=False)
        self._refresh_note_list(update=True)

    def _on_create_note(self, _=None) -> None:
        created = self.service.create_note(title="", content="")
        self._current_id = created["id"]
        self._load_current_note_to_ui(update=False)
        self._refresh_note_list(update=True)

    def _on_toggle_pin(self, note_id: str) -> None:
        self.service.toggle_pin(note_id)
        self._refresh_note_list(update=True)

    def _on_delete_note(self, note_id: str) -> None:
        self.service.delete_note(note_id)
        if note_id == self._current_id:
            active = self.service.get_or_create_active_note()
            self._current_id = active["id"]
            self._load_current_note_to_ui(update=False)
        self._refresh_note_list(update=True)

    def _on_filter_tag_change(self, e) -> None:
        self._tag_filter = str(e.control.value or "all")
        self._refresh_note_list(update=True)

    def _on_title_change(self, _=None) -> None:
        if self._suppress_editor_events or not self._current_id:
            return
        self.service.update_note(self._current_id, title=self.title_input.value or "", notify=False)
        self._refresh_note_list(update=True)

    def _on_note_tag_change(self, e) -> None:
        if self._suppress_editor_events or not self._current_id:
            return
        self.service.update_note(self._current_id, color_tag=str(e.control.value or "default"), notify=False)
        self._refresh_note_list(update=True)

    def _on_content_change(self, _=None) -> None:
        if self._suppress_editor_events or not self._current_id:
            return
        content = self.editor_field.value or ""
        self.service.update_note(self._current_id, content=content, notify=False)
        if self._editor_mode == "preview":
            self.markdown_preview.value = content or "*（空白便签）*"
        self._update_stats_display(content)
        self._refresh_note_list(update=True)

    def _on_switch_mode(self, mode: str) -> None:
        self._editor_mode = mode
        is_preview = mode == "preview"
        self.editor_field.visible = not is_preview
        self.preview_container.visible = is_preview
        if is_preview:
            self.markdown_preview.value = (self.editor_field.value or "") or "*（空白便签）*"
        self._safe_update()

    # ------------------------------------------------------------------
    # 外部悬浮窗同步、文件导入导出与快捷键配置
    # ------------------------------------------------------------------

    def _on_external_service_change(self) -> None:
        """当系统级悬浮便签保存或新建笔记后，自动刷新当前已挂载的记事本界面。"""
        if not is_control_mounted(self):
            return
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            try:
                self._page.run_task(self._sync_from_service_async)
                return
            except Exception:
                pass
        self._sync_from_service_sync()

    async def _sync_from_service_async(self) -> None:
        self._sync_from_service_sync()

    def _sync_from_service_sync(self) -> None:
        if self.service.active_id:
            self._current_id = self.service.active_id
        self._load_current_note_to_ui(update=False)
        self._refresh_note_list(update=True)

    def add_files(self, files: List[Path]) -> None:
        """接收拖放进来的文本/Markdown文件并导入为笔记。"""
        imported = self.service.import_files(files)
        if imported:
            self._current_id = imported[-1]["id"]
            self._load_current_note_to_ui(update=False)
            self._refresh_note_list(update=True)
            self._snack(f"已导入 {len(imported)} 个文本文件到记事本")

    def set_text(self, text: str) -> None:
        """接收从其它工具（如剪贴板历史、OCR）流转过来的文本。"""
        if not text:
            return
        created = self.service.create_note(title="", content=text)
        self._current_id = created["id"]
        self._load_current_note_to_ui(update=False)
        self._refresh_note_list(update=True)

    def _on_import_click(self, _=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._import_files_async)

    async def _import_files_async(self) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="导入文本或 Markdown 文件到记事本",
            allowed_extensions=["txt", "md", "markdown", "log", "json", "yaml", "yml", "csv", "ini", "conf"],
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(f.path) for f in picked if getattr(f, "path", None)])

    def _on_export_click(self, _=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._export_note_async)

    async def _export_note_async(self) -> None:
        note = self.service.get_note(self._current_id)
        if note is None:
            return
        safe_name = "".join(c if c not in '/\\:*?"<>|' else "_" for c in (note.get("display_title") or "note"))
        dest = await save_file(
            self._page,
            dialog_title="导出便签为文件",
            file_name=f"{safe_name}.md",
            allowed_extensions=["md", "txt"],
        )
        if dest:
            out = self.service.export_note(self._current_id, Path(dest))
            self._snack(f"已导出至 {out.name}")

    def _on_copy_click(self, _=None) -> None:
        if self._page and hasattr(self._page, "run_task") and type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._copy_current_async)

    async def _copy_current_async(self) -> None:
        txt = self.editor_field.value or ""
        await ft.Clipboard().set(txt)
        self._snack("已复制便签全文到剪贴板")

    def _on_launch_popup(self, _=None) -> None:
        main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
        gh = getattr(main_view, "global_hotkey_service", None) if main_view is not None else None
        if gh is not None and hasattr(gh, "trigger_notepad_popup"):
            gh.trigger_notepad_popup()
        else:
            self._snack("当前上下文未挂载全局热键服务")

    def _open_hotkey_dialog(self, _=None) -> None:
        is_mac = sys.platform == "darwin"
        cur = self.config_service.get_config_value(
            "notepad_hotkey", {"ctrl": True, "shift": True, "alt": False, "key": "N"}
        )
        cur_enabled = bool(self.config_service.get_config_value("notepad_hotkey_enabled", True))

        en_sw = workspace_switch(label="启用系统级全局呼出快捷键", value=cur_enabled)
        cb_ctrl = ft.Checkbox(label="⌃ Control" if is_mac else "Ctrl", value=bool(cur.get("ctrl", True)))
        cb_alt = ft.Checkbox(label="⌥ Option" if is_mac else "Alt", value=bool(cur.get("alt", False)))
        cb_shift = ft.Checkbox(label="⇧ Shift" if is_mac else "Shift", value=bool(cur.get("shift", True)))
        key_dd = workspace_dropdown(
            label="按键",
            value=str(cur.get("key", "N")).upper(),
            options=[ft.dropdown.Option(k) for k in self.AVAILABLE_KEYS],
            width=110,
        )
        preview_txt = ft.Text("", size=12, color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_600)

        def _update_preview(_=None) -> None:
            parts = []
            if cb_ctrl.value:
                parts.append("⌃" if is_mac else "Ctrl")
            if cb_alt.value:
                parts.append("⌥" if is_mac else "Alt")
            if cb_shift.value:
                parts.append("⇧" if is_mac else "Shift")
            parts.append(str(key_dd.value or "N").upper())
            preview_txt.value = "当前组合: " + "+".join(parts)
            self._safe_update()

        cb_ctrl.on_change = _update_preview
        cb_alt.on_change = _update_preview
        cb_shift.on_change = _update_preview
        key_dd.on_select = _update_preview
        _update_preview()

        def _save(_=None) -> None:
            if not (cb_ctrl.value or cb_alt.value or cb_shift.value):
                self._snack("请至少勾选一个修饰键（Ctrl/Alt/Shift）")
                return
            new_cfg = {
                "ctrl": bool(cb_ctrl.value),
                "alt": bool(cb_alt.value),
                "shift": bool(cb_shift.value),
                "key": str(key_dd.value or "N").upper(),
            }
            self.config_service.set_config_value("notepad_hotkey_enabled", bool(en_sw.value))
            self.config_service.set_config_value("notepad_hotkey", new_cfg)
            self.config_service.save_config()

            main_view = getattr(self._page, "_main_view", None) or getattr(self._page, "_main_view_instance", None)
            gh = getattr(main_view, "global_hotkey_service", None) if main_view is not None else None
            if gh is not None:
                gh.restart()

            from utils.lifecycle import close_dialog
            self.hotkey_badge.content.value = (
                f"全局呼出: {self._hotkey_display()}" + ("" if en_sw.value else " (已关闭)")
            )
            close_dialog(self._page, dlg)
            self._snack(f"记事本全局快捷键已更新为 {self._hotkey_display()}")
            self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="记事本全局快捷键",
            icon=ft.Icons.KEYBOARD_ALT_OUTLINED,
            width=430,
            content=ft.Column(
                controls=[
                    en_sw,
                    ft.Row(
                        controls=[
                            ft.Row([cb_ctrl], tight=True),
                            ft.Row([cb_alt], tight=True),
                            ft.Row([cb_shift], tight=True),
                            key_dd,
                        ],
                        spacing=8,
                        run_spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    preview_txt,
                ],
                spacing=10,
                tight=True,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: __import__("utils.lifecycle", fromlist=["close_dialog"]).close_dialog(self._page, dlg)),
                ft.FilledButton("保存并生效", icon=ft.Icons.CHECK, on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    def _snack(self, msg: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2000))
        except Exception:
            pass

    def _on_back_click(self, _=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        try:
            self.service.remove_listener(self._on_external_service_change)
        except Exception:
            pass
        self.on_back = None
        self.content = None
