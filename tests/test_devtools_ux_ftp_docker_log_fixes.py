# -*- coding: utf-8 -*-
"""针对 SSH 60Hz 交互终端/焦点隔离、统一 36px 控件尺寸、FTP/TFTP 客户端与常驻服务端、Docker 交互终端、GitHub 常驻加速及大文件流式日志分析的回归测试。"""

from __future__ import annotations

from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
from unittest.mock import MagicMock

import flet as ft
import pytest

from components.workspace_ui import (
    WORKSPACE_CONTROL_HEIGHT,
    workspace_dropdown,
    workspace_menu_item,
    workspace_text_field,
)
from services.config_service import ConfigService
from services.dev_ops_service import DevOpsService
from services.ftp_tftp_service import (
    FtpClientSession,
    FtpTftpServerHub,
    LocalFtpServer,
    LocalTftpServer,
    _resolve_sandboxed_path,
)
from services.github_accel_service import LocalGithubAccelProxy
from services.remote_session_hub import RemoteSessionHub
from services.ssh_pty_service import SshPtySession, Vt100ScreenBuffer
from views.dev_tools.cloud_dns_view import CloudDnsView
from views.dev_tools.docker_panel_view import DockerPanelView
from views.dev_tools.ftp_server_view import FtpServerView
from views.dev_tools.github_accel_view import GithubAccelView
from views.dev_tools.log_analyzer_view import LogAnalyzerView
from views.dev_tools.remote_manager_view import RemoteManagerView


def _mock_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.services = []
    p.theme_mode = ft.ThemeMode.DARK
    p.width = 1200.0
    p.height = 800.0
    p.window = MagicMock()
    p.window.width = 1200
    p.window.height = 800
    return p


def test_ssh_default_raw_kbd_cursor_parts_60hz_and_tab_focus_gate() -> None:
    # 1. VT100 三段式光标保留尾部空格、支持光标左移反色字符与 DECSET ?25l/?25h 显隐
    buf = Vt100ScreenBuffer(cols=50, rows=10)
    buf.feed_text("root@debian:~# cat ")
    pre, cur, post, total_lines = buf.render_cursor_parts()
    assert pre == "root@debian:~# cat "
    assert cur == " "
    assert post == ""
    assert total_lines == 1

    buf.feed_text("/etc/hosts\x1b[5D")  # 光标左移 5 列停在 'h'
    pre2, cur2, post2, _ = buf.render_cursor_parts()
    assert pre2.endswith("cat /etc/")
    assert cur2 == "h"
    assert post2 == "osts"

    buf.feed_text("\x1b[?25l")  # htop 隐藏光标
    _, cur_hidden, _, _ = buf.render_cursor_parts()
    assert cur_hidden == ""
    buf.feed_text("\x1b[?25h")
    _, cur_shown, _, _ = buf.render_cursor_parts()
    assert cur_shown == "h"

    # 2. 60Hz 刷新节流周期 <= 16ms
    assert SshPtySession.NOTIFY_INTERVAL_SEC <= 0.016

    # 3. 新建 SSH 标签页默认开启实时按键模式、隐藏底部行输入框并锁定左侧搜索框防 Tab 抢焦点
    page = _mock_page()
    cfg = ConfigService()
    tmp_d = Path(tempfile.mkdtemp(prefix="mt_ssh_ux_"))
    cfg.get_data_dir = lambda: tmp_d

    hub = RemoteSessionHub.instance()
    hub.close_all()
    view = RemoteManagerView(page, cfg)
    try:
        host = view.service.save_host({"name": "debian", "protocol": "ssh", "host": "127.0.0.1", "port": 22})
        entry = hub.open_tab(host, custom_ssh_argv=["/bin/echo", "ready"])
        assert entry.ssh_raw_kbd is True

        view._switch_tab(entry.tab_id)
        assert view._is_raw_capture_active() is True
        assert view.search_tf.can_request_focus is False
        assert view._term_kbd_listener is not None

        # 模拟按 Tab 自动补全：直发 b"\t" 且绝不触发本地输入框聚焦
        sent: list[bytes] = []
        entry.ssh_session._running = True  # type: ignore[union-attr]
        entry.ssh_session._proc = MagicMock()  # type: ignore[union-attr]
        entry.ssh_session._proc.poll.return_value = None  # type: ignore[union-attr]
        entry.ssh_session.send = lambda data: (sent.append(data if isinstance(data, bytes) else data.encode()), True)[1]  # type: ignore[union-attr]

        ev_tab = MagicMock(key="Tab", ctrl=False, alt=False, shift=False, meta=False)
        assert view.handle_key_event(ev_tab) is True
        assert sent[-1] == b"\t"
        assert view._local_input_focused is False
    finally:
        view.cleanup()
        hub.close_all()


def test_unified_36px_controls_and_compact_popup_menu_items() -> None:
    dd1 = workspace_dropdown(value="A", options=[ft.dropdown.Option("A", "A")])
    dd2 = workspace_dropdown(label="协议", value="ssh", options=[ft.dropdown.Option("ssh", "SSH")])
    tf1 = workspace_text_field(hint_text="搜索...")
    tf2 = workspace_text_field(label="主机名")
    mi = workspace_menu_item("中断进程", icon=ft.Icons.STOP, shortcut="Ctrl+C")

    assert WORKSPACE_CONTROL_HEIGHT == 36
    assert tf1.size_constraints is not None and tf1.size_constraints.min_height == WORKSPACE_CONTROL_HEIGHT
    assert tf2.size_constraints is None  # labeled field must not cap outer height so border box stays 40px
    assert dd1.dense is True and dd2.dense is True
    assert mi.height == 30

    page = _mock_page()
    cfg = ConfigService()
    cfg.get_data_dir = lambda: Path(tempfile.mkdtemp(prefix="mt_dns_ui_"))
    dns_view = CloudDnsView(page, cfg)
    assert dns_view.search_tf.size_constraints is not None and dns_view.search_tf.size_constraints.min_height == WORKSPACE_CONTROL_HEIGHT


def test_live_ftp_server_client_and_persistent_hub_lifecycle() -> None:
    root_dir = Path(tempfile.mkdtemp(prefix="mt_ftp_root_"))
    dl_dir = Path(tempfile.mkdtemp(prefix="mt_ftp_dl_"))
    (root_dir / "hello.txt").write_text("MTools FTP Engine", encoding="utf-8")

    # 沙箱防穿越断言
    with pytest.raises(PermissionError):
        _resolve_sandboxed_path(root_dir, "/", "../../etc/passwd")

    srv = LocalFtpServer()
    st = srv.start(
        root_dir,
        bind_host="127.0.0.1",
        port=0,
        allow_anonymous=False,
        username="ops",
        password="secret99",
        writable=True,
    )
    try:
        port = st["port"]
        assert port > 0 and srv.is_running

        cli = FtpClientSession(
            {
                "name": "Local FTP",
                "protocol": "ftp",
                "host": "127.0.0.1",
                "port": port,
                "username": "ops",
                "password": "secret99",
                "ftp_options": {"passive": True, "tls": False, "encoding": "auto", "initial_dir": "/"},
            }
        )
        cli.connect()
        try:
            listing = cli.list_dir("/")
            names = [e["name"] for e in listing["entries"]]
            assert "hello.txt" in names
            assert cli.read_text_preview("/hello.txt") == "MTools FTP Engine"

            # 在线修改保存、新建文件夹、上传、重命名、下载、删除全链路验证
            cli.write_text_file("/hello.txt", "Updated Content 中文正常")
            assert cli.read_text_preview("/hello.txt") == "Updated Content 中文正常"

            cli.mkdir("/releases")
            local_up = dl_dir / "pkg.bin"
            payload = b"BINARY_PAYLOAD_" * 1024
            local_up.write_bytes(payload)
            cli.upload_file(local_up, "/releases/pkg.bin")
            cli.rename("/releases/pkg.bin", "/releases/pkg_v2.bin")

            local_down = dl_dir / "downloaded.bin"
            nbytes = cli.download_file("/releases/pkg_v2.bin", local_down)
            assert nbytes == len(payload)
            assert local_down.read_bytes() == payload

            cli.delete("/releases", is_dir=True)
            after_names = [e["name"] for e in cli.list_dir("/")["entries"]]
            assert "releases" not in after_names
        finally:
            cli.close()
    finally:
        srv.stop()

    # 验证 FtpServerView 退出页面不会关闭后台常驻的 FTP 服务
    page = _mock_page()
    cfg = ConfigService()
    cfg.get_data_dir = lambda: dl_dir
    fhub = FtpTftpServerHub.instance()
    fhub.ftp.start(root_dir, bind_host="127.0.0.1", port=0, allow_anonymous=True)
    try:
        fview = FtpServerView(page, cfg)
        fview.cleanup()
        assert fhub.ftp.is_running is True
    finally:
        fhub.stop_all()


def test_live_tftp_udp_server_rrq_and_wrq_with_oack() -> None:
    root_dir = Path(tempfile.mkdtemp(prefix="mt_tftp_root_"))
    firmware = b"UBOOT_FIRMWARE_IMAGE_" * 400  # ~8.4KB > 单块 1400 字节
    (root_dir / "fw.bin").write_bytes(firmware)

    tsrv = LocalTftpServer()
    st = tsrv.start(root_dir, bind_host="127.0.0.1", port=0, writable=True)
    try:
        port = st["port"]
        # 1. UDP RRQ 下载 + blksize=1400 & tsize=0 OACK 协商
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        csock.settimeout(3.0)
        try:
            rrq = struct.pack("!H", 1) + b"fw.bin\x00octet\x00blksize\x001400\x00tsize\x000\x00"
            csock.sendto(rrq, ("127.0.0.1", port))
            pkt, tid_addr = csock.recvfrom(4096)
            op = struct.unpack("!H", pkt[:2])[0]
            assert op == 6  # OACK
            assert str(len(firmware)).encode() in pkt
            csock.sendto(struct.pack("!HH", 4, 0), tid_addr)  # ACK block 0

            received = bytearray()
            expected_blk = 1
            while True:
                dpkt, _ = csock.recvfrom(4096)
                dop, blk = struct.unpack("!HH", dpkt[:4])
                assert dop == 3 and blk == expected_blk
                chunk = dpkt[4:]
                received.extend(chunk)
                csock.sendto(struct.pack("!HH", 4, blk), tid_addr)
                if len(chunk) < 1400:
                    break
                expected_blk += 1
            assert bytes(received) == firmware

            # 2. UDP WRQ 上传
            up_data = b"CONFIG_BACKUP_DATA_12345"
            wrq = struct.pack("!H", 2) + b"backup.cfg\x00octet\x00"
            csock.sendto(wrq, ("127.0.0.1", port))
            apkt, w_tid = csock.recvfrom(1024)
            assert struct.unpack("!HH", apkt[:4]) == (4, 0)
            csock.sendto(struct.pack("!HH", 3, 1) + up_data, w_tid)
            apkt2, _ = csock.recvfrom(1024)
            assert struct.unpack("!HH", apkt2[:4]) == (4, 1)
            time.sleep(0.05)
            assert (root_dir / "backup.cfg").read_bytes() == up_data
        finally:
            csock.close()
    finally:
        tsrv.stop()


def test_persistent_github_accel_singleton_and_docker_exec_key_routing() -> None:
    page = _mock_page()
    cfg = ConfigService()
    cfg.get_data_dir = lambda: Path(tempfile.mkdtemp(prefix="mt_gh_persist_"))

    # 1. GitHub 加速退出工具页面后保持后台常驻运行，再次打开自动恢复状态
    proxy = LocalGithubAccelProxy.instance()
    proxy.start("127.0.0.1", 0)
    try:
        assert proxy.is_running is True
        v1 = GithubAccelView(page, cfg)
        assert v1.start_proxy_btn.content == "停止加速"
        v1._on_back_click()
        v1.cleanup()
        assert proxy.is_running is True  # 退出后绝不掉线

        v2 = GithubAccelView(page, cfg)
        assert v2.start_proxy_btn.content == "停止加速"
        v2.cleanup()
    finally:
        proxy.stop()

    # 2. Docker 面板内嵌交互终端按键与 Tab 补全路由
    dview = DockerPanelView(page)
    try:
        dview._detail_tab = "terminal"
        fake_pty = MagicMock()
        fake_pty.is_running = True
        dview._exec_pty = fake_pty
        dview._sync_tf_focus_gates()
        assert dview.search_input.can_request_focus is False

        assert dview.handle_key_event(MagicMock(key="Tab", ctrl=False, alt=False, shift=False, meta=False)) is True
        fake_pty.send.assert_called_with(b"\t")
    finally:
        dview.cleanup()
        assert dview._exec_pty is None


def test_streaming_large_log_analyzer_memory_bounded_pagination_and_export() -> None:
    tmp_d = Path(tempfile.mkdtemp(prefix="mt_big_log_"))
    big_log = tmp_d / "huge_server.log"

    # 生成 > 512KB (~1.6MB, 16000 行) 的混合文本与 JSONL 日志，触发大文件流式引擎
    with big_log.open("w", encoding="utf-8") as wf:
        for i in range(16000):
            if i % 40 == 0:
                wf.write(f'{{"ts":"2026-12-08T10:00:00","level":"ERROR","service":"auth","msg":"DB connection timeout"}} #{i // 400}\n')
            elif i % 10 == 0:
                wf.write(f"2026-12-08 10:00:01 WARN [gateway] slow upstream response {i}ms\n")
            else:
                wf.write(f"2026-12-08 10:00:02 INFO [worker] processed job id={i} payload={'x' * 40}\n")

    assert big_log.stat().st_size > LogAnalyzerView.LARGE_FILE_THRESHOLD

    page = _mock_page()
    lview = LogAnalyzerView(page)
    try:
        lview.add_files([big_log])
        # 原文框只加载首尾采样片段 (< 80KB)，绝不把整个大文件塞进 TextField
        assert lview.log_input.read_only is True
        assert len(lview.log_input.value or "") < 80_000
        # 全量流式扫描统计精确覆盖全部 16000 行
        assert lview._last_result is not None
        assert lview._last_result["total_lines"] == 16000
        assert lview._last_result["levels"]["ERROR"] == 400
        assert lview._last_result["levels"]["WARN"] == 1200

        # 分页切换正常
        assert lview.pager_row.visible is True
        lview._step_page(1)
        assert lview._page_idx == 1

        # 流式导出全部 ERROR 行
        out_err = tmp_d / "errors_only.log"
        written = DevOpsService.export_filtered_log_file(big_log, out_err, level_filter="ERROR")
        assert written == 400
        assert len(out_err.read_text(encoding="utf-8").splitlines()) == 400
    finally:
        lview.cleanup()
