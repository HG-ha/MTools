# -*- coding: utf-8 -*-
"""Nginx 与 Docker Compose 配置生成及离线体检视图模块。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

import flet as ft

from components.surface import SurfaceContainer
from components.workspace_ui import (
    ResizableSplitRow,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from constants.fonts import MONO_FONT_FAMILY
from services import ConfigService
from services.infra_config_service import (
    COMPOSE_TEMPLATES,
    NGINX_TEMPLATES,
    audit_compose_config,
    audit_nginx_config,
    generate_compose_config,
    generate_nginx_config,
)
from utils.file_utils import save_file
from utils.tool_handoff import build_handoff_menu


class InfraConfigView(ft.Container):
    """Nginx 与 Docker Compose 工作台视图类。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: ConfigService,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self._page: ft.Page = page
        self.config_service: ConfigService = config_service
        self.on_back: Optional[Callable] = on_back
        self.expand: bool = True
        self.padding = ft.Padding.only(
            left=PADDING_MEDIUM,
            right=PADDING_MEDIUM,
            top=PADDING_MEDIUM,
            bottom=PADDING_MEDIUM,
        )
        self._active_tab: str = "nginx"
        self._build_ui()

        # 初始化默认模板与首次离线体检
        self._generate_nginx(notify=False)
        self._generate_compose(notify=False)

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        handoff_btn = build_handoff_menu(
            self._page,
            self._get_active_config_text,
            [
                ("dev.docker_panel", "发送到 Docker 面板"),
                ("dev.remote_manager", "发送到 远程连接"),
                ("dev.docker_convert", "发送到 Docker 转换"),
                ("others.notepad", "发送到 随手记事本"),
            ],
            tooltip="将当前配置发送到其他运维工具",
        )
        header = tool_header(
            "Nginx / Compose 工作台",
            "常用配置模板生成、安全与端口冲突离线体检及路由/服务拓扑可视化",
            self._on_back_click,
            actions=[handoff_btn],
        )

        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("nginx", "Nginx 配置", ft.Icons.ROUTER_OUTLINED),
                ("compose", "Docker Compose", ft.Icons.VIEW_IN_AR_OUTLINED),
            ],
            "nginx",
            self._on_tab_change,
        )

        self.nginx_panel = self._build_nginx_tab()
        self.compose_panel = self._build_compose_tab()
        self.compose_panel.visible = False

        self.content = ft.Column(
            controls=[header, self.mode_tabs, self.nginx_panel, self.compose_panel],
            spacing=10,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def _build_nginx_tab(self) -> ft.Column:
        self.ng_template_dd = workspace_dropdown(
            label="模板",
            value="reverse_proxy",
            width=180,
            dense=True,
            options=[ft.dropdown.Option(key=k, text=v["label"]) for k, v in NGINX_TEMPLATES.items()],
        )
        self.ng_server_name = workspace_text_field(label="server_name", value="example.com", width=180, dense=True)
        self.ng_port = workspace_text_field(label="listen 端口", value="80", width=96, dense=True)
        self.ng_upstream = workspace_text_field(label="upstream / 后端", value="127.0.0.1:8000", width=190, dense=True)
        self.ng_root = workspace_text_field(label="root 目录", value="/var/www/html", width=170, dense=True)
        self.ng_gzip = workspace_switch(label="Gzip", value=True)
        self.ng_sec = workspace_switch(label="安全头", value=True)

        params_bar = workspace_panel(
            ft.Row(
                controls=[
                    self.ng_template_dd,
                    self.ng_server_name,
                    self.ng_port,
                    self.ng_upstream,
                    self.ng_root,
                    self.ng_gzip,
                    self.ng_sec,
                    ft.FilledButton("生成", icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED, on_click=lambda _: self._generate_nginx()),
                    ft.OutlinedButton("体检", icon=ft.Icons.VERIFIED_OUTLINED, on_click=lambda _: self._audit_nginx()),
                ],
                spacing=8,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=10,
        )

        self.ng_editor = workspace_text_field(
            label="nginx.conf / 站点配置",
            hint_text="粘贴或生成 Nginx 配置...",
            multiline=True,
            expand=True,
            min_lines=18,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        left = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("配置编辑", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(icon=ft.Icons.COPY_ROUNDED, icon_size=16, tooltip="复制配置", on_click=self._on_copy_nginx),
                            ft.IconButton(icon=ft.Icons.SAVE_ALT_ROUNDED, icon_size=16, tooltip="导出为 .conf 文件", on_click=self._on_export_nginx),
                            ft.IconButton(icon=ft.Icons.CLEAR_ALL_ROUNDED, icon_size=16, tooltip="清空", on_click=lambda _: self._clear_nginx()),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(content=self.ng_editor, expand=True),
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
            expand=True,
        )

        self.ng_result_col = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right = workspace_panel(self.ng_result_col, padding=12, expand=True)

        split = ResizableSplitRow(
            left=left,
            right=right,
            page=self._page,
            initial_ratio=0.52,
            min_left_px=300,
            min_right_px=300,
            expand=True,
        )
        return ft.Column(
            controls=[params_bar, split],
            spacing=10,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def _build_compose_tab(self) -> ft.Column:
        self.cp_template_dd = workspace_dropdown(
            label="模板",
            value="web_db_redis",
            width=210,
            dense=True,
            options=[ft.dropdown.Option(key=k, text=v["label"]) for k, v in COMPOSE_TEMPLATES.items()],
        )
        self.cp_project = workspace_text_field(label="项目名", value="myapp", width=150, dense=True)
        self.cp_port = workspace_text_field(label="服务端口", value="8000", width=100, dense=True)
        self.cp_image = workspace_text_field(label="基础镜像", value="python:3.12-slim", width=220, dense=True)

        params_bar = workspace_panel(
            ft.Row(
                controls=[
                    self.cp_template_dd,
                    self.cp_project,
                    self.cp_port,
                    self.cp_image,
                    ft.FilledButton("生成", icon=ft.Icons.AUTO_FIX_HIGH_OUTLINED, on_click=lambda _: self._generate_compose()),
                    ft.OutlinedButton("体检", icon=ft.Icons.VERIFIED_OUTLINED, on_click=lambda _: self._audit_compose()),
                ],
                spacing=8,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=10,
        )

        self.cp_editor = workspace_text_field(
            label="docker-compose.yml",
            hint_text="粘贴或生成 Docker Compose YAML...",
            multiline=True,
            expand=True,
            min_lines=18,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        left = workspace_panel(
            ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            ft.Text("YAML 编辑", size=13, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(icon=ft.Icons.COPY_ROUNDED, icon_size=16, tooltip="复制 YAML", on_click=self._on_copy_compose),
                            ft.IconButton(icon=ft.Icons.SAVE_ALT_ROUNDED, icon_size=16, tooltip="导出为 docker-compose.yml", on_click=self._on_export_compose),
                            ft.IconButton(icon=ft.Icons.CLEAR_ALL_ROUNDED, icon_size=16, tooltip="清空", on_click=lambda _: self._clear_compose()),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(content=self.cp_editor, expand=True),
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=10,
            expand=True,
        )

        self.cp_result_col = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        right = workspace_panel(self.cp_result_col, padding=12, expand=True)

        split = ResizableSplitRow(
            left=left,
            right=right,
            page=self._page,
            initial_ratio=0.52,
            min_left_px=300,
            min_right_px=300,
            expand=True,
        )
        return ft.Column(
            controls=[params_bar, split],
            spacing=10,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    # ------------------------------------------------------------------
    # 对外 Handoff 接口
    # ------------------------------------------------------------------

    def apply_handoff_text(self, text: str) -> None:
        """自动识别传入文本为 Nginx 或 Docker Compose 并触发离线体检。"""
        val = (text or "").strip()
        if not val:
            return
        low = val.lower()
        looks_nginx = any(tok in low for tok in ("server {", "server{", "location ", "proxy_pass ", "upstream "))
        if looks_nginx:
            self._active_tab = "nginx"
            self._set_mode_tab("nginx")
            self.nginx_panel.visible = True
            self.compose_panel.visible = False
            self.ng_editor.value = val
            self._audit_nginx(notify=False)
        else:
            self._active_tab = "compose"
            self._set_mode_tab("compose")
            self.nginx_panel.visible = False
            self.compose_panel.visible = True
            self.cp_editor.value = val
            self._audit_compose(notify=False)
        self._safe_update()

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    def _safe_update(self) -> None:
        try:
            from utils.lifecycle import is_control_mounted
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _show_snack(self, message: str) -> None:
        try:
            self._page.show_dialog(ft.SnackBar(ft.Text(message), duration=2000))
        except Exception:
            pass

    def _get_active_config_text(self) -> str:
        return (self.ng_editor.value if self._active_tab == "nginx" else self.cp_editor.value) or ""

    def _on_back_click(self, _e: ft.ControlEvent) -> None:
        if callable(self.on_back):
            self.on_back()

    def _on_tab_change(self, key: str) -> None:
        self._active_tab = key
        self.nginx_panel.visible = key == "nginx"
        self.compose_panel.visible = key == "compose"
        self._safe_update()

    def _score_tone(self, score: int, valid: bool) -> str:
        if not valid or score < 60:
            return "error"
        if score < 85:
            return "warn"
        return "success"

    def _build_score_card(
        self,
        *,
        score: int,
        valid: bool,
        issues: list[dict[str, Any]],
        extra_label: str,
    ) -> ft.Container:
        tone = self._score_tone(score, valid)
        n_err = sum(1 for i in issues if i.get("severity") == "error")
        n_warn = sum(1 for i in issues if i.get("severity") == "warn")
        n_info = sum(1 for i in issues if i.get("severity") == "info")
        score_color = ft.Colors.GREEN if tone == "success" else (ft.Colors.AMBER if tone == "warn" else ft.Colors.ERROR)
        return SurfaceContainer(
            surface_role="input",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Row(
                controls=[
                    ft.Container(
                        width=54,
                        height=54,
                        border_radius=27,
                        bgcolor=ft.Colors.with_opacity(0.14, score_color),
                        border=ft.Border.all(2, score_color),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Text(str(score), size=19, weight=ft.FontWeight.W_700, color=score_color),
                    ),
                    ft.Column(
                        controls=[
                            ft.Row(
                                controls=[
                                    status_pill("校验通过" if valid else "存在错误", tone="success" if valid else "error"),
                                    status_pill(extra_label, tone="info"),
                                ],
                                spacing=6,
                                wrap=True,
                            ),
                            ft.Row(
                                controls=[
                                    status_pill(f"{n_err} 错误", tone="error" if n_err else "neutral"),
                                    status_pill(f"{n_warn} 警告", tone="warn" if n_warn else "neutral"),
                                    status_pill(f"{n_info} 建议", tone="info" if n_info else "neutral"),
                                ],
                                spacing=6,
                                wrap=True,
                            ),
                        ],
                        spacing=6,
                        expand=True,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _build_issue_card(self, issue: dict[str, Any], *, loc_prefix: str) -> ft.Container:
        sev = str(issue.get("severity") or "info")
        sev_label = {"error": "错误", "warn": "警告", "info": "建议"}.get(sev, sev)
        tone = "error" if sev == "error" else ("warn" if sev == "warn" else "info")
        loc_val = issue.get("line") if loc_prefix == "行" else issue.get("service")
        loc_text = f"{loc_prefix} {loc_val}" if loc_val else ""
        hint = str(issue.get("hint") or "")
        return SurfaceContainer(
            surface_role="input",
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[
                            status_pill(sev_label, tone=tone),
                            *([status_pill(loc_text, tone="neutral")] if loc_text else []),
                            ft.Text(
                                str(issue.get("message") or ""),
                                size=12,
                                weight=ft.FontWeight.W_500,
                                expand=True,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    *(
                        [ft.Text(f"建议：{hint}", size=11, color=ft.Colors.ON_SURFACE_VARIANT)]
                        if hint
                        else []
                    ),
                ],
                spacing=4,
                tight=True,
            ),
        )

    # ------------------------------------------------------------------
    # Nginx 逻辑
    # ------------------------------------------------------------------

    def _generate_nginx(self, *, notify: bool = True) -> None:
        tpl = str(self.ng_template_dd.value or "reverse_proxy")
        try:
            port = int((self.ng_port.value or "80").strip())
        except ValueError:
            port = 80
        try:
            cfg = generate_nginx_config(
                tpl,
                server_name=(self.ng_server_name.value or "example.com").strip(),
                listen_port=port,
                upstream=(self.ng_upstream.value or "127.0.0.1:8000").strip(),
                root=(self.ng_root.value or "/var/www/html").strip(),
                enable_gzip=bool(self.ng_gzip.value),
                enable_security_headers=bool(self.ng_sec.value),
            )
            self.ng_editor.value = cfg
            self._audit_nginx(notify=False)
            if notify:
                self._show_snack(f"已生成 Nginx {NGINX_TEMPLATES[tpl]['label']} 模板")
        except Exception as ex:
            self._show_snack(f"生成失败：{ex}")
        self._safe_update()

    def _audit_nginx(self, *, notify: bool = True) -> None:
        res = audit_nginx_config(self.ng_editor.value or "")
        routes = list(res.get("routes") or [])
        upstreams = list(res.get("upstreams") or [])
        issues = list(res.get("issues") or [])

        controls: list[ft.Control] = [
            self._build_score_card(
                score=int(res.get("score") or 0),
                valid=bool(res.get("valid")),
                issues=issues,
                extra_label=f"{len(routes)} 条路由",
            )
        ]

        controls.append(ft.Text("路由拓扑", size=13, weight=ft.FontWeight.W_600))
        if not routes and not upstreams:
            controls.append(ft.Text("未解析到 server / location 路由块", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        else:
            for r in routes:
                tls_badge = status_pill("TLS", tone="success") if r.get("tls") else status_pill("HTTP", tone="neutral")
                controls.append(
                    SurfaceContainer(
                        surface_role="input",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        content=ft.Row(
                            controls=[
                                tls_badge,
                                ft.Text(
                                    f":{r.get('listen')} · {r.get('server_name')}",
                                    size=11.5,
                                    font_family=MONO_FONT_FAMILY,
                                    color=ft.Colors.ON_SURFACE_VARIANT,
                                ),
                                ft.Icon(ft.Icons.ARROW_FORWARD_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                status_pill(str(r.get("location") or "/"), tone="info"),
                                ft.Icon(ft.Icons.ARROW_FORWARD_ROUNDED, size=14, color=ft.Colors.PRIMARY),
                                ft.Text(
                                    str(r.get("target") or "-"),
                                    size=11.5,
                                    font_family=MONO_FONT_FAMILY,
                                    weight=ft.FontWeight.W_600,
                                ),
                            ],
                            spacing=6,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            for up in upstreams:
                srvs = ", ".join(up.get("servers") or []) or "(无节点)"
                controls.append(
                    SurfaceContainer(
                        surface_role="input",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        content=ft.Row(
                            controls=[
                                status_pill(f"upstream {up.get('name')}", tone="info"),
                                ft.Text(srvs, size=11.5, font_family=MONO_FONT_FAMILY, expand=True),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        controls.append(ft.Text(f"体检结果 ({len(issues)})", size=13, weight=ft.FontWeight.W_600))
        if not issues:
            controls.append(
                SurfaceContainer(
                    surface_role="input",
                    bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.GREEN),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.GREEN)),
                    border_radius=8,
                    padding=10,
                    content=ft.Text("未发现语法或安全隐患，配置符合生产最佳实践。", size=12, color=ft.Colors.GREEN),
                )
            )
        else:
            controls.extend(self._build_issue_card(it, loc_prefix="行") for it in issues)

        self.ng_result_col.controls = controls
        if notify:
            self._show_snack(f"Nginx 体检完成：{res.get('score')} 分")
        self._safe_update()

    def _clear_nginx(self) -> None:
        self.ng_editor.value = ""
        self._audit_nginx(notify=False)

    async def _on_copy_nginx(self, _e: ft.ControlEvent) -> None:
        txt = self.ng_editor.value or ""
        if not txt:
            return
        await ft.Clipboard().set(txt)
        self._show_snack("已复制 Nginx 配置")

    async def _on_export_nginx(self, _e: ft.ControlEvent) -> None:
        txt = self.ng_editor.value or ""
        if not txt.strip():
            self._show_snack("当前配置为空")
            return
        path = await save_file(
            self._page,
            dialog_title="导出 Nginx 配置",
            file_name="nginx.conf",
            allowed_extensions=["conf"],
        )
        if path:
            Path(path).write_text(txt, encoding="utf-8")
            self._show_snack(f"已导出：{Path(path).name}")

    # ------------------------------------------------------------------
    # Docker Compose 逻辑
    # ------------------------------------------------------------------

    def _generate_compose(self, *, notify: bool = True) -> None:
        tpl = str(self.cp_template_dd.value or "web_db_redis")
        try:
            port = int((self.cp_port.value or "8000").strip())
        except ValueError:
            port = 8000
        try:
            cfg = generate_compose_config(
                tpl,
                project_name=(self.cp_project.value or "myapp").strip(),
                app_port=port,
                image=(self.cp_image.value or "python:3.12-slim").strip(),
            )
            self.cp_editor.value = cfg
            self._audit_compose(notify=False)
            if notify:
                self._show_snack(f"已生成 Compose {COMPOSE_TEMPLATES[tpl]['label']} 模板")
        except Exception as ex:
            self._show_snack(f"生成失败：{ex}")
        self._safe_update()

    def _audit_compose(self, *, notify: bool = True) -> None:
        res = audit_compose_config(self.cp_editor.value or "")
        services = list(res.get("services") or [])
        issues = list(res.get("issues") or [])

        controls: list[ft.Control] = [
            self._build_score_card(
                score=int(res.get("score") or 0),
                valid=bool(res.get("valid")),
                issues=issues,
                extra_label=f"{len(services)} 个服务",
            )
        ]

        controls.append(ft.Text("服务拓扑", size=13, weight=ft.FontWeight.W_600))
        if not services:
            controls.append(ft.Text("未解析到 services 定义", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        else:
            for svc in services:
                meta_chips: list[ft.Control] = [
                    status_pill(str(svc.get("image") or "(build)"), tone="neutral"),
                    status_pill(f"restart: {svc.get('restart') or '-'}", tone="info"),
                ]
                for port_s in svc.get("ports") or []:
                    meta_chips.append(status_pill(f"端口 {port_s}", tone="success"))
                detail_lines: list[ft.Control] = []
                if svc.get("depends_on"):
                    detail_lines.append(
                        ft.Text(
                            f"依赖 -> {', '.join(svc['depends_on'])}",
                            size=11.5,
                            color=ft.Colors.PRIMARY,
                        )
                    )
                if svc.get("volumes"):
                    detail_lines.append(
                        ft.Text(
                            f"挂载: {', '.join(svc['volumes'])}",
                            size=11,
                            font_family=MONO_FONT_FAMILY,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        )
                    )
                if svc.get("networks"):
                    detail_lines.append(
                        ft.Text(
                            f"网络: {', '.join(svc['networks'])}",
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        )
                    )
                controls.append(
                    SurfaceContainer(
                        surface_role="input",
                        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                        content=ft.Column(
                            controls=[
                                ft.Row(
                                    controls=[
                                        ft.Icon(ft.Icons.VIEW_IN_AR_OUTLINED, size=15, color=ft.Colors.PRIMARY),
                                        ft.Text(str(svc.get("name") or ""), size=12.5, weight=ft.FontWeight.W_600),
                                    ],
                                    spacing=6,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.Row(controls=meta_chips, spacing=6, wrap=True),
                                *detail_lines,
                            ],
                            spacing=4,
                            tight=True,
                        ),
                    )
                )

        controls.append(ft.Text(f"体检结果 ({len(issues)})", size=13, weight=ft.FontWeight.W_600))
        if not issues:
            controls.append(
                SurfaceContainer(
                    surface_role="input",
                    bgcolor=ft.Colors.with_opacity(0.10, ft.Colors.GREEN),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, ft.Colors.GREEN)),
                    border_radius=8,
                    padding=10,
                    content=ft.Text("未发现端口冲突、高危权限或明显安全隐患。", size=12, color=ft.Colors.GREEN),
                )
            )
        else:
            controls.extend(self._build_issue_card(it, loc_prefix="服务") for it in issues)

        self.cp_result_col.controls = controls
        if notify:
            self._show_snack(f"Compose 体检完成：{res.get('score')} 分")
        self._safe_update()

    def _clear_compose(self) -> None:
        self.cp_editor.value = ""
        self._audit_compose(notify=False)

    async def _on_copy_compose(self, _e: ft.ControlEvent) -> None:
        txt = self.cp_editor.value or ""
        if not txt:
            return
        await ft.Clipboard().set(txt)
        self._show_snack("已复制 Docker Compose YAML")

    async def _on_export_compose(self, _e: ft.ControlEvent) -> None:
        txt = self.cp_editor.value or ""
        if not txt.strip():
            self._show_snack("当前配置为空")
            return
        path = await save_file(
            self._page,
            dialog_title="导出 Docker Compose 配置",
            file_name="docker-compose.yml",
            allowed_extensions=["yml", "yaml"],
        )
        if path:
            Path(path).write_text(txt, encoding="utf-8")
            self._show_snack(f"已导出：{Path(path).name}")
