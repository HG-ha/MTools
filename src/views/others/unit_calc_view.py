# -*- coding: utf-8 -*-
"""全能单位换算与安全科学计算器视图模块。"""

from __future__ import annotations

import json
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_pro_service import OthersProService


class UnitCalcView(ft.Container):
    """长度/重量/温度/面积/速度/CSS (px/rem/vw/vh) 换算与 AST 安全数学表达式计算器。"""

    _CATEGORY_UNITS: dict[str, list[str]] = {
        "css": ["px", "rem", "em", "pt", "vw", "vh"],
        "length": ["mm", "cm", "m", "km", "in", "ft", "yd", "mi"],
        "weight": ["mg", "g", "kg", "t", "oz", "lb"],
        "temperature": ["C", "F", "K"],
        "area": ["mm2", "cm2", "m2", "ha", "km2", "ft2", "acre"],
        "volume": ["ml", "l", "m3", "gal_us", "cup"],
        "speed": ["m/s", "km/h", "mph", "knot"],
        "time": ["ms", "s", "min", "h", "day", "week"],
        "pressure": ["Pa", "kPa", "MPa", "bar", "atm", "psi"],
        "angle": ["deg", "rad", "grad", "turn"],
    }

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
        self.padding = ft.Padding.only(left=PADDING_MEDIUM, right=PADDING_MEDIUM, top=PADDING_MEDIUM, bottom=PADDING_MEDIUM)
        self._math_vars: dict[str, object] = {}
        self._math_tape: list[dict[str, object]] = []
        self._math_history: list[str] = []
        self._math_hist_idx: int = 0
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header("单位换算", "涵盖 CSS (px/rem/vw)、长度/重量/温度/时间等物理单位换算与安全科学公式计算器", self._on_back_click)

        self.cat_dropdown = workspace_dropdown(
            label="换算类别",
            value="css",
            width=170,
            dense=True,
            options=[
                ft.dropdown.Option(key="css", text="CSS 尺寸 (px/rem)"),
                ft.dropdown.Option(key="length", text="长度"),
                ft.dropdown.Option(key="weight", text="重量"),
                ft.dropdown.Option(key="temperature", text="温度"),
                ft.dropdown.Option(key="area", text="面积"),
                ft.dropdown.Option(key="volume", text="体积"),
                ft.dropdown.Option(key="speed", text="速度"),
                ft.dropdown.Option(key="time", text="时间"),
                ft.dropdown.Option(key="pressure", text="压强"),
                ft.dropdown.Option(key="angle", text="角度"),
            ],
            on_select=lambda e: self._on_cat_change(),
        )
        self.unit_dropdown = workspace_dropdown(
            label="源单位",
            value="px",
            width=120,
            dense=True,
            options=[ft.dropdown.Option(key=u, text=u) for u in self._CATEGORY_UNITS["css"]],
            on_select=lambda e: self._convert_units(),
        )
        self.val_input = workspace_text_field(label="输入数值", value="", hint_text="如 24", width=105, dense=True, on_change=lambda e: self._convert_units())
        self.unit_panel = StructuredResultPanel(
            "全单位换算表",
            empty_icon=ft.Icons.STRAIGHTEN,
            empty_title="输入数值实时换算全部单位",
            empty_hint="每一项均可一键复制，支持 CSS / 长度 / 重量 / 温度 / 速度等 10 类单位",
            expand=True,
        )

        self.expr_input = workspace_text_field(
            hint_text="输入公式或变量赋值按回车记入纸带（如 price = 199*0.85 、 ans * 12）",
            value="",
            expand=True,
            dense=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=13),
            on_change=lambda e: self._preview_expr(),
            on_submit=lambda e: self._commit_expr(),
        )
        self.live_preview_txt = ft.Text("", size=12, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY)
        self.vars_row = ft.Row(spacing=5, run_spacing=4, wrap=True, visible=False)
        self.tape_col = ft.Column(
            spacing=6,
            scroll=ft.ScrollMode.AUTO,
            auto_scroll=True,
            expand=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.tape_empty = empty_state_box(
            ft.Icons.CALCULATE_OUTLINED,
            "交互式科学计算纸带",
            "按回车连续记录计算步骤；支持变量赋值（r = 5）与 ans 引用上一步结果（2 * pi * r）",
        )

        unit_panel = workspace_panel(
            ft.Column(
                [
                    ft.Text("单位换算", weight=ft.FontWeight.W_600),
                    ft.Row([self.cat_dropdown, self.val_input, self.unit_dropdown], spacing=PADDING_SMALL, wrap=True),
                    self.unit_panel,
                ],
                expand=True,
                spacing=8,
            ),
            expand=1,
        )
        math_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("交互式计算纸带", weight=ft.FontWeight.W_600),
                            ft.Container(expand=True),
                            self.live_preview_txt,
                            ft.IconButton(
                                icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
                                icon_size=16,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="清空纸带与变量",
                                on_click=lambda _: self._clear_tape(),
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.vars_row,
                    SurfaceContainer(
                        surface_role="card",
                        expand=True,
                        padding=8,
                        border_radius=9,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Column([self.tape_empty, self.tape_col], expand=True, spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                    ),
                    ft.Row(
                        [
                            ft.Text(">>>", size=12, weight=ft.FontWeight.W_700, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY),
                            self.expr_input,
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_ARROW_UP,
                                icon_size=18,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="上一条算式",
                                on_click=lambda _: self._navigate_math_history(-1),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.KEYBOARD_ARROW_DOWN,
                                icon_size=18,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="下一条算式",
                                on_click=lambda _: self._navigate_math_history(1),
                            ),
                            ft.FilledButton("计算", icon=ft.Icons.KEYBOARD_RETURN, on_click=lambda e: self._commit_expr()),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                expand=True,
                spacing=8,
            ),
            expand=1,
        )

        self.content = ft.Column(
            controls=[
                header,
                ResizableSplitRow(
                    unit_panel,
                    math_panel,
                    page=self._page,
                    initial_ratio=0.50,
                ),
            ],
            expand=True,
            spacing=10,
        )

    def _on_cat_change(self) -> None:
        units = self._CATEGORY_UNITS.get(self.cat_dropdown.value or "css", ["px"])
        self.unit_dropdown.options = [ft.dropdown.Option(key=u, text=u) for u in units]
        self.unit_dropdown.value = units[0]
        self._convert_units()

    def _convert_units(self) -> None:
        raw = (self.val_input.value or "").strip()
        if not raw:
            self.unit_panel.set_empty()
            self._safe_update()
            return
        try:
            res = OthersProService.convert_unit(
                float(raw),
                self.cat_dropdown.value or "css",
                self.unit_dropdown.value or "px",
            )
            all_vals = res.get("all") or {}
            raw_json = json.dumps(all_vals, ensure_ascii=False, indent=2)
            rows = [
                kv_row(str(u), str(v), label_width=90, on_copy=lambda _, val=str(v): self._page.run_task(self._copy_text, val))
                for u, v in all_vals.items()
            ]
            self.unit_panel.set_sections([ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.unit_panel.set_message(f"换算失败: {exc}", tone="error")
        self._safe_update()

    def _preview_expr(self) -> None:
        raw = (self.expr_input.value or "").strip()
        if not raw:
            self.live_preview_txt.value = ""
            self._safe_update()
            return
        try:
            temp_vars = dict(self._math_vars)
            res = OthersProService.eval_math_expression(raw, variables=temp_vars)
            self.live_preview_txt.value = f"= {res['result']}"
            self.live_preview_txt.color = ft.Colors.PRIMARY
        except Exception:
            self.live_preview_txt.value = ""
        self._safe_update()

    def _navigate_math_history(self, delta: int) -> None:
        if not self._math_history:
            return
        self._math_hist_idx = max(0, min(len(self._math_history), self._math_hist_idx + delta))
        self.expr_input.value = (
            self._math_history[self._math_hist_idx]
            if self._math_hist_idx < len(self._math_history)
            else ""
        )
        self._preview_expr()

    def _clear_tape(self) -> None:
        self._math_vars.clear()
        self._math_tape.clear()
        self.tape_col.controls.clear()
        self.tape_col.visible = False
        self.tape_empty.visible = True
        self.vars_row.controls.clear()
        self.vars_row.visible = False
        self.live_preview_txt.value = ""
        self._safe_update()

    def _render_vars_pills(self) -> None:
        self.vars_row.controls.clear()
        if not self._math_vars:
            self.vars_row.visible = False
            return
        self.vars_row.visible = True
        for k, v in self._math_vars.items():
            self.vars_row.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                    border_radius=10,
                    ink=True,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER if k == "ans" else ft.Colors.SURFACE_CONTAINER_HIGH,
                    tooltip=f"点击插入变量 {k}",
                    on_click=lambda _, name=k: self._insert_var(name),
                    content=ft.Text(
                        f"{k} = {v}",
                        size=11,
                        font_family=MONO_FONT_FAMILY,
                        color=ft.Colors.ON_PRIMARY_CONTAINER if k == "ans" else ft.Colors.ON_SURFACE,
                    ),
                )
            )

    def _insert_var(self, name: str) -> None:
        cur = self.expr_input.value or ""
        self.expr_input.value = f"{cur}{name}"
        self._preview_expr()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._focus_expr)

    async def _focus_expr(self) -> None:
        try:
            await self.expr_input.focus()
        except Exception:
            pass

    def _commit_expr(self) -> None:
        raw = (self.expr_input.value or "").strip()
        if not raw:
            return
        if raw.lower() in ("clear", "cls"):
            self.expr_input.value = ""
            self._clear_tape()
            if self._page and hasattr(self._page, "run_task"):
                self._page.run_task(self._focus_expr)
            return

        if not self._math_history or self._math_history[-1] != raw:
            self._math_history.append(raw)
        self._math_hist_idx = len(self._math_history)

        self.tape_empty.visible = False
        self.tape_col.visible = True

        try:
            res = OthersProService.eval_math_expression(raw, variables=self._math_vars)
            val_str = str(res["result"])
            step_no = len(self._math_tape) + 1
            self._math_tape.append(res)
            self.tape_col.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    content=ft.Row(
                        [
                            ft.Text(f"#{step_no}", size=10, color=ft.Colors.ON_SURFACE_VARIANT, font_family=MONO_FONT_FAMILY),
                            ft.Text(raw, size=12, font_family=MONO_FONT_FAMILY, expand=True, selectable=True),
                            ft.Text("=", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(
                                val_str,
                                size=14,
                                weight=ft.FontWeight.W_700,
                                color=ft.Colors.PRIMARY,
                                font_family=MONO_FONT_FAMILY,
                                selectable=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.COPY,
                                icon_size=14,
                                visual_density=ft.VisualDensity.COMPACT,
                                tooltip="复制结果",
                                on_click=lambda _, v=val_str: self._page.run_task(self._copy_text, v),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
            self.expr_input.value = ""
            self.live_preview_txt.value = ""
            self._render_vars_pills()
        except Exception as exc:
            self.tape_col.controls.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.ERROR),
                    content=ft.Text(f"{raw}  →  错误: {exc}", size=12, color=ft.Colors.ERROR, font_family=MONO_FONT_FAMILY),
                )
            )
        self._safe_update()
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._focus_expr)

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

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
