# -*- coding: utf-8 -*-
"""实时交互优化与 6 款零新增依赖工具（MCP 调试台 / 系统监控 / Docker 面板 / HAR 分析 / MQTT 客户端 / PPT与电子书）端到端测试。"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

from mcp_server.capabilities import all_tool_count
from mcp_server.handlers import call_handler
from mcp_server.register_dev import register as register_dev_mcp
from mcp_server.register_others import register_handlers_only as register_others_mcp
from mcp_server.runtime import init_runtime
from mcp_server.tool_ids import TOOL_ID_MAP
from services.config_service import ConfigService
from services.dev_advanced_service import OpenApiMockServer
from services.dev_pro_service import LocalStaticServer, WebhookCaptureServer
from services.docker_panel_service import DockerPanelService, demux_docker_log_stream
from services.har_analyzer_service import HarAnalyzerService
from services.mcp_inspector_service import McpInspectorService
from services.mqtt_client_service import (
    MqttClientService,
    MqttLiveSession,
    decode_mqtt_utf8,
    encode_mqtt_utf8,
    encode_mqtt_varint,
    mqtt_topic_matches,
    read_mqtt_packet,
)
from services.pptx_epub_service import PptxEpubService
from services.system_monitor_service import SystemMonitorService
from utils.tool_metadata import get_all_tools
from utils.tool_registry import register_all_tools


def test_zero_new_third_party_dependencies_in_pyproject() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    toml_text = (repo_root / "pyproject.toml").read_text(encoding="utf-8").lower()
    forbidden = ("paho-mqtt", "aiomqtt", "docker", "python-pptx", "ebooklib", "haralyzer")
    for pkg in forbidden:
        assert pkg not in toml_text, f"禁止在 pyproject.toml 中引入额外第三方包: {pkg}"


def test_registry_and_mcp_155_tools_wired(tmp_path: Path) -> None:
    cfg = ConfigService()
    init_runtime(cfg)
    register_all_tools()

    class _DummyMcp:
        def tool(self):
            return lambda fn: fn

    register_dev_mcp(_DummyMcp())
    register_others_mcp()

    tools = get_all_tools()
    assert len(tools) == 169
    assert len(TOOL_ID_MAP) == 169
    assert all_tool_count() == 169

    expected_new = {
        "dev.mcp_inspector",
        "dev.docker_panel",
        "dev.har_analyzer",
        "dev.mqtt_client",
        "others.system_monitor",
        "others.pptx_epub_tool",
    }
    reg_ids = {t.tool_id for t in tools}
    assert expected_new.issubset(reg_ids)
    assert expected_new.issubset(set(TOOL_ID_MAP.keys()))


def test_realtime_server_on_event_and_hot_reload(tmp_path: Path) -> None:
    # 1. WebhookCaptureServer 实时回调
    wh_hits: list[int] = []
    wh = WebhookCaptureServer()
    wh.on_event = lambda *_: wh_hits.append(1)
    wh.mock_status = 201
    wh.mock_body = '{"accepted":true}'
    wh_info = wh.start(host="127.0.0.1", port=0)
    url = wh_info["url"]
    try:
        req = urllib.request.Request(f"{url}/order/paid", data=b'{"id":42}', method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 201
        time.sleep(0.05)
        assert len(wh_hits) == 1
        assert wh.get_records()[0]["path"].endswith("/order/paid")
    finally:
        wh.stop()

    # 2. LocalStaticServer 实时访问日志回调
    (tmp_path / "hello.txt").write_text("hi mtools", encoding="utf-8")
    st_hits: list[int] = []
    srv = LocalStaticServer()
    srv.on_event = lambda *_: st_hits.append(1)
    s_info = srv.start(tmp_path, host="127.0.0.1", port=0)
    s_url = s_info["local_url"].rstrip("/")
    try:
        with urllib.request.urlopen(f"{s_url}/hello.txt", timeout=3) as resp:
            assert resp.read() == b"hi mtools"
        time.sleep(0.05)
        assert len(st_hits) >= 1
        assert srv.get_access_logs()[0]["status"] == 200
    finally:
        srv.stop()

    # 3. OpenApiMockServer 运行中热重载路由 + 实时命中回调
    spec_v1 = json.dumps(
        {
            "openapi": "3.0.0",
            "paths": {
                "/v1/ping": {
                    "get": {
                        "responses": {
                            "200": {
                                "content": {
                                    "application/json": {
                                        "schema": {"type": "object", "properties": {"pong": {"type": "integer", "example": 1}}}
                                    }
                                }
                            }
                        }
                    }
                }
            },
        }
    )
    mock_hits: list[int] = []
    mock = OpenApiMockServer()
    mock.on_event = lambda *_: mock_hits.append(1)
    m_info = mock.start(spec_v1, port=0)
    try:
        base = m_info["url"].rstrip("/")
        with urllib.request.urlopen(f"{base}/v1/ping", timeout=3) as r1:
            assert json.loads(r1.read())["pong"] == 1

        spec_v2 = json.dumps(
            {
                "openapi": "3.0.0",
                "paths": {
                    "/v2/hot": {
                        "get": {
                            "responses": {
                                "200": {
                                    "content": {
                                        "application/json": {
                                            "schema": {"type": "object", "properties": {"hot": {"type": "string", "example": "reloaded"}}}
                                        }
                                    }
                                }
                            }
                        }
                    }
                },
            }
        )
        assert mock.reload_routes(spec_v2) == 1
        with urllib.request.urlopen(f"{base}/v2/hot", timeout=3) as r2:
            assert json.loads(r2.read())["hot"] == "reloaded"
        time.sleep(0.05)
        assert len(mock_hits) == 2
        assert len(mock.get_access_logs()) == 2
    finally:
        mock.stop()


def test_mcp_inspector_stdio_server_and_schema_coercion(tmp_path: Path) -> None:
    server_py = tmp_path / "mini_mcp_server.py"
    server_py.write_text(
        """# -*- coding: utf-8 -*-
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("MiniTestMCP")

@mcp.tool()
def calc_sum(a: int, b: float = 1.5, verbose: bool = False) -> str:
    \"\"\"Add two numbers.\"\"\"
    total = a + b
    return f"sum={total}" if verbose else str(total)

@mcp.resource("config://app/version")
def get_version() -> str:
    return "v9.9.0"

@mcp.prompt()
def code_review(lang: str = "python") -> str:
    return f"Please review this {lang} snippet."

if __name__ == "__main__":
    mcp.run(transport="stdio")
""",
        encoding="utf-8",
    )

    svc = McpInspectorService(store_path=tmp_path / "mcp_profiles.dat")
    saved = svc.save_profile(
        {
            "name": "Local Stdio Test",
            "transport": "stdio",
            "command_line": f"{shlex.quote(sys.executable) if 'shlex' in globals() else sys.executable} {server_py}",
        }
    )
    assert len(svc.list_profiles()) == 1

    cfg = {"transport": "stdio", "command_line": f'"{sys.executable}" "{server_py}"'}
    info = svc.inspect_server(cfg, timeout=15.0)
    assert info["ok"] is True
    tool_names = [t["name"] for t in info["tools"]]
    assert "calc_sum" in tool_names

    t_meta = next(t for t in info["tools"] if t["name"] == "calc_sum")
    coerced = svc.coerce_form_values(
        t_meta["form_fields"],
        {"a": "10", "b": "2.5", "verbose": True},
    )
    assert coerced == {"a": 10, "b": 2.5, "verbose": True}

    call_res = svc.call_tool(cfg, "calc_sum", coerced, timeout=15.0)
    assert call_res["ok"] is True
    assert "sum=12.5" in call_res["text"]

    res_read = asyncio.run(svc.read_resource_async(cfg, "config://app/version", timeout=15.0))
    assert "v9.9.0" in res_read["text"]

    prompt_res = asyncio.run(svc.get_prompt_async(cfg, "code_review", {"lang": "rust"}, timeout=15.0))
    assert "rust" in prompt_res["text"]
    assert svc.delete_profile(saved["id"]) is True


def test_mqtt_311_real_loopback_broker_pubsub_end_to_end(tmp_path: Path) -> None:
    """启动真实本地 TCP MQTT 3.1.1 微型 Broker，端到端验证握手、订阅、QoS 0/1 发布、通配符匹配与重连断开。"""
    broker_ready = threading.Event()
    broker_port_box: list[int] = []
    stop_broker = threading.Event()

    def _run_mini_broker() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        clients: set[asyncio.StreamWriter] = set()

        async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            clients.add(writer)
            try:
                while not stop_broker.is_set():
                    hdr, body = await read_mqtt_packet(reader)
                    ptype = hdr >> 4
                    flags = hdr & 0x0F
                    if ptype == 1:  # CONNECT -> CONNACK
                        writer.write(b"\x20\x02\x00\x00")
                        await writer.drain()
                    elif ptype == 8:  # SUBSCRIBE -> SUBACK
                        pid = body[:2]
                        req_qos = body[-1] if len(body) >= 3 else 0
                        writer.write(b"\x90\x03" + pid + bytes([min(1, req_qos)]))
                        await writer.drain()
                    elif ptype == 10:  # UNSUBSCRIBE -> UNSUBACK
                        writer.write(b"\xb0\x02" + body[:2])
                        await writer.drain()
                    elif ptype == 3:  # PUBLISH -> PUBACK (if QoS 1) + 广播转发给订阅客户端
                        qos = (flags >> 1) & 0x03
                        topic, pos = decode_mqtt_utf8(body, 0)
                        if qos == 1:
                            pid = body[pos : pos + 2]
                            pos += 2
                            writer.write(b"\x40\x02" + pid)
                            await writer.drain()
                        payload = body[pos:]
                        fwd_body = encode_mqtt_utf8(topic) + payload
                        fwd_pkt = b"\x30" + encode_mqtt_varint(len(fwd_body)) + fwd_body
                        for peer in list(clients):
                            peer.write(fwd_pkt)
                            await peer.drain()
                    elif ptype == 12:  # PINGREQ -> PINGRESP
                        writer.write(b"\xd0\x00")
                        await writer.drain()
                    elif ptype == 14:  # DISCONNECT
                        break
            except Exception:
                pass
            finally:
                clients.discard(writer)
                try:
                    writer.close()
                except Exception:
                    pass

        async def _serve() -> None:
            srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
            sock_port = srv.sockets[0].getsockname()[1]
            broker_port_box.append(sock_port)
            broker_ready.set()
            while not stop_broker.is_set():
                await asyncio.sleep(0.05)
            srv.close()
            await srv.wait_closed()

        loop.run_until_complete(_serve())
        loop.close()

    t = threading.Thread(target=_run_mini_broker, daemon=True)
    t.start()
    assert broker_ready.wait(timeout=5.0)
    bport = broker_port_box[0]

    events: list[dict] = []
    sess = MqttLiveSession(on_event=lambda ev: events.append(ev))
    try:
        conn_info = sess.connect(host="127.0.0.1", port=bport, client_id="pytest-mqtt", keepalive=10)
        assert conn_info["ok"] is True
        assert sess.is_connected is True

        sub_res = sess.subscribe("factory/+/temp", qos=1)
        assert sub_res["granted_qos"] == 1
        assert mqtt_topic_matches("factory/+/temp", "factory/lineA/temp") is True
        assert mqtt_topic_matches("factory/+/temp", "factory/lineA/humidity") is False

        sess.publish("factory/lineA/temp", '{"c": 26.4}', qos=1)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            in_msgs = [m for m in sess.get_messages() if m["direction"] == "in"]
            if in_msgs:
                break
            time.sleep(0.05)

        in_msgs = [m for m in sess.get_messages() if m["direction"] == "in"]
        assert len(in_msgs) >= 1
        assert in_msgs[0]["topic"] == "factory/lineA/temp"
        assert "26.4" in in_msgs[0]["payload"]
        assert sess.get_subscriptions()[0]["count"] >= 1

        sess.unsubscribe("factory/+/temp")
        assert sess.get_subscriptions() == []

        # 验证无状态单次发布与档案加密存储
        msvc = MqttClientService(store_path=tmp_path / "mqtt.dat")
        prof = msvc.save_profile({"name": "Loopback", "host": "127.0.0.1", "port": bport})
        assert len(msvc.list_profiles()) == 1
        once = msvc.publish_once(host="127.0.0.1", port=bport, topic="demo/once", payload="ping", qos=1)
        assert once["ok"] is True
        assert msvc.delete_profile(prof["id"]) is True
    finally:
        sess.disconnect()
        stop_broker.set()
        t.join(timeout=2.0)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX仅在类Unix平台测试")
def test_docker_panel_unix_socket_and_log_demux() -> None:
    # 1. 验证 8 字节多路复用日志解包
    f1 = b"2026-12-05 INFO boot ok\n"
    f2 = b"2026-12-05 WARN cache miss\n"
    mux_raw = (
        bytes([1, 0, 0, 0]) + struct.pack(">I", len(f1)) + f1
        + bytes([2, 0, 0, 0]) + struct.pack(">I", len(f2)) + f2
    )
    demuxed = demux_docker_log_stream(mux_raw)
    assert "INFO boot ok" in demuxed and "WARN cache miss" in demuxed

    # 2. 启动真实本地 AF_UNIX Docker Engine 模拟端点（使用短路径满足 macOS 104 字节 sun_path 限制）
    sock_dir = tempfile.mkdtemp(prefix="mtdk_")
    sock_path = os.path.join(sock_dir, "d.sock")

    class _DockerMockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path == "/version":
                self._send_json(200, {"Version": "27.4.0", "ApiVersion": "1.47", "Os": "linux", "Arch": "arm64"})
            elif self.path.startswith("/containers/json"):
                self._send_json(
                    200,
                    [
                        {
                            "Id": "a1b2c3d4e5f60000",
                            "Names": ["/redis-dev"],
                            "Image": "redis:7-alpine",
                            "State": "running",
                            "Status": "Up 2 hours",
                            "Ports": [{"PublicPort": 6379, "PrivatePort": 6379, "Type": "tcp"}],
                            "Created": 1733400000,
                        }
                    ],
                )
            elif self.path == "/images/json":
                self._send_json(200, [{"Id": "sha256:998877665544", "RepoTags": ["redis:7-alpine"], "Size": 41943040, "Created": 1733300000}])
            elif self.path == "/containers/a1b2c3d4e5f6/json":
                self._send_json(
                    200,
                    {
                        "Id": "a1b2c3d4e5f60000",
                        "Name": "/redis-dev",
                        "State": {"Status": "running", "Running": True},
                        "Config": {"Image": "redis:7-alpine", "Env": ["TZ=Asia/Shanghai"]},
                        "NetworkSettings": {"IPAddress": "172.17.0.2", "Ports": {"6379/tcp": [{"HostIp": "0.0.0.0", "HostPort": "6379"}]}},
                        "Mounts": [{"Source": "/data/redis", "Destination": "/data", "RW": True}],
                    },
                )
            elif self.path.startswith("/containers/a1b2c3d4e5f6/stats"):
                self._send_json(
                    200,
                    {
                        "cpu_stats": {"cpu_usage": {"total_usage": 250_000_000}, "system_cpu_usage": 10_000_000_000, "online_cpus": 4},
                        "precpu_stats": {"cpu_usage": {"total_usage": 200_000_000}, "system_cpu_usage": 9_000_000_000},
                        "memory_stats": {"usage": 52_428_800, "limit": 1_073_741_824, "stats": {"inactive_file": 2_428_800}},
                    },
                )
            elif self.path.startswith("/containers/a1b2c3d4e5f6/logs"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(mux_raw)
            else:
                self._send_json(404, {"message": "not found"})

        def do_POST(self):
            self._send_json(204, {})

        def _send_json(self, code: int, obj: object) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv_sock.bind(sock_path)
    srv_sock.listen(5)
    stop_flag = False

    def _accept_loop() -> None:
        srv_sock.settimeout(0.2)
        while not stop_flag:
            try:
                conn, _ = srv_sock.accept()
                _DockerMockHandler(conn, ("local", 0), None)
                conn.close()
            except socket.timeout:
                continue
            except Exception:
                break

    th = threading.Thread(target=_accept_loop, daemon=True)
    th.start()
    try:
        dsvc = DockerPanelService(socket_path=sock_path)
        st = dsvc.probe_status()
        assert st["available"] is True
        assert st["version"] == "27.4.0"

        containers = dsvc.list_containers()
        assert len(containers) == 1
        assert containers[0]["name"] == "redis-dev"

        images = dsvc.list_images()
        assert images[0]["repo_tag"] == "redis:7-alpine"

        detail = dsvc.inspect_container("a1b2c3d4e5f6")
        assert detail["stats"]["cpu_percent"] == 20.0
        assert detail["ip_address"] == "172.17.0.2"

        logs = dsvc.get_container_logs("a1b2c3d4e5f6", tail=50)
        assert "INFO boot ok" in logs
        assert dsvc.container_action("a1b2c3d4e5f6", "restart")["ok"] is True
    finally:
        stop_flag = True
        srv_sock.close()
        th.join(timeout=1.5)
        try:
            os.unlink(sock_path)
            os.rmdir(sock_dir)
        except OSError:
            pass


def test_har_analyzer_waterfall_curl_and_redaction(tmp_path: Path) -> None:
    sample_har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "DevTools"},
            "entries": [
                {
                    "startedDateTime": "2026-12-05T12:00:00.000Z",
                    "time": 120.5,
                    "request": {
                        "method": "POST",
                        "url": "https://api.example.com/v1/login?access_token=secret123&lang=zh",
                        "headers": [
                            {"name": "Authorization", "value": "Bearer super-secret-jwt"},
                            {"name": "Cookie", "value": "sid=abcdef"},
                            {"name": "Content-Type", "value": "application/json"},
                        ],
                        "queryString": [
                            {"name": "access_token", "value": "secret123"},
                            {"name": "lang", "value": "zh"},
                        ],
                        "postData": {
                            "mimeType": "application/json",
                            "text": '{"username":"alice","password":"myPassword!"}',
                        },
                    },
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Set-Cookie", "value": "sid=abcdef"}],
                        "content": {"size": 64, "mimeType": "application/json", "text": '{"ok":true}'},
                        "_transferSize": 256,
                    },
                    "timings": {"dns": 10, "connect": 20, "ssl": 15, "send": 2, "wait": 75.5, "receive": 13},
                },
                {
                    "startedDateTime": "2026-12-05T12:00:00.200Z",
                    "time": 780.0,
                    "request": {"method": "GET", "url": "https://cdn.example.com/report", "headers": []},
                    "response": {"status": 502, "headers": [], "content": {"size": 12, "mimeType": "text/plain", "text": "Bad Gateway"}},
                    "timings": {"wait": 760, "receive": 20},
                },
            ],
        }
    }
    har_file = tmp_path / "sample.har"
    har_file.write_text(json.dumps(sample_har), encoding="utf-8")

    res = HarAnalyzerService.analyze_har(har_file)
    assert res["summary"]["total_requests"] == 2
    assert res["summary"]["slow_count"] == 1
    assert res["summary"]["error_count"] == 1

    slow_only = HarAnalyzerService.filter_entries(res["entries"], status_filter="slow")
    assert len(slow_only) == 1 and slow_only[0]["status"] == 502

    curl_str = HarAnalyzerService.entry_to_curl(res["entries"][0])
    assert "curl -X POST" in curl_str and "--data-raw" in curl_str

    sanitized_str = HarAnalyzerService.sanitize_har(har_file)
    assert "super-secret-jwt" not in sanitized_str
    assert "secret123" not in sanitized_str
    assert "myPassword!" not in sanitized_str
    assert "sid=abcdef" not in sanitized_str
    assert "[REDACTED]" in sanitized_str


def test_pptx_generation_parsing_notes_media_and_epub_reader(tmp_path: Path) -> None:
    # 1. Markdown -> .pptx -> 注入备注与内嵌 PNG -> 解析验证 + 导出内嵌素材
    outline = """# 年度架构复盘
- 基础平台部

## 性能提升成果
- 首屏渲染提速 45%
- 内存峰值下降 30%
"""
    pptx_file = tmp_path / "review.pptx"
    gen = PptxEpubService.generate_pptx_from_markdown(outline, pptx_file)
    assert gen["slides_count"] == 2

    # 向该 PPTX 写入内嵌图片与第 2 页演讲者备注（重写压缩包以替换同名 rels）以测试完整解析链路
    fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    new_entries = {
        "ppt/media/arch_diagram.png": fake_png,
        "ppt/slides/_rels/slide2.xml.rels": (
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide2.xml"/>
</Relationships>"""
        ),
        "ppt/notesSlides/notesSlide2.xml": (
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>重点强调零依赖优势</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>
</p:notes>"""
        ),
    }
    rebuilt_pptx = tmp_path / "review_rebuilt.pptx"
    with zipfile.ZipFile(pptx_file, "r") as src_zf, zipfile.ZipFile(rebuilt_pptx, "w", zipfile.ZIP_DEFLATED) as dst_zf:
        for info in src_zf.infolist():
            if info.filename not in new_entries:
                dst_zf.writestr(info, src_zf.read(info.filename))
        for name, data in new_entries.items():
            dst_zf.writestr(name, data)
    rebuilt_pptx.replace(pptx_file)

    parsed_pptx = PptxEpubService.inspect_document(pptx_file)
    assert parsed_pptx["sections_count"] == 2
    assert "年度架构复盘" in parsed_pptx["markdown"]
    assert "重点强调零依赖优势" in parsed_pptx["markdown"]
    assert parsed_pptx["media_count"] == 1

    ext_res = PptxEpubService.extract_media_files(pptx_file, tmp_path / "media_out")
    assert ext_res["extracted_count"] == 1
    assert (tmp_path / "media_out" / "arch_diagram.png").read_bytes() == fake_png

    # 2. 合成标准 .epub 电子书 -> 解析章节顺序与 XHTML 清洗转换
    epub_file = tmp_path / "handbook.epub"
    with zipfile.ZipFile(epub_file, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>分布式系统实战</dc:title>
    <dc:creator>Yiming</dc:creator>
  </metadata>
  <manifest>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c1"/>
    <itemref idref="c2"/>
  </spine>
</package>""",
        )
        zf.writestr("OEBPS/ch1.xhtml", "<html><head><style>body{}</style></head><body><h1>第一章 共识算法</h1><p>Raft 与 Paxos 对比。</p></body></html>")
        zf.writestr("OEBPS/ch2.xhtml", "<html><body><h2>第二章 复制日志</h2><ul><li>Leader 选举</li><li>日志压缩</li></ul></body></html>")

    parsed_epub = PptxEpubService.inspect_document(epub_file)
    assert parsed_epub["title"] == "分布式系统实战"
    assert parsed_epub["author"] == "Yiming"
    assert parsed_epub["sections_count"] == 2
    assert "共识算法" in parsed_epub["markdown"]
    assert "- Leader 选举" in parsed_epub["markdown"]


def test_system_monitor_snapshot_and_self_kill_guard() -> None:
    svc = SystemMonitorService()
    s1 = svc.sample_snapshot(top_n=10)
    time.sleep(0.08)
    s2 = svc.sample_snapshot(top_n=10, sort_by="memory")
    assert s2["memory"]["total"] > 0
    assert isinstance(s2["cpu"]["per_core_percent"], list)
    assert len(s2["processes"]) > 0
    assert "down_rate" in s2["network"]

    with pytest.raises(ValueError, match="自身进程"):
        svc.terminate_process(os.getpid())
