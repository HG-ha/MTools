# -*- coding: utf-8 -*-
"""分布式 ID（UUID v7 / ULID / Snowflake / ObjectId）生成与反解视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    kv_row,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_ops_service import DevOpsService


class IdInspectorView(ft.Container):
    """生成并反解 UUID v1/v4/v7、ULID、Snowflake 64位 ID 与 MongoDB ObjectId。"""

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
            "ID 工具",
            "批量生成 UUID v7 / ULID / Snowflake / ObjectId / NanoID，并反解其中嵌入的时间戳与节点信息",
            self._on_back_click,
        )

        self.kind_dropdown = workspace_dropdown(
            label="ID 类型",
            value="uuid7",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option(key="uuid7", text="UUID v7 (时序)"),
                ft.dropdown.Option(key="ulid", text="ULID"),
                ft.dropdown.Option(key="snowflake", text="Snowflake 64位"),
                ft.dropdown.Option(key="objectid", text="MongoDB ObjectId"),
                ft.dropdown.Option(key="nanoid", text="NanoID"),
                ft.dropdown.Option(key="uuid1", text="UUID v1"),
                ft.dropdown.Option(key="uuid4", text="UUID v4"),
            ],
            on_select=lambda e: self._generate(),
        )
        self.count_input = workspace_text_field(label="数量", value="5", width=85, dense=True)
        self.inspect_input = workspace_text_field(
            label="粘贴任意 UUID / ULID / KSUID / ObjectId / Snowflake / NanoID 进行反解",
            value="",
            hint_text="粘贴要解析的 ID...",
            expand=True,
            dense=True,
            on_change=lambda e: self._inspect(),
        )

        self.gen_output = workspace_text_field(
            label="批量生成结果",
            multiline=True,
            min_lines=12,
            read_only=True,
            expand=True,
        )
        self.inspect_panel = StructuredResultPanel(
            "ID 反解详情",
            empty_icon=ft.Icons.FINGERPRINT,
            empty_title="粘贴或生成任意 ID 自动反解",
            empty_hint="支持 UUID v1~v7 / ULID / KSUID / ObjectId / Snowflake / NanoID",
            expand=1,
        )

        gen_bar = ft.Row(
            controls=[
                self.kind_dropdown,
                self.count_input,
                ft.FilledButton("批量生成", icon=ft.Icons.FINGERPRINT, on_click=lambda e: self._generate()),
                ft.OutlinedButton("复制列表", icon=ft.Icons.COPY, on_click=self._on_copy),
            ],
            spacing=PADDING_SMALL,
            wrap=True,
        )
        inspect_bar = ft.Row(
            controls=[
                self.inspect_input,
                ft.FilledButton("解析 ID", icon=ft.Icons.SEARCH, on_click=lambda e: self._inspect()),
            ],
            spacing=PADDING_SMALL,
        )

        self.content = ft.Column(
            controls=[
                header,
                gen_bar,
                inspect_bar,
                ResizableSplitRow(
                    workspace_panel(self.gen_output, expand=1),
                    self.inspect_panel,
                    page=self._page,
                    initial_ratio=0.48,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _generate(self) -> None:
        try:
            cnt = int((self.count_input.value or "5").strip())
            ids = DevOpsService.generate_ids(kind=self.kind_dropdown.value or "uuid7", count=cnt)
            self.gen_output.value = "\n".join(ids)
            if ids:
                self.inspect_input.value = ids[0]
                self._inspect()
        except Exception as exc:
            self.gen_output.value = f"// 生成失败: {exc}"
        self._safe_update()

    def _inspect(self) -> None:
        raw = (self.inspect_input.value or "").strip()
        if not raw:
            self.inspect_panel.set_empty()
            self._safe_update()
            return
        try:
            res = DevOpsService.inspect_id(raw)
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            label_map = {
                "type": "ID 类型",
                "canonical": "标准格式",
                "hex": "十六进制",
                "version": "版本号",
                "variant": "变体",
                "has_timestamp": "含时间戳",
                "datetime_utc": "UTC 时间",
                "datetime_local": "本地时间",
                "timestamp_utc": "UTC 时间",
                "timestamp_local": "本地时间",
                "timestamp_ms": "毫秒时间戳",
                "timestamp_s": "秒级时间戳",
                "datacenter_id": "数据中心 ID",
                "worker_id": "工作节点 ID",
                "sequence": "序列号",
                "machine_or_random": "机器/随机段",
                "counter": "计数器",
                "length": "字符长度",
                "entropy_bits": "估计熵 (bits)",
                "alphabet": "字符集",
                "note": "说明",
            }
            id_type = str(res.get("type", "未知"))
            pills = [status_pill(id_type, tone="info")]
            ts_badge = res.get("timestamp_local") or res.get("datetime_local") or res.get("datetime_utc")
            if ts_badge:
                pills.append(status_pill(f"时间 · {ts_badge}", tone="ok"))
            rows = []
            for k, v in res.items():
                if k == "type" or v is None or v == "":
                    continue
                lbl = label_map.get(k, str(k))
                val_s = str(v)
                rows.append(
                    kv_row(
                        lbl,
                        val_s,
                        label_width=68,
                        on_copy=lambda _, txt=val_s: self._page.run_task(self._copy_text, txt),
                    )
                )
            self.inspect_panel.set_sections([ft.Row(pills, spacing=6, wrap=True), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.inspect_panel.set_message(f"解析失败: {exc}", tone="error")
        self._safe_update()

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    async def _on_copy(self, e=None) -> None:
        if self.gen_output.value:
            await ft.Clipboard().set(self.gen_output.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("ID 列表已复制"), duration=2000))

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
