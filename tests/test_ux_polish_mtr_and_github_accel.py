# -*- coding: utf-8 -*-
"""针对肌肉记忆交互升级、零依赖 MTR 路由追踪与免证书 GitHub 智能加速的端到端测试。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import socket
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft

from components.tool_search import ToolInfo, ToolSearchDialog
from mcp_server.action_guides import TOOL_GUIDES
from mcp_server.capabilities import CAPABILITIES, all_tool_count
from mcp_server.handlers import call_handler
from mcp_server.register_dev import register as register_dev_mcp
from mcp_server.runtime import init_runtime
from mcp_server.tool_ids import TOOL_ID_MAP
from services.config_service import ConfigService
from services.github_accel_service import (
    HOSTS_MARK_END,
    HOSTS_MARK_START,
    GithubAccelService,
    LocalGithubAccelProxy,
)
from services.mtr_service import HopStat, MtrService, MtrSession, parse_target_host_port
from services.platform_productivity_service import ClipboardHistoryService
from utils.tool_metadata import clear_registry, get_all_tools
from utils.tool_registry import register_all_tools
from views.dev_tools.crypto_tool_view import CryptoToolView
from views.dev_tools.encoder_decoder_view import EncoderDecoderView
from views.dev_tools.format_convert_view import FormatConvertView
from views.dev_tools.github_accel_view import GithubAccelView
from views.dev_tools.jwt_tool_view import JwtToolView
from views.dev_tools.mtr_tool_view import MtrToolView
from views.dev_tools.regex_tester_view import RegexTesterView
from views.others.snippet_vault_view import SnippetVaultView


def _fake_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.theme_mode = ft.ThemeMode.DARK
    p.width = 1100.0
    p.height = 760.0
    p.window = MagicMock()
    p.window.width = 1100
    p.window.height = 760
    return p


def test_zero_new_dependencies_and_157_tools_wired() -> None:
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    forbidden = ("icmplib", "scapy", "ping3", "mitmproxy", "pymtr", "fastgithub")
    for pkg in forbidden:
        assert pkg not in pyproject

    cfg = ConfigService()
    init_runtime(cfg)
    clear_registry()
    register_all_tools()

    class _DummyMcp:
        def tool(self, **_kw):
            return lambda fn: fn

    register_dev_mcp(_DummyMcp())

    all_tools = get_all_tools()
    assert len(all_tools) == 169
    assert len(TOOL_ID_MAP) == 169
    assert all_tool_count() == 169

    for tid in ("dev.mtr_tool", "dev.github_accel"):
        assert tid in {t.tool_id for t in all_tools}
        assert tid in TOOL_ID_MAP
        assert tid in TOOL_GUIDES

    dev_actions = CAPABILITIES["mtools_dev"]["actions"]
    assert "mtr_tool" in dev_actions
    assert "github_accel" in dev_actions

    # Exercise MCP handlers
    gh_res = json.loads(
        call_handler(
            "mtools_dev",
            action="github_accel",
            gh_op="convert_url",
            url="https://github.com/cli/cli/blob/trunk/README.md",
        )
    )
    assert gh_res["ok"] is True
    assert any("raw.githubusercontent.com" in v["value"] for v in gh_res["variants"])


def test_command_palette_keyboard_navigation_and_smart_payload_routing() -> None:
    page = _fake_page()
    cfg = MagicMock()
    saved: dict = {"search_history": [], "tool_usage_count": {}}
    cfg.get_config_value.side_effect = lambda k, d=None: list(saved[k]) if isinstance(saved.get(k), list) else dict(saved.get(k, d or {}))
    cfg.set_config_value.side_effect = lambda k, v: saved.__setitem__(k, v)

    launched: list[str] = []
    tools = [
        ToolInfo("JWT 工具", "解析和校验 JWT", "开发工具", ["jwt", "token"], "KEY", lambda: launched.append("jwt")),
        ToolInfo("GitHub 加速", "本地 DoH+TLS 加速", "开发工具", ["github", "fastgithub"], "ROCKET", lambda: launched.append("gh")),
        ToolInfo("MTR 路由追踪", "逐跳丢包诊断", "开发工具", ["mtr", "traceroute"], "ALT_ROUTE", lambda: launched.append("mtr")),
    ]
    dlg = ToolSearchDialog(page, tools, config_service=cfg)

    # 1. Typing partial characters must NOT pollute search_history
    for partial in ("g", "gi", "github"):
        dlg.search_field.value = partial
        dlg._on_search_change(None)
    assert saved["search_history"] == []

    # 2. Pressing Enter launches top match and saves final query once
    dlg._on_submit(None)
    assert launched == ["gh"]
    assert saved["search_history"] == ["github"]

    # 3. Arrow Down / Up cycles selection cleanly
    dlg.search_field.value = ""
    dlg._on_search_change(None)
    assert dlg._selected_index == 0
    evt_down = MagicMock(key="Arrow Down")
    assert dlg.handle_key_event(evt_down) is True
    assert dlg._selected_index == 1
    evt_up = MagicMock(key="Arrow Up")
    assert dlg.handle_key_event(evt_up) is True
    assert dlg._selected_index == 0

    # 4. Pasting a GitHub URL surfaces smart direct-handoff action at index 0
    smart = ClipboardHistoryService.detect_smart_actions("https://github.com/torvalds/linux.git")
    assert any(it["tool_id"] == "dev.github_accel" for it in smart)


def _make_hs256_jwt(payload: dict, secret: str) -> str:
    hdr = {"alg": "HS256", "typ": "JWT"}
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
    h_seg = b64(json.dumps(hdr, separators=(",", ":")).encode("utf-8"))
    p_seg = b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), f"{h_seg}.{p_seg}".encode("ascii"), hashlib.sha256).digest()
    return f"{h_seg}.{p_seg}.{b64(sig)}"


def test_muscle_memory_dev_and_snippet_ux_upgrades() -> None:
    page = _fake_page()

    # 1. JWT auto-decode, exp pill, HS256 verify & resign
    jwt_view = JwtToolView(page)
    future_exp = int(time.time()) + 7200
    tok = _make_hs256_jwt({"sub": "u_1001", "role": "admin", "exp": future_exp}, "mtools-secret")
    jwt_view.apply_handoff_text(tok)
    assert "u_1001" in (jwt_view.payload_output.current.value or "")

    jwt_view.secret_input.current.value = "mtools-secret"
    jwt_view._parse_jwt(None, quiet=True)
    sig_label = jwt_view.sig_pill.content.value
    assert "验签通过" in sig_label

    # Modify payload and re-sign
    jwt_view.payload_output.current.value = json.dumps({"sub": "u_2002", "role": "superadmin", "exp": future_exp})
    jwt_view._resign_jwt(None)
    new_tok = jwt_view.jwt_input.current.value or ""
    assert new_tok != tok and new_tok.count(".") == 2

    # 2. EncoderDecoder live convert & output->input loopback
    enc_view = EncoderDecoderView(page)
    enc_view.input_text.current.value = "Hello MTools"
    enc_view._on_convert(None, quiet=True)
    assert (enc_view.output_text.current.value or "").strip() == "SGVsbG8gTVRvb2xz"
    enc_view._use_output_as_input(None)
    assert enc_view.input_text.current.value == "SGVsbG8gTVRvb2xz"

    # 3. FormatConvert auto-detect JSON -> YAML
    fmt_view = FormatConvertView(page)
    fmt_view.source_format.current.value = "XML"
    fmt_view.target_format.current.value = "YAML"
    fmt_view.input_text.current.value = '{"service": "mtools", "port": 8765}'
    fmt_view._on_input_change(None)
    assert fmt_view.source_format.current.value == "JSON"
    assert "mtools" in (fmt_view.output_text.current.value or "")

    # 4. Crypto live SHA256 + uppercase switch
    crypto_view = CryptoToolView(page)
    crypto_view.algorithm.current.value = "SHA256"
    crypto_view.input_text.current.value = "abc"
    crypto_view.upper_switch.value = True
    crypto_view._process(True, quiet=True)
    assert (crypto_view.output_text.current.value or "").startswith("BA7816BF")

    # 5. RegexTester presets + live $1 replacement preview
    rx_view = RegexTesterView(page)
    rx_view.regex_input.current.value = r"(\w+)@(\w+\.\w+)"
    rx_view.test_text.current.value = "contact dev@mtools.io now"
    rx_view.replace_input.current.value = "[$1 at $2]"
    rx_view._on_test()
    assert "1 项匹配" in rx_view.match_badge_slot.content.content.value
    repl_card = rx_view.match_results.current.controls[0]
    assert "[dev at mtools.io]" in repl_card.content.controls[1].value

    # 6. SnippetVault {{var}} extraction & rendering
    sv = SnippetVaultView(page, ConfigService())
    cmd = "ssh -p {{port}} {{user}}@{{host}}"
    assert sv._extract_vars(cmd) == ["port", "user", "host"]
    sv._var_values = {"port": "2222", "user": "ubuntu", "host": "10.0.0.8"}
    assert sv._render_with_vars(cmd) == "ssh -p 2222 ubuntu@10.0.0.8"


def test_mtr_service_session_diagnosis_and_view() -> None:
    assert parse_target_host_port("https://github.com/cli/cli") == ("github.com", 443)
    assert parse_target_host_port("http://example.com/test") == ("example.com", 80)
    assert parse_target_host_port("127.0.0.1:18080") == ("127.0.0.1", 18080)

    # Spin up local TCP listener to test real TCP MTR session deterministically
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    stop_flag = False

    def _accept_loop() -> None:
        srv.settimeout(0.2)
        while not stop_flag:
            try:
                conn, _ = srv.accept()
                conn.close()
            except Exception:
                pass

    t = threading.Thread(target=_accept_loop, daemon=True)
    t.start()
    try:
        sess = MtrSession(f"127.0.0.1:{port}", mode="tcp", resolve_ptr=False)
        for _ in range(3):
            snap = sess.run_cycle()
        assert snap["rounds"] == 3
        assert len(snap["hops"]) == 1
        dest = snap["hops"][0]
        assert dest["loss_percent"] == 0.0
        assert dest["sent"] == 3 and dest["received"] == 3
        assert "MTools MTR Report" in snap["report_text"]
    finally:
        stop_flag = True
        srv.close()

    # Smart diagnosis: intermediate router ICMP rate limiting vs real end-to-end loss
    h1 = HopStat(hop=1, ip="192.168.1.1")
    h2 = HopStat(hop=2, ip="100.64.0.1")
    h3 = HopStat(hop=3, ip="140.82.113.4")
    for i in range(4):
        h1.record(2.1)
        h2.record(8.0 if i % 2 == 0 else None)  # 50% intermediate ICMP drop
        h3.record(68.5)  # 0% destination loss (+60ms jump)
    diag_ok = MtrService.diagnose_hops([h1.to_dict(), h2.to_dict(), h3.to_dict()])
    assert diag_ok["tone"] == "success"
    assert "ICMP 限速" in diag_ok["summary"]
    assert "跃升" in diag_ok["summary"]

    h_bad = HopStat(hop=4, ip="203.0.113.9")
    for i in range(4):
        h_bad.record(120.0 if i == 0 else None)  # 75% real loss at destination
    diag_err = MtrService.diagnose_hops([h1.to_dict(), h_bad.to_dict()])
    assert diag_err["tone"] == "error"

    # View snapshot rendering
    mtr_view = MtrToolView(_fake_page())
    mtr_view._apply_snapshot(
        {
            "host": "github.com",
            "target_ip": "140.82.113.4",
            "mode": "icmp",
            "port": 443,
            "rounds": 4,
            "hops": [h1.to_dict(), h2.to_dict(), h3.to_dict()],
            "diagnosis": diag_ok,
            "report_text": MtrService.format_ascii_report("github.com", "140.82.113.4", [h1.to_dict(), h3.to_dict()]),
        }
    )
    assert len(mtr_view.kpi_row.controls) == 5
    assert len(mtr_view.hops_col.controls) == 3
    mtr_view.cleanup()


class _DemoHttpHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        payload = f"MTOOLS_GATEWAY_OK:{self.path}".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):  # noqa: A002
        return


def test_github_accel_proxy_tunnel_gateway_hosts_and_url_converter() -> None:
    # 1. Start a local target HTTP server simulating an upstream clean GitHub edge IP
    class _ThreadedTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    upstream = _ThreadedTCPServer(("127.0.0.1", 0), _DemoHttpHandler)
    up_port = upstream.server_address[1]
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()

    # 2. Start LocalGithubAccelProxy resolving github.com -> 127.0.0.1 (root-CA-free!)
    proxy = LocalGithubAccelProxy(ip_resolver=lambda _host: "127.0.0.1")
    try:
        st = proxy.start("127.0.0.1", 0)
        assert st["running"] is True
        p_port = st["port"]

        # Test Mode A: HTTP CONNECT tunnel (used by git clone / curl -x / HTTPS clients)
        with socket.create_connection(("127.0.0.1", p_port), timeout=4.0) as s:
            s.sendall(f"CONNECT github.com:{up_port} HTTP/1.1\r\nHost: github.com:{up_port}\r\n\r\n".encode("ascii"))
            resp_hdr = b""
            while b"\r\n\r\n" not in resp_hdr:
                resp_hdr += s.recv(1024)
            assert b"200 Connection Established" in resp_hdr

            # Now tunnel an HTTP GET directly through the established TCP pipe
            s.sendall(b"GET /repo.git/info/refs HTTP/1.1\r\nHost: github.com\r\nConnection: close\r\n\r\n")
            tunneled = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                tunneled += chunk
            assert b"MTOOLS_GATEWAY_OK:/repo.git/info/refs" in tunneled

        # Test Mode B: Local URL prefix gateway (GET /http://127.0.0.1:<up_port>/release.zip)
        with socket.create_connection(("127.0.0.1", p_port), timeout=4.0) as s2:
            s2.sendall(
                f"GET /http://127.0.0.1:{up_port}/release.zip HTTP/1.1\r\nHost: 127.0.0.1:{p_port}\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            gw_resp = b""
            while True:
                chunk = s2.recv(4096)
                if not chunk:
                    break
                gw_resp += chunk
            assert b"200 OK" in gw_resp
            assert b"MTOOLS_GATEWAY_OK:/release.zip" in gw_resp

        time.sleep(0.05)
        stats_after = proxy.get_stats()
        assert stats_after["total_requests"] >= 2
        assert stats_after["bytes_down"] > 0
        assert len(proxy.get_logs()) >= 2
    finally:
        proxy.stop()
        upstream.shutdown()
        upstream.server_close()

    # 3. Hosts marker non-destructive merge & clean removal
    orig_hosts = "127.0.0.1 localhost\n::1 localhost\n10.0.0.5 intranet.local\n"
    block_v1 = GithubAccelService.build_hosts_block(
        [{"domain": "github.com", "ok": True, "best_ip": "140.82.113.4"}]
    )
    merged_v1 = GithubAccelService.merge_hosts_content(orig_hosts, block_v1)
    assert "10.0.0.5 intranet.local" in merged_v1
    assert HOSTS_MARK_START in merged_v1 and "140.82.113.4" in merged_v1

    block_v2 = GithubAccelService.build_hosts_block(
        [{"domain": "github.com", "ok": True, "best_ip": "20.205.243.166"}]
    )
    merged_v2 = GithubAccelService.merge_hosts_content(merged_v1, block_v2)
    assert merged_v2.count(HOSTS_MARK_START) == 1
    assert merged_v2.count(HOSTS_MARK_END) == 1
    assert "140.82.113.4" not in merged_v2
    assert "20.205.243.166" in merged_v2

    cleaned = GithubAccelService.merge_hosts_content(merged_v2, "")
    assert HOSTS_MARK_START not in cleaned
    assert "10.0.0.5 intranet.local" in cleaned

    # 4. SSH git@... and Blob -> Raw URL acceleration converter
    conv = GithubAccelService.convert_github_url("git@github.com:anthropics/courses.git", local_proxy_url="http://127.0.0.1:18443")
    assert conv["https_url"] == "https://github.com/anthropics/courses.git"
    assert any("git -c http.proxy=http://127.0.0.1:18443 clone" in v["value"] for v in conv["variants"])

    # 5. View handoff & tab switch
    gh_view = GithubAccelView(_fake_page())
    gh_view.apply_handoff_text("https://github.com/cli/cli/blob/trunk/README.md")
    assert gh_view._active_tab == "links"
    assert len(gh_view.url_variants_col.controls) >= 4
    gh_view.cleanup()
