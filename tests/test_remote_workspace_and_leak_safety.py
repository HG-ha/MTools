# -*- coding: utf-8 -*-
"""针对软件内多标签 SSH/VNC/RDP 远程工作台与全项目生命周期零内存泄漏的端到端测试。"""

from __future__ import annotations

import base64
import datetime as dt
import io
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time
from unittest.mock import MagicMock
import zlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import flet as ft
import numpy as np
from PIL import Image
import pytest

from services.config_service import ConfigService
from services.dev_pro_service import WebhookCaptureServer
from services.encoding_service import EncodingService
from services.remote_session_hub import (
    RDP_PROTO_HYBRID,
    RemoteSessionHub,
    inspect_rdp_endpoint,
)
from services.ssh_pty_service import (
    SshPtySession,
    Vt100ScreenBuffer,
    _AskpassGuard,
    flet_key_event_to_pty_bytes,
)
from services.vnc_rfb_service import (
    RfbVncSession,
    X11_KEYSYMS,
    flet_key_event_to_vnc_keysyms,
    vnc_des_encrypt_challenge,
)
from utils.lifecycle import AppLifecycleRegistry
from views.dev_tools.dev_tools_view import DevToolsView
from views.dev_tools.remote_manager_view import RemoteManagerView
from views.others.others_view import OthersView


def _fake_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.theme_mode = ft.ThemeMode.DARK
    p.width = 1180.0
    p.height = 780.0
    p.window = MagicMock()
    p.window.width = 1180
    p.window.height = 780
    return p


def test_vt100_screen_buffer_progress_alt_screen_and_constant_memory() -> None:
    buf = Vt100ScreenBuffer(cols=60, rows=10, max_scrollback=50)

    # 1. OSC window title + SGR colors + CR + EL (\x1b[K) progress bar overwrite
    buf.feed_bytes(b"\x1b]0;ubuntu@prod-01: /var/log\x07")
    assert buf.window_title == "ubuntu@prod-01: /var/log"

    buf.feed_text("\x1b[32mDownloading 15%...\x1b[0m\r\x1b[KDownloading 100% Done!\r\n")
    rendered = buf.render_text()
    assert "Downloading 100% Done!" in rendered
    assert "15%" not in rendered

    # 2. Alternate screen buffer (?1049h / ?1049l) preserves main shell history
    buf.feed_text("main-shell-line-before-top\r\n")
    buf.feed_text("\x1b[?1049h\x1b[HTOP CPU: 99.1%")
    assert "TOP CPU: 99.1%" in buf.render_text()
    assert "main-shell-line-before-top" not in buf.render_text()

    buf.feed_text("\x1b[?1049l")
    restored = buf.render_text()
    assert "main-shell-line-before-top" in restored
    assert "TOP CPU" not in restored

    # 3. Flood 2,000 lines + malformed unclosed escape sequences -> strictly bounded memory
    for i in range(2000):
        buf.feed_text(f"flood-line-{i:04d}\r\n")
    buf.feed_text("\x1b[" + "9" * 1000)  # malformed CSI without final byte
    assert len(buf._scrollback) == 50
    assert len(buf._esc_buf) <= buf.MAX_ESC_BUF


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX /bin/sh PTY test")
def test_live_ssh_pty_session_stateful_cwd_env_and_zero_leak_close() -> None:
    guard = _AskpassGuard("my-secret-pwd")
    askpass_dir = guard._dir
    assert askpass_dir is not None and askpass_dir.exists()
    guard.cleanup()
    assert not askpass_dir.exists()

    sess = SshPtySession(
        {"name": "local-sh", "protocol": "ssh", "host": "127.0.0.1", "port": 22},
        custom_argv=["/bin/sh"],
    )
    sess.start()
    try:
        assert sess.is_running is True
        sess.send_line("cd /tmp && export MTOOLS_PTY_VAR=OK_9527 && printf 'MARK:%s:%s\\n' \"$(pwd)\" \"$MTOOLS_PTY_VAR\"")
        deadline = time.monotonic() + 3.0
        out = ""
        while time.monotonic() < deadline:
            out = sess.screen.render_text()
            if "MARK:" in out and "OK_9527" in out:
                break
            time.sleep(0.05)
        assert "OK_9527" in out
    finally:
        sess.close()

    assert sess.is_running is False
    assert f"ssh_pty:{sess.session_id}" not in AppLifecycleRegistry.active_keys()


def _start_mock_rfb_vnc_server(password: str = "vncpass1") -> tuple[int, dict, callable]:
    """启动真实的本地 RFB 3.8 VNC 服务端（校验 DES 密码挑战、发送 Raw/Zlib/CopyRect 帧并记录收到的键鼠事件）。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]

    recorded: dict = {"pointers": [], "keys": [], "client_cut": ""}
    stop_evt = threading.Event()
    challenge = b"0123456789ABCDEF"

    def _recv_exact(conn: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            c = conn.recv(n - len(buf))
            if not c:
                raise EOFError
            buf += c
        return buf

    def _worker() -> None:
        srv.settimeout(0.3)
        while not stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.sendall(b"RFB 003.008\n")
                _recv_exact(conn, 12)
                # Offer SecurityType = 2 (VNC DES Auth)
                conn.sendall(b"\x01\x02")
                chosen = _recv_exact(conn, 1)[0]
                assert chosen == 2
                conn.sendall(challenge)
                resp = _recv_exact(conn, 16)
                expected = vnc_des_encrypt_challenge(password, challenge)
                if resp != expected:
                    conn.sendall(struct.pack("!I", 1))
                    conn.close()
                    continue
                conn.sendall(struct.pack("!I", 0))  # SecurityResult OK
                _recv_exact(conn, 1)  # ClientInit

                # ServerInit: 160x100 desktop
                w, h = 160, 100
                name = b"MTools-VNC-Test-Desktop"
                pix = struct.pack("!BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)
                conn.sendall(struct.pack("!HH", w, h) + pix + struct.pack("!I", len(name)) + name)

                zcomp = zlib.compressobj()
                sent_initial = False
                conn.settimeout(0.2)
                while not stop_evt.is_set():
                    try:
                        mtype_b = conn.recv(1)
                    except socket.timeout:
                        continue
                    if not mtype_b:
                        break
                    mt = mtype_b[0]
                    if mt == 0:  # SetPixelFormat
                        _recv_exact(conn, 19)
                    elif mt == 2:  # SetEncodings
                        _, nenc = struct.unpack("!BH", _recv_exact(conn, 3))
                        _recv_exact(conn, nenc * 4)
                    elif mt == 3:  # FramebufferUpdateRequest
                        _recv_exact(conn, 9)
                        if not sent_initial:
                            sent_initial = True
                            # Send 3 rects: Raw(0) blue bg + Zlib(6) green top bar + CopyRect(1) + ServerCutText
                            full_arr = np.zeros((h, w, 4), dtype=np.uint8)
                            full_arr[:, :] = [30, 90, 210, 255]  # RGB=(30,90,210)
                            bar_arr = np.zeros((20, w, 4), dtype=np.uint8)
                            bar_arr[:, :] = [40, 200, 110, 255]
                            zbytes = zcomp.compress(bar_arr.tobytes()) + zcomp.flush(zlib.Z_SYNC_FLUSH)

                            pkt = (
                                struct.pack("!BxH", 0, 3)
                                + struct.pack("!HHHHi", 0, 0, w, h, 0) + full_arr.tobytes()
                                + struct.pack("!HHHHiI", 0, 0, w, 20, 6, len(zbytes)) + zbytes
                                + struct.pack("!HHHHiHH", 10, 40, 40, 15, 1, 0, 0)
                            )
                            conn.sendall(pkt)
                            clip = b"REMOTE_VNC_CLIPBOARD_OK"
                            conn.sendall(struct.pack("!B3xI", 3, len(clip)) + clip)
                    elif mt == 4:  # KeyEvent
                        down, keysym = struct.unpack("!B2xI", _recv_exact(conn, 7))
                        recorded["keys"].append((down, keysym))
                    elif mt == 5:  # PointerEvent
                        mask, px, py = struct.unpack("!BHH", _recv_exact(conn, 5))
                        recorded["pointers"].append((mask, px, py))
                    elif mt == 6:  # ClientCutText
                        clen = struct.unpack("!3xI", _recv_exact(conn, 7))[0]
                        recorded["client_cut"] = _recv_exact(conn, clen).decode("latin-1")
            except Exception:
                pass
            finally:
                conn.close()

    th = threading.Thread(target=_worker, daemon=True)
    th.start()
    return port, recorded, lambda: (stop_evt.set(), srv.close())


def test_pure_python_rfb_vnc_session_auth_decode_input_and_memory_release() -> None:
    port, recorded, stop_srv = _start_mock_rfb_vnc_server("sec888")
    vnc = RfbVncSession(
        {"name": "Ubuntu GUI", "protocol": "vnc", "host": "127.0.0.1", "port": port, "password": "sec888"}
    )
    try:
        vnc.connect(timeout=4.0)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and (vnc.frames_received < 1 or not vnc.remote_clipboard):
            time.sleep(0.04)

        assert vnc.is_running is True
        assert (vnc.width, vnc.height) == (160, 100)
        assert vnc.desktop_name == "MTools-VNC-Test-Desktop"
        assert vnc.remote_clipboard == "REMOTE_VNC_CLIPBOARD_OK"

        # Verify JPEG data URI & decoded pixel colors (Zlib top bar + CopyRect region + Raw background)
        uri = vnc.get_jpeg_data_uri(quality=92)
        assert uri.startswith("data:image/jpeg;base64,")
        raw_jpg = base64.b64decode(uri.split(",", 1)[1])
        img = Image.open(io.BytesIO(raw_jpg)).convert("RGB")
        assert img.size == (160, 100)
        # CopyRect copied green bar (40, 200, 110) onto (10..50, 40..55)
        r_cp, g_cp, _ = img.getpixel((20, 45))
        assert g_cp > 150 and r_cp < 90

        # Send mouse click, text, Ctrl+Alt+Del & clipboard
        assert vnc.click_at(80, 50, button=1) is True
        assert vnc.send_text("A\n") is True
        assert vnc.send_combo([X11_KEYSYMS["Control_L"], X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Delete"]]) is True
        assert vnc.send_clipboard("LOCAL_CLIP_123") is True

        time.sleep(0.1)
        assert (1, 80, 50) in recorded["pointers"]
        assert (1, ord("A")) in recorded["keys"]
        assert (1, X11_KEYSYMS["Delete"]) in recorded["keys"]
        assert recorded["client_cut"] == "LOCAL_CLIP_123"
    finally:
        vnc.close()
        stop_srv()

    # Framebuffer numpy array must be released immediately upon close()
    assert vnc._fb is None
    assert f"vnc_rfb:{vnc.session_id}" not in AppLifecycleRegistry.active_keys()


def test_rdp_x224_nla_tls_certificate_inspector() -> None:
    # Generate ephemeral self-signed certificate simulating Windows Remote Desktop cert
    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "WIN-SERVER-2026")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(priv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1))
        .not_valid_after(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365))
        .sign(priv_key, hashes.SHA256())
    )

    tmp_d = Path(tempfile.mkdtemp(prefix="mt_rdp_cert_"))
    cert_p = tmp_d / "cert.pem"
    key_p = tmp_d / "key.pem"
    cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_p.write_bytes(
        priv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]

    def _rdp_server() -> None:
        try:
            conn, _ = srv.accept()
            conn.settimeout(3.0)
            req = conn.recv(64)
            assert req[:2] == b"\x03\x00"
            # Reply with X.224 CC (0xD0) + RDP_NEG_RSP (0x02, PROTOCOL_HYBRID=0x02)
            neg_rsp = struct.pack("<BBHI", 0x02, 0x00, 8, RDP_PROTO_HYBRID)
            cc_body = struct.pack("!BHHB", 0xD0, 0, 1, 0) + neg_rsp
            cc_pdu = bytes([len(cc_body)]) + cc_body
            tpkt = struct.pack("!BBH", 3, 0, 4 + len(cc_pdu)) + cc_pdu
            conn.sendall(tpkt)

            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert_p), keyfile=str(key_p))
            with ctx.wrap_socket(conn, server_side=True) as tls_c:
                time.sleep(0.05)
                tls_c.close()
        except Exception:
            pass
        finally:
            srv.close()

    threading.Thread(target=_rdp_server, daemon=True).start()
    try:
        res = inspect_rdp_endpoint("127.0.0.1", port, timeout=4.0)
        assert res["ok"] is True
        assert "NLA" in res["security_mode"]
        assert res["certificate"]["remote_computer_name"] == "WIN-SERVER-2026"
    finally:
        for p in (cert_p, key_p):
            p.unlink(missing_ok=True)
        os.rmdir(tmp_d)


def test_multi_tab_workspace_and_cross_tool_zero_leak_governance() -> None:
    page = _fake_page()
    cfg = ConfigService()
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_leak_audit_"))
    cfg.get_data_dir = lambda: tmp_dir

    # 1. RemoteManagerView multi-tab open, switch, UI detach on cleanup, and hub close_all
    hub = RemoteSessionHub.instance()
    hub.close_all()

    rm_view = RemoteManagerView(page, cfg)
    h_ssh = rm_view.service.save_host({"name": "prod-ssh", "protocol": "ssh", "host": "127.0.0.1", "port": 22})
    h_rdp = rm_view.service.save_host({"name": "win-rdp", "protocol": "rdp", "host": "127.0.0.1", "port": 3389})

    t1 = hub.open_tab(h_ssh, custom_ssh_argv=["/bin/echo", "hi"])
    t2 = hub.open_tab(h_rdp)
    assert len(hub.list_tabs()) == 2
    rm_view._switch_tab(t1.tab_id)
    assert hub.active_tab_id == t1.tab_id
    rm_view._switch_tab(t2.tab_id)
    assert hub.active_tab_id == t2.tab_id

    # View cleanup detaches all UI closures while keeping hub tabs intact until closed
    rm_view.cleanup()
    assert hub._view_notifier is None
    assert t1.ssh_session._ui_listener is None  # type: ignore[union-attr]
    hub.close_all()
    assert len(hub.list_tabs()) == 0

    # 2. Cross-tool direct jump in OthersView disposes previous sub-view immediately
    parent_box = ft.Container()
    ov = OthersView(page, cfg, parent_box)
    ov.open_tool("system_monitor")
    first_sub = ov.current_sub_view
    assert first_sub is not None and getattr(first_sub, "_disposed", False) is False
    ov.open_tool("unit_calc")
    assert getattr(first_sub, "_disposed", False) is True
    ov._restore_main_view()

    # 3. Cross-tool direct jump in DevToolsView disposes previous sub-view & clears attribute
    dv = DevToolsView(page, cfg, EncodingService(), parent_box)
    dv.open_tool("totp_tool")
    totp_sub = dv.totp_tool_view
    assert totp_sub is not None and getattr(totp_sub, "_disposed", False) is False
    dv.open_tool("jwt_tool")
    assert getattr(totp_sub, "_disposed", False) is True
    assert dv.totp_tool_view is None
    dv._back_to_main()

    # 4. AppLifecycleRegistry.shutdown_all() stops live local HTTP servers deterministically
    wh = WebhookCaptureServer()
    st = wh.start("127.0.0.1", 0)
    assert st["running"] is True and wh._server is not None
    AppLifecycleRegistry.shutdown_all()
    assert wh._server is None


def test_vnc_and_pty_key_event_translation() -> None:
    # VNC X11 keysym mapping (case-sensitive letters, shifted symbols, combos, F-keys, arrows)
    assert flet_key_event_to_vnc_keysyms("A", shift=False) == [ord("a")]
    assert flet_key_event_to_vnc_keysyms("A", shift=True) == [X11_KEYSYMS["Shift_L"], ord("A")]
    assert flet_key_event_to_vnc_keysyms("C", ctrl=True) == [X11_KEYSYMS["Control_L"], ord("c")]
    assert flet_key_event_to_vnc_keysyms("Tab", alt=True) == [X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Tab"]]
    assert flet_key_event_to_vnc_keysyms("Escape", ctrl=True, shift=True) == [
        X11_KEYSYMS["Control_L"],
        X11_KEYSYMS["Shift_L"],
        X11_KEYSYMS["Escape"],
    ]
    assert flet_key_event_to_vnc_keysyms("F5") == [X11_KEYSYMS["F5"]]
    assert flet_key_event_to_vnc_keysyms("Arrow Up") == [X11_KEYSYMS["Arrow Up"]]
    assert flet_key_event_to_vnc_keysyms("1", shift=True) == [X11_KEYSYMS["Shift_L"], ord("!")]
    assert flet_key_event_to_vnc_keysyms("Shift Left") == []

    # SSH POSIX PTY byte stream mapping
    assert flet_key_event_to_pty_bytes("C", ctrl=True) == b"\x03"
    assert flet_key_event_to_pty_bytes("L", ctrl=True) == b"\x0c"
    assert flet_key_event_to_pty_bytes("Arrow Up") == b"\x1b[A"
    assert flet_key_event_to_pty_bytes("Tab") == b"\t"
    assert flet_key_event_to_pty_bytes("Tab", shift=True) == b"\x1b[Z"
    assert flet_key_event_to_pty_bytes("Escape") == b"\x1b"
    assert flet_key_event_to_pty_bytes("V", shift=False) == b"v"
    assert flet_key_event_to_pty_bytes("V", shift=True) == b"V"


def test_remote_fullscreen_lifecycle_and_live_shortcut_forwarding() -> None:
    page = _fake_page()
    page.window.full_screen = False

    # Fake MainView shell to verify navigation rail & search FAB hide/restore without leaks
    fake_mv = MagicMock()
    fake_mv.navigation_container = ft.Container(visible=True)
    fake_mv.search_entry = ft.Container(visible=True)
    fake_mv.title_bar = ft.Container(visible=True)

    def _mv_set_fs(enabled: bool, *, os_fullscreen: bool = False, update: bool = True) -> None:
        fake_mv.navigation_container.visible = not enabled
        fake_mv.search_entry.visible = not enabled
        fake_mv.title_bar.visible = not (enabled and os_fullscreen)
        page.window.full_screen = bool(enabled and os_fullscreen)

    fake_mv.set_immersive_fullscreen = _mv_set_fs
    page._main_view = fake_mv

    cfg = ConfigService()
    tmp_dir = Path(tempfile.mkdtemp(prefix="mt_fs_hotkey_"))
    cfg.get_data_dir = lambda: tmp_dir

    hub = RemoteSessionHub.instance()
    hub.close_all()
    view = RemoteManagerView(page, cfg)

    h_vnc = view.service.save_host({"name": "desk-vnc", "protocol": "vnc", "host": "127.0.0.1", "port": 5901})
    h_ssh = view.service.save_host({"name": "node-ssh", "protocol": "ssh", "host": "127.0.0.1", "port": 22})
    t_vnc = hub.open_tab(h_vnc)
    t_ssh = hub.open_tab(h_ssh, custom_ssh_argv=["/bin/echo", "ok"])
    view._switch_tab(t_vnc.tab_id)

    # Mock active VNC session to capture forwarded shortcuts
    recorded_combos: list[list[int]] = []
    recorded_taps: list[int] = []
    t_vnc.vnc_session._running = True  # type: ignore[union-attr]
    t_vnc.vnc_session._sock = MagicMock()  # type: ignore[union-attr]
    t_vnc.vnc_session.send_combo = lambda ks: (recorded_combos.append(list(ks)), True)[1]  # type: ignore[union-attr]
    t_vnc.vnc_session.tap_key = lambda k: (recorded_taps.append(int(k)), True)[1]  # type: ignore[union-attr]

    def _evt(key: str, *, ctrl=False, alt=False, shift=False, meta=False) -> MagicMock:
        ev = MagicMock()
        ev.key = key
        ev.ctrl = ctrl
        ev.alt = alt
        ev.shift = shift
        ev.meta = meta
        return ev

    # 1. F11 enters OS + Immersive fullscreen, collapsing surrounding chrome
    assert view.handle_key_event(_evt("F11")) is True
    assert view._immersive_mode is True and view._os_fullscreen is True
    assert page.window.full_screen is True
    assert fake_mv.navigation_container.visible is False
    assert fake_mv.search_entry.visible is False
    assert fake_mv.title_bar.visible is False
    assert view.header_row.visible is False
    assert view.sidebar_panel.visible is False
    assert view.tab_header_bar.visible is False

    # 2. Escape is NOT hijacked by fullscreen — it goes straight to the remote VNC host!
    assert view.handle_key_event(_evt("Escape")) is True
    assert view._immersive_mode is True
    assert recorded_taps[-1] == X11_KEYSYMS["Escape"]

    # 3. Ctrl+C and Alt+Tab forward exact X11 Keysym combos to remote VNC host
    assert view.handle_key_event(_evt("C", ctrl=True)) is True
    assert recorded_combos[-1] == [X11_KEYSYMS["Control_L"], ord("c")]
    assert view.handle_key_event(_evt("Tab", alt=True)) is True
    assert recorded_combos[-1] == [X11_KEYSYMS["Alt_L"], X11_KEYSYMS["Tab"]]

    # 4. Focusing a local input field pauses raw VNC key capture cleanly
    view._local_input_focused = True
    assert view.handle_key_event(_evt("A")) is False
    view._local_input_focused = False
    assert view.handle_key_event(_evt("A")) is True
    assert recorded_taps[-1] == ord("a")

    # 5. Ctrl+Shift+] cycles tabs directly inside fullscreen mode
    assert view.handle_key_event(_evt("]", ctrl=True, shift=True)) is True
    assert hub.active_tab_id == t_ssh.tab_id

    # 6. Disposing RemoteManagerView while in fullscreen deterministically restores all global UI chrome
    view.cleanup()
    assert page.window.full_screen is False
    assert fake_mv.navigation_container.visible is True
    assert fake_mv.search_entry.visible is True
    assert fake_mv.title_bar.visible is True
    hub.close_all()
