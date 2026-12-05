# -*- coding: utf-8 -*-
"""LLM Token 计数、费用估算、RAG 切片与 Prompt 工坊视图模块。"""

from __future__ import annotations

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
from services.dev_advanced_service import DevAdvancedService
from utils.file_utils import pick_files
from utils.tool_handoff import build_handoff_menu


class LlmTokenView(ft.Container):
    """离线估算 Token 与多模型费用、RAG 文档重叠切片、Prompt 模板渲染与版本 Diff。"""

    SUPPORTED_EXTENSIONS = {".txt", ".md", ".json", ".py", ".log"}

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
        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="tokens",
            width=220,
            dense=True,
            options=[
                ft.dropdown.Option(key="tokens", text="Token 估算与模型费用"),
                ft.dropdown.Option(key="rag", text="RAG 文档重叠切片"),
                ft.dropdown.Option(key="template", text="Prompt 模板变量渲染"),
                ft.dropdown.Option(key="diff", text="双版本 Prompt Diff"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.strategy_dropdown = workspace_dropdown(
            label="切块策略",
            value="paragraph",
            width=150,
            dense=True,
            options=[
                ft.dropdown.Option(key="paragraph", text="按段落"),
                ft.dropdown.Option(key="sentence", text="按句子"),
                ft.dropdown.Option(key="fixed", text="固定窗口"),
            ],
            on_select=lambda e: self._run(),
        )
        self.strategy_dropdown.visible = False
        self.chunk_tokens_input = workspace_text_field(label="每块上限 Token", value="200", width=135, dense=True, on_change=lambda e: self._run())
        self.overlap_input = workspace_text_field(label="重叠 Token", value="30", width=115, dense=True, on_change=lambda e: self._run())
        self.chunk_tokens_input.visible = False
        self.overlap_input.visible = False

        self.input_field = workspace_text_field(
            label="输入文本 / Prompt 模板",
            value="",
            hint_text="粘贴文本、文档或 {{var}} Prompt 模板...",
            multiline=True,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.aux_field = workspace_text_field(
            label="变量 JSON 或 Prompt v2",
            value="",
            hint_text='模板变量 JSON（如 {"role": "..."}）或对比版本 Prompt v2',
            multiline=True,
            expand=True,
            on_change=lambda e: self._run(),
        )
        self.aux_panel = workspace_panel(self.aux_field, expand=1)
        self.aux_panel.visible = False

        self.output_field = workspace_text_field(
            label="分析结果 / 切块预览",
            multiline=True,
            read_only=True,
            expand=True,
        )
        self.summary_text = ft.Text("", size=13, weight=ft.FontWeight.W_500)

        handoff_btn = build_handoff_menu(
            self._page,
            lambda: self.output_field.value or self.input_field.value or "",
            [
                ("others.pii_redact", "发送到 信息脱敏"),
                ("dev.text_process", "发送到 文本处理"),
                ("dev.json_query_diff", "发送到 JSON 对比"),
            ],
        )
        header = tool_header(
            "Token 工具",
            "离线估算多模型 Token 与费用、RAG 长文档重叠切片、Prompt 模板渲染与版本 Diff",
            self._on_back_click,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.strategy_dropdown,
                self.chunk_tokens_input,
                self.overlap_input,
                ft.OutlinedButton("导入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ft.FilledButton("执行分析", icon=ft.Icons.AUTO_AWESOME, on_click=lambda e: self._run()),
                ft.OutlinedButton("复制结果", icon=ft.Icons.COPY, on_click=self._on_copy),
                handoff_btn,
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.main_split = ResizableSplitRow(
            workspace_panel(self.input_field, expand=1),
            ResizableSplitRow(
                self.aux_panel,
                workspace_panel(self.output_field, expand=1),
                page=self._page,
                initial_ratio=0.5,
            ),
            page=self._page,
            initial_ratio=0.5,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                self.summary_text,
                self.main_split,
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        m = self.mode_dropdown.value or "tokens"
        self.strategy_dropdown.visible = m == "rag"
        self.chunk_tokens_input.visible = m == "rag"
        self.overlap_input.visible = m == "rag"
        has_aux = m in ("template", "diff")
        self.aux_panel.visible = has_aux
        self.main_split.initial_ratio = 0.34 if has_aux else 0.5
        self.main_split.set_ratio(self.main_split.initial_ratio, notify=False)
        self.aux_field.label = "模板变量 JSON" if m == "template" else "Prompt v2（对比版本）"
        self._run()

    def _run(self) -> None:
        m = self.mode_dropdown.value or "tokens"
        raw = self.input_field.value or ""
        if not raw.strip():
            self.summary_text.value = ""
            self.output_field.value = ""
            self._safe_update()
            return
        try:
            if m == "tokens":
                res = DevAdvancedService.estimate_tokens(raw)
                self.summary_text.value = (
                    f"估算 Token: {res['estimated_tokens']}  |  字符: {res['chars']}  |  "
                    f"汉字: {res['cjk_chars']}  |  英文词: {res['latin_words']}  |  UTF-8: {res['utf8_bytes']} B"
                )
                lines = ["=== 主流模型上下文与参考费用（假设输出≈输入×0.5） ===", ""]
                for row in res["models"]:
                    lines.append(
                        f"{row['name']:<20} 上下文占比: {row['context_usage_percent']:>7.4f}%   "
                        f"输入约 ${row['input_cost_usd']:.6f}   总计约 ${row['est_total_cost_usd']:.6f}"
                    )
                self.output_field.value = "\n".join(lines)
            elif m == "rag":
                res = DevAdvancedService.chunk_text_rag(
                    raw,
                    max_tokens=int((self.chunk_tokens_input.value or "200").strip()),
                    overlap_tokens=int((self.overlap_input.value or "30").strip()),
                    strategy=self.strategy_dropdown.value or "paragraph",
                )
                self.summary_text.value = f"切块策略: {res['strategy']}  |  共生成 {res['chunk_count']} 个 Chunk"
                lines = []
                for ch in res["chunks"]:
                    lines.append(f"--- Chunk #{ch['index']} ({ch['estimated_tokens']} tokens, {ch['chars']} chars) ---")
                    lines.append(ch["text"])
                    lines.append("")
                self.output_field.value = "\n".join(lines)
            elif m == "template":
                vars_obj = json.loads(self.aux_field.value or "{}")
                res = DevAdvancedService.render_prompt_template(raw, vars_obj)
                miss = ", ".join(res["missing_variables"]) or "无"
                self.summary_text.value = f"识别变量 {len(res['variables_found'])} 个  |  缺失: {miss}  |  渲染后约 {res['estimated_tokens']} tokens"
                self.output_field.value = res["rendered"]
            else:
                diff = DevAdvancedService.diff_prompts(raw, self.aux_field.value or "")
                self.summary_text.value = "Unified Diff 对比完成"
                self.output_field.value = diff
        except Exception as exc:
            self.summary_text.value = f"执行失败: {exc}"
            self.output_field.value = f"// 错误: {exc}"
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self.input_field.value = valid[0].read_text(encoding="utf-8", errors="replace")[:300_000]
            self._run()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择文本或 Markdown 文件")
        if picked:
            self.add_files([Path(picked[0].path)])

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
