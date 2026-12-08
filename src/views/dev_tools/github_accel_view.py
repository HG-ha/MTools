# -*- coding: utf-8 -*-
"""GitHub 智能加速与代理视图（零新增依赖，免装根证书本地 CONNECT 直连加速、DoH+TLS 优选 Hosts、一键 Git 配置与链接转换）。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.github_accel_service import GithubAccelService, LocalGithubAccelProxy


class GithubAccelView(ft.Container):
    """FastGitHub 风格本地免证书 GitHub 智能加速台（常驻后台代理隧道 + DoH/TLS 优选 Hosts + 链接与 SSH 443 诊断）。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(
            expand=True,
            padding=ft.Padding.only(
                left=PADDING_MEDIUM,
                right=PADDING_MEDIUM,
                top=PADDING_MEDIUM,
                bottom=PADDING_MEDIUM,
            ),
        )
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self._disposed = False
        self._active_tab = "proxy"

        self.proxy = LocalGithubAccelProxy.instance()
        self.proxy.on_event = self._on_proxy_event
        self._scan_result: Optional[dict[str, Any]] = self.proxy.last_scan_result
        self._build_ui()
        self._sync_existing_runtime_state()
        self._refresh_git_status_ui()

    def _safe_update(self) -> None:
        try:
            if not self._disposed and getattr(self, "_page", None) is not None and type(self._page).__name__ != "MagicMock":
                self.update()
        except Exception:
            pass

    def _show_snack(self, text: str, *, error: bool = False) -> None:
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2200,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack("已复制到剪贴板")

    def _build_ui(self) -> None:
        self.proxy_pill = status_pill("代理未启动", tone="neutral")
        self.top_tabs, self._set_top_tab = segmented_tabs(
            [
                ("proxy", "加速引擎", ft.Icons.ROCKET_LAUNCH_OUTLINED),
                ("hosts", "DoH 与 Hosts", ft.Icons.SPEED),
                ("links", "链接与 SSH", ft.Icons.LINK),
            ],
            "proxy",
            self._on_switch_tab,
        )

        header = tool_header(
            "GitHub 加速",
            "",
            lambda _: self._on_back_click(),
            actions=[status_pill("后台常驻服务", tone="info"), self.proxy_pill, self.top_tabs],
        )

        # ══════════════════════════════════════════════════════════
        # Tab 1: 免根证书本地智能加速引擎 + Git 一键配置
        # ══════════════════════════════════════════════════════════
        saved_port = self.proxy.port if self.proxy.is_running else self.config_service.get_config_value("github_accel_port", 18443)
        self.port_input = workspace_text_field(label="本地监听端口", value=str(saved_port or 18443), width=115)
        self.auto_start_cb = ft.Checkbox(
            label="随软件启动自动开启后台加速",
            value=bool(self.config_service.get_config_value("github_accel_auto_start", False)),
            on_change=lambda _: self.config_service.set_config_value("github_accel_auto_start", bool(self.auto_start_cb.value)),
        )
        self.start_proxy_btn = ft.Button(
            content="启动本地加速",
            icon=ft.Icons.POWER_SETTINGS_NEW,
            on_click=self._on_toggle_proxy,
        )
        self.git_apply_btn = ft.OutlinedButton(
            content="一键加速 Git",
            icon=ft.Icons.BOLT,
            tooltip="仅对 https://github.com 与 gist.github.com 设置 git 代理，不影响国内仓库",
            on_click=self._on_apply_git_proxy,
        )
        self.git_clear_btn = ft.OutlinedButton(
            content="清除 Git 代理",
            icon=ft.Icons.RESTORE,
            on_click=self._on_clear_git_proxy,
        )

        self.proxy_kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True)
        self.git_status_col = ft.Column(spacing=4)

        left_proxy_card = workspace_panel(
            ft.Column(
                [
                    ft.Text("免装证书原理说明", size=13, weight=ft.FontWeight.W_600),
                    ft.Text(
                        "通过多源 DoH 无污染解析 + 严格 TLS 证书域名校验选出最快官方真 IP，"
                        "在本机建立高速 TCP 隧道直连，无需安装自签名 CA 根证书。启动后退出本页面不会掉线，持续在后台生效。",
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.Divider(height=6),
                    ft.Row(
                        [self.port_input, self.start_proxy_btn],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.auto_start_cb,
                    ft.Row([self.git_apply_btn, self.git_clear_btn], spacing=8, wrap=True),
                    ft.Divider(height=6),
                    self.git_status_col,
                ],
                spacing=8,
                scroll=ft.ScrollMode.AUTO,
                expand=True,
            ),
            expand=True,
            padding=12,
        )

        self.proxy_logs_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.SWAP_VERT_CIRCLE_OUTLINED,
                    "启动本地加速后在此实时显示加速流量",
                    "支持 git clone / pull / push、curl -x 及本地网关直链下载",
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            auto_scroll=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right_proxy_card = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.TIMELINE, size=16, color=ft.Colors.PRIMARY),
                            ft.Text("实时直连隧道日志", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                                icon_size=16,
                                tooltip="清空日志",
                                on_click=self._on_clear_proxy_logs,
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.proxy_logs_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        self.proxy_tab_view = ft.Column(
            [
                self.proxy_kpi_row,
                ResizableSplitRow(
                    left=left_proxy_card,
                    right=right_proxy_card,
                    initial_ratio=0.44,
                    min_left_px=260,
                    min_right_px=280,
                    expand=True,
                ),
            ],
            spacing=8,
            expand=True,
        )

        # ══════════════════════════════════════════════════════════
        # Tab 2: 全域名 DoH 无污染解析 + TLS 严格测速与系统 Hosts 优选
        # ══════════════════════════════════════════════════════════
        self.scan_btn = ft.Button(
            content="并发测速全域名",
            icon=ft.Icons.RADAR,
            on_click=self._on_scan_domains,
        )
        self.write_hosts_btn = ft.OutlinedButton(
            content="写入系统 Hosts",
            icon=ft.Icons.SAVE_ALT,
            tooltip="无损更新系统 Hosts 中的 MTools GitHub 加速段并刷新 DNS 缓存",
            on_click=self._on_write_hosts,
        )
        self.clean_hosts_btn = ft.OutlinedButton(
            content="清理加速段",
            icon=ft.Icons.CLEANING_SERVICES_OUTLINED,
            on_click=self._on_clean_hosts,
        )

        self.domain_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.PUBLIC,
                    "点击上方「并发测速全部 GitHub 域名」",
                    "并发查询 AliDNS / DNSPod / Cloudflare / Google DoH 并校验证书真伪与握手延迟",
                    expand=True,
                )
            ],
            spacing=5,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.hosts_output_tf = workspace_text_field(
            label="生成的无污染优选 Hosts 配置段",
            hint_text="# 测速完成后自动生成最优 IP 映射...",
            multiline=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )

        self.hosts_tab_view = ft.Column(
            [
                ft.Row(
                    [
                        self.scan_btn,
                        ft.OutlinedButton(
                            content="复制 Hosts",
                            icon=ft.Icons.COPY,
                            on_click=lambda _: self._page.run_task(self._copy_text, self.hosts_output_tf.value or ""),
                        ),
                        self.write_hosts_btn,
                        self.clean_hosts_btn,
                    ],
                    spacing=8,
                    run_spacing=6,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ResizableSplitRow(
                    left=workspace_panel(self.domain_list_col, expand=True, padding=10),
                    right=workspace_panel(self.hosts_output_tf, expand=True, padding=10),
                    initial_ratio=0.55,
                    min_left_px=280,
                    min_right_px=240,
                    expand=True,
                ),
            ],
            spacing=8,
            expand=True,
            visible=False,
        )

        # ══════════════════════════════════════════════════════════
        # Tab 3: GitHub 链接加速转换 + SSH 443 端口穿透诊断
        # ══════════════════════════════════════════════════════════
        self.gh_url_input = workspace_text_field(
            label="粘贴任意 GitHub 仓库 / Release / Raw / Blob 链接",
            hint_text="如 https://github.com/owner/repo.git 或 .../blob/main/README.md",
            expand=True,
            on_change=lambda _: self._on_convert_url(),
            on_submit=lambda _: self._on_convert_url(),
        )
        self.mirror_input = workspace_text_field(
            label="自定义镜像前缀",
            value="https://ghfast.top/",
            width=210,
            on_change=lambda _: self._on_convert_url(),
        )
        self.url_variants_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.LINK,
                    "粘贴 GitHub 链接即时生成多种加速命令与直链",
                    "自动支持 Blob 页面转 Raw 直链、本机代理克隆命令与镜像直链",
                    expand=True,
                )
            ],
            spacing=6,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        self.ssh_diag_col = ft.Column(
            controls=[
                ft.Text("SSH 443 端口穿透体检", size=13, weight=ft.FontWeight.W_600),
                ft.Text(
                    "当公司或校园网封禁 22 端口导致 git@github.com 连接超时时，可改走 ssh.github.com:443。",
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                ft.Button(
                    content="检测 ssh.github.com:443 连通性",
                    icon=ft.Icons.NETWORK_CHECK,
                    on_click=self._on_probe_ssh_443,
                ),
            ],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )

        self.links_tab_view = ft.Column(
            [
                ft.Row([self.gh_url_input, self.mirror_input], spacing=8),
                ResizableSplitRow(
                    left=workspace_panel(self.url_variants_col, expand=True, padding=10),
                    right=workspace_panel(self.ssh_diag_col, expand=True, padding=10),
                    initial_ratio=0.58,
                    min_left_px=280,
                    min_right_px=230,
                    expand=True,
                ),
            ],
            spacing=8,
            expand=True,
            visible=False,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=6),
                self.proxy_tab_view,
                self.hosts_tab_view,
                self.links_tab_view,
            ],
            spacing=0,
            expand=True,
        )
        self._refresh_proxy_kpis()

    def _sync_existing_runtime_state(self) -> None:
        """重新进入页面时无缝恢复后台正在运行的加速引擎状态、历史隧道日志与上次测速结果。"""
        if self.proxy.is_running:
            st = self.proxy.get_stats()
            self._set_proxy_pill(f"运行中 · 127.0.0.1:{st['port']}", "success")
            self.start_proxy_btn.content = "停止加速"
            self.start_proxy_btn.bgcolor = ft.Colors.ERROR
            self.start_proxy_btn.color = ft.Colors.ON_ERROR
            self._render_proxy_logs_list(self.proxy.get_logs())
        self._refresh_proxy_kpis()
        if self._scan_result:
            self.hosts_output_tf.value = self._scan_result.get("hosts_block") or ""
            self._render_domain_results(self._scan_result.get("results") or [])

    def _render_proxy_logs_list(self, logs: list[dict[str, Any]]) -> None:
        if not logs:
            return
        self.proxy_logs_col.scroll = ft.ScrollMode.AUTO
        self.proxy_logs_col.controls = [
            ft.Container(
                content=ft.Row(
                    [
                        status_pill(r["mode"], tone="success" if r["ok"] else "error"),
                        ft.Text(
                            f"{r['target']}  →  {r['resolved_ip']}",
                            size=11,
                            font_family=MONO_FONT_FAMILY,
                            expand=True,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(f"{r['traffic']} · {r['elapsed_ms']}ms", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                border_radius=6,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            )
            for r in logs[-100:]
        ]

    # ── 交互逻辑 ──

    def apply_handoff_text(self, text: str) -> None:
        if text and text.strip():
            self._set_top_tab("links")
            self._on_switch_tab("links", update_ui=False)
            self.gh_url_input.value = text.strip()
            self._on_convert_url()

    def _on_switch_tab(self, key: str, *, update_ui: bool = True) -> None:
        self._active_tab = key
        self.proxy_tab_view.visible = (key == "proxy")
        self.hosts_tab_view.visible = (key == "hosts")
        self.links_tab_view.visible = (key == "links")
        if update_ui:
            self._safe_update()

    def _set_proxy_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.proxy_pill.bgcolor = p.bgcolor
        self.proxy_pill.content = p.content

    def _refresh_proxy_kpis(self) -> None:
        st = self.proxy.get_stats()
        running = st["running"]
        self.proxy_kpi_row.controls = [
            metric_card(
                "本地代理端点",
                st["proxy_url"] if running else "未运行",
                "免证书 HTTP CONNECT + 网关",
                accent_color=ft.Colors.GREEN if running else None,
                min_width=195,
            ),
            metric_card("加速连接数", str(st["total_requests"]), f"已缓存 {st['cached_domains']} 个净网域名", min_width=140),
            metric_card("下行加速流量", st["down_human"], f"上行 {st['up_human']}", accent_color=ft.Colors.PRIMARY, min_width=145),
        ]

    def _refresh_git_status_ui(self) -> None:
        gst = GithubAccelService.get_git_proxy_status()
        gh_p = gst.get("github_proxy") or "未配置（直连）"
        self.git_status_col.controls = [
            kv_row("Git github.com 代理", gh_p, label_width=135),
            *(
                [
                    kv_row(
                        "本机代理地址",
                        self.proxy.proxy_url,
                        label_width=135,
                        on_copy=lambda _, u=self.proxy.proxy_url: self._page.run_task(self._copy_text, u),
                    )
                ]
                if self.proxy.is_running
                else []
            ),
        ]

    def _on_toggle_proxy(self, e=None) -> None:
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._toggle_proxy_async)

    async def _toggle_proxy_async(self) -> None:
        if self.proxy.is_running:
            await asyncio.to_thread(self.proxy.stop)
            self._set_proxy_pill("加速代理已停止", "neutral")
            self.start_proxy_btn.content = "启动本地加速"
            self.start_proxy_btn.bgcolor = None
            self.start_proxy_btn.color = None
        else:
            try:
                port = int((self.port_input.value or "18443").strip() or 18443)
                st = await asyncio.to_thread(self.proxy.start, "127.0.0.1", port)
                self.config_service.set_config_value("github_accel_port", int(st["port"]))
                self._set_proxy_pill(f"运行中 · 127.0.0.1:{st['port']}", "success")
                self.start_proxy_btn.content = "停止加速"
                self.start_proxy_btn.bgcolor = ft.Colors.ERROR
                self.start_proxy_btn.color = ft.Colors.ON_ERROR
                self._show_snack(f"本地加速引擎已启动（后台常驻）：{st['proxy_url']}")
            except Exception as exc:
                self._show_snack(f"启动失败：{exc}", error=True)
        self._refresh_proxy_kpis()
        self._refresh_git_status_ui()
        self._safe_update()

    def _on_proxy_event(self, _rec: dict[str, Any]) -> None:
        if self._disposed or type(self._page).__name__ == "MagicMock":
            return

        async def _sync() -> None:
            if self._disposed:
                return
            self._refresh_proxy_kpis()
            self._render_proxy_logs_list(self.proxy.get_logs())
            self._safe_update()

        try:
            self._page.run_task(_sync)
        except Exception:
            pass

    def _on_clear_proxy_logs(self, e=None) -> None:
        self.proxy.clear_logs()
        self.proxy_logs_col.scroll = None
        self.proxy_logs_col.controls = [
            empty_state_box(ft.Icons.SWAP_VERT_CIRCLE_OUTLINED, "日志已清空", "", expand=True)
        ]
        self._safe_update()

    def _on_apply_git_proxy(self, e=None) -> None:
        if not self.proxy.is_running:
            self._show_snack("请先点击「启动本地加速」，再应用到 Git", error=True)
            return
        try:
            GithubAccelService.set_git_github_proxy(self.proxy.proxy_url)
            self._refresh_git_status_ui()
            self._show_snack(f"已为 Git 开启 GitHub 专属加速：{self.proxy.proxy_url}")
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"配置 Git 失败：{exc}", error=True)

    def _on_clear_git_proxy(self, e=None) -> None:
        try:
            GithubAccelService.set_git_github_proxy("")
            self._refresh_git_status_ui()
            self._show_snack("已清除 Git 的 GitHub 代理配置")
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"清除失败：{exc}", error=True)

    # ── Tab 2: DoH + TLS 测速与 Hosts ──

    def _on_scan_domains(self, e=None) -> None:
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._scan_domains_async)

    async def _scan_domains_async(self) -> None:
        self.scan_btn.disabled = True
        self.scan_btn.content = "正在 DoH 解析与 TLS 测速..."
        self._safe_update()
        try:
            res = await asyncio.to_thread(GithubAccelService.scan_all_github_domains)
            self._scan_result = res
            self.proxy.last_scan_result = res
            self.hosts_output_tf.value = res.get("hosts_block") or ""

            # 同步将测出的最快 IP 注入本地加速代理缓存
            seed_map = {
                r["domain"]: r["best_ip"]
                for r in (res.get("results") or [])
                if r.get("ok") and r.get("best_ip")
            }
            self.proxy.seed_optimal_ips(seed_map)
            self._refresh_proxy_kpis()
            self._render_domain_results(res.get("results") or [])
            self._show_snack(f"测速完成：{res['reachable_domains']}/{res['total_domains']} 个域名已优选最快真节点")
        except Exception as exc:
            self._show_snack(f"测速失败：{exc}", error=True)
        finally:
            self.scan_btn.disabled = False
            self.scan_btn.content = "并发测速全部 GitHub 域名"
            self._safe_update()

    def _render_domain_results(self, rows: list[dict[str, Any]]) -> None:
        self.domain_list_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        for r in rows:
            ok = bool(r.get("ok"))
            cards.append(
                ft.Container(
                    content=ft.Row(
                        [
                            status_pill(f"{r.get('total_ms', 0):.0f} ms" if ok else "不可达", tone="success" if ok else "error"),
                            ft.Column(
                                [
                                    ft.Text(r["domain"], size=12, weight=ft.FontWeight.W_600, font_family=MONO_FONT_FAMILY),
                                    ft.Text(r.get("description") or "", size=10, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=1,
                                expand=True,
                            ),
                            ft.Text(
                                r.get("best_ip") or "-",
                                size=12,
                                font_family=MONO_FONT_FAMILY,
                                color=ft.Colors.PRIMARY if ok else ft.Colors.ON_SURFACE_VARIANT,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                )
            )
        self.domain_list_col.controls = cards

    def _on_write_hosts(self, e=None) -> None:
        block = (self.hosts_output_tf.value or "").strip()
        if not block:
            self._show_snack("请先执行「并发测速」生成优选 Hosts", error=True)
            return

        async def _do() -> None:
            try:
                res = await asyncio.to_thread(GithubAccelService.write_system_hosts, block, allow_os_prompt=True)
                self._show_snack(f"已写入系统 Hosts ({res['path']}) 并刷新 DNS 缓存")
            except Exception as exc:
                self._show_snack(str(exc), error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    def _on_clean_hosts(self, e=None) -> None:
        async def _do() -> None:
            try:
                await asyncio.to_thread(GithubAccelService.write_system_hosts, "", allow_os_prompt=True)
                self._show_snack("已从系统 Hosts 移除 MTools GitHub 加速配置段")
            except Exception as exc:
                self._show_snack(str(exc), error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    # ── Tab 3: 链接转换与 SSH 443 ──

    def _on_convert_url(self) -> None:
        raw = (self.gh_url_input.value or "").strip()
        if not raw:
            self.url_variants_col.scroll = None
            self.url_variants_col.controls = [
                empty_state_box(ft.Icons.LINK, "粘贴 GitHub 链接即时生成多种加速命令与直链", "", expand=True)
            ]
            self._safe_update()
            return
        try:
            conv = GithubAccelService.convert_github_url(
                raw,
                local_proxy_url=self.proxy.proxy_url,
                mirror_prefix=self.mirror_input.value or "https://ghfast.top/",
            )
            self.url_variants_col.scroll = ft.ScrollMode.AUTO
            self.url_variants_col.controls = [
                kv_row(
                    item["label"],
                    item["value"],
                    label_width=145,
                    on_copy=lambda _, val=item["value"]: self._page.run_task(self._copy_text, val),
                )
                for item in conv["variants"]
            ]
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"转换失败：{exc}", error=True)

    def _on_probe_ssh_443(self, e=None) -> None:
        async def _do() -> None:
            res = await asyncio.to_thread(GithubAccelService.probe_ssh_443)
            snippet = res["ssh_config_snippet"]
            if res.get("ok"):
                pill = status_pill(f"畅通 · {res['rtt_ms']} ms ({res['ip']})", tone="success")
                detail = ft.Text(f"SSH 握手横幅: {res.get('banner', '-')}", size=11, font_family=MONO_FONT_FAMILY)
            else:
                pill = status_pill("连接受阻", tone="error")
                detail = ft.Text(f"错误: {res.get('error', '')}", size=11, color=ft.Colors.ERROR)

            self.ssh_diag_col.controls = [
                ft.Row([ft.Text("SSH 443 端口穿透体检", size=13, weight=ft.FontWeight.W_600), pill], spacing=8),
                detail,
                ft.Row(
                    [
                        ft.Text("~/.ssh/config 443 端口配置片段:", size=12, weight=ft.FontWeight.W_500, expand=True),
                        ft.TextButton("复制配置", icon=ft.Icons.COPY, on_click=lambda _, s=snippet: self._page.run_task(self._copy_text, s)),
                    ]
                ),
                ft.Container(
                    content=ft.Text(snippet, size=12, font_family=MONO_FONT_FAMILY, selectable=True),
                    bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.ON_SURFACE),
                    border_radius=8,
                    padding=10,
                ),
            ]
            self._safe_update()

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    def _on_back_click(self) -> None:
        self._disposed = True
        if self.proxy.on_event == self._on_proxy_event:
            self.proxy.on_event = None
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        """退出页面仅解绑 UI 刷新闭包，绝不停止已在后台运行的常驻 GitHub 加速引擎。"""
        import gc

        self._disposed = True
        if self.proxy.on_event == self._on_proxy_event:
            self.proxy.on_event = None
        self.on_back = None
        self.content = None
        gc.collect()
