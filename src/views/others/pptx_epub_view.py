# -*- coding: utf-8 -*-
"""PPT 与电子书工具视图（零新增依赖，支持 .pptx / .epub 透视转 Markdown、内嵌原图提取、Markdown 大纲生成 .pptx）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.pptx_epub_service import PptxEpubService
from utils.file_utils import get_directory_path, pick_files, save_file
from utils.tool_handoff import send_to_tool


_SAMPLE_MD_OUTLINE = """# 季度技术架构演进汇报
- 研发效能与基础设施组
- 零外部依赖 · 高性能桌面端工程实践

## 核心成果概览
- 全量 123 个双栏与多栏工具统一升级可拖拽自由分栏
- Redis / SQL / SSH / 科学计算升级为有状态交互式控制台
- 新增 6 款高价值零依赖开发与文档生产力工具

## 稳定性与质量保障
- 覆盖 115+ 视图的自动化 Flutter 布局约束静态与实例化审计
- 970x664 桌面标准态与 700x564 紧凑窄屏双尺寸真机截图验收
- 全链路离线运行，零新增第三方包体积膨胀
"""


class PptxEpubView(ft.Container):
    """免装 Office / 阅读器透视 .pptx 演示文稿与 .epub 电子书，并支持 Markdown 一键生成 .pptx。"""

    SUPPORTED_EXTENSIONS = {".pptx", ".epub"}

    def __init__(
        self,
        page: ft.Page,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(
            expand=True,
            padding=ft.Padding.only(
                left=PADDING_MEDIUM,
                right=PADDING_MEDIUM,
                top=PADDING_MEDIUM,
                bottom=PADDING_MEDIUM,
            ),
        )
        self._page = page
        self.on_back = on_back
        self.service = PptxEpubService()

        self._active_tab = "inspect"
        self._doc: Optional[dict[str, Any]] = None
        self._selected_sec_idx: int = -1  # -1 表示展示全文 Markdown

        self._build_ui()

    def _safe_update(self) -> None:
        try:
            if getattr(self, "_page", None) is not None and type(self._page).__name__ != "MagicMock":
                self.update()
        except Exception:
            pass

    def _show_snack(self, text: str, *, error: bool = False) -> None:
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2200,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack("已复制到剪贴板")

    def _build_ui(self) -> None:
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("inspect", "文档透视与转 MD", ft.Icons.MENU_BOOK_OUTLINED),
                ("media", "提取内嵌素材", ft.Icons.COLLECTIONS_OUTLINED),
                ("generate", "MD 生成 PPTX", ft.Icons.SLIDESHOW_OUTLINED),
            ],
            "inspect",
            self._on_switch_tab,
        )

        header = tool_header(
            "PPT 与电子书",
            "",
            lambda _: self._on_back_click(),
            actions=[self.mode_tabs],
        )

        # ══════════════════════════════════════════════
        # Tab 1: 文档透视与转 Markdown (.pptx / .epub)
        # ══════════════════════════════════════════════
        self.kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True, visible=False)

        inspect_toolbar = ft.Row(
            [
                ft.Button(
                    content="打开文档",
                    icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                    on_click=lambda _: self._page.run_task(self._on_pick_doc),
                ),
                ft.OutlinedButton(
                    content="全文",
                    icon=ft.Icons.ARTICLE_OUTLINED,
                    on_click=lambda _: self._select_section(-1),
                ),
                ft.Container(expand=True),
                ft.OutlinedButton(
                    content="复制 MD",
                    icon=ft.Icons.COPY,
                    on_click=lambda _: self._page.run_task(self._copy_text, self._current_md_text()),
                ),
                ft.OutlinedButton(
                    content="导出 .md",
                    icon=ft.Icons.SAVE_ALT,
                    on_click=lambda _: self._page.run_task(self._on_export_md),
                ),
                ft.TextButton(
                    content="MD 预览",
                    icon=ft.Icons.OPEN_IN_NEW,
                    on_click=self._on_handoff_markdown_viewer,
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.outline_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.UPLOAD_FILE_OUTLINED,
                    "打开或拖入 .pptx / .epub 文件",
                    "按真实放映页序或电子书章节顺序提取正文、表格与演讲者备注",
                    on_click=lambda _: self._page.run_task(self._on_pick_doc),
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.md_preview_tf = workspace_text_field(
            label="提取出的结构化 Markdown（可直接复制喂给大模型或保存归档）",
            hint_text="加载 .pptx 或 .epub 后将在此显示清洗后的标题、列表、表格与演讲者备注...",
            multiline=True,
            read_only=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )

        inspect_split = ResizableSplitRow(
            left=workspace_panel(self.outline_col, expand=True, padding=10),
            right=workspace_panel(self.md_preview_tf, expand=True, padding=10),
            initial_ratio=0.35,
            min_left_px=210,
            min_right_px=280,
            expand=True,
        )

        self.inspect_container = ft.Column(
            [self.kpi_row, inspect_toolbar, inspect_split],
            spacing=8,
            expand=True,
        )

        # ══════════════════════════════════════════════
        # Tab 2: 无损提取内嵌原图与音视频素材
        # ══════════════════════════════════════════════
        self.media_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.IMAGE_SEARCH_OUTLINED,
                    "尚未加载包含内嵌素材的文档",
                    "请先在上方或点击「选择 PPTX / EPUB」加载文件，即可一键无损提取全部高清原图与音视频",
                    on_click=lambda _: self._page.run_task(self._on_pick_doc),
                    expand=True,
                )
            ],
            spacing=5,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.media_container = ft.Column(
            [
                ft.Row(
                    [
                        ft.Button(
                            content="选择 PPTX / EPUB",
                            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                            on_click=lambda _: self._page.run_task(self._on_pick_doc),
                        ),
                        ft.Container(expand=True),
                        ft.Button(
                            content="批量导出全部素材到文件夹",
                            icon=ft.Icons.DOWNLOAD_FOR_OFFLINE_OUTLINED,
                            on_click=lambda _: self._page.run_task(self._on_extract_all_media),
                        ),
                    ],
                    spacing=8,
                ),
                workspace_panel(self.media_list_col, expand=True, padding=10),
            ],
            spacing=8,
            expand=True,
            visible=False,
        )

        # ══════════════════════════════════════════════
        # Tab 3: Markdown 大纲一键生成 16:9 .pptx
        # ══════════════════════════════════════════════
        self.outline_editor = workspace_text_field(
            label="Markdown 幻灯片大纲（# 封面主标题，## 分页标题，- 要点）",
            hint_text="# 演示文稿主标题\n- 汇报人 / 副标题\n\n## 第一页标题\n- 要点一\n- 要点二",
            multiline=True,
            expand=True,
            on_change=lambda _: self._render_slide_preview(),
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        self.slide_preview_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.SLIDESHOW_OUTLINED,
                    "输入左侧 Markdown 大纲实时预览幻灯片结构",
                    "点击上方「填入示例大纲」可快速体验标准 16:9 宽屏 PPTX 生成效果",
                    expand=True,
                )
            ],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.slide_count_pill = status_pill("0 页幻灯片", tone="info")

        gen_split = ResizableSplitRow(
            left=workspace_panel(self.outline_editor, expand=True, padding=10),
            right=workspace_panel(self.slide_preview_col, expand=True, padding=10),
            initial_ratio=0.50,
            min_left_px=240,
            min_right_px=240,
            expand=True,
        )

        self.generate_container = ft.Column(
            [
                ft.Row(
                    [
                        ft.OutlinedButton(
                            content="填入示例大纲",
                            icon=ft.Icons.AUTO_AWESOME_OUTLINED,
                            on_click=self._on_fill_sample_outline,
                        ),
                        ft.OutlinedButton(
                            content="清空",
                            icon=ft.Icons.CLEAR,
                            on_click=self._on_clear_outline,
                        ),
                        self.slide_count_pill,
                        ft.Container(expand=True),
                        ft.Button(
                            content="导出 .pptx 演示文稿",
                            icon=ft.Icons.PRESENT_TO_ALL,
                            on_click=lambda _: self._page.run_task(self._on_export_pptx),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                gen_split,
            ],
            spacing=8,
            expand=True,
            visible=False,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                self.inspect_container,
                self.media_container,
                self.generate_container,
            ],
            spacing=0,
            expand=True,
        )

    # ── 文件接入、拖拽与跨工具流转 ──

    def add_files(self, paths: list[Path]) -> None:
        for p in paths:
            if p.suffix.lower() in self.SUPPORTED_EXTENSIONS and p.is_file():
                self._load_document(p)
                break

    def apply_handoff_text(self, text: str) -> None:
        if text and text.strip():
            self._set_mode_tab("generate")
            self._on_switch_tab("generate", update_ui=False)
            self.outline_editor.value = text
            self._render_slide_preview(update_ui=False)
            self._safe_update()

    def _on_switch_tab(self, key: str, *, update_ui: bool = True) -> None:
        self._active_tab = key
        self.inspect_container.visible = (key == "inspect")
        self.media_container.visible = (key == "media")
        self.generate_container.visible = (key == "generate")
        if update_ui:
            self._safe_update()

    async def _on_pick_doc(self) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择 .pptx 演示文稿或 .epub 电子书",
            allowed_extensions=["pptx", "epub"],
        )
        if picked:
            p = getattr(picked[0], "path", None)
            if p:
                self._load_document(Path(p))

    def _load_document(self, path: Path) -> None:
        try:
            doc = self.service.inspect_document(path)
            self._doc = doc
            self._selected_sec_idx = -1

            unit = doc.get("unit_label", "章节")
            self.kpi_row.visible = True
            self.kpi_row.controls = [
                metric_card("文档标题", doc.get("title", path.stem)[:20], doc.get("format", "").upper(), min_width=160),
                metric_card(f"{unit}总数", str(doc.get("sections_count", 0)), doc.get("author") or path.name, min_width=130),
                metric_card("提取总字数", f"{doc.get('total_chars', 0):,}", "含正文、表格与备注", min_width=135),
                metric_card("内嵌素材", f"{doc.get('media_count', 0)} 个", "可在「提取内嵌素材」导出", min_width=145),
            ]
            self._render_outline()
            self._render_media_list()
            self.md_preview_tf.value = doc.get("markdown") or ""
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"解析文档失败：{exc}", error=True)

    def _select_section(self, idx: int) -> None:
        if not self._doc:
            return
        self._selected_sec_idx = idx
        if idx < 0:
            self.md_preview_tf.value = self._doc.get("markdown") or ""
        else:
            secs = self._doc.get("sections") or []
            if 0 <= idx < len(secs):
                self.md_preview_tf.value = secs[idx].get("markdown") or ""
        self._render_outline()
        self._safe_update()

    def _current_md_text(self) -> str:
        return self.md_preview_tf.value or ""

    def _render_outline(self) -> None:
        if not self._doc:
            return
        secs = self._doc.get("sections") or []
        if not secs:
            self.outline_col.scroll = None
            self.outline_col.controls = [empty_state_box(ft.Icons.INBOX_OUTLINED, "未提取到文本章节", "", expand=True)]
            return

        self.outline_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        for i, sec in enumerate(secs):
            is_sel = (self._selected_sec_idx == i)
            has_notes = bool(sec.get("notes"))
            cards.append(
                ft.Container(
                    content=ft.Row(
                        [
                            status_pill(f"#{sec['index']}", tone="info" if is_sel else "neutral"),
                            ft.Text(
                                sec.get("title") or f"第 {sec['index']} 节",
                                size=12,
                                weight=ft.FontWeight.W_600 if is_sel else ft.FontWeight.W_500,
                                expand=True,
                                no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            *([status_pill("含备注", tone="warning")] if has_notes else []),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=9, vertical=7),
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                    ),
                    ink=True,
                    on_click=lambda _, idx=i: self._select_section(idx),
                )
            )
        self.outline_col.controls = cards

    def _render_media_list(self) -> None:
        if not self._doc:
            return
        media = self._doc.get("media") or []
        if not media:
            self.media_list_col.scroll = None
            self.media_list_col.controls = [
                empty_state_box(ft.Icons.HIDE_IMAGE_OUTLINED, "该文档未包含内嵌图片或音视频素材", "", expand=True)
            ]
            return

        self.media_list_col.scroll = ft.ScrollMode.AUTO
        self.media_list_col.controls = [
            ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(ft.Icons.IMAGE_OUTLINED, size=18, color=ft.Colors.PRIMARY),
                        ft.Column(
                            [
                                ft.Text(m["name"], size=13, weight=ft.FontWeight.W_600),
                                ft.Text(m["zip_path"], size=11, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY),
                            ],
                            spacing=1,
                            expand=True,
                        ),
                        status_pill(m["ext"].upper(), tone="neutral"),
                        status_pill(m["size_human"], tone="info"),
                        ft.OutlinedButton(
                            content="导出此项",
                            icon=ft.Icons.DOWNLOAD,
                            on_click=lambda _, zp=m["zip_path"]: self._page.run_task(self._on_extract_single_media, zp),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                border_radius=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
            )
            for m in media
        ]

    async def _on_export_md(self) -> None:
        txt = self._current_md_text()
        if not txt.strip():
            self._show_snack("当前没有可导出的 Markdown 内容", error=True)
            return
        default_name = f"{Path(self._doc['file_name']).stem}.md" if self._doc else "extracted.md"
        target = await save_file(
            self._page,
            dialog_title="保存提取的 Markdown 文件",
            file_name=default_name,
            allowed_extensions=["md", "txt"],
        )
        if target:
            Path(target).write_text(txt, encoding="utf-8")
            self._show_snack(f"已导出：{Path(target).name}")

    def _on_handoff_markdown_viewer(self, e=None) -> None:
        txt = self._current_md_text()
        if not txt.strip():
            self._show_snack("请先加载文档提取 Markdown", error=True)
            return
        send_to_tool(self._page, "dev.markdown_viewer", text=txt)

    async def _on_extract_all_media(self) -> None:
        if not self._doc or not self._doc.get("media"):
            self._show_snack("当前文档没有可导出的内嵌素材", error=True)
            return
        out_dir = await get_directory_path(self._page, dialog_title="选择内嵌素材导出目录")
        if not out_dir:
            return
        res = self.service.extract_media_files(self._doc["file_path"], out_dir)
        self._show_snack(f"已无损导出 {res['extracted_count']} 个内嵌素材到 {Path(out_dir).name}")

    async def _on_extract_single_media(self, zip_path: str) -> None:
        if not self._doc:
            return
        out_dir = await get_directory_path(self._page, dialog_title="选择保存目录")
        if not out_dir:
            return
        res = self.service.extract_media_files(self._doc["file_path"], out_dir, only_zip_paths=[zip_path])
        if res["extracted_count"]:
            self._show_snack(f"已导出：{Path(res['files'][0]).name}")

    # ── Tab 3: Markdown 大纲生成 PPTX ──

    def _on_fill_sample_outline(self, e=None) -> None:
        self.outline_editor.value = _SAMPLE_MD_OUTLINE.strip()
        self._render_slide_preview()

    def _on_clear_outline(self, e=None) -> None:
        self.outline_editor.value = ""
        self._render_slide_preview()

    def _render_slide_preview(self, *, update_ui: bool = True) -> None:
        slides = self.service.parse_markdown_outline(self.outline_editor.value or "")
        p = status_pill(f"{len(slides)} 页幻灯片", tone="success" if slides else "info")
        self.slide_count_pill.bgcolor = p.bgcolor
        self.slide_count_pill.content = p.content

        if not slides:
            self.slide_preview_col.scroll = None
            self.slide_preview_col.controls = [
                empty_state_box(
                    ft.Icons.SLIDESHOW_OUTLINED,
                    "输入左侧 Markdown 大纲实时预览幻灯片结构",
                    "使用 # 定义封面标题，## 定义单页标题，- 定义页面要点",
                    expand=True,
                )
            ]
            if update_ui:
                self._safe_update()
            return

        self.slide_preview_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        for idx, sld in enumerate(slides, 1):
            is_cover = sld.get("kind") == "cover"
            bullets = sld.get("bullets") or []
            cards.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    status_pill(f"Slide {idx}" + (" · 封面" if is_cover else ""), tone="info" if is_cover else "neutral"),
                                    ft.Text(sld.get("title") or "", size=14, weight=ft.FontWeight.W_700, expand=True),
                                ],
                                spacing=8,
                            ),
                            *[
                                ft.Text(f"{'  ' if is_cover else '• '}{b}", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
                                for b in bullets[:8]
                            ],
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    padding=12,
                    border_radius=10,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.PRIMARY if is_cover else ft.Colors.OUTLINE_VARIANT),
                )
            )
        self.slide_preview_col.controls = cards
        if update_ui:
            self._safe_update()

    async def _on_export_pptx(self) -> None:
        raw = (self.outline_editor.value or "").strip()
        if not raw:
            self._show_snack("请先输入 Markdown 幻灯片大纲（或点击「填入示例大纲」）", error=True)
            return
        target = await save_file(
            self._page,
            dialog_title="导出生成的 16:9 宽屏 PPTX",
            file_name="presentation.pptx",
            allowed_extensions=["pptx"],
        )
        if not target:
            return
        if not target.lower().endswith(".pptx"):
            target = target + ".pptx"
        try:
            res = self.service.generate_pptx_from_markdown(raw, target)
            self._show_snack(f"成功生成 {res['slides_count']} 页演示文稿：{Path(target).name}")
        except Exception as exc:
            self._show_snack(f"生成 PPTX 失败：{exc}", error=True)

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self.on_back = None
        self.content = None
        gc.collect()
