# -*- coding: utf-8 -*-
"""CSV / JSON 数据分组聚合与离线图表 PNG 导出视图模块。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    WorkspacePreviewPanel,
    metric_card,
    progress_bar_row,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_advanced_service import OthersAdvancedService
from utils.file_utils import get_unique_path, pick_files


class DataChartView(ft.Container):
    """对 CSV/TSV/JSON 数据分组聚合（SUM/AVG/COUNT/MIN/MAX），并离线渲染高清柱状/折线/饼图 PNG。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "数据图表",
            "拖入或粘贴 CSV/JSON 数据做分组聚合统计，一键离线渲染高清柱状图 / 折线图 / 饼图 PNG",
            self._on_back_click,
        )

        self.group_input = workspace_text_field(label="分组列", value="", hint_text="如 dept", width=120, dense=True)
        self.val_input = workspace_text_field(label="统计数值列", value="", hint_text="如 sales", width=115, dense=True)
        self.agg_dropdown = workspace_dropdown(
            label="聚合方式",
            value="sum",
            width=145,
            dense=True,
            options=[
                ft.dropdown.Option(key="sum", text="求和 (SUM)"),
                ft.dropdown.Option(key="avg", text="均值 (AVG)"),
                ft.dropdown.Option(key="count", text="计数 (COUNT)"),
                ft.dropdown.Option(key="max", text="最大 (MAX)"),
                ft.dropdown.Option(key="min", text="最小 (MIN)"),
            ],
        )
        self.chart_dropdown = workspace_dropdown(
            label="图表类型",
            value="bar",
            width=145,
            dense=True,
            options=[
                ft.dropdown.Option(key="bar", text="柱状图 (Bar)"),
                ft.dropdown.Option(key="line", text="折线图 (Line)"),
                ft.dropdown.Option(key="pie", text="饼图 (Pie)"),
            ],
        )
        self.title_input = workspace_text_field(label="图表标题", value="", hint_text="可选标题", width=135, dense=True)

        self.data_input = workspace_text_field(
            label="CSV / JSON 数组数据",
            value="",
            hint_text="粘贴 CSV / JSON 数组数据，或点击「导入文件」...",
            multiline=True,
            expand=True,
        )
        self._loaded_source_file: Optional[Path] = None
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, allow_same_as_source=True)
        self.stats_panel = StructuredResultPanel(
            "聚合统计明细",
            empty_icon=ft.Icons.LEADERBOARD_OUTLINED,
            empty_title="粘贴或导入数据后执行统计",
            expand=1,
        )
        self.chart_panel = WorkspacePreviewPanel(
            "图表预览",
            empty_icon=ft.Icons.BAR_CHART_ROUNDED,
            empty_title="暂无图表",
            expand=1,
        )

        toolbar = ft.Row(
            controls=[
                self.group_input,
                self.val_input,
                self.agg_dropdown,
                self.chart_dropdown,
                self.title_input,
                ft.OutlinedButton("导入文件", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_pick),
                ft.FilledButton("聚合并出图", icon=ft.Icons.BAR_CHART, on_click=lambda e: self._run()),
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
                self.output_bar,
                ResizableSplitRow(
                    workspace_panel(self.data_input, expand=1),
                    ResizableSplitRow(
                        self.stats_panel,
                        self.chart_panel,
                        page=self._page,
                        initial_ratio=0.46,
                    ),
                    page=self._page,
                    initial_ratio=0.38,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _run(self) -> None:
        raw = self.data_input.value or ""
        if not raw.strip():
            self.stats_panel.set_empty()
            self.chart_panel.clear()
            self._safe_update()
            return
        try:
            agg = OthersAdvancedService.aggregate_tabular_data(
                raw,
                group_by=self.group_input.value or "",
                value_col=self.val_input.value or "",
                agg=self.agg_dropdown.value or "sum",
            )
            items = agg.get("items") or []
            labels = [it["label"] for it in items]
            values = [it["value"] for it in items]
            out_dir = self.output_bar.resolve_dir(self._loaded_source_file)
            out_png = get_unique_path(out_dir / f"chart_{self.chart_dropdown.value}.png")
            chart_res = OthersAdvancedService.render_chart_png(
                labels,
                values,
                out_png,
                chart_type=self.chart_dropdown.value or "bar",
                title=self.title_input.value or "Chart",
            )
            self.output_bar.set_last_output(out_png)
            agg["chart_path"] = chart_res["output_path"]
            max_v = max((abs(float(v)) for v in values), default=1.0) or 1.0
            total_v = sum(float(v) for v in values)
            kpis = ft.Row(
                [
                    metric_card("分组数", str(len(items)), accent_color=ft.Colors.PRIMARY, min_width=95),
                    metric_card("总计", f"{total_v:.2f}", min_width=105),
                ],
                spacing=8,
                wrap=True,
            )
            bars = [
                progress_bar_row(
                    str(it["label"]),
                    f"{float(it['value']):.2f}" if isinstance(it["value"], float) else str(it["value"]),
                    abs(float(it["value"])) / max_v,
                )
                for it in items
            ]
            self.stats_panel.set_sections(
                [kpis, ft.Column(bars, spacing=2, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                raw_text=json.dumps(agg, ensure_ascii=False, indent=2),
                badge="统计完成",
                output_path=out_png,
            )
            self.chart_panel.set_image(str(out_png), meta=out_png.name)
        except Exception as exc:
            self.stats_panel.set_message(f"统计失败: {exc}", tone="error")
            self.chart_panel.clear()
        self._safe_update()

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            try:
                if valid[0].stat().st_size > 10 * 1024 * 1024:
                    self.stats_panel.set_message("文件过大（超过 10MB 预览上限）", tone="error")
                    self._safe_update()
                    return
                self._loaded_source_file = valid[0]
                self.data_input.value = valid[0].read_text(encoding="utf-8-sig", errors="replace")[:300_000]
            except Exception as exc:
                self.stats_panel.set_message(f"读取文件失败: {exc}", tone="error")
                self._safe_update()
                return
            self._run()

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(self._page, dialog_title="选择 CSV 或 JSON 数据文件", allowed_extensions=["csv", "tsv", "json"])
        if picked:
            self.add_files([Path(picked[0].path)])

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
