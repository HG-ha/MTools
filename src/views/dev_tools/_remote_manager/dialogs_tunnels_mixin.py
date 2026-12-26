# -*- coding: utf-8 -*-
"""远程工作台：连通性探测、SSH Config / RDP 导入导出、主机编辑弹窗与 SSH 端口转发隧道。"""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Callable, Optional
import flet as ft
from components.workspace_ui import (
    ResizableSplitRow,
    empty_state_box,
    kv_row,
    metric_card,
    segmented_tabs,
    status_pill,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_menu_item,
    workspace_panel,
    workspace_switch,
    workspace_text_field,
)
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.serial_port_service import (
    FLOW_LABELS,
    LINE_ENDINGS,
    PARITY_LABELS,
    STANDARD_BAUDRATES,
    list_serial_ports,
)
from ._compat import pick_files, save_file


class RemoteDialogsTunnelsMixin:
    """远程工作台：连通性探测、SSH Config / RDP 导入导出、主机编辑弹窗与 SSH 端口转发隧道。"""

    def _probe_single(self, host: dict[str, Any]) -> None:
        def _worker() -> None:
            res = self.service.probe_host_item(host)
            self._probe_results[host["id"]] = res
            tr = f" · {res['transport'].upper()}" if res.get("transport") else ""
            msg = f"{host['name']} 在线 ({res['latency_ms']} ms{tr})" if res["reachable"] else f"{host['name']} 不可达: {res['error']}"
            self._run_on_ui(lambda: (self._snack(msg, error=not res["reachable"]), self._refresh_hosts(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_probe_all(self, _=None) -> None:
        hosts = self.service.list_hosts(
            protocol=self.proto_filter.value or "all",
            query=self.search_tf.value or "",
        )
        if not hosts:
            self._snack("当前列表没有主机")
            return
        self._snack(f"正在并发探活 {len(hosts)} 台主机…")

        def _worker() -> None:
            results = self.service.probe_hosts(hosts)
            self._probe_results.update(results)
            online = sum(1 for r in results.values() if r.get("reachable"))
            self._run_on_ui(lambda: (self._snack(f"探活完成：{online}/{len(results)} 台在线"), self._refresh_hosts(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_import_ssh_config(self, _=None) -> None:
        if self._is_mock_page():
            res = self.service.import_ssh_config()
            if not res.get("error"):
                self._refresh_hosts(update=False)
            return
        self._open_import_ssh_config_dialog()

    def _open_import_ssh_config_dialog(self, initial_path: Optional[Path] = None) -> None:
        state: dict[str, Any] = {
            "path": Path(initial_path).expanduser() if initial_path else (Path.home() / ".ssh" / "config"),
            "hosts": [],
            "selected": set(),
            "overwrite": False,
        }

        path_txt = ft.Text("", size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True)
        summary_txt = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        list_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, height=300)
        overwrite_sw = workspace_switch(label="覆盖更新同名已有主机", value=False)
        confirm_btn = ft.FilledButton("导入选中主机", icon=ft.Icons.DOWNLOAD_ROUNDED)

        def _sync_confirm_label() -> None:
            cnt = len(state["selected"])
            confirm_btn.content = f"导入选中主机 ({cnt})" if cnt > 0 else "导入选中主机"
            confirm_btn.disabled = cnt == 0

        def _rebuild_list(reload_disk: bool = True) -> None:
            if reload_disk:
                info = self.service.preview_ssh_config(state["path"])
                path_txt.value = f"配置文件：{info['path']}"
                if info.get("error"):
                    state["hosts"] = []
                    state["selected"] = set()
                    summary_txt.value = str(info["error"])
                    list_col.controls = [
                        empty_state_box(
                            ft.Icons.DESCRIPTION_OUTLINED,
                            "未找到默认 ~/.ssh/config",
                            "点击右上角「选择其他文件…」导入任意位置的 OpenSSH config 文件",
                        )
                    ]
                    _sync_confirm_label()
                    return
                hosts = info["hosts"]
                state["hosts"] = hosts
                # 默认勾选新增主机；若全部均已存在，则默认全选并自动打开“覆盖更新”方便同步
                new_names = {h["name"] for h in hosts if not h.get("exists")}
                if new_names:
                    state["selected"] = set(new_names)
                else:
                    state["selected"] = {h["name"] for h in hosts}
                    if hosts:
                        overwrite_sw.value = True
                        state["overwrite"] = True

            hosts = state["hosts"]
            if not hosts:
                summary_txt.value = "当前配置文件中未解析到非通配符的 Host 主机条目"
                list_col.controls = [
                    empty_state_box(
                        ft.Icons.SEARCH_OFF_ROUNDED,
                        "未发现可导入的 SSH 主机",
                        "仅含 Host * 的全局规则已自动跳过，请选择包含具体 Host 别名的配置文件",
                    )
                ]
                _sync_confirm_label()
                return

            new_cnt = sum(1 for h in hosts if not h.get("exists"))
            exist_cnt = len(hosts) - new_cnt
            summary_txt.value = f"共识别 {len(hosts)} 台主机（新增 {new_cnt} 台 · 已存在 {exist_cnt} 台，自动支持 Include 子配置）"

            rows: list[ft.Control] = []
            for item in hosts:
                nm = item["name"]
                checked = nm in state["selected"]
                ep = f"{item['username']}@{item['host']}:{item['port']}" if item.get("username") else f"{item['host']}:{item['port']}"
                tags: list[str] = []
                if item.get("key_path"):
                    tags.append(f"密钥: {Path(item['key_path']).name}")
                if item.get("proxy_jump"):
                    tags.append(f"跳板: {item['proxy_jump']}")
                sub_line = " · ".join([ep, *tags])

                def _on_chk(ev: Any, host_name: str = nm) -> None:
                    if ev.control.value:
                        state["selected"].add(host_name)
                    else:
                        state["selected"].discard(host_name)
                    _sync_confirm_label()
                    if not self._is_mock_page():
                        self._page.update()

                cb = ft.Checkbox(value=checked, on_change=_on_chk)
                pill = (
                    status_pill("已存在", tone="warn")
                    if item.get("exists")
                    else status_pill("新增", tone="success")
                )
                rows.append(
                    ft.Container(
                        bgcolor=ft.Colors.with_opacity(0.32, ft.Colors.SURFACE_CONTAINER_HIGH),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.18, ft.Colors.OUTLINE)),
                        border_radius=8,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
                        content=ft.Row(
                            controls=[
                                cb,
                                ft.Column(
                                    controls=[
                                        ft.Row([ft.Text(nm, size=13, weight=ft.FontWeight.W_600), pill], spacing=6, tight=True),
                                        ft.Text(sub_line, size=11.5, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ],
                                    spacing=2,
                                    tight=True,
                                    expand=True,
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
            list_col.controls = rows
            _sync_confirm_label()

        def _toggle_select_all(_=None) -> None:
            all_names = {h["name"] for h in state["hosts"]}
            if state["selected"] == all_names:
                state["selected"] = set()
            else:
                state["selected"] = set(all_names)
            _rebuild_list(reload_disk=False)
            if not self._is_mock_page():
                self._page.update()

        async def _pick_custom_file() -> None:
            files = await pick_files(self._page, dialog_title="选择 OpenSSH config 配置文件")
            if not files or not getattr(files[0], "path", None):
                return
            state["path"] = Path(files[0].path)
            _rebuild_list(reload_disk=True)
            if not self._is_mock_page():
                self._page.update()

        def _on_overwrite_change(ev: Any) -> None:
            state["overwrite"] = bool(ev.control.value)

        overwrite_sw.on_change = _on_overwrite_change

        dlg_box: list[ft.AlertDialog] = []

        def _close_this_dlg(_=None) -> None:
            if dlg_box:
                self._pop_modal_dialog(dlg_box[0])

        def _do_import(_=None) -> None:
            res = self.service.import_ssh_config(
                state["path"],
                selected_names=set(state["selected"]),
                overwrite=bool(overwrite_sw.value),
            )
            if res.get("error"):
                self._snack(str(res["error"]), error=True)
                return
            _close_this_dlg()
            if res.get("last_saved_id"):
                self._selected_host_id = res["last_saved_id"]
            self._refresh_hosts(update=True)
            parts = [f"新增 {res['imported']} 台"]
            if res.get("updated"):
                parts.append(f"更新 {res['updated']} 台")
            if res.get("skipped"):
                parts.append(f"跳过同名 {res['skipped']} 台")
            self._snack(f"SSH 配置导入完成：{'，'.join(parts)}")

        confirm_btn.on_click = _do_import
        _rebuild_list(reload_disk=True)

        body = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        path_txt,
                        ft.TextButton("全选 / 反选", on_click=_toggle_select_all),
                        ft.OutlinedButton(
                            "选择其他文件…",
                            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                            on_click=lambda _: self._page.run_task(_pick_custom_file),
                        ),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                summary_txt,
                list_col,
                overwrite_sw,
            ],
            spacing=8,
            tight=True,
        )

        dlg = workspace_dialog(
            self._page,
            title="从 ~/.ssh/config 导入 SSH 主机",
            icon=ft.Icons.TERMINAL_ROUNDED,
            width=560,
            on_close=_close_this_dlg,
            content=body,
            actions=[
                ft.TextButton("取消", on_click=_close_this_dlg),
                confirm_btn,
            ],
        )
        dlg_box.append(dlg)
        self._show_modal_dialog(dlg)

    def _on_import_rdp(self, _=None) -> None:
        if self._is_mock_page():
            return

        async def _pick() -> None:
            files = await pick_files(self._page, dialog_title="选择 .rdp 配置文件", allowed_extensions=["rdp"])
            if not files:
                return
            p = Path(files[0].path)
            item = self.service.parse_rdp_content(p.read_text(encoding="utf-8", errors="replace"), name_fallback=p.stem)
            if not item.get("host"):
                self._snack("未在 .rdp 文件中解析到主机地址", error=True)
                return
            saved = self.service.save_host(item)
            self._selected_host_id = saved["id"]
            self._refresh_hosts(update=True)
            self._snack(f"已导入 RDP 主机：{saved['name']}")

        self._page.run_task(_pick)

    def _on_export_rdp(self, host: dict[str, Any]) -> None:
        if self._is_mock_page():
            return

        async def _save() -> None:
            path_str = await save_file(
                self._page,
                dialog_title="导出 .rdp 配置文件",
                file_name=f"{host['name']}.rdp",
                allowed_extensions=["rdp"],
            )
            if not path_str:
                return
            out = self.service.export_rdp_file(host, Path(path_str))
            self._snack(f"已导出：{out}")

        self._page.run_task(_save)

    def _delete_host(self, host: dict[str, Any]) -> None:
        from utils.lifecycle import close_dialog

        def _do_delete(_=None) -> None:
            close_dialog(self._page, dlg)
            self.service.delete_host(host["id"])
            if self._selected_host_id == host["id"]:
                self._selected_host_id = None
            self._refresh_hosts(update=True)
            self._snack(f"已删除主机：{host['name']}")

        dlg = workspace_dialog(
            self._page,
            title="确认删除主机",
            icon=ft.Icons.WARNING_AMBER_ROUNDED,
            width=380,
            content=ft.Text(f"确定要删除主机「{host['name']}」吗？", size=13),
            actions=[
                ft.TextButton("取消", on_click=lambda _: close_dialog(self._page, dlg)),
                ft.FilledButton("确认删除", bgcolor=ft.Colors.ERROR, color=ft.Colors.ON_ERROR, on_click=_do_delete),
            ],
        )
        self._page.show_dialog(dlg)

    def _open_host_dialog(self, existing: Optional[dict[str, Any]]) -> None:
        is_edit = existing is not None
        h = existing or {}
        proto_val = h.get("protocol", "ssh")
        opts = h.get("rdp_options") or {}
        ftp_opts = h.get("ftp_options") or {}
        ipmi_opts = h.get("ipmi_options") or {}
        serial_opts = h.get("serial_options") or {}

        proto_dd = workspace_dropdown(
            label="协议",
            value=proto_val,
            width=136,
            options=[
                ft.dropdown.Option("ssh", "SSH"),
                ft.dropdown.Option("ftp", "FTP / FTPS"),
                ft.dropdown.Option("vnc", "VNC"),
                ft.dropdown.Option("rdp", "RDP"),
                ft.dropdown.Option("ipmi", "IPMI / BMC"),
                ft.dropdown.Option("serial", "串口 / Serial"),
            ],
        )
        name_tf = workspace_text_field(label="显示名称", value=h.get("name", ""), expand=True)
        group_tf = workspace_text_field(label="分组", value=h.get("group", "默认"), width=125)
        host_tf = workspace_text_field(
            label="串口设备路径（如 /dev/cu.usbserial-* / COM3）" if proto_val == "serial" else "主机地址 / IP",
            value=h.get("host", ""),
            expand=True,
        )
        port_tf = workspace_text_field(
            label="波特率" if proto_val == "serial" else "端口",
            value=str(h.get("port", DEFAULT_PORTS.get(proto_val, 22))),
            width=105,
        )
        user_tf = workspace_text_field(label="用户名", value=h.get("username", ""), expand=True)
        pwd_tf = workspace_text_field(
            label="密码（本地加密保存）",
            value=h.get("password", ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )
        auth_row = ft.Row([user_tf, pwd_tf], spacing=8, visible=(proto_val != "serial"))

        key_tf = workspace_text_field(label="私钥路径（如 ~/.ssh/id_ed25519）", value=h.get("key_path", ""), width=float("inf"))
        jump_tf = workspace_text_field(label="ProxyJump 跳板机（可选）", value=h.get("proxy_jump", ""), width=float("inf"))
        extra_tf = workspace_text_field(label="附加 SSH 参数（可选，如 -A）", value=h.get("extra_args", ""), width=float("inf"))
        ssh_box = ft.Column([key_tf, jump_tf, extra_tf], spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH, visible=(proto_val == "ssh"))

        ssh_hosts = self.service.list_hosts(protocol="ssh")
        via_ssh_dd = workspace_dropdown(
            label="经由 SSH 跳板机加密转发（可选，适用于内网 VNC / RDP）",
            value=h.get("vnc_via_ssh_id", ""),
            width=460,
            options=[ft.dropdown.Option("", "直连（不使用隧道）")]
            + [ft.dropdown.Option(sh["id"], f"{sh['name']} ({sh['host']})") for sh in ssh_hosts],
            visible=(proto_val in ("vnc", "rdp")),
        )

        rdp_domain_tf = workspace_text_field(label="域 Domain（可选）", value=opts.get("domain", ""), expand=True)
        rdp_gw_tf = workspace_text_field(label="RD 网关（可选）", value=opts.get("gateway", ""), expand=True)
        rdp_w_tf = workspace_text_field(label="宽度", value=str(opts.get("width", 1920)), width=110)
        rdp_h_tf = workspace_text_field(label="高度", value=str(opts.get("height", 1080)), width=110)
        rdp_full_cb = ft.Checkbox(label="全屏启动", value=bool(opts.get("fullscreen", True)))
        rdp_clip_cb = ft.Checkbox(label="共享剪贴板", value=bool(opts.get("clipboard", True)))
        rdp_drv_cb = ft.Checkbox(label="映射本地盘符", value=bool(opts.get("drives", False)))
        rdp_box = ft.Column(
            [
                ft.Row([rdp_domain_tf, rdp_gw_tf], spacing=8),
                ft.Row([rdp_w_tf, rdp_h_tf, rdp_full_cb], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([rdp_clip_cb, rdp_drv_cb], spacing=12),
            ],
            spacing=8,
            visible=(proto_val == "rdp"),
        )
        ftp_init_dir_tf = workspace_text_field(label="初始远程目录", value=str(ftp_opts.get("initial_dir") or "/"), expand=True)
        ftp_enc_dd = workspace_dropdown(
            label="文件名编码",
            value=str(ftp_opts.get("encoding") or "auto"),
            width=165,
            options=[
                ft.dropdown.Option("auto", "自动 (UTF-8 / GBK)"),
                ft.dropdown.Option("utf-8", "UTF-8"),
                ft.dropdown.Option("gbk", "GBK / GB18030"),
            ],
        )
        ftp_pasv_cb = ft.Checkbox(label="被动模式 (PASV)", value=bool(ftp_opts.get("passive", True)))
        ftp_tls_cb = ft.Checkbox(label="显式 TLS 加密 (FTPS)", value=bool(ftp_opts.get("tls", False)))
        ftp_box = ft.Column(
            [
                ft.Row([ftp_init_dir_tf, ftp_enc_dd], spacing=8),
                ft.Row([ftp_pasv_cb, ftp_tls_cb], spacing=12),
            ],
            spacing=8,
            visible=(proto_val == "ftp"),
        )
        ipmi_tr_dd = workspace_dropdown(
            label="传输引擎",
            value=str(ipmi_opts.get("transport") or "auto"),
            width=182,
            options=[
                ft.dropdown.Option("auto", "自动 (IPMI / Redfish)"),
                ft.dropdown.Option("ipmi2", "IPMI 2.0 (UDP)"),
                ft.dropdown.Option("redfish", "Redfish (HTTPS)"),
            ],
        )
        ipmi_suite_dd = workspace_dropdown(
            label="加密套件",
            value=str(ipmi_opts.get("cipher_suite") or "auto"),
            width=174,
            options=[
                ft.dropdown.Option("auto", "自动协商 (17 / 3)"),
                ft.dropdown.Option("17", "Suite 17 (SHA256)"),
                ft.dropdown.Option("3", "Suite 3 (SHA1)"),
                ft.dropdown.Option("1", "Suite 1 (无加密)"),
            ],
        )
        ipmi_priv_dd = workspace_dropdown(
            label="权限级别",
            value=str(ipmi_opts.get("privilege") or "admin"),
            width=138,
            options=[
                ft.dropdown.Option("admin", "管理员 (Admin)"),
                ft.dropdown.Option("operator", "操作员 (Oper)"),
                ft.dropdown.Option("user", "只读 (User)"),
            ],
        )
        ipmi_rf_port_tf = workspace_text_field(
            label="Redfish 端口",
            value=str(ipmi_opts.get("redfish_port") or 443),
            width=120,
        )
        ipmi_web_tf = workspace_text_field(
            label="BMC Web / KVM 地址（可选，默认 https://<IP>）",
            value=str(ipmi_opts.get("web_url") or ""),
            expand=True,
        )
        ipmi_tls_sw = workspace_switch(
            label="校验 Redfish HTTPS 证书（自签名 BMC 可按需关闭）",
            value=bool(ipmi_opts.get("verify_tls", True)),
        )
        ipmi_box = ft.Column(
            [
                ft.Row([ipmi_tr_dd, ipmi_suite_dd, ipmi_priv_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([ipmi_rf_port_tf, ipmi_web_tf], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ipmi_tls_sw,
            ],
            spacing=8,
            visible=(proto_val == "ipmi"),
        )

        def _build_port_options(ports_list: list[dict[str, Any]]) -> list[ft.dropdown.Option]:
            if not ports_list:
                return [ft.dropdown.Option("", "未检测到已插入的串口设备（可手动输入路径）")]
            return [
                ft.dropdown.Option(p["device"], f"{p['name']} — {p['description']}")
                for p in ports_list
            ]

        detected_ports = list_serial_ports() if proto_val == "serial" else []
        serial_pick_dd = workspace_dropdown(
            label="快速选择本机已检测串口",
            value=h.get("host", "") if any(p["device"] == h.get("host", "") for p in detected_ports) else "",
            expand=True,
            options=_build_port_options(detected_ports),
        )

        def _on_pick_serial_port(_) -> None:
            dev = str(serial_pick_dd.value or "").strip()
            if dev:
                host_tf.value = dev
                if not (name_tf.value or "").strip():
                    name_tf.value = Path(dev).name if "/" in dev else dev
                if not self._is_mock_page():
                    self._page.update()

        serial_pick_dd.on_select = _on_pick_serial_port

        def _rescan_serial_ports(_=None) -> None:
            found = list_serial_ports()
            serial_pick_dd.options = _build_port_options(found)
            if found and not (host_tf.value or "").strip():
                serial_pick_dd.value = found[0]["device"]
                host_tf.value = found[0]["device"]
                if not (name_tf.value or "").strip():
                    name_tf.value = found[0]["name"]
            if not self._is_mock_page():
                self._page.update()
            self._snack(f"已扫描到 {len(found)} 个串口设备" if found else "未检测到串口设备，可手动填写设备路径")

        serial_baud_dd = workspace_dropdown(
            label="波特率",
            value=str(serial_opts.get("baudrate") or (h.get("port") if proto_val == "serial" else 115200)),
            width=128,
            options=[ft.dropdown.Option(str(b), f"{b}") for b in STANDARD_BAUDRATES],
            on_select=lambda e: (setattr(port_tf, "value", str(e.control.value or "115200")), not self._is_mock_page() and self._page.update()),
        )
        serial_bs_dd = workspace_dropdown(
            label="数据位",
            value=str(serial_opts.get("bytesize") or 8),
            width=96,
            options=[ft.dropdown.Option(str(x), f"{x} bit") for x in (8, 7, 6, 5)],
        )
        serial_par_dd = workspace_dropdown(
            label="校验位",
            value=str(serial_opts.get("parity") or "N"),
            width=136,
            options=[ft.dropdown.Option(k, v) for k, v in PARITY_LABELS.items()],
        )
        serial_sb_dd = workspace_dropdown(
            label="停止位",
            value=str(serial_opts.get("stopbits") or 1),
            width=118,
            options=[ft.dropdown.Option("1", "1 bit"), ft.dropdown.Option("2", "2 bit")],
        )
        serial_flow_dd = workspace_dropdown(
            label="流控",
            value=str(serial_opts.get("flow_control") or "none"),
            width=176,
            options=[ft.dropdown.Option(k, v) for k, v in FLOW_LABELS.items()],
        )
        serial_eol_dd = workspace_dropdown(
            label="默认行尾符",
            value=str(serial_opts.get("line_ending") or "crlf"),
            width=162,
            options=[ft.dropdown.Option(k, v[1]) for k, v in LINE_ENDINGS.items()],
        )
        serial_enc_dd = workspace_dropdown(
            label="字符编码",
            value=str(serial_opts.get("encoding") or "utf-8"),
            width=148,
            options=[
                ft.dropdown.Option("utf-8", "UTF-8"),
                ft.dropdown.Option("gbk", "GBK"),
                ft.dropdown.Option("ascii", "ASCII"),
            ],
        )
        serial_box = ft.Column(
            [
                ft.Row(
                    [serial_pick_dd, ft.OutlinedButton("扫描串口", icon=ft.Icons.USB, on_click=_rescan_serial_ports)],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row([serial_baud_dd, serial_bs_dd, serial_par_dd, serial_sb_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([serial_flow_dd, serial_eol_dd, serial_enc_dd], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ],
            spacing=8,
            visible=(proto_val == "serial"),
        )
        notes_tf = workspace_text_field(label="备注说明", value=h.get("notes", ""), width=float("inf"))

        def _on_proto_change(_) -> None:
            p = proto_dd.value or "ssh"
            if port_tf.value in ("22", "21", "3389", "5900", "623", "115200", ""):
                port_tf.value = str(DEFAULT_PORTS.get(p, 22))
            host_tf.label = "串口设备路径（如 /dev/cu.usbserial-* / COM3）" if p == "serial" else "主机地址 / IP"
            port_tf.label = "波特率" if p == "serial" else "端口"
            auth_row.visible = (p != "serial")
            ssh_box.visible = (p == "ssh")
            ftp_box.visible = (p == "ftp")
            ipmi_box.visible = (p == "ipmi")
            serial_box.visible = (p == "serial")
            via_ssh_dd.visible = (p in ("vnc", "rdp"))
            rdp_box.visible = (p == "rdp")
            if p == "serial":
                found = list_serial_ports()
                serial_pick_dd.options = _build_port_options(found)
                if found and not (host_tf.value or "").strip():
                    serial_pick_dd.value = found[0]["device"]
                    host_tf.value = found[0]["device"]
            if not self._is_mock_page():
                self._page.update()

        proto_dd.on_select = _on_proto_change

        def _save(_) -> None:
            try:
                eff_proto = proto_dd.value or "ssh"
                eff_baud = int(port_tf.value or serial_baud_dd.value or 115200) if eff_proto == "serial" else int(serial_baud_dd.value or 115200)
                saved = self.service.save_host(
                    {
                        "id": h.get("id", ""),
                        "protocol": eff_proto,
                        "name": name_tf.value or "",
                        "group": group_tf.value or "默认",
                        "host": host_tf.value or "",
                        "port": eff_baud if eff_proto == "serial" else int(port_tf.value or DEFAULT_PORTS.get(eff_proto, 22)),
                        "username": user_tf.value or "",
                        "password": pwd_tf.value or "",
                        "key_path": key_tf.value or "",
                        "proxy_jump": jump_tf.value or "",
                        "extra_args": extra_tf.value or "",
                        "vnc_via_ssh_id": via_ssh_dd.value or "",
                        "ftp_options": {
                            "initial_dir": ftp_init_dir_tf.value or "/",
                            "encoding": ftp_enc_dd.value or "auto",
                            "passive": bool(ftp_pasv_cb.value),
                            "tls": bool(ftp_tls_cb.value),
                        },
                        "ipmi_options": {
                            "transport": ipmi_tr_dd.value or "auto",
                            "cipher_suite": ipmi_suite_dd.value or "auto",
                            "privilege": ipmi_priv_dd.value or "admin",
                            "redfish_port": int(ipmi_rf_port_tf.value or 443),
                            "verify_tls": bool(ipmi_tls_sw.value),
                            "web_url": ipmi_web_tf.value or "",
                        },
                        "serial_options": {
                            "baudrate": eff_baud,
                            "bytesize": int(serial_bs_dd.value or 8),
                            "parity": serial_par_dd.value or "N",
                            "stopbits": int(serial_sb_dd.value or 1),
                            "flow_control": serial_flow_dd.value or "none",
                            "line_ending": serial_eol_dd.value or "crlf",
                            "encoding": serial_enc_dd.value or "utf-8",
                            "local_echo": bool(serial_opts.get("local_echo", False)),
                            "hex_send": bool(serial_opts.get("hex_send", False)),
                            "dtr": bool(serial_opts.get("dtr", True)),
                            "rts": bool(serial_opts.get("rts", True)),
                        },
                        "rdp_options": {
                            "domain": rdp_domain_tf.value or "",
                            "gateway": rdp_gw_tf.value or "",
                            "width": int(rdp_w_tf.value or 1920),
                            "height": int(rdp_h_tf.value or 1080),
                            "fullscreen": bool(rdp_full_cb.value),
                            "clipboard": bool(rdp_clip_cb.value),
                            "drives": bool(rdp_drv_cb.value),
                            "smart_sizing": True,
                        },
                        "notes": notes_tf.value or "",
                    }
                )
                self._selected_host_id = saved["id"]
                self._pop_modal_dialog(dlg)
                self._refresh_hosts(update=True)
                self._snack(f"已保存主机：{saved['name']}")
            except Exception as ex:
                self._snack(f"保存失败：{ex}", error=True)

        dlg_box: list[ft.AlertDialog] = []
        dlg = workspace_dialog(
            self._page,
            title="编辑远程主机" if is_edit else "新建远程主机",
            icon=ft.Icons.DNS_OUTLINED,
            width=540,
            height=460,
            on_close=lambda: self._pop_modal_dialog(dlg_box[0]) if dlg_box else None,
            content=ft.Column(
                controls=[
                    ft.Row([proto_dd, name_tf, group_tf], spacing=8),
                    ft.Row([host_tf, port_tf], spacing=8),
                    auth_row,
                    ssh_box,
                    ftp_box,
                    ipmi_box,
                    serial_box,
                    via_ssh_dd,
                    rdp_box,
                    notes_tf,
                ],
                spacing=10,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        dlg_box.append(dlg)
        self._show_modal_dialog(dlg)

    def _refresh_tunnels(self, update: bool = True) -> None:
        tunnels = self.service.list_tunnels_with_status()
        self.tunnel_list_col.controls.clear()
        if not tunnels:
            self.tunnel_list_col.scroll = None
            self.tunnel_list_col.controls.append(
                empty_state_box(
                    ft.Icons.SWAP_HORIZ,
                    "暂无 SSH 独立端口转发配置",
                    "点击右上角「新建隧道」可创建本地转发 (-L)、远程转发 (-R) 或 SOCKS5 代理 (-D)",
                    expand=True,
                )
            )
        else:
            self.tunnel_list_col.scroll = ft.ScrollMode.AUTO
            mode_labels = {"local": "本地转发 -L", "remote": "远程转发 -R", "socks": "SOCKS5 -D"}
            for t in tunnels:
                running = t["running"]
                s_color = ft.Colors.GREEN if running else ft.Colors.ON_SURFACE_VARIANT
                status_txt = f"运行中 (PID {t['pid']} · {t['started_at']})" if running else "已停止"
                route_desc = (
                    f"{t['bind_host']}:{t['local_port']} → SOCKS5"
                    if t["mode"] == "socks"
                    else f"{t['bind_host']}:{t['local_port']} ⇄ {t['remote_host']}:{t['remote_port']}"
                )
                self.tunnel_list_col.controls.append(
                    ft.Container(
                        padding=10,
                        border_radius=8,
                        border=ft.Border.all(1, ft.Colors.GREEN if running else ft.Colors.OUTLINE_VARIANT),
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Text(t["name"], size=13, weight=ft.FontWeight.W_600),
                                                status_pill(mode_labels.get(t["mode"], t["mode"]), tone="info"),
                                                ft.Text(status_txt, size=11, color=s_color),
                                            ],
                                            spacing=6,
                                        ),
                                        ft.Text(f"经由：{t['ssh_host_name']}    映射：{route_desc}", size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                    ],
                                    spacing=3,
                                    expand=True,
                                ),
                                ft.FilledButton(
                                    "停止" if running else "启动",
                                    icon=ft.Icons.STOP if running else ft.Icons.PLAY_ARROW,
                                    on_click=lambda _, tid=t["id"], run=running: self._toggle_tunnel(tid, run),
                                ),
                                ft.IconButton(icon=ft.Icons.COPY, tooltip="复制命令", on_click=lambda _, cmd=t["command_preview"]: self._copy_text(cmd)),
                                ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, tooltip="删除隧道", on_click=lambda _, tid=t["id"]: self._delete_tunnel(tid)),
                            ],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )
        if update:
            self._safe_update()

    def _toggle_tunnel(self, tunnel_id: str, currently_running: bool) -> None:
        if currently_running:
            self.service.stop_tunnel(tunnel_id)
            self._snack("隧道已停止")
            self._refresh_tunnels(update=True)
            return
        self._snack("正在启动 SSH 隧道…")

        def _worker() -> None:
            ok, msg = self.service.start_tunnel(tunnel_id)
            self._run_on_ui(lambda: (self._snack(msg, error=not ok), self._refresh_tunnels(update=False)))

        threading.Thread(target=_worker, daemon=True).start()

    def _delete_tunnel(self, tunnel_id: str) -> None:
        self.service.delete_tunnel(tunnel_id)
        self._refresh_tunnels(update=True)
        self._snack("已删除隧道")

    def _open_tunnel_dialog(self, existing: Optional[dict[str, Any]]) -> None:
        ssh_hosts = self.service.list_hosts(protocol="ssh")
        if not ssh_hosts:
            self._snack("请先新建至少一台 SSH 主机", error=True)
            return
        t = existing or {}
        name_tf = workspace_text_field(label="隧道名称", value=t.get("name", "本地数据库转发"))
        ssh_dd = workspace_dropdown(
            label="SSH 主机",
            value=t.get("ssh_host_id") or ssh_hosts[0]["id"],
            width=240,
            options=[ft.dropdown.Option(h["id"], f"{h['name']} ({h['host']})") for h in ssh_hosts],
        )
        mode_dd = workspace_dropdown(
            label="转发模式",
            value=t.get("mode", "local"),
            width=180,
            options=[
                ft.dropdown.Option("local", "本地转发 (-L)"),
                ft.dropdown.Option("remote", "远程转发 (-R)"),
                ft.dropdown.Option("socks", "SOCKS5 代理 (-D)"),
            ],
        )
        bind_tf = workspace_text_field(label="绑定地址", value=t.get("bind_host", "127.0.0.1"), width=150)
        lport_tf = workspace_text_field(label="本地端口", value=str(t.get("local_port", 13306)), width=120)
        rhost_tf = workspace_text_field(label="目标地址", value=t.get("remote_host", "127.0.0.1"), expand=True)
        rport_tf = workspace_text_field(label="目标端口", value=str(t.get("remote_port", 3306)), width=120)
        remote_row = ft.Row([rhost_tf, rport_tf], spacing=8, visible=(mode_dd.value != "socks"))
        mode_dd.on_select = lambda _: (setattr(remote_row, "visible", mode_dd.value != "socks"), self._page.update())

        def _save(_) -> None:
            try:
                self.service.save_tunnel(
                    {
                        "id": t.get("id", ""),
                        "name": name_tf.value or "",
                        "ssh_host_id": ssh_dd.value or "",
                        "mode": mode_dd.value or "local",
                        "bind_host": bind_tf.value or "127.0.0.1",
                        "local_port": int(lport_tf.value or 10808),
                        "remote_host": rhost_tf.value or "127.0.0.1",
                        "remote_port": int(rport_tf.value or 0) if mode_dd.value != "socks" else 0,
                    }
                )
                self._pop_modal_dialog(dlg)
                self._refresh_tunnels(update=True)
                self._snack("已保存 SSH 隧道配置")
            except Exception as ex:
                self._snack(f"保存失败：{ex}", error=True)

        tdlg_box: list[ft.AlertDialog] = []
        dlg = workspace_dialog(
            self._page,
            title="新建 SSH 隧道",
            icon=ft.Icons.SWAP_HORIZ_ROUNDED,
            width=480,
            on_close=lambda: self._pop_modal_dialog(tdlg_box[0]) if tdlg_box else None,
            content=ft.Column(
                [name_tf, ft.Row([ssh_dd, mode_dd], spacing=8), ft.Row([bind_tf, lport_tf], spacing=8), remote_row],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            actions=[
                ft.TextButton("取消", on_click=lambda _: self._pop_modal_dialog(dlg)),
                ft.FilledButton("保存", icon=ft.Icons.SAVE, on_click=_save),
            ],
        )
        tdlg_box.append(dlg)
        self._show_modal_dialog(dlg)
