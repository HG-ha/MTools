# -*- coding: utf-8 -*-
"""Git 仓库分析、Changelog 生成与 Patch 解析视图模块。"""

from __future__ import annotations

import asyncio
import json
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
from services.dev_binary_git_service import DevBinaryGitService
from utils.file_utils import get_directory_path, pick_files


class GitChangelogView(ft.Container):
    """离线分析本地 Git 仓库生成 CHANGELOG.md 与贡献者统计，并支持解析 .diff/.patch。"""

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
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "Git 日志",
            "按 Conventional Commits 一键生成 CHANGELOG.md、统计贡献者提交分布，或剖析 .diff/.patch 补丁",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="repo",
            width=235,
            dense=True,
            options=[
                ft.dropdown.Option(key="repo", text="Git 仓库 Changelog 分析"),
                ft.dropdown.Option(key="patch", text="Patch / Diff 补丁统计"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.repo_input = workspace_text_field(
            label="本地 Git 仓库目录",
            value="",
            hint_text="输入或选择本地 Git 仓库目录",
            expand=True,
            dense=True,
        )
        self.limit_input = workspace_text_field(label="最多提交数", value="200", width=110, dense=True)
        self.pick_dir_btn = ft.OutlinedButton("选仓库", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir)
        self.pick_patch_btn = ft.OutlinedButton("导入 Patch", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_patch, visible=False)

        self.changelog_output = workspace_text_field(
            label="生成的 CHANGELOG.md",
            multiline=True,
            read_only=True,
            expand=True,
        )
        self.stats_output = workspace_text_field(
            label="贡献者与提交活跃统计 / 补丁汇总",
            multiline=True,
            read_only=True,
            expand=True,
        )

        self.repo_row = ft.Row(
            controls=[
                self.repo_input,
                self.limit_input,
                self.pick_dir_btn,
            ],
            spacing=PADDING_SMALL,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        action_row = ft.Row(
            controls=[
                self.mode_dropdown,
                self.pick_patch_btn,
                ft.FilledButton("开始分析", icon=ft.Icons.ANALYTICS, on_click=self._on_run),
                ft.OutlinedButton("复制 Changelog", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                action_row,
                self.repo_row,
                ResizableSplitRow(
                    workspace_panel(self.changelog_output, expand=2),
                    workspace_panel(self.stats_output, expand=1),
                    page=self._page,
                    initial_ratio=0.64,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_mode_change(self) -> None:
        is_patch = (self.mode_dropdown.value or "repo") == "patch"
        self.repo_row.visible = not is_patch
        self.pick_patch_btn.visible = is_patch
        self.changelog_output.label = "粘贴 .diff / .patch 内容" if is_patch else "生成的 CHANGELOG.md"
        self.changelog_output.read_only = not is_patch
        self._safe_update()

    def _on_run(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._run_async)

    async def _run_async(self) -> None:
        mode = self.mode_dropdown.value or "repo"
        try:
            if mode == "repo":
                raw_repo = (self.repo_input.value or "").strip()
                if not raw_repo:
                    self.stats_output.value = "// 请先选择或输入本地 Git 仓库目录"
                    self._safe_update()
                    return
                res = await asyncio.to_thread(
                    DevBinaryGitService.analyze_git_repo,
                    Path(raw_repo),
                    int((self.limit_input.value or "200").strip() or "200"),
                )
                self.changelog_output.value = res["changelog_markdown"]
                stats = {
                    "repo": res["repo"],
                    "branch": res["branch"],
                    "commit_count": res["commit_count"],
                    "top_authors": res["top_authors"],
                    "recent_dates": res["recent_dates"],
                }
                self.stats_output.value = json.dumps(stats, ensure_ascii=False, indent=2)
            else:
                res = DevBinaryGitService.parse_patch_summary(self.changelog_output.value or "")
                self.stats_output.value = json.dumps(res, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.stats_output.value = f"// 分析失败: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        p = Path(files[0])
        if p.is_file() and p.suffix.lower() in (".diff", ".patch"):
            self.mode_dropdown.value = "patch"
            self._on_mode_change()
            self.changelog_output.value = p.read_text(encoding="utf-8", errors="replace")
            self._on_run()
        else:
            self.repo_input.value = str(p if p.is_dir() else p.parent)
            self._safe_update()

    async def _on_pick_dir(self, e=None) -> None:
        d = await get_directory_path(self._page, dialog_title="选择 Git 仓库目录")
        if d:
            self.repo_input.value = d
            self._safe_update()

    async def _on_pick_patch(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 Patch / Diff 文件", allowed_extensions=["patch", "diff", "txt"])
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.changelog_output.value:
            await ft.Clipboard().set(self.changelog_output.value)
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
