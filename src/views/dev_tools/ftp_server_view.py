# -*- coding: utf-8 -*-
"""本地常驻 FTP 与 TFTP (UDP) 双协议文件服务器视图（零新增依赖，退出页面后继续后台托管运行）。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import flet as ft
from constants.fonts import MONO_FONT_FAMILY

from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    status_pill,
    tool_header,
    workspace_panel,
    workspace_text_field,
)
from constants import PADDING_MEDIUM
from services.config_service import ConfigService
from services.ftp_tftp_service import FtpTftpServerHub, default_ftp_share_dir, detect_lan_ip
from utils.file_utils import get_directory_path
from utils.lifecycle import is_control_mounted


class FtpServerView(ft.Container):
    """一键托管本地目录为局域网 FTP 服务器与 TFTP (UDP 刷机/网络设备固件传输) 服务器。"""

    def __init__(
        self,
        page: ft.Page,
        config_service: Optional[ConfigService] = None,
        on_back: Optional[Callable] = None,
    ) -> None:
        super().__init__(expand=True, padding=ft.Padding.all(PADDING_MEDIUM))
        self._page = page
        self.config_service = config_service or ConfigService()
        self.on_back = on_back
        self.hub = FtpTftpServerHub.instance()
        self._disposed = False

        self._build_ui()
        if not self._is_mock_page():
            self.hub.attach_ui_listener(self._on_hub_event)
        self._sync_status_ui(update=False)

    def _is_mock_page(self) -> bool:
        return self._page is None or type(self._page).__name__ == "MagicMock"

    def _safe_update(self) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            if is_control_mounted(self):
                self.update()
        except Exception:
            pass

    def _snack(self, text: str, *, error: bool = False) -> None:
        if self._disposed or self._is_mock_page():
            return
        try:
            self._page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(text),
                    bgcolor=ft.Colors.ERROR if error else None,
                    duration=2300,
                )
            )
        except Exception:
            pass

    async def _copy_text(self, value: str, tip: str = "已复制到剪贴板") -> None:
        if value:
            await ft.Clipboard().set(value)
            self._snack(tip)

    def _on_hub_event(self) -> None:
        if self._disposed:
            return
        if self._is_mock_page():
            self._sync_status_ui(update=False)
            return

        async def _task() -> None:
            if not self._disposed:
                self._sync_status_ui(update=True)

        try:
            self._page.run_task(_task)
        except Exception:
            pass

    def _build_ui(self) -> None:
        ftp_st = self.hub.ftp.get_stats()
        tftp_st = self.hub.tftp.get_stats()
        default_share = str(default_ftp_share_dir())
        default_dir = (
            ftp_st["root_dir"]
            if ftp_st["running"]
            else (tftp_st["root_dir"] if tftp_st["running"] else str(self.config_service.get_config_value("ftp_srv_root_dir", default_share)))
        )

        self.ftp_pill = status_pill("FTP 未启动", tone="neutral")
        self.tftp_pill = status_pill("TFTP 未启动", tone="neutral")

        header = tool_header(
            "FTP / TFTP 服务器",
            "",
            lambda _: self._on_back_click(),
            actions=[
                status_pill("后台常驻托管", tone="info"),
                self.ftp_pill,
                self.tftp_pill,
            ],
        )

        # ── 共享根目录选择行 ──
        self.root_dir_tf = workspace_text_field(
            label="共享根目录（严格沙箱隔离，禁止越界访问上级路径）",
            value=default_dir,
            expand=True,
            on_change=lambda _: self._update_security_warning(),
        )
        self.lan_cb = ft.Checkbox(
            label="允许局域网访问 (0.0.0.0)",
            value=bool(
                (ftp_st["running"] and ftp_st["bind_host"] not in ("127.0.0.1", "localhost"))
                or (tftp_st["running"] and tftp_st["bind_host"] not in ("127.0.0.1", "localhost"))
            ),
            on_change=lambda _: self._update_security_warning(),
        )
        self.sec_warning_banner = ft.Container(
            visible=False,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.14, ft.Colors.AMBER),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.45, ft.Colors.AMBER)),
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, size=16, color=ft.Colors.AMBER),
                    ft.Text("", size=11.5, color=ft.Colors.ON_SURFACE, expand=True),
                ],
                spacing=6,
            ),
        )
        dir_row = ft.Row(
            [
                self.root_dir_tf,
                ft.OutlinedButton("选择目录", icon=ft.Icons.FOLDER_OPEN, on_click=self._on_pick_dir),
                self.lan_cb,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        # ── 左上：FTP 服务器配置卡 ──
        self.ftp_port_tf = workspace_text_field(
            label="FTP 端口",
            value=str(ftp_st["port"] if ftp_st["running"] else self.config_service.get_config_value("ftp_srv_port", 2121)),
            width=105,
        )
        self.ftp_anon_cb = ft.Checkbox(
            label="允许匿名登录 (anonymous)",
            value=bool(ftp_st["allow_anonymous"] if ftp_st["running"] else self.config_service.get_config_value("ftp_srv_anon", False)),
            on_change=lambda _: self._on_anon_toggle(),
        )
        self.ftp_write_cb = ft.Checkbox(
            label="允许上传 / 删改 (读写模式)",
            value=bool(ftp_st["writable"] if ftp_st["running"] else False),
        )
        self.ftp_user_tf = workspace_text_field(
            label="登录账号",
            value=str(ftp_st["username"] if ftp_st["running"] else self.config_service.get_config_value("ftp_srv_user", "admin")),
            expand=True,
        )
        self.ftp_pwd_tf = workspace_text_field(
            label="登录密码",
            value=str(self.hub.ftp.password if ftp_st["running"] else ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )
        self.auth_row = ft.Row([self.ftp_user_tf, self.ftp_pwd_tf], spacing=8, visible=not bool(self.ftp_anon_cb.value))
        self.ftp_toggle_btn = ft.FilledButton(
            "启动 FTP 服务",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_toggle_ftp,
        )

        ftp_card = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.FOLDER_SHARED_OUTLINED, size=16, color=ft.Colors.TEAL),
                            ft.Text("FTP 文件服务器 (TCP / PASV / UTF-8)", size=13, weight=ft.FontWeight.W_600, expand=True),
                            self.ftp_toggle_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            self.ftp_port_tf,
                            ft.Row([self.ftp_anon_cb], tight=True),
                            ft.Row([self.ftp_write_cb], tight=True),
                        ],
                        spacing=8,
                        run_spacing=4,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.auth_row,
                ],
                spacing=8,
                tight=True,
            ),
            padding=10,
        )

        # ── 左下：TFTP (UDP) 服务器配置卡 ──
        self.tftp_port_tf = workspace_text_field(
            label="TFTP 端口 (UDP)",
            value=str(tftp_st["port"] if tftp_st["running"] else self.config_service.get_config_value("tftp_srv_port", 6969)),
            width=125,
        )
        self.tftp_write_cb = ft.Checkbox(
            label="允许客户端上传写入 (WRQ)",
            value=bool(tftp_st["writable"] if tftp_st["running"] else False),
        )
        self.tftp_toggle_btn = ft.FilledButton(
            "启动 TFTP 服务",
            icon=ft.Icons.PLAY_ARROW,
            on_click=self._on_toggle_tftp,
        )

        tftp_card = workspace_panel(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.ROUTER_OUTLINED, size=16, color=ft.Colors.BLUE),
                            ft.Text("TFTP 固件传输服务器 (UDP / OACK 大块加速)", size=13, weight=ft.FontWeight.W_600, expand=True),
                            self.tftp_toggle_btn,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [self.tftp_port_tf, ft.Row([self.tftp_write_cb], tight=True)],
                        spacing=10,
                        run_spacing=4,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "适用于路由器、交换机、U-Boot 嵌入式开发板与 PXE 局域网刷机（非特权模式默认 6969，管理员权限可改填 69）。",
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=8,
                tight=True,
            ),
            padding=10,
        )

        self.endpoints_col = ft.Column(spacing=2)
        endpoints_card = workspace_panel(
            ft.Column(
                [
                    ft.Text("连接地址与客户端命令（退出本页面后服务继续常驻运行）", size=12, weight=ft.FontWeight.W_600),
                    self.endpoints_col,
                ],
                spacing=6,
                tight=True,
            ),
            padding=10,
        )

        left_col = ft.Column(
            [ftp_card, tftp_card, endpoints_card],
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        # ── 右栏：KPI 流量统计 + 实时访问传输日志 ──
        self.kpi_row = ft.Row(spacing=8, run_spacing=8, wrap=True)
        self.logs_col = ft.Column(spacing=4, expand=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        right_panel = workspace_panel(
            ft.Column(
                [
                    self.kpi_row,
                    ft.Divider(height=4),
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, size=15, color=ft.Colors.PRIMARY),
                            ft.Text("实时连接与传输日志", size=12.5, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_SWEEP_OUTLINED,
                                icon_size=16,
                                width=28,
                                height=28,
                                padding=0,
                                tooltip="清空传输日志",
                                on_click=lambda _: (self.hub.ftp.clear_logs(), self.hub.tftp.clear_logs(), self._sync_status_ui()),
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    self.logs_col,
                ],
                spacing=8,
                expand=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            expand=True,
            padding=10,
        )

        self.content = ft.Column(
            [
                header,
                dir_row,
                self.sec_warning_banner,
                ResizableSplitRow(
                    left=left_col,
                    right=right_panel,
                    page=self._page,
                    initial_ratio=0.48,
                    min_left_px=290,
                    min_right_px=280,
                    expand=True,
                ),
            ],
            spacing=8,
            expand=True,
        )

    def _update_security_warning(self, *, update: bool = True) -> None:
        warnings: list[str] = []
        raw_dir = (self.root_dir_tf.value or "").strip()
        if raw_dir:
            try:
                if Path(raw_dir).expanduser().resolve() == Path.home().expanduser().resolve():
                    warnings.append("当前共享目录为用户主目录，可能泄露敏感文件，建议改用专用子目录。")
            except Exception:
                pass
        if bool(self.ftp_anon_cb.value):
            warnings.append("已开启匿名登录，任何可访问该端口的客户端均无需密码登录。")
        if bool(self.lan_cb.value):
            warnings.append("已允许局域网访问 (0.0.0.0)，同网段设备可直接连接。")
        self.sec_warning_banner.visible = bool(warnings)
        txt_ctrl = self.sec_warning_banner.content.controls[1]
        txt_ctrl.value = " ".join(warnings)
        if update:
            self._safe_update()

    def _on_anon_toggle(self) -> None:
        self.auth_row.visible = not bool(self.ftp_anon_cb.value)
        self._update_security_warning(update=True)

    def add_files(self, files: list[Path]) -> None:
        if not files:
            return
        p = Path(files[0])
        self.root_dir_tf.value = str(p if p.is_dir() else p.parent)
        self._update_security_warning(update=True)

    async def _on_pick_dir(self, _=None) -> None:
        picked = await get_directory_path(self._page, dialog_title="选择 FTP / TFTP 托管根目录")
        if picked:
            self.root_dir_tf.value = picked
            self._update_security_warning(update=True)

    def _on_toggle_ftp(self, _=None) -> None:
        if self.hub.ftp.is_running:
            self.hub.ftp.stop()
            self._sync_status_ui()
            self._snack("FTP 服务已停止")
            return
        root_s = (self.root_dir_tf.value or "").strip()
        if not root_s:
            self._snack("请先选择共享根目录", error=True)
            return
        try:
            port = int((self.ftp_port_tf.value or "2121").strip())
            anon = bool(self.ftp_anon_cb.value)
            user = (self.ftp_user_tf.value or "admin").strip() or "admin"
            pwd = self.ftp_pwd_tf.value or ""
            if not anon and not pwd:
                self._snack("关闭匿名登录时请设置登录密码", error=True)
                return
            bind_host = "0.0.0.0" if self.lan_cb.value else "127.0.0.1"
            st = self.hub.ftp.start(
                Path(root_s),
                bind_host=bind_host,
                port=port,
                allow_anonymous=anon,
                username=user,
                password=pwd,
                writable=bool(self.ftp_write_cb.value),
            )
            self.config_service.set_config_value("ftp_srv_root_dir", st["root_dir"])
            self.config_service.set_config_value("ftp_srv_port", st["port"])
            self.config_service.set_config_value("ftp_srv_anon", anon)
            self.config_service.set_config_value("ftp_srv_user", user)
            self._sync_status_ui()
            self._snack(f"FTP 服务已启动：{st['lan_url']}")
        except Exception as exc:
            self._snack(f"FTP 启动失败：{exc}", error=True)

    def _on_toggle_tftp(self, _=None) -> None:
        if self.hub.tftp.is_running:
            self.hub.tftp.stop()
            self._sync_status_ui()
            self._snack("TFTP 服务已停止")
            return
        root_s = (self.root_dir_tf.value or "").strip()
        if not root_s:
            self._snack("请先选择共享根目录", error=True)
            return
        try:
            port = int((self.tftp_port_tf.value or "6969").strip())
            bind_host = "0.0.0.0" if self.lan_cb.value else "127.0.0.1"
            st = self.hub.tftp.start(
                Path(root_s),
                bind_host=bind_host,
                port=port,
                writable=bool(self.tftp_write_cb.value),
            )
            self.config_service.set_config_value("ftp_srv_root_dir", st["root_dir"])
            self.config_service.set_config_value("tftp_srv_port", st["port"])
            self._sync_status_ui()
            self._snack(f"TFTP 服务已启动：{st['lan_url']}")
        except Exception as exc:
            self._snack(f"TFTP 启动失败：{exc}", error=True)

    def _sync_status_ui(self, *, update: bool = True) -> None:
        fs = self.hub.ftp.get_stats()
        ts = self.hub.tftp.get_stats()

        fp = status_pill(f"FTP :{fs['port']} 运行中" if fs["running"] else "FTP 未启动", tone="success" if fs["running"] else "neutral")
        tp = status_pill(f"TFTP :{ts['port']} 运行中" if ts["running"] else "TFTP 未启动", tone="success" if ts["running"] else "neutral")
        self.ftp_pill.bgcolor, self.ftp_pill.content = fp.bgcolor, fp.content
        self.tftp_pill.bgcolor, self.tftp_pill.content = tp.bgcolor, tp.content

        self.ftp_toggle_btn.content = "停止 FTP" if fs["running"] else "启动 FTP 服务"
        self.ftp_toggle_btn.icon = ft.Icons.STOP_CIRCLE_OUTLINED if fs["running"] else ft.Icons.PLAY_ARROW
        self.tftp_toggle_btn.content = "停止 TFTP" if ts["running"] else "启动 TFTP 服务"
        self.tftp_toggle_btn.icon = ft.Icons.STOP_CIRCLE_OUTLINED if ts["running"] else ft.Icons.PLAY_ARROW

        lan_ip = detect_lan_ip()
        ep_rows: list[ft.Control] = [
            kv_row("本机局域网 IP", lan_ip, label_width=105, on_copy=lambda _, v=lan_ip: self._page.run_task(self._copy_text, v)),
        ]
        if fs["running"]:
            ep_rows.append(kv_row("FTP 局域网地址", fs["lan_url"], label_width=105, on_copy=lambda _, v=fs["lan_url"]: self._page.run_task(self._copy_text, v)))
            ep_rows.append(kv_row("FTP 本机地址", fs["local_url"], label_width=105, on_copy=lambda _, v=fs["local_url"]: self._page.run_task(self._copy_text, v)))
        if ts["running"]:
            tftp_cmd = f"tftp {lan_ip} {ts['port']} -c get <filename>"
            ep_rows.append(kv_row("TFTP 局域网地址", ts["lan_url"], label_width=105, on_copy=lambda _, v=ts["lan_url"]: self._page.run_task(self._copy_text, v)))
            ep_rows.append(kv_row("TFTP 拉取示例", tftp_cmd, label_width=105, on_copy=lambda _, v=tftp_cmd: self._page.run_task(self._copy_text, v)))
        if not fs["running"] and not ts["running"]:
            ep_rows.append(ft.Text("启动 FTP 或 TFTP 服务后将在此生成一键复制的局域网访问链接与命令。", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT))
        self.endpoints_col.controls = ep_rows

        total_sent = fs["bytes_sent"] + ts["bytes_sent"]
        total_rcvd = fs["bytes_received"] + ts["bytes_received"]
        from services.ftp_tftp_service import _fmt_bytes

        self.kpi_row.controls = [
            metric_card("FTP 会话", f"{fs['active_clients']} 在线", f"累计 {fs['total_sessions']} 次连接", min_width=118),
            metric_card("TFTP 传输", f"{ts['total_transfers']} 次", "UDP 固件/文件会话", min_width=118),
            metric_card("累计发送", _fmt_bytes(total_sent), f"接收 {_fmt_bytes(total_rcvd)}", min_width=128),
        ]

        logs = self.hub.get_combined_logs(limit=100)
        if not logs:
            self.logs_col.scroll = None
            self.logs_col.controls = [
                empty_state_box(
                    ft.Icons.SWAP_VERT_CIRCLE_OUTLINED,
                    "等待客户端连接或传输文件",
                    "可使用本软件「远程连接 -> FTP」或任意 FTP / TFTP 客户端接入测试",
                    expand=True,
                )
            ]
        else:
            self.logs_col.scroll = ft.ScrollMode.AUTO
            self.logs_col.controls = [
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                    border_radius=5,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                    content=ft.Row(
                        [
                            ft.Text(r["time"], size=10.5, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                            status_pill(r["proto"], tone="info" if r["proto"] == "FTP" else "neutral"),
                            ft.Text(
                                r["action"],
                                size=11,
                                weight=ft.FontWeight.W_600,
                                font_family=MONO_FONT_FAMILY,
                                color=ft.Colors.GREEN if r["ok"] else ft.Colors.ERROR,
                            ),
                            ft.Text(r["detail"], size=11.5, expand=True, no_wrap=True, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(r["client_ip"], size=10.5, font_family=MONO_FONT_FAMILY, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
                for r in logs
            ]

        self._update_security_warning(update=False)
        if update:
            self._safe_update()

    def _on_back_click(self) -> None:
        self._disposed = True
        self.hub.attach_ui_listener(None)
        if self.on_back:
            self.on_back()

    def cleanup(self) -> None:
        """退出页面时仅解绑 UI 监听，保持已启动的 FTP / TFTP 服务继续在后台常驻运行。"""
        import gc

        self._disposed = True
        self.hub.attach_ui_listener(None)
        self.on_back = None
        self.content = None
        gc.collect()
