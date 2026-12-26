# -*- coding: utf-8 -*-
"""多云 DNS 解析管理视图（Cloudflare / 阿里云 / 腾讯云 DNSPod / 华为云 / Porkbun）。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.cloud_dns_service import (
    PROVIDER_META,
    SUPPORTED_RECORD_TYPES,
    CloudDnsService,
)
from services.config_service import ConfigService
from utils.file_utils import save_file
from utils.lifecycle import close_dialog


_TYPE_COLORS = {
    "A": ft.Colors.BLUE,
    "AAAA": ft.Colors.CYAN,
    "CNAME": ft.Colors.GREEN,
    "TXT": ft.Colors.AMBER,
    "MX": ft.Colors.PURPLE,
    "NS": ft.Colors.INDIGO,
    "SRV": ft.Colors.TEAL,
    "CAA": ft.Colors.DEEP_ORANGE,
}


class CloudDnsView(ft.Container):
    """统一管理多家云服务商 DNS 解析、全球生效核验、一键 DDNS 与 BIND Zone 导入导出。"""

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
        self.service = CloudDnsService(self.config_service)
        self.expand = True
        self.padding = ft.Padding.all(PADDING_MEDIUM)

        self._zones: list[dict] = []
        self._records: list[dict] = []
        self._zone_map: dict[str, dict] = {}
        self._build_ui()

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        async def _task():
            try:
                fn()
                self._page.update()
            except Exception:
                pass

        try:
            self._page.run_task(_task)
        except Exception:
            try:
                fn()
                self._page.update()
            except Exception:
                pass

    def _snack(self, msg: str) -> None:
        self._page.show_dialog(ft.SnackBar(ft.Text(msg), duration=2800))

    def _copy_text(self, text: str, tip: str = "已复制到剪贴板") -> None:
        async def _do():
            await ft.Clipboard().set(text)
            self._snack(tip)

        self._page.run_task(_do)

    # ── UI 构建 ──

    def _build_ui(self) -> None:
        header = tool_header(
            "多云 DNS",
            "",
            self._on_back_click,
            actions=[
                ft.OutlinedButton("公网 IP", icon=ft.Icons.PUBLIC, on_click=self._on_show_public_ip),
                ft.OutlinedButton(
                    "Zone",
                    icon=ft.Icons.IMPORT_EXPORT,
                    tooltip="BIND Zone 导入 / 导出",
                    on_click=self._open_zone_dialog,
                ),
                ft.OutlinedButton(
                    "添加账号",
                    icon=ft.Icons.KEY,
                    tooltip="添加云 DNS 账号",
                    on_click=lambda _: self._open_account_dialog(None),
                ),
                ft.FilledButton("新增记录", icon=ft.Icons.ADD, on_click=lambda _: self._open_record_dialog(None)),
            ],
        )

        self.account_dd = workspace_dropdown(
            hint_text="选择云账号",
            value="",
            width=195,
            options=[],
            on_select=lambda _: self._load_zones(),
        )
        self.zone_dd = workspace_dropdown(
            hint_text="选择域名",
            value="",
            width=170,
            options=[],
            on_select=lambda _: self._load_records(),
        )
        self.type_dd = workspace_dropdown(
            value="ALL",
            width=108,
            options=[ft.dropdown.Option("ALL", "全部类型")]
            + [ft.dropdown.Option(t, t) for t in SUPPORTED_RECORD_TYPES],
            on_select=lambda _: self._render_records(),
        )
        self.search_tf = workspace_text_field(
            hint_text="搜索主机记录 / 记录值...",
            prefix_icon=ft.Icons.SEARCH,
            width=210,
            on_change=lambda _: self._render_records(),
        )
        self.status_text = ft.Text(
            "请先添加或选择云账号",
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            expand=True,
            text_align=ft.TextAlign.RIGHT,
        )

        control_bar = ft.Row(
            controls=[
                self.account_dd,
                ft.IconButton(
                    icon=ft.Icons.EDIT_OUTLINED,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="编辑当前账号",
                    on_click=self._on_edit_current_account,
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="删除当前账号",
                    on_click=self._on_delete_current_account,
                ),
                self.zone_dd,
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    icon_size=18,
                    visual_density=ft.VisualDensity.COMPACT,
                    tooltip="刷新域名与记录",
                    on_click=lambda _: self._load_zones(),
                ),
                self.type_dd,
                self.search_tf,
            ],
            wrap=True,
            spacing=6,
            run_spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # 左侧解析记录列表
        self.records_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)
        records_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        [
                            ft.Text("解析记录", size=14, weight=ft.FontWeight.W_600),
                            self.status_text,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1),
                    self.records_col,
                ],
                spacing=8,
                expand=True,
            ),
            expand=6,
        )

        # 右侧多节点生效核验面板（可独立使用，无需先配云账号）
        self.verify_domain_tf = workspace_text_field(label="核验域名", value="", hint_text="如 example.com", expand=True)
        self.verify_type_dd = workspace_dropdown(
            label="类型",
            value="A",
            width=100,
            options=[ft.dropdown.Option(t, t) for t in SUPPORTED_RECORD_TYPES],
        )
        self.verify_expect_tf = workspace_text_field(label="期望值（可选，用于比对）", value="", expand=True)
        self.verify_results_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.TRAVEL_EXPLORE,
                    "全球多节点 DNS 生效核验",
                    "无需云账号，输入域名并点击「核验」即可实时对比多地 DNS 解析",
                )
            ],
            spacing=6,
            expand=True,
        )

        verify_panel = workspace_panel(
            ft.Column(
                controls=[
                    ft.Text("多节点 DNS 生效核验", size=14, weight=ft.FontWeight.W_600),
                    ft.Row([self.verify_domain_tf, self.verify_type_dd], spacing=6),
                    ft.Row(
                        [
                            self.verify_expect_tf,
                            ft.FilledButton(
                                "核验",
                                icon=ft.Icons.TRAVEL_EXPLORE,
                                on_click=lambda _: self._run_verify(
                                    self.verify_domain_tf.value or "",
                                    self.verify_type_dd.value or "A",
                                    self.verify_expect_tf.value or "",
                                ),
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1),
                    self.verify_results_col,
                ],
                spacing=8,
                expand=True,
            ),
            expand=4,
        )

        body = ResizableSplitRow(
                   records_panel,
                   verify_panel,
                   page=self._page,
                   initial_ratio=0.60,
               )

        self.content = ft.Column([header, control_bar, body], spacing=10, expand=True)
        self._refresh_accounts(update=False)
        self._render_records(update=False)

    # ── 账号、域名与记录加载 ──

    def _current_account(self) -> Optional[dict]:
        aid = self.account_dd.value or ""
        return self.service.get_account(aid) if aid else None

    def _current_zone(self) -> Optional[dict]:
        zid = self.zone_dd.value or ""
        return self._zone_map.get(zid)

    def _refresh_accounts(self, select_id: str = "", update: bool = True) -> None:
        accounts = self.service.list_accounts()
        cur = select_id or self.account_dd.value or ""
        self.account_dd.options = [
            ft.dropdown.Option(a["id"], f"[{a['provider_label']}] {a['name']}") for a in accounts
        ]
        if accounts:
            ids = [a["id"] for a in accounts]
            self.account_dd.value = cur if cur in ids else accounts[0]["id"]
            self.status_text.value = f"已配置 {len(accounts)} 个云账号，点击刷新拉取域名"
        else:
            self.account_dd.value = ""
            self.zone_dd.options = []
            self.zone_dd.value = ""
            self._zones = []
            self._records = []
            self.status_text.value = "尚未配置云账号（点右上角「添加账号」）"
        if update:
            self._page.update()

    def _load_zones(self) -> None:
        acc = self._current_account()
        if not acc:
            self._snack("请先添加云账号")
            return
        self.status_text.value = f"正在从 {PROVIDER_META[acc['provider']]['label']} 拉取域名列表…"
        self._page.update()

        def _worker():
            try:
                zones = self.service.list_zones(acc)

                def _done():
                    self._zones = zones
                    self._zone_map = {z["id"]: z for z in zones}
                    self.zone_dd.options = [ft.dropdown.Option(z["id"], z["name"]) for z in zones]
                    if zones:
                        self.zone_dd.value = zones[0]["id"]
                        self.status_text.value = f"已加载 {len(zones)} 个域名，正在拉取记录…"
                        self._load_records()
                    else:
                        self.zone_dd.value = ""
                        self._records = []
                        self.status_text.value = "该账号下暂无域名"
                        self._render_records(update=False)

                self._run_on_ui(_done)
            except Exception as ex:
                self._run_on_ui(lambda err=str(ex): (setattr(self.status_text, "value", f"拉取失败：{err}"), self._snack(err)))

        threading.Thread(target=_worker, daemon=True).start()

    def _load_records(self) -> None:
        acc = self._current_account()
        zone = self._current_zone()
        if not acc or not zone:
            return
        self.status_text.value = f"正在拉取 {zone['name']} 的解析记录…"
        self._page.update()

        def _worker():
            try:
                recs = self.service.list_records(acc, zone["id"], zone["name"])

                def _done():
                    self._records = recs
                    self.status_text.value = f"{zone['name']} · 共 {len(recs)} 条解析记录"
                    self._render_records(update=False)

                self._run_on_ui(_done)
            except Exception as ex:
                self._run_on_ui(lambda err=str(ex): (setattr(self.status_text, "value", f"拉取失败：{err}"), self._snack(err)))

        threading.Thread(target=_worker, daemon=True).start()

    def _render_records(self, update: bool = True) -> None:
        self.records_col.controls.clear()
        t_filter = self.type_dd.value or "ALL"
        q = (self.search_tf.value or "").strip().lower()

        filtered = [
            r for r in self._records
            if (t_filter == "ALL" or r.get("type") == t_filter)
            and (
                not q
                or q in str(r.get("rr", "")).lower()
                or q in str(r.get("fqdn", "")).lower()
                or q in str(r.get("value", "")).lower()
            )
        ]

        if not filtered:
            msg = "当前无解析记录" if self._current_zone() else "添加并选择云账号后，可在此统一管理各服务商 DNS 记录"
            self.records_col.controls.append(
                ft.Container(
                    padding=28,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Column(
                        [
                            ft.Icon(ft.Icons.DNS_OUTLINED, size=36, color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Text(msg, size=13, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
                            ft.Text(
                                "支持 Cloudflare · 阿里云 · 腾讯云 · 华为云 · Porkbun（凭据本地加密）",
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                text_align=ft.TextAlign.CENTER,
                            ),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                    ),
                )
            )
        else:
            for rec in filtered:
                rtype = rec.get("type", "A")
                tcolor = _TYPE_COLORS.get(rtype, ft.Colors.PRIMARY)
                ttl_label = "Auto" if int(rec.get("ttl") or 0) <= 1 else f"TTL {rec['ttl']}s"
                rr_label = rec.get("rr", "@")
                fqdn_label = rec.get("fqdn", "")
                val_str = str(rec.get("value", ""))

                top_left: list[ft.Control] = [
                    ft.Container(
                        width=64,
                        alignment=ft.Alignment.CENTER,
                        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                        border_radius=4,
                        bgcolor=ft.Colors.with_opacity(0.16, tcolor),
                        content=ft.Text(
                            rtype,
                            size=11,
                            weight=ft.FontWeight.W_700,
                            color=tcolor,
                            no_wrap=True,
                        ),
                    ),
                    ft.Text(
                        rr_label,
                        size=13,
                        weight=ft.FontWeight.W_600,
                        expand=True,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=fqdn_label or rr_label,
                    ),
                    ft.Text(
                        ttl_label,
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        no_wrap=True,
                    ),
                ]
                if rec.get("proxied"):
                    top_left.append(
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                            border_radius=4,
                            bgcolor=ft.Colors.with_opacity(0.18, ft.Colors.ORANGE),
                            content=ft.Text(
                                "代理",
                                size=10,
                                color=ft.Colors.ORANGE,
                                weight=ft.FontWeight.W_600,
                                no_wrap=True,
                            ),
                        )
                    )

                actions: list[ft.Control] = [
                    ft.IconButton(
                        icon=ft.Icons.TRAVEL_EXPLORE,
                        icon_size=17,
                        visual_density=ft.VisualDensity.COMPACT,
                        tooltip="多节点核验生效",
                        on_click=lambda _, r=rec: self._verify_from_record(r),
                    ),
                ]
                if rtype in ("A", "AAAA"):
                    actions.append(
                        ft.IconButton(
                            icon=ft.Icons.MY_LOCATION,
                            icon_size=17,
                            visual_density=ft.VisualDensity.COMPACT,
                            tooltip="一键 DDNS 更新为本机公网 IP",
                            on_click=lambda _, r=rec: self._on_ddns_update(r),
                        )
                    )
                actions.extend([
                    ft.IconButton(
                        icon=ft.Icons.EDIT_OUTLINED,
                        icon_size=17,
                        visual_density=ft.VisualDensity.COMPACT,
                        tooltip="编辑记录",
                        on_click=lambda _, r=rec: self._open_record_dialog(r),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=17,
                        visual_density=ft.VisualDensity.COMPACT,
                        tooltip="删除记录",
                        on_click=lambda _, r=rec: self._on_delete_record(r),
                    ),
                ])

                top_row = ft.Row(
                    controls=[*top_left, *actions],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
                bottom_row = ft.Row(
                    controls=[
                        ft.Text(
                            val_str,
                            size=12,
                            font_family=MONO_FONT_FAMILY,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            selectable=True,
                            expand=True,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            tooltip=val_str,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.CONTENT_COPY,
                            icon_size=15,
                            visual_density=ft.VisualDensity.COMPACT,
                            tooltip="复制记录值",
                            on_click=lambda _, v=val_str: self._copy_text(v, "已复制记录值"),
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )

                self.records_col.controls.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        border_radius=8,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Column([top_row, bottom_row], spacing=4),
                    )
                )

        if update:
            self._page.update()

    # ── 生效核验 & DDNS ──

    def _verify_from_record(self, rec: dict) -> None:
        fqdn = rec.get("fqdn") or rec.get("rr") or ""
        rtype = rec.get("type") or "A"
        expected = rec.get("value") or ""
        self.verify_domain_tf.value = fqdn
        self.verify_type_dd.value = rtype
        self.verify_expect_tf.value = expected
        self._run_verify(fqdn, rtype, expected)

    def _run_verify(self, fqdn: str, rtype: str, expected: str) -> None:
        if not fqdn.strip():
            self._snack("请输入要核验的域名")
            return
        self.verify_results_col.controls = [ft.Text(f"正在并发查询 5 个公共 DNS 节点 ({fqdn} / {rtype})…", size=12)]
        self._page.update()

        def _worker():
            rows = self.service.verify_propagation(fqdn, rtype, expected)

            def _done():
                self.verify_results_col.controls.clear()
                for item in rows:
                    if item["ok"] and item["matched"]:
                        st_color, st_text = ft.Colors.GREEN, "已生效"
                    elif item["ok"]:
                        st_color, st_text = ft.Colors.ORANGE, "值不一致"
                    else:
                        st_color, st_text = ft.Colors.RED, item["error"] or "未解析"
                    val_str = ", ".join(item["values"]) if item["values"] else "-"
                    self.verify_results_col.controls.append(
                        ft.Container(
                            padding=8,
                            border_radius=6,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(f"{item['label']} ({item['server']})", size=12, weight=ft.FontWeight.W_600, expand=True),
                                            ft.Text(f"{st_text} · {item['latency_ms']}ms", size=11, color=st_color, weight=ft.FontWeight.W_600),
                                        ],
                                        spacing=6,
                                    ),
                                    ft.Text(val_str, size=11, font_family=MONO_FONT_FAMILY, selectable=True, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=3,
                            ),
                        )
                    )

            self._run_on_ui(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_show_public_ip(self, _=None) -> None:
        self._snack("正在检测本机公网 IP…")

        def _worker():
            parts = []
            try:
                v4 = self.service.get_public_ip(4)
                parts.append(f"IPv4: {v4}")
            except Exception:
                v4 = ""
            try:
                v6 = self.service.get_public_ip(6, timeout=3.0)
                parts.append(f"IPv6: {v6}")
            except Exception:
                pass
            if parts:
                msg = "  |  ".join(parts)
                self._run_on_ui(lambda: self._copy_text(v4 or parts[0], f"本机公网 IP ({msg})，已复制"))
            else:
                self._run_on_ui(lambda: self._snack("公网 IP 获取失败，请检查网络"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ddns_update(self, rec: dict) -> None:
        acc = self._current_account()
        zone = self._current_zone()
        if not acc or not zone:
            return
        ver = 6 if rec.get("type") == "AAAA" else 4
        self._snack(f"正在获取本机公网 IPv{ver} 并更新 {rec['fqdn']}…")

        def _worker():
            try:
                ip = self.service.get_public_ip(ver)
                self.service.upsert_record(
                    acc,
                    zone["id"],
                    zone["name"],
                    rr=rec["rr"],
                    rtype=rec["type"],
                    value=ip,
                    ttl=rec.get("ttl") or 600,
                    proxied=bool(rec.get("proxied", False)),
                    line=rec.get("line", ""),
                    record_id=rec["id"],
                )
                self._run_on_ui(lambda: (self._snack(f"DDNS 更新成功：{rec['fqdn']} → {ip}"), self._load_records()))
            except Exception as ex:
                self._run_on_ui(lambda err=str(ex): self._snack(f"DDNS 更新失败：{err}"))

        threading.Thread(target=_worker, daemon=True).start()

    # ── 账号增删改弹窗 ──

    def _on_edit_current_account(self, _=None) -> None:
        acc = self._current_account()
        if not acc:
            self._snack("当前没有可编辑的账号")
            return
        self._open_account_dialog(acc)

    def _on_delete_current_account(self, _=None) -> None:
        acc = self._current_account()
        if not acc:
            return
        from utils.lifecycle import close_dialog

        def _do_delete(_=None) -> None:
            close_dialog(self._page, dlg)
            self.service.delete_account(acc["id"])
            self._refresh_accounts(update=False)
            self._render_records(update=True)
            self._snack(f"已删除云账号：{acc['name']}")

        dlg = workspace_dialog(
            self._page,
            title="确认删除云账号",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=380,
            content=ft.Text(f"确定要删除云 DNS 账号「{acc['name']}」吗？", size=13),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_delete),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_account_dialog(self, existing: Optional[dict]) -> None:
        is_edit = existing is not None
        acc = existing or {}
        prov_val = acc.get("provider", "cloudflare")
        creds = acc.get("credentials") or {}

        prov_dd = workspace_dropdown(
            label="域名服务商",
            value=prov_val,
            width=220,
            options=[ft.dropdown.Option(k, m["label"]) for k, m in PROVIDER_META.items()],
        )
        name_tf = workspace_text_field(label="账号别名", value=acc.get("name", ""), expand=True)
        notes_tf = workspace_text_field(label="备注（可选）", value=acc.get("notes", ""))
        cred_fields: dict[str, ft.TextField] = {}
        cred_col = ft.Column(spacing=8)

        def _rebuild_cred_fields(_=None) -> None:
            p = prov_dd.value or "cloudflare"
            cred_fields.clear()
            cred_col.controls.clear()
            for key, label, is_secret in PROVIDER_META[p]["fields"]:
                tf = workspace_text_field(
                    label=label,
                    value=creds.get(key, "") if p == prov_val else "",
                    password=is_secret,
                    can_reveal_password=is_secret,
                )
                cred_fields[key] = tf
                cred_col.controls.append(tf)
            try:
                self._page.update()
            except Exception:
                pass

        prov_dd.on_select = _rebuild_cred_fields
        _rebuild_cred_fields()

        def _save(_):
            try:
                saved = self.service.save_account(
                    provider=prov_dd.value or "cloudflare",
                    name=name_tf.value or "",
                    credentials={k: tf.value or "" for k, tf in cred_fields.items()},
                    notes=notes_tf.value or "",
                    account_id=acc.get("id", ""),
                )
                close_dialog(self._page)
                self._refresh_accounts(select_id=saved["id"], update=True)
                self._snack(f"已加密保存账号：{saved['name']}")
                self._load_zones()
            except Exception as ex:
                self._snack(f"保存失败：{ex}")

        dlg = workspace_dialog(
            self._page,
            title="编辑云 DNS 账号" if is_edit else "添加云 DNS 账号",
            icon=ft.Icons.CLOUD_OUTLINED,
            width=520,
            content=ft.Column(
                [
                    ft.Row([prov_dd, name_tf], spacing=8),
                    cred_col,
                    notes_tf,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("保存并拉取域名", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        self._page.show_dialog(dlg)

    # ── 记录增删改弹窗 ──

    def _open_record_dialog(self, existing: Optional[dict]) -> None:
        acc = self._current_account()
        zone = self._current_zone()
        if not acc or not zone:
            self._snack("请先选择云账号与域名")
            return
        meta = PROVIDER_META.get(acc["provider"], {})
        r = existing or {}

        rr_tf = workspace_text_field(label="主机记录 (如 @ / www / api)", value=r.get("rr", "@"), expand=True)
        type_dd = workspace_dropdown(
            label="类型",
            value=r.get("type", "A"),
            width=120,
            options=[ft.dropdown.Option(t, t) for t in SUPPORTED_RECORD_TYPES],
        )
        val_tf = workspace_text_field(label="记录值（IP / 目标域名 / TXT 内容）", value=r.get("value", ""), expand=True)
        ttl_tf = workspace_text_field(label="TTL（秒）", value=str(r.get("ttl") or 600), width=120)
        prio_tf = workspace_text_field(label="MX 优先级", value=str(r.get("priority") or 10), width=120, visible=(type_dd.value == "MX"))
        line_tf = workspace_text_field(
            label="线路",
            value=r.get("line") or ("默认" if acc["provider"] == "dnspod" else "default"),
            width=140,
            visible=bool(meta.get("supports_line")),
        )
        proxied_cb = ft.Checkbox(
            label="开启 Cloudflare 代理（小橙云）",
            value=bool(r.get("proxied", False)),
            visible=bool(meta.get("supports_proxied")),
        )

        def _on_type(_):
            prio_tf.visible = (type_dd.value == "MX")
            self._page.update()

        type_dd.on_select = _on_type

        def _fill_my_ip(_):
            ver = 6 if type_dd.value == "AAAA" else 4
            def _w():
                try:
                    ip = self.service.get_public_ip(ver)
                    self._run_on_ui(lambda: setattr(val_tf, "value", ip))
                except Exception as ex:
                    self._run_on_ui(lambda err=str(ex): self._snack(err))
            threading.Thread(target=_w, daemon=True).start()

        def _submit(_):
            close_dialog(self._page)
            self._snack("正在提交 DNS 记录…")

            def _w():
                try:
                    self.service.upsert_record(
                        acc,
                        zone["id"],
                        zone["name"],
                        rr=rr_tf.value or "@",
                        rtype=type_dd.value or "A",
                        value=val_tf.value or "",
                        ttl=int(ttl_tf.value or 600),
                        proxied=bool(proxied_cb.value),
                        priority=int(prio_tf.value or 10) if type_dd.value == "MX" else None,
                        line=line_tf.value or "",
                        record_id=r.get("id", ""),
                    )
                    self._run_on_ui(lambda: (self._snack("DNS 记录已生效提交"), self._load_records()))
                except Exception as ex:
                    self._run_on_ui(lambda err=str(ex): self._snack(f"提交失败：{err}"))

            threading.Thread(target=_w, daemon=True).start()

        dlg = workspace_dialog(
            self._page,
            title=f"{'编辑' if existing else '新增'}解析记录 · {zone['name']}",
            icon=ft.Icons.DNS_OUTLINED,
            width=520,
            content=ft.Column(
                [
                    ft.Row([rr_tf, type_dd], spacing=8),
                    ft.Row(
                        [val_tf, ft.OutlinedButton("填本机 IP", icon=ft.Icons.MY_LOCATION, on_click=_fill_my_ip)],
                        spacing=8,
                    ),
                    ft.Row([ttl_tf, prio_tf, line_tf], spacing=8),
                    proxied_cb,
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.FilledButton("保存提交", icon=ft.Icons.CLOUD_UPLOAD, on_click=_submit),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_delete_record(self, rec: dict) -> None:
        acc = self._current_account()
        zone = self._current_zone()
        if not acc or not zone:
            return

        def _confirm(_):
            close_dialog(self._page)

            def _w():
                try:
                    self.service.delete_record(acc, zone["id"], zone["name"], rec["id"])
                    self._run_on_ui(lambda: (self._snack(f"已删除 {rec['fqdn']} ({rec['type']})"), self._load_records()))
                except Exception as ex:
                    self._run_on_ui(lambda err=str(ex): self._snack(f"删除失败：{err}"))

            threading.Thread(target=_w, daemon=True).start()

        self._page.show_dialog(
            workspace_dialog(
                self._page,
                title="删除解析记录",
                icon=ft.Icons.WARNING_AMBER_ROUNDED,
                width=430,
                content=ft.Text(f"确定删除 {rec['fqdn']} [{rec['type']}] → {rec['value']} ？", size=12.5),
                actions=[
                    ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                    ft.FilledButton(
                        "确认删除",
                        style=ft.ButtonStyle(bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR),
                        on_click=_confirm,
                    ),
                ],
            )
        )

    # ── BIND Zone 导入导出弹窗 ──

    def _open_zone_dialog(self, _=None) -> None:
        zone = self._current_zone()
        zone_name = zone["name"] if zone else "example.com"
        initial_text = self.service.export_bind_zone(zone_name, self._records) if self._records else f"$ORIGIN {zone_name}.\n@ 600 IN A 1.2.3.4\n"

        zone_tf = workspace_text_field(
            label="BIND Zone 文本（支持直接复制备份，或粘贴后解析批量导入当前域名）",
            value=initial_text,
            multiline=True,
            min_lines=12,
            max_lines=16,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        parse_info = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)

        def _parse_preview(_):
            parsed = self.service.parse_bind_zone(zone_name, zone_tf.value or "")
            parse_info.value = f"共解析到 {len(parsed)} 条标准记录：" + ", ".join(f"{r['rr']}({r['type']})" for r in parsed[:8])
            self._page.update()

        def _save_zone_file(_):
            async def _do():
                path_str = await save_file(
                    self._page,
                    dialog_title="导出 BIND Zone 文件",
                    file_name=f"{zone_name}.zone",
                    allowed_extensions=["zone", "txt"],
                )
                if path_str:
                    Path(path_str).write_text(zone_tf.value or "", encoding="utf-8")
                    self._snack(f"已导出 Zone 文件：{path_str}")

            self._page.run_task(_do)

        def _batch_import(_):
            acc = self._current_account()
            z = self._current_zone()
            if not acc or not z:
                self._snack("批量导入前请先选择云账号与目标域名")
                return
            parsed = self.service.parse_bind_zone(z["name"], zone_tf.value or "")
            if not parsed:
                self._snack("未解析到有效记录")
                return
            close_dialog(self._page)
            self._snack(f"正在批量导入 {len(parsed)} 条记录到 {z['name']}…")

            def _w():
                ok_cnt, fail_cnt = 0, 0
                for rec in parsed:
                    try:
                        self.service.upsert_record(
                            acc,
                            z["id"],
                            z["name"],
                            rr=rec["rr"],
                            rtype=rec["type"],
                            value=rec["value"],
                            ttl=rec["ttl"],
                            priority=rec.get("priority"),
                        )
                        ok_cnt += 1
                    except Exception:
                        fail_cnt += 1
                self._run_on_ui(lambda: (self._snack(f"批量导入完成：成功 {ok_cnt} 条，失败 {fail_cnt} 条"), self._load_records()))

            threading.Thread(target=_w, daemon=True).start()

        dlg = workspace_dialog(
            self._page,
            title=f"BIND Zone 备份与批量导入 · {zone_name}",
            icon=ft.Icons.IMPORT_EXPORT_ROUNDED,
            width=600,
            content=ft.Column([zone_tf, parse_info], spacing=8, tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            actions=[
                ft.OutlinedButton("解析预览", on_click=_parse_preview),
                ft.OutlinedButton("复制", icon=ft.Icons.CONTENT_COPY, on_click=lambda _: self._copy_text(zone_tf.value or "")),
                ft.OutlinedButton("保存 .zone", icon=ft.Icons.SAVE_ALT, on_click=_save_zone_file),
                ft.FilledButton("批量导入", icon=ft.Icons.CLOUD_UPLOAD, on_click=_batch_import),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_back_click(self, _=None) -> None:
        if self.on_back:
            self.on_back()
