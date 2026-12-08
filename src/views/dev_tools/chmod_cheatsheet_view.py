# -*- coding: utf-8 -*-
"""Linux chmod 权限计算与开发速查表（HTTP 状态码 / MIME / 正则）视图模块。"""

from __future__ import annotations

from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    kv_row,
    segmented_tabs,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.dev_sys_service import DevSysService


class ChmodCheatsheetView(ft.Container):
    """交互式 Linux chmod 权限计算器与 HTTP / MIME / 常用正则速查表。"""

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
        self.service = DevSysService()
        self._syncing = False
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "权限速查",
            "chmod 权限位/八进制双向计算、HTTP 状态码、MIME 类型与常用正则一键复制",
            self._on_back_click,
        )

        self._current_mode = "chmod"
        tab_bar, self._set_tab = segmented_tabs(
            [
                ("chmod", "chmod 权限计算", ft.Icons.SECURITY),
                ("http", "HTTP 状态码", ft.Icons.HTTP),
                ("mime", "MIME 类型", ft.Icons.DESCRIPTION_OUTLINED),
                ("regex", "常用正则", ft.Icons.CODE),
            ],
            "chmod",
            self._on_tab_change,
        )

        # --- chmod 区 ---
        self.octal_input = workspace_text_field(
            label="八进制权限 (如 755 / 4755)",
            value="755",
            width=185,
            dense=True,
            on_change=lambda e: self._sync_from_octal(),
        )
        self.symbolic_text = ft.Text("rwxr-xr-x", size=20, weight=ft.FontWeight.BOLD, font_family=MONO_FONT_FAMILY, color=ft.Colors.PRIMARY)
        self.command_text = ft.Text("chmod 755 <file>", size=15, font_family=MONO_FONT_FAMILY, selectable=True)

        def _cb(lbl: str, val: bool = False):
            return ft.Checkbox(label=lbl, value=val, on_change=lambda e: self._sync_from_checks())

        self.o_r, self.o_w, self.o_x = _cb("读 (r=4)", True), _cb("写 (w=2)", True), _cb("执行 (x=1)", True)
        self.g_r, self.g_w, self.g_x = _cb("读 (r=4)", True), _cb("写 (w=2)", False), _cb("执行 (x=1)", True)
        self.t_r, self.t_w, self.t_x = _cb("读 (r=4)", True), _cb("写 (w=2)", False), _cb("执行 (x=1)", True)
        self.suid_cb = _cb("SUID (4)", False)
        self.sgid_cb = _cb("SGID (2)", False)
        self.sticky_cb = _cb("Sticky (1)", False)

        presets_row = ft.Row(
            controls=[
                ft.Text("常用预设:", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                *[
                    ft.OutlinedButton(p, on_click=lambda e, oct_val=p: self._apply_preset(oct_val))
                    for p in ("644", "755", "600", "700", "400", "775", "1777")
                ],
                ft.FilledButton("复制 chmod 命令", icon=ft.Icons.COPY, on_click=self._copy_chmod_cmd),
            ],
            spacing=6,
            run_spacing=6,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        ref_rows = [
            ("644 (rw-r--r--)", "普通文本、配置文件、Web 静态资源（仅所有者可写，他人只读）"),
            ("755 (rwxr-xr-x)", "可执行脚本、程序与常规目录（所有用户可进入或运行）"),
            ("600 (rw-------)", "SSH 私钥 (~/.ssh/id_ed25519)、数据库密钥与敏感配置（强制要求）"),
            ("700 (rwx------)", "私有目录 (~/.ssh)、个人数据目录（仅本人可访问）"),
            ("400 (r--------)", "只读私钥 / TLS 证书文件（防止误改）"),
            ("1777 (rwxrwxrwt)", "共享临时目录 (/tmp)，带 Sticky Bit 防止他人删除你的文件"),
        ]
        ref_list = ft.Column(
            controls=[
                ft.Text("常见权限场景速查（点击上方预设一键切换）", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.ON_SURFACE_VARIANT),
                *[kv_row(k, v, label_width=155, mono=False) for k, v in ref_rows],
            ],
            spacing=2,
        )

        self.chmod_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Container(
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border_radius=10,
                        padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                        content=ft.Row(
                            controls=[
                                self.octal_input,
                                ft.Column([ft.Text("符号表示", size=11, color=ft.Colors.ON_SURFACE_VARIANT), self.symbolic_text], spacing=2),
                                ft.Column([ft.Text("等效命令", size=11, color=ft.Colors.ON_SURFACE_VARIANT), self.command_text], spacing=2),
                            ],
                            spacing=20,
                            run_spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ),
                    ft.Row(
                        controls=[
                            ft.Column([ft.Text("所有者 (Owner)", weight=ft.FontWeight.W_600), self.o_r, self.o_w, self.o_x], expand=1),
                            ft.Column([ft.Text("所属组 (Group)", weight=ft.FontWeight.W_600), self.g_r, self.g_w, self.g_x], expand=1),
                            ft.Column([ft.Text("其他人 (Other)", weight=ft.FontWeight.W_600), self.t_r, self.t_w, self.t_x], expand=1),
                            ft.Column([ft.Text("特殊权限位", weight=ft.FontWeight.W_600), self.suid_cb, self.sgid_cb, self.sticky_cb], expand=1),
                        ],
                        spacing=16,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    presets_row,
                    ft.Divider(height=8),
                    ref_list,
                ],
                spacing=10,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

        # --- 速查表区 ---
        self.search_input = workspace_text_field(
            label="过滤关键字（状态码 / MIME / 正则名称）",
            value="",
            width=300,
            dense=True,
            on_change=lambda e: self._refresh_cheatsheet(),
        )
        self.search_input.visible = False
        self.cheatsheet_list = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        self.cheatsheet_panel = workspace_panel(self.cheatsheet_list, expand=True)
        self.cheatsheet_panel.visible = False

        toolbar = ft.Row(
            controls=[tab_bar, self.search_input],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        self.content = ft.Column(
            controls=[
                header,
                toolbar,
                self.chmod_panel,
                self.cheatsheet_panel,
            ],
            expand=True,
            spacing=10,
        )
        self._sync_from_octal()

    def _on_tab_change(self, mode: str) -> None:
        self._current_mode = mode
        if hasattr(self, "_set_tab"):
            self._set_tab(mode)
        is_chmod = mode == "chmod"
        self.chmod_panel.visible = is_chmod
        self.cheatsheet_panel.visible = not is_chmod
        self.search_input.visible = not is_chmod
        if not is_chmod:
            self._refresh_cheatsheet()
        self._safe_update()

    def _apply_preset(self, octal_val: str) -> None:
        self.octal_input.value = octal_val
        self._sync_from_octal()

    def _sync_from_octal(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            res = self.service.chmod_from_octal(self.octal_input.value or "755")
            m = res["matrix"]
            self.o_r.value, self.o_w.value, self.o_x.value = m["owner"]["r"], m["owner"]["w"], m["owner"]["x"]
            self.g_r.value, self.g_w.value, self.g_x.value = m["group"]["r"], m["group"]["w"], m["group"]["x"]
            self.t_r.value, self.t_w.value, self.t_x.value = m["other"]["r"], m["other"]["w"], m["other"]["x"]
            self.suid_cb.value = m["special"]["suid"]
            self.sgid_cb.value = m["special"]["sgid"]
            self.sticky_cb.value = m["special"]["sticky"]
            self.symbolic_text.value = res["symbolic"]
            self.command_text.value = res["command"]
        except Exception as exc:
            self.symbolic_text.value = "无效输入"
            self.command_text.value = str(exc)
        finally:
            self._syncing = False
        self._safe_update()

    def _sync_from_checks(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            res = self.service.chmod_from_flags(
                owner=(bool(self.o_r.value), bool(self.o_w.value), bool(self.o_x.value)),
                group=(bool(self.g_r.value), bool(self.g_w.value), bool(self.g_x.value)),
                other=(bool(self.t_r.value), bool(self.t_w.value), bool(self.t_x.value)),
                suid=bool(self.suid_cb.value),
                sgid=bool(self.sgid_cb.value),
                sticky=bool(self.sticky_cb.value),
            )
            self.octal_input.value = res["octal"]
            self.symbolic_text.value = res["symbolic"]
            self.command_text.value = res["command"]
        finally:
            self._syncing = False
        self._safe_update()

    def _refresh_cheatsheet(self) -> None:
        cat = self._current_mode or "http"
        items = self.service.search_cheatsheet(cat, self.search_input.value or "")
        self.cheatsheet_list.controls.clear()
        for row in items:
            if cat == "http":
                left, mid, right = row["code"], row["title"], row["desc"]
                copy_val = f"{row['code']} {row['title']}"
            elif cat == "mime":
                left, mid, right = row["ext"], row["mime"], row["desc"]
                copy_val = row["mime"]
            else:
                left, mid, right = row["name"], row["pattern"], row["desc"]
                copy_val = row["pattern"]

            card = ft.Container(
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                border_radius=8,
                border=ft.Border.all(1, ft.Colors.with_opacity(0.1, ft.Colors.ON_SURFACE)),
                content=ft.Row(
                    controls=[
                        ft.Text(left, width=130, weight=ft.FontWeight.BOLD, selectable=True),
                        ft.Text(mid, expand=True, selectable=True),
                        ft.Text(right, width=260, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            tooltip="复制",
                            on_click=lambda e, v=copy_val: self._page.run_task(self._copy_value, v),
                        ),
                    ],
                    spacing=8,
                ),
            )
            self.cheatsheet_list.controls.append(card)
        self._safe_update()

    async def _copy_chmod_cmd(self, e=None) -> None:
        if self.command_text.value:
            await ft.Clipboard().set(self.command_text.value)
            self._page.show_dialog(ft.SnackBar(ft.Text("命令已复制"), duration=2000))

    async def _copy_value(self, value: str) -> None:
        await ft.Clipboard().set(value)
        self._page.show_dialog(ft.SnackBar(ft.Text(f"已复制: {value[:40]}"), duration=2000))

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
