# -*- coding: utf-8 -*-
"""EXIF 拍摄时间批量校准与 GPS 坐标转换（WGS84 / GCJ-02 / BD-09）视图模块。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from components.workspace_ui import (
    StructuredResultPanel,
    kv_row,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services import ConfigService, ImageService
from services.image_creative_service import ImageCreativeService
from utils.file_utils import pick_files


class ExifGpsView(ft.Container):
    """批量偏移照片 EXIF 拍摄时间/写入版权信息，读取照片 GPS 并互转 WGS84/GCJ-02/BD-09。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        image_service: Optional[ImageService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page = page
        self.config_service = config_service
        self.image_service = image_service
        self.on_back = on_back
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)
        self._build_ui()

    def _build_ui(self) -> None:
        header = tool_header(
            "EXIF 与 GPS",
            "为无 EXIF 图片新增或修改拍摄时间、相机品牌型号、GPS 地理坐标与版权，支持 WGS84 / 高德 / 百度坐标互转",
            self._on_back_click,
        )

        self.img_input = workspace_text_field(label="照片路径（支持拖入多张，逗号分隔）", expand=True, dense=True)
        self.explicit_dt_input = workspace_text_field(
            label="指定拍摄时间 (可选)",
            value="",
            hint_text="2026-05-01 14:30:00",
            width=185,
            dense=True,
        )
        self.offset_hours = workspace_text_field(label="时间偏移 (小时)", value="0", width=125, dense=True)
        self.make_input = workspace_text_field(label="相机品牌 (Make)", value="", hint_text="如 Apple / Canon", width=150, dense=True)
        self.model_input = workspace_text_field(label="相机型号 (Model)", value="", hint_text="如 iPhone 16 Pro", width=165, dense=True)
        self.artist_input = workspace_text_field(label="作者 (Artist)", value="", width=135, dense=True)
        self.copyright_input = workspace_text_field(label="版权信息", value="", width=155, dense=True)
        self.write_lat_input = workspace_text_field(label="写入纬度 (可选)", value="", hint_text="如 39.908722", width=145, dense=True)
        self.write_lon_input = workspace_text_field(label="写入经度 (可选)", value="", hint_text="如 116.397499", width=145, dense=True)
        self.write_gps_crs = workspace_dropdown(
            label="写入坐标系",
            value="wgs84",
            width=165,
            dense=True,
            options=[
                ft.dropdown.Option(key="wgs84", text="WGS84 (GPS)"),
                ft.dropdown.Option(key="gcj02", text="GCJ-02 (高德)"),
                ft.dropdown.Option(key="bd09", text="BD-09 (百度)"),
            ],
        )

        self.lat_input = workspace_text_field(label="纬度 (Lat)", value="", hint_text="如 39.908722", width=155, dense=True)
        self.lon_input = workspace_text_field(label="经度 (Lon)", value="", hint_text="如 116.397499", width=155, dense=True)
        self.from_crs = workspace_dropdown(
            label="源坐标系",
            value="wgs84",
            width=195,
            dense=True,
            options=[
                ft.dropdown.Option(key="wgs84", text="WGS84 (GPS 国际)"),
                ft.dropdown.Option(key="gcj02", text="GCJ-02 (高德/腾讯)"),
                ft.dropdown.Option(key="bd09", text="BD-09 (百度)"),
            ],
        )
        self.output_bar = workspace_output_dir_bar(self._page, self.config_service, subdir="exif_calibrated", allow_same_as_source=True)
        self.result_panel = StructuredResultPanel(
            "处理结果",
            empty_icon=ft.Icons.LOCATION_ON_OUTLINED,
            empty_title="选择照片或输入经纬度",
            expand=True,
        )

        self.exif_section = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        self.img_input,
                        ft.OutlinedButton("选择照片", icon=ft.Icons.PHOTO_LIBRARY, on_click=self._on_pick),
                        ft.OutlinedButton("读取 GPS", icon=ft.Icons.LOCATION_ON, on_click=self._on_read_gps),
                    ],
                    spacing=PADDING_SMALL,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[
                        self.explicit_dt_input,
                        self.offset_hours,
                        self.make_input,
                        self.model_input,
                        self.artist_input,
                        self.copyright_input,
                    ],
                    spacing=PADDING_SMALL,
                    run_spacing=PADDING_SMALL,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    controls=[
                        self.write_gps_crs,
                        self.write_lat_input,
                        self.write_lon_input,
                        ft.FilledButton("批量写入 / 校准 EXIF", icon=ft.Icons.SAVE_ALT, on_click=self._on_shift_exif),
                    ],
                    spacing=PADDING_SMALL,
                    run_spacing=PADDING_SMALL,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.output_bar,
            ],
            spacing=8,
        )
        self.gps_section = ft.Row(
            controls=[
                self.from_crs,
                self.lat_input,
                self.lon_input,
                ft.FilledButton("转换经纬度坐标", icon=ft.Icons.MAP, on_click=lambda e: self._on_convert_coords()),
            ],
            spacing=PADDING_SMALL,
            run_spacing=PADDING_SMALL,
            wrap=True,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        tab_bar, self._set_tab = segmented_tabs(
            [
                ("exif", "照片 EXIF 与 GPS 提取", ft.Icons.SCHEDULE),
                ("gps", "经纬度坐标系转换", ft.Icons.MAP),
            ],
            "exif",
            self._on_tab_change,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Row([tab_bar]),
                self.exif_section,
                self.gps_section,
                self.result_panel,
            ],
            expand=True,
            spacing=10,
        )

    def _on_tab_change(self, tab: str) -> None:
        if hasattr(self, "_set_tab"):
            self._set_tab(tab)
        self.exif_section.visible = tab == "exif"
        self.gps_section.visible = tab == "gps"
        self._safe_update()

    async def _copy_text(self, text: str) -> None:
        if text:
            await ft.Clipboard().set(text)
            self._page.show_dialog(ft.SnackBar(ft.Text("已复制到剪贴板"), duration=1800))

    def add_files(self, files: list[Path]) -> None:
        valid = [Path(f) for f in files if Path(f).is_file()]
        if valid:
            self._selected_paths = valid
            self.img_input.value = valid[0].name if len(valid) == 1 else f"已选 {len(valid)} 张照片"
            self._safe_update()

    def _resolve_selected_paths(self) -> list[Path]:
        cached = getattr(self, "_selected_paths", None)
        if cached:
            return list(cached)
        raw = (self.img_input.value or "").strip()
        if raw and Path(raw).is_file():
            return [Path(raw)]
        return []

    async def _on_pick(self, e=None) -> None:
        picked = await pick_files(
            self._page,
            dialog_title="选择照片",
            allowed_extensions=["jpg", "jpeg", "png", "webp", "tif", "tiff"],
            allow_multiple=True,
        )
        if picked:
            self.add_files([Path(p.path) for p in picked])

    def _on_shift_exif(self, e=None) -> None:
        if self._page and hasattr(self._page, "run_task"):
            self._page.run_task(self._shift_async)

    async def _shift_async(self) -> None:
        paths = self._resolve_selected_paths()
        if not paths:
            self.result_panel.set_message("请先选择或拖入至少一张照片", tone="info")
            self._safe_update()
            return
        try:
            secs = int(round(float((self.offset_hours.value or "0").strip() or "0") * 3600))
            lat_raw = (self.write_lat_input.value or "").strip()
            lon_raw = (self.write_lon_input.value or "").strip()
            w_lat = float(lat_raw) if lat_raw else None
            w_lon = float(lon_raw) if lon_raw else None
            if (w_lat is None) != (w_lon is None):
                raise ValueError("写入 GPS 时请同时填写纬度与经度")
            out_dir = self.output_bar.resolve_dir(paths[0])
            res = await asyncio.to_thread(
                ImageCreativeService.shift_exif_datetime,
                paths,
                secs,
                out_dir,
                self.artist_input.value or "",
                self.copyright_input.value or "",
                self.make_input.value or "",
                self.model_input.value or "",
                self.explicit_dt_input.value or "",
                w_lat,
                w_lon,
                self.write_gps_crs.value or "wgs84",
            )
            self.output_bar.set_last_output(out_dir)
            self.result_panel.set_dict_result(res, badge="EXIF 写入完成", output_path=out_dir)
        except Exception as exc:
            self.result_panel.set_message(f"写入失败: {exc}", tone="error")
        self._safe_update()

    def _on_read_gps(self, e=None) -> None:
        try:
            paths = self._resolve_selected_paths()
            if not paths:
                self.result_panel.set_message("请先选择一张照片", tone="info")
                self._safe_update()
                return
            res = ImageCreativeService.extract_gps_info(paths[0])
            raw_json = json.dumps(res, ensure_ascii=False, indent=2)
            rows = [kv_row(str(k), str(v)) for k, v in res.items()]
            self.result_panel.set_sections([ft.Row([status_pill("GPS 读取完成", tone="ok" if res.get("has_gps") else "warn")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"读取失败: {exc}", tone="error")
        self._safe_update()

    def _on_convert_coords(self) -> None:
        raw_lat = (self.lat_input.value or "").strip()
        raw_lon = (self.lon_input.value or "").strip()
        if not raw_lat or not raw_lon:
            self.result_panel.set_message("请输入纬度和经度数值（如 39.908722, 116.397499）", tone="info")
            self._safe_update()
            return
        try:
            lat = float(raw_lat)
            lon = float(raw_lon)
            src = self.from_crs.value or "wgs84"
            res = ImageCreativeService.convert_coordinates(lat, lon, src, "gcj02")
            all_res = res.get("all") or {}
            wgs = all_res.get("wgs84") or {}
            gcj = all_res.get("gcj02") or {}
            bd = all_res.get("bd09") or {}
            raw_json = json.dumps(all_res, ensure_ascii=False, indent=2)
            def _fmt(item):
                return f"{item.get('lat')}, {item.get('lon')}"
            rows = [
                kv_row("WGS84 (GPS 国际)", _fmt(wgs), label_width=145, on_copy=lambda _, v=_fmt(wgs): self._page.run_task(self._copy_text, v)),
                kv_row("GCJ-02 (高德/腾讯)", _fmt(gcj), label_width=145, on_copy=lambda _, v=_fmt(gcj): self._page.run_task(self._copy_text, v)),
                kv_row("BD-09 (百度地图)", _fmt(bd), label_width=145, on_copy=lambda _, v=_fmt(bd): self._page.run_task(self._copy_text, v)),
            ]
            self.result_panel.set_sections([ft.Row([status_pill(f"源坐标系: {src.upper()}", tone="info")]), ft.Column(rows, spacing=0)], raw_text=raw_json)
        except Exception as exc:
            self.result_panel.set_message(f"坐标转换失败: {exc}", tone="error")
        self._safe_update()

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
