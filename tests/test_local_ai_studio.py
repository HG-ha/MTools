# -*- coding: utf-8 -*-
"""本地大模型创作中心 (GGUF + llama.cpp + stable-diffusion.cpp) 端到端测试套件。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import tarfile
import threading
import time
from unittest.mock import MagicMock, patch

import flet as ft
import pytest

from mcp_server.handlers import call_handler
from mcp_server.register_local_ai import register as register_local_ai_mcp
from mcp_server.runtime import init_runtime
from services import ConfigService
from services.extension_store import ExtensionStore, select_ai_engine_asset
from services.gguf_model_service import (
    GgufModelService,
    evaluate_model_fit,
    extract_quant_label,
    infer_repo_capability,
)
from services.local_ai_engine_service import (
    EngineNotInstalledError,
    EngineUpgradeRequiredError,
    LocalAiEngineService,
    extract_svg_block,
    format_web_search_prompt,
    search_web_context,
    split_think_and_answer,
)
from views.ai.local_ai_view import LocalAiView
from tests.test_ui_layout_audit import _walk_layout_violations


class _TempConfig:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.data_dir = self.root / "data"
        self.temp_dir = self.root / "temp"
        self.output_dir = self.root / "out"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.values: dict = {}

    def get_data_dir(self) -> Path:
        return self.data_dir

    def get_temp_dir(self) -> Path:
        return self.temp_dir

    def get_output_dir(self) -> Path:
        return self.output_dir

    def get_config_value(self, key: str, default=None):
        return self.values.get(key, default)

    def set_config_value(self, key: str, value) -> bool:
        self.values[key] = value
        return True

    def save_config(self) -> bool:
        return True


def _fake_page() -> MagicMock:
    p = MagicMock()
    p.overlay = []
    p.controls = []
    p.services = []
    p.theme_mode = ft.ThemeMode.DARK
    p.window = MagicMock()
    p.window.width = 1100
    p.window.height = 740
    return p


def test_select_ai_engine_asset_cross_platform_and_gpu_backends() -> None:
    llama_assets = [
        {"name": "llama-b13024-bin-macos-arm64.tar.gz", "browser_download_url": "https://example.com/mac-arm.tar.gz"},
        {"name": "llama-b13024-bin-macos-x64.tar.gz", "browser_download_url": "https://example.com/mac-x64.tar.gz"},
        {"name": "llama-b13024-bin-win-vulkan-x64.zip", "browser_download_url": "https://example.com/win-vk.zip"},
        {"name": "llama-b13024-bin-win-cuda-12.4-x64.zip", "browser_download_url": "https://example.com/win-cuda.zip"},
        {"name": "llama-b13024-bin-win-hip-radeon-x64.zip", "browser_download_url": "https://example.com/win-rocm.zip"},
        {"name": "llama-b13024-bin-win-cpu-x64.zip", "browser_download_url": "https://example.com/win-cpu.zip"},
        {"name": "llama-b13024-bin-ubuntu-vulkan-x64.tar.gz", "browser_download_url": "https://example.com/lin-vk.tar.gz"},
    ]

    mac_asset, mac_be = select_ai_engine_asset("llama_cpp", llama_assets, sys_name="Darwin", machine="arm64")
    assert mac_asset and "macos-arm64" in mac_asset["name"]
    assert mac_be == "metal"

    win_vk, be_vk = select_ai_engine_asset("llama_cpp", llama_assets, sys_name="Windows", machine="AMD64", backend="auto")
    assert win_vk and "win-vulkan" in win_vk["name"]
    assert be_vk == "vulkan"

    win_cuda, be_cuda = select_ai_engine_asset("llama_cpp", llama_assets, sys_name="Windows", machine="AMD64", backend="cuda")
    assert win_cuda and "cuda" in win_cuda["name"]
    assert be_cuda == "cuda"

    win_rocm, be_rocm = select_ai_engine_asset("llama_cpp", llama_assets, sys_name="Windows", machine="AMD64", backend="rocm")
    assert win_rocm and "hip-radeon" in win_rocm["name"]
    assert be_rocm == "rocm"

    sd_assets = [
        {"name": "sd-master-1201-bin-Darwin-macOS-15.7-arm64.zip", "browser_download_url": "https://example.com/sd-mac.zip"},
        {"name": "sd-master-1201-bin-win-vulkan-x64.zip", "browser_download_url": "https://example.com/sd-vk.zip"},
        {"name": "sd-master-1201-bin-win-cuda12-x64.zip", "browser_download_url": "https://example.com/sd-cuda.zip"},
    ]
    sd_mac, _ = select_ai_engine_asset("sd_cpp", sd_assets, sys_name="Darwin", machine="arm64")
    assert sd_mac and "Darwin" in sd_mac["name"]

    sd_vk, _ = select_ai_engine_asset("sd_cpp", sd_assets, sys_name="Windows", machine="AMD64")
    assert sd_vk and "vulkan" in sd_vk["name"]


def test_extension_store_nested_targz_install_and_pre_modify_hook(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    store = ExtensionStore(cfg)

    # 构造模拟嵌套目录 + 相对软链的官方 tar.gz 包
    buf = io.BytesIO()
    exe_name = "llama-server.exe" if Path("a").drive else "llama-server"
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        script_bytes = b"#!/bin/sh\necho 'version: 13024 (abc1234)'\n"
        ti = tarfile.TarInfo(name=f"llama-b13024/{exe_name}")
        ti.size = len(script_bytes)
        ti.mode = 0o755
        tf.addfile(ti, io.BytesIO(script_bytes))

        lib_bytes = b"dummy-dylib"
        ti_lib = tarfile.TarInfo(name="llama-b13024/libllama.0.dylib")
        ti_lib.size = len(lib_bytes)
        tf.addfile(ti_lib, io.BytesIO(lib_bytes))

    archive_bytes = buf.getvalue()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(archive_bytes)))
            self.end_headers()
            self.wfile.write(archive_bytes)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    hook_called = []
    hook_fn = lambda: hook_called.append(True)
    store.register_pre_modify_hook("llama_cpp", hook_fn)
    try:
        with patch.object(
            store,
            "resolve_latest_ai_release",
            return_value={
                "tag": "b13024",
                "backend": "metal",
                "asset_name": "llama-b13024-bin-macos-arm64.tar.gz",
                "download_url": f"http://127.0.0.1:{port}/llama-b13024-bin-macos-arm64.tar.gz",
                "size_bytes": len(archive_bytes),
            },
        ):
            job = store.start("llama_cpp")
            deadline = time.monotonic() + 10.0
            while job.state in ("queued", "downloading", "verifying") and time.monotonic() < deadline:
                time.sleep(0.05)
            assert job.state == "complete", job.message
            assert len(hook_called) >= 1

        info = store.inspect("llama_cpp")
        assert info.state == "installed"
        assert info.installed_tag == "b13024"
        assert Path(info.path).is_file()
    finally:
        if hook_fn in ExtensionStore._pre_modify_hooks.get("llama_cpp", []):
            ExtensionStore._pre_modify_hooks["llama_cpp"].remove(hook_fn)
        srv.shutdown()
        srv.server_close()


def test_gguf_model_service_grouping_mmproj_zero_copy_and_resumable_download(tmp_path: Path) -> None:
    svc = GgufModelService(tmp_path / "data")

    assert infer_repo_capability("unsloth/Qwen4-35B-A3B-GGUF") == "vision"
    assert infer_repo_capability("unsloth/Z-Image-Turbo-GGUF") == "image_gen"
    assert infer_repo_capability("markldn/Unlimited-SVG-GGUF") == "svg"
    assert infer_repo_capability("LiquidAI/LFM3-1.7B-GGUF") == "chat"

    q, score, _ = extract_quant_label("MiniCPM5-2B-Instruct-Q4_K_M.gguf")
    assert q == "Q4_K_M" and score == 100

    fit_tone, _ = evaluate_model_fit(int(1.8 * (1024 ** 3)), {"ram_gb": 16.0, "fast_budget_gb": 8.0, "hybrid_budget_gb": 14.0})
    assert fit_tone == "ok"

    # 测试分卷合并 + 过滤 MTP/imatrix 辅助文件 + mmproj 自动绑定 + 推荐量化排序
    fake_files = [
        {"path": "MTP/mtp-Qwen4-Q4_K_M.gguf", "size": int(1.8 * (1024 ** 3)), "sha256": "sha_mtp"},
        {"path": "imatrix-Qwen4.gguf", "size": 50 * (1024 ** 2), "sha256": "sha_im"},
        {"path": "Qwen4-Q8_0-00001-of-00002.gguf", "size": 2 * (1024 ** 3), "sha256": "sha_q8_1"},
        {"path": "Qwen4-Q8_0-00002-of-00002.gguf", "size": 2 * (1024 ** 3), "sha256": "sha_q8_2"},
        {"path": "Qwen4-Q4_K_M.gguf", "size": int(1.5 * (1024 ** 3)), "sha256": "sha_q4"},
        {"path": "mmproj-Qwen4-F16.gguf", "size": 400 * (1024 ** 2), "sha256": "sha_mm"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", fake_files)):
        inspected = svc.inspect_repo_variants("unsloth/Qwen4-35B-A3B-GGUF", source="modelscope")
        assert inspected["capability"] == "vision"
        assert inspected["mmproj"]["path"] == "mmproj-Qwen4-F16.gguf"
        variants = inspected["variants"]
        assert len(variants) == 2
        assert variants[0]["quant"] == "Q4_K_M"
        assert variants[0]["recommended"] is True
        assert variants[0]["total_bytes"] == int(1.5 * (1024 ** 3)) + 400 * (1024 ** 2)
        q8_var = next(v for v in variants if v["quant"] == "Q8_0")
        assert len(q8_var["files"]) == 2

    # 测试超大模型超出本机内存时：all_exceed_hardware=True 且绝不打错误推荐标记
    oversized_files = [
        {"path": "Giant-70B-Q4_K_M.gguf", "size": 42 * (1024 ** 3), "sha256": "sha_big1"},
        {"path": "Giant-70B-IQ2_XS.gguf", "size": 28 * (1024 ** 3), "sha256": "sha_big2"},
    ]
    with patch.object(svc, "_list_remote_repo_files", return_value=("modelscope", oversized_files)), patch.object(
        svc,
        "hardware_info",
        return_value={"ram_gb": 16.0, "fast_budget_gb": 8.8, "hybrid_budget_gb": 12.5},
    ):
        big_res = svc.inspect_repo_variants("test/Giant-70B-GGUF", source="modelscope")
        assert big_res["all_exceed_hardware"] is True
        assert all(v["recommended"] is False for v in big_res["variants"])
        assert big_res["variants"][0]["quant"] == "IQ2_XS"
        assert big_res["variants"][0]["fit_tone"] == "error"

    # 测试零拷贝外部导入与安全删除（绝不误删外部原文件）
    ext_dir = tmp_path / "external_lmstudio"
    ext_dir.mkdir()
    ext_gguf = ext_dir / "Bonsai-2-Q4_K_M.gguf"
    ext_mmproj = ext_dir / "mmproj-Bonsai-2-F16.gguf"
    ext_gguf.write_bytes(b"GGUF_WEIGHTS")
    ext_mmproj.write_bytes(b"MMPROJ_WEIGHTS")

    rec = svc.import_local_gguf(ext_gguf)
    assert rec["managed"] is False
    assert rec["capability"] == "vision"
    assert Path(rec["mmproj_path"]).name == "mmproj-Bonsai-2-F16.gguf"
    assert len(svc.list_installed_models()) == 1

    svc.delete_installed_model(rec["id"])
    assert ext_gguf.is_file() and ext_mmproj.is_file()
    assert len(svc.list_installed_models()) == 0

    # 测试 HTTP Range 断点续传 (.part -> 完整文件) + SHA256 上游更新检测
    payload = b"0123456789ABCDEF" * 64
    slug_dir = svc.models_root / "OpenBMB__MiniCPM5-2B-GGUF"
    slug_dir.mkdir(parents=True, exist_ok=True)
    # 预写入前 256 字节模拟上次断网遗留的 .part 文件
    (slug_dir / "MiniCPM5-Q4_K_M.gguf.part").write_bytes(payload[:256])

    range_headers_seen: list[str] = []

    class _RangeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            rng = self.headers.get("Range", "")
            range_headers_seen.append(rng)
            if rng.startswith("bytes="):
                start = int(rng.split("=")[1].split("-")[0])
                chunk = payload[start:]
                self.send_response(206)
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _RangeHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with patch.object(
            svc,
            "_build_download_urls",
            return_value=[f"http://127.0.0.1:{port}/MiniCPM5-Q4_K_M.gguf"],
        ):
            variant = {
                "quant": "Q4_K_M",
                "total_bytes": len(payload),
                "files": [{"path": "MiniCPM5-Q4_K_M.gguf", "size": len(payload), "sha256": "old_hash_1"}],
                "mmproj": None,
            }
            dl_task = svc.start_variant_download("OpenBMB/MiniCPM5-2B-GGUF", variant, source="modelscope")
            deadline = time.monotonic() + 8.0
            while dl_task.state in ("queued", "downloading") and time.monotonic() < deadline:
                time.sleep(0.05)
            assert dl_task.state == "complete", dl_task.message
            assert any(h == "bytes=256-" for h in range_headers_seen)

        installed = svc.list_installed_models()
        assert len(installed) == 1
        assert Path(installed[0]["model_path"]).read_bytes() == payload

        # 模拟官方仓库发布修复后的新 SHA256
        with patch.object(
            svc,
            "_list_remote_repo_files",
            return_value=("modelscope", [{"path": "MiniCPM5-Q4_K_M.gguf", "size": len(payload), "sha256": "new_hash_2"}]),
        ):
            upd_cnt = svc.check_installed_updates()
            assert upd_cnt == 1
            assert svc.list_installed_models()[0]["update_available"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_local_ai_engine_streaming_think_svg_and_global_binding(tmp_path: Path) -> None:
    # 思考标签与 SVG 提取纯函数校验
    th_open, ans_open = split_think_and_answer("<think>正在推导第一步")
    assert th_open == "正在推导第一步" and ans_open == ""

    th_done, ans_done = split_think_and_answer("<think>思考完毕</think>\n最终结论是 42")
    assert th_done == "思考完毕" and ans_done == "最终结论是 42"

    svg_clean = extract_svg_block("这是图标：\n```xml\n<svg viewBox='0 0 24 24'><script>alert(1)</script><circle r='9'/></svg>\n```")
    assert svg_clean == "<svg viewBox='0 0 24 24'><circle r='9'/></svg>"

    # 模拟本地 llama-server SSE 流式服务与全局翻译/字幕绑定
    class _FakeLlamaHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

        def do_POST(self):
            if self.path == "/v1/chat/completions":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                packets = [
                    {"choices": [{"delta": {"reasoning_content": "先分析需求，"}}]},
                    {"choices": [{"delta": {"reasoning_content": "再给出代码。"}}]},
                    {"choices": [{"delta": {"content": "你好，这是本地 GGUF 流式响应！"}}]},
                ]
                for p in packets:
                    self.wfile.write(f"data: {json.dumps(p, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _FakeLlamaHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    try:
        dummy_proc = MagicMock()
        dummy_proc.poll.return_value = None
        eng._llama_proc = dummy_proc
        eng._llama_port = port
        eng._loaded_model = {"id": "OpenBMB/MiniCPM5-2B-GGUF:Q4_K_M", "title": "MiniCPM5-2B (Q4_K_M)", "capability": "chat"}

        chunks = []
        res = eng.stream_chat_completion(
            [{"role": "user", "content": "打个招呼"}],
            on_chunk=lambda c: chunks.append(c),
        )
        assert "先分析需求" in res["thinking"]
        assert res["answer"] == "你好，这是本地 GGUF 流式响应！"
        assert len(chunks) >= 2

        bound_url = eng.bind_as_default_mtools_ai()
        assert bound_url == f"http://127.0.0.1:{port}/v1"
        assert cfg.get_config_value("ai_translate_base_url") == bound_url
        assert cfg.get_config_value("video_subtitle_ai_fix_base_url") == bound_url
        assert cfg.get_config_value("video_subtitle_use_ai_fix") is True
    finally:
        eng.shutdown_all()
        srv.shutdown()
        srv.server_close()


def test_engine_upgrade_required_error_on_unknown_architecture(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    eng = LocalAiEngineService(cfg)
    dummy_model = tmp_path / "brand_new_qwen5.gguf"
    dummy_model.write_bytes(b"GGUF")

    fake_bin = tmp_path / "fake_llama_server.sh"
    fake_bin.write_text("#!/bin/sh\necho 'llama_model_load: error loading model: unknown model architecture: qwen5' >&2\nexit 1\n", encoding="utf-8")
    fake_bin.chmod(0o755)

    with patch.object(eng, "_resolve_engine_binary", return_value=fake_bin):
        with pytest.raises((EngineUpgradeRequiredError, RuntimeError)) as exc_info:
            eng.load_model({"id": "test:Q4", "title": "Qwen5", "capability": "chat", "model_path": str(dummy_model)})
        if not Path("a").drive:
            assert isinstance(exc_info.value, EngineUpgradeRequiredError)


def test_local_ai_view_capability_adaptation_layout_and_mcp(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    page = _fake_page()

    # 预先挂载 3 种不同能力的本地模型，验证 UI 自适应切换
    gguf_svc = GgufModelService.instance(cfg)
    for stem, cap in [("MiniCPM5-Q4_K_M", "chat"), ("PaddleOCR-VL-Q4_K_M", "vision"), ("Z-Image-Turbo-Q4_K_M", "image_gen")]:
        f = tmp_path / f"{stem}.gguf"
        f.write_bytes(b"GGUF_TEST")
        gguf_svc.import_local_gguf(f, capability=cap)

    view = LocalAiView(page, cfg)
    assert _walk_layout_violations(view) == []

    # 1. 文生图模式：显示比例/步数/垫图栏，隐藏深度思考芯片，按钮文案变为「生成图片」
    view._selected_model_id = "local:Z-Image-Turbo-Q4_K_M"
    view._sync_composer_for_capability()
    assert view.image_gen_bar.visible is True
    assert view.think_chip.visible is False
    assert view.send_btn.content == "生成图片"
    assert _walk_layout_violations(view) == []

    # 2. 多模态 OCR 模式：隐藏生图参数栏，显示「表格公式转MD」与图片/文档附件按钮
    view._selected_model_id = "local:PaddleOCR-VL-Q4_K_M"
    view._sync_composer_for_capability()
    assert view.image_gen_bar.visible is False
    assert view.ocr_quick_btn.visible is True
    assert view.think_chip.visible is True
    assert view.send_btn.content == "发送"

    # 3. 切换至官方模型市场与已装模型标签页，校验无任何 Flutter 布局违规
    view._switch_to_mode("market")
    assert view.market_pane.visible is True
    assert _walk_layout_violations(view) == []

    view._switch_to_mode("installed")
    assert view.installed_pane.visible is True
    assert _walk_layout_violations(view) == []

    # 4. 校验 MCP mtools_local_ai 工具调用
    init_runtime(cfg)

    class _DummyMcp:
        def tool(self, **_kw):
            return lambda fn: fn

    register_local_ai_mcp(_DummyMcp())
    st = json.loads(call_handler("mtools_local_ai", action="status"))
    assert st["ok"] is True
    assert st["installed_count"] == 3

    ls = json.loads(call_handler("mtools_local_ai", action="list_installed"))
    assert ls["ok"] is True
    assert ls["count"] == 3


def test_web_search_context_and_prompt_formatting() -> None:
    sample_rss = """<?xml version="1.0" encoding="utf-8" ?>
    <rss version="2.0"><channel>
      <item>
        <title>Python 3.13 正式发布新特性一览</title>
        <link>https://example.org/python313</link>
        <description>包含自由线程实验支持与 JIT 编译器优化。</description>
        <pubDate>Sun, 06 Dec 2026 10:00:00 GMT</pubDate>
      </item>
      <item>
        <title>Flet 1.0 桌面框架更新说明</title>
        <link>https://example.org/flet10</link>
        <description>全新多平台渲染架构与更低内存开销。</description>
      </item>
    </channel></rss>"""
    sample_html = (
        "<html><head><script>var x=1;</script></head><body>"
        "<main>Python 3.13 带来了更快解释器、自由线程无 GIL 实验模式、实验性即时编译器优化、以及全新交互式彩色 REPL 错误提示与调试增强等一系列实用能力。</main>"
        "</body></html>"
    )

    class _FakeResp:
        def __init__(self, status_code: int, text: str, content_type: str = "text/html") -> None:
            self.status_code = status_code
            self.text = text
            self.headers = {"content-type": content_type}

    def _fake_get(url: str, **_kw):
        if "bing.com/search" in url:
            return _FakeResp(200, sample_rss, "application/rss+xml")
        return _FakeResp(200, sample_html, "text/html; charset=utf-8")

    with patch("services.local_ai_engine_service.httpx.get", side_effect=_fake_get):
        sources = search_web_context("Python 3.13 新特性", max_results=4)

    assert len(sources) == 2
    assert sources[0]["title"] == "Python 3.13 正式发布新特性一览"
    assert sources[0]["url"] == "https://example.org/python313"
    assert "Python 3.13 带来了更快解释器" in sources[0]["excerpt"]

    augmented = format_web_search_prompt("Python 3.13 有哪些新特性？", sources)
    assert "[1] 标题：Python 3.13 正式发布新特性一览" in augmented
    assert "https://example.org/python313" in augmented
    assert "Python 3.13 有哪些新特性？" in augmented


def test_online_model_plaza_chinese_intent_search(tmp_path: Path) -> None:
    cfg = _TempConfig(tmp_path)
    svc = GgufModelService(cfg.get_data_dir())

    seen_queries: list[str] = []

    def _fake_ms_search(q: str, page_size: int = 28):
        seen_queries.append(q)
        return [
            {
                "repo_id": "StepFun/GOT-OCR2_0-GGUF",
                "title": "GOT-OCR2_0-GGUF",
                "capability": "vision",
                "source": "modelscope",
                "summary": "",
                "downloads": 1200,
                "updated_at": "",
            }
        ]

    with (
        patch.object(svc, "_query_modelscope_gguf", side_effect=_fake_ms_search),
        patch.object(svc, "_query_huggingface_gguf", return_value=[]),
    ):
        results = svc.fetch_official_feed(query="识图", force_refresh=True)

    # 中文意图「识图」既能扩展为英文检索词，又不会把英文 repo_id 的远端命中误删
    assert any("VL" in q or "OCR" in q for q in seen_queries)
    repo_ids = [r["repo_id"] for r in results]
    assert "StepFun/GOT-OCR2_0-GGUF" in repo_ids
    assert "PaddlePaddle/PaddleOCR-VL-1.8-GGUF" in repo_ids


def test_local_ai_and_workspace_ui_theme_and_opacity_adaptation(tmp_path: Path) -> None:
    from components.surface import SurfaceContainer
    from components.workspace_ui import (
        StructuredResultPanel,
        WorkspacePreviewPanel,
        metric_card,
        segmented_tabs,
    )

    cfg = _TempConfig(tmp_path)
    cfg.set_config_value("card_background_opacity", 0.42)
    cfg.set_config_value("panel_background_opacity", 0.62)
    cfg.set_config_value("input_background_opacity", 0.38)

    page = _fake_page()
    page.theme_mode = ft.ThemeMode.LIGHT
    page._surface_config = cfg

    view = LocalAiView(page, cfg)
    assert view._is_dark_mode() is False

    # 切换联网搜索开关
    assert view._enable_web_search is False
    view._on_toggle_web_search()
    assert view._enable_web_search is True
    assert cfg.get_config_value("local_ai_enable_web_search") is True

    # 浅色模式下助手气泡代码块采用 ATOM_ONE_LIGHT，且渲染网页引用来源且无布局违规
    bubble = view._build_message_bubble(
        {
            "role": "assistant",
            "content": "根据实时检索结果整理如下：\n```python\nprint('ok')\n```",
            "sources": [{"title": "示例百科", "url": "https://example.org/wiki", "snippet": "摘要"}],
        }
    )
    assert _walk_layout_violations(bubble) == []
    md_controls: list[ft.Markdown] = []

    def _collect_md(ctrl):
        if isinstance(ctrl, ft.Markdown):
            md_controls.append(ctrl)
        c = getattr(ctrl, "content", None)
        if c is not None:
            _collect_md(c)
        for ch in getattr(ctrl, "controls", None) or []:
            _collect_md(ch)

    _collect_md(bubble)
    assert md_controls and md_controls[0].code_theme == ft.MarkdownCodeTheme.ATOM_ONE_LIGHT

    # 校验新工具共享组件均继承 SurfaceContainer 并支持背景透明度调节
    preview_panel = WorkspacePreviewPanel("预览", empty_title="预览")
    result_panel = StructuredResultPanel()
    tabs_bar, _ = segmented_tabs([("a", "选项A", None), ("b", "选项B", None)], "a", lambda _: None)
    m_card = metric_card("大小", "2.4 GB")

    for panel_ctrl in (preview_panel, result_panel, tabs_bar):
        assert isinstance(panel_ctrl, SurfaceContainer)
        assert panel_ctrl._surface_role == "panel"
        panel_ctrl.apply_background_opacity(0.62)
        assert "0.62" in str(panel_ctrl.bgcolor)

    assert isinstance(m_card, SurfaceContainer)
    assert m_card._surface_role == "card"
    m_card.apply_background_opacity(0.42)
    assert "0.42" in str(m_card.bgcolor)

    # 校验本地模型界面代码不含花哨彩色 Emoji，保持原生桌面克制观感
    import re
    ui_src = (Path(__file__).resolve().parents[1] / "src" / "views" / "ai" / "local_ai_view.py").read_text(encoding="utf-8")
    assert re.findall(r"[\U0001F300-\U0001FAFF\u26A0\u26A1\u2705\u274C\u2728]", ui_src) == []


def test_storage_location_dynamic_switch_and_migration(tmp_path: Path) -> None:
    import shutil

    dir_a = tmp_path / "storage_a"
    dir_b = tmp_path / "storage_b"
    cfg = _TempConfig(dir_a)
    page = _fake_page()

    # 1. 在目录 A 中落盘托管 GGUF 模型（含 mmproj）、扩展目录、对话历史与生成图片
    svc_a = GgufModelService.instance(cfg)
    repo_dir_a = svc_a.models_root / "Qwen--Qwen3-0.6B-GGUF"
    repo_dir_a.mkdir(parents=True, exist_ok=True)
    main_gguf_a = repo_dir_a / "Qwen3-0.6B-Q8_0.gguf"
    mmproj_a = repo_dir_a / "mmproj-F16.gguf"
    main_gguf_a.write_bytes(b"GGUF_MAIN_WEIGHTS")
    mmproj_a.write_bytes(b"GGUF_MMPROJ_WEIGHTS")

    svc_a._save_installed_raw(
        [
            {
                "id": "Qwen/Qwen3-0.6B-GGUF:Q8_0",
                "title": "Qwen3-0.6B (Q8_0)",
                "repo_id": "Qwen/Qwen3-0.6B-GGUF",
                "source": "modelscope",
                "capability": "vision",
                "quant": "Q8_0",
                "model_path": str(main_gguf_a),
                "shard_paths": [str(main_gguf_a)],
                "mmproj_path": str(mmproj_a),
                "size_bytes": 1024,
                "managed": True,
            }
        ]
    )

    view = LocalAiView(page, cfg)
    out_img_a = cfg.get_output_dir() / "ai_studio" / "gen_test_1.png"
    out_img_a.parent.mkdir(parents=True, exist_ok=True)
    out_img_a.write_bytes(b"PNG_DATA")
    view.engine_service.save_sessions(
        [
            {
                "id": "sess_mig",
                "title": "迁移验证会话",
                "updated_at": "20:30",
                "messages": [{"role": "assistant", "content": "", "image_path": str(out_img_a)}],
            }
        ]
    )

    # 2. 模拟用户在「设置 -> 数据存储目录」执行真实目录迁移（将目录 A 全部搬迁到目录 B 并移除旧目录 A）
    shutil.move(str(cfg.data_dir), str(dir_b / "data"))
    shutil.move(str(cfg.output_dir), str(dir_b / "out"))
    cfg.data_dir = dir_b / "data"
    cfg.output_dir = dir_b / "out"
    cfg.temp_dir = dir_b / "temp"
    cfg.temp_dir.mkdir(parents=True, exist_ok=True)

    # 3. 不重建 LocalAiView，直接触发动态同步，验证所有路径自动跟随新目录并完成重定位
    view.before_update()
    assert view.gguf_service.models_root.resolve() == (cfg.data_dir / "models" / "gguf").resolve()
    assert view.ext_store.root.resolve() == (cfg.data_dir / "tools").resolve()

    migrated_models = view.gguf_service.list_installed_models()
    assert len(migrated_models) == 1
    rec_b = migrated_models[0]
    assert Path(rec_b["model_path"]).is_file()
    assert str(dir_b) in rec_b["model_path"]
    assert Path(rec_b["mmproj_path"]).is_file()
    assert str(dir_b) in rec_b["mmproj_path"]

    migrated_sessions = view.engine_service.load_sessions()
    assert len(migrated_sessions) == 1
    rebased_img = migrated_sessions[0]["messages"][0]["image_path"]
    assert Path(rebased_img).is_file()
    assert str(dir_b) in rebased_img


def test_multimodal_capabilities_launch_params_and_open_api_gateway(tmp_path: Path) -> None:
    import httpx
    from services.local_ai_api_server import LocalAiApiServer

    assert infer_repo_capability("ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF") == "tts"
    assert infer_repo_capability("ggml-org/MiniMax-Music3-GGUF") == "music_gen"
    assert infer_repo_capability("calcuis/wan-1.3b-gguf") == "video_gen"
    assert infer_repo_capability("stduhpf/dreamshaper-8LCM-im-GGUF-sdcpp") == "image_gen"

    cfg = _TempConfig(tmp_path)
    page = _fake_page()
    gguf_svc = GgufModelService.instance(cfg)
    for stem, cap in [
        ("Qwen3-0.6B-Q8_0", "chat"),
        ("Wan2.1-T2V-Q4_K_M", "video_gen"),
        ("Chatterbox-TTS-Q8_0", "tts"),
        ("MiniMax-Music3-Q8_0", "music_gen"),
    ]:
        p = tmp_path / f"{stem}.gguf"
        p.write_bytes(b"GGUF_WEIGHTS")
        gguf_svc.import_local_gguf(p, capability=cap)

    view = LocalAiView(page, cfg)

    # 校验视频、语音克隆、AI音乐三种新创作工作栏及「服务设置」页均无任何 Flutter 布局违规
    for mid, expected_btn in [
        ("local:Wan2.1-T2V-Q4_K_M", "生成视频"),
        ("local:Chatterbox-TTS-Q8_0", "生成语音"),
        ("local:MiniMax-Music3-Q8_0", "生成音乐"),
    ]:
        view._selected_model_id = mid
        view._sync_composer_for_capability()
        assert view.send_btn.content == expected_btn
        assert _walk_layout_violations(view) == []

    view._switch_to_mode("server")
    assert view.server_pane.visible is True
    assert _walk_layout_violations(view) == []

    # 校验全局与单模型覆盖启动参数读写
    eng = view.engine_service
    eng.save_global_launch_params({"ctx_size": 16384, "kv_cache_type": "q8_0", "n_gpu_layers": -1})
    eng.save_model_override("local:Qwen3-0.6B-Q8_0", {"ctx_size": 32768})
    assert eng.get_launch_params("local:Qwen3-0.6B-Q8_0")["ctx_size"] == 32768
    assert eng.get_launch_params("local:Qwen3-0.6B-Q8_0")["kv_cache_type"] == "q8_0"

    # 校验本地开放 API 网关（OpenAI /v1 + Ollama /api + Bearer 密钥鉴权）
    api_srv = LocalAiApiServer(cfg)
    api_srv.save_config({"api_key": "secret-token"})
    base_v1 = api_srv.start(port=0, allow_lan=False)
    root_url = base_v1[:-3]
    try:
        with httpx.Client(timeout=5.0) as client:
            # 未携带密钥应返回 401
            r_unauth = client.get(f"{base_v1}/models")
            assert r_unauth.status_code == 401

            headers = {"Authorization": "Bearer secret-token"}
            r_models = client.get(f"{base_v1}/models", headers=headers)
            assert r_models.status_code == 200
            assert len(r_models.json()["data"]) == 4

            r_ollama = client.get(f"{root_url}/api/tags", headers=headers)
            assert r_ollama.status_code == 200
            assert len(r_ollama.json()["models"]) == 4
    finally:
        api_srv.stop()


def test_mcp_local_ai_and_media_enhance_interpolation_completeness(tmp_path: Path) -> None:
    import numpy as np
    from PIL import Image

    from mcp_server.action_guides import get_help
    from mcp_server.capabilities import CAPABILITIES
    from mcp_server.register_image import register_handlers_only as register_image_handlers
    from mcp_server.register_media import register_handlers_only as register_media_handlers

    cfg = _TempConfig(tmp_path)
    init_runtime(cfg)

    class _DummyMcp:
        def tool(self, **_kw):
            return lambda fn: fn

    register_local_ai_mcp(_DummyMcp())
    register_image_handlers()
    register_media_handlers()

    # 1. MCP 能力发现与帮助文档完整性
    assert "mtools_local_ai" in CAPABILITIES
    assert {"chat", "generate_image", "generate_video", "generate_audio", "download_model", "configure_launch_params", "start_api_server"}.issubset(
        CAPABILITIES["mtools_local_ai"]["actions"].keys()
    )
    help_root = get_help("")
    assert "mtools_local_ai" in help_root["call_methods"]
    help_ai = get_help("mtools_local_ai")
    assert help_ai["mcp_tool"] == "mtools_local_ai"
    assert "generate_video" in help_ai["examples"]

    # 2. 导入全模态测试权重并验证“当前已挂载对话模型时，跨模态自动选型绝不误用对话模型”
    for stem, cap in [
        ("Qwen3-Chat", "chat"),
        ("PaddleOCR-Vision", "vision"),
        ("Z-Image", "image_gen"),
        ("Wan21-Video", "video_gen"),
        ("OuteTTS-Voice", "tts"),
        ("YuE2-Music", "music_gen"),
    ]:
        f = tmp_path / f"{stem}.gguf"
        f.write_bytes(b"GGUF_MOCK")
        res_imp = json.loads(call_handler("mtools_local_ai", action="import_gguf", model_path=str(f), category=cap))
        assert res_imp["ok"] is True

    eng_svc = LocalAiEngineService.instance(cfg)
    gguf_svc = GgufModelService.instance(cfg)
    chat_rec = gguf_svc.get_installed_model("local:Qwen3-Chat")
    assert chat_rec is not None
    # 模拟当前内存里正常驻着纯文本对话模型 Qwen3-Chat
    eng_svc._loaded_model = dict(chat_rec)

    seen_calls: dict[str, Any] = {}

    def _fake_gen_img(rec, prompt, **kw):
        seen_calls["img"] = (rec["id"], kw["width"], kw["height"], kw["steps"])
        return {"image_path": str(tmp_path / "out.png"), "width": kw["width"], "height": kw["height"]}

    def _fake_gen_vid(rec, prompt, **kw):
        seen_calls["vid"] = (rec["id"], kw["width"], kw["height"], kw["video_frames"], kw["steps"])
        return {"video_path": str(tmp_path / "out.mp4"), "frames": kw["video_frames"]}

    def _fake_gen_aud(rec, prompt, **kw):
        seen_calls["aud"] = (rec["id"], kw.get("music_tags"), kw.get("lang"), str(kw.get("speaker_file") or ""))
        return {"audio_path": str(tmp_path / "out.wav"), "duration_s": 2.5}

    with (
        patch.object(eng_svc, "generate_image", side_effect=_fake_gen_img),
        patch.object(eng_svc, "generate_video", side_effect=_fake_gen_vid),
        patch.object(eng_svc, "generate_audio", side_effect=_fake_gen_aud),
        patch.object(eng_svc, "load_model", side_effect=lambda rec, **kw: seen_calls.__setitem__("loaded_for_chat", rec["id"]) or {"mode": rec["capability"]}),
        patch.object(eng_svc, "stream_chat_completion", return_value={"answer": "识图结果", "thinking": ""}),
    ):
        r_img = json.loads(call_handler("mtools_local_ai", action="generate_image", prompt="cat"))
        assert r_img["ok"] is True
        assert seen_calls["img"] == ("local:Z-Image", 512, 512, 6)

        r_vid = json.loads(call_handler("mtools_local_ai", action="generate_video", prompt="waves", video_frames=9))
        assert r_vid["ok"] is True
        assert seen_calls["vid"] == ("local:Wan21-Video", 480, 272, 9, 10)

        r_music = json.loads(
            call_handler("mtools_local_ai", action="generate_audio", prompt="清晨阳光", music_tags="acoustic pop, 96 BPM")
        )
        assert r_music["ok"] is True
        assert seen_calls["aud"][0] == "local:YuE2-Music"
        assert seen_calls["aud"][1] == "acoustic pop, 96 BPM"

        ref_wav = tmp_path / "ref.wav"
        ref_wav.write_bytes(b"RIFF")
        r_clone = json.loads(
            call_handler("mtools_local_ai", action="generate_audio", prompt="你好", speaker_file=str(ref_wav), language="zh")
        )
        assert r_clone["ok"] is True
        assert seen_calls["aud"][0] == "local:OuteTTS-Voice"
        assert seen_calls["aud"][2] == "zh"

        # 携带图片调用 chat 时，即使当前挂载的是纯文本 Qwen3-Chat，也应自动切换至视觉模型 PaddleOCR-Vision
        r_vis = json.loads(call_handler("mtools_local_ai", action="chat", prompt="提取文字", image_path=str(ref_wav)))
        assert r_vis["ok"] is True
        assert seen_calls["loaded_for_chat"] == "local:PaddleOCR-Vision"

    eng_svc._loaded_model = None

    # 3. 启动参数、开放 API 网关配置与模型删除生命周期
    r_lp = json.loads(
        call_handler(
            "mtools_local_ai",
            action="configure_launch_params",
            ctx_size=16384,
            kv_cache_type="q8_0",
            keep_alive_minutes=30,
        )
    )
    assert r_lp["ok"] is True and r_lp["effective_params"]["ctx_size"] == 16384

    r_cfg_api = json.loads(
        call_handler(
            "mtools_local_ai",
            action="configure_api_server",
            api_port=11439,
            allow_lan="false",
            api_key="mcp-key",
            auto_start_server="true",
        )
    )
    assert r_cfg_api["ok"] is True
    assert r_cfg_api["config"]["port"] == 11439
    assert r_cfg_api["config"]["auto_start_server"] is True

    r_del = json.loads(call_handler("mtools_local_ai", action="delete_model", model_id="local:YuE2-Music"))
    assert r_del["ok"] is True
    assert gguf_svc.get_installed_model("local:YuE2-Music") is None

    # 4. 图片超分 MCP：支持 anime4k_fast 免下载实时超分、RGBA 透明通道保留、RGB 色彩不反转及大小写容错
    rgba_in = tmp_path / "icon_rgba.png"
    arr_in = np.zeros((24, 24, 4), dtype=np.uint8)
    arr_in[:, :, 0] = 230  # Red channel = 230
    arr_in[:, :, 2] = 20   # Blue channel = 20
    arr_in[4:20, 4:20, 3] = 180
    Image.fromarray(arr_in, mode="RGBA").save(rgba_in)

    rgba_out = tmp_path / "icon_rgba_2x.png"
    r_img_sr = json.loads(
        call_handler(
            "mtools_image",
            action="enhance",
            input_path=str(rgba_in),
            output_path=str(rgba_out),
            model_key="anime4k_fast",
            enhance_scale=2.0,
            denoise_strength=10,
            sharpen_strength=15,
        )
    )
    assert r_img_sr["ok"] is True, r_img_sr
    with Image.open(rgba_out) as out_im:
        assert out_im.size == (48, 48)
        assert out_im.mode == "RGBA"
        out_np = np.array(out_im)
        # 验证降噪/锐化后红蓝通道未发生 BGR 反转，且外圈透明、内圈半透明保留
        assert int(out_np[24, 24, 0]) > 180 and int(out_np[24, 24, 2]) < 60
        assert int(out_np[0, 0, 3]) == 0 and int(out_np[24, 24, 3]) > 150

    # 验证小写默认模型名不会报“未知增强模型: realesrgan_x4plus”
    r_case = json.loads(
        call_handler("mtools_image", action="enhance", input_path=str(rgba_in), model_key="realesrgan_x4plus")
    )
    assert r_case["ok"] is False
    assert "未知增强模型" not in r_case["error"]
    assert "anime4k_fast" in r_case["error"]

    # 5. 视频超分与视频插帧 MCP：验证 anime4k_fast 与新式异步流水线 + scene_detect 透传
    import av

    vid_in = tmp_path / "tiny.mp4"
    with av.open(str(vid_in), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=12)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        for idx in range(4):
            frm = np.full((48, 64, 3), 40 + idx * 30, dtype=np.uint8)
            for pkt in stream.encode(av.VideoFrame.from_ndarray(frm, format="bgr24")):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    vid_sr_out = tmp_path / "tiny_sr.mp4"
    r_vid_sr = json.loads(
        call_handler(
            "mtools_video",
            action="enhance",
            input_path=str(vid_in),
            output_path=str(vid_sr_out),
            model_key="anime4k_fast",
            enhance_scale=2.0,
        )
    )
    assert r_vid_sr["ok"] is True, r_vid_sr
    assert vid_sr_out.is_file() and vid_sr_out.stat().st_size > 0
    with av.open(str(vid_sr_out)) as c_out:
        vs = c_out.streams.video[0]
        assert (vs.width, vs.height) == (128, 96)

    # 验证 video.interpolation 走真实 FrameInterpolationService.interpolate_video_frames + TimedFrame + 2.5x 分数倍率
    from constants import FRAME_INTERPOLATION_MODELS
    from services.frame_interpolation_service import FrameInterpolationService

    rife_dir = cfg.get_data_dir() / "models" / "rife"
    rife_dir.mkdir(parents=True, exist_ok=True)
    (rife_dir / FRAME_INTERPOLATION_MODELS["rife49_fast"].filename).write_bytes(b"FAKE_ONNX")

    interp_calls: list[dict[str, Any]] = []
    orig_interp = FrameInterpolationService.interpolate_video_frames

    def _spy_interp(self, frames, output_fps, *, cancelled=None, scene_detect=False):
        interp_calls.append({"model_name": self.model_name, "scene_detect": scene_detect, "fps": float(output_fps)})
        return orig_interp(self, frames, output_fps, cancelled=cancelled, scene_detect=scene_detect)

    vid_interp_out = tmp_path / "tiny_interp.mp4"
    with (
        patch.object(FrameInterpolationService, "load_model", lambda self, p: interp_calls.append({"loaded": Path(p).name})),
        patch.object(FrameInterpolationService, "unload_model", lambda self: interp_calls.append({"unloaded": True})),
        patch.object(FrameInterpolationService, "_prepare_frame", lambda self, img: img),
        patch.object(
            FrameInterpolationService,
            "_interpolate_prepared",
            lambda self, a, b, t, h, w: ((1.0 - t) * a + t * b).astype(np.uint8),
        ),
        patch.object(FrameInterpolationService, "interpolate_video_frames", _spy_interp),
    ):
        r_vid_itp = json.loads(
            call_handler(
                "mtools_video",
                action="interpolation",
                input_path=str(vid_in),
                output_path=str(vid_interp_out),
                multiplier=2.5,
                scene_detect=False,
            )
        )
    assert r_vid_itp["ok"] is True, r_vid_itp
    assert r_vid_itp["model_key"] == "rife49_fast"
    assert r_vid_itp["multiplier"] == 2.5
    assert r_vid_itp["scene_detect"] is False
    assert any(c.get("model_name") == "rife49_fast" and c.get("scene_detect") is False and abs(c.get("fps", 0) - 30.0) < 0.01 for c in interp_calls)
    assert any(c.get("unloaded") is True for c in interp_calls)
    assert vid_interp_out.is_file() and vid_interp_out.stat().st_size > 0


