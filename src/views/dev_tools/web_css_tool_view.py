# -*- coding: utf-8 -*-
"""HTML / CSS / JS 压缩格式化与 CSS 效果生成器视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_ops_service import DevOpsService


class WebCssToolView(ft.Container):
    """HTML/CSS/JS 压缩格式化、HTML 提纯文本与 CSS 渐变/阴影/毛玻璃代码生成视图。"""

    SUPPORTED_EXTENSIONS = {".html", ".htm", ".css", ".js"}

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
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
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "前端工具",
            "HTML/CSS/JS 压缩与格式化、HTML 提取纯文本，以及毛玻璃/渐变/阴影 CSS 代码生成",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="minify_css",
            width=210,
            dense=True,
            options=[
                ft.dropdown.Option(key="minify_css", text="CSS 压缩"),
                ft.dropdown.Option(key="format_css", text="CSS 格式化"),
                ft.dropdown.Option(key="minify_html", text="HTML 压缩"),
                ft.dropdown.Option(key="strip_html", text="HTML 提取纯文本"),
                ft.dropdown.Option(key="minify_js", text="JS 精简去注释"),
                ft.dropdown.Option(key="css_glass", text="生成毛玻璃 CSS"),
                ft.dropdown.Option(key="css_gradient", text="生成渐变 CSS"),
                ft.dropdown.Option(key="css_shadow", text="生成投影 CSS"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.color1_input = workspace_text_field(label="主色1", value="#667EEA", width=110, dense=True, visible=False, on_change=lambda e: self._run())
        self.color2_input = workspace_text_field(label="主色2", value="#764BA2", width=110, dense=True, visible=False, on_change=lambda e: self._run())
        self.blur_input = workspace_text_field(label="模糊/半径", value="16", width=95, dense=True, visible=False, on_change=lambda e: self._run())

        self.input_field = workspace_text_field(
            label="源码输入",
            value="",
            hint_text="粘贴 HTML / CSS / JS 源码...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.output_field = workspace_text_field(
            label="输出结果",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.color1_input,
                self.color2_input,
                self.blur_input,
                ft.FilledButton("执行", icon=ft.Icons.PLAY_ARROW, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                ResizableSplitRow(
                    workspace_panel(self.input_field, expand=1),
                    workspace_panel(self.output_field, expand=1),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        m = self.mode_dropdown.value or "minify_css"
        self.color1_input.visible = m == "css_gradient"
        self.color2_input.visible = m == "css_gradient"
        self.blur_input.visible = m in ("css_glass", "css_gradient", "css_shadow")
        self._run()

    def _run(self) -> None:
        m = self.mode_dropdown.value or "minify_css"
        raw = self.input_field.value or ""
        if m in ("minify_css", "format_css", "minify_html", "strip_html", "minify_js") and not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            blur_v = int((self.blur_input.value or "16").strip() or "16")
            if m == "minify_css":
                self.output_field.value = DevOpsService.minify_css(raw)
            elif m == "format_css":
                self.output_field.value = DevOpsService.format_css(raw)
            elif m == "minify_html":
                self.output_field.value = DevOpsService.minify_html(raw)
            elif m == "strip_html":
                self.output_field.value = DevOpsService.strip_html_tags(raw)
            elif m == "minify_js":
                self.output_field.value = DevOpsService.minify_js(raw)
            elif m == "css_glass":
                self.output_field.value = DevOpsService.generate_css_effect("glassmorphism", blur=blur_v, radius=blur_v)
            elif m == "css_gradient":
                self.output_field.value = DevOpsService.generate_css_effect(
                    "gradient", color1=self.color1_input.value or "#667EEA", color2=self.color2_input.value or "#764BA2", radius=blur_v
                )
            else:
                self.output_field.value = DevOpsService.generate_css_effect("box_shadow", blur=blur_v, radius=blur_v)
        except Exception as exc:
            self.output_field.value = f"/* 失败: {exc} */"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        fp = valid[0]
        self.input_field.value = fp.read_text(encoding="utf-8", errors="replace")
        ext = fp.suffix.lower()
        if ext in (".html", ".htm"):
            self.mode_dropdown.value = "minify_html"
        elif ext == ".js":
            self.mode_dropdown.value = "minify_js"
        else:
            self.mode_dropdown.value = "minify_css"
        self._run()

    async def _on_copy(self, e=None) -> None:
        if self.output_field.value:
            await ft.Clipboard().set(self.output_field.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=2000))

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def _safe_update(self) -> None:
        try:
            if self._page:
                self._page.update()
        except Exception:
            pass

    def cleanup(self) -> None:
        self.on_back = None
        self.content = None
