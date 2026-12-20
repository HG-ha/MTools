# -*- coding: utf-8 -*-
"""导航增强组件：分类子分组筛选条、已打开工具多标签工作台栏、全局拖拽智能路由浮层与家族工作台定义。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import status_pill, workspace_dialog, workspace_text_field
from utils import get_tool


# ==================== 分类页子分组元数据 ====================
CATEGORY_SUBGROUPS: dict[str, list[tuple[str, str]]] = {
    "dev": [
        ("all", "全部"),
        ("encode", "编码与文本"),
        ("network", "网络与诊断"),
        ("data", "数据与运维"),
        ("remote", "远程与服务"),
        ("frontend", "前端与设计"),
    ],
    "image": [
        ("all", "全部"),
        ("ai", "AI 增强"),
        ("edit", "批量编辑"),
        ("privacy", "隐私与取证"),
        ("gen", "实用生成"),
    ],
    "media": [
        ("all", "全部"),
        ("video", "视频"),
        ("audio", "音频"),
        ("ai", "AI 处理"),
        ("subtitle", "字幕"),
    ],
    "others": [
        ("all", "全部"),
        ("office", "办公与文档"),
        ("files", "文件管理"),
        ("overlay", "效率浮窗"),
        ("system", "系统与网络"),
    ],
}

# 各 tool_id 所属子分组映射（未显式列出的自动归入兜底分组）
TOOL_SUBGROUP_MAP: dict[str, str] = {
    # 开发 - 编码与文本
    "dev.base64_to_image": "encode",
    "dev.encoding": "encode",
    "dev.json_viewer": "encode",
    "dev.json_query_diff": "encode",
    "dev.json_to_code": "encode",
    "dev.encoder_decoder": "encode",
    "dev.regex_tester": "encode",
    "dev.timestamp_tool": "encode",
    "dev.jwt_tool": "encode",
    "dev.uuid_generator": "encode",
    "dev.format_convert": "encode",
    "dev.text_diff": "encode",
    "dev.crypto_tool": "encode",
    "dev.sql_formatter": "encode",
    "dev.cron_tool": "encode",
    "dev.curl_convert": "encode",
    "dev.csv_tool": "encode",
    "dev.url_parser": "encode",
    "dev.radix_calc": "encode",
    "dev.keygen": "encode",
    "dev.text_process": "encode",
    "dev.env_tool": "encode",
    "dev.mock_data": "encode",
    "dev.config_gen": "encode",
    "dev.id_inspector": "encode",
    "dev.unicode_inspector": "encode",
    "dev.llm_token": "encode",
    "dev.hex_inspector": "encode",
    "dev.git_changelog": "encode",
    "dev.git_workbench": "encode",
    # 开发 - 网络与诊断
    "dev.http_client": "network",
    "dev.http_bench": "network",
    "dev.http_probe": "network",
    "dev.websocket_client": "network",
    "dev.dns_lookup": "network",
    "dev.port_scanner": "network",
    "dev.ssl_cert": "network",
    "dev.subnet_calc": "network",
    "dev.webhook_inspector": "network",
    "dev.har_analyzer": "network",
    "dev.mqtt_client": "network",
    "dev.mtr_tool": "network",
    "dev.github_accel": "network",
    "dev.cloud_dns": "network",
    # 开发 - 数据与运维
    "dev.chmod_cheatsheet": "data",
    "dev.port_process": "data",
    "dev.sqlite_viewer": "data",
    "dev.redis_manager": "data",
    "dev.log_analyzer": "data",
    "dev.totp_tool": "data",
    "dev.docker_convert": "data",
    "dev.docker_panel": "data",
    "dev.infra_config_tool": "data",
    "dev.mcp_inspector": "data",
    # 开发 - 远程与服务
    "dev.remote_manager": "remote",
    "dev.local_server": "remote",
    "dev.reverse_proxy": "remote",
    "dev.openapi_mock": "remote",
    "dev.ftp_server": "remote",
    # 开发 - 前端与设计
    "dev.color_tool": "frontend",
    "dev.markdown_viewer": "frontend",
    "dev.web_css_tool": "frontend",
    "dev.mermaid_table": "frontend",
    # 图片 - AI 增强
    "image.background": "ai",
    "image.watermark_remove": "ai",
    "image.enhance": "ai",
    "image.depth": "ai",
    "image.face_swap": "ai",
    "image.ocr": "ai",
    "image.doc_scan": "ai",
    "image.search": "ai",
    # 图片 - 批量编辑
    "image.compress": "edit",
    "image.format": "edit",
    "image.resize": "edit",
    "image.crop": "edit",
    "image.rotate": "edit",
    "image.gif": "edit",
    "image.puzzle.merge": "edit",
    "image.puzzle.split": "edit",
    "image.color_space": "edit",
    "image.border": "edit",
    "image.filter": "edit",
    "image.social_ascii": "edit",
    "image.subtitle_long": "edit",
    "image.scroll_stitch": "edit",
    "image.screenshot_beautify": "edit",
    # 图片 - 隐私与取证
    "image.info": "privacy",
    "image.exif": "privacy",
    "image.exif_gps": "privacy",
    "image.watermark": "privacy",
    "image.blind_watermark": "privacy",
    "image.face_blur": "privacy",
    "image.dedup": "privacy",
    "image.diff": "privacy",
    # 图片 - 实用生成
    "image.qrcode": "gen",
    "image.qrcode_decode": "gen",
    "image.to_base64": "gen",
    "image.app_icon": "gen",
    "image.palette": "gen",
    "image.sprite_sheet": "gen",
    "image.wcag_wallpaper": "gen",
    # 媒体 - AI 处理
    "audio.vocal_extraction": "ai",
    "audio.to_text": "ai",
    "audio.text_to_speech": "ai",
    "audio.live_transcribe": "ai",
    "video.vocal_separation": "ai",
    "video.enhance": "ai",
    "video.depth": "ai",
    "video.face_swap": "ai",
    "video.interpolation": "ai",
    "video.subtitle_remove": "ai",
    "video.subtitle": "ai",
    # 媒体 - 字幕
    "video.subtitle_tool": "subtitle",
    # 媒体 - 音频
    "audio.format": "audio",
    "audio.compress": "audio",
    "audio.speed": "audio",
    "audio.edit": "audio",
    "audio.effects": "audio",
    "audio.split_track": "audio",
    # 媒体 - 视频
    "video.compress": "video",
    "video.convert": "video",
    "video.extract_audio": "video",
    "video.speed": "video",
    "video.watermark": "video",
    "video.repair": "video",
    "video.screen_record": "video",
    "video.silence_remove": "video",
    "video.trim_merge": "video",
    "video.to_gif": "video",
    "video.media_info": "video",
    "video.transform": "video",
    "video.bgm_mix": "video",
    "video.contact_sheet": "video",
    "video.compose_fx": "video",
    "media.ffmpeg_terminal": "video",
    # 其他 - 办公与文档
    "others.pdf_tool": "office",
    "others.invoice_extractor": "office",
    "others.docx_tool": "office",
    "others.excel_tool": "office",
    "others.pptx_epub_tool": "office",
    "others.data_chart": "office",
    "others.translate": "office",
    "others.id_photo": "office",
    "others.unit_calc": "office",
    # 其他 - 文件管理
    "others.batch_rename": "files",
    "others.file_hash": "files",
    "others.workflow": "files",
    "others.project_stats": "files",
    "others.svg_tool": "files",
    "others.archive_tool": "files",
    "others.dir_sync": "files",
    "others.disk_analyzer": "files",
    "others.file_encrypt": "files",
    "others.pii_redact": "files",
    "others.folder_watcher": "files",
    "others.fulltext_search": "files",
    "others.shamir_secret": "files",
    # 其他 - 效率浮窗
    "others.clipboard_history": "overlay",
    "others.notepad": "overlay",
    "others.reminder": "overlay",
    "others.snippet_vault": "overlay",
    "others.screen_pin": "overlay",
    "others.screen_ruler_picker": "overlay",
    # 其他 - 系统与网络
    "others.windows_update": "system",
    "others.image_to_url": "system",
    "others.file_to_url": "system",
    "others.icp_query": "system",
    "others.hosts_timezone": "system",
    "others.lan_transfer": "system",
    "others.system_monitor": "system",
}


# 可选「精简分组」下收纳的同家族次级卡片映射：secondary_tool_id -> primary_workbench_tool_id
WORKBENCH_FAMILIES: dict[str, str] = {
    "dev.json_query_diff": "dev.json_viewer",
    "dev.json_to_code": "dev.json_viewer",
    "dev.http_bench": "dev.http_client",
    "dev.http_probe": "dev.http_client",
    "image.exif": "image.info",
    "image.exif_gps": "image.info",
    "image.wcag_wallpaper": "image.palette",
}

WORKBENCH_FAMILY_LABELS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "dev.json_viewer": (
        "JSON 工作台",
        [
            ("dev.json_viewer", "格式化与树形"),
            ("dev.json_query_diff", "查询与对比"),
            ("dev.json_to_code", "转代码"),
        ],
    ),
    "dev.http_client": (
        "HTTP 套件",
        [
            ("dev.http_client", "请求调试"),
            ("dev.http_bench", "压力测试"),
            ("dev.http_probe", "诊断探测"),
        ],
    ),
    "image.info": (
        "EXIF 与元数据",
        [
            ("image.info", "图片信息"),
            ("image.exif", "隐私清除"),
            ("image.exif_gps", "时间与 GPS"),
        ],
    ),
    "image.palette": (
        "配色与壁纸",
        [
            ("image.palette", "主色提取"),
            ("image.wcag_wallpaper", "对比度与壁纸"),
        ],
    ),
}


def resolve_tool_subgroup(tool_id: str, category_key: str) -> str:
    """获取 tool_id 对应的子分组 key。"""
    if tool_id in TOOL_SUBGROUP_MAP:
        return TOOL_SUBGROUP_MAP[tool_id]
    defaults = {"dev": "encode", "image": "edit", "media": "video", "others": "files"}
    return defaults.get(category_key, "all")


def build_workbench_switch_bar(
    page: Optional[ft.Page],
    current_tool_id: str,
) -> Optional[ft.Container]:
    """若当前工具属于某工作台家族，返回一个紧凑的内部切换 Tab 条（实现一键同家族跳转）。"""
    primary_id = current_tool_id if current_tool_id in WORKBENCH_FAMILY_LABELS else WORKBENCH_FAMILIES.get(current_tool_id)
    if not primary_id or primary_id not in WORKBENCH_FAMILY_LABELS:
        return None
    family_name, members = WORKBENCH_FAMILY_LABELS[primary_id]

    def _go(tid: str) -> None:
        mv = getattr(page, "_main_view", None) or getattr(page, "_main_view_instance", None)
        if mv is not None and hasattr(mv, "_open_tool_by_id"):
            mv._open_tool_by_id(tid)

    btns: list[ft.Control] = [
        ft.Text(family_name, size=11, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT)
    ]
    for tid, lbl in members:
        active = (tid == current_tool_id)
        btns.append(
            ft.Container(
                content=ft.Text(
                    lbl,
                    size=11.5,
                    weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_400,
                    color=ft.Colors.ON_PRIMARY_CONTAINER if active else ft.Colors.ON_SURFACE_VARIANT,
                ),
                padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                border_radius=12,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if active else ft.Colors.TRANSPARENT,
                border=ft.Border.all(
                    0.75,
                    ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if active else ft.Colors.OUTLINE_VARIANT,
                ),
                ink=not active,
                on_click=(None if active else (lambda e, target=tid: _go(target))),
            )
        )
    return ft.Container(
        content=ft.Row(controls=btns, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding.only(bottom=6),
    )


def _contains_handoff_bar(ctrl: Optional[ft.Control], _depth: int = 0) -> bool:
    if ctrl is None or _depth > 14:
        return False
    if getattr(ctrl, "data", None) == "__result_handoff_bar__":
        return True
    child = getattr(ctrl, "content", None)
    if isinstance(child, ft.Control) and _contains_handoff_bar(child, _depth + 1):
        return True
    children = getattr(ctrl, "controls", None)
    if isinstance(children, list):
        for c in children:
            if isinstance(c, ft.Control) and _contains_handoff_bar(c, _depth + 1):
                return True
    return False


def _extract_view_handoff_files(view: object) -> list[Path]:
    for attr in (
        "_last_output_files",
        "output_files",
        "result_files",
        "_output_files",
    ):
        val = getattr(view, attr, None)
        if isinstance(val, (list, tuple)):
            paths = [Path(p) for p in val if p and Path(p).is_file()]
            if paths:
                return paths
    for attr in (
        "_last_output_path",
        "last_output_path",
        "_result_path",
        "result_path",
        "output_path",
        "_last_export_path",
        "_preview_rendered_path",
    ):
        val = getattr(view, attr, None)
        if val:
            p = Path(val)
            if p.is_file():
                return [p]
    sel = getattr(view, "selected_files", None)
    if isinstance(sel, (list, tuple)) and sel:
        paths = [Path(p) for p in sel if p and Path(p).is_file()]
        if paths:
            return paths[:6]
    return []


def _extract_view_handoff_text(view: object) -> str:
    if hasattr(view, "_get_handoff_text") and callable(getattr(view, "_get_handoff_text")):
        try:
            txt = str(view._get_handoff_text() or "").strip()
            if txt:
                return txt
        except Exception:
            pass
    if hasattr(view, "_get_active_config_text") and callable(getattr(view, "_get_active_config_text")):
        try:
            txt = str(view._get_active_config_text() or "").strip()
            if txt:
                return txt
        except Exception:
            pass
    for attr in (
        "ocr_result_text",
        "translated_text",
        "result_text",
        "output_text",
        "current_diff_text",
        "preview_text",
        "output_field",
        "commit_input",
    ):
        val = getattr(view, attr, None)
        if val is None:
            continue
        if isinstance(val, ft.Ref):
            val = val.current
        if isinstance(val, str) and val.strip():
            return val.strip()
        v = getattr(val, "value", None)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def decorate_tool_view(
    page: Optional[ft.Page],
    tool_id: str,
    view: Optional[ft.Control],
) -> bool:
    """为已挂载的工具视图无侵入地补挂「同家族工作台切换条」与「下一步 → 结果流转条」。"""
    if view is None or not tool_id:
        return False
    if getattr(view, "_mtools_decorated_tid", None) == tool_id:
        return False
    body = getattr(view, "content", None)
    if isinstance(body, ft.Stack) and isinstance(body.controls, list):
        body = next((c for c in body.controls if isinstance(c, ft.Column)), None)
    if not isinstance(body, ft.Column) or not isinstance(body.controls, list):
        return False

    setattr(view, "_mtools_decorated_tid", tool_id)
    changed = False

    # 1) 同家族工作台顶部内切条（JSON 3 / HTTP 3 / EXIF 3 / 配色 2）
    wb_bar = build_workbench_switch_bar(page, tool_id)
    if wb_bar is not None:
        wb_bar.data = "__workbench_switch_bar__"
        if not any(getattr(c, "data", None) == "__workbench_switch_bar__" for c in body.controls[:2]):
            body.controls.insert(0, wb_bar)
            changed = True

    # 2) 为已定义推荐链路且尚未自建流转条的高频工具补挂底部「下一步 →」流转条
    try:
        from utils.tool_handoff import RECOMMENDED_HANDOFFS, build_result_handoff_bar

        if tool_id in RECOMMENDED_HANDOFFS and not _contains_handoff_bar(view):
            bar = build_result_handoff_bar(
                page,
                source_tool_id=tool_id,
                get_files=lambda v=view: _extract_view_handoff_files(v),
                get_text=lambda v=view: _extract_view_handoff_text(v),
            )
            # 若底部为动作栏（pinned_action_bar），插在其上方更自然
            insert_at = len(body.controls)
            if body.controls:
                tail = body.controls[-1]
                if getattr(tail, "data", None) == "__pinned_action_bar__" or (
                    isinstance(tail, ft.Container)
                    and isinstance(tail.content, ft.Column)
                    and any(isinstance(x, ft.ProgressBar) for x in tail.content.controls)
                ):
                    insert_at = len(body.controls) - 1
            body.controls.insert(insert_at, bar)
            changed = True
    except Exception:
        pass

    return changed


class CategoryFilterBar(SurfaceContainer):
    """分类页顶部子分组筛选条 + 本页即时过滤框 + 可选『精简工作台』开关（持久化记忆）。"""

    def __init__(
        self,
        category_key: str,
        *,
        on_filter_change: Callable[[str, str, bool], None],
        initial_subgroup: str = "all",
        initial_compact_families: Optional[bool] = None,
        total_count: int = 0,
        supports_compact_families: bool = False,
        config_service=None,
    ) -> None:
        super().__init__(surface_role="card")
        self.category_key = category_key
        self._on_filter_change = on_filter_change
        self._config_service = config_service
        self._compact_cfg_key = f"category_compact_families_{category_key}"
        if initial_compact_families is None and config_service is not None and supports_compact_families:
            try:
                initial_compact_families = bool(config_service.get_config_value(self._compact_cfg_key, False))
            except Exception:
                initial_compact_families = False
        self.active_subgroup: str = initial_subgroup
        self.query_text: str = ""
        self.compact_families: bool = bool(initial_compact_families) and supports_compact_families
        self.supports_compact_families = supports_compact_families

        self._subgroups = CATEGORY_SUBGROUPS.get(category_key, [("all", "全部")])
        self._chip_containers: dict[str, ft.Container] = {}

        chip_controls: list[ft.Control] = []
        for key, label in self._subgroups:
            is_act = (key == self.active_subgroup)
            chip = ft.Container(
                content=ft.Text(
                    label,
                    size=12,
                    weight=ft.FontWeight.W_600 if is_act else ft.FontWeight.W_400,
                    color=ft.Colors.ON_PRIMARY_CONTAINER if is_act else ft.Colors.ON_SURFACE_VARIANT,
                ),
                padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                border_radius=14,
                bgcolor=ft.Colors.PRIMARY_CONTAINER if is_act else ft.Colors.TRANSPARENT,
                border=ft.Border.all(
                    0.75,
                    ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if is_act else ft.Colors.OUTLINE_VARIANT,
                ),
                ink=True,
                on_click=lambda e, k=key: self._select_subgroup(k),
            )
            self._chip_containers[key] = chip
            chip_controls.append(chip)

        self.search_input = workspace_text_field(
            hint_text="筛选本页工具...",
            prefix_icon=ft.Icons.FILTER_LIST_ROUNDED,
            dense=True,
            width=190,
            on_change=self._on_query_change,
        )
        self.count_label = ft.Text(
            f"{total_count} 项",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        right_items: list[ft.Control] = [self.count_label]
        if self.supports_compact_families:
            self.compact_chip = ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(
                            ft.Icons.VIEW_COMPACT_OUTLINED,
                            size=14,
                            color=ft.Colors.PRIMARY if self.compact_families else ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        ft.Text(
                            "工作台精简" if self.compact_families else "全部平铺",
                            size=11,
                            color=ft.Colors.PRIMARY if self.compact_families else ft.Colors.ON_SURFACE_VARIANT,
                        ),
                    ],
                    spacing=3,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                border_radius=12,
                bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY) if self.compact_families else ft.Colors.TRANSPARENT,
                border=ft.Border.all(
                    0.75,
                    ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if self.compact_families else ft.Colors.OUTLINE_VARIANT,
                ),
                tooltip="将同家族小工具（JSON / HTTP / EXIF / 配色）合并为精简工作台入口",
                ink=True,
                on_click=self._toggle_compact_families,
            )
            right_items.append(self.compact_chip)
        else:
            self.compact_chip = None
        right_items.append(self.search_input)

        self.padding = ft.Padding.symmetric(horizontal=10, vertical=7)
        self.border_radius = 12
        self.border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
        self.content = ft.Row(
            controls=[
                ft.Row(
                    controls=chip_controls,
                    wrap=True,
                    spacing=6,
                    run_spacing=6,
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=right_items,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _refresh_chip_styles(self) -> None:
        for key, chip in self._chip_containers.items():
            is_act = (key == self.active_subgroup)
            chip.bgcolor = ft.Colors.PRIMARY_CONTAINER if is_act else ft.Colors.TRANSPARENT
            chip.border = ft.Border.all(
                0.75,
                ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if is_act else ft.Colors.OUTLINE_VARIANT,
            )
            txt = chip.content
            if isinstance(txt, ft.Text):
                txt.weight = ft.FontWeight.W_600 if is_act else ft.FontWeight.W_400
                txt.color = ft.Colors.ON_PRIMARY_CONTAINER if is_act else ft.Colors.ON_SURFACE_VARIANT

        if self.compact_chip is not None and isinstance(self.compact_chip.content, ft.Row):
            icon_ctrl, text_ctrl = self.compact_chip.content.controls
            color = ft.Colors.PRIMARY if self.compact_families else ft.Colors.ON_SURFACE_VARIANT
            icon_ctrl.color = color
            text_ctrl.color = color
            text_ctrl.value = "工作台精简" if self.compact_families else "全部平铺"
            self.compact_chip.bgcolor = (
                ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY) if self.compact_families else ft.Colors.TRANSPARENT
            )
            self.compact_chip.border = ft.Border.all(
                0.75,
                ft.Colors.with_opacity(0.35, ft.Colors.PRIMARY) if self.compact_families else ft.Colors.OUTLINE_VARIANT,
            )

    def _select_subgroup(self, key: str) -> None:
        if key == self.active_subgroup:
            return
        self.active_subgroup = key
        self._refresh_chip_styles()
        self._on_filter_change(self.active_subgroup, self.query_text, self.compact_families)

    def _on_query_change(self, e) -> None:
        self.query_text = str(getattr(e.control, "value", "") or "").strip()
        self._on_filter_change(self.active_subgroup, self.query_text, self.compact_families)

    def _toggle_compact_families(self, e=None) -> None:
        self.compact_families = not self.compact_families
        if self._config_service is not None and self.supports_compact_families:
            try:
                self._config_service.set_config_value(self._compact_cfg_key, self.compact_families)
            except Exception:
                pass
        self._refresh_chip_styles()
        self._on_filter_change(self.active_subgroup, self.query_text, self.compact_families)

    def set_match_count(self, visible_count: int, total_count: int) -> None:
        self.count_label.value = (
            f"{visible_count} 项" if visible_count == total_count else f"{visible_count}/{total_count} 项"
        )


def apply_category_grid_filter(
    grid: ft.ResponsiveRow,
    *,
    category_key: str,
    subgroup: str = "all",
    query: str = "",
    compact_families: bool = False,
) -> tuple[int, int]:
    """原地过滤 tool_grid 中的卡片可见性，返回 (可见数, 总数)。不销毁重建任何控件或 dropzone。"""
    q = (query or "").strip().lower()
    visible_n = 0
    total_n = 0
    for wrapper in grid.controls:
        card = wrapper
        while card is not None and not hasattr(card, "card_title"):
            card = getattr(card, "content", None)
        if card is None:
            continue
        total_n += 1
        tid = getattr(card, "tool_id", None) or getattr(card, "card_key", None) or ""
        title = str(getattr(card, "card_title", "") or "")
        desc = str(getattr(card, "card_description", "") or "")

        show = True
        if subgroup and subgroup != "all":
            show = resolve_tool_subgroup(tid, category_key) == subgroup
        if show and q:
            hay = f"{title} {desc} {tid}".lower()
            meta = get_tool(tid)
            if meta is not None and meta.keywords:
                hay += " " + " ".join(meta.keywords).lower()
            show = q in hay
        if show and compact_families and not q and tid in WORKBENCH_FAMILIES:
            show = False

        # 若处于精简工作台模式，把主卡片标题临时展示为家族名提示
        if tid in WORKBENCH_FAMILY_LABELS and hasattr(card, "title_text"):
            fam_name, members = WORKBENCH_FAMILY_LABELS[tid]
            if compact_families and not q:
                card.title_text.value = f"{fam_name} ({len(members)})"
            else:
                card.title_text.value = title

        wrapper.visible = show
        if show:
            visible_n += 1
    return visible_n, total_n


# ==================== 已打开工具多标签工作台栏 ====================
class OpenToolTabsBar(SurfaceContainer):
    """在顶栏下方展示当前已打开/保活的工具标签，支持秒切与关闭释放。"""

    def __init__(
        self,
        *,
        on_select: Callable[[str], None],
        on_close: Callable[[str], None],
        on_close_all: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(surface_role="panel")
        self._on_select = on_select
        self._on_close = on_close
        self._on_close_all = on_close_all
        self._last_sig: Optional[tuple] = None
        self.visible = False
        self.height = 32
        self.padding = ft.Padding.symmetric(horizontal=8, vertical=2)
        self.border = ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT))
        self._tabs_row = ft.Row(
            controls=[],
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            expand=True,
        )
        self._close_all_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED,
            icon_size=14,
            tooltip="关闭所有标签（保留运行中任务）",
            on_click=lambda e: self._on_close_all() if self._on_close_all else None,
            style=ft.ButtonStyle(padding=2),
            width=24,
            height=24,
        )
        self.content = ft.Row(
            controls=[
                ft.Icon(ft.Icons.TAB_ROUNDED, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                self._tabs_row,
                self._close_all_btn,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def sync_tabs(self, tabs: list[dict], active_tool_id: str = "") -> bool:
        """同步标签列表；每项含 tool_id, name, icon, status ('idle'|'running'|'done'|'pinned')。返回是否有变化。"""
        sig = (
            active_tool_id,
            tuple((t["tool_id"], t["name"], t.get("status", "idle")) for t in tabs),
        )
        if sig == self._last_sig:
            return False
        self._last_sig = sig

        if not tabs:
            self.visible = False
            self._tabs_row.controls = []
            return True

        self.visible = True
        items: list[ft.Control] = []
        for t in tabs:
            tid = t["tool_id"]
            is_act = (tid == active_tool_id)
            st = t.get("status", "idle")
            dot_color = (
                ft.Colors.GREEN if st == "running"
                else ft.Colors.PRIMARY if st == "done"
                else ft.Colors.SECONDARY if st == "pinned"
                else None
            )
            icon_val = getattr(ft.Icons, str(t.get("icon") or "EXTENSION"), ft.Icons.EXTENSION)
            row_ctrls: list[ft.Control] = []
            if dot_color is not None:
                row_ctrls.append(ft.Container(width=6, height=6, border_radius=3, bgcolor=dot_color))
            else:
                row_ctrls.append(
                    ft.Icon(
                        icon_val,
                        size=13,
                        color=ft.Colors.PRIMARY if is_act else ft.Colors.ON_SURFACE_VARIANT,
                    )
                )
            row_ctrls.append(
                ft.Text(
                    t["name"],
                    size=11.5,
                    weight=ft.FontWeight.W_600 if is_act else ft.FontWeight.W_400,
                    color=ft.Colors.ON_SURFACE if is_act else ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
            )
            row_ctrls.append(
                ft.Container(
                    content=ft.Icon(ft.Icons.CLOSE, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    width=16,
                    height=16,
                    border_radius=8,
                    alignment=ft.Alignment.CENTER,
                    tooltip="关闭此标签",
                    on_click=lambda e, target=tid: self._on_close(target),
                )
            )
            items.append(
                ft.Container(
                    content=ft.Row(row_ctrls, spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    height=24,
                    padding=ft.Padding.only(left=8, right=4),
                    border_radius=7,
                    bgcolor=(
                        ft.Colors.with_opacity(0.18, ft.Colors.PRIMARY)
                        if is_act
                        else ft.Colors.with_opacity(0.06, ft.Colors.ON_SURFACE)
                    ),
                    border=ft.Border.all(
                        0.85,
                        ft.Colors.with_opacity(0.50, ft.Colors.PRIMARY)
                        if is_act
                        else ft.Colors.OUTLINE_VARIANT,
                    ),
                    ink=True,
                    on_click=lambda e, target=tid: self._on_select(target),
                )
            )
        self._tabs_row.controls = items
        return True


# ==================== 全局拖放智能识别路由 ====================
_EXT_TOOL_SUGGESTIONS: list[tuple[set[str], list[tuple[str, str]]]] = [
    (
        {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif", ".heic", ".heif"},
        [
            ("image.compress", "极速减小体积"),
            ("image.ocr", "离线 OCR 识字"),
            ("image.background", "AI 智能抠图"),
            ("image.screenshot_beautify", "截图美化"),
            ("others.invoice_extractor", "发票识别汇总"),
            ("others.screen_pin", "屏幕置顶贴图"),
            ("image.scroll_stitch", "长截图拼接"),
            ("image.format", "转换图片格式"),
        ],
    ),
    (
        {".gif"},
        [
            ("image.gif", "调速 / 倒放 / 转 MP4"),
            ("image.watermark_remove", "GIF 去水印"),
            ("image.compress", "压缩优化"),
        ],
    ),
    (
        {".pdf"},
        [
            ("others.pdf_tool", "合并 / 压缩 / OCR / 签章 / 对比"),
            ("others.invoice_extractor", "批量识别发票导出 Excel"),
            ("others.file_encrypt", "AES-256 加密保险箱"),
            ("others.fulltext_search", "全文搜索内容"),
        ],
    ),
    (
        {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts"},
        [
            ("video.compress", "视频压瘦身"),
            ("audio.to_text", "生成文字 / SRT 字幕"),
            ("video.subtitle", "视频压制双语字幕"),
            ("video.trim_merge", "剪辑与合并"),
            ("video.to_gif", "转 GIF 动图"),
            ("video.enhance", "AI 视频超分"),
        ],
    ),
    (
        {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma"},
        [
            ("audio.to_text", "语音转文字"),
            ("audio.vocal_extraction", "人声伴奏分离"),
            ("audio.compress", "音频压缩"),
            ("audio.format", "格式转换"),
            ("audio.edit", "剪辑与标准化"),
        ],
    ),
    (
        {".xlsx", ".xls", ".csv"},
        [
            ("others.excel_tool", "预览 / 转换 / 合并拆分"),
            ("others.data_chart", "生成离线统计图表"),
            ("dev.csv_tool", "CSV 清洗与转换"),
        ],
    ),
    (
        {".docx", ".doc"},
        [
            ("others.docx_tool", "Word 文档工具"),
            ("others.translate", "文本翻译"),
            ("others.pii_redact", "敏感信息脱敏"),
        ],
    ),
    (
        {".pptx", ".epub"},
        [("others.pptx_epub_tool", "提取 Markdown / 导出原图")],
    ),
    (
        {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz"},
        [
            ("others.archive_tool", "预览 / 解压 / 密码找回"),
            ("others.file_hash", "计算哈希校验"),
        ],
    ),
    (
        {".json", ".har"},
        [
            ("dev.json_viewer", "JSON 树形查看与校验"),
            ("dev.har_analyzer", "HAR 抓包瀑布流分析"),
            ("dev.json_to_code", "生成类型代码"),
        ],
    ),
    (
        {".yaml", ".yml", ".conf"},
        [
            ("dev.infra_config_tool", "Nginx / Compose 体检"),
            ("dev.format_convert", "YAML / JSON / TOML 互转"),
        ],
    ),
    (
        {".sql", ".db", ".sqlite", ".sqlite3"},
        [
            ("dev.sqlite_viewer", "可视化数据库管理"),
            ("dev.sql_formatter", "SQL 格式化"),
        ],
    ),
    (
        {".log", ".txt", ".md"},
        [
            ("dev.log_analyzer", "流式日志分析"),
            ("dev.markdown_viewer", "Markdown 编辑器"),
            ("others.translate", "多引擎文本翻译"),
            ("others.pii_redact", "敏感信息脱敏"),
        ],
    ),
]


def match_tools_for_files(files: list[Path], limit: int = 6) -> list[dict]:
    """根据拖入文件扩展名智能推荐最匹配的目标工具列表。"""
    exts = {Path(f).suffix.lower() for f in (files or []) if f}
    results: list[dict] = []
    seen: set[str] = set()

    for ext_set, candidates in _EXT_TOOL_SUGGESTIONS:
        if exts & ext_set:
            for tid, reason in candidates:
                if tid in seen:
                    continue
                meta = get_tool(tid)
                if meta is None:
                    continue
                seen.add(tid)
                results.append({
                    "tool_id": tid,
                    "name": meta.name,
                    "icon": meta.icon,
                    "category": meta.category,
                    "reason": reason,
                })
                if len(results) >= limit:
                    return results

    # 通用兜底工具
    for tid, reason in [
        ("others.batch_rename", "批量重命名"),
        ("others.file_encrypt", "加密保险箱"),
        ("others.file_hash", "计算哈希"),
        ("others.lan_transfer", "局域网快传"),
    ]:
        if tid in seen:
            continue
        meta = get_tool(tid)
        if meta is None:
            continue
        seen.add(tid)
        results.append({
            "tool_id": tid,
            "name": meta.name,
            "icon": meta.icon,
            "category": meta.category,
            "reason": reason,
        })
        if len(results) >= limit:
            break
    return results


def show_smart_drop_dialog(
    page: ft.Page,
    files: list[Path],
    on_pick_tool: Callable[[str, list[Path]], None],
) -> Optional[ft.AlertDialog]:
    """弹出半透明智能拖放动作选择面板，松手后一键带文件直达匹配工具。"""
    if page is None or not files:
        return None
    matches = match_tools_for_files(files, limit=6)
    file_preview = "、".join(Path(f).name for f in files[:3])
    if len(files) > 3:
        file_preview += f" 等 {len(files)} 个文件"

    def _pick(tid: str) -> None:
        try:
            page.pop_dialog()
        except Exception:
            pass
        on_pick_tool(tid, files)

    def _close(_=None) -> None:
        try:
            page.pop_dialog()
        except Exception:
            pass

    tiles: list[ft.Control] = []
    for item in matches:
        icon_val = getattr(ft.Icons, str(item["icon"] or "EXTENSION"), ft.Icons.EXTENSION)
        tiles.append(
            SurfaceContainer(
                surface_role="card",
                content=ft.Row(
                    [
                        ft.Container(
                            content=ft.Icon(icon_val, size=20, color=ft.Colors.PRIMARY),
                            width=36,
                            height=36,
                            border_radius=9,
                            bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Column(
                            [
                                ft.Text(item["name"], size=13, weight=ft.FontWeight.W_600),
                                ft.Text(item["reason"], size=11, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        status_pill(item["category"], tone="neutral"),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                border_radius=10,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                ink=True,
                on_click=lambda e, target=item["tool_id"]: _pick(target),
            )
        )

    dlg = workspace_dialog(
        page,
        title="选择要执行的处理",
        icon=ft.Icons.FILE_OPEN_OUTLINED,
        width=500,
        content=ft.Column(
            controls=[
                ft.Text(f"已识别：{file_preview}", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Column(controls=tiles, spacing=8, tight=True),
            ],
            spacing=10,
            tight=True,
        ),
        actions=[ft.TextButton("取消", on_click=_close)],
        on_close=_close,
    )
    try:
        page.show_dialog(dlg)
    except Exception:
        pass
    return dlg
