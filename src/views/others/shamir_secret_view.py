# -*- coding: utf-8 -*-
"""Shamir 密钥分片（M-of-N 纸质应急卡）与口令强度体检视图模块。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    ResizableSplitRow,
    StructuredResultPanel,
    result_list_tile,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from services.others_advanced_service import OthersAdvancedService


class ShamirSecretView(ft.Container):
    """GF(256) Shamir 门限密钥分片拆分/还原、导出可打印二维码应急恢复卡及批量口令强度体检。"""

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
        self._last_shares: list[str] = []
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "密钥分片",
            "按密码学 M-of-N 门限将重要密钥/助记词拆分为多份（支持打印二维码应急卡），附带口令熵值体检",
            self._on_back_click,
        )

        self.mode_dropdown = workspace_dropdown(
            label="功能模式",
            value="split",
            width=245,
            dense=True,
            options=[
                ft.dropdown.Option(key="split", text="Shamir 密钥拆分 (M-of-N)"),
                ft.dropdown.Option(key="combine", text="收集 K 份分片还原密钥"),
                ft.dropdown.Option(key="audit", text="批量口令强度与熵值体检"),
            ],
            on_select=lambda e: self._on_mode_change(),
        )
        self.total_input = workspace_text_field(label="总份数 N", value="5", width=92, dense=True)
        self.thresh_input = workspace_text_field(label="门限 K", value="3", width=90, dense=True)
        self.card_title_input = workspace_text_field(label="卡片标题", value="", hint_text="Backup Key", width=135, dense=True)
        self.export_cards_btn = ft.OutlinedButton("导出二维码卡", icon=ft.Icons.QR_CODE_2, on_click=self._on_export_cards)
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, subdir="shamir_cards", allow_same_as_source=False)

        self.input_field = workspace_text_field(
            label="原始密钥 / 助记词",
            value="",
            hint_text="输入要拆分的密钥、分片或待检测口令...",
            multiline=True,
            expand=True,
        )
        self.result_panel = StructuredResultPanel(
            "分片列表 / 还原结果",
            empty_icon=ft.Icons.KEY_OUTLINED,
            empty_title="输入内容并点击「执行」",
            expand=1,
        )

        toolbar = ft.Row(
            controls=[
                self.mode_dropdown,
                self.total_input,
                self.thresh_input,
                self.card_title_input,
                ft.FilledButton("执行", icon=ft.Icons.SECURITY, on_click=lambda e: self._run()),
                self.export_cards_btn,
                ft.OutlinedButton("复制全部", icon=ft.Icons.COPY, on_click=self._on_copy),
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
                    workspace_panel(self.input_field, expand=1),
                    self.result_panel,
                    page=self._page,
                    initial_ratio=0.45,
                ),
            ],
            expand=True,
            spacing=8,
        )

    def _on_mode_change(self) -> None:
        m = self.mode_dropdown.value or "split"
        is_split = m == "split"
        self.total_input.visible = is_split
        self.thresh_input.visible = is_split
        self.card_title_input.visible = is_split
        self.export_cards_btn.visible = is_split
        self.output_bar.visible = is_split
        if m == "split":
            self.input_field.label = "原始密钥 / 助记词"
            self.input_field.hint_text = "输入要拆分的密钥或助记词..."
        elif m == "combine":
            self.input_field.label = "粘贴至少 K 行分片"
            self.input_field.hint_text = "每行一条 MTOOLS-SSS-v1:... 分片"
            if self._last_shares:
                try:
                    k = max(1, int((self.thresh_input.value or "3").strip() or "3"))
                except ValueError:
                    k = 3
                self.input_field.value = "\n".join(self._last_shares[:k])
        else:
            self.input_field.label = "待检测口令（每行一个）"
            self.input_field.hint_text = "每行输入一个待评估强度的口令..."
        self._safe_update()

    def _run(self) -> None:
        m = self.mode_dropdown.value or "split"
        raw = self.input_field.value or ""
        if not raw.strip():
            self.result_panel.set_empty()
            self._safe_update()
            return
        try:
            if m == "split":
                try:
                    n_val = int((self.total_input.value or "5").strip())
                    k_val = int((self.thresh_input.value or "3").strip())
                except ValueError as exc:
                    raise ValueError("总份数 N 与门限 K 必须为整数") from exc
                shares = OthersAdvancedService.shamir_split(
                    raw,
                    total_shares=n_val,
                    threshold=k_val,
                )
                self._last_shares = shares
                tiles = [
                    result_list_tile(s, index=idx, badge=f"{k_val}-of-{n_val}", badge_tone="info", copy_value=s)
                    for idx, s in enumerate(shares, 1)
                ]
                self.result_panel.set_sections(
                    [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                    raw_text="\n".join(shares),
                    badge=f"已生成 {len(shares)} 份分片",
                )
            elif m == "combine":
                recovered = OthersAdvancedService.shamir_combine(raw.splitlines())
                self.result_panel.set_sections(
                    [result_list_tile(recovered, badge="还原成功", badge_tone="ok", copy_value=recovered)],
                    raw_text=recovered,
                    badge="还原成功",
                )
            else:
                res = OthersAdvancedService.audit_passwords(raw)
                items = res.get("items") if isinstance(res, dict) else (res if isinstance(res, list) else [])
                tiles = []
                for idx, it in enumerate(items, 1):
                    if not isinstance(it, dict):
                        continue
                    grade = str(it.get("grade") or it.get("level") or it.get("rating") or "")
                    tone = (
                        "ok"
                        if grade in ("A+", "A", "B") or any(x in grade.lower() for x in ("strong", "高", "强"))
                        else ("error" if grade in ("D", "F") or any(x in grade.lower() for x in ("weak", "低", "弱")) else "warn")
                    )
                    ent = it.get("entropy_bits", it.get("entropy", ""))
                    crack = str(it.get("crack_time_gpu") or "").strip()
                    pwd_disp = str(it.get("masked") or it.get("password") or f"口令 #{idx}")
                    advice_parts = list(it.get("issues") or []) if isinstance(it.get("issues"), list) else ([str(it["advice"])] if it.get("advice") else [])
                    if crack:
                        advice_parts.append(f"离线 GPU 破解预估: {crack}")
                    advice = " · ".join(advice_parts)
                    tiles.append(
                        result_list_tile(
                            pwd_disp,
                            index=idx,
                            subtitle=advice,
                            meta=f"{ent} bits" if ent != "" else "",
                            badge=grade or "已评估",
                            badge_tone=tone,
                        )
                    )
                if tiles:
                    self.result_panel.set_sections(
                        [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                        raw_text=json.dumps(res, ensure_ascii=False, indent=2),
                        badge=f"共检测 {len(tiles)} 项",
                    )
                else:
                    self.result_panel.set_dict_result(res if isinstance(res, dict) else {"items": res}, badge="检测完成")
        except Exception as exc:
            self.result_panel.set_message(f"执行失败: {exc}", tone="error")
        self._safe_update()

    def _on_export_cards(self, e=None) -> None:
        if not self._last_shares:
            self._run()
        if not self._last_shares:
            return
        try:
            out_dir = self.output_bar.resolve_dir()
            files = OthersAdvancedService.render_shamir_cards(
                self._last_shares,
                out_dir,
                title=self.card_title_input.value or "MTools Backup Key",
            )
            self.output_bar.set_last_output(out_dir)
            tiles = [
                result_list_tile(str(fp), index=idx, copy_value=str(fp), reveal_path=str(fp))
                for idx, fp in enumerate(files, 1)
            ]
            self.result_panel.set_sections(
                [ft.Column(tiles, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)],
                raw_text="\n".join(self._last_shares),
                badge=f"已导出 {len(files)} 张应急卡",
                output_path=out_dir,
            )
        except Exception as exc:
            self.result_panel.set_message(f"导出失败: {exc}", tone="error")
        self._safe_update()

    async def _on_copy(self, e=None) -> None:
        if self.result_panel.raw_text:
            await ft.Clipboard().set(self.result_panel.raw_text)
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
