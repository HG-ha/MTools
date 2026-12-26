# -*- coding: utf-8 -*-
"""离线发票 / 票据批量识别汇总 Excel 视图模块。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    FileWorkspaceColumn,
    ResizableSplitRow,
    pinned_action_bar,
    status_pill,
    tool_header,
    workspace_output_options_panel,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService
from utils import format_file_size
from utils.file_utils import pick_files, reveal_in_file_manager
from utils.tool_handoff import build_result_handoff_bar


class InvoiceExtractorView(ft.Container):
    """离线发票 / 票据识别解析、重复查重、在线复核与一键导出 Excel 汇总工作台。"""

    SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}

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

        self.selected_files: list[Path] = []
        self.records: list = []
        self._last_export_path: Optional[Path] = None
        self.is_processing = False
        self._default_output_dir = self.config_service.get_output_dir() / "invoices"
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "发票批量汇总",
            "本地离线提取电子 PDF / 拍照发票与行程单字段，自动重复检测并导出带汇总公式的 Excel",
            self._on_back_click,
        )

        self.file_list = FileWorkspaceColumn(
            on_empty_click=self._on_select_files,
            empty_title="添加发票 PDF 或票据照片",
            empty_hint="支持批量拖入增值税发票、全电票、火车票、打车行程单等",
            empty_icon=ft.Icons.RECEIPT_LONG_OUTLINED,
            spacing=6,
        )
        self.file_count_text = ft.Text("未选择文件", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.extract_btn = ft.FilledButton("开始识别解析", icon=ft.Icons.DOCUMENT_SCANNER_OUTLINED, on_click=self._on_extract)
        self.export_xlsx_btn = ft.FilledButton("导出 Excel", icon=ft.Icons.TABLE_VIEW_ROUNDED, on_click=self._on_export_excel, disabled=True)
        self.export_csv_btn = ft.Button("导出 CSV", icon=ft.Icons.DOWNLOAD_ROUNDED, on_click=self._on_export_csv, disabled=True)
        self.open_export_btn = ft.TextButton("打开位置", icon=ft.Icons.FOLDER_OPEN_OUTLINED, on_click=self._on_reveal_export, visible=False)
        self.use_ocr_sw = workspace_switch(label="扫描件/图片自动调用离线 OCR", value=True)
        self.output_panel = workspace_output_options_panel(
            self._page,
            self.config_service,
            default_dir=self._default_output_dir,
            subdir="invoices",
        )

        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Button("选择票据", icon=ft.Icons.UPLOAD_FILE, on_click=self._on_select_files),
                            ft.TextButton("清空", icon=ft.Icons.CLEAR_ALL, on_click=self._on_clear_files),
                            ft.Container(expand=True),
                            self.file_count_text,
                        ],
                        spacing=6,
                    ),
                    ft.Container(
                        content=self.file_list,
                        expand=True,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=10,
                        padding=PADDING_SMALL,
                    ),
                    self.use_ocr_sw,
                    self.output_panel,
                    pinned_action_bar(ft.Text("就绪", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT), [self.extract_btn]),
                ],
                spacing=8,
                expand=True,
            ),
            width=370,
        )

        # 右侧：汇总统计 + 可编辑表格
        self.summary_row = ft.Row(
            [
                status_pill("0 张票据", tone="neutral"),
                status_pill("合计 ¥0.00", tone="info"),
                status_pill("重复 0 张", tone="ok"),
            ],
            wrap=True,
            spacing=8,
        )
        self.table_container = ft.ListView(expand=True, spacing=6)
        self.status_text = ft.Text("等待导入票据", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.handoff_bar = build_result_handoff_bar(
            self._page,
            source_tool_id="others.invoice_extractor",
            get_files=lambda: [self._last_export_path] if self._last_export_path and self._last_export_path.is_file() else [],
        )

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.summary_row,
                            ft.Row(
                                [self.open_export_btn, self.export_csv_btn, self.export_xlsx_btn],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        wrap=True,
                        spacing=8,
                        run_spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=self.table_container,
                        expand=True,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=10,
                        padding=PADDING_SMALL,
                    ),
                    self.handoff_bar,
                    self.status_text,
                ],
                spacing=8,
                expand=True,
            ),
            expand=True,
        )

        self.content = ft.Column(
            [
                header,
                ResizableSplitRow(left=left_pane, right=right_pane, page=self._page, initial_ratio=0.38, min_ratio=0.25, max_ratio=0.60, expand=True),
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

    async def _on_select_files(self, e=None) -> None:
        files = await pick_files(
            self._page,
            dialog_title="选择发票 PDF 或图片",
            allowed_extensions=["pdf", "jpg", "jpeg", "png", "webp", "bmp", "tiff", "tif"],
            allow_multiple=True,
        )
        if files:
            self.add_files([Path(f.path) if hasattr(f, "path") else Path(f) for f in files])

    def add_files(self, files: list) -> None:
        for f in files:
            p = Path(f)
            if p.is_file() and p.suffix.lower() in self.SUPPORTED_EXTENSIONS and p not in self.selected_files:
                self.selected_files.append(p)
        self._render_files()

    def _on_clear_files(self, e=None) -> None:
        self.selected_files.clear()
        self.records.clear()
        self._last_export_path = None
        self.open_export_btn.visible = False
        self.export_xlsx_btn.disabled = True
        self.export_csv_btn.disabled = True
        self.status_text.value = "已清空文件和识别结果"
        self._render_files()
        self._render_records()

    def _render_files(self) -> None:
        rows = []
        for idx, p in enumerate(self.selected_files):
            try:
                size_txt = format_file_size(p.stat().st_size)
            except OSError:
                size_txt = "文件不可访问"
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.PICTURE_AS_PDF if p.suffix.lower() == ".pdf" else ft.Icons.IMAGE, size=18, color=ft.Colors.PRIMARY),
                            ft.Column(
                                [
                                    ft.Text(p.name, size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(size_txt, size=10.5, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=15, on_click=lambda e, i=idx: self._remove_file(i)),
                        ],
                        spacing=8,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border_radius=8,
                    border=ft.Border.all(0.75, ft.Colors.OUTLINE_VARIANT),
                )
            )
        self.file_list.set_items(rows)
        self.file_count_text.value = f"已选 {len(self.selected_files)} 个" if self.selected_files else "未选择文件"
        self._safe_update()

    def _remove_file(self, idx: int) -> None:
        if 0 <= idx < len(self.selected_files):
            self.selected_files.pop(idx)
            self._render_files()

    def _build_ocr_callable(self):
        if not self.use_ocr_sw.value:
            return None, None
        try:
            import cv2
            import numpy as np
            from constants import DEFAULT_OCR_MODEL_KEY
            from services.ocr_service import OCRService

            ocr_svc = OCRService(self.config_service)
            loaded = {"ok": False}

            def _ocr_img(pil_img):
                if not loaded["ok"]:
                    ok_l, msg = ocr_svc.load_model(DEFAULT_OCR_MODEL_KEY)
                    if not ok_l:
                        raise RuntimeError(f"OCR 模型加载失败: {msg}")
                    loaded["ok"] = True
                bgr = cv2.cvtColor(np.asarray(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
                ok_r, results = ocr_svc.ocr_image(bgr)
                return results if ok_r else []

            return _ocr_img, ocr_svc
        except Exception:
            return None, None

    async def _on_extract(self, e=None) -> None:
        if not self.selected_files:
            self.status_text.value = "请先添加至少 1 张发票/PDF"
            self._safe_update()
            return
        self.is_processing = True
        self.extract_btn.disabled = True
        self.status_text.value = f"正在解析 {len(self.selected_files)} 份票据..."
        self._safe_update()
        ocr_svc = None
        try:
            from services.invoice_extractor_service import InvoiceExtractorService

            svc = InvoiceExtractorService()
            ocr_fn, ocr_svc = self._build_ocr_callable()
            self.records = await asyncio.to_thread(
                svc.extract_batch,
                list(self.selected_files),
                ocr_fn=ocr_fn,
            )
            self.export_xlsx_btn.disabled = not bool(self.records)
            self.export_csv_btn.disabled = not bool(self.records)
            self._render_records()
            self.status_text.value = f"解析完成，共 {len(self.records)} 条记录（可直接修改字段后导出）"
        except Exception as exc:
            self.status_text.value = f"解析失败: {exc}"
        finally:
            if ocr_svc is not None:
                try:
                    ocr_svc.unload_model()
                except Exception:
                    pass
            self.is_processing = False
            self.extract_btn.disabled = False
            self._safe_update()

    def _render_records(self) -> None:
        total_amt = 0.0
        dup_cnt = 0
        cards: list[ft.Control] = []
        for idx, rec in enumerate(self.records):
            amt = float(getattr(rec, "total_amount", 0.0) or 0.0)
            is_dup = bool(getattr(rec, "is_duplicate", False))
            total_amt += amt
            if is_dup:
                dup_cnt += 1

            num_tf = workspace_text_field(
                label="发票号码",
                value=str(rec.invoice_number or ""),
                dense=True,
                expand=True,
                on_change=lambda e, r=rec: self._update_rec_field_and_dedup(r, "invoice_number", e.control.value),
            )
            date_tf = workspace_text_field(
                label="日期",
                value=str(rec.issue_date or ""),
                dense=True,
                width=125,
                on_change=lambda e, r=rec: self._update_rec_field_and_dedup(r, "issue_date", e.control.value),
            )
            amt_tf = workspace_text_field(
                label="价税合计",
                value=f"{amt:.2f}" if amt else "",
                dense=True,
                width=110,
                on_change=lambda e, r=rec: self._update_rec_amount(r, e.control.value),
            )
            seller_tf = workspace_text_field(
                label="销售方",
                value=str(rec.seller_name or ""),
                dense=True,
                expand=True,
                on_change=lambda e, r=rec: setattr(r, "seller_name", e.control.value),
            )
            buyer_tf = workspace_text_field(
                label="购买方抬头",
                value=str(rec.buyer_name or ""),
                dense=True,
                expand=True,
                on_change=lambda e, r=rec: setattr(r, "buyer_name", e.control.value),
            )

            badges = [status_pill(rec.invoice_type or "票据", tone="info")]
            if is_dup:
                badges.append(status_pill("疑似重复", tone="error"))
            elif rec.confidence < 0.5:
                badges.append(status_pill("待复核", tone="warn"))
            else:
                badges.append(status_pill(f"置信度 {int(rec.confidence * 100)}%", tone="ok"))

            cards.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(f"#{idx + 1} {rec.file_name}", size=12, weight=ft.FontWeight.W_600, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    *badges,
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row([num_tf, date_tf, amt_tf], spacing=6),
                            ft.Row([seller_tf, buyer_tf], spacing=6),
                        ],
                        spacing=6,
                    ),
                    padding=10,
                    border_radius=10,
                    bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.ERROR) if is_dup else ft.Colors.with_opacity(0.03, ft.Colors.ON_SURFACE),
                    border=ft.Border.all(1, ft.Colors.ERROR if is_dup else ft.Colors.OUTLINE_VARIANT),
                )
            )
        self.table_container.controls = cards if cards else [
            ft.Text("暂无识别记录", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        ]
        self.summary_row.controls = [
            status_pill(f"{len(self.records)} 张票据", tone="neutral"),
            status_pill(f"合计 ¥{total_amt:,.2f}", tone="info"),
            status_pill(f"重复 {dup_cnt} 张", tone="error" if dup_cnt else "ok"),
        ]
        self._safe_update()

    def _refresh_summary_pills(self) -> None:
        total_amt = sum(float(getattr(r, "total_amount", 0.0) or 0.0) for r in self.records)
        dup_cnt = sum(1 for r in self.records if bool(getattr(r, "is_duplicate", False)))
        self.summary_row.controls = [
            status_pill(f"{len(self.records)} 张票据", tone="neutral"),
            status_pill(f"合计 ¥{total_amt:,.2f}", tone="info"),
            status_pill(f"重复 {dup_cnt} 张", tone="error" if dup_cnt else "ok"),
        ]

    def _update_rec_field_and_dedup(self, rec, field_name: str, val: str) -> None:
        setattr(rec, field_name, val)
        try:
            from services.invoice_extractor_service import InvoiceExtractorService
            InvoiceExtractorService().mark_duplicates(self.records)
        except Exception:
            pass
        self._refresh_summary_pills()
        self._safe_update()

    def _update_rec_amount(self, rec, raw_val: str) -> None:
        try:
            rec.total_amount = float(str(raw_val or "0").replace(",", "").strip() or 0)
        except ValueError:
            return
        try:
            from services.invoice_extractor_service import InvoiceExtractorService
            InvoiceExtractorService().mark_duplicates(self.records)
        except Exception:
            pass
        self._refresh_summary_pills()
        self._safe_update()

    def _on_reveal_export(self, e=None) -> None:
        if self._last_export_path and self._last_export_path.is_file():
            reveal_in_file_manager(self._last_export_path)

    def _resolve_output_dir(self) -> Path:
        if hasattr(self.output_panel, "resolve_dir"):
            return Path(self.output_panel.resolve_dir(self.selected_files[0] if self.selected_files else self._default_output_dir))
        self._default_output_dir.mkdir(parents=True, exist_ok=True)
        return self._default_output_dir

    async def _on_export_excel(self, e=None) -> None:
        if not self.records:
            return
        from services.invoice_extractor_service import InvoiceExtractorService
        from utils.file_utils import get_unique_path

        try:
            svc = InvoiceExtractorService()
            svc.mark_duplicates(self.records)
            out_dir = self._resolve_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = get_unique_path(out_dir / f"发票汇总_{int(time.time())}.xlsx")
            await asyncio.to_thread(svc.export_to_excel, self.records, out_path)
            self._last_export_path = out_path
            self.open_export_btn.visible = True
            self.status_text.value = f"已导出 Excel：{out_path}"
            reveal_in_file_manager(out_path)
        except Exception as exc:
            self.status_text.value = f"导出 Excel 失败：{exc}"
        self._safe_update()

    async def _on_export_csv(self, e=None) -> None:
        if not self.records:
            return
        from services.invoice_extractor_service import InvoiceExtractorService
        from utils.file_utils import get_unique_path

        try:
            svc = InvoiceExtractorService()
            svc.mark_duplicates(self.records)
            out_dir = self._resolve_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = get_unique_path(out_dir / f"发票汇总_{int(time.time())}.csv")
            await asyncio.to_thread(svc.export_to_csv, self.records, out_path)
            self._last_export_path = out_path
            self.open_export_btn.visible = True
            self.status_text.value = f"已导出 CSV：{out_path}"
            reveal_in_file_manager(out_path)
        except Exception as exc:
            self.status_text.value = f"导出 CSV 失败：{exc}"
        self._safe_update()

    def _on_back_click(self, e=None) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        self.selected_files.clear()
        self.records.clear()
        self.on_back = None
        self.content = None
