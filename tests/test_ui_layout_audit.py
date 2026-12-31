# -*- coding: utf-8 -*-
"""Flet / Flutter 布局不变量自动化走查测试。

覆盖全部新增与重构视图，确保不会出现以下 Flutter 布局崩溃或渲染异常：
1. Row(wrap=True) 内直接放置 expand=True 控件（WrapParentData != FlexParentData 崩溃导致灰块）
2. Row(wrap=True) 内直接放置 width=inf 控件
3. TextField 同时启用 fit_parent_size=True 与 min_lines/max_lines
4. 可滚动 Column/Row 内直接放置 expand=True 子控件
5. 非换行 Row 内直接放置 width=inf 且无 expand 的控件
"""

from __future__ import annotations

import importlib
import inspect
import math
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest

from components.workspace_ui import (
    ResizableSplitColumn,
    ResizableSplitRow,
    workspace_panel,
    workspace_text_field,
)
from services import AudioService, ConfigService, EncodingService, FFmpegService, ImageService


VIEWS_ROOT = Path(__file__).resolve().parent.parent / "src" / "views"

# 自动发现并覆盖全部工具视图模块（170+ 视图全量走查）
AUDITED_VIEW_MODULES = sorted(
    ".".join(p.relative_to(VIEWS_ROOT.parent).with_suffix("").parts)
    for p in VIEWS_ROOT.rglob("*_view.py")
    if p.stem != "main_view"
)


def _make_fake_page() -> MagicMock:
    page = MagicMock()
    page.overlay = []
    page.controls = []
    page.theme_mode = ft.ThemeMode.DARK
    page.window = MagicMock()
    page.window.width = 1200
    page.window.height = 800
    return page


def _walk_layout_violations(control: ft.Control, parent: ft.Control | None = None, path: str = "") -> list[str]:
    violations: list[str] = []
    if not isinstance(control, ft.Control):
        return violations
    cur_path = f"{path}/{type(control).__name__}" if path else type(control).__name__

    if isinstance(parent, ft.Row) and getattr(parent, "wrap", False):
        if getattr(control, "expand", None):
            violations.append(f"WRAP_EXPAND: {cur_path} has expand={control.expand!r} inside Row(wrap=True)")
        width = getattr(control, "width", None)
        if isinstance(width, (int, float)) and math.isinf(width):
            violations.append(f"WRAP_INF_WIDTH: {cur_path} has width=inf inside Row(wrap=True)")
        if isinstance(control, ft.Checkbox):
            violations.append(f"WRAP_RAW_CHECKBOX: {cur_path} directly inside Row(wrap=True) stretches full width")

    if isinstance(control, ft.TextField):
        if getattr(control, "fit_parent_size", False) and (
            getattr(control, "min_lines", None) is not None
            or getattr(control, "max_lines", None) is not None
        ):
            violations.append(
                f"TF_FIT_AND_LINES: {cur_path} has fit_parent_size=True with "
                f"min_lines={control.min_lines}, max_lines={control.max_lines}"
            )
        if (
            getattr(control, "fit_parent_size", False)
            and isinstance(parent, ft.Row)
            and not getattr(parent, "expand", None)
            and getattr(parent, "height", None) is None
        ):
            violations.append(
                f"TF_FIT_UNBOUNDED_ROW: {cur_path} has fit_parent_size=True inside Row without bounded height/expand"
            )

    if isinstance(parent, ft.Column) and getattr(parent, "scroll", None) is not None:
        if getattr(control, "expand", None):
            violations.append(f"SCROLL_COL_EXPAND: {cur_path} has expand={control.expand!r} inside scrollable Column")

    if isinstance(parent, ft.Row) and getattr(parent, "scroll", None) is not None:
        if getattr(control, "expand", None):
            violations.append(f"SCROLL_ROW_EXPAND: {cur_path} has expand={control.expand!r} inside scrollable Row")

    if isinstance(parent, ft.Row) and not getattr(parent, "wrap", False):
        width = getattr(control, "width", None)
        if isinstance(width, (int, float)) and math.isinf(width) and not getattr(control, "expand", None):
            violations.append(f"ROW_INF_NO_EXPAND: {cur_path} has width=inf without expand inside Row")

    if hasattr(control, "content") and isinstance(control.content, ft.Control):
        violations.extend(_walk_layout_violations(control.content, parent=control, path=cur_path))
    if hasattr(control, "controls") and isinstance(control.controls, list):
        for idx, child in enumerate(control.controls):
            if isinstance(child, ft.Control):
                violations.extend(_walk_layout_violations(child, parent=control, path=f"{cur_path}[{idx}]"))
    if hasattr(control, "tabs") and isinstance(control.tabs, list):
        for idx, tab in enumerate(control.tabs):
            if isinstance(tab, ft.Control):
                violations.extend(_walk_layout_violations(tab, parent=control, path=f"{cur_path}.tab[{idx}]"))

    return violations


def _instantiate_view(cls, page, services):
    sig = inspect.signature(cls.__init__)
    kwargs = {}
    for pname, param in sig.parameters.items():
        if pname == "self":
            continue
        if pname == "page":
            kwargs[pname] = page
        elif pname == "config_service":
            kwargs[pname] = services["config"]
        elif pname == "image_service":
            kwargs[pname] = services["image"]
        elif pname == "audio_service":
            kwargs[pname] = services["audio"]
        elif pname == "ffmpeg_service":
            kwargs[pname] = services["ffmpeg"]
        elif pname == "encoding_service":
            kwargs[pname] = services["encoding"]
        elif pname == "on_back":
            kwargs[pname] = lambda: None
        elif pname == "on_tool_click":
            kwargs[pname] = lambda *a, **kw: None
        elif pname == "parent_container":
            kwargs[pname] = None
        elif param.default is inspect.Parameter.empty:
            raise TypeError(f"Unhandled required param {pname} in {cls.__name__}")
    return cls(**kwargs)


@pytest.fixture(scope="module")
def shared_services():
    config_service = ConfigService()
    ffmpeg_service = FFmpegService(config_service)
    return {
        "config": config_service,
        "image": ImageService(config_service),
        "audio": AudioService(ffmpeg_service),
        "ffmpeg": ffmpeg_service,
        "encoding": EncodingService(),
    }


def test_workspace_text_field_clears_line_limits_when_fit_parent_size():
    field = workspace_text_field(label="Demo", multiline=True, min_lines=14, max_lines=20, expand=True)
    assert field.fit_parent_size is True
    assert field.min_lines is None
    assert field.max_lines is None


@pytest.mark.parametrize("module_name", AUDITED_VIEW_MODULES)
def test_view_satisfies_flutter_layout_invariants(module_name: str, shared_services):
    mod = importlib.import_module(module_name)
    view_classes = [
        obj
        for name, obj in inspect.getmembers(mod, inspect.isclass)
        if obj.__module__ == module_name and name.endswith("View")
    ]
    assert view_classes, f"No View class found in {module_name}"

    page = _make_fake_page()
    for cls in view_classes:
        view = _instantiate_view(cls, page, shared_services)
        try:
            violations = _walk_layout_violations(view)
            assert not violations, f"{cls.__name__} layout violations:\n" + "\n".join(violations)
        finally:
            if hasattr(view, "cleanup"):
                view.cleanup()


def test_resizable_split_row_hover_drag_reset_and_visibility():
    page = _make_fake_page()
    page.width = 1132.0  # usable width = 1132 - 132 - 12 = 988 -> let's set 1144 so usable = 1000.0
    page.width = 1144.0

    left = workspace_panel(ft.Text("Left"), width=240)
    right = workspace_panel(ft.Text("Right"), width=360)
    ratios: list[float] = []
    split = ResizableSplitRow(
        left,
        right,
        page=page,
        initial_ratio=0.30,
        min_ratio=0.18,
        max_ratio=0.80,
        on_ratio_change=ratios.append,
    )

    # Fixed widths cleared, integer flex out of 1000 applied
    assert left.width is None and right.width is None
    assert left.expand == 300 and right.expand == 700
    assert split._handle.visible is True
    assert not _walk_layout_violations(split)

    # Hover highlight
    split._on_enter(None)
    assert split._pill.height == 52
    split._on_exit(None)
    assert split._pill.height == 32

    # 1:1 global-coordinate drag (+200px out of 1000px usable => 0.30 -> 0.50, zero cumulative drift)
    start_evt = MagicMock()
    start_evt.global_position.x = 400.0
    split._on_drag_start(start_evt)
    assert split._pill.height == 72

    for step_x in (450.0, 520.0, 600.0):
        upd_evt = MagicMock()
        upd_evt.global_position.x = step_x
        split._on_drag_update(upd_evt)
    assert abs(split.ratio - 0.50) < 1e-6
    assert left.expand == 500 and right.expand == 500

    # Clamp to max_ratio
    clamp_evt = MagicMock()
    clamp_evt.global_position.x = 1200.0
    split._on_drag_update(clamp_evt)
    assert abs(split.ratio - 0.80) < 1e-6
    split._on_drag_end(None)
    assert split._pill.height == 32

    # Double-tap resets to initial_ratio (0.30)
    split._on_double_tap(None)
    assert abs(split.ratio - 0.30) < 1e-6
    assert left.expand == 300 and right.expand == 700
    assert ratios[-1] == pytest.approx(0.30)

    # Auto-collapse handle when one pane is hidden
    right.visible = False
    split.before_update()
    assert split._handle.visible is False
    right.visible = True
    split.before_update()
    assert split._handle.visible is True


def test_resizable_split_column_drag_and_reset():
    page = _make_fake_page()
    page.height = 688.0  # usable = 688 - 176 - 12 = 500.0

    top = workspace_panel(ft.Text("SQL"), height=120)
    bottom = workspace_panel(ft.Text("Grid"))
    vsplit = ResizableSplitColumn(
        top,
        bottom,
        page=page,
        initial_ratio=0.35,
        min_ratio=0.20,
        max_ratio=0.72,
    )
    assert top.height is None and bottom.height is None
    assert top.expand == 350 and bottom.expand == 650
    assert not _walk_layout_violations(vsplit)

    start_evt = MagicMock()
    start_evt.global_position.y = 200.0
    vsplit._on_drag_start(start_evt)

    upd_evt = MagicMock()
    upd_evt.global_position.y = 275.0  # +75 / 500 = +0.15 => 0.50
    vsplit._on_drag_update(upd_evt)
    assert abs(vsplit.ratio - 0.50) < 1e-6
    assert top.expand == 500 and bottom.expand == 500

    vsplit._on_drag_end(None)
    vsplit._on_double_tap(None)
    assert abs(vsplit.ratio - 0.35) < 1e-6


def test_workspace_dropdown_comfortable_menu_spacing_and_dynamic_options():
    from components.workspace_ui import WORKSPACE_CONTROL_HEIGHT, workspace_dropdown, workspace_text_field

    dd = workspace_dropdown(
        value="all",
        width=80,
        options=[
            ft.dropdown.Option("all", "全部"),
            ft.dropdown.Option("ssh", "SSH 交互终端"),
        ],
    )
    tf = workspace_text_field(hint_text="搜索...")
    tf_labeled = workspace_text_field(label="域名")
    dd_labeled = workspace_dropdown(label="类型", value="A", options=[ft.dropdown.Option("A", "A")])

    # Single-line inputs and dropdowns align to a unified 36px border box without SizedBox crushing labeled fields
    assert WORKSPACE_CONTROL_HEIGHT == 36
    assert tf.height is None
    assert tf.size_constraints is not None
    assert tf.size_constraints.min_height == WORKSPACE_CONTROL_HEIGHT
    assert tf.size_constraints.max_height == WORKSPACE_CONTROL_HEIGHT
    assert tf_labeled.height is None
    assert tf_labeled.size_constraints is None
    assert tf_labeled.prefix_icon_size_constraints.min_height == WORKSPACE_CONTROL_HEIGHT
    assert dd.dense is True
    assert dd_labeled.dense is True

    # Ultra-narrow width=80 is gently lifted to >=92 so selected text + arrow never clip
    assert dd.width >= 92
    # Popup menu auto-expands beyond the compact trigger width with compact desktop density
    assert dd.menu_width >= 136
    assert dd.options[0].style is not None
    assert dd.options[0].style.visual_density == ft.VisualDensity.COMPACT

    # Dynamically reassigned options also receive compact ButtonStyle, safe closed box width & menu_width on before_update()
    dd.options = [ft.dropdown.Option("long", "经由 SSH 跳板机加密转发（内网主机直连）")]
    dd.before_update()
    assert dd.options[0].style is not None
    assert dd.options[0].style.visual_density == ft.VisualDensity.COMPACT
    assert dd.width >= 260 and dd.width <= 300
    assert dd.menu_width > 240

    # Dropdowns with fixed_width=True (e.g. top-bar model selector) keep their explicit box width
    dd_fixed = workspace_dropdown(
        width=212,
        fixed_width=True,
        options=[ft.dropdown.Option("x", "Qwen/Very-Long-Community-Model-Name-Q4_K_M-GGUF")],
    )
    assert dd_fixed.width == 212
    assert dd_fixed.menu_width >= 212

    # Tight option labels auto-expand closed box width to prevent right-side parenthesis clipping
    dd_fmt = workspace_dropdown(
        label="输出格式",
        width=136,
        value="png",
        options=[ft.dropdown.Option("png", "PNG (无损)"), ft.dropdown.Option("jpg", "JPG (高画质)")],
    )
    assert dd_fmt.width >= 147


