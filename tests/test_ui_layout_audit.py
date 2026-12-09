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
from services import ConfigService, EncodingService, FFmpegService, ImageService


VIEWS_ROOT = Path(__file__).resolve().parent.parent / "src" / "views"

# 涵盖全部新增和修改过的视图模块
AUDITED_VIEW_MODULES = [
    # DevTools (新增 + 修改)
    "views.dev_tools.base64_to_image_view",
    "views.dev_tools.chmod_cheatsheet_view",
    "views.dev_tools.cloud_dns_view",
    "views.dev_tools.color_tool_view",
    "views.dev_tools.config_gen_view",
    "views.dev_tools.crypto_tool_view",
    "views.dev_tools.csv_tool_view",
    "views.dev_tools.curl_convert_view",
    "views.dev_tools.dev_tools_view",
    "views.dev_tools.dns_lookup_view",
    "views.dev_tools.docker_convert_view",
    "views.dev_tools.encoder_decoder_view",
    "views.dev_tools.encoding_convert_view",
    "views.dev_tools.env_tool_view",
    "views.dev_tools.format_convert_view",
    "views.dev_tools.git_changelog_view",
    "views.dev_tools.hex_inspector_view",
    "views.dev_tools.http_bench_view",
    "views.dev_tools.http_client_view",
    "views.dev_tools.http_probe_view",
    "views.dev_tools.id_inspector_view",
    "views.dev_tools.json_query_diff_view",
    "views.dev_tools.json_to_code_view",
    "views.dev_tools.json_viewer_view",
    "views.dev_tools.jwt_tool_view",
    "views.dev_tools.keygen_view",
    "views.dev_tools.llm_token_view",
    "views.dev_tools.local_server_view",
    "views.dev_tools.log_analyzer_view",
    "views.dev_tools.markdown_viewer_view",
    "views.dev_tools.mermaid_table_view",
    "views.dev_tools.mock_data_view",
    "views.dev_tools.openapi_mock_view",
    "views.dev_tools.port_process_view",
    "views.dev_tools.radix_calc_view",
    "views.dev_tools.redis_manager_view",
    "views.dev_tools.regex_tester_view",
    "views.dev_tools.remote_manager_view",
    "views.dev_tools.reverse_proxy_view",
    "views.dev_tools.sql_formatter_view",
    "views.dev_tools.sqlite_viewer_view",
    "views.dev_tools.ssl_cert_view",
    "views.dev_tools.subnet_calc_view",
    "views.dev_tools.text_diff_view",
    "views.dev_tools.text_process_view",
    "views.dev_tools.totp_tool_view",
    "views.dev_tools.cron_tool_view",
    "views.dev_tools.timestamp_tool_view",
    "views.dev_tools.mcp_inspector_view",
    "views.dev_tools.docker_panel_view",
    "views.dev_tools.har_analyzer_view",
    "views.dev_tools.mqtt_client_view",
    "views.dev_tools.mtr_tool_view",
    "views.dev_tools.github_accel_view",
    "views.dev_tools.port_scanner_view",
    "views.dev_tools.unicode_inspector_view",
    "views.dev_tools.url_parser_view",
    "views.dev_tools.web_css_tool_view",
    "views.dev_tools.webhook_inspector_view",
    "views.dev_tools.websocket_client_view",
    # Image
    "views.image.app_icon_view",
    "views.image.blind_watermark_view",
    "views.image.doc_scan_view",
    "views.image.exif_gps_view",
    "views.image.face_blur_view",
    "views.image.image_dedup_view",
    "views.image.image_diff_view",
    "views.image.image_filter_view",
    "views.image.image_palette_view",
    "views.image.image_view",
    "views.image.qrcode_decode_view",
    "views.image.screenshot_beautify_view",
    "views.image.social_ascii_view",
    "views.image.sprite_sheet_view",
    "views.image.subtitle_long_view",
    "views.image.wcag_wallpaper_view",
    # Media
    "views.media.audio_edit_view",
    "views.media.audio_effects_view",
    "views.media.audio_split_view",
    "views.media.media_info_view",
    "views.media.media_view",
    "views.media.silence_remove_view",
    "views.media.subtitle_tool_view",
    "views.media.text_to_speech_view",
    "views.media.video_bgm_mix_view",
    "views.media.video_compose_fx_view",
    "views.media.video_contact_sheet_view",
    "views.media.video_subtitle_view",
    "views.media.video_to_gif_view",
    "views.media.video_transform_view",
    "views.media.video_trim_merge_view",
    # Others
    "views.others.archive_tool_view",
    "views.others.batch_rename_view",
    "views.others.clipboard_history_view",
    "views.others.data_chart_view",
    "views.others.dir_sync_view",
    "views.others.disk_analyzer_view",
    "views.others.docx_tool_view",
    "views.others.excel_tool_view",
    "views.others.file_encrypt_view",
    "views.others.file_hash_view",
    "views.others.folder_watcher_view",
    "views.others.fulltext_search_view",
    "views.others.hosts_timezone_view",
    "views.others.lan_transfer_view",
    "views.others.others_view",
    "views.others.pdf_tool_view",
    "views.others.pii_redact_view",
    "views.others.project_stats_view",
    "views.others.shamir_secret_view",
    "views.others.snippet_vault_view",
    "views.others.svg_tool_view",
    "views.others.translate_view",
    "views.others.unit_calc_view",
    "views.others.system_monitor_view",
    "views.others.pptx_epub_view",
    "views.others.notepad_view",
    "views.others.reminder_view",
    "views.others.workflow_view",
    # Top-level
    "views.recommendations_view",
    "views.settings_view",
    "views.ai.local_ai_view",
]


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
    return {
        "config": config_service,
        "image": ImageService(config_service),
        "ffmpeg": FFmpegService(config_service),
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

    # Dynamically reassigned options also receive compact ButtonStyle & menu_width on before_update()
    dd.options = [ft.dropdown.Option("long", "经由 SSH 跳板机加密转发（内网主机直连）")]
    dd.before_update()
    assert dd.options[0].style is not None
    assert dd.options[0].style.visual_density == ft.VisualDensity.COMPACT
    assert dd.menu_width > 240


