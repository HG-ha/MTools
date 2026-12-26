# -*- coding: utf-8 -*-
"""MCP 调试台视图（支持 Streamable HTTP / Stdio / SSE 协议探测、Schema 动态表单与执行追踪）。"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_switch,
    ResizableSplitColumn,
    ResizableSplitRow,
    StructuredResultPanel,
    empty_state_box,
    kv_row,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM, PADDING_SMALL
from services.config_service import ConfigService
from services.mcp_inspector_service import McpInspectorService
from utils.lifecycle import close_dialog


class McpInspectorView(ft.Container):
    """可视化 MCP 客户端调试台视图。"""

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
        self.config_service = config_service
        self.on_back = on_back
        self.service = McpInspectorService(config_service=config_service)

        self._active_tab = "tools"
        self._param_mode = "form"  # "form" | "json"
        self._tools: list[dict[str, Any]] = []
        self._resources: list[dict[str, Any]] = []
        self._prompts: list[dict[str, Any]] = []
        self._selected_kind = "tools"
        self._selected_item: Optional[dict[str, Any]] = None
        self._form_controls: dict[str, ft.Control] = {}
        self._busy = False

        self._build_ui()

    def _safe_update(self) -> None:
        try:
            if getattr(self, "_page", None) is not None and type(self._page).__name__ != "MagicMock":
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
        self.status_badge = status_pill("未连接", tone="neutral")

        self.profile_dd = workspace_dropdown(
            label="已存服务",
            width=135,
            options=self._build_profile_options(),
            on_select=self._on_profile_selected,
        )

        header = tool_header(
            "MCP 调试台",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.status_badge,
                ft.OutlinedButton(
                    content="本机 MCP",
                    icon=ft.Icons.BOLT_OUTLINED,
                    tooltip="一键填充当前 MTools 内置 Streamable HTTP MCP 地址并探测",
                    on_click=self._on_use_local_mtools_mcp,
                ),
                self.profile_dd,
                ft.IconButton(
                    icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
                    icon_size=18,
                    tooltip="保存当前连接配置",
                    on_click=self._on_open_save_dialog,
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_size=18,
                    tooltip="删除当前选中配置",
                    on_click=self._on_delete_profile,
                ),
            ],
        )

        self.transport_dd = workspace_dropdown(
            label="传输协议",
            width=165,
            value="streamable_http",
            options=[
                ft.dropdown.Option("streamable_http", "Streamable HTTP"),
                ft.dropdown.Option("stdio", "Stdio 本地进程"),
                ft.dropdown.Option("sse", "SSE 流式"),
            ],
            on_select=self._on_transport_change,
        )

        self.url_input = workspace_text_field(
            label="Endpoint URL",
            hint_text="如 http://127.0.0.1:8765/mcp（按回车即连接探测）",
            expand=True,
            on_submit=self._on_connect_click,
        )
        self.headers_input = workspace_text_field(
            label="请求头 (可选)",
            hint_text="Authorization=Bearer xxx 或 JSON",
            width=210,
            on_submit=self._on_connect_click,
        )

        self.cmd_input = workspace_text_field(
            label="启动命令与参数",
            hint_text="如 uvx mcp-server-fetch 或 python my_server.py（回车连接）",
            expand=True,
            visible=False,
            on_submit=self._on_connect_click,
        )
        self.env_input = workspace_text_field(
            label="环境变量 (可选)",
            hint_text="API_KEY=xxx 或 JSON",
            width=210,
            visible=False,
            on_submit=self._on_connect_click,
        )

        self.connect_btn = ft.Button(
            content="探测",
            icon=ft.Icons.RADAR,
            on_click=self._on_connect_click,
        )

        conn_bar = ft.Row(
            controls=[
                self.transport_dd,
                self.url_input,
                self.headers_input,
                self.cmd_input,
                self.env_input,
                self.connect_btn,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # ── 左栏：能力目录（Tools / Resources / Prompts）──
        self.cap_tabs, self._set_cap_tab = segmented_tabs(
            [
                ("tools", "Tools (0)", ft.Icons.CONSTRUCTION_OUTLINED),
                ("resources", "Resources (0)", ft.Icons.FOLDER_SPECIAL_OUTLINED),
                ("prompts", "Prompts (0)", ft.Icons.CHAT_BUBBLE_OUTLINE),
            ],
            "tools",
            self._on_switch_cap_tab,
        )
        self.filter_input = workspace_text_field(
            hint_text="筛选名称或描述...",
            prefix_icon=ft.Icons.SEARCH,
            on_change=lambda _: self._render_item_list(),
        )
        self.items_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.HUB_OUTLINED,
                    "尚未连接 MCP 服务",
                    "输入 HTTP Endpoint 或 Stdio 启动命令后点击「探测」，或点击右上角「本机 MCP」",
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        left_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row([self.cap_tabs], scroll=ft.ScrollMode.AUTO),
                    self.filter_input,
                    self.items_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右上栏：Schema 动态参数表单 / Raw JSON 调用器 ──
        self.target_title = ft.Text(
            "未选择调用目标",
            size=14,
            weight=ft.FontWeight.W_600,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.target_desc = ft.Text(
            "从左侧列表选择任意 Tool / Resource / Prompt 后将自动生成参数表单",
            size=11,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.mode_tabs, self._set_mode_tab = segmented_tabs(
            [
                ("form", "表单", None),
                ("json", "JSON", None),
            ],
            "form",
            self._on_switch_param_mode,
        )
        self.invoke_btn = ft.Button(
            content="调用",
            icon=ft.Icons.PLAY_ARROW,
            disabled=True,
            on_click=self._on_invoke_click,
        )
        self.copy_rpc_btn = ft.IconButton(
            icon=ft.Icons.CODE,
            tooltip="复制 JSON-RPC 请求载荷",
            on_click=self._on_copy_jsonrpc_request,
        )

        self.form_scroll_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.TOUCH_APP_OUTLINED,
                    "请选择左侧条目",
                    "支持根据 JSON Schema 自动生成开关、枚举下拉框、数值与对象输入框",
                    expand=True,
                )
            ],
            spacing=10,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.raw_json_input = workspace_text_field(
            label="调用参数 JSON 对象",
            hint_text='{"key": "value"}',
            multiline=True,
            expand=True,
            visible=False,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )

        invoker_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.target_title,
                            ft.Container(expand=True),
                            self.mode_tabs,
                            self.copy_rpc_btn,
                            self.invoke_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.target_desc,
                    ft.Container(height=2),
                    self.form_scroll_col,
                    self.raw_json_input,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 右下栏：调用响应与协议追踪 ──
        self.result_panel = StructuredResultPanel(
            "响应结果与协议追踪",
            empty_icon=ft.Icons.TERMINAL_OUTLINED,
            empty_title="等待执行调用",
            empty_hint="点击上方「执行调用」后在此展示返回文本、结构化内容与耗时",
            expand=True,
        )

        right_split = ResizableSplitColumn(
            top=invoker_panel,
            bottom=self.result_panel,
            initial_ratio=0.52,
            min_top_px=150,
            min_bottom_px=130,
            expand=True,
        )

        workspace = ResizableSplitRow(
            left=left_pane,
            right=right_split,
            initial_ratio=0.36,
            min_left_px=220,
            min_right_px=300,
            expand=True,
        )

        self.content = ft.Column(
            controls=[
                header,
                ft.Divider(height=1),
                ft.Container(height=4),
                conn_bar,
                ft.Container(height=6),
                workspace,
            ],
            spacing=0,
            expand=True,
        )

    # ── 配置与交互逻辑 ──

    def _build_profile_options(self) -> list[ft.dropdown.Option]:
        return [
            ft.dropdown.Option(p["id"], p["name"])
            for p in self.service.list_profiles()
        ]

    def _current_config(self) -> dict[str, Any]:
        return {
            "transport": self.transport_dd.value or "streamable_http",
            "url": (self.url_input.value or "").strip(),
            "headers_text": (self.headers_input.value or "").strip(),
            "command_line": (self.cmd_input.value or "").strip(),
            "env_text": (self.env_input.value or "").strip(),
        }

    def _on_transport_change(self, e=None) -> None:
        is_stdio = (self.transport_dd.value == "stdio")
        self.url_input.visible = not is_stdio
        self.headers_input.visible = not is_stdio
        self.cmd_input.visible = is_stdio
        self.env_input.visible = is_stdio
        self._safe_update()

    def _on_use_local_mtools_mcp(self, e=None) -> None:
        port = 8765
        if self.config_service is not None:
            try:
                port = int(self.config_service.get_Config_Value("mcp_port", 8765) if hasattr(self.config_service, "get_Config_Value") else self.config_service.get_config_value("mcp_port", 8765))
            except Exception:
                port = 8765
        self.transport_dd.value = "streamable_http"
        self.url_input.value = f"http://127.0.0.1:{port}/mcp"
        self._on_transport_change()
        self._on_connect_click()

    def _on_profile_selected(self, e=None) -> None:
        pid = self.profile_dd.value
        if not pid:
            return
        for p in self.service.list_profiles():
            if p.get("id") == pid:
                self.transport_dd.value = p.get("transport") or "streamable_http"
                self.url_input.value = p.get("url") or ""
                self.headers_input.value = p.get("headers_text") or ""
                self.cmd_input.value = p.get("command_line") or ""
                self.env_input.value = p.get("env_text") or ""
                self._on_transport_change()
                self._on_connect_click()
                break

    def _on_open_save_dialog(self, e=None) -> None:
        cfg = self._current_config()
        default_name = cfg["url"] or cfg["command_line"] or "本地 MCP 服务"
        name_tf = workspace_text_field(label="配置名称", value=default_name[:36], autofocus=True)

        def _do_save(_e=None) -> None:
            saved = self.service.save_profile({"name": name_tf.value or "MCP 服务", **cfg})
            self.profile_dd.options = self._build_profile_options()
            self.profile_dd.value = saved["id"]
            close_dialog(self._page)
            self._show_snack(f"已保存配置：{saved['name']}")
            self._safe_update()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("保存 MCP 服务配置"),
            content=ft.Container(content=name_tf, width=360),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page)),
                ft.Button("保存", on_click=_do_save),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_delete_profile(self, e=None) -> None:
        pid = self.profile_dd.value
        if not pid:
            self._show_snack("请先选择一个已存服务", error=True)
            return
        if self.service.delete_profile(pid):
            self.profile_dd.value = None
            self.profile_dd.options = self._build_profile_options()
            self._show_snack("已删除保存的 MCP 配置")
            self._safe_update()

    def _on_connect_click(self, e=None) -> None:
        if self._busy:
            return
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._connect_and_inspect_async)

    async def _connect_and_inspect_async(self) -> None:
        self._busy = True
        self.connect_btn.disabled = True
        self.status_badge = self._replace_status("探测中...", "info")
        self._safe_update()
        try:
            res = await self.service.inspect_server_async(self._current_config())
            self._tools = res.get("tools") or []
            self._resources = res.get("resources") or []
            self._prompts = res.get("prompts") or []

            self._replace_status(
                f"已就绪 · {len(self._tools)} Tools",
                "success",
            )
            self._update_tab_counts()
            self._render_item_list()
            if self._tools:
                self._select_item("tools", self._tools[0])
            elif self._resources:
                self._on_switch_cap_tab("resources")
                self._select_item("resources", self._resources[0])
            elif self._prompts:
                self._on_switch_cap_tab("prompts")
                self._select_item("prompts", self._prompts[0])
        except Exception as exc:
            self._replace_status("连接失败", "error")
            self.result_panel.set_message(
                f"MCP 连接探测失败：{exc}\n"
                "提示：若使用「本机 MCP」，请先在 MTools 设置或侧栏确认内置 MCP Server 已开启。",
                tone="error",
            )
        finally:
            self._busy = False
            self.connect_btn.disabled = False
            self._safe_update()

    def _replace_status(self, text: str, tone: str) -> ft.Container:
        new_pill = status_pill(text, tone=tone)
        self.status_badge.bgcolor = new_pill.bgcolor
        self.status_badge.content = new_pill.content
        return self.status_badge

    def _update_tab_counts(self) -> None:
        row = self.cap_tabs.content
        labels = [
            f"Tools ({len(self._tools)})",
            f"Resources ({len(self._resources)})",
            f"Prompts ({len(self._prompts)})",
        ]
        for idx, ctrl in enumerate(row.controls):
            if idx < len(labels) and isinstance(ctrl, ft.Container) and isinstance(ctrl.content, ft.Row):
                for sub in ctrl.content.controls:
                    if isinstance(sub, ft.Text):
                        sub.value = labels[idx]

    def _on_switch_cap_tab(self, key: str) -> None:
        self._active_tab = key
        self._set_cap_tab(key)
        self._render_item_list()
        self._safe_update()

    def _on_switch_param_mode(self, key: str) -> None:
        self._param_mode = key
        if key == "json" and self._selected_item and self._selected_kind == "tools":
            try:
                cur_args = self._collect_arguments()
                self.raw_json_input.value = json.dumps(cur_args, ensure_ascii=False, indent=2)
            except Exception:
                pass
        self.form_scroll_col.visible = (key == "form")
        self.raw_json_input.visible = (key == "json")
        self._safe_update()

    def _render_item_list(self) -> None:
        kw = (self.filter_input.value or "").strip().lower()
        source = (
            self._tools
            if self._active_tab == "tools"
            else (self._resources if self._active_tab == "resources" else self._prompts)
        )
        filtered = [
            it
            for it in source
            if not kw
            or kw in str(it.get("name") or it.get("uri") or "").lower()
            or kw in str(it.get("description") or "").lower()
        ]
        if not filtered:
            self.items_col.scroll = None
            self.items_col.controls = [
                empty_state_box(
                    ft.Icons.INBOX_OUTLINED,
                    "当前分类暂无条目" if not kw else "无匹配结果",
                    "可切换上方分类标签或清空搜索关键词",
                    expand=True,
                )
            ]
            return

        self.items_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        sel_id = self._item_key(self._selected_kind, self._selected_item) if self._selected_item else None

        for item in filtered:
            ik = self._item_key(self._active_tab, item)
            is_sel = (ik == sel_id)
            title = str(item.get("name") or item.get("uri") or "")
            desc = str(item.get("description") or item.get("mimeType") or "无描述")
            badge_txt = ""
            if self._active_tab == "tools":
                fields = item.get("form_fields") or []
                req_cnt = sum(1 for f in fields if f.get("required"))
                badge_txt = f"{len(fields)}参" + (f"·{req_cnt}必填" if req_cnt else "")
            elif self._active_tab == "prompts":
                badge_txt = f"{len(item.get('arguments') or [])}参"

            cards.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(
                                        title,
                                        size=13,
                                        weight=ft.FontWeight.W_600 if is_sel else ft.FontWeight.W_500,
                                        font_family=MONO_FONT_FAMILY,
                                        expand=True,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    *([status_pill(badge_txt, tone="info" if is_sel else "neutral")] if badge_txt else []),
                                ],
                                spacing=6,
                            ),
                            ft.Text(
                                desc,
                                size=11,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                    border_radius=8,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_sel else ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(
                        1,
                        ft.Colors.PRIMARY if is_sel else ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE),
                    ),
                    ink=True,
                    on_click=lambda _, kind=self._active_tab, it=item: self._select_item(kind, it),
                )
            )
        self.items_col.controls = cards

    @staticmethod
    def _item_key(kind: str, item: Optional[dict[str, Any]]) -> str:
        if not item:
            return ""
        return f"{kind}:{item.get('name') or item.get('uri') or ''}"

    def _select_item(self, kind: str, item: dict[str, Any]) -> None:
        self._selected_kind = kind
        self._selected_item = item
        self._form_controls.clear()
        self.invoke_btn.disabled = False

        if kind == "tools":
            self.target_title.value = f"Tool · {item.get('name')}"
            self.target_desc.value = item.get("description") or "无描述"
            fields = item.get("form_fields") or []
            default_obj: dict[str, Any] = {}
            controls: list[ft.Control] = []
            for f in fields:
                fname = f["name"]
                ftype = f.get("type", "string")
                req = f.get("required", False)
                label_txt = f"{fname}{' *' if req else ''} ({ftype})"
                hint = f.get("description") or ""
                dval = f.get("default")
                if dval is not None:
                    default_obj[fname] = dval

                if f.get("enum"):
                    ctrl = workspace_dropdown(
                        label=label_txt,
                        value=str(dval) if dval is not None else None,
                        options=[ft.dropdown.Option(v, v) for v in f["enum"]],
                    )
                elif ftype == "boolean":
                    sw = workspace_switch(value=bool(dval) if dval is not None else False)
                    ctrl = ft.Container(
                        content=ft.Row(
                            [
                                sw,
                                ft.Column(
                                    [
                                        ft.Text(label_txt, size=13, weight=ft.FontWeight.W_500),
                                        *([ft.Text(hint, size=11, color=ft.Colors.ON_SURFACE_VARIANT)] if hint else []),
                                    ],
                                    spacing=1,
                                    expand=True,
                                ),
                            ],
                            spacing=8,
                        ),
                        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    )
                    self._form_controls[fname] = sw
                    controls.append(ctrl)
                    continue
                elif ftype in ("object", "array"):
                    init_json = json.dumps(dval, ensure_ascii=False) if dval is not None else ""
                    ctrl = workspace_text_field(
                        label=label_txt,
                        hint_text=hint or ('{"key": "val"}' if ftype == "object" else '["item"]'),
                        value=init_json,
                        multiline=True,
                        min_lines=2,
                        max_lines=4,
                        fit_parent_size=False,
                        text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
                    )
                else:
                    ctrl = workspace_text_field(
                        label=label_txt,
                        hint_text=hint,
                        value="" if dval is None else str(dval),
                        on_submit=self._on_invoke_click,
                    )
                self._form_controls[fname] = ctrl
                controls.append(ctrl)

            self.raw_json_input.value = json.dumps(default_obj, ensure_ascii=False, indent=2)
            if controls:
                self.form_scroll_col.scroll = ft.ScrollMode.AUTO
                self.form_scroll_col.controls = [ft.Container(height=4), *controls]
            else:
                self.form_scroll_col.scroll = None
                self.form_scroll_col.controls = [
                    empty_state_box(
                        ft.Icons.CHECK_CIRCLE_OUTLINE,
                        "该 Tool 无需输入参数",
                        "直接点击右上角「执行调用」即可运行",
                        expand=True,
                    )
                ]
        elif kind == "resources":
            uri = str(item.get("uri") or "")
            self.target_title.value = f"Resource · {item.get('name') or uri}"
            self.target_desc.value = f"URI: {uri}  |  {item.get('description') or item.get('mimeType') or ''}"
            self.form_scroll_col.scroll = None
            self.form_scroll_col.controls = [
                kv_row("Resource URI", uri, label_width=105, on_copy=lambda _, u=uri: self._page.run_task(self._copy_text, u)),
                kv_row("MIME 类型", str(item.get("mimeType") or "text/plain"), label_width=105),
            ]
            self.raw_json_input.value = json.dumps({"uri": uri}, ensure_ascii=False, indent=2)
        else:
            pname = str(item.get("name") or "")
            self.target_title.value = f"Prompt · {pname}"
            self.target_desc.value = item.get("description") or "无描述"
            pargs = item.get("arguments") or []
            controls = []
            for pa in pargs:
                if isinstance(pa, dict) and pa.get("name"):
                    aname = str(pa["name"])
                    tf = workspace_text_field(
                        label=f"{aname}{' *' if pa.get('required') else ''}",
                        hint_text=str(pa.get("description") or ""),
                        on_submit=self._on_invoke_click,
                    )
                    self._form_controls[aname] = tf
                    controls.append(tf)
            self.raw_json_input.value = "{}"
            if controls:
                self.form_scroll_col.scroll = ft.ScrollMode.AUTO
                self.form_scroll_col.controls = [ft.Container(height=4), *controls]
            else:
                self.form_scroll_col.scroll = None
                self.form_scroll_col.controls = [
                    empty_state_box(ft.Icons.CHAT_OUTLINED, "该 Prompt 无模板参数", "点击「执行调用」获取渲染后的消息模板", expand=True)
                ]

        self._render_item_list()
        self._safe_update()

    def _collect_arguments(self) -> dict[str, Any]:
        if not self._selected_item:
            return {}
        if self._param_mode == "json":
            raw = (self.raw_json_input.value or "").strip()
            if not raw:
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("JSON 参数必须是对象 {...}")
            return parsed

        raw_map: dict[str, Any] = {}
        for k, ctrl in self._form_controls.items():
            raw_map[k] = getattr(ctrl, "value", None)
        if self._selected_kind == "tools":
            return self.service.coerce_form_values(self._selected_item.get("form_fields") or [], raw_map)
        return {k: str(v) for k, v in raw_map.items() if v is not None and str(v) != ""}

    def _on_copy_jsonrpc_request(self, e=None) -> None:
        if not self._selected_item:
            return
        try:
            if self._selected_kind == "tools":
                payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": self._selected_item["name"], "arguments": self._collect_arguments()},
                }
            elif self._selected_kind == "resources":
                payload = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": self._selected_item["uri"]}}
            else:
                payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "prompts/get",
                    "params": {"name": self._selected_item["name"], "arguments": self._collect_arguments()},
                }
            self._page.run_task(self._copy_text, json.dumps(payload, ensure_ascii=False, indent=2))
        except Exception as exc:
            self._show_snack(f"构造请求失败：{exc}", error=True)

    def _on_invoke_click(self, e=None) -> None:
        if self._busy or not self._selected_item:
            return
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._invoke_async)

    async def _invoke_async(self) -> None:
        if not self._selected_item:
            return
        self._busy = True
        self.invoke_btn.disabled = True
        self._safe_update()
        try:
            cfg = self._current_config()
            if self._selected_kind == "tools":
                args = self._collect_arguments()
                res = await self.service.call_tool_async(cfg, self._selected_item["name"], args)
            elif self._selected_kind == "resources":
                res = await self.service.read_resource_async(cfg, str(self._selected_item["uri"]))
            else:
                args = self._collect_arguments()
                res = await self.service.get_prompt_async(cfg, self._selected_item["name"], args)

            ok = bool(res.get("ok", True))
            elapsed = res.get("elapsed_ms", 0)
            body_txt = str(res.get("text") or "").strip()
            # 自动美化 JSON 文本输出
            if body_txt.startswith(("{", "[")):
                try:
                    body_txt = json.dumps(json.loads(body_txt), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            raw_full = json.dumps(res, ensure_ascii=False, indent=2)

            top_bar = ft.Row(
                [
                    status_pill("调用成功" if ok else "工具返回错误", tone="success" if ok else "error"),
                    status_pill(f"耗时 {elapsed} ms", tone="info"),
                    ft.Container(expand=True),
                    ft.TextButton(
                        content="复制结果",
                        icon=ft.Icons.COPY,
                        on_click=lambda _, t=(body_txt or raw_full): self._page.run_task(self._copy_text, t),
                    ),
                    ft.TextButton(
                        content="复制报文",
                        icon=ft.Icons.DATA_OBJECT,
                        on_click=lambda _, t=raw_full: self._page.run_task(self._copy_text, t),
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            code_box = ft.Container(
                content=ft.Text(
                    body_txt or raw_full,
                    size=12,
                    font_family=MONO_FONT_FAMILY,
                    selectable=True,
                ),
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.ON_SURFACE),
                border_radius=8,
                padding=10,
            )
            self.result_panel.set_sections([top_bar, code_box], raw_text=raw_full, subtitle=f"{elapsed} ms")
        except Exception as exc:
            self.result_panel.set_message(f"调用失败：{exc}", tone="error")
        finally:
            self._busy = False
            self.invoke_btn.disabled = False
            self._safe_update()

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self.on_back = None
        self.content = None
        gc.collect()
