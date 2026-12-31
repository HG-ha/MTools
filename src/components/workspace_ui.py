"""Shared building blocks for task-oriented tool views."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional
import unicodedata

import flet as ft
from constants.fonts import MONO_FONT_FAMILY
from components.surface import SurfaceContainer, SurfaceTextField, SurfaceDropdown


def compact_choices(controls, **kwargs) -> ft.Row:
    """Wrap labelled choices without stretching Flet's checkbox drawing."""
    items = []
    for control in controls:
        if isinstance(control, (ft.Checkbox, ft.Radio)):
            label = control.label or ""
            units = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in label)
            items.append(ft.Container(control, width=max(80, units * 7 + 48)))
        else:
            items.append(control)
    return ft.Row(items, wrap=True, spacing=4, run_spacing=4, **kwargs)


TOOL_BREAKPOINTS = {"xs": 0, "sm": 640, "lg": 1000, "xl": 1400}


_current_tool_display_mode: str = "grid"


def set_tool_display_mode(mode: str) -> None:
    """设置全局工具展示模式（'grid' 卡片网格 | 'list' 紧凑列表）。"""
    global _current_tool_display_mode
    _current_tool_display_mode = "list" if mode == "list" else "grid"


def get_tool_display_mode() -> str:
    """读取当前全局工具展示模式。"""
    return _current_tool_display_mode


def _style_tool_grid_controls(controls, mode: str) -> None:
    is_list = (mode == "list")
    col_spec = {"xs": 12, "lg": 6} if is_list else {"xs": 12, "sm": 6, "lg": 4, "xl": 3}
    for control in controls:
        control.col = col_spec
        item = control
        while item is not None:
            if hasattr(item, "apply_display_mode"):
                item.apply_display_mode(mode)
                item.width = None
                item.margin = 0
                break
            next_item = getattr(item, "content", None)
            if isinstance(next_item, ft.Control):
                item.width = None
                item.margin = 0
                item = next_item
            else:
                break


def tool_grid(controls, **kwargs) -> ft.ResponsiveRow:
    """Fill the category width while preserving each card's drop target (grid or compact list)."""
    mode = kwargs.pop("display_mode", None) or _current_tool_display_mode
    _style_tool_grid_controls(controls, mode)
    kwargs.pop("wrap", None)
    if mode == "list":
        kwargs.update(spacing=10, run_spacing=6)
    else:
        kwargs.update(spacing=12, run_spacing=12)
    row = ft.ResponsiveRow(controls, breakpoints=TOOL_BREAKPOINTS, **kwargs)
    row._is_tool_grid = True
    return row


def apply_tool_display_mode_to_tree(root: ft.Control | None, mode: str) -> None:
    """遍历已挂载的分类视图树，将所有 tool_grid 原地切换为网格或紧凑列表模式。"""
    if root is None:
        return
    if isinstance(root, ft.ResponsiveRow) and getattr(root, "_is_tool_grid", False):
        _style_tool_grid_controls(root.controls, mode)
        if mode == "list":
            root.spacing = 10
            root.run_spacing = 6
        else:
            root.spacing = 12
            root.run_spacing = 12
        return
    child = getattr(root, "content", None)
    if isinstance(child, ft.Control):
        apply_tool_display_mode_to_tree(child, mode)
    children = getattr(root, "controls", None)
    if isinstance(children, list):
        for c in children:
            if isinstance(c, ft.Control):
                apply_tool_display_mode_to_tree(c, mode)


def tool_grid_index(window_width, content_width, x, y, mode: str | None = None) -> int:
    """Match the responsive category layout for native drop fallbacks."""
    eff_mode = mode if mode is not None else _current_tool_display_mode
    if eff_mode == "list":
        columns = 2 if window_width >= 1000 else 1
        step = (content_width + 10) / columns
        row_step = 54
        column, row = int(x // step), int(y // row_step)
        if x < 0 or y < 0 or column >= columns or x % step > step - 10 or y % row_step > 48:
            return -1
        return row * columns + column
    columns = 4 if window_width >= 1400 else 3 if window_width >= 1000 else 2 if window_width >= 640 else 1
    step = (content_width + 12) / columns
    column, row = int(x // step), int(y // 108)
    if x < 0 or y < 0 or column >= columns or x % step > step - 12 or y % 108 > 96:
        return -1
    return row * columns + column


def compact_file_toolbar(control) -> None:
    """Make file actions fit a narrow pane without duplicate labels."""
    if isinstance(control, ft.Container) and control.content is not None:
        if isinstance(control.content, FileWorkspaceColumn):
            control.height = None
            control.expand = True
            control.border = None
            control.padding = 8
            control.bgcolor = ft.Colors.TRANSPARENT
        compact_file_toolbar(control.content)
    elif isinstance(control, (ft.Column, ft.Row)):
        if isinstance(control, ft.Row) and any(
            isinstance(c, (ft.Button, ft.TextButton, ft.OutlinedButton))
            and isinstance(c.content, str) and any(w in c.content for w in ("选择", "添加文件"))
            for c in control.controls
        ):
            control.controls = [c for c in control.controls if not (
                isinstance(c, ft.Text) and c.value and (
                    c.value == "文件选择" or c.value.startswith("选择")
                    and c.value.endswith((":", "：", "文件"))
                )
                or isinstance(c, ft.Container) and c.content is None
            )]
            control.wrap = True
            control.spacing = 8
            control.run_spacing = 4
        for child in control.controls:
            compact_file_toolbar(child)


class FileWorkspaceColumn(ft.Column):
    """A bounded file list whose empty target fills the available workspace.

    Empty states cannot expand inside a scroll view: its height is unbounded.
    Switch scrolling off only for the placeholder, and restore it for file rows.
    This also handles placeholders recreated by clear/remove actions.
    """

    def __init__(
        self,
        *args,
        on_empty_click=None,
        empty_title: str = "",
        empty_hint: str = "点击此处选择，或直接拖入文件",
        empty_icon=ft.Icons.UPLOAD_FILE_OUTLINED,
        **kwargs,
    ):
        self._empty_click = on_empty_click
        self._empty_title = empty_title
        self._empty_hint = empty_hint
        self._empty_icon = empty_icon
        if empty_title and not kwargs.get("controls"):
            kwargs["scroll"] = None
            kwargs["controls"] = [self._build_empty_placeholder()]
        super().__init__(*args, **kwargs)

    def _build_empty_placeholder(self) -> ft.Container:
        return empty_state_box(
            self._empty_icon,
            self._empty_title or "未选择文件",
            self._empty_hint,
            on_click=self._empty_click,
            data="__empty_placeholder__",
        )

    def set_items(self, controls: list[ft.Control]) -> None:
        """Replace file rows or restore the centered empty drop/click placeholder."""
        if controls:
            self.scroll = ft.ScrollMode.AUTO
            self.controls = controls
        elif self._empty_title:
            self.scroll = None
            self.controls = [self._build_empty_placeholder()]
        else:
            self.scroll = ft.ScrollMode.AUTO
            self.controls = []

    def empty_placeholder(self):
        placeholder = self.controls[0] if len(self.controls) == 1 else None
        if isinstance(placeholder, ft.Container) and getattr(placeholder, "data", None) == "__empty_placeholder__":
            return placeholder
        content = placeholder.content if isinstance(placeholder, ft.Container) else None
        if isinstance(content, (ft.Column, ft.Row)) and any(
            isinstance(child, ft.Text) and child.value in {
                "未选择文件", "未选择图片", "尚未选择文件", "尚未添加文件", "暂无文件",
                "点击选择照片", "点击上方按钮添加图片进行批量裁剪",
            }
            for child in content.controls
        ):
            return placeholder
        return None

    def update(self):
        # Some batch tools update only their list after adding or removing a file.
        if getattr(self, "_queue_panel", None) is not None:
            self._queue_panel.update()
        else:
            super().update()

    def before_update(self):
        super().before_update()
        self.expand = True
        self.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        placeholder = self.empty_placeholder()
        is_empty = placeholder is not None
        self.scroll = None if is_empty else ft.ScrollMode.AUTO
        if is_empty:
            content = placeholder.content
            placeholder.on_click = placeholder.on_click or self._empty_click
            placeholder.height = None
            placeholder.width = float("inf")
            placeholder.expand = True
            placeholder.padding = 16
            placeholder.ink = placeholder.on_click is not None
            placeholder.border_radius = 8
            content.alignment = ft.MainAxisAlignment.CENTER
            if isinstance(content, ft.Column):
                content.horizontal_alignment = ft.CrossAxisAlignment.CENTER


class _FileQueuePanel(ft.Column):
    """Group pickers with the empty prompt, then dock them above the file list."""

    def __init__(self, files, toolbar):
        self._files = files
        self._list_slot = ft.Container(files)
        self._toolbar = toolbar
        self._clear_actions = []
        for index, button in enumerate(toolbar.controls):
            if button.content in ("清空", "清空列表"):
                slot = ft.Container(button)
                self._clear_actions.append(slot)
                toolbar.controls[index] = slot
        self._divider = ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT)
        super().__init__([self._list_slot, self._divider, toolbar], expand=True, spacing=6,
                         horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        files._queue_panel = self

    def before_update(self):
        super().before_update()
        placeholder = self._files.empty_placeholder()
        empty = placeholder is not None or not self._files.controls
        self.alignment = ft.MainAxisAlignment.START
        self._list_slot.expand = True
        self._list_slot.height = None
        self._divider.visible = not empty
        first = self._toolbar
        if self.controls[0] is not first:
            self.controls.reverse()
        self._toolbar.alignment = ft.MainAxisAlignment.CENTER if empty else ft.MainAxisAlignment.START
        for slot in self._clear_actions:
            slot.visible = not empty
        if placeholder:
            # The picker buttons immediately below already explain how to add files.
            for text in placeholder.content.controls:
                if isinstance(text, ft.Text) and (text.value or "").startswith("点击"):
                    text.visible = False


def _dock_file_actions(file_area):
    column = file_area.content if isinstance(file_area, ft.Container) else file_area
    if not isinstance(column, ft.Column):
        return
    file_labels = {"选择文件", "选择图片", "添加文件", "添加文件夹", "选择文件夹", "清空", "清空列表"}
    toolbar = next((row for row in column.controls if isinstance(row, ft.Row) and row.controls
                    and all(isinstance(c, (ft.Button, ft.TextButton, ft.OutlinedButton))
                            and isinstance(c.content, str) and c.content in file_labels for c in row.controls)), None)
    host = next((c for c in column.controls if isinstance(c, ft.Container)
                 and isinstance(c.content, FileWorkspaceColumn)), None)
    if toolbar is not None and host is not None:
        column.controls.remove(toolbar)
        host.content = _FileQueuePanel(host.content, toolbar)


def tool_header(title: str, description: str = "", on_back=None, actions=None) -> ft.Row:
    """A compact single-line title with a predictable back action and optional tools."""
    _ = description  # 卡片入口已展示简介，工具内页顶部统一保持简洁单行标题
    back_btn = SurfaceContainer(
        surface_role="input",
        width=30,
        height=30,
        border_radius=7,
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        alignment=ft.Alignment.CENTER,
        content=ft.IconButton(
            icon=ft.Icons.ARROW_BACK,
            icon_size=15,
            width=28,
            height=28,
            padding=0,
            tooltip="返回 (⌘[ / Alt+←)",
            on_click=on_back,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=6),
                bgcolor=ft.Colors.TRANSPARENT,
                color=ft.Colors.ON_SURFACE,
                padding=0,
            ),
        ),
    )
    controls = [
        back_btn,
        ft.Text(title, size=16, weight=ft.FontWeight.W_600, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
    ]
    controls.extend(actions or [])
    return ft.Row(controls=controls, spacing=8,
                  vertical_alignment=ft.CrossAxisAlignment.CENTER)


def workspace_panel(content: ft.Control, *, scroll: ft.ScrollMode | None = None, **kwargs) -> ft.Container:
    """A quiet surface shared by file, canvas and editor workspaces."""
    inset = kwargs.pop("padding", 9)
    if isinstance(content, ft.Column) and content.horizontal_alignment in (None, ft.CrossAxisAlignment.START):
        content.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
    if scroll is not None:
        # Keep the inset inside the viewport so outlined fields can paint their
        # floating labels above their own bounds at the start of the form.
        content = ft.Column(
            [ft.Container(content=content, padding=inset)],
            scroll=scroll, horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
    return SurfaceContainer(
        content=content,
        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=9,
        padding=inset if scroll is None else 0,
        **kwargs,
    )


def image_picker_prompt(label, hint, on_select):
    return ft.Column([
        ft.Icon(ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, size=36, color=ft.Colors.ON_SURFACE_VARIANT),
        ft.FilledButton(label, icon=ft.Icons.FOLDER_OPEN, on_click=on_select),
        ft.Text(hint, size=12, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
    ], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8)


def image_canvas(
    image,
    *,
    previewable: bool = True,
    preview_title: str = "",
    **kwargs,
) -> ft.Container:
    """Fit an image to a bounded workspace instead of a fixed pixel box."""
    image.width = image.height = None
    image.fit = ft.BoxFit.CONTAIN
    if previewable and "on_click" not in kwargs:
        def _open_preview(e: ft.ControlEvent, img=image, ttl=preview_title) -> None:
            src = getattr(img, "src", None)
            if not src or not getattr(img, "visible", True):
                return
            page = getattr(e, "page", None) or getattr(img, "page", None)
            if page is None:
                return
            from components.media_previewer import open_image_preview
            open_image_preview(page, src, title=ttl)

        kwargs["on_click"] = _open_preview
        kwargs.setdefault("tooltip", "点击全屏查看大图（支持缩放与旋转）")
    return ft.Container(
        ft.Stack([ft.Container(image, alignment=ft.Alignment.CENTER)],
                 fit=ft.StackFit.EXPAND, expand=True),
        expand=True, **kwargs,
    )


def input_borders() -> dict:
    """Subtle fields gain a clear accent outline when focused."""
    return {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(
            side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT), border_radius=7,
        ),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(
            side=ft.BorderSide(2, ft.Colors.PRIMARY), border_radius=7,
        ),
        ft.ControlState.ERROR: ft.OutlineInputBorder(
            side=ft.BorderSide(2, ft.Colors.ERROR), border_radius=7,
        ),
        ft.ControlState.DISABLED: ft.OutlineInputBorder(
            side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT), border_radius=8,
        ),
    }


def field_group(label: str, control: ft.Control) -> ft.Column:
    """Place a persistent label above an input without changing its event API."""
    expand, width = control.expand, control.width
    control.expand = None
    return ft.Column(
        controls=[ft.Text(label, size=12, weight=ft.FontWeight.W_500,
                          color=ft.Colors.ON_SURFACE_VARIANT), control],
        spacing=6, width=width, expand=expand,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def _simplify_option_groups(control: ft.Control) -> None:
    """Keep grouping and interaction while removing purely decorative nested cards."""
    if isinstance(control, ft.Container):
        content = control.content
        if (content is None and control.width is None and control.bgcolor is None
                and not control.expand and isinstance(control.height, (int, float))):
            control.height = min(control.height, 8)
        if (isinstance(content, (ft.Column, ft.Row, ft.Dropdown, ft.RadioGroup)) and control.on_click is None
                and control.data is None and control.tooltip is None):
            control.border = None
            # Flet clips containers with a radius, even without a visible border.
            control.border_radius = None
            control.bgcolor = None
            control.padding = 0
        if isinstance(content, ft.Control):
            _simplify_option_groups(content)
    elif isinstance(control, (ft.Column, ft.Row)):
        if isinstance(control, ft.Column):
            control.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
        else:
            if getattr(control, "wrap", False):
                control.controls = [
                    ft.Row([c], tight=True) if isinstance(c, ft.Checkbox) else c
                    for c in control.controls
                ]
            if control.controls and all(isinstance(c, (ft.Icon, ft.Text)) for c in control.controls):
                for child in control.controls:
                    if isinstance(child, ft.Text):
                        child.expand = True
        for child in control.controls:
            _simplify_option_groups(child)


def _wrap_file_hints(control: ft.Control) -> None:
    """Constrain explanatory copy to the file column instead of clipping it."""
    if isinstance(control, ft.Container) and control.content is not None:
        _wrap_file_hints(control.content)
    elif isinstance(control, (ft.Column, ft.Row)):
        if isinstance(control, ft.Row) and control.controls and all(
            isinstance(c, (ft.Icon, ft.Text)) for c in control.controls
        ):
            for child in control.controls:
                if isinstance(child, ft.Text):
                    child.expand = True
        for child in control.controls:
            _wrap_file_hints(child)


def compact_scroll_sections(content: ft.Column) -> None:
    """Reduce decorative framing in older vertically arranged tool pages while keeping comfortable field spacing."""
    for section in content.controls:
        if not isinstance(section, ft.Container):
            continue
        if section.content is None and not section.expand and isinstance(section.height, (int, float)):
            section.height = min(section.height, 12)
        elif (isinstance(section.content, ft.Column) and section.border is not None
              and section.on_click is None and section.data is None
              and section.height is None and section.width is None):
            section.border = None
            section.padding = ft.Padding.symmetric(vertical=6)
            if (getattr(section.content, "spacing", None) or 0) < 10:
                section.content.spacing = 10


def _numeric_dim(val, fallback: float) -> float:
    return float(val) if isinstance(val, (int, float)) and val > 0 else fallback


def _try_get_page(ctrl: ft.Control | None) -> ft.Page | None:
    if ctrl is None:
        return None
    try:
        return ctrl.page
    except Exception:
        return None


def _control_has_visible_content(ctrl: ft.Control) -> bool:
    if not bool(getattr(ctrl, "visible", True)):
        return False
    if isinstance(ctrl, (ResizableSplitRow, ResizableSplitColumn)):
        return ctrl.has_any_visible()
    return True


def _is_descendant_of(target: ft.Control, root: ft.Control) -> bool:
    cur = target
    while cur is not None:
        if cur is root:
            return True
        cur = getattr(cur, "parent", None)
    return False


class ResizableSplitRow(ft.Row):
    """Draggable left-right split workspace with hover highlight, 1:1 cursor tracking, and double-click reset."""

    def __init__(
        self,
        left: ft.Control,
        right: ft.Control,
        *,
        page: ft.Page | None = None,
        initial_ratio: float = 0.5,
        min_ratio: float = 0.18,
        max_ratio: float = 0.82,
        min_left_px: float | None = None,
        min_right_px: float | None = None,
        divider_size: int = 12,
        top_margin: int = 0,
        bottom_margin: int = 0,
        chrome_width: float = 132.0,
        expand: bool | int = True,
        vertical_alignment: ft.CrossAxisAlignment = ft.CrossAxisAlignment.STRETCH,
        on_ratio_change=None,
    ) -> None:
        self._explicit_page = page
        self.left_control = left
        self.right_control = right
        if min_left_px is not None:
            min_ratio = max(min_ratio, min(0.45, float(min_left_px) / 960.0))
        if min_right_px is not None:
            max_ratio = min(max_ratio, max(0.55, 1.0 - float(min_right_px) / 960.0))
        self.min_ratio = max(0.10, min(0.85, float(min_ratio)))
        self.max_ratio = max(self.min_ratio + 0.05, min(0.90, float(max_ratio)))
        self.initial_ratio = max(self.min_ratio, min(self.max_ratio, float(initial_ratio)))
        self.ratio = self.initial_ratio
        self._divider_size = max(8, int(divider_size))
        self._chrome_width = float(chrome_width)
        self._on_ratio_change = on_ratio_change
        self._is_dragging = False
        self._is_hovered = False
        self._drag_start_x = 0.0
        self._drag_start_ratio = self.ratio

        self.left_control.width = None
        self.right_control.width = None

        self._pill = ft.Container(
            width=4,
            height=32,
            border_radius=2,
            bgcolor=ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE),
            animate=ft.Animation(140, ft.AnimationCurve.EASE_OUT),
        )
        self._track = ft.Container(
            content=self._pill,
            width=self._divider_size,
            bgcolor=ft.Colors.TRANSPARENT,
            border_radius=6,
            alignment=ft.Alignment.CENTER,
            margin=ft.Margin.only(top=top_margin, bottom=bottom_margin) if (top_margin or bottom_margin) else None,
            tooltip="左右拖动调整宽度 · 双击恢复默认比例",
            animate=ft.Animation(140, ft.AnimationCurve.EASE_OUT),
        )
        self._handle = ft.GestureDetector(
            content=self._track,
            mouse_cursor=ft.MouseCursor.RESIZE_LEFT_RIGHT,
            drag_interval=8,
            on_enter=self._on_enter,
            on_exit=self._on_exit,
            on_double_tap=self._on_double_tap,
            on_horizontal_drag_start=self._on_drag_start,
            on_horizontal_drag_update=self._on_drag_update,
            on_horizontal_drag_end=self._on_drag_end,
            on_horizontal_drag_cancel=self._on_drag_cancel,
        )
        self._apply_flex()
        self._sync_handle_visibility()
        super().__init__(
            controls=[self.left_control, self._handle, self.right_control],
            spacing=0,
            expand=expand,
            vertical_alignment=vertical_alignment,
        )

    def has_any_visible(self) -> bool:
        return _control_has_visible_content(self.left_control) or _control_has_visible_content(self.right_control)

    def _sync_handle_visibility(self) -> None:
        self._handle.visible = (
            _control_has_visible_content(self.left_control)
            and _control_has_visible_content(self.right_control)
        )

    def before_update(self) -> None:
        super().before_update()
        self._sync_handle_visibility()

    def _apply_flex(self) -> None:
        left_flex = max(1, int(round(self.ratio * 1000)))
        right_flex = max(1, 1000 - left_flex)
        self.left_control.expand = left_flex
        self.right_control.expand = right_flex

    def _refresh_handle_style(self) -> None:
        if self._is_dragging:
            self._track.bgcolor = ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY)
            self._pill.height = 72
            self._pill.bgcolor = ft.Colors.PRIMARY
        elif self._is_hovered:
            self._track.bgcolor = ft.Colors.with_opacity(0.07, ft.Colors.PRIMARY)
            self._pill.height = 52
            self._pill.bgcolor = ft.Colors.with_opacity(0.72, ft.Colors.PRIMARY)
        else:
            self._track.bgcolor = ft.Colors.TRANSPARENT
            self._pill.height = 32
            self._pill.bgcolor = ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE)

    def _resolve_page(self, e=None) -> ft.Page | None:
        if self._explicit_page is not None:
            return self._explicit_page
        pg = _try_get_page(self)
        if pg is not None:
            return pg
        ctrl = getattr(e, "control", None) if e is not None else None
        return _try_get_page(ctrl)

    def _usable_width(self, pg: ft.Page | None) -> float:
        raw_w = getattr(pg, "width", None) if pg is not None else None
        if not isinstance(raw_w, (int, float)) or raw_w <= 0:
            win = getattr(pg, "window", None) if pg is not None else None
            raw_w = getattr(win, "width", None) if win is not None else None
        page_w = _numeric_dim(raw_w, 1070.0)
        avail = max(280.0, page_w - self._chrome_width)

        ancestors: list[tuple[ResizableSplitRow, bool]] = []
        cur: ft.Control | None = self
        parent = getattr(cur, "parent", None)
        while parent is not None:
            if isinstance(parent, ResizableSplitRow):
                if _control_has_visible_content(parent.left_control) and _control_has_visible_content(parent.right_control):
                    in_left = _is_descendant_of(self, parent.left_control)
                    ancestors.append((parent, in_left))
            cur = parent
            parent = getattr(cur, "parent", None)

        for anc, in_left in reversed(ancestors):
            frac = anc.ratio if in_left else (1.0 - anc.ratio)
            avail = max(180.0, (avail - anc._divider_size) * frac)

        return max(180.0, avail - self._divider_size)

    def _safe_update(self, ctrl: ft.Control) -> None:
        if _try_get_page(ctrl) is not None:
            try:
                ctrl.update()
            except Exception:
                pass

    def set_ratio(self, new_ratio: float, *, notify: bool = True) -> None:
        clamped = max(self.min_ratio, min(self.max_ratio, float(new_ratio)))
        if abs(clamped - self.ratio) < 0.001:
            return
        self.ratio = clamped
        self._apply_flex()
        if notify and self._on_ratio_change is not None:
            self._on_ratio_change(self.ratio)
        self._safe_update(self)

    def reset_ratio(self) -> None:
        self.ratio = self.initial_ratio
        self._apply_flex()
        if self._on_ratio_change is not None:
            self._on_ratio_change(self.ratio)
        self._safe_update(self)

    def _on_enter(self, e) -> None:
        self._is_hovered = True
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_exit(self, e) -> None:
        self._is_hovered = False
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_double_tap(self, e=None) -> None:
        self.reset_ratio()

    def _on_drag_start(self, e: ft.DragStartEvent) -> None:
        self._is_dragging = True
        self._drag_start_x = float(e.global_position.x)
        self._drag_start_ratio = self.ratio
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_drag_update(self, e: ft.DragUpdateEvent) -> None:
        if not self._is_dragging:
            return
        usable = self._usable_width(self._resolve_page(e))
        dx = float(e.global_position.x) - self._drag_start_x
        self.set_ratio(self._drag_start_ratio + dx / usable)

    def _on_drag_end(self, e=None) -> None:
        self._is_dragging = False
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_drag_cancel(self, e=None) -> None:
        self._on_drag_end(e)


class ResizableSplitColumn(ft.Column):
    """Draggable top-bottom split workspace with hover highlight, 1:1 cursor tracking, and double-click reset."""

    def __init__(
        self,
        top: ft.Control,
        bottom: ft.Control,
        *,
        page: ft.Page | None = None,
        initial_ratio: float = 0.42,
        min_ratio: float = 0.18,
        max_ratio: float = 0.82,
        min_top_px: float | None = None,
        min_bottom_px: float | None = None,
        divider_size: int = 12,
        left_margin: int = 0,
        right_margin: int = 0,
        chrome_height: float = 176.0,
        expand: bool | int = True,
        horizontal_alignment: ft.CrossAxisAlignment = ft.CrossAxisAlignment.STRETCH,
        on_ratio_change=None,
    ) -> None:
        self._explicit_page = page
        self.top_control = top
        self.bottom_control = bottom
        if min_top_px is not None:
            min_ratio = max(min_ratio, min(0.45, float(min_top_px) / 620.0))
        if min_bottom_px is not None:
            max_ratio = min(max_ratio, max(0.55, 1.0 - float(min_bottom_px) / 620.0))
        self.min_ratio = max(0.12, min(0.85, float(min_ratio)))
        self.max_ratio = max(self.min_ratio + 0.05, min(0.88, float(max_ratio)))
        self.initial_ratio = max(self.min_ratio, min(self.max_ratio, float(initial_ratio)))
        self.ratio = self.initial_ratio
        self._divider_size = max(8, int(divider_size))
        self._chrome_height = float(chrome_height)
        self._on_ratio_change = on_ratio_change
        self._is_dragging = False
        self._is_hovered = False
        self._drag_start_y = 0.0
        self._drag_start_ratio = self.ratio

        self.top_control.height = None
        self.bottom_control.height = None

        self._pill = ft.Container(
            width=36,
            height=4,
            border_radius=2,
            bgcolor=ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE),
            animate=ft.Animation(140, ft.AnimationCurve.EASE_OUT),
        )
        self._track = ft.Container(
            content=self._pill,
            height=self._divider_size,
            bgcolor=ft.Colors.TRANSPARENT,
            border_radius=6,
            alignment=ft.Alignment.CENTER,
            margin=ft.Margin.only(left=left_margin, right=right_margin) if (left_margin or right_margin) else None,
            tooltip="上下拖动调整高度 · 双击恢复默认比例",
            animate=ft.Animation(140, ft.AnimationCurve.EASE_OUT),
        )
        self._handle = ft.GestureDetector(
            content=self._track,
            mouse_cursor=ft.MouseCursor.RESIZE_UP_DOWN,
            drag_interval=8,
            on_enter=self._on_enter,
            on_exit=self._on_exit,
            on_double_tap=self._on_double_tap,
            on_vertical_drag_start=self._on_drag_start,
            on_vertical_drag_update=self._on_drag_update,
            on_vertical_drag_end=self._on_drag_end,
            on_vertical_drag_cancel=self._on_drag_cancel,
        )
        self._apply_flex()
        self._sync_handle_visibility()
        super().__init__(
            controls=[self.top_control, self._handle, self.bottom_control],
            spacing=0,
            expand=expand,
            horizontal_alignment=horizontal_alignment,
        )

    def has_any_visible(self) -> bool:
        return _control_has_visible_content(self.top_control) or _control_has_visible_content(self.bottom_control)

    def _sync_handle_visibility(self) -> None:
        self._handle.visible = (
            _control_has_visible_content(self.top_control)
            and _control_has_visible_content(self.bottom_control)
        )

    def before_update(self) -> None:
        super().before_update()
        self._sync_handle_visibility()

    def _apply_flex(self) -> None:
        top_flex = max(1, int(round(self.ratio * 1000)))
        bottom_flex = max(1, 1000 - top_flex)
        self.top_control.expand = top_flex
        self.bottom_control.expand = bottom_flex

    def _refresh_handle_style(self) -> None:
        if self._is_dragging:
            self._track.bgcolor = ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY)
            self._pill.width = 76
            self._pill.bgcolor = ft.Colors.PRIMARY
        elif self._is_hovered:
            self._track.bgcolor = ft.Colors.with_opacity(0.07, ft.Colors.PRIMARY)
            self._pill.width = 56
            self._pill.bgcolor = ft.Colors.with_opacity(0.72, ft.Colors.PRIMARY)
        else:
            self._track.bgcolor = ft.Colors.TRANSPARENT
            self._pill.width = 36
            self._pill.bgcolor = ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE)

    def _resolve_page(self, e=None) -> ft.Page | None:
        if self._explicit_page is not None:
            return self._explicit_page
        pg = _try_get_page(self)
        if pg is not None:
            return pg
        ctrl = getattr(e, "control", None) if e is not None else None
        return _try_get_page(ctrl)

    def _usable_height(self, pg: ft.Page | None) -> float:
        raw_h = getattr(pg, "height", None) if pg is not None else None
        if not isinstance(raw_h, (int, float)) or raw_h <= 0:
            win = getattr(pg, "window", None) if pg is not None else None
            raw_h = getattr(win, "height", None) if win is not None else None
        page_h = _numeric_dim(raw_h, 700.0)
        avail = max(220.0, page_h - self._chrome_height)
        return max(160.0, avail - self._divider_size)

    def _safe_update(self, ctrl: ft.Control) -> None:
        if _try_get_page(ctrl) is not None:
            try:
                ctrl.update()
            except Exception:
                pass

    def set_ratio(self, new_ratio: float, *, notify: bool = True) -> None:
        clamped = max(self.min_ratio, min(self.max_ratio, float(new_ratio)))
        if abs(clamped - self.ratio) < 0.001:
            return
        self.ratio = clamped
        self._apply_flex()
        if notify and self._on_ratio_change is not None:
            self._on_ratio_change(self.ratio)
        self._safe_update(self)

    def reset_ratio(self) -> None:
        self.ratio = self.initial_ratio
        self._apply_flex()
        if self._on_ratio_change is not None:
            self._on_ratio_change(self.ratio)
        self._safe_update(self)

    def _on_enter(self, e) -> None:
        self._is_hovered = True
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_exit(self, e) -> None:
        self._is_hovered = False
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_double_tap(self, e=None) -> None:
        self.reset_ratio()

    def _on_drag_start(self, e: ft.DragStartEvent) -> None:
        self._is_dragging = True
        self._drag_start_y = float(e.global_position.y)
        self._drag_start_ratio = self.ratio
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_drag_update(self, e: ft.DragUpdateEvent) -> None:
        if not self._is_dragging:
            return
        usable = self._usable_height(self._resolve_page(e))
        dy = float(e.global_position.y) - self._drag_start_y
        self.set_ratio(self._drag_start_ratio + dy / usable)

    def _on_drag_end(self, e=None) -> None:
        self._is_dragging = False
        self._refresh_handle_style()
        self._safe_update(self._track)

    def _on_drag_cancel(self, e=None) -> None:
        self._on_drag_end(e)


def file_workspace(header, file_area, options, action, progress_bar, progress_text,
                   notices=None, options_width=360) -> ft.Column:
    """Shared layout for batch tools: files, options, progress and primary action."""
    file_area.expand = True
    compact_file_toolbar(file_area)
    _wrap_file_hints(file_area)
    _dock_file_actions(file_area)
    file_panel = workspace_panel(
        ft.Column(controls=[file_area, *(notices or [])], spacing=8, expand=True),
        expand=True,
    )
    for section in options:
        _simplify_option_groups(section)
        section.expand = None
        section.height = None
        if isinstance(section, ft.Container):
            section.border = None
            section.bgcolor = None
            section.padding = 0
            if isinstance(section.content, ft.Column):
                section.content.scroll = None
    options_panel = workspace_panel(
        ft.Column(controls=options, spacing=12,
                  horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        scroll=ft.ScrollMode.AUTO, width=min(options_width, 420),
    )
    opt_ratio = max(0.26, min(0.50, min(options_width, 420) / 940.0))
    progress_text.expand = True
    action.alignment = ft.Alignment.CENTER_RIGHT
    return ft.Column(controls=[
        header,
        ResizableSplitRow(
            file_panel,
            options_panel,
            initial_ratio=round(1.0 - opt_ratio, 3),
            min_ratio=0.36,
            max_ratio=0.76,
        ),
        progress_bar,
        ft.Row(controls=[progress_text, action], spacing=12,
               vertical_alignment=ft.CrossAxisAlignment.CENTER),
    ], expand=True, spacing=10)


def batch_file_workspace(header, file_area, file_list, options, action, status=None,
                         options_width=400) -> ft.Column:
    """Reuse the existing controls while keeping batch inputs and actions visible."""
    _wrap_file_hints(file_area)
    compact_file_toolbar(file_area)
    if isinstance(file_area, ft.Container):
        inner = file_area.content
        if isinstance(file_area, SurfaceContainer):
            file_area.expand = True
            file_area.padding = 12
            file_area.bgcolor = ft.Colors.SURFACE_CONTAINER_LOW
            file_area.border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
            file_panel_ctrl = file_area
        else:
            file_panel_ctrl = workspace_panel(inner, expand=True, padding=12)
    else:
        inner = file_area
        file_area.expand = True
        file_panel_ctrl = file_area
    if isinstance(inner, ft.Column):
        inner.expand = True
        for control in inner.controls:
            if isinstance(control, ft.Row):
                # A wrapping row cannot contain an expanding spacer: Flutter's
                # Wrap gives children unbounded horizontal constraints.
                control.controls = [
                    ft.Row([item], tight=True) if isinstance(item, ft.Checkbox) else item
                    for item in control.controls
                    if not (isinstance(item, ft.Container) and item.expand and item.content is None)
                ]
                control.wrap = True
                control.spacing = 8
            if isinstance(control, ft.Container) and control.content is file_list:
                control.height = None
                control.expand = True
                control.bgcolor = ft.Colors.TRANSPARENT
                control.border = None
    _dock_file_actions(file_panel_ctrl)
    for section in options:
        _simplify_option_groups(section)
        section.expand = None
        section.height = None
        if isinstance(section, ft.Container):
            section.border = None
            section.padding = 0
            section.bgcolor = None
            if isinstance(section.content, ft.Column):
                section.content.expand = None
                section.content.scroll = None
    options_panel = workspace_panel(
        ft.Column(controls=options, spacing=16,
                  horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        scroll=ft.ScrollMode.AUTO, width=min(options_width, 420),
    )
    opt_ratio = max(0.28, min(0.50, min(options_width, 420) / 940.0))
    if isinstance(action, ft.Container):
        action.alignment = ft.Alignment.CENTER_RIGHT
        action.margin = 0
        button = action.content
        if isinstance(button, ft.Button):
            button.height = None
            button.style = ft.ButtonStyle(
                color={ft.ControlState.DEFAULT: ft.Colors.ON_PRIMARY,
                       ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.ON_SURFACE)},
                bgcolor={ft.ControlState.DEFAULT: ft.Colors.PRIMARY,
                         ft.ControlState.DISABLED: ft.Colors.SURFACE_CONTAINER_HIGH},
                shape=ft.RoundedRectangleBorder(radius=8),
                padding=ft.Padding.symmetric(horizontal=16, vertical=10),
            )
            if isinstance(button.content, ft.Row):
                button.content.spacing = 8
                button.content.tight = True
                for item in button.content.controls:
                    if isinstance(item, ft.Icon): item.size = 18
                    if isinstance(item, ft.Text): item.size = 14
    controls = [
        header,
        ResizableSplitRow(
            file_panel_ctrl,
            options_panel,
            initial_ratio=round(1.0 - opt_ratio, 3),
            min_ratio=0.36,
            max_ratio=0.76,
        ),
    ]
    if status is not None:
        controls.append(status)
    controls.append(ft.Row(controls=[action], alignment=ft.MainAxisAlignment.END))
    return ft.Column(controls=controls, spacing=10, expand=True)


WORKSPACE_CONTROL_HEIGHT = 36


def workspace_menu_item(
    label: str,
    *,
    icon=None,
    shortcut: str = "",
    danger: bool = False,
    on_click=None,
) -> ft.PopupMenuItem:
    """Compact desktop-grade PopupMenuItem (30px row, 14px icon, 12px label, right-aligned shortcut)."""
    fg = ft.Colors.ERROR if danger else ft.Colors.ON_SURFACE
    icon_fg = ft.Colors.ERROR if danger else ft.Colors.ON_SURFACE_VARIANT
    row_items: list[ft.Control] = []
    if icon is not None:
        row_items.append(ft.Icon(icon, size=14, color=icon_fg))
    row_items.append(ft.Text(label, size=12, color=fg, no_wrap=True))
    if shortcut:
        row_items.append(ft.Container(width=10))
        row_items.append(
            ft.Text(
                shortcut,
                size=10.5,
                font_family=MONO_FONT_FAMILY,
                color=ft.Colors.ON_SURFACE_VARIANT,
                no_wrap=True,
            )
        )
    return ft.PopupMenuItem(
        content=ft.Row(
            row_items,
            spacing=7,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        height=30,
        padding=ft.Padding.symmetric(horizontal=10, vertical=0),
        on_click=on_click,
    )


def workspace_text_field(*args, **kwargs) -> ft.TextField:
    """Create a standard input whose single-line border box matches 36dp dropdowns and buttons."""
    is_multi = bool(kwargs.get("multiline"))
    if is_multi:
        # Columns otherwise let an editor shrink to TextField's intrinsic width.
        kwargs.setdefault("width", float("inf"))
        kwargs.setdefault("text_vertical_align", ft.VerticalAlignment.START)
        kwargs.setdefault("align_label_with_hint", True)
        if kwargs.get("expand"):
            kwargs.setdefault("fit_parent_size", True)
        if kwargs.get("fit_parent_size"):
            # Flutter TextField requires minLines/maxLines to be unset when expands=True.
            kwargs.pop("min_lines", None)
            kwargs.pop("max_lines", None)
    kwargs.setdefault("text_size", 13)
    if kwargs.get("hint_text") and "hint_style" not in kwargs:
        hint_sz = min(12.5, float(kwargs.get("text_size") or 13))
        kwargs["hint_style"] = ft.TextStyle(
            size=hint_sz,
            color=ft.Colors.with_opacity(0.6, ft.Colors.ON_SURFACE_VARIANT),
        )
    # Promote inline suffix IconButtons (e.g. copy action on read-only fields) to always-visible suffix_icon
    if isinstance(kwargs.get("suffix"), ft.IconButton) and "suffix_icon" not in kwargs:
        btn: ft.IconButton = kwargs.pop("suffix")
        if btn.icon_size is None:
            btn.icon_size = 16
        if btn.style is None:
            btn.style = ft.ButtonStyle(padding=4, visual_density=ft.VisualDensity.COMPACT)
        kwargs["suffix_icon"] = btn
    if not any(key in kwargs for key in ("border", "border_color", "border_radius")):
        kwargs["border"] = input_borders()
        kwargs.setdefault("filled", True)
        kwargs.setdefault("fill_color", ft.Colors.SURFACE_CONTAINER_HIGH)
        kwargs.setdefault("hover_color", ft.Colors.SURFACE_CONTAINER_HIGHEST)

    _raw_border = kwargs.get("border")
    _is_borderless = (
        _raw_border == "none"
        or getattr(_raw_border, "value", None) == "none"
        or type(_raw_border).__name__ == "NoInputBorder"
    )
    if not _is_borderless and kwargs.get("height") is None and not is_multi:
        kwargs.setdefault("dense", True)
        kwargs.setdefault(
            "prefix_icon_size_constraints",
            ft.BoxConstraints(
                min_width=36,
                min_height=WORKSPACE_CONTROL_HEIGHT,
                max_height=WORKSPACE_CONTROL_HEIGHT,
            ),
        )
        kwargs.setdefault(
            "suffix_icon_size_constraints",
            ft.BoxConstraints(
                min_width=36,
                min_height=WORKSPACE_CONTROL_HEIGHT,
                max_height=WORKSPACE_CONTROL_HEIGHT,
            ),
        )
        if kwargs.get("label"):
            raw_w = kwargs.get("width")
            if isinstance(raw_w, (int, float)) and 0 < raw_w < 1000:
                lbl_units = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(kwargs["label"]))
                icon_pad = (
                    (36 if (kwargs.get("can_reveal_password") or kwargs.get("suffix_icon")) else 0)
                    + (34 if kwargs.get("prefix_icon") else 0)
                )
                min_single_line_w = int(lbl_units * 6.8 + 26 + icon_pad)
                if raw_w < min_single_line_w:
                    kwargs["width"] = min_single_line_w
            kwargs.setdefault("label_style", ft.TextStyle(size=13, color=ft.Colors.ON_SURFACE_VARIANT))
            kwargs.setdefault("content_padding", ft.Padding.symmetric(horizontal=12, vertical=13))
        else:
            if not kwargs.get("error_text") and not kwargs.get("helper_text"):
                kwargs.setdefault(
                    "size_constraints",
                    ft.BoxConstraints(
                        min_height=WORKSPACE_CONTROL_HEIGHT,
                        max_height=WORKSPACE_CONTROL_HEIGHT,
                    ),
                )
            kwargs.setdefault("content_padding", ft.Padding.symmetric(horizontal=12, vertical=13))
    return SurfaceTextField(*args, **kwargs)


class _SwitchChangeEvent:
    """与 ft.ControlEvent 字段兼容的轻量开关变更事件对象。"""

    def __init__(self, control: "WorkspaceSwitch", page=None) -> None:
        self.control = control
        self.page = page
        self.name = "change"
        self.data = "true" if control.value else "false"
        self.target = getattr(control, "_i", None)


class WorkspaceSwitch(ft.Container):
    """精致桌面级紧凑开关（34×20 轨道 + 1px 等宽内缩边框 + 14×14 同心圆点），与 ft.Switch API 完全兼容。"""

    _TRACK_W = 34
    _TRACK_H = 20
    _BORDER_W = 1
    _INNER_W = _TRACK_W - 2 * _BORDER_W  # 32
    _INNER_H = _TRACK_H - 2 * _BORDER_W  # 18
    _THUMB_SIZE = 14
    _THUMB_PAD = (_INNER_H - _THUMB_SIZE) // 2  # 2 (上下左右内边距均为精确整数 2px，圆心与两侧半圆完全同心)

    def __init__(
        self,
        label: str | None = None,
        value: bool = False,
        on_change=None,
        disabled: bool = False,
        tooltip: str | None = None,
        label_position=None,
        label_text_style: ft.TextStyle | None = None,
        height: int | float | None = 32,
        width: int | float | None = None,
        visible: bool = True,
        col=None,
        expand=None,
        data=None,
        key=None,
        margin=None,
        padding=None,
        **_ignored,
    ) -> None:
        self._value = bool(value)
        self._label = label
        self._on_change = on_change
        self._label_position = label_position
        self._label_text_style = label_text_style

        self._thumb = ft.Container(
            width=self._THUMB_SIZE,
            height=self._THUMB_SIZE,
            border_radius=self._THUMB_SIZE / 2,
            top=self._THUMB_PAD,
            left=self._thumb_left(self._value),
            animate_position=ft.Animation(150, ft.AnimationCurve.EASE_OUT),
        )
        self._track = ft.Container(
            width=self._TRACK_W,
            height=self._TRACK_H,
            border_radius=self._TRACK_H / 2,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            animate=ft.Animation(150, ft.AnimationCurve.EASE_OUT),
            content=ft.Stack([self._thumb], width=self._INNER_W, height=self._INNER_H),
        )
        txt_size = (label_text_style.size if label_text_style and label_text_style.size else 12.5)
        txt_weight = (label_text_style.weight if label_text_style else None)
        txt_color = (label_text_style.color if label_text_style and label_text_style.color else ft.Colors.ON_SURFACE)
        self._label_ctrl = ft.Text(
            label or "",
            size=txt_size,
            weight=txt_weight,
            color=txt_color,
            visible=bool(label),
            no_wrap=False,
        )

        is_left = (label_position == ft.LabelPosition.LEFT) if hasattr(ft, "LabelPosition") else False
        row_controls = [self._label_ctrl, self._track] if is_left else [self._track, self._label_ctrl]
        self._row = ft.Row(
            controls=row_controls,
            spacing=8,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        super().__init__(
            content=self._row,
            height=height,
            width=width,
            visible=visible,
            disabled=disabled,
            tooltip=tooltip,
            col=col,
            expand=expand,
            data=data,
            key=key,
            margin=margin,
            padding=padding if padding is not None else ft.Padding.symmetric(horizontal=2, vertical=0),
            on_click=self._handle_click,
        )
        self._sync_visual()

    @classmethod
    def _thumb_left(cls, on: bool) -> float:
        return float(cls._INNER_W - cls._THUMB_SIZE - cls._THUMB_PAD if on else cls._THUMB_PAD)

    def _sync_visual(self) -> None:
        on = self._value
        self._thumb.left = self._thumb_left(on)
        if on:
            self._track.bgcolor = ft.Colors.PRIMARY
            self._track.border = ft.Border.all(self._BORDER_W, ft.Colors.PRIMARY)
            self._thumb.bgcolor = ft.Colors.ON_PRIMARY
        else:
            self._track.bgcolor = ft.Colors.SURFACE_CONTAINER_HIGHEST
            self._track.border = ft.Border.all(self._BORDER_W, ft.Colors.OUTLINE)
            self._thumb.bgcolor = ft.Colors.ON_SURFACE_VARIANT
        self.opacity = 0.45 if self.disabled else 1.0

    @property
    def value(self) -> bool:
        return self._value

    @value.setter
    def value(self, val: bool) -> None:
        self._value = bool(val)
        self._sync_visual()

    @property
    def label(self) -> str | None:
        return self._label

    @label.setter
    def label(self, text: str | None) -> None:
        self._label = text
        self._label_ctrl.value = text or ""
        self._label_ctrl.visible = bool(text)

    @property
    def on_change(self):
        return self._on_change

    @on_change.setter
    def on_change(self, handler) -> None:
        self._on_change = handler

    def before_update(self) -> None:
        self._sync_visual()
        super().before_update()

    def _handle_click(self, e=None) -> None:
        if self.disabled:
            return
        self._value = not self._value
        self._sync_visual()
        try:
            self.update()
        except Exception:
            pass
        if callable(self._on_change):
            page = getattr(e, "page", None) if e is not None else None
            if page is None:
                try:
                    page = self.page
                except Exception:
                    page = None
            self._on_change(_SwitchChangeEvent(self, page=page))


def workspace_switch(*args, **kwargs) -> WorkspaceSwitch:
    """精致桌面级紧凑开关（34×20 轨道 + 无缩放清晰文字，告别臃肿 Material 3 大药丸）。"""
    return WorkspaceSwitch(*args, **kwargs)


def workspace_dropdown(*args, **kwargs) -> ft.Dropdown:
    """Create a theme-aware selector with unified 36dp desktop height, auto-fit box width, and compact menu rows."""
    if not any(key in kwargs for key in ("border", "border_color", "border_radius")):
        kwargs["border"] = input_borders()
        kwargs.setdefault("filled", True)
        kwargs.setdefault("fill_color", ft.Colors.SURFACE_CONTAINER_HIGH)
    kwargs.setdefault("text_size", 13)
    kwargs.setdefault("text_style", ft.TextStyle(size=13, color=ft.Colors.ON_SURFACE))
    kwargs.setdefault("dense", True)
    if kwargs.get("label"):
        kwargs.setdefault("label_style", ft.TextStyle(size=12.5, color=ft.Colors.ON_SURFACE_VARIANT))
    kwargs.setdefault("content_padding", ft.Padding.only(left=12, right=4, top=6, bottom=6))
    kwargs.setdefault("trailing_icon", ft.Icon(ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED, size=18))
    kwargs.setdefault("selected_trailing_icon", ft.Icon(ft.Icons.KEYBOARD_ARROW_UP_ROUNDED, size=18))
    kwargs.setdefault("menu_style", ft.MenuStyle(
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        shape=ft.RoundedRectangleBorder(radius=8),
        side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT),
        elevation=6,
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
        visual_density=ft.VisualDensity.COMPACT,
    ))
    return SurfaceDropdown(*args, **kwargs)


def empty_state_box(
    icon,
    title: str,
    hint: str = "",
    *,
    on_click=None,
    button_label: str = "",
    button_icon=None,
    data=None,
    expand: bool = True,
) -> ft.Container:
    """Centered empty-state placeholder matching MTools native workspace style."""
    items: list[ft.Control] = [
        ft.Container(
            content=ft.Icon(icon, size=24, color=ft.Colors.PRIMARY),
            width=48,
            height=48,
            border_radius=24,
            bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.PRIMARY),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.20, ft.Colors.PRIMARY)),
            alignment=ft.Alignment.CENTER,
        ),
        ft.Text(
            title,
            size=13.5,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.ON_SURFACE,
            text_align=ft.TextAlign.CENTER,
        ),
    ]
    if hint:
        items.append(
            ft.Text(
                hint,
                size=12,
                color=ft.Colors.ON_SURFACE_VARIANT,
                text_align=ft.TextAlign.CENTER,
            )
        )
    if button_label and on_click is not None:
        items.append(
            ft.FilledTonalButton(
                button_label,
                icon=button_icon or ft.Icons.ADD,
                on_click=on_click,
            )
        )
    return ft.Container(
        content=ft.Column(
            items,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
        ),
        expand=expand,
        width=float("inf") if expand else None,
        alignment=ft.Alignment.CENTER,
        padding=16,
        border_radius=8,
        on_click=on_click if not button_label else None,
        ink=bool(on_click and not button_label),
        data=data,
    )


class WorkspacePreviewPanel(SurfaceContainer):
    """Consistent preview surface with header, centered empty placeholder, and responsive image canvas."""

    def __init__(
        self,
        title: str,
        *,
        empty_icon=ft.Icons.IMAGE_OUTLINED,
        empty_title: str = "暂无预览",
        empty_hint: str = "处理完成后将在此显示预览图",
        expand: int | bool = 1,
        width: int | None = None,
        visible: bool = True,
    ) -> None:
        self._title_text = ft.Text(title, size=12, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT)
        self._meta_text = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self._preview_title = title
        self.preview_image = ft.Image(src="", fit=ft.BoxFit.CONTAIN, visible=False)
        self._zoom_btn = ft.IconButton(
            icon=ft.Icons.ZOOM_IN_ROUNDED,
            icon_size=16,
            width=26,
            height=26,
            padding=0,
            tooltip="全屏查看大图（支持缩放与旋转）",
            visible=False,
            on_click=self._on_open_preview,
        )
        self._canvas = image_canvas(self.preview_image, preview_title=title)
        self._canvas.visible = False
        self._empty = empty_state_box(empty_icon, empty_title, empty_hint, expand=True)
        super().__init__(
            surface_role="panel",
            content=ft.Column(
                controls=[
                    ft.Row(
                        [self._title_text, ft.Container(expand=True), self._meta_text, self._zoom_btn],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._empty,
                    self._canvas,
                ],
                expand=True,
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=9,
            padding=9,
            expand=expand,
            width=width,
            visible=visible,
        )

    def _on_open_preview(self, e: ft.ControlEvent) -> None:
        src = getattr(self.preview_image, "src", None)
        if not src or not self.preview_image.visible:
            return
        page = getattr(e, "page", None) or getattr(self, "page", None)
        if page is None:
            return
        from components.media_previewer import open_image_preview
        open_image_preview(page, src, title=self._preview_title, subtitle=self._meta_text.value or "")

    def set_image(self, src, meta: str = "") -> None:
        self.preview_image.src = src
        self.preview_image.visible = True
        self._canvas.visible = True
        self._zoom_btn.visible = True
        self._empty.visible = False
        self._meta_text.value = meta

    def clear(self, meta: str = "") -> None:
        self.preview_image.visible = False
        self._canvas.visible = False
        self._zoom_btn.visible = False
        self._empty.visible = True
        self._meta_text.value = meta


def metric_card(
    label: str,
    value: str,
    subtitle: str = "",
    *,
    accent_color=None,
    min_width: int = 116,
) -> ft.Container:
    """Compact KPI metric tile for structured tool outputs."""
    cols: list[ft.Control] = [
        ft.Text(label, size=10, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
        ft.Text(
            str(value),
            size=15,
            weight=ft.FontWeight.W_600,
            color=accent_color or ft.Colors.ON_SURFACE,
            selectable=True,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        ),
    ]
    if subtitle:
        cols.append(ft.Text(subtitle, size=10, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS))
    return SurfaceContainer(
        surface_role="card",
        content=ft.Column(cols, spacing=1, tight=True),
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        width=min_width,
    )


def status_pill(text: str, *, tone: str = "neutral") -> ft.Container:
    """Small status pill badge (ok / success / warn / error / info / neutral)."""
    palette = {
        "ok": (ft.Colors.with_opacity(0.16, ft.Colors.GREEN), ft.Colors.GREEN_900),
        "success": (ft.Colors.with_opacity(0.16, ft.Colors.GREEN), ft.Colors.GREEN_900),
        "warn": (ft.Colors.with_opacity(0.18, ft.Colors.AMBER), ft.Colors.AMBER_900),
        "error": (ft.Colors.with_opacity(0.16, ft.Colors.ERROR), ft.Colors.ERROR),
        "info": (ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER),
        "neutral": (ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT),
    }
    bg, fg = palette.get(tone, palette["neutral"])
    return ft.Container(
        content=ft.Text(text, size=11, weight=ft.FontWeight.W_600, color=fg, no_wrap=True),
        bgcolor=bg,
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
    )


def kv_row(
    label: str,
    value: str,
    *,
    label_width: int = 112,
    mono: bool = True,
    on_copy=None,
) -> ft.Container:
    """Clean single key-value row with optional copy button."""
    row_items: list[ft.Control] = [
        ft.Container(
            ft.Text(label, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            width=label_width,
        ),
        ft.Text(
            str(value),
            size=12,
            font_family=MONO_FONT_FAMILY if mono else None,
            selectable=True,
            expand=True,
        ),
    ]
    if on_copy is not None:
        row_items.append(
            ft.IconButton(
                icon=ft.Icons.COPY,
                icon_size=14,
                width=26,
                height=26,
                padding=0,
                tooltip=f"复制 {label}",
                on_click=on_copy,
            )
        )
    return ft.Container(
        content=ft.Row(row_items, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
        border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))),
    )


def progress_bar_row(
    label: str,
    value_text: str,
    ratio: float,
    *,
    subtitle: str = "",
    color=None,
) -> ft.Container:
    """Labeled horizontal progress bar row for disk/code/latency breakdown."""
    pct = max(0.0, min(1.0, float(ratio)))
    return ft.Container(
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(label, size=12, weight=ft.FontWeight.W_500, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(value_text, size=12, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=8,
                ),
                ft.ProgressBar(value=pct, height=6, border_radius=3, color=color or ft.Colors.PRIMARY, bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST),
                *([ft.Text(subtitle, size=10, color=ft.Colors.ON_SURFACE_VARIANT)] if subtitle else []),
            ],
            spacing=3,
            tight=True,
        ),
        padding=ft.Padding.symmetric(horizontal=4, vertical=4),
    )


_STRUCTURED_KEY_LABELS: dict[str, str] = {
    "output_path": "输出文件",
    "output_dir": "输出目录",
    "path": "路径",
    "source": "源文件",
    "src": "源文件",
    "dst": "目标路径",
    "original_bytes": "原始大小",
    "encrypted_bytes": "加密后大小",
    "decrypted_bytes": "还原后大小",
    "size_bytes": "文件大小",
    "total_uncompressed_bytes": "原始总大小",
    "total_size": "总大小",
    "count": "数量",
    "packed_count": "打包文件数",
    "entry_count": "条目数",
    "total_entries": "总条目数",
    "fixed_entries": "修复乱码数",
    "garbled_count": "修复编码项",
    "detected_encoding": "识别编码",
    "width": "宽度",
    "height": "高度",
    "psnr": "PSNR (dB)",
    "mae": "平均像素误差",
    "diff_ratio": "差异像素占比",
    "watermark": "提取内容",
    "text": "文本内容",
    "mode": "模式",
    "format": "格式",
    "kind": "类型",
    "duration": "时长",
    "rows": "行数",
    "row_count": "行数",
    "col_count": "列数",
    "matches": "命中项",
    "match_count": "命中总数",
    "replaced_files": "已修改文件数",
    "replaced_count": "替换总处数",
}

_BYTE_SIZE_KEYS = {
    "original_bytes",
    "encrypted_bytes",
    "decrypted_bytes",
    "size_bytes",
    "total_uncompressed_bytes",
    "total_size",
}


def _human_bytes(num: int | float) -> str:
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(val) < 1024.0 or unit == "GB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


async def _copy_to_clipboard_with_snack(page: ft.Page | None, text: str, label: str = "已复制到剪贴板") -> None:
    if not text:
        return
    await ft.Clipboard().set(text)
    if page is not None:
        try:
            page.show_dialog(ft.SnackBar(ft.Text(label), duration=1600))
        except Exception:
            pass


def result_list_tile(
    title: str,
    *,
    index: int | None = None,
    subtitle: str = "",
    meta: str = "",
    badge: str = "",
    badge_tone: str = "neutral",
    leading: ft.Control | None = None,
    copy_value: str | None = None,
    reveal_path: str | Path | None = None,
    on_click=None,
    trailing: list[ft.Control] | None = None,
    mono: bool = True,
) -> ft.Control:
    """高密度单行桌面级列表条目（支持序号、状态徽章、一键复制与打开所在目录）。"""
    row_controls: list[ft.Control] = []
    if leading is not None:
        row_controls.append(leading)
    elif index is not None:
        row_controls.append(
            ft.Container(
                content=ft.Text(f"#{index}", size=10.5, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_600),
                bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                border_radius=5,
                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
            )
        )

    if subtitle:
        main_col: ft.Control = ft.Column(
            [
                ft.Text(
                    title,
                    size=12,
                    font_family=MONO_FONT_FAMILY if mono else None,
                    selectable=on_click is None,
                    max_lines=2,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.Text(subtitle, size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
            ],
            spacing=1,
            tight=True,
            expand=True,
        )
    else:
        main_col = ft.Text(
            title,
            size=12,
            font_family=MONO_FONT_FAMILY if mono else None,
            selectable=on_click is None,
            expand=True,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
    row_controls.append(main_col)

    if meta:
        row_controls.append(
            ft.Text(meta, size=11, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT, no_wrap=True)
        )
    if badge:
        row_controls.append(status_pill(badge, tone=badge_tone))
    if trailing:
        row_controls.extend(trailing)

    if reveal_path is not None:
        def _do_reveal(_e, p=reveal_path):
            from utils.file_utils import reveal_in_file_manager
            reveal_in_file_manager(p)

        row_controls.append(
            ft.IconButton(
                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                icon_size=14,
                width=26,
                height=26,
                padding=0,
                tooltip="在文件管理器中定位",
                on_click=_do_reveal,
            )
        )

    if copy_value is not None:
        def _do_copy(e, val=copy_value):
            pg = getattr(e, "page", None) or _try_get_page(e.control)
            if pg is not None and hasattr(pg, "run_task"):
                pg.run_task(_copy_to_clipboard_with_snack, pg, val)

        row_controls.append(
            ft.IconButton(
                icon=ft.Icons.CONTENT_COPY_OUTLINED,
                icon_size=14,
                width=26,
                height=26,
                padding=0,
                tooltip="复制",
                on_click=_do_copy,
            )
        )

    return SurfaceContainer(
        surface_role="card",
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=7,
        padding=ft.Padding.symmetric(horizontal=9, vertical=5),
        ink=on_click is not None,
        on_click=on_click,
        content=ft.Row(row_controls, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
    )


class StructuredResultPanel(SurfaceContainer):
    """Structured Material 3 output panel (KPI cards + badges + list tiles + KV rows + copy/open header actions)."""

    def __init__(
        self,
        title: str = "处理结果",
        *,
        empty_icon=ft.Icons.ANALYTICS_OUTLINED,
        empty_title: str = "暂无结果",
        empty_hint: str = "",
        expand: int | bool = 1,
        width: int | None = None,
        visible: bool = True,
    ) -> None:
        self._title_text = ft.Text(title, size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT)
        self._badge_slot = ft.Container(visible=False)
        self._subtitle_text = ft.Text("", size=11, color=ft.Colors.ON_SURFACE_VARIANT)
        self._output_path: Optional[Path] = None
        self._open_dir_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            icon_size=15,
            width=26,
            height=26,
            padding=0,
            tooltip="打开所在目录",
            visible=False,
            on_click=self._on_open_output_dir,
        )
        self._copy_btn = ft.IconButton(
            icon=ft.Icons.CONTENT_COPY_OUTLINED,
            icon_size=14,
            width=26,
            height=26,
            padding=0,
            tooltip="复制结果",
            visible=False,
            on_click=self._on_copy_raw,
        )
        self._body_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._empty = empty_state_box(empty_icon, empty_title, empty_hint, expand=True)
        self._empty.visible = True
        self._body_col.visible = False
        self.raw_text: str = ""
        super().__init__(
            surface_role="panel",
            content=ft.Column(
                controls=[
                    ft.Row(
                        [
                            self._title_text,
                            self._badge_slot,
                            ft.Container(expand=True),
                            self._subtitle_text,
                            self._open_dir_btn,
                            self._copy_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self._empty,
                    self._body_col,
                ],
                expand=True,
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=9,
            padding=9,
            expand=expand,
            width=width,
            visible=visible,
        )

    def _on_open_output_dir(self, _e=None) -> None:
        if self._output_path is not None:
            from utils.file_utils import reveal_in_file_manager
            reveal_in_file_manager(self._output_path)

    @property
    def value(self) -> str:
        return self.raw_text

    def _on_copy_raw(self, e) -> None:
        if not self.raw_text:
            return
        pg = getattr(e, "page", None) or _try_get_page(self)
        if pg is not None and hasattr(pg, "run_task"):
            pg.run_task(_copy_to_clipboard_with_snack, pg, self.raw_text)

    def _sync_header_actions(self, *, badge: str = "", badge_tone: str = "ok", output_path: str | Path | None = None) -> None:
        if badge:
            self._badge_slot.content = status_pill(badge, tone=badge_tone)
            self._badge_slot.visible = True
        else:
            self._badge_slot.visible = False
        self._output_path = Path(output_path) if output_path else None
        self._open_dir_btn.visible = self._output_path is not None
        self._copy_btn.visible = bool(self.raw_text)

    def set_empty(self, subtitle: str = "") -> None:
        self.raw_text = ""
        self._subtitle_text.value = subtitle
        self._sync_header_actions()
        self._body_col.controls.clear()
        self._body_col.visible = False
        self._empty.visible = True

    def set_message(self, message: str, *, tone: str = "info") -> None:
        self.raw_text = message
        self._subtitle_text.value = ""
        self._sync_header_actions()
        self._body_col.controls = [
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.ERROR_OUTLINE if tone == "error" else ft.Icons.INFO_OUTLINE,
                            size=17,
                            color=ft.Colors.ERROR if tone == "error" else ft.Colors.PRIMARY,
                        ),
                        ft.Text(message, size=12.5, expand=True, selectable=True),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.ERROR if tone == "error" else ft.Colors.PRIMARY),
                border_radius=7,
                padding=9,
            )
        ]
        self._empty.visible = False
        self._body_col.visible = True

    def set_sections(
        self,
        controls: list[ft.Control],
        *,
        raw_text: str = "",
        subtitle: str = "",
        badge: str = "",
        badge_tone: str = "ok",
        output_path: str | Path | None = None,
    ) -> None:
        self.raw_text = raw_text
        self._subtitle_text.value = subtitle
        self._sync_header_actions(badge=badge, badge_tone=badge_tone, output_path=output_path)
        self._body_col.controls = controls
        self._empty.visible = False
        self._body_col.visible = True

    def set_dict_result(
        self,
        data: dict[str, Any],
        *,
        badge: str = "已完成",
        tone: str = "ok",
        label_map: dict[str, str] | None = None,
        output_path: str | Path | None = None,
        extra_sections: list[ft.Control] | None = None,
    ) -> None:
        """将字典结果自动渲染为中文键值表 + 交互式文件/条目列表（告别英文 key 与 JSON 裸文本）。"""
        eff_output = output_path or data.get("output_path") or data.get("output_dir")
        kv_controls: list[ft.Control] = []
        list_sections: list[ft.Control] = []
        merged_labels = {**_STRUCTURED_KEY_LABELS, **(label_map or {})}

        for k, v in data.items():
            lbl = merged_labels.get(str(k), str(k))
            if isinstance(v, list):
                if not v:
                    continue
                list_sections.append(
                    ft.Text(f"{lbl} ({len(v)})", size=11.5, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT)
                )
                tiles: list[ft.Control] = []
                for idx, item in enumerate(v[:150], 1):
                    if isinstance(item, dict):
                        t_main = str(item.get("name") or item.get("path") or item.get("text") or json.dumps(item, ensure_ascii=False))
                        t_sub = str(item.get("detail") or item.get("subtitle") or "")
                        t_meta = _human_bytes(item["size"]) if isinstance(item.get("size"), (int, float)) else ""
                        tiles.append(result_list_tile(t_main, index=idx, subtitle=t_sub, meta=t_meta, copy_value=t_main))
                    else:
                        s_val = str(item)
                        is_p = ("/" in s_val or "\\" in s_val) and len(s_val) < 512 and Path(s_val).exists()
                        tiles.append(
                            result_list_tile(
                                s_val,
                                index=idx,
                                copy_value=s_val,
                                reveal_path=s_val if is_p else None,
                            )
                        )
                list_sections.append(ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
            elif isinstance(v, dict):
                sub_str = "  ·  ".join(f"{merged_labels.get(str(sk), str(sk))}: {sv}" for sk, sv in v.items())
                kv_controls.append(kv_row(lbl, sub_str))
            else:
                if str(k) in _BYTE_SIZE_KEYS and isinstance(v, (int, float)):
                    disp = f"{_human_bytes(v)} ({int(v):,} B)"
                elif isinstance(v, float):
                    disp = f"{v:.4f}" if abs(v) < 10 else f"{v:.2f}"
                else:
                    disp = str(v)
                kv_controls.append(kv_row(lbl, disp))

        sections: list[ft.Control] = []
        if kv_controls:
            sections.append(ft.Column(kv_controls, spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
        sections.extend(list_sections)
        if extra_sections:
            sections.extend(extra_sections)
        self.set_sections(
            sections,
            raw_text=json.dumps(data, ensure_ascii=False, indent=2),
            badge=badge,
            badge_tone=tone,
            output_path=eff_output,
        )


class _RadioSameDirProxy:
    """保持 OutputDirBar.same_dir_switch.value 读写向后兼容的轻量代理。"""

    def __init__(self, owner: Any) -> None:
        self._owner = owner

    @property
    def value(self) -> bool:
        return self._owner.mode == "same"

    @value.setter
    def value(self, flag: bool) -> None:
        self._owner.set_mode("same" if flag else "custom", mark_interacted=True)


class OutputDirBar(ft.Row):
    """统一的横向输出选项栏（显式提供「保存到原目录 / 自定义输出目录」单选、路径输入、浏览与打开目录）。"""

    def __init__(
        self,
        page: ft.Page | None,
        config_service: Any = None,
        *,
        subdir: str = "",
        label: str = "输出目录",
        allow_same_as_source: bool = True,
        default_same_as_source: bool = True,
    ) -> None:
        self._page = page
        self.config_service = config_service
        base = (
            Path(config_service.get_output_dir())
            if (config_service and hasattr(config_service, "get_output_dir"))
            else (Path.cwd() / "output")
        )
        self._default_dir = (base / subdir) if subdir else base
        self._initial_path_value = str(self._default_dir)
        self._last_output: Optional[Path] = None
        self._allow_same = bool(allow_same_as_source)
        self._radio_interacted: bool = False

        init_same = bool(allow_same_as_source and default_same_as_source)
        self.mode_radio: Optional[ft.RadioGroup] = None
        self.same_dir_switch: Optional[_RadioSameDirProxy] = None

        self.path_input = workspace_text_field(
            label=label,
            value=self._initial_path_value,
            expand=True,
            dense=True,
            disabled=init_same,
        )
        self.browse_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            icon_size=17,
            tooltip="选择输出目录",
            disabled=init_same,
            on_click=self._on_browse,
        )
        self.open_btn = ft.IconButton(
            icon=ft.Icons.LAUNCH_ROUNDED,
            icon_size=16,
            tooltip="打开输出目录",
            on_click=self._on_open_dir,
        )

        controls: list[ft.Control] = []
        if self._allow_same:
            self.mode_radio = ft.RadioGroup(
                value="same" if init_same else "custom",
                on_change=self._on_mode_change,
                content=ft.Row(
                    controls=[
                        ft.Radio(value="same", label="保存到原目录"),
                        ft.Radio(value="custom", label="自定义输出目录"),
                    ],
                    spacing=6,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            self.same_dir_switch = _RadioSameDirProxy(self)
            controls.extend(
                [
                    ft.Text("输出选项:", size=12.5, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE_VARIANT),
                    self.mode_radio,
                ]
            )

        controls.extend([self.path_input, self.browse_btn, self.open_btn])
        super().__init__(
            controls=controls,
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    @property
    def mode(self) -> str:
        if self.mode_radio is not None:
            return str(self.mode_radio.value or "same")
        return "custom"

    def set_mode(self, new_mode: str, *, mark_interacted: bool = True) -> None:
        if self.mode_radio is not None:
            self.mode_radio.value = "same" if new_mode == "same" else "custom"
        if mark_interacted:
            self._radio_interacted = True
        use_same = self.mode == "same"
        self.path_input.disabled = use_same
        self.browse_btn.disabled = use_same

    def _on_mode_change(self, _e=None) -> None:
        self._radio_interacted = True
        use_same = self.mode == "same"
        self.path_input.disabled = use_same
        self.browse_btn.disabled = use_same
        try:
            self.update()
        except Exception:
            pass

    async def _on_browse(self, _e=None) -> None:
        if self._page is None:
            return
        from utils.file_utils import get_directory_path

        chosen = await get_directory_path(self._page, dialog_title="选择输出目录")
        if chosen:
            self.path_input.value = chosen
            self.set_mode("custom", mark_interacted=True)
            try:
                self.update()
            except Exception:
                pass

    def _on_open_dir(self, _e=None) -> None:
        from utils.file_utils import reveal_in_file_manager

        target = self._last_output if (self._last_output and self._last_output.exists()) else self.resolve_dir()
        if target.suffix == "" and not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        reveal_in_file_manager(target)

    def set_last_output(self, path: str | Path | None) -> None:
        self._last_output = Path(path) if path else None

    def resolve_dir(self, source_path: str | Path | None = None) -> Path:
        raw = (self.path_input.value or "").strip()
        programmatic_custom = (not self._radio_interacted) and bool(raw) and raw != self._initial_path_value
        if self.mode == "same" and source_path is not None and not programmatic_custom:
            sp = Path(source_path).expanduser().resolve()
            out = sp if sp.is_dir() else sp.parent
        else:
            out = Path(raw).expanduser() if raw else self._default_dir
        out.mkdir(parents=True, exist_ok=True)
        return out


class OutputOptionsPanel(ft.Column):
    """统一的纵向输出选项面板（适用于右侧参数栏，样式与「图片格式转换」完全一致）。"""

    def __init__(
        self,
        page: ft.Page | None,
        config_service: Any = None,
        *,
        default_dir: str | Path | None = None,
        subdir: str = "",
        title: str = "输出选项:",
        label: str = "输出目录",
        allow_same_as_source: bool = True,
        allow_overwrite: bool = False,
        default_mode: str = "same",
        same_label: str = "保存到原目录",
        overwrite_label: str = "覆盖原文件",
        custom_label: str = "自定义输出目录",
    ) -> None:
        self._page = page
        self.config_service = config_service
        if default_dir is not None:
            self._default_dir = Path(default_dir)
        else:
            base = (
                Path(config_service.get_output_dir())
                if (config_service and hasattr(config_service, "get_output_dir"))
                else (Path.cwd() / "output")
            )
            self._default_dir = (base / subdir) if subdir else base

        self._initial_path_value = str(self._default_dir)
        self._last_output: Optional[Path] = None
        self._radio_interacted: bool = False

        valid_modes: list[str] = []
        radio_items: list[ft.Control] = []
        if allow_same_as_source:
            valid_modes.append("same")
            radio_items.append(ft.Radio(value="same", label=same_label))
        if allow_overwrite:
            valid_modes.append("overwrite")
            radio_items.append(ft.Radio(value="overwrite", label=overwrite_label))
        valid_modes.append("custom")
        radio_items.append(ft.Radio(value="custom", label=custom_label))

        init_mode = default_mode if default_mode in valid_modes else valid_modes[0]
        is_custom = init_mode == "custom"

        self.mode_radio = ft.RadioGroup(
            value=init_mode,
            on_change=self._on_mode_change,
            content=ft.Column(controls=radio_items, spacing=2, tight=True),
        )
        self.path_input = workspace_text_field(
            label=label,
            value=self._initial_path_value,
            expand=True,
            dense=True,
            disabled=not is_custom,
        )
        self.browse_btn = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            icon_size=18,
            tooltip="选择输出目录",
            disabled=not is_custom,
            on_click=self._on_browse,
        )
        self.open_btn = ft.IconButton(
            icon=ft.Icons.LAUNCH_ROUNDED,
            icon_size=17,
            tooltip="打开输出目录",
            on_click=self._on_open_dir,
        )

        controls: list[ft.Control] = []
        if title:
            controls.append(ft.Text(title, size=13, weight=ft.FontWeight.W_500))
        if len(radio_items) > 1:
            controls.append(self.mode_radio)
        controls.append(
            ft.Row(
                controls=[self.path_input, self.browse_btn, self.open_btn],
                spacing=2,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
        super().__init__(
            controls=controls,
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    @property
    def mode(self) -> str:
        return str(self.mode_radio.value or "custom")

    @property
    def is_overwrite(self) -> bool:
        return self.mode == "overwrite"

    @property
    def is_same_dir(self) -> bool:
        raw = (self.path_input.value or "").strip()
        programmatic_custom = (not self._radio_interacted) and bool(raw) and raw != self._initial_path_value
        return self.mode == "same" and not programmatic_custom

    def set_mode(self, new_mode: str, *, mark_interacted: bool = True) -> None:
        self.mode_radio.value = new_mode
        if mark_interacted:
            self._radio_interacted = True
        is_custom = self.mode == "custom"
        self.path_input.disabled = not is_custom
        self.browse_btn.disabled = not is_custom

    def _on_mode_change(self, _e=None) -> None:
        self._radio_interacted = True
        is_custom = self.mode == "custom"
        self.path_input.disabled = not is_custom
        self.browse_btn.disabled = not is_custom
        try:
            self.update()
        except Exception:
            pass

    async def _on_browse(self, _e=None) -> None:
        if self._page is None:
            return
        from utils.file_utils import get_directory_path

        chosen = await get_directory_path(self._page, dialog_title="选择输出目录")
        if chosen:
            self.path_input.value = chosen
            self.set_mode("custom", mark_interacted=True)
            try:
                self.update()
            except Exception:
                pass

    def _on_open_dir(self, _e=None) -> None:
        from utils.file_utils import reveal_in_file_manager

        target = self._last_output if (self._last_output and self._last_output.exists()) else self.resolve_dir()
        if target.suffix == "" and not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        reveal_in_file_manager(target)

    def set_last_output(self, path: str | Path | None) -> None:
        self._last_output = Path(path) if path else None

    def resolve_dir(self, source_path: str | Path | None = None) -> Path:
        raw = (self.path_input.value or "").strip()
        programmatic_custom = (not self._radio_interacted) and bool(raw) and raw != self._initial_path_value
        if self.mode in ("same", "overwrite") and source_path is not None and not programmatic_custom:
            sp = Path(source_path).expanduser().resolve()
            out = sp if sp.is_dir() else sp.parent
        else:
            out = Path(raw).expanduser() if raw else self._default_dir
        out.mkdir(parents=True, exist_ok=True)
        return out


def workspace_output_dir_bar(
    page: ft.Page | None,
    config_service: Any = None,
    *,
    subdir: str = "",
    label: str = "输出目录",
    allow_same_as_source: bool = True,
    default_same_as_source: bool = True,
) -> OutputDirBar:
    """创建统一的横向输出选项栏。"""
    return OutputDirBar(
        page,
        config_service,
        subdir=subdir,
        label=label,
        allow_same_as_source=allow_same_as_source,
        default_same_as_source=default_same_as_source,
    )


def workspace_output_options_panel(
    page: ft.Page | None,
    config_service: Any = None,
    *,
    default_dir: str | Path | None = None,
    subdir: str = "",
    title: str = "输出选项:",
    label: str = "输出目录",
    allow_same_as_source: bool = True,
    allow_overwrite: bool = False,
    default_mode: str = "same",
    same_label: str = "保存到原目录",
    overwrite_label: str = "覆盖原文件",
    custom_label: str = "自定义输出目录",
) -> OutputOptionsPanel:
    """创建统一的纵向输出选项面板（含「保存到原目录 / 自定义输出目录」单选与目录浏览/打开）。"""
    return OutputOptionsPanel(
        page,
        config_service,
        default_dir=default_dir,
        subdir=subdir,
        title=title,
        label=label,
        allow_same_as_source=allow_same_as_source,
        allow_overwrite=allow_overwrite,
        default_mode=default_mode,
        same_label=same_label,
        overwrite_label=overwrite_label,
        custom_label=custom_label,
    )


def workspace_dialog(
    page: ft.Page | None,
    *,
    title: str,
    content: ft.Control,
    actions: list[ft.Control] | None = None,
    icon=None,
    header_trailing: ft.Control | None = None,
    width: int = 520,
    height: int | None = None,
    modal: bool = True,
    on_close: Callable[[], None] | None = None,
) -> ft.AlertDialog:
    """统一桌面端模态弹窗与表单弹窗骨架（清晰标题栏 + 右上角关闭键 + 分隔线 + 底部操作栏）。"""
    def _close(_e=None) -> None:
        if callable(on_close):
            on_close()
        elif page is not None:
            from utils.lifecycle import close_dialog
            close_dialog(page)

    page_w = getattr(page, "width", None) or getattr(getattr(page, "window", None), "width", None) or 1080
    page_h = getattr(page, "height", None) or getattr(getattr(page, "window", None), "height", None) or 760
    eff_w = int(min(width, max(340, float(page_w) - 96)))
    eff_h = int(min(height, max(240, float(page_h) - 168))) if height is not None else None

    header_row = ft.Row(
        controls=[
            *([ft.Icon(icon, size=18, color=ft.Colors.PRIMARY)] if icon else []),
            ft.Text(title, size=15, weight=ft.FontWeight.W_600, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
            *([header_trailing] if header_trailing is not None else []),
            ft.IconButton(
                icon=ft.Icons.CLOSE_ROUNDED,
                icon_size=17,
                width=28,
                height=28,
                padding=0,
                tooltip="关闭",
                on_click=_close,
            ),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    title_block = ft.Column(
        controls=[
            header_row,
            ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
        ],
        spacing=8,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    body_controls: list[ft.Control] = [content]
    body_container = ft.Container(
        width=eff_w,
        height=eff_h,
        content=content,
    )

    footer_actions = list(actions) if actions is not None else [ft.FilledButton("确定", on_click=_close)]
    _ = body_controls
    return ft.AlertDialog(
        modal=modal,
        title=title_block,
        title_padding=ft.Padding.only(left=18, right=14, top=13, bottom=0),
        content=body_container,
        content_padding=ft.Padding.only(left=18, right=18, top=12, bottom=12),
        actions=[
            ft.Column(
                controls=[
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    ft.Row(
                        controls=footer_actions,
                        spacing=8,
                        alignment=ft.MainAxisAlignment.END,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        ],
        actions_padding=ft.Padding.only(left=18, right=18, top=0, bottom=13),
        actions_alignment=ft.MainAxisAlignment.END,
    )


def _estimate_tab_px(label: str, has_icon: bool) -> float:
    units = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in str(label or ""))
    return units * 6.5 + (18.0 if has_icon else 0.0) + 18.0


class ResponsiveSegmentedTabs(SurfaceContainer):
    """自适应防挤压分段标签栏：空间充足时平铺展示，窗口变窄时自动将尾部标签整项收纳进「更多 ▾」菜单，绝不出现半字裁切。"""

    def __init__(
        self,
        items: list[tuple[str, str, object]],
        active_key: str,
        on_change: Callable[[str], Any],
    ) -> None:
        self._items: list[tuple[str, str, object]] = list(items)
        self.active_key: str = active_key
        self._on_change = on_change
        self._buttons: dict[str, ft.Container] = {}
        self._tab_widths: list[float] = [
            _estimate_tab_px(lbl, bool(ic)) for _k, lbl, ic in self._items
        ]
        self._visible_count: int = len(self._items)
        self._avail_width: Optional[float] = None

        row_controls: list[ft.Control] = []
        for key, label, icon in self._items:
            btn = ft.Container(
                content=ft.Row(
                    [
                        *([ft.Icon(icon, size=13.5)] if icon else []),
                        ft.Text(label, size=12, no_wrap=True),
                    ],
                    spacing=4,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=9, vertical=4),
                border_radius=6,
                ink=True,
                on_click=lambda _e, k=key: self._select(k),
            )
            self._buttons[key] = btn
            row_controls.append(btn)

        self._more_icon = ft.Icon(ft.Icons.MORE_HORIZ_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT)
        self._more_label = ft.Text("更多", size=12, no_wrap=True, color=ft.Colors.ON_SURFACE_VARIANT)
        self._more_arrow = ft.Icon(ft.Icons.ARROW_DROP_DOWN_ROUNDED, size=15, color=ft.Colors.ON_SURFACE_VARIANT)
        self._more_pill = ft.Container(
            content=ft.Row(
                [self._more_icon, self._more_label, self._more_arrow],
                spacing=2,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.only(left=8, right=4, top=4, bottom=4),
            border_radius=6,
        )
        self._more_menu = ft.PopupMenuButton(
            tooltip="展开收纳的标签页",
            padding=0,
            visible=False,
            content=self._more_pill,
            items=[],
        )
        row_controls.append(self._more_menu)

        super().__init__(
            surface_role="panel",
            content=ft.Row(row_controls, spacing=2, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=2,
        )
        self._refresh_visuals()

    def _select(self, key: str) -> None:
        self.set_active(key)
        self._on_change(key)
        if _try_get_page(self) is not None:
            try:
                self.update()
            except Exception:
                pass

    def _style_btn(self, key: str, is_active: bool) -> None:
        btn = self._buttons[key]
        btn.bgcolor = ft.Colors.PRIMARY_CONTAINER if is_active else ft.Colors.TRANSPARENT
        row = btn.content
        for ch in row.controls:
            if isinstance(ch, ft.Icon):
                ch.color = ft.Colors.ON_PRIMARY_CONTAINER if is_active else ft.Colors.ON_SURFACE_VARIANT
            elif isinstance(ch, ft.Text):
                ch.color = ft.Colors.ON_PRIMARY_CONTAINER if is_active else ft.Colors.ON_SURFACE_VARIANT
                ch.weight = ft.FontWeight.W_600 if is_active else ft.FontWeight.W_400

    def _refresh_visuals(self) -> None:
        for idx, (key, _lbl, _ic) in enumerate(self._items):
            btn = self._buttons[key]
            btn.visible = idx < self._visible_count
            self._style_btn(key, key == self.active_key)

        overflow = self._items[self._visible_count :]
        if not overflow:
            self._more_menu.visible = False
            self._more_menu.items = []
            return

        self._more_menu.visible = True
        active_in_overflow = next((it for it in overflow if it[0] == self.active_key), None)
        if active_in_overflow is not None:
            _ak, albl, aic = active_in_overflow
            self._more_pill.bgcolor = ft.Colors.PRIMARY_CONTAINER
            self._more_icon.icon = aic or ft.Icons.CHECK_ROUNDED
            self._more_icon.color = ft.Colors.ON_PRIMARY_CONTAINER
            self._more_label.value = albl
            self._more_label.color = ft.Colors.ON_PRIMARY_CONTAINER
            self._more_label.weight = ft.FontWeight.W_600
            self._more_arrow.color = ft.Colors.ON_PRIMARY_CONTAINER
        else:
            self._more_pill.bgcolor = ft.Colors.TRANSPARENT
            self._more_icon.icon = ft.Icons.MORE_HORIZ_ROUNDED
            self._more_icon.color = ft.Colors.ON_SURFACE_VARIANT
            self._more_label.value = f"更多 ({len(overflow)})"
            self._more_label.color = ft.Colors.ON_SURFACE_VARIANT
            self._more_label.weight = ft.FontWeight.W_400
            self._more_arrow.color = ft.Colors.ON_SURFACE_VARIANT

        self._more_menu.items = [
            workspace_menu_item(
                lbl,
                icon=(ft.Icons.RADIO_BUTTON_CHECKED_ROUNDED if k == self.active_key else (ic or ft.Icons.RADIO_BUTTON_UNCHECKED_ROUNDED)),
                on_click=lambda _e, target_k=k: self._select(target_k),
            )
            for k, lbl, ic in overflow
        ]

    def set_active(self, key: str) -> None:
        self.active_key = key
        self._refresh_visuals()

    def set_available_width(self, avail_px: float, *, do_update: bool = False) -> bool:
        n = len(self._items)
        if n <= 1:
            return False
        cap = max(120.0, float(avail_px))
        self._avail_width = cap
        total_all = sum(self._tab_widths) + 2.0 * max(0, n - 1) + 8.0
        if total_all <= cap:
            new_vis = n
        else:
            more_reserve = 96.0
            budget = max(72.0, cap - more_reserve)
            used = 6.0
            cnt = 0
            for w in self._tab_widths:
                step = w + (2.0 if cnt > 0 else 0.0)
                if cnt >= 1 and (used + step) > budget:
                    break
                used += step
                cnt += 1
            new_vis = max(1, min(n - 1, cnt))

        if new_vis == self._visible_count:
            return False
        self._visible_count = new_vis
        self._refresh_visuals()
        if do_update and _try_get_page(self) is not None:
            try:
                self.update()
            except Exception:
                pass
        return True


class WorkspaceActionPill(SurfaceContainer):
    """跟随自定义外观透明度的顶栏胶囊操作按钮，支持窄窗口下自动隐藏文字仅保留紧凑图标。"""

    def __init__(
        self,
        label: str,
        icon,
        on_click,
        *,
        tooltip: str = "",
        compact: bool = False,
        visible: bool = True,
        disabled: bool = False,
        surface_role: str = "input",
    ) -> None:
        self._full_label = label
        self._compact = bool(compact)
        self._user_on_click = on_click
        self._icon_ctrl = ft.Icon(icon, size=15, color=ft.Colors.ON_SURFACE)
        self._text_ctrl = ft.Text(label, size=12, weight=ft.FontWeight.W_500, color=ft.Colors.ON_SURFACE, no_wrap=True, visible=not self._compact)
        super().__init__(
            surface_role=surface_role,
            height=32,
            visible=visible,
            disabled=disabled,
            opacity=0.45 if disabled else 1.0,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=7,
            padding=ft.Padding.symmetric(horizontal=8 if self._compact else 10, vertical=0),
            ink=True,
            tooltip=tooltip or label,
            on_click=self._handle_click,
            content=ft.Row(
                [self._icon_ctrl, self._text_ctrl],
                spacing=5,
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _handle_click(self, e) -> None:
        if self.disabled:
            return
        if callable(self._user_on_click):
            self._user_on_click(e)

    def before_update(self) -> None:
        self.opacity = 0.45 if self.disabled else 1.0
        super().before_update()

    @property
    def is_compact(self) -> bool:
        return self._compact

    def set_compact(self, compact: bool, *, do_update: bool = False) -> bool:
        c = bool(compact)
        if c == self._compact:
            return False
        self._compact = c
        self._text_ctrl.visible = not c
        self.padding = ft.Padding.symmetric(horizontal=8 if c else 10, vertical=0)
        if do_update and _try_get_page(self) is not None:
            try:
                self.update()
            except Exception:
                pass
        return True


def segmented_tabs(
    items: list[tuple[str, str, object]],
    active_key: str,
    on_change,
) -> tuple[ResponsiveSegmentedTabs, callable]:
    """Compact pill-style responsive segmented tab bar; returns (bar, set_active_fn)."""
    bar = ResponsiveSegmentedTabs(items, active_key, on_change)
    return bar, bar.set_active


def pinned_action_bar(status_control: ft.Control, actions: list[ft.Control], progress_bar: ft.Control | None = None) -> ft.Column:
    """Fixed bottom footer with progress bar, status text, and right-aligned primary action buttons."""
    items: list[ft.Control] = []
    if progress_bar is not None:
        items.append(progress_bar)
    if hasattr(status_control, "expand"):
        status_control.expand = True
    items.append(
        ft.Row(
            controls=[status_control, *actions],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    )
    return ft.Column(items, spacing=6, tight=True)
