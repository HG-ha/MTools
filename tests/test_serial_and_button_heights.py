# -*- coding: utf-8 -*-
"""串口通信引擎（真实 PTY 回环读写、HEX/ASCII 收发、定时发送、流控与多标签 UI）及全局按钮统一高度测试。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from unittest.mock import MagicMock

import flet as ft
import pytest

from components.app_theme import build_app_theme
from components.workspace_ui import WORKSPACE_CONTROL_HEIGHT
from services.config_service import ConfigService
from services.remote_manager_service import DEFAULT_PORTS, RemoteManagerService
from services.remote_session_hub import RemoteSessionHub
from services.serial_port_service import (
    SerialPortSession,
    format_ascii_preview,
    format_hex_bytes,
    list_serial_ports,
    parse_hex_payload,
    probe_serial_port,
)
from views.dev_tools.remote_manager_view import RemoteManagerView


def test_unified_button_theme_heights_and_icon_sizes() -> None:
    """确保 Button / FilledButton / OutlinedButton / TextButton 统一 36dp 桌面高度与 16dp 图标尺寸。"""
    assert WORKSPACE_CONTROL_HEIGHT == 36
    for dark in (False, True):
        th = build_app_theme("#3B82F6", None, dark=dark)
        styles = [
            th.button_theme.style,
            th.filled_button_theme.style,
            th.outlined_button_theme.style,
            th.text_button_theme.style,
        ]
        for st in styles:
            assert st is not None
            assert st.visual_density == ft.VisualDensity.COMFORTABLE
            assert st.icon_size == 16
            assert st.text_style is not None and st.text_style.size == 12.5
            assert st.padding.top == 7 and st.padding.bottom == 7


def test_serial_hex_parser_and_discovery() -> None:
    assert parse_hex_payload("AA 55 01 0D") == b"\xaa\x55\x01\x0d"
    assert parse_hex_payload("0xDE, 0xAD; 0xBE-0xEF") == b"\xde\xad\xbe\xef"
    assert parse_hex_payload("   ") == b""
    assert format_hex_bytes(b"\x01\xab\xff") == "01 AB FF"
    assert format_ascii_preview(b"AT\r\n\x00OK") == "AT...OK"
    with pytest.raises(ValueError):
        parse_hex_payload("ABC")
    with pytest.raises(ValueError):
        parse_hex_payload("ZZ")

    ports = list_serial_ports()
    assert isinstance(ports, list)
    for p in ports:
        assert "device" in p and "name" in p and "description" in p

    bad_probe = probe_serial_port("/dev/definitely_nonexistent_serial_99999")
    assert bad_probe["reachable"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX os.openpty loopback test")
def test_serial_port_live_pty_loopback_terminal_hex_cyclic_and_ui(tmp_path: Path) -> None:
    """使用真实操作系统 PTY 主从端点验证串口读写、HEX 收发、定时循环发送与 RemoteManagerView 双模渲染。"""
    master_fd, slave_fd = os.openpty()
    slave_path = os.ttyname(slave_fd)
    try:
        pr = probe_serial_port(slave_path)
        assert pr["reachable"] is True

        cfg = ConfigService()
        cfg.get_data_dir = lambda: tmp_path
        svc = RemoteManagerService(cfg)
        assert DEFAULT_PORTS["serial"] == 115200

        saved = svc.save_host({
            "name": "ESP32-Console",
            "protocol": "serial",
            "host": slave_path,
            "port": 115200,
            "serial_options": {
                "baudrate": 115200,
                "bytesize": 8,
                "parity": "N",
                "stopbits": 1,
                "flow_control": "none",
                "line_ending": "crlf",
                "encoding": "utf-8",
                "local_echo": True,
            },
        })
        assert saved["protocol"] == "serial"
        assert saved["port"] == 115200
        assert saved["serial_options"]["baudrate"] == 115200
        assert len(svc.list_hosts(protocol="serial")) == 1

        hub = RemoteSessionHub.instance()
        hub.close_all()
        try:
            page = MagicMock()
            page.overlay = []
            view = RemoteManagerView(page, cfg)
            tab = hub.open_tab(saved)
            assert tab.protocol == "serial"
            sess = tab.serial_session
            assert isinstance(sess, SerialPortSession)

            sess.open()
            assert sess.is_running is True
            assert tab.is_alive is True

            # 1. 发送 ASCII + CRLF，在 master 端读取真实字节
            n = sess.send_payload("AT+GMR", as_hex=False, append_eol=True)
            assert n == 8
            got_tx = os.read(master_fd, 64)
            assert got_tx == b"AT+GMR\r\n"

            # 2. 发送 HEX 原始字节
            n2 = sess.send_payload("AA 55 01 0D", as_hex=True, append_eol=False)
            assert n2 == 4
            got_hex = os.read(master_fd, 64)
            assert got_hex == b"\xaa\x55\x01\x0d"

            # 3. 从设备端（master）发回响应，验证后台读线程收到并写入 VT100 屏幕和 HEX 帧缓冲
            os.write(master_fd, b"ESP32-S3 READY\r\n")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and "ESP32-S3 READY" not in sess.screen.render_text():
                time.sleep(0.03)
            assert "ESP32-S3 READY" in sess.screen.render_text()
            assert sess.rx_bytes >= len(b"ESP32-S3 READY\r\n")
            assert sess.tx_bytes == 12
            assert any(f["dir"] == "RX" and "45 53 50" in f["hex"] for f in sess.frames)
            assert "RX" in sess.export_log_text() and "TX" in sess.export_log_text()

            # 4. 调制解调器控制线与 Break
            sess.set_modem_lines(dtr=False, rts=True)
            assert sess.dtr is False and sess.rts is True
            sess.send_break()

            # 5. 定时循环发送
            sess.start_cyclic_send("PING", interval_ms=80, as_hex=False)
            time.sleep(0.22)
            sess.stop_cyclic_send()
            assert sess.cyclic_active is False
            buf_cyclic = os.read(master_fd, 256)
            assert b"PING\r\n" in buf_cyclic

            # 6. 验证 RemoteManagerView 交互终端 & HEX 监视两种模式渲染 + 键盘透传 + 零泄漏清理
            for mode in ("terminal", "hex"):
                tab.serial_view_mode = mode
                view._render_active_stage(force_rebuild=True)
                assert view.stage_host.content is not None

            tab.serial_view_mode = "terminal"
            view._render_active_stage(force_rebuild=True)
            assert view._is_raw_capture_active() is True
            kev = ft.KeyboardEvent(name="keyboard", control=page, key="a", shift=False, ctrl=False, alt=False, meta=False)
            assert view.handle_key_event(kev) is True
            assert os.read(master_fd, 16) == b"a"

            sess.clear_buffers()
            assert sess.rx_bytes == 0 and sess.tx_bytes == 0 and len(sess.frames) == 0

            view.cleanup()
            assert view._serial_screen_txt is None
            hub.close_all()
            assert sess.is_running is False
        finally:
            hub.close_all()
    finally:
        os.close(slave_fd)
        os.close(master_fd)
