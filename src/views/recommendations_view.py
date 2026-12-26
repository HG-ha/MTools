# -*- coding: utf-8 -*-
"""推荐视图模块。

包含「置顶常用」「最近使用 / 智能推荐」「一键场景模板」三段式桌面工作台首页。
"""

import sys
from typing import Optional, List

import flet as ft

from components import FeatureCard
from components.surface import SurfaceContainer
from components.workspace_ui import status_pill, tool_grid, tool_grid_index
from constants import (
    NAVIGATION_RAIL_WIDTH,
    PADDING_LARGE,
    PADDING_MEDIUM,
    PADDING_SMALL,
)
from services import ConfigService
from utils import get_all_tools, get_tool
from utils.file_utils import wrap_dropzone


_SCENARIO_SHORTCUTS: list[dict] = [
    {
        "title": "截图去隐私美化",
        "subtitle": "人脸/文字打码 → 美化 → 贴图",
        "icon": ft.Icons.AUTO_AWESOME_MOSAIC,
        "tool_id": "image.screenshot_beautify",
        "chain": "隐私打码 · 美化 · 压缩",
    },
    {
        "title": "视频压字幕瘦身",
        "subtitle": "录屏/视频 → 生成字幕 → 压体积",
        "icon": ft.Icons.SUBTITLES_OUTLINED,
        "tool_id": "video.subtitle",
        "chain": "字幕 · 压制 · 压缩",
    },
    {
        "title": "扫描文档转可搜索 PDF",
        "subtitle": "PDF OCR 双层文字 · 电子签章 · 压缩",
        "icon": ft.Icons.DOCUMENT_SCANNER_OUTLINED,
        "tool_id": "others.pdf_tool",
        "chain": "OCR · 签章 · 对比",
    },
    {
        "title": "发票识别汇总 Excel",
        "subtitle": "批量 OCR 解析税号金额并去重导出",
        "icon": ft.Icons.RECEIPT_LONG_OUTLINED,
        "tool_id": "others.invoice_extractor",
        "chain": "识别 · 查重 · 汇总",
    },
    {
        "title": "实时会议纪要",
        "subtitle": "麦克风离线转写 · AI 提炼待办提醒",
        "icon": ft.Icons.RECORD_VOICE_OVER_OUTLINED,
        "tool_id": "audio.live_transcribe",
        "chain": "听写 · 纪要 · 提醒",
    },
    {
        "title": "线上接口与服务排查",
        "subtitle": "HTTP 套件 · MTR 追踪 · Docker 面板",
        "icon": ft.Icons.TROUBLESHOOT_ROUNDED,
        "tool_id": "dev.http_client",
        "chain": "接口 · 路由 · 容器",
    },
]


class RecommendationsView(ft.Container):
    """推荐视图类：置顶常用 + 最近使用/智能推荐 + 场景快捷入口。"""

    _keep_mounted: bool = True

    def is_isolated(self) -> bool:
        return True

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_tool_click: Optional[callable] = None,
    ) -> None:
        super().__init__()
        self._saved_page: ft.Page = page
        self.config_service: ConfigService = config_service if config_service else ConfigService()
        self.on_tool_click_handler: Optional[callable] = on_tool_click

        self.expand: bool = True
        self._scroll_offset_y = 0
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self._last_state_sig: Optional[tuple] = None
        self._build_ui()

    def _get_pinned_ids(self) -> List[str]:
        pinned = list(self.config_service.get_pinned_tools())
        if sys.platform != "win32":
            pinned = [tid for tid in pinned if tid != "others.windows_update"]
        return [tid for tid in pinned if get_tool(tid) is not None]

    def _get_recent_ids(self, exclude: set[str], limit: int = 8) -> List[str]:
        if hasattr(self.config_service, "get_recent_tools"):
            raw_recent = list(self.config_service.get_recent_tools(limit=16))
        else:
            raw_recent = []
        out: List[str] = []
        for tid in raw_recent:
            if tid in exclude:
                continue
            if sys.platform != "win32" and tid == "others.windows_update":
                continue
            if get_tool(tid) is not None:
                out.append(tid)
            if len(out) >= limit:
                break
        return out

    def _get_frequent_or_default_ids(self, exclude: set[str], limit: int = 8) -> List[str]:
        tool_usage_count = self.config_service.get_config_value("tool_usage_count", {})
        recommended_tool_ids: List[str] = []
        if tool_usage_count:
            sorted_tools = sorted(tool_usage_count.items(), key=lambda x: x[1], reverse=True)
            name_to_id = {m.name: m.tool_id for m in get_all_tools()}
            for name, _ in sorted_tools:
                tid = name_to_id.get(name)
                if not tid or tid in exclude:
                    continue
                if sys.platform != "win32" and tid == "others.windows_update":
                    continue
                if tid not in recommended_tool_ids:
                    recommended_tool_ids.append(tid)
                if len(recommended_tool_ids) >= limit:
                    break
        if not recommended_tool_ids:
            defaults = [
                "image.compress",
                "video.compress",
                "others.pdf_tool",
                "others.screen_pin",
                "dev.json_viewer",
                "dev.git_workbench",
                "audio.live_transcribe",
                "others.invoice_extractor",
            ]
            recommended_tool_ids = [
                tid for tid in defaults if tid not in exclude and get_tool(tid) is not None
            ][:limit]
        return recommended_tool_ids

    def _get_recommended_tool_ids(self) -> List[str]:
        """保留向后兼容方法：返回当前首页展示的合并 tool_id 顺序。"""
        pinned = self._get_pinned_ids()
        recent = self._get_recent_ids(set(pinned), limit=6)
        freq = self._get_frequent_or_default_ids(set(pinned) | set(recent), limit=6)
        return pinned + recent + freq

    def _build_section_header(self, icon, title: str, badge_text: str = "") -> ft.Row:
        controls: list[ft.Control] = [
            ft.Icon(icon, size=15, color=ft.Colors.PRIMARY),
            ft.Text(title, size=13, weight=ft.FontWeight.W_600),
        ]
        if badge_text:
            controls.append(status_pill(badge_text, tone="neutral"))
        return ft.Row(controls=controls, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _build_scenario_row(self) -> ft.ResponsiveRow:
        cards: list[ft.Control] = []
        for item in _SCENARIO_SHORTCUTS:
            tid = item["tool_id"]
            card = SurfaceContainer(
                surface_role="card",
                content=ft.Row(
                    [
                        ft.Container(
                            content=ft.Icon(item["icon"], size=18, color=ft.Colors.PRIMARY),
                            width=34,
                            height=34,
                            border_radius=9,
                            bgcolor=ft.Colors.with_opacity(0.12, ft.Colors.PRIMARY),
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Column(
                            [
                                ft.Text(item["title"], size=12.5, weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(item["subtitle"], size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Icon(ft.Icons.ARROW_FORWARD_IOS_ROUNDED, size=11, color=ft.Colors.OUTLINE),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=11, vertical=9),
                border_radius=10,
                border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                ink=True,
                on_click=lambda e, target=tid: self._on_tool_click(target),
                col={"xs": 12, "sm": 6, "lg": 4},
            )
            cards.append(card)
        return ft.ResponsiveRow(controls=cards, spacing=10, run_spacing=10)

    def _build_sections(self) -> list[ft.Control]:
        pinned_ids = self._get_pinned_ids()
        recent_ids = self._get_recent_ids(set(pinned_ids), limit=6)
        freq_ids = self._get_frequent_or_default_ids(set(pinned_ids) | set(recent_ids), limit=6)
        self._rendered_tool_ids = list(pinned_ids) + list(recent_ids) + list(freq_ids)
        self._last_state_sig = (tuple(pinned_ids), tuple(recent_ids), tuple(freq_ids))

        sections: list[ft.Control] = []

        # 1) 置顶常用
        if pinned_ids:
            sections.append(self._build_section_header(ft.Icons.PUSH_PIN_ROUNDED, "置顶常用", f"{len(pinned_ids)} 项"))
            sections.append(
                tool_grid(
                    controls=self._build_tool_cards(pinned_ids),
                    wrap=True,
                    spacing=PADDING_LARGE,
                    run_spacing=PADDING_LARGE,
                    alignment=ft.MainAxisAlignment.START,
                )
            )

        # 2) 最近使用
        if recent_ids:
            sections.append(self._build_section_header(ft.Icons.HISTORY_ROUNDED, "最近使用", f"{len(recent_ids)} 项"))
            sections.append(
                tool_grid(
                    controls=self._build_tool_cards(recent_ids),
                    wrap=True,
                    spacing=PADDING_LARGE,
                    run_spacing=PADDING_LARGE,
                    alignment=ft.MainAxisAlignment.START,
                )
            )

        # 3) 常用推荐 / 智能推荐
        if freq_ids:
            has_hist = bool(self.config_service.get_config_value("tool_usage_count", {}))
            sections.append(
                self._build_section_header(
                    ft.Icons.AUTO_AWESOME_OUTLINED,
                    "高频推荐" if has_hist else "精选入门",
                    "支持拖入文件直达",
                )
            )
            sections.append(
                tool_grid(
                    controls=self._build_tool_cards(freq_ids),
                    wrap=True,
                    spacing=PADDING_LARGE,
                    run_spacing=PADDING_LARGE,
                    alignment=ft.MainAxisAlignment.START,
                )
            )

        # 4) 一键场景模板
        sections.append(self._build_section_header(ft.Icons.ROUTE_ROUNDED, "快捷场景入口", "直达高频工作流"))
        sections.append(self._build_scenario_row())

        return sections

    def _build_ui(self) -> None:
        self.key = "recommendations_page"
        self.content = ft.Column(
            controls=self._build_sections(),
            scroll=ft.ScrollMode.AUTO,
            on_scroll=lambda e: setattr(self, "_scroll_offset_y", e.pixels or 0),
            horizontal_alignment=ft.CrossAxisAlignment.START,
            alignment=ft.MainAxisAlignment.START,
            expand=True,
            width=float("inf"),
            spacing=12,
        )

    def _build_tool_cards(self, tool_ids: list) -> list:
        pinned_tools = set(self.config_service.get_pinned_tools())
        cards = []
        for tool_id in tool_ids:
            tool_meta = get_tool(tool_id)
            if not tool_meta:
                continue
            icon = getattr(ft.Icons, tool_meta.icon, ft.Icons.HELP_OUTLINE)
            card = FeatureCard(
                icon=icon,
                title=tool_meta.name,
                description=tool_meta.description,
                on_click=lambda e, tid=tool_id: self._on_tool_click(tid),
                gradient_colors=tool_meta.gradient_colors,
                tool_id=tool_id,
                is_pinned=tool_id in pinned_tools,
                on_pin_change=self._on_pin_change,
            )
            wrapped = wrap_dropzone(
                card,
                on_dropped=lambda e, tid=tool_id: self._on_card_drop(e, tid),
            )
            cards.append(wrapped)
        return cards

    def _on_pin_change(self, tool_id: str, is_pinned: bool) -> None:
        if is_pinned:
            self.config_service.pin_tool(tool_id)
            self._show_snackbar("已置顶到首页")
        else:
            self.config_service.unpin_tool(tool_id)
            self._show_snackbar("已取消置顶")
        self.refresh()

    def _on_card_drop(self, e, tool_id: str) -> None:
        from utils.file_utils import dropped_file_paths

        files = dropped_file_paths(e)
        if not files or not self.on_tool_click_handler:
            return
        self._saved_page._pending_drop_files = files
        self._saved_page._pending_tool_id = tool_id
        self.on_tool_click_handler(tool_id)

    def _on_tool_click(self, tool_id: str) -> None:
        if self.on_tool_click_handler:
            self.on_tool_click_handler(tool_id)

    def refresh(self) -> None:
        pinned_ids = self._get_pinned_ids()
        recent_ids = self._get_recent_ids(set(pinned_ids), limit=6)
        freq_ids = self._get_frequent_or_default_ids(set(pinned_ids) | set(recent_ids), limit=6)
        sig = (tuple(pinned_ids), tuple(recent_ids), tuple(freq_ids))
        if sig == self._last_state_sig:
            return
        if hasattr(self, "content") and isinstance(self.content, ft.Column):
            self.content.controls = self._build_sections()
            try:
                if getattr(self, "page", None) is not None:
                    self.update()
            except Exception:
                pass

    def handle_dropped_files_at(self, files: list, x: int, y: int) -> None:
        if not files or not self.on_tool_click_handler or not self._saved_page:
            return
        tool_ids = list(getattr(self, "_rendered_tool_ids", None) or self._get_current_tool_ids())
        if not tool_ids:
            self._show_snackbar("暂无推荐工具")
            return
        nav_width = NAVIGATION_RAIL_WIDTH
        title_height = 32
        local_x = x - nav_width - PADDING_MEDIUM
        local_y = y - title_height - PADDING_MEDIUM + self._scroll_offset_y
        if local_x < 0 or local_y < 0:
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        win_obj = getattr(self._saved_page, "window", None)
        window_width = getattr(win_obj, "width", None) or getattr(self._saved_page, "width", None) or 1000
        content_width = window_width - nav_width - PADDING_MEDIUM * 2
        index = tool_grid_index(window_width, content_width, local_x, local_y)
        if index < 0 or index >= len(tool_ids):
            self._show_snackbar("请将文件拖放到工具卡片上")
            return
        tool_id = tool_ids[index]
        self._saved_page._pending_drop_files = files
        self._saved_page._pending_tool_id = tool_id
        self.on_tool_click_handler(tool_id)

    def _get_current_tool_ids(self) -> List[str]:
        return self._get_recommended_tool_ids()

    def _show_snackbar(self, message: str) -> None:
        if not self._saved_page:
            return
        self._saved_page.show_dialog(ft.SnackBar(content=ft.Text(message), duration=2500))
