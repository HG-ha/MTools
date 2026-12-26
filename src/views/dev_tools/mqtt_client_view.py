# -*- coding: utf-8 -*-
"""MQTT 3.1.1 实时调试客户端视图（零新增依赖，支持加密 Broker 档案、通配符多主题订阅、QoS 0/1 发布、定时循环模拟器与消息一键重发）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    workspace_dialog,
    workspace_switch,
    ResizableSplitColumn,
    ResizableSplitRow,
    empty_state_box,
    status_pill,
    tool_header,
    workspace_dropdown,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.mqtt_client_service import MqttClientService, MqttLiveSession


class MqttClientView(ft.Container):
    """物联网与消息总线 MQTT 实时双向调试工作台。"""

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
        self.service = MqttClientService(config_service=config_service)
        self.session = MqttLiveSession(on_event=self._on_mqtt_event)

        self._disposed = False
        self._topic_filter = ""
        self._periodic_pub = False

        self._build_ui()
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._periodic_pub_loop)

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
                    duration=2000,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str) -> None:
        if value:
            await ft.Clipboard().set(value)
            self._show_snack("已复制到剪贴板")

    def _build_ui(self) -> None:
        self.conn_pill = status_pill("未连接", tone="neutral")
        self.profile_dd = workspace_dropdown(
            label="Broker 档案",
            width=155,
            options=self._build_profile_options(),
            on_select=self._on_select_profile,
        )

        header = tool_header(
            "MQTT 客户端",
            "",
            lambda _: self._on_back_click(),
            actions=[
                self.conn_pill,
                self.profile_dd,
                ft.IconButton(
                    icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
                    tooltip="加密保存当前 Broker 连接档案",
                    on_click=self._on_open_save_dialog,
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    tooltip="删除当前选中档案",
                    on_click=self._on_delete_profile,
                ),
            ],
        )

        # ── Broker 连接配置栏 ──
        self.scheme_dd = workspace_dropdown(
            label="协议",
            width=114,
            value="mqtt",
            options=[
                ft.dropdown.Option("mqtt", "mqtt://"),
                ft.dropdown.Option("mqtts", "mqtts://"),
            ],
            on_select=self._on_scheme_change,
        )
        self.host_input = workspace_text_field(
            label="Broker 主机",
            hint_text="127.0.0.1 或 broker.emqx.io",
            expand=True,
            on_submit=self._on_toggle_connect,
        )
        self.port_input = workspace_text_field(
            label="端口",
            value="1883",
            width=86,
            on_submit=self._on_toggle_connect,
        )
        self.user_input = workspace_text_field(
            label="用户名",
            hint_text="可选",
            width=126,
            on_submit=self._on_toggle_connect,
        )
        self.pwd_input = workspace_text_field(
            label="密码",
            hint_text="可选",
            password=True,
            can_reveal_password=True,
            width=136,
            on_submit=self._on_toggle_connect,
        )
        self.connect_btn = ft.FilledButton(
            content="连接",
            icon=ft.Icons.POWER_SETTINGS_NEW,
            on_click=self._on_toggle_connect,
        )

        conn_bar = ft.Row(
            controls=[
                self.scheme_dd,
                self.host_input,
                self.port_input,
                self.user_input,
                self.pwd_input,
                self.connect_btn,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # ── 左上栏：主题订阅管理 ──
        self.sub_topic_input = workspace_text_field(
            hint_text="订阅 Topic（如 sensors/+/temp）",
            expand=True,
            on_submit=self._on_subscribe_click,
        )
        self.sub_qos_dd = workspace_dropdown(
            width=96,
            value="0",
            options=[ft.dropdown.Option("0", "QoS 0"), ft.dropdown.Option("1", "QoS 1")],
        )
        self.sub_btn = ft.FilledTonalButton(
            content="订阅",
            icon=ft.Icons.ADD,
            on_click=self._on_subscribe_click,
        )
        self.sub_list_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.RSS_FEED,
                    "暂无订阅主题",
                    "连接后输入 Topic 即可订阅",
                    expand=True,
                )
            ],
            spacing=4,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        sub_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [self.sub_topic_input, self.sub_qos_dd, self.sub_btn],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.sub_list_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        # ── 左下栏：消息发布与定时循环模拟器 ──
        self.pub_topic_input = workspace_text_field(
            hint_text="发布 Topic（如 sensors/rack01/temp）",
            expand=True,
            on_submit=self._on_publish_click,
        )
        self.pub_qos_dd = workspace_dropdown(
            width=96,
            value="0",
            options=[ft.dropdown.Option("0", "QoS 0"), ft.dropdown.Option("1", "QoS 1")],
        )
        self.retain_switch = workspace_switch(label="Retain", value=False)
        self.periodic_switch = workspace_switch(
            label="连发 (2s)",
            value=False,
            on_change=lambda _: setattr(self, "_periodic_pub", bool(self.periodic_switch.value)),
        )
        self.pub_payload_input = workspace_text_field(
            label="消息载荷 Payload",
            hint_text='{"temp": 24.6, "status": "online"}',
            multiline=True,
            expand=True,
            text_style=ft.TextStyle(font_family=MONO_FONT_FAMILY, size=12),
        )
        self.pub_btn = ft.FilledButton(
            content="发布",
            icon=ft.Icons.SEND,
            on_click=self._on_publish_click,
        )

        pub_panel = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [self.pub_topic_input, self.pub_qos_dd, self.pub_btn],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self.retain_switch,
                            self.periodic_switch,
                            ft.Container(expand=True),
                            ft.IconButton(
                                icon=ft.Icons.AUTO_FIX_HIGH,
                                icon_size=16,
                                tooltip="格式化 JSON",
                                on_click=self._format_pub_json,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.pub_payload_input,
                ],
                spacing=6,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        left_split = ResizableSplitColumn(
            top=sub_panel,
            bottom=pub_panel,
            initial_ratio=0.43,
            min_top_px=135,
            min_bottom_px=165,
            expand=True,
        )

        # ── 右栏：实时双向消息流 ──
        self.stream_filter = workspace_text_field(
            hint_text="按 Topic 或消息内容实时过滤...",
            prefix_icon=ft.Icons.FILTER_ALT_OUTLINED,
            expand=True,
            on_change=lambda _: self._render_messages(),
        )
        self.msg_count_pill = status_pill("0 条消息", tone="info")
        self.messages_col = ft.Column(
            controls=[
                empty_state_box(
                    ft.Icons.FORUM_OUTLINED,
                    "实时消息流为空",
                    "订阅收到或发出的 MQTT 报文会在此自动滚动展示，支持一键复制与重发",
                    expand=True,
                )
            ],
            spacing=5,
            expand=True,
            auto_scroll=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        right_pane = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            self.stream_filter,
                            self.msg_count_pill,
                            ft.IconButton(
                                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                                tooltip="清空消息记录",
                                on_click=self._on_clear_messages,
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.messages_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        workspace = ResizableSplitRow(
            left=left_split,
            right=right_pane,
            initial_ratio=0.41,
            min_left_px=260,
            min_right_px=290,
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

    # ── 连接与实时事件回调 ──

    def _build_profile_options(self) -> list[ft.dropdown.Option]:
        return [ft.dropdown.Option(p["id"], p["name"]) for p in self.service.list_profiles()]

    def _set_conn_pill(self, text: str, tone: str) -> None:
        p = status_pill(text, tone=tone)
        self.conn_pill.bgcolor = p.bgcolor
        self.conn_pill.content = p.content

    def _on_scheme_change(self, e=None) -> None:
        if self.scheme_dd.value == "mqtts" and (self.port_input.value or "").strip() == "1883":
            self.port_input.value = "8883"
        elif self.scheme_dd.value == "mqtt" and (self.port_input.value or "").strip() == "8883":
            self.port_input.value = "1883"
        self._safe_update()

    def _on_select_profile(self, e=None) -> None:
        pid = self.profile_dd.value
        if not pid:
            return
        for p in self.service.list_profiles():
            if p.get("id") == pid:
                self.scheme_dd.value = p.get("scheme") or "mqtt"
                self.host_input.value = p.get("host") or ""
                self.port_input.value = str(p.get("port") or 1883)
                self.user_input.value = p.get("username") or ""
                self.pwd_input.value = p.get("password") or ""
                self._safe_update()
                break

    def _on_open_save_dialog(self, e=None) -> None:
        host = (self.host_input.value or "").strip()
        name_tf = workspace_text_field(label="档案名称", value=host or "本地 MQTT Broker", autofocus=True)

        from utils.lifecycle import close_dialog

        def _save(_e=None) -> None:
            saved = self.service.save_profile(
                {
                    "name": name_tf.value or "MQTT Broker",
                    "scheme": self.scheme_dd.value or "mqtt",
                    "host": host,
                    "port": int((self.port_input.value or "1883").strip() or 1883),
                    "username": (self.user_input.value or "").strip(),
                    "password": self.pwd_input.value or "",
                }
            )
            self.profile_dd.options = self._build_profile_options()
            self.profile_dd.value = saved["id"]
            close_dialog(self._page, save_dlg)
            self._show_snack(f"已加密保存：{saved['name']}")
            self._safe_update()

        save_dlg = workspace_dialog(
            self._page,
            title="保存 Broker 档案",
            icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
            width=380,
            content=name_tf,
            actions=[
                ft.OutlinedButton("取消", on_click=lambda _: close_dialog(self._page, save_dlg)),
                ft.FilledButton("保存", on_click=_save),
            ],
        )
        self._page.show_dialog(save_dlg)

    def _on_delete_profile(self, e=None) -> None:
        pid = self.profile_dd.value
        if not pid:
            self._show_snack("请先选择一个已保存档案", error=True)
            return
        from utils.lifecycle import close_dialog

        def _do_delete(_=None) -> None:
            close_dialog(self._page, dlg)
            if self.service.delete_profile(pid):
                self.profile_dd.value = None
                self.profile_dd.options = self._build_profile_options()
                self._show_snack("已删除该 Broker 档案")
                self._safe_update()

        dlg = workspace_dialog(
            self._page,
            title="确认删除 Broker 档案",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=380,
            content=ft.Text("确定要删除当前选中的 MQTT Broker 档案吗？", size=13),
            actions=[
                ft.OutlinedButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_delete),
            ],
        )
        self._page.show_dialog(dlg)

    def _on_toggle_connect(self, e=None) -> None:
        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(self._toggle_connect_async)

    async def _toggle_connect_async(self) -> None:
        if self.session.is_connected:
            await asyncio.to_thread(self.session.disconnect)
            self._sync_connection_ui()
            return

        host = (self.host_input.value or "").strip()
        if not host:
            self._show_snack("请输入 MQTT Broker 主机地址", error=True)
            return
        try:
            port = int((self.port_input.value or "1883").strip())
        except ValueError:
            self._show_snack("端口号必须是整数", error=True)
            return

        self.connect_btn.disabled = True
        self._set_conn_pill("连接中...", "info")
        self._safe_update()
        try:
            await asyncio.to_thread(
                self.session.connect,
                host=host,
                port=port,
                use_tls=(self.scheme_dd.value == "mqtts"),
                username=(self.user_input.value or "").strip(),
                password=self.pwd_input.value or "",
            )
            self._show_snack(f"已连接至 {self.session.endpoint}")
        except Exception as exc:
            self._show_snack(f"连接失败：{exc}", error=True)
        finally:
            self.connect_btn.disabled = False
            self._sync_connection_ui()

    def _sync_connection_ui(self) -> None:
        connected = self.session.is_connected
        if connected:
            self._set_conn_pill("已连接", "success")
            self.connect_btn.content = "断开"
            self.connect_btn.bgcolor = ft.Colors.ERROR
            self.connect_btn.color = ft.Colors.ON_ERROR
        else:
            self._set_conn_pill("未连接", "neutral")
            self.connect_btn.content = "连接"
            self.connect_btn.bgcolor = None
            self.connect_btn.color = None
            self.periodic_switch.value = False
            self._periodic_pub = False
        self._render_subscriptions(update_ui=False)
        self._safe_update()

    def _on_mqtt_event(self, event: dict[str, Any]) -> None:
        if self._disposed or type(self._page).__name__ == "MagicMock":
            return

        async def _ui_sync() -> None:
            etype = event.get("type")
            if etype in ("connected", "disconnected"):
                self._sync_connection_ui()
            elif etype in ("subscribed", "unsubscribed"):
                self._render_subscriptions()
            elif etype == "message":
                self._render_subscriptions(update_ui=False)
                self._render_messages()

        try:
            self._page.run_task(_ui_sync)
        except Exception:
            pass

    def _on_subscribe_click(self, e=None) -> None:
        topic = (self.sub_topic_input.value or "").strip()
        if not topic:
            self._show_snack("请输入要订阅的 Topic", error=True)
            return
        qos = int(self.sub_qos_dd.value or "0")

        async def _do() -> None:
            try:
                await asyncio.to_thread(self.session.subscribe, topic, qos)
                self.sub_topic_input.value = ""
                self._render_subscriptions()
            except Exception as exc:
                self._show_snack(f"订阅失败：{exc}", error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    def _on_unsubscribe(self, topic: str) -> None:
        async def _do() -> None:
            try:
                await asyncio.to_thread(self.session.unsubscribe, topic)
                if self._topic_filter == topic:
                    self._topic_filter = ""
                self._render_subscriptions(update_ui=False)
                self._render_messages()
            except Exception as exc:
                self._show_snack(f"取消订阅失败：{exc}", error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    def _on_publish_click(self, e=None) -> None:
        topic = (self.pub_topic_input.value or "").strip()
        payload = self.pub_payload_input.value or ""
        qos = int(self.pub_qos_dd.value or "0")
        retain = bool(self.retain_switch.value)
        self._publish_payload(topic, payload, qos=qos, retain=retain)

    def _publish_payload(self, topic: str, payload: str, *, qos: int = 0, retain: bool = False) -> None:
        if not topic:
            self._show_snack("请输入发布 Topic", error=True)
            return

        async def _do() -> None:
            try:
                await asyncio.to_thread(self.session.publish, topic, payload, qos=qos, retain=retain)
            except Exception as exc:
                self._show_snack(f"发布失败：{exc}", error=True)

        if type(self._page).__name__ != "MagicMock":
            self._page.run_task(_do)

    async def _periodic_pub_loop(self) -> None:
        while not self._disposed:
            await asyncio.sleep(2.0)
            if self._disposed:
                break
            if self._periodic_pub and self.session.is_connected:
                topic = (self.pub_topic_input.value or "").strip()
                if topic:
                    payload = self.pub_payload_input.value or ""
                    qos = int(self.pub_qos_dd.value or "0")
                    retain = bool(self.retain_switch.value)
                    try:
                        await asyncio.to_thread(self.session.publish, topic, payload, qos=qos, retain=retain)
                    except Exception:
                        self._periodic_pub = False
                        self.periodic_switch.value = False
                        self._safe_update()

    def _format_pub_json(self, e=None) -> None:
        raw = (self.pub_payload_input.value or "").strip()
        if not raw:
            return
        try:
            self.pub_payload_input.value = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
            self._safe_update()
        except Exception as exc:
            self._show_snack(f"JSON 格式有误：{exc}", error=True)

    def _on_clear_messages(self, e=None) -> None:
        self.session.clear_messages()
        self._render_messages()

    def _render_subscriptions(self, *, update_ui: bool = True) -> None:
        subs = self.session.get_subscriptions()
        if not subs:
            self.sub_list_col.scroll = None
            self.sub_list_col.controls = [
                empty_state_box(
                    ft.Icons.RSS_FEED,
                    "暂无订阅主题",
                    "连接 Broker 后输入 Topic（如 test/#）即可实时接收推送",
                    expand=True,
                )
            ]
            if update_ui:
                self._safe_update()
            return

        self.sub_list_col.scroll = ft.ScrollMode.AUTO
        rows: list[ft.Control] = []
        for s in subs:
            tp = s["topic"]
            is_flt = (self._topic_filter == tp)
            rows.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text(
                                tp,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                font_family=MONO_FONT_FAMILY,
                                expand=True,
                                no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            status_pill(f"QoS {s['qos']} · {s.get('count', 0)}", tone="info"),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=14,
                                tooltip="取消订阅",
                                on_click=lambda _, t=tp: self._on_unsubscribe(t),
                            ),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border_radius=6,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if is_flt else ft.Colors.SURFACE_CONTAINER_LOW,
                    ink=True,
                    tooltip="点击按该订阅主题过滤右侧消息流",
                    on_click=lambda _, t=tp: self._toggle_sub_filter(t),
                )
            )
        self.sub_list_col.controls = rows
        if update_ui:
            self._safe_update()

    def _toggle_sub_filter(self, topic_filter: str) -> None:
        self._topic_filter = "" if self._topic_filter == topic_filter else topic_filter
        self.stream_filter.value = self._topic_filter
        self._render_subscriptions(update_ui=False)
        self._render_messages()

    def _render_messages(self) -> None:
        all_msgs = self.session.get_messages()
        kw = (self.stream_filter.value or "").strip().lower()
        filtered = [
            m
            for m in all_msgs
            if not kw or kw in m["topic"].lower() or kw in m["payload"].lower()
        ]
        p = status_pill(f"{len(filtered)} / {len(all_msgs)} 条", tone="info")
        self.msg_count_pill.bgcolor = p.bgcolor
        self.msg_count_pill.content = p.content

        if not filtered:
            self.messages_col.scroll = None
            self.messages_col.controls = [
                empty_state_box(
                    ft.Icons.FORUM_OUTLINED,
                    "暂无消息" if not all_msgs else "无匹配过滤消息",
                    "订阅收到或发出的 MQTT 报文会在此自动滚动展示",
                    expand=True,
                )
            ]
            self._safe_update()
            return

        self.messages_col.scroll = ft.ScrollMode.AUTO
        cards: list[ft.Control] = []
        for m in filtered[-150:]:
            is_in = (m["direction"] == "in")
            badge = status_pill("← SUB" if is_in else "→ PUB", tone="success" if is_in else "info")
            body = m["payload"]
            if body.lstrip().startswith(("{", "[")):
                try:
                    body = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
                except Exception:
                    pass
            cards.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    badge,
                                    ft.Text(
                                        m["topic"],
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        font_family=MONO_FONT_FAMILY,
                                        expand=True,
                                        no_wrap=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Text(
                                        f"QoS {m['qos']}" + (" · Retain" if m.get("retain") else "") + f" · {m['time']}",
                                        size=11,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.REPLAY,
                                        icon_size=15,
                                        tooltip="一键重发此消息",
                                        on_click=lambda _, item=m: self._publish_payload(
                                            item["topic"], item["payload"], qos=item["qos"], retain=item["retain"]
                                        ),
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.COPY,
                                        icon_size=14,
                                        tooltip="复制消息载荷",
                                        on_click=lambda _, txt=body: self._page.run_task(self._copy_text, txt),
                                    ),
                                ],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(
                                body[:4000],
                                size=12,
                                font_family=MONO_FONT_FAMILY,
                                selectable=True,
                            ),
                        ],
                        spacing=3,
                        tight=True,
                    ),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                    border_radius=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.12, ft.Colors.ON_SURFACE)),
                )
            )
        self.messages_col.controls = cards
        self._safe_update()

    def get_keepalive_status(self) -> dict:
        connected = bool(getattr(self.session, "is_connected", False))
        return {
            "active": connected,
            "status": "running" if connected else "idle",
            "detail": "MQTT 已连接" if connected else "",
        }

    def _on_back_click(self) -> None:
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        import gc

        self._disposed = True
        self.session.disconnect()
        self.on_back = None
        self.content = None
        gc.collect()
