"""Shared building blocks for task-oriented tool views."""

import flet as ft
import unicodedata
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


def tool_grid(controls, **kwargs) -> ft.ResponsiveRow:
    """Fill the category width while preserving each card's drop target."""
    for control in controls:
        control.col = {"xs": 12, "sm": 6, "lg": 4, "xl": 3}
        item = control
        while isinstance(getattr(item, "content", None), ft.Control):
            item.width = None
            item.margin = 0
            item = item.content
    kwargs.pop("wrap", None)
    kwargs.update(spacing=12, run_spacing=12)
    return ft.ResponsiveRow(controls, breakpoints=TOOL_BREAKPOINTS, **kwargs)


def tool_grid_index(window_width, content_width, x, y) -> int:
    """Match the responsive category layout for native drop fallbacks."""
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
            control.bgcolor = ft.Colors.SURFACE_CONTAINER_LOWEST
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

    def __init__(self, *args, on_empty_click=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._empty_click = on_empty_click

    def empty_placeholder(self):
        placeholder = self.controls[0] if len(self.controls) == 1 else None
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
        self.alignment = ft.MainAxisAlignment.CENTER if empty else ft.MainAxisAlignment.START
        self._list_slot.expand = not empty
        self._list_slot.height = 104 if empty else None
        self._divider.visible = not empty
        first = self._list_slot if empty else self._toolbar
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


def tool_header(title: str, description: str, on_back, actions=None) -> ft.Row:
    """A compact title with a predictable back action and optional tools."""
    title_items = [ft.Text(title, size=20, weight=ft.FontWeight.W_600)]
    if description:
        title_items.append(ft.Text(description, size=12, color=ft.Colors.ON_SURFACE_VARIANT))
    controls = [
        ft.IconButton(
            icon=ft.Icons.ARROW_BACK, icon_size=18, tooltip="返回", on_click=on_back,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                color=ft.Colors.ON_SURFACE,
            ),
        ),
        ft.Column(controls=title_items, spacing=2, expand=True),
    ]
    controls.extend(actions or [])
    return ft.Row(controls=controls, spacing=8,
                  vertical_alignment=ft.CrossAxisAlignment.CENTER)


def workspace_panel(content: ft.Control, *, scroll: ft.ScrollMode | None = None, **kwargs) -> ft.Container:
    """A quiet surface shared by file, canvas and editor workspaces."""
    inset = 12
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
        border_radius=12,
        padding=inset if scroll is None else 0,
        **kwargs,
    )


def image_picker_prompt(label, hint, on_select):
    return ft.Column([
        ft.Icon(ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED, size=36, color=ft.Colors.ON_SURFACE_VARIANT),
        ft.FilledButton(label, icon=ft.Icons.FOLDER_OPEN, on_click=on_select),
        ft.Text(hint, size=12, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
    ], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8)


def image_canvas(image, **kwargs) -> ft.Container:
    """Fit an image to a bounded workspace instead of a fixed pixel box."""
    image.width = image.height = None
    image.fit = ft.BoxFit.CONTAIN
    return ft.Container(
        ft.Stack([ft.Container(image, alignment=ft.Alignment.CENTER)],
                 fit=ft.StackFit.EXPAND, expand=True),
        expand=True, **kwargs,
    )


def input_borders() -> dict:
    """Subtle fields gain a clear accent outline when focused."""
    return {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(
            side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT), border_radius=8,
        ),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(
            side=ft.BorderSide(2, ft.Colors.PRIMARY), border_radius=8,
        ),
        ft.ControlState.ERROR: ft.OutlineInputBorder(
            side=ft.BorderSide(2, ft.Colors.ERROR), border_radius=8,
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
        elif control.controls and all(isinstance(c, (ft.Icon, ft.Text)) for c in control.controls):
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
    """Reduce decorative framing in older vertically arranged tool pages."""
    for section in content.controls:
        if not isinstance(section, ft.Container):
            continue
        if section.content is None and not section.expand and isinstance(section.height, (int, float)):
            section.height = min(section.height, 12)
        elif (isinstance(section.content, ft.Column) and section.border is not None
              and section.on_click is None and section.data is None
              and section.height is None and section.width is None):
            section.border = None
            section.padding = ft.Padding.symmetric(vertical=4)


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
    progress_text.expand = True
    action.alignment = ft.Alignment.CENTER_RIGHT
    return ft.Column(controls=[
        header,
        ft.Row(controls=[file_panel, options_panel], expand=True, spacing=12,
               vertical_alignment=ft.CrossAxisAlignment.STRETCH),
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
        file_area.expand = True
        file_area.padding = 12
        file_area.bgcolor = ft.Colors.SURFACE_CONTAINER_LOW
        file_area.border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
        inner = file_area.content
    else:
        inner = file_area
        file_area.expand = True
    if isinstance(inner, ft.Column):
        inner.expand = True
        for control in inner.controls:
            if isinstance(control, ft.Row):
                # A wrapping row cannot contain an expanding spacer: Flutter's
                # Wrap gives children unbounded horizontal constraints.
                control.controls = [item for item in control.controls if not (
                    isinstance(item, ft.Container) and item.expand and item.content is None
                )]
                control.wrap = True
                control.spacing = 8
            if isinstance(control, ft.Container) and control.content is file_list:
                control.height = None
                control.expand = True
                control.bgcolor = ft.Colors.SURFACE_CONTAINER_LOWEST
                control.border = None
    _dock_file_actions(file_area)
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
    controls = [header, ft.Row(controls=[file_area, options_panel], spacing=12, expand=True,
                               vertical_alignment=ft.CrossAxisAlignment.STRETCH)]
    if status is not None:
        controls.append(status)
    controls.append(ft.Row(controls=[action], alignment=ft.MainAxisAlignment.END))
    return ft.Column(controls=controls, spacing=10, expand=True)


def workspace_text_field(*args, **kwargs) -> ft.TextField:
    """Create a standard input while respecting explicitly customized fields."""
    if kwargs.get("multiline"):
        # Columns otherwise let an editor shrink to TextField's intrinsic width.
        kwargs.setdefault("width", float("inf"))
        kwargs.setdefault("text_vertical_align", ft.VerticalAlignment.START)
        kwargs.setdefault("align_label_with_hint", True)
        if kwargs.get("expand"):
            kwargs.setdefault("fit_parent_size", True)
    if not any(key in kwargs for key in ("border", "border_color", "border_radius")):
        kwargs["border"] = input_borders()
        kwargs.setdefault("filled", True)
        kwargs.setdefault("fill_color", ft.Colors.SURFACE_CONTAINER_HIGH)
        kwargs.setdefault("hover_color", ft.Colors.SURFACE_CONTAINER_HIGHEST)
        kwargs.setdefault("text_size", 14)
        if kwargs.get("height") is None and not kwargs.get("multiline", False):
            kwargs.setdefault("dense", True)
            if kwargs.get("label"):
                kwargs.setdefault("label_style", ft.TextStyle(size=12, color=ft.Colors.ON_SURFACE_VARIANT))
                kwargs.setdefault("content_padding", ft.Padding.only(left=12, right=12, top=20, bottom=8))
            else:
                kwargs.setdefault("content_padding", ft.Padding.symmetric(horizontal=12, vertical=10))
    return SurfaceTextField(*args, **kwargs)


def workspace_dropdown(*args, **kwargs) -> ft.Dropdown:
    """Create a theme-aware selector with the same focus treatment as inputs."""
    if not any(key in kwargs for key in ("border", "border_color", "border_radius")):
        kwargs["border"] = input_borders()
        kwargs.setdefault("filled", True)
        kwargs.setdefault("fill_color", ft.Colors.SURFACE_CONTAINER_HIGH)
        kwargs.setdefault("text_size", 14)
        kwargs.setdefault("dense", True)
        if kwargs.get("label") and kwargs.get("height") is None:
            kwargs.setdefault("label_style", ft.TextStyle(size=12, color=ft.Colors.ON_SURFACE_VARIANT))
            kwargs.setdefault("content_padding", ft.Padding.only(left=12, right=12, top=20, bottom=8))
        else:
            kwargs.setdefault("content_padding", ft.Padding.symmetric(horizontal=12, vertical=10))
        kwargs.setdefault("trailing_icon", ft.Icons.KEYBOARD_ARROW_DOWN_ROUNDED)
        kwargs.setdefault("selected_trailing_icon", ft.Icons.KEYBOARD_ARROW_UP_ROUNDED)
        kwargs.setdefault("menu_style", ft.MenuStyle(
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            shape=ft.RoundedRectangleBorder(radius=10),
            side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT),
            elevation=4,
            padding=ft.Padding.symmetric(vertical=4),
        ))
    return SurfaceDropdown(*args, **kwargs)
