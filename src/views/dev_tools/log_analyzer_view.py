# -*- coding: utf-8 -*-
"""日志分析与 JSONL 过滤视图模块（内置数百 MB ~ GB 级大文件 1MB 缓冲流式扫描引擎、异步防抖与分页预览）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_ops_service import DevOpsService
from utils.file_utils import pick_files, reveal_in_file_manager, save_file
from utils.lifecycle import is_control_mounted


def _fmt_size(n: int) -> str:
    val = float(max(0, n))
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{int(val)} B" if u == "B" else f"{val:.2f} {u}"
        val /= 1024.0
    return f"{val:.2f} GB"


class LogAnalyzerView(ft.Container):
    """按日志级别统计、正则/关键字过滤、聚合高频报错并自动提取 JSONL 字段（支持数百 MB 大文件流式零卡顿扫描）。"""

    SUPPORTED_EXTENSIONS = {".log", ".txt", ".jsonl", ".ndjson"}
    LARGE_FILE_THRESHOLD = 256 * 1024  # > 256KB 自动切换大文件流式引擎，拒绝一次性塞入 TextField
    PAGE_SIZE = 200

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

        self._disposed = False
        self._streaming_file: Optional[Path] = None
        self._streaming_file_size: int = 0
        self._cancel_evt: Optional[threading.Event] = None
        self._debounce_seq: int = 0
        self._last_result: Optional[dict[str, Any]] = None
        self._page_idx: int = 0

        self._build_ui()

    def _is_mock_page(self) -> bool:
        return self._page is None or type(self._page).__name__ == "MagicMock"

    def _safe_update(self) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _snack(self, msg: str, *, error: bool = False) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(msg),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2200,
                )
            )
        except Exception:
            pass

    def _build_ui(self) -> None:
        self.mode_pill = status_pill("文本即时模式", tone="neutral")
        self.close_file_btn = ft.OutlinedButton(
            "退出大文件模式",
            icon=ft.Icons.CLOSE,
            visible=False,
            on_click=self._exit_large_file_mode,
        )

        header = tool_header(
            "日志分析",
            "",
            self._on_back_click,
            actions=[self.mode_pill, self.close_file_btn],
        )

        self.level_dropdown = workspace_dropdown(
            value="ALL",
            width=124,
            options=[
                ft.dropdown.Option("ALL", "全部级别"),
                ft.dropdown.Option("ERROR", "ERROR"),
                ft.dropdown.Option("WARN", "WARN"),
                ft.dropdown.Option("INFO", "INFO"),
                ft.dropdown.Option("DEBUG", "DEBUG"),
            ],
            on_select=lambda _: self._schedule_analyze(immediate=True),
        )
        self.kw_input = workspace_text_field(
            hint_text="输入关键字或正则表达式过滤...",
            prefix_icon=ft.Icons.SEARCH,
            value="",
            width=250,
            on_change=lambda _: self._schedule_analyze(immediate=False),
            on_submit=lambda _: self._schedule_analyze(immediate=True),
        )
        self.regex_cb = ft.Checkbox(
            label="正则",
            value=False,
            on_change=lambda _: self._schedule_analyze(immediate=True),
        )

        self.scan_progress = ft.ProgressBar(value=0.0, height=4, border_radius=2, visible=False)
        self.summary_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True)

        self.prev_page_btn = ft.IconButton(
            icon=ft.Icons.CHEVRON_LEFT,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            tooltip="上一页匹配日志",
            disabled=True,
            on_click=lambda _: self._step_page(-1),
        )
        self.page_label = ft.Text("第 1/1 页", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT)
        self.next_page_btn = ft.IconButton(
            icon=ft.Icons.CHEVRON_RIGHT,
            icon_size=16,
            width=28,
            height=28,
            padding=0,
            tooltip="下一页匹配日志",
            disabled=True,
            on_click=lambda _: self._step_page(1),
        )
        self.pager_row = ft.Row(
            [self.prev_page_btn, self.page_label, self.next_page_btn],
            spacing=2,
            tight=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.log_input = workspace_text_field(
            label="原始日志 / JSONL（大文件自动启用首尾采样 + 后台全量流式扫描，绝不卡死 UI）",
            value="",
            hint_text="粘贴日志内容，或直接拖入数百 MB 的 .log / .jsonl 文件...",
            multiline=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
            on_change=lambda _: self._on_raw_text_edited(),
        )
        self.result_output = workspace_text_field(
            label="过滤后日志（分页展示，每页 200 行）与全量高频报错 Top 10",
            multiline=True,
            read_only=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )

        toolbar = ft.Row(
            controls=[
                self.level_dropdown,
                self.kw_input,
                ft.Container(self.regex_cb, width=78),
                ft.OutlinedButton("导入日志", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick_file),
                ft.FilledButton("立即分析", icon=ft.Icons.ANALYTICS, on_click=lambda _: self._schedule_analyze(immediate=True)),
                ft.OutlinedButton("复制当前页", icon=ft.Icons.COPY, on_click=self._on_copy),
                ft.OutlinedButton("流式导出命中行", icon=ft.Icons.SAVE_ALT, on_click=self._on_export_filtered),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        status_bar = ft.Row(
            [self.summary_text, self.pager_row],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                self.scan_progress,
                status_bar,
                ResizableSplitRow(
                    workspace_panel(self.log_input, expand=1),
                    workspace_panel(self.result_output, expand=1),
                    page=self._page,
                    initial_ratio=0.46,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _set_mode_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.mode_pill.bgcolor = p.bgcolor
        self.mode_pill.content = p.content

    def _cancel_inflight_scan(self) -> None:
        if self._cancel_evt is not None:
            self._cancel_evt.set()
            self._cancel_evt = None

    def _exit_large_file_mode(self, _=None) -> None:
        self._cancel_inflight_scan()
        self._streaming_file = None
        self._streaming_file_size = 0
        self.log_input.read_only = False
        self.log_input.value = ""
        self.result_output.value = ""
        self.summary_text.value = ""
        self.scan_progress.visible = False
        self.pager_row.visible = False
        self.close_file_btn.visible = False
        self._last_result = None
        self._set_mode_pill("文本即时模式", "neutral")
        self._safe_update()

    def _on_raw_text_edited(self) -> None:
        if self._streaming_file is not None:
            return
        self._schedule_analyze(immediate=False)

    def _schedule_analyze(self, *, immediate: bool = False) -> None:
        if self._is_mock_page():
            self._analyze_sync_fallback()
            return
        self._debounce_seq += 1
        seq = self._debounce_seq
        self._cancel_inflight_scan()

        async def _debounced() -> None:
            if not immediate:
                await asyncio.sleep(0.22)
            if self._disposed or seq != self._debounce_seq:
                return
            await self._run_analysis_async(seq)

        self._page.run_task(_debounced)

    def _analyze(self) -> None:
        """向后兼容同步入口（供单元测试直接调用）。"""
        self._analyze_sync_fallback()

    def _analyze_sync_fallback(self) -> None:
        try:
            if self._streaming_file is not None and self._streaming_file.is_file():
                res = DevOpsService.analyze_log_file_streaming(
                    self._streaming_file,
                    keyword=self.kw_input.value or "",
                    use_regex=bool(self.regex_cb.value),
                    level_filter=self.level_dropdown.value or "ALL",
                )
            else:
                raw = self.log_input.value or ""
                if not raw.strip():
                    self.summary_text.value = ""
                    self.result_output.value = ""
                    self.pager_row.visible = False
                    return
                res = DevOpsService.analyze_logs(
                    raw,
                    keyword=self.kw_input.value or "",
                    use_regex=bool(self.regex_cb.value),
                    level_filter=self.level_dropdown.value or "ALL",
                )
            self._page_idx = 0
            self._last_result = res
            self._render_result_page()
        except Exception as exc:
            self.result_output.value = f"// 分析失败: {exc}"

    async def _run_analysis_async(self, seq: int) -> None:
        kw = self.kw_input.value or ""
        use_re = bool(self.regex_cb.value)
        lvl = self.level_dropdown.value or "ALL"

        if self._streaming_file is not None and self._streaming_file.is_file():
            fpath = self._streaming_file
            cancel_evt = threading.Event()
            self._cancel_evt = cancel_evt
            self.scan_progress.value = 0.0
            self.scan_progress.visible = True
            self.summary_text.value = f"正在后台流式扫描 {fpath.name} ({_fmt_size(self._streaming_file_size)})..."
            self._safe_update()

            def _on_prog(done_b: int, total_b: int) -> None:
                if self._disposed or cancel_evt.is_set():
                    return
                ratio = min(1.0, float(done_b) / max(1.0, float(total_b)))

                async def _upd() -> None:
                    if not self._disposed and not cancel_evt.is_set():
                        self.scan_progress.value = ratio
                        self.summary_text.value = (
                            f"正在流式扫描 {fpath.name}: {_fmt_size(done_b)} / {_fmt_size(total_b)} ({int(ratio * 100)}%)"
                        )
                        self._safe_update()

                try:
                    self._page.run_task(_upd)
                except Exception:
                    pass

            try:
                res = await asyncio.to_thread(
                    DevOpsService.analyze_log_file_streaming,
                    fpath,
                    keyword=kw,
                    use_regex=use_re,
                    level_filter=lvl,
                    cancel_event=cancel_evt,
                    progress_cb=_on_prog,
                )
            except Exception as exc:
                self.scan_progress.visible = False
                self.result_output.value = f"// 分析失败: {exc}"
                self._safe_update()
                return

            if self._disposed or seq != self._debounce_seq or res.get("cancelled"):
                return
            self.scan_progress.visible = False
            self._page_idx = 0
            self._last_result = res
            self._render_result_page()
            self._safe_update()
            return

        raw = self.log_input.value or ""
        if not raw.strip():
            self.summary_text.value = ""
            self.result_output.value = ""
            self.pager_row.visible = False
            self._last_result = None
            self._safe_update()
            return

        try:
            res = await asyncio.to_thread(
                DevOpsService.analyze_logs,
                raw,
                keyword=kw,
                use_regex=use_re,
                level_filter=lvl,
            )
            if self._disposed or seq != self._debounce_seq:
                return
            self._page_idx = 0
            self._last_result = res
            self._render_result_page()
        except Exception as exc:
            self.result_output.value = f"// 分析失败: {exc}"
        self._safe_update()

    def _step_page(self, delta: int) -> None:
        res = self._last_result
        if not res:
            return
        lines = res.get("matched_lines") or []
        total_pages = max(1, (len(lines) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._page_idx = max(0, min(total_pages - 1, self._page_idx + delta))
        self._render_result_page()
        self._safe_update()

    def _render_result_page(self) -> None:
        res = self._last_result
        if not res:
            return
        lvl_str = "  ".join(f"{k}:{v}" for k, v in (res.get("levels") or {}).items())
        elapsed_part = f"  |  耗时: {res['elapsed_ms']} ms" if "elapsed_ms" in res else ""
        trunc_note = (
            f"（预览缓存前 {len(res['matched_lines'])} 条，点击「流式导出命中行」可导出全量 {res['matched_count']} 条）"
            if res.get("truncated_matches")
            else ""
        )
        self.summary_text.value = (
            f"总行数: {res['total_lines']:,}  |  命中: {res['matched_count']:,} {trunc_note}  |  级别分布: {lvl_str or '无'}{elapsed_part}"
        )

        matched_all = res.get("matched_lines") or []
        total_pages = max(1, (len(matched_all) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self._page_idx = max(0, min(total_pages - 1, self._page_idx))
        start = self._page_idx * self.PAGE_SIZE
        page_slice = matched_all[start : start + self.PAGE_SIZE]

        self.pager_row.visible = len(matched_all) > self.PAGE_SIZE
        self.page_label.value = f"第 {self._page_idx + 1}/{total_pages} 页"
        self.prev_page_btn.disabled = self._page_idx <= 0
        self.next_page_btn.disabled = self._page_idx >= total_pages - 1

        sections: list[str] = [
            f"=== 命中日志（显示 {start + 1 if page_slice else 0} ~ {start + len(page_slice)} / 已缓存 {len(matched_all)} 条，全量命中 {res['matched_count']:,} 条） ===",
            "\n".join(page_slice) if page_slice else "(无匹配日志行)",
        ]
        if res.get("top_errors"):
            sections.append("\n=== 全量高频报错 Top 10 ===")
            for e in res["top_errors"]:
                sections.append(f"[{e['count']:,} 次] {e['message']}")
        if res.get("is_jsonl"):
            cols = ", ".join(res.get("jsonl_columns") or [])
            sections.append(f"\n=== JSONL 结构化字段 ({cols}) ===")
            sections.append(json.dumps((res.get("jsonl_preview") or [])[:10], ensure_ascii=False, indent=2))
        self.result_output.value = "\n".join(sections)

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if not valid:
            return
        target = valid[0]
        fsize = target.stat().st_size
        self._cancel_inflight_scan()

        if fsize > self.LARGE_FILE_THRESHOLD:
            self._streaming_file = target
            self._streaming_file_size = fsize
            preview = DevOpsService.read_file_head_tail_preview(target)
            self.log_input.read_only = True
            self.log_input.value = preview["preview_text"]
            self.close_file_btn.visible = True
            self._set_mode_pill(f"大文件流式引擎 · {target.name} ({_fmt_size(fsize)})", "info")
            self._schedule_analyze(immediate=True)
        else:
            self._streaming_file = None
            self._streaming_file_size = 0
            self.log_input.read_only = False
            self.log_input.value = target.read_text(encoding="utf-8", errors="replace")
            self.close_file_btn.visible = False
            self._set_mode_pill(f"文件模式 · {target.name} ({_fmt_size(fsize)})", "success")
            self._schedule_analyze(immediate=True)

    async def _on_pick_file(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择日志文件（支持数百 MB ~ GB 级大文件流式分析）",
            allowed_extensions=["log", "txt", "jsonl", "ndjson"],
        )
        if picked:
            self.add_files([Path(picked[0].path)])

    async def _on_copy(self, e=None) -> None:
        if self.result_output.value:
            await ft.Clipboard().set(self.result_output.value)
            self._snack("当前页分析结果已复制")

    async def _on_export_filtered(self, e=None) -> None:
        if self._is_mock_page():
            return
        default_name = f"filtered_{self._streaming_file.stem}.log" if self._streaming_file else "filtered_logs.log"
        dst_str = await save_file(self._page, dialog_title="导出匹配日志行", file_name=default_name)
        if not dst_str:
            return
        dst = Path(dst_str)
        try:
            if self._streaming_file is not None and self._streaming_file.is_file():
                self._snack("正在后台流式导出全量匹配日志...")
                cnt = await asyncio.to_thread(
                    DevOpsService.export_filtered_log_file,
                    self._streaming_file,
                    dst,
                    keyword=self.kw_input.value or "",
                    use_regex=bool(self.regex_cb.value),
                    level_filter=self.level_dropdown.value or "ALL",
                )
                self._snack(f"已流式导出 {cnt:,} 行匹配日志")
            else:
                res = self._last_result
                lines = (res.get("matched_lines") or []) if res else []
                dst.write_text("\n".join(lines), encoding="utf-8")
                self._snack(f"已导出 {len(lines):,} 行匹配日志")
            reveal_in_file_manager(dst)
        except Exception as exc:
            self._snack(f"导出失败: {exc}", error=True)

    def _on_back_click(self, e=None) -> None:
        self._cancel_inflight_scan()
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        self._disposed = True
        self._cancel_inflight_scan()
        self._last_result = None
        self.on_back = None
        self.content = None
