# -*- coding: utf-8 -*-
"""Docker Run <-> Docker Compose 双向转换视图模块。"""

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


class DockerConvertView(ft.Container):
    """docker run 命令与 docker-compose.yml 互相转换视图。"""

    SUPPORTED_EXTENSIONS = {".yml", ".yaml", ".sh", ".txt"}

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
            "Docker 转换",
            "解析 docker run 参数生成规范 docker-compose.yml，或将 compose 还原为 docker run 命令",
            self._on_back_click,
        )

        self.direction = workspace_dropdown(
            label="转换方向",
            value="run_to_compose",
            width=340,
            dense=True,
            options=[
                ft.dropdown.Option(key="run_to_compose", text="docker run → docker-compose.yml"),
                ft.dropdown.Option(key="compose_to_run", text="docker-compose.yml → docker run"),
            ],
            on_select=lambda e: self._convert(),
        )
        self.input_field = workspace_text_field(
            label="输入命令或 YAML",
            value="",
            hint_text="粘贴 docker run 命令或 docker-compose.yml 内容...",
            multiline=True,
            min_lines=14,
            expand=True,
            on_change=lambda e: self._convert(),
        )
        self.output_field = workspace_text_field(
            label="转换输出",
            multiline=True,
            min_lines=14,
            read_only=True,
            expand=True,
        )

        toolbar = ft.Row(
            controls=[
                self.direction,
                ft.FilledButton("转换", icon=ft.Icons.SWAP_HORIZ, on_click=lambda e: self._convert()),
                ft.OutlinedButton("互换输入输出", icon=ft.Icons.COMPARE_ARROWS, on_click=self._swap),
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
                    workspace_panel(self.input_field, expand=True),
                    workspace_panel(self.output_field, expand=True),
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _convert(self) -> None:
        raw = self.input_field.value or ""
        if not raw.strip():
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if (self.direction.value or "run_to_compose") == "run_to_compose":
                self.output_field.value = DevOpsService.docker_run_to_compose(raw)
            else:
                self.output_field.value = DevOpsService.compose_to_docker_run(raw)
        except Exception as exc:
            self.output_field.value = f"# 转换失败: {exc}"
        self._safe_update()

    def _swap(self, e=None) -> None:
        self.input_field.value = self.output_field.value or ""
        self.direction.value = "compose_to_run" if self.direction.value == "run_to_compose" else "run_to_compose"
        self._convert()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        fp = valid[0]
        self.input_field.value = fp.read_text(encoding="utf-8", errors="replace")
        if fp.suffix.lower() in (".yml", ".yaml"):
            self.direction.value = "compose_to_run"
        self._convert()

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
