# -*- coding: utf-8 -*-
"""全局取色器与像素标尺视图模块。"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services import ConfigService
from utils.tool_handoff import build_result_handoff_bar


class ScreenRulerPickerView(ft.Container):
    """全局屏幕放大镜取色器与像素间距标尺。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        from services.screen_overlay_service import ColorSwatchStore

        self.swatch_store = ColorSwatchStore(config_service)
        self._current_rgb: tuple[int, int, int] = (59, 130, 246)
        self._last_ruler: Optional[dict] = None
        self._build_ui()
        self._update_color_panel(*self._current_rgb)
        self._refresh_swatches()

    def _build_ui(self) -> None:
        header = tool_header(
            "取色器与像素标尺",
            "放大镜屏幕吸色（HEX / RGB / HSL / Tailwind / SwiftUI / Flutter）与拖拽测量像素间距",
            self._on_back_click,
        )

        actions = ft.Row(
            controls=[
                ft.FilledButton("屏幕取色", icon=ft.Icons.COLORIZE_ROUNDED, on_click=self._on_pick_screen_color),
                ft.FilledButton("屏幕像素标尺", icon=ft.Icons.STRAIGHTEN_ROUNDED, on_click=self._on_launch_ruler),
                ft.Button("加入色板收藏", icon=ft.Icons.BOOKMARK_ADD_OUTLINED, on_click=self._on_save_swatch),
            ],
            wrap=True,
            spacing=8,
            run_spacing=6,
        )

        # 颜色预览与多格式输出
        self.swatch_preview = ft.Container(
            width=68,
            height=68,
            border_radius=12,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            bgcolor="#3B82F6",
        )
        self.rgb_r = workspace_text_field(label="R", value="59", dense=True, width=72, on_change=self._on_rgb_edit)
        self.rgb_g = workspace_text_field(label="G", value="130", dense=True, width=72, on_change=self._on_rgb_edit)
        self.rgb_b = workspace_text_field(label="B", value="246", dense=True, width=72, on_change=self._on_rgb_edit)
        self.hex_input = workspace_text_field(label="HEX", value="#3B82F6", dense=True, width=124, on_submit=self._on_hex_submit)

        self.codes_column = ft.Column(spacing=4)
        self.ruler_info_col = ft.Column(
            [ft.Text("点击「屏幕像素标尺」后在屏幕拖动两点，实时返回间距、角度与宽高 CSS。", size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
            spacing=6,
        )
        self.status_text = ft.Text("就绪", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.swatch_preview,
                            ft.Column(
                                [
                                    ft.Row([self.hex_input, self.rgb_r, self.rgb_g, self.rgb_b], wrap=True, spacing=6),
                                    ft.Text("点击任意颜色格式即可一键复制到剪贴板", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=6,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1),
                    self.codes_column,
                    ft.Divider(height=1),
                    ft.Row([ft.Icon(ft.Icons.STRAIGHTEN_ROUNDED, size=16, color=ft.Colors.PRIMARY), ft.Text("像素标尺结果", size=13, weight=ft.FontWeight.W_600)], spacing=6),
                    self.ruler_info_col,
                    build_result_handoff_bar(
                        self._page,
                        source_tool_id="others.screen_ruler_picker",
                        extra_targets=[
                            ("dev.color_tool", "颜色转换"),
                            ("image.wcag_wallpaper", "对比度检测"),
                            ("image.palette", "色卡海报"),
                        ],
                        get_text=lambda: self.hex_input.value or "",
                    ),
                    self.status_text,
                ],
                spacing=7,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
            expand=True,
        )

        # 右侧色板历史
        self.swatch_history_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text("历史色板", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, icon_size=16, tooltip="清空色板", on_click=self._on_clear_swatches),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.swatch_history_col,
                ],
                spacing=8,
                expand=True,
            ),
            width=280,
        )

        self.content = ft.Column(
            [
                header,
                actions,
                ResizableSplitRow(left=left_pane, right=right_pane, page=self._page, initial_ratio=0.68, min_ratio=0.40, max_ratio=0.82, expand=True),
            ],
            spacing=10,
            expand=True,
        )

    def _safe_update(self) -> None:
        if self._page:
            try:
                self._page.update()
            except Exception:
                pass

    def _copy_text(self, value: str, label: str = "") -> None:
        copied = False
        try:
            from services.platform_productivity_service import ClipboardHistoryService
            copied = bool(ClipboardHistoryService.write_system_clipboard(value))
        except Exception:
            copied = False
        if not copied and self._page is not None:
            try:
                async def _set_clip():
                    await ft.Clipboard().set(value)
                self._page.run_task(_set_clip)
            except Exception:
                pass
        self.status_text.value = f"已复制{(' ' + label) if label else ''}: {value}"
        self._safe_update()

    def _update_color_panel(self, r: int, g: int, b: int) -> None:
        from services.screen_overlay_service import format_color_codes

        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))
        self._current_rgb = (r, g, b)
        codes = format_color_codes(r, g, b)
        self.swatch_preview.bgcolor = codes["hex"]
        self.hex_input.value = codes["hex"]
        self.rgb_r.value = str(r)
        self.rgb_g.value = str(g)
        self.rgb_b.value = str(b)

        rows: list[ft.Control] = []
        for label, key in [
            ("HEX", "hex"),
            ("RGB", "rgb"),
            ("HSL", "hsl"),
            ("Tailwind 最近色", "tailwind"),
            ("CSS 变量", "css_var"),
            ("SwiftUI", "swiftui"),
            ("Flutter", "flutter"),
        ]:
            val = str(codes.get(key, ""))
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(label, size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, width=108),
                            ft.Text(val, size=12, weight=ft.FontWeight.W_500, selectable=True, expand=True),
                            ft.IconButton(
                                icon=ft.Icons.COPY_ROUNDED,
                                icon_size=14,
                                width=26,
                                height=26,
                                padding=0,
                                tooltip=f"复制 {label}",
                                on_click=lambda e, v=val, lb=label: self._copy_text(v, lb),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                    ink=True,
                    on_click=lambda e, v=val, lb=label: self._copy_text(v, lb),
                )
            )
        self.codes_column.controls = rows
        self._safe_update()

    def _on_rgb_edit(self, e=None) -> None:
        try:
            r = int(self.rgb_r.value or 0)
            g = int(self.rgb_g.value or 0)
            b = int(self.rgb_b.value or 0)
        except ValueError:
            return
        self._update_color_panel(r, g, b)

    def _on_hex_submit(self, e=None) -> None:
        h = str(self.hex_input.value or "").strip().lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            try:
                self._update_color_panel(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
            except ValueError:
                pass

    async def _on_pick_screen_color(self, e=None) -> None:
        from services.screen_overlay_service import launch_screen_color_picker

        self.status_text.value = "移动光标取色，单击确认、Esc 取消..."
        self._safe_update()

        def _picked(payload) -> None:
            if isinstance(payload, dict):
                rgb = (int(payload.get("r", 0)), int(payload.get("g", 0)), int(payload.get("b", 0)))
            else:
                rgb = (int(payload[0]), int(payload[1]), int(payload[2]))
            self._update_color_panel(*rgb)
            try:
                self.swatch_store.add_swatch(*rgb)
            except Exception:
                pass
            self._refresh_swatches()
            self._copy_text(self.hex_input.value or "", "HEX")

        try:
            await asyncio.to_thread(launch_screen_color_picker, _picked)
        except Exception as exc:
            self.status_text.value = f"启动屏幕取色失败: {exc}"
            self._safe_update()

    async def _on_launch_ruler(self, e=None) -> None:
        from services.screen_overlay_service import launch_screen_ruler

        self.status_text.value = "在屏幕上按住左键拖拽测量两点像素距离，Esc 退出..."
        self._safe_update()

        def _measured(metrics: dict) -> None:
            self._last_ruler = metrics
            self.ruler_info_col.controls = [
                ft.Row(
                    [
                        status_pill(f"ΔX {metrics['dx']:.0f} px", tone="info"),
                        status_pill(f"ΔY {metrics['dy']:.0f} px", tone="info"),
                        status_pill(f"斜距 {metrics['distance']:.1f} px", tone="ok"),
                        status_pill(f"角度 {metrics['angle_deg']:.1f}°", tone="neutral"),
                    ],
                    wrap=True,
                    spacing=6,
                ),
                ft.Text(f"CSS: {metrics['css_width']} / {metrics['css_height']} · 比例 {metrics['aspect_ratio']}", size=12, selectable=True),
            ]
            self.status_text.value = f"测量完成：{metrics['distance']:.1f} px"
            self._safe_update()

        try:
            await asyncio.to_thread(launch_screen_ruler, _measured)
        except Exception as exc:
            self.status_text.value = f"启动像素标尺失败: {exc}"
            self._safe_update()

    def _on_save_swatch(self, e=None) -> None:
        self.swatch_store.add_swatch(*self._current_rgb)
        self._refresh_swatches()
        self.status_text.value = f"已收藏 {self.hex_input.value}"
        self._safe_update()

    def _on_clear_swatches(self, e=None) -> None:
        if hasattr(self.swatch_store, "clear"):
            self.swatch_store.clear()
        self._refresh_swatches()

    def _refresh_swatches(self) -> None:
        items = self.swatch_store.list_swatches() if hasattr(self.swatch_store, "list_swatches") else []
        rows: list[ft.Control] = []
        for sw in items[:30]:
            hx = sw.get("hex", "#3B82F6")
            rgb = sw.get("rgb", [59, 130, 246])
            if isinstance(rgb, str):
                continue
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Container(width=24, height=24, border_radius=6, bgcolor=hx, border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT)),
                            ft.Text(hx, size=12, weight=ft.FontWeight.W_600, expand=True),
                            ft.Text(f"{rgb[0]},{rgb[1]},{rgb[2]}", size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=5),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                    ink=True,
                    on_click=lambda e, vals=tuple(rgb): self._update_color_panel(*vals),
                )
            )
        if not rows:
            rows.append(ft.Text("暂无色板收藏", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT))
        self.swatch_history_col.controls = rows
        self._safe_update()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()
