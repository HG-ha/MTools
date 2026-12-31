# -*- coding: utf-8 -*-
"""Git 工作台视图模块。

提供可视化仓库探测与切换、分支管理、暂存/取消暂存/丢弃变更、Stash 管理、
提交历史浏览、语法着色 Unified Diff 预览、Diff 风险体检与智能 Commit Message 生成。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    pinned_action_bar,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from constants.fonts import MONO_FONT_FAMILY
from services import ConfigService
from services.git_workbench_service import GitWorkbenchError, GitWorkbenchService
from utils import logger
from utils.file_utils import get_directory_path
from utils.lifecycle import close_dialog
from utils.tool_handoff import build_handoff_menu

_MAX_DIFF_LINES = 600


class GitWorkbenchView(ft.Container):
    """Git 可视化工作台视图类。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )

        self.git_service = GitWorkbenchService()
        self.current_repo: Optional[Path] = None
        self.status_data: dict[str, Any] = {}
        self.branches_data: dict[str, Any] = {"current": "", "local": [], "remote": []}
        self.log_data: list[dict[str, str]] = []
        self.current_diff_text: str = ""
        self.current_diff_title: str = "未选择变更"
        self.current_diff_scope: str = ""  # "staged" | "unstaged" | "untracked" | "commit" | ""
        self.current_review: dict[str, Any] = {}
        self._active_left_tab: str = "changes"
        self._is_busy: bool = False
        self._suppress_branch_select: bool = False

        self._build_ui()
        # 自动尝试探测当前工作目录所在仓库（同步仅探测，不触发 self.update）
        if self.git_service.is_git_available():
            detected = self.git_service.discover_repo(Path.cwd())
            if detected is not None:
                self.current_repo = detected
                self.repo_input.value = str(detected)
                self._refresh_sync_initial()
        else:
            self.status_text.value = "未检测到 git 命令，请先安装 Git 并加入系统 PATH"

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        handoff_btn = build_handoff_menu(
            self._page,
            self._get_handoff_text,
            [
                ("others.notepad", "发送到 随手记事本"),
                ("dev.git_changelog", "发送到 Git 日志"),
                ("dev.text_diff", "发送到 文本对比"),
            ],
            tooltip="将当前 Diff 或提交草稿发送到其他工具",
        )
        refresh_btn = ft.IconButton(
            icon=ft.Icons.REFRESH_ROUNDED,
            tooltip="刷新仓库状态",
            on_click=self._on_refresh_click,
        )
        header = tool_header(
            "Git 工作台",
            "可视化分支管理、暂存/提交、Stash、历史 Diff 审查与风险体检",
            self._on_back_click,
            actions=[handoff_btn, refresh_btn],
        )

        # 顶部仓库与分支控制栏
        self.repo_input = workspace_text_field(
            label="仓库路径",
            hint_text="输入或浏览包含 .git 的项目目录",
            dense=True,
            expand=True,
            on_submit=self._on_repo_submit,
        )
        self.branch_dropdown = workspace_dropdown(
            label="当前分支",
            width=190,
            dense=True,
            options=[],
            on_select=self._on_branch_select,
        )
        self.branch_meta_pill = status_pill("未打开仓库", tone="neutral")

        repo_bar = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            self.repo_input,
                            ft.Button(
                                "浏览",
                                icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                on_click=self._on_browse_repo,
                            ),
                            ft.OutlinedButton(
                                "探测当前",
                                icon=ft.Icons.MY_LOCATION_ROUNDED,
                                on_click=self._on_autodetect_repo,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        controls=[
                            self.branch_dropdown,
                            self.branch_meta_pill,
                            ft.OutlinedButton(
                                "新建分支",
                                icon=ft.Icons.ADD_ROAD_ROUNDED,
                                on_click=self._on_open_new_branch_dialog,
                            ),
                            ft.OutlinedButton(
                                "暂存 Stash",
                                icon=ft.Icons.INVENTORY_2_OUTLINED,
                                on_click=self._on_open_stash_push_dialog,
                            ),
                            ft.OutlinedButton(
                                "Stash 列表",
                                icon=ft.Icons.UNARCHIVE_OUTLINED,
                                on_click=self._on_open_stash_list_dialog,
                            ),
                        ],
                        spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=8,
                tight=True,
            ),
            padding=10,
        )

        # 左栏：变更 / 提交历史
        self.left_tabs, self._set_left_tab = segmented_tabs(
            [
                ("changes", "变更 (0)", ft.Icons.DIFFERENCE_OUTLINED),
                ("history", "提交历史", ft.Icons.HISTORY_ROUNDED),
            ],
            "changes",
            self._on_left_tab_change,
        )
        self.changes_summary_pill = status_pill("干净", tone="success")
        self.changes_list = ft.ListView(expand=True, spacing=4, padding=ft.Padding.only(right=4))
        self.history_list = ft.ListView(expand=True, spacing=4, padding=ft.Padding.only(right=4))

        self.changes_toolbar = ft.Row(
            controls=[
                self.changes_summary_pill,
                ft.Container(expand=True),
                ft.TextButton(
                    "全部暂存",
                    icon=ft.Icons.ADD_CIRCLE_OUTLINE,
                    on_click=self._on_stage_all,
                ),
                ft.TextButton(
                    "全部取消",
                    icon=ft.Icons.REMOVE_CIRCLE_OUTLINE,
                    on_click=self._on_unstage_all,
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.left_changes_box = ft.Column(
            controls=[self.changes_toolbar, self.changes_list],
            spacing=6,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.left_history_box = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text("最近提交（点击查看 Diff）", size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True),
                    ]
                ),
                self.history_list,
            ],
            spacing=6,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        left_pane = workspace_panel(
            ft.Column(
                controls=[
                    self.left_tabs,
                    self.left_changes_box,
                    self.left_history_box,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
            expand=True,
        )

        # 右栏：Diff 预览 + 体检条 + Commit 编辑器
        self.diff_title_text = ft.Text(
            "未选择变更",
            size=13,
            weight=ft.FontWeight.W_600,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
        )
        self.diff_scope_pill = status_pill("待命", tone="neutral")
        self.review_pill = status_pill("无风险", tone="success")
        self.review_btn = ft.TextButton(
            "体检详情",
            icon=ft.Icons.HEALTH_AND_SAFETY_OUTLINED,
            on_click=self._on_open_review_dialog,
            visible=False,
        )
        self.diff_listview = ft.ListView(
            expand=True,
            spacing=0,
            padding=ft.Padding.symmetric(horizontal=6, vertical=6),
        )
        self.review_strip = ft.Row(
            controls=[
                self.review_pill,
                ft.Container(
                    content=ft.Text("", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT),
                    expand=True,
                ),
                self.review_btn,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self.review_strip_text: ft.Text = self.review_strip.controls[1].content  # type: ignore[assignment]

        diff_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            self.diff_title_text,
                            self.diff_scope_pill,
                            ft.IconButton(
                                icon=ft.Icons.COPY_ROUNDED,
                                icon_size=16,
                                tooltip="复制当前 Diff",
                                on_click=self._on_copy_diff,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                    SurfaceContainer(
                        surface_role="input",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=7,
                        expand=True,
                        padding=0,
                        content=self.diff_listview,
                    ),
                    self.review_strip,
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
            expand=True,
        )

        # Commit Composer
        self.commit_input = workspace_text_field(
            label="Commit Message（支持 Conventional Commits）",
            hint_text="例如：feat(services): add git workbench helper",
            multiline=True,
            min_lines=2,
            max_lines=4,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        self.amend_switch = workspace_switch(label="Amend 上次提交", value=False)
        self.ai_gen_btn = ft.OutlinedButton(
            "AI 生成 Commit Message",
            icon=ft.Icons.AUTO_AWESOME_OUTLINED,
            on_click=self._on_generate_commit_message,
        )
        self.commit_btn = ft.FilledButton(
            "提交 (Commit)",
            icon=ft.Icons.CHECK_ROUNDED,
            on_click=self._on_commit_click,
        )

        composer_panel = workspace_panel(
            ft.Column(
                controls=[
                    self.commit_input,
                    ft.Row(
                        controls=[
                            self.amend_switch,
                            ft.Row(
                                controls=[self.ai_gen_btn, self.commit_btn],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        spacing=8,
                        run_spacing=6,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
        )

        right_pane = ft.Column(
            controls=[diff_panel, composer_panel],
            spacing=8,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        split = ResizableSplitRow(
            left=left_pane,
            right=right_pane,
            page=self._page,
            initial_ratio=0.35,
            min_left_px=260,
            min_right_px=380,
            expand=True,
        )

        self.progress_bar = ft.ProgressBar(visible=False, height=2)
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        footer = pinned_action_bar(
            self.status_text,
            [
                ft.OutlinedButton("刷新", icon=ft.Icons.REFRESH_ROUNDED, on_click=self._on_refresh_click),
                ft.FilledButton("全部暂存", icon=ft.Icons.DONE_ALL_ROUNDED, on_click=self._on_stage_all),
            ],
            progress_bar=self.progress_bar,
        )

        self.content = ft.Column(
            controls=[header, repo_bar, split, footer],
            spacing=10,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self._render_empty_diff("打开 Git 仓库后，点击左侧文件或提交记录查看着色 Diff")

    # ------------------------------------------------------------------
    # 对外 Handoff 接口
    # ------------------------------------------------------------------

    def apply_handoff_text(self, text: str) -> None:
        """接收跨工具文本：若是本地路径则探测打开仓库，否则填入提交信息草稿。"""
        val = (text or "").strip()
        if not val:
            return
        candidate = Path(val).expanduser()
        if candidate.exists():
            repo = self.git_service.discover_repo(candidate)
            if repo is not None:
                self.current_repo = repo
                self.repo_input.value = str(repo)
                self._refresh_sync_initial()
                self._safe_update()
                return
        self.commit_input.value = val
        self._set_status("已将传入文本填入 Commit Message 草稿")
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        """拖入或传入文件时自动探测其父目录所属的 Git 仓库。"""
        if not files:
            return
        first = Path(files[0]).expanduser()
        repo = self.git_service.discover_repo(first.parent if first.is_file() else first)
        if repo is None:
            self._show_snack(f"未在 {first} 上级目录找到 Git 仓库")
            return
        self.current_repo = repo
        self.repo_input.value = str(repo)
        self._refresh_sync_initial()
        self._safe_update()

    # ------------------------------------------------------------------
    # 状态刷新与渲染
    # ------------------------------------------------------------------

    def _safe_update(self) -> None:
        try:
            from utils.lifecycle import close_dialog, is_control_mounted
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _show_snack(self, message: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(message), duration=2200))
        except Exception:
            pass

    def _set_status(self, message: str) -> None:
        self.status_text.value = message

    def _set_busy(self, busy: bool, message: Optional[str] = None) -> None:
        self._is_busy = busy
        self.progress_bar.visible = busy
        if message is not None:
            self.status_text.value = message
        self._safe_update()

    def _get_handoff_text(self) -> str:
        if self.current_diff_text.strip():
            return self.current_diff_text
        return (self.commit_input.value or "").strip()

    def _fetch_repo_snapshot(self, repo: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, str]]]:
        status = self.git_service.get_status(repo)
        branches = self.git_service.list_branches(repo)
        logs = self.git_service.get_log(repo, limit=40)
        return status, branches, logs

    def _auto_load_first_diff_sync(self, status: dict[str, Any]) -> None:
        if not self.current_repo:
            return
        for section, staged, label, tone in (
            ("unstaged", False, "未暂存", "warn"),
            ("staged", True, "已暂存", "success"),
        ):
            items = list(status.get(section) or [])
            if items:
                path = str(items[0].get("path") or "")
                if not path:
                    continue
                try:
                    diff_text = self.git_service.get_diff(self.current_repo, file_path=path, staged=staged)
                    self.current_diff_scope = section
                    self._render_diff(path, diff_text, scope_label=label, scope_tone=tone)
                except Exception:
                    pass
                return

    def _refresh_sync_initial(self) -> None:
        if not self.current_repo:
            return
        try:
            st, br, lg = self._fetch_repo_snapshot(self.current_repo)
            self._apply_repo_snapshot(st, br, lg)
            self._auto_load_first_diff_sync(st)
            self._set_status(f"已加载仓库：{self.current_repo.name}")
        except GitWorkbenchError as ex:
            self._set_status(str(ex))

    async def _refresh_repo_async(self, *, keep_diff: bool = True) -> None:
        if not self.current_repo:
            self._set_status("请先选择或输入一个 Git 仓库目录")
            self._safe_update()
            return
        self._set_busy(True, "正在读取 Git 状态...")
        try:
            st, br, lg = await asyncio.to_thread(self._fetch_repo_snapshot, self.current_repo)
            self._apply_repo_snapshot(st, br, lg)
            if not keep_diff:
                self._render_empty_diff("点击左侧文件或提交记录查看着色 Diff")
                await asyncio.to_thread(self._auto_load_first_diff_sync, st)
            self._set_status(
                f"{self.current_repo.name} · {st.get('branch') or '-'} · "
                f"暂存 {len(st.get('staged') or [])} / 未暂存 {len(st.get('unstaged') or [])} / 未跟踪 {len(st.get('untracked') or [])}"
            )
        except GitWorkbenchError as ex:
            self._set_status(str(ex))
            self._show_snack(str(ex))
        except Exception as ex:
            logger.error(f"GitWorkbench refresh failed: {ex}")
            self._set_status(f"刷新失败：{ex}")
        finally:
            self._set_busy(False)

    def _apply_repo_snapshot(
        self,
        status: dict[str, Any],
        branches: dict[str, Any],
        logs: list[dict[str, str]],
    ) -> None:
        self.status_data = status
        self.branches_data = branches
        self.log_data = logs

        branch = status.get("branch") or branches.get("current") or "无分支"
        head_short = status.get("head_short") or ""
        ahead = int(status.get("ahead") or 0)
        behind = int(status.get("behind") or 0)
        meta_parts = [head_short] if head_short else []
        if ahead:
            meta_parts.append(f"↑{ahead}")
        if behind:
            meta_parts.append(f"↓{behind}")
        pill_label = " · ".join(meta_parts) if meta_parts else branch
        pill_tone = "warn" if (ahead or behind) else ("info" if head_short else "neutral")
        self.branch_meta_pill.content.value = pill_label  # type: ignore[union-attr]
        self._update_pill_style(self.branch_meta_pill, pill_tone)

        self._suppress_branch_select = True
        try:
            local_list = list(branches.get("local") or [])
            self.branch_dropdown.options = [ft.dropdown.Option(key=b, text=b) for b in local_list]
            current_b = branches.get("current") or ""
            self.branch_dropdown.value = current_b if current_b in local_list else (local_list[0] if local_list else None)
        finally:
            self._suppress_branch_select = False

        self._render_changes_list(status)
        self._render_history_list(logs)

    def _update_pill_style(self, pill: ft.Container, tone: str) -> None:
        palette = {
            "ok": (ft.Colors.with_opacity(0.16, ft.Colors.GREEN), ft.Colors.GREEN),
            "success": (ft.Colors.with_opacity(0.16, ft.Colors.GREEN), ft.Colors.GREEN),
            "warn": (ft.Colors.with_opacity(0.16, ft.Colors.AMBER), ft.Colors.AMBER),
            "error": (ft.Colors.with_opacity(0.16, ft.Colors.ERROR), ft.Colors.ERROR),
            "info": (ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER),
            "neutral": (ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT),
        }
        bg, fg = palette.get(tone, palette["neutral"])
        pill.bgcolor = bg
        if isinstance(pill.content, ft.Text):
            pill.content.color = fg

    def _render_changes_list(self, status: dict[str, Any]) -> None:
        staged = list(status.get("staged") or [])
        unstaged = list(status.get("unstaged") or [])
        untracked = list(status.get("untracked") or [])
        conflicts = list(status.get("conflicts") or [])
        total = len(staged) + len(unstaged) + len(untracked) + len(conflicts)

        # 动态更新标签文字（若 SegmentedTabs 内部按钮存在）
        tab_btn = self.left_tabs._buttons.get("changes") if hasattr(self.left_tabs, "_buttons") else None
        if tab_btn is not None and isinstance(tab_btn.content, ft.Row):
            for ctrl in tab_btn.content.controls:
                if isinstance(ctrl, ft.Text):
                    ctrl.value = f"变更 ({total})"

        if conflicts:
            self.changes_summary_pill.content.value = f"{len(conflicts)} 个冲突"  # type: ignore[union-attr]
            self._update_pill_style(self.changes_summary_pill, "error")
        elif total == 0:
            self.changes_summary_pill.content.value = "工作区干净"  # type: ignore[union-attr]
            self._update_pill_style(self.changes_summary_pill, "success")
        else:
            self.changes_summary_pill.content.value = f"共 {total} 处变更"  # type: ignore[union-attr]
            self._update_pill_style(self.changes_summary_pill, "warn")

        rows: list[ft.Control] = []
        if total == 0:
            rows.append(
                ft.Container(
                    content=ft.Text("没有未提交的文件变更", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment.CENTER,
                )
            )
            self.changes_list.controls = rows
            return

        if conflicts:
            rows.append(self._section_label(f"冲突 ({len(conflicts)})", ft.Colors.ERROR))
            for item in conflicts:
                rows.append(self._build_file_row(item, section="conflict"))

        if staged:
            rows.append(self._section_label(f"已暂存 ({len(staged)})", ft.Colors.GREEN))
            for item in staged:
                rows.append(self._build_file_row(item, section="staged"))

        if unstaged:
            rows.append(self._section_label(f"未暂存 ({len(unstaged)})", ft.Colors.AMBER))
            for item in unstaged:
                rows.append(self._build_file_row(item, section="unstaged"))

        if untracked:
            rows.append(self._section_label(f"未跟踪 ({len(untracked)})", ft.Colors.PRIMARY))
            for item in untracked:
                rows.append(self._build_file_row(item, section="untracked"))

        self.changes_list.controls = rows

    def _section_label(self, title: str, color: Any) -> ft.Container:
        return ft.Container(
            content=ft.Text(title, size=11.5, weight=ft.FontWeight.W_600, color=color),
            padding=ft.Padding.only(left=4, top=6, bottom=2),
        )

    def _build_file_row(self, item: dict[str, Any], *, section: str) -> ft.Container:
        fpath = str(item.get("path") or "")
        code = str(item.get("code") or "M")
        tone_map = {
            "staged": "success",
            "unstaged": "warn",
            "untracked": "info",
            "conflict": "error",
        }
        actions: list[ft.Control] = []
        if section == "staged":
            actions.append(
                ft.IconButton(
                    icon=ft.Icons.REMOVE_ROUNDED,
                    icon_size=15,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="取消暂存",
                    on_click=lambda _e, p=fpath: self._page.run_task(self._unstage_single, p),
                )
            )
        elif section in ("unstaged", "untracked", "conflict"):
            actions.append(
                ft.IconButton(
                    icon=ft.Icons.ADD_ROUNDED,
                    icon_size=15,
                    width=26,
                    height=26,
                    padding=0,
                    tooltip="暂存文件",
                    on_click=lambda _e, p=fpath: self._page.run_task(self._stage_single, p),
                )
            )
            if section in ("unstaged", "untracked"):
                actions.append(
                    ft.IconButton(
                        icon=ft.Icons.UNDO_ROUNDED,
                        icon_size=14,
                        width=26,
                        height=26,
                        padding=0,
                        tooltip="丢弃修改 / 删除未跟踪文件",
                        on_click=lambda _e, p=fpath, ut=(section == "untracked"): self._confirm_discard(p, ut),
                    )
                )

        display_name = Path(fpath).name
        parent_hint = str(Path(fpath).parent)
        subtitle_str = "" if parent_hint in (".", "") else parent_hint

        return SurfaceContainer(
            surface_role="input",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=7,
            padding=ft.Padding.only(left=8, right=4, top=4, bottom=4),
            ink=True,
            on_click=lambda _e, p=fpath, sec=section: self._page.run_task(self._load_file_diff, p, sec),
            content=ft.Row(
                controls=[
                    status_pill(code[:2], tone=tone_map.get(section, "neutral")),
                    ft.Column(
                        controls=[
                            ft.Text(
                                display_name,
                                size=12,
                                weight=ft.FontWeight.W_500,
                                no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            *(
                                [
                                    ft.Text(
                                        subtitle_str,
                                        size=10.5,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    )
                                ]
                                if subtitle_str
                                else []
                            ),
                        ],
                        spacing=0,
                        tight=True,
                        expand=True,
                    ),
                    *actions,
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _render_history_list(self, logs: list[dict[str, str]]) -> None:
        if not logs:
            self.history_list.controls = [
                ft.Container(
                    content=ft.Text("暂无提交记录", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    padding=ft.Padding.symmetric(vertical=24),
                    alignment=ft.Alignment.CENTER,
                )
            ]
            return

        rows: list[ft.Control] = []
        for entry in logs:
            chash = entry.get("hash") or ""
            short_h = entry.get("short_hash") or chash[:7]
            subject = entry.get("subject") or "(无标题)"
            author = entry.get("author") or ""
            date = entry.get("date") or ""
            refs = entry.get("refs") or ""

            meta_row: list[ft.Control] = [status_pill(short_h, tone="info")]
            if refs:
                ref_short = refs.split(",", 1)[0].strip()
                meta_row.append(status_pill(ref_short[:22], tone="neutral"))
            meta_row.append(
                ft.Text(
                    f"{author} · {date}",
                    size=10.5,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    no_wrap=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=True,
                )
            )
            rows.append(
                SurfaceContainer(
                    surface_role="input",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    ink=True,
                    on_click=lambda _e, h=chash, s=subject: self._page.run_task(self._load_commit_diff, h, s),
                    content=ft.Column(
                        controls=[
                            ft.Text(
                                subject,
                                size=12,
                                weight=ft.FontWeight.W_500,
                                max_lines=2,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Row(
                                controls=meta_row,
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                )
            )
        self.history_list.controls = rows

    def _render_empty_diff(self, hint: str) -> None:
        self.current_diff_text = ""
        self.current_diff_title = "未选择变更"
        self.current_diff_scope = ""
        self.current_review = {}
        self.diff_title_text.value = self.current_diff_title
        self.diff_scope_pill.content.value = "待命"  # type: ignore[union-attr]
        self._update_pill_style(self.diff_scope_pill, "neutral")
        self.review_pill.content.value = "待体检"  # type: ignore[union-attr]
        self._update_pill_style(self.review_pill, "neutral")
        self.review_strip_text.value = hint
        self.review_btn.visible = False
        self.diff_listview.controls = [
            ft.Container(
                content=ft.Text(hint, size=12.5, color=ft.Colors.ON_SURFACE_VARIANT),
                padding=ft.Padding.symmetric(vertical=40, horizontal=16),
                alignment=ft.Alignment.CENTER,
            )
        ]

    def _render_diff(self, title: str, diff_text: str, *, scope_label: str, scope_tone: str) -> None:
        self.current_diff_title = title
        self.current_diff_text = diff_text
        self.diff_title_text.value = title
        self.diff_scope_pill.content.value = scope_label  # type: ignore[union-attr]
        self._update_pill_style(self.diff_scope_pill, scope_tone)

        review = self.git_service.build_review_summary(diff_text)
        self.current_review = review
        risk = review.get("risk_level") or "low"
        if risk == "high":
            self.review_pill.content.value = "高风险"  # type: ignore[union-attr]
            self._update_pill_style(self.review_pill, "error")
        elif risk == "medium":
            self.review_pill.content.value = "需留意"  # type: ignore[union-attr]
            self._update_pill_style(self.review_pill, "warn")
        else:
            self.review_pill.content.value = "体检通过"  # type: ignore[union-attr]
            self._update_pill_style(self.review_pill, "success")
        self.review_strip_text.value = review.get("summary_text") or ""
        self.review_btn.visible = bool(review.get("warnings"))

        if not diff_text.strip():
            self.diff_listview.controls = [
                ft.Container(
                    content=ft.Text("无文本差异（可能为二进制文件或仅权限变更）", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    padding=ft.Padding.symmetric(vertical=32),
                    alignment=ft.Alignment.CENTER,
                )
            ]
            return

        all_lines = diff_text.splitlines()
        shown_lines = all_lines[:_MAX_DIFF_LINES]
        controls: list[ft.Control] = []
        for raw_line in shown_lines:
            bg: Any = ft.Colors.TRANSPARENT
            fg: Any = ft.Colors.ON_SURFACE
            weight = ft.FontWeight.NORMAL
            if raw_line.startswith("@@"):
                bg = ft.Colors.with_opacity(0.14, ft.Colors.PRIMARY)
                fg = ft.Colors.PRIMARY
                weight = ft.FontWeight.W_600
            elif raw_line.startswith("+") and not raw_line.startswith("+++"):
                bg = ft.Colors.with_opacity(0.14, ft.Colors.GREEN)
                fg = ft.Colors.GREEN
            elif raw_line.startswith("-") and not raw_line.startswith("---"):
                bg = ft.Colors.with_opacity(0.14, ft.Colors.ERROR)
                fg = ft.Colors.ERROR
            elif raw_line.startswith(("diff --git", "index ", "--- ", "+++ ", "new file ", "deleted file ")):
                fg = ft.Colors.ON_SURFACE_VARIANT
                weight = ft.FontWeight.W_600
            controls.append(
                ft.Container(
                    bgcolor=bg,
                    padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                    content=ft.Text(
                        raw_line if raw_line else " ",
                        size=11.5,
                        color=fg,
                        weight=weight,
                        font_family=MONO_FONT_FAMILY,
                        selectable=True,
                        no_wrap=True,
                    ),
                )
            )
        if len(all_lines) > _MAX_DIFF_LINES:
            controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    content=ft.Text(
                        f"... 已截断，仅展示前 {_MAX_DIFF_LINES} 行（共 {len(all_lines)} 行）",
                        size=11.5,
                        color=ft.Colors.AMBER,
                    ),
                )
            )
        self.diff_listview.controls = controls

    # ------------------------------------------------------------------
    # 事件回调
    # ------------------------------------------------------------------

    def _on_back_click(self, _e: ft.ControlEvent) -> None:
        if callable(self.on_back):
            self.on_back()

    def _on_left_tab_change(self, key: str) -> None:
        self._active_left_tab = key
        self.left_changes_box.visible = key == "changes"
        self.left_history_box.visible = key == "history"
        self._safe_update()

    async def _on_refresh_click(self, _e: ft.ControlEvent) -> None:
        await self._refresh_repo_async(keep_diff=True)

    async def _on_browse_repo(self, _e: ft.ControlEvent) -> None:
        selected = await get_directory_path(self._page, dialog_title="选择 Git 仓库目录")
        if not selected:
            return
        await self._open_repo_path(selected)

    async def _on_repo_submit(self, _e: ft.ControlEvent) -> None:
        raw = (self.repo_input.value or "").strip()
        if raw:
            await self._open_repo_path(raw)

    async def _on_autodetect_repo(self, _e: ft.ControlEvent) -> None:
        await self._open_repo_path(str(Path.cwd()))

    async def _open_repo_path(self, raw_path: str) -> None:
        self._set_busy(True, "正在探测 Git 仓库...")
        try:
            repo = await asyncio.to_thread(self.git_service.discover_repo, raw_path)
            if repo is None:
                self._show_snack(f"未在路径中检测到 Git 仓库：{raw_path}")
                self._set_status("未检测到有效的 Git 仓库")
                return
            self.current_repo = repo
            self.repo_input.value = str(repo)
            await self._refresh_repo_async(keep_diff=False)
        finally:
            self._set_busy(False)

    async def _on_branch_select(self, e: ft.ControlEvent) -> None:
        if self._suppress_branch_select or not self.current_repo:
            return
        target = getattr(e, "data", None) or self.branch_dropdown.value
        if not target or target == self.branches_data.get("current"):
            return
        self._set_busy(True, f"正在切换到分支 {target}...")
        try:
            await asyncio.to_thread(self.git_service.checkout_branch, self.current_repo, str(target))
            self._show_snack(f"已切换到分支：{target}")
            await self._refresh_repo_async(keep_diff=False)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))
            await self._refresh_repo_async(keep_diff=True)
        finally:
            self._set_busy(False)

    def _on_open_new_branch_dialog(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        name_tf = workspace_text_field(
            label="新分支名称",
            hint_text="例如：feat/git-workbench",
            autofocus=True,
        )

        async def _create(_ev: ft.ControlEvent) -> None:
            bname = (name_tf.value or "").strip()
            if not bname:
                self._show_snack("请输入分支名称")
                return
            try:
                close_dialog(self._page)
            except Exception:
                pass
            self._set_busy(True, f"正在创建分支 {bname}...")
            try:
                await asyncio.to_thread(self.git_service.checkout_branch, self.current_repo, bname, create=True)
                self._show_snack(f"已创建并切换到：{bname}")
                await self._refresh_repo_async(keep_diff=False)
            except GitWorkbenchError as ex:
                self._show_snack(str(ex))
            finally:
                self._set_busy(False)

        dlg = workspace_dialog(
            self._page,
            title="新建并切换分支",
            icon=ft.Icons.ADD_ROAD_ROUNDED,
            width=420,
            content=ft.Column([name_tf], tight=True, spacing=8),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("创建并切换", on_click=_create),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_open_stash_push_dialog(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        msg_tf = workspace_text_field(
            label="Stash 备注（可选）",
            hint_text="例如：WIP: 临时保存当前修改",
            autofocus=True,
        )

        async def _push(_ev: ft.ControlEvent) -> None:
            note = (msg_tf.value or "").strip()
            try:
                close_dialog(self._page)
            except Exception:
                pass
            self._set_busy(True, "正在创建 Stash...")
            try:
                out = await asyncio.to_thread(self.git_service.stash_push, self.current_repo, note)
                self._show_snack(out[:80])
                await self._refresh_repo_async(keep_diff=False)
            except GitWorkbenchError as ex:
                self._show_snack(str(ex))
            finally:
                self._set_busy(False)

        dlg = workspace_dialog(
            self._page,
            title="暂存当前变更到 Stash",
            icon=ft.Icons.INVENTORY_2_OUTLINED,
            width=440,
            content=ft.Column(
                [
                    ft.Text("将包含未跟踪文件一并暂存（git stash push -u）。", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    msg_tf,
                ],
                tight=True,
                spacing=10,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("执行 Stash", on_click=_push),
            ],
        )
        self._page.show_dialog(dlg)

    async def _on_open_stash_list_dialog(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        try:
            stashes = await asyncio.to_thread(self.git_service.list_stashes, self.current_repo)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))
            return

        async def _pop(ref: str) -> None:
            try:
                close_dialog(self._page)
            except Exception:
                pass
            self._set_busy(True, f"正在弹出 {ref}...")
            try:
                out = await asyncio.to_thread(self.git_service.stash_pop, self.current_repo, ref)
                self._show_snack(out[:80])
                await self._refresh_repo_async(keep_diff=False)
            except GitWorkbenchError as ex:
                self._show_snack(str(ex))
            finally:
                self._set_busy(False)

        if not stashes:
            body: ft.Control = ft.Container(
                content=ft.Text("当前仓库没有 Stash 记录", size=12.5, color=ft.Colors.ON_SURFACE_VARIANT),
                padding=ft.Padding.symmetric(vertical=24),
                alignment=ft.Alignment.CENTER,
            )
        else:
            items: list[ft.Control] = []
            for st in stashes:
                ref = st["ref"]
                items.append(
                    SurfaceContainer(
                        surface_role="input",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=7,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        content=ft.Row(
                            controls=[
                                ft.Column(
                                    controls=[
                                        ft.Row([status_pill(ref, tone="info"), ft.Text(st["date"], size=11, color=ft.Colors.ON_SURFACE_VARIANT)], spacing=6),
                                        ft.Text(st["message"], size=12, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                                    ],
                                    spacing=3,
                                    expand=True,
                                ),
                                ft.FilledButton(
                                    "弹出",
                                    on_click=lambda _ev, r=ref: self._page.run_task(_pop, r),
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            body = ft.Column(items, spacing=6, scroll=ft.ScrollMode.AUTO, height=280)

        dlg = workspace_dialog(
            self._page,
            title="Stash 暂存列表",
            icon=ft.Icons.UNARCHIVE_OUTLINED,
            width=540,
            content=body,
            actions=[ft.TextButton("关闭", on_click=lambda _: close_dialog(self._page))],
        )
        self._page.show_dialog(dlg)

    async def _stage_single(self, path: str) -> None:
        if not self.current_repo:
            return
        try:
            await asyncio.to_thread(self.git_service.stage_files, self.current_repo, [path])
            await self._refresh_repo_async(keep_diff=True)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    async def _unstage_single(self, path: str) -> None:
        if not self.current_repo:
            return
        try:
            await asyncio.to_thread(self.git_service.unstage_files, self.current_repo, [path])
            await self._refresh_repo_async(keep_diff=True)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    async def _on_stage_all(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        try:
            await asyncio.to_thread(self.git_service.stage_files, self.current_repo, None)
            self._show_snack("已暂存全部变更")
            await self._refresh_repo_async(keep_diff=True)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    async def _on_unstage_all(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        try:
            await asyncio.to_thread(self.git_service.unstage_files, self.current_repo, None)
            self._show_snack("已取消全部暂存")
            await self._refresh_repo_async(keep_diff=True)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    def _confirm_discard(self, path: str, untracked: bool) -> None:
        if not self.current_repo:
            return
        action_desc = "删除未跟踪文件" if untracked else "丢弃工作区修改"

        async def _do_discard(_ev: ft.ControlEvent) -> None:
            try:
                close_dialog(self._page)
            except Exception:
                pass
            try:
                await asyncio.to_thread(
                    self.git_service.discard_file, self.current_repo, path, untracked=untracked
                )
                self._show_snack(f"已{action_desc}：{Path(path).name}")
                await self._refresh_repo_async(keep_diff=False)
            except GitWorkbenchError as ex:
                self._show_snack(str(ex))

        dlg = workspace_dialog(
            self._page,
            title=f"确认{action_desc}",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=440,
            content=ft.Text(
                f"此操作不可撤销，确定要对以下路径执行「{action_desc}」吗？\n\n{path}",
                size=12.5,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton(f"确认{action_desc}", on_click=_do_discard),
            ],
        )
        self._page.show_dialog(dlg)

    async def _load_file_diff(self, path: str, section: str) -> None:
        if not self.current_repo:
            return
        is_staged = section == "staged"
        scope_label = {"staged": "已暂存", "unstaged": "未暂存", "untracked": "未跟踪", "conflict": "冲突"}.get(section, section)
        scope_tone = {"staged": "success", "unstaged": "warn", "untracked": "info", "conflict": "error"}.get(section, "neutral")
        try:
            diff_text = await asyncio.to_thread(
                self.git_service.get_diff,
                self.current_repo,
                file_path=path,
                staged=is_staged,
            )
            self.current_diff_scope = section
            self._render_diff(path, diff_text, scope_label=scope_label, scope_tone=scope_tone)
            self._safe_update()
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    async def _load_commit_diff(self, commit_hash: str, subject: str) -> None:
        if not self.current_repo:
            return
        try:
            diff_text = await asyncio.to_thread(
                self.git_service.get_diff,
                self.current_repo,
                commit=commit_hash,
            )
            self.current_diff_scope = "commit"
            self._render_diff(
                f"{commit_hash[:7]} · {subject[:48]}",
                diff_text,
                scope_label="历史提交",
                scope_tone="info",
            )
            self._safe_update()
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))

    async def _on_copy_diff(self, _e: ft.ControlEvent) -> None:
        if not self.current_diff_text:
            self._show_snack("当前没有可复制的 Diff 内容")
            return
        await ft.Clipboard().set(self.current_diff_text)
        self._show_snack("已复制当前 Diff")

    def _on_open_review_dialog(self, _e: ft.ControlEvent) -> None:
        warnings = list(self.current_review.get("warnings") or [])
        if not warnings:
            return
        rows: list[ft.Control] = []
        for w in warnings:
            sev = str(w.get("severity") or "info")
            tone = "error" if sev == "error" else ("warn" if sev == "warn" else "info")
            loc = f"{w.get('file', '')}:{w.get('line')}" if w.get("line") else str(w.get("file") or "")
            rows.append(
                SurfaceContainer(
                    surface_role="input",
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    content=ft.Row(
                        controls=[
                            status_pill(sev.upper(), tone=tone),
                            ft.Column(
                                [
                                    ft.Text(str(w.get("message") or ""), size=12, weight=ft.FontWeight.W_500),
                                    ft.Text(loc, size=10.5, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        dlg = workspace_dialog(
            self._page,
            title="Diff 风险体检详情",
            icon=ft.Icons.HEALTH_AND_SAFETY_OUTLINED,
            width=580,
            content=ft.Column(rows, spacing=6, scroll=ft.ScrollMode.AUTO, height=340),
            actions=[ft.TextButton("关闭", on_click=lambda _: close_dialog(self._page))],
        )
        self._page.show_dialog(dlg)

    def _build_local_llm_callable(self) -> Optional[Callable[[str], str]]:
        """若本地 AI 推理引擎已加载闲置对话/视觉模型，返回轻量直通调用函数；否则返回 None。"""
        try:
            from services.local_ai_engine_service import LocalAiEngineService

            engine = LocalAiEngineService.instance(self.config_service)
            loaded = getattr(engine, "loaded_model", None)
            if (
                not getattr(engine, "api_base_url", None)
                or not isinstance(loaded, dict)
                or str(loaded.get("capability") or "") not in ("chat", "vision")
                or int(getattr(engine, "_active_generations", 0) or 0) > 0
            ):
                return None

            def _call(prompt: str) -> str:
                res = engine.stream_chat_completion(
                    [{"role": "user", "content": prompt}],
                    temperature=0.2,
                    max_tokens=160,
                    enable_thinking=False,
                    direct=True,
                )
                return str(res.get("answer") or "").strip()

            return _call
        except Exception:
            return None

    async def _on_generate_commit_message(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        self._set_busy(True, "正在分析变更并生成 Commit Message...")
        try:
            def _work() -> tuple[str, bool]:
                assert self.current_repo is not None
                diff_txt = self.git_service.get_diff(self.current_repo, staged=True)
                if not diff_txt.strip():
                    diff_txt = self.git_service.get_diff(self.current_repo, staged=False)
                llm_fn = self._build_local_llm_callable()
                return self.git_service.suggest_commit_message_with_meta(
                    self.status_data, diff_txt, llm_fn=llm_fn
                )

            msg, used_llm = await asyncio.to_thread(_work)
            self.commit_input.value = msg
            self._show_snack("已使用本地 AI 生成 Commit Message" if used_llm else "已按规范规则生成 Commit Message")
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))
        except Exception as ex:
            logger.error(f"Generate commit msg failed: {ex}")
            self._show_snack(f"生成失败：{ex}")
        finally:
            self._set_busy(False)

    async def _on_commit_click(self, _e: ft.ControlEvent) -> None:
        if not self.current_repo:
            self._show_snack("请先打开 Git 仓库")
            return
        msg = (self.commit_input.value or "").strip()
        amend = bool(self.amend_switch.value)
        if not msg and not amend:
            self._show_snack("请输入 Commit Message")
            return
        self._set_busy(True, "正在提交...")
        try:
            out = await asyncio.to_thread(self.git_service.commit, self.current_repo, msg, amend=amend)
            self.commit_input.value = ""
            self.amend_switch.value = False
            self._show_snack(out.splitlines()[0][:80] if out else "提交成功")
            await self._refresh_repo_async(keep_diff=False)
        except GitWorkbenchError as ex:
            self._show_snack(str(ex))
        finally:
            self._set_busy(False)
